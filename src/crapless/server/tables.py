"""Tables held in memory, and kept in a store if there is one (ADR 0002, ADR 0012, ADR 0015).

Up to eight seats, joined by a link. A table does one thing at a time: whatever may change it
takes the table's lock and runs to the end, even if the caller goes away, because a write that
landed must also be kept in memory. Whoever calls sends each connected player their view
afterwards.
"""

import asyncio
import json
import logging
import re
import secrets
import time
from collections import Counter, OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass, field
from functools import partial
from typing import Any, cast

from pydantic import JsonValue

from crapless import engine
from crapless.server import messages
from crapless.server.store import (
    Entry,
    EventStore,
    OffloadedStore,
    SeatRecord,
    StoreError,
    digest,
)

log = logging.getLogger("crapless")

SEATS = 8
SEATED = "crapless.seat_joined"
REMEMBERED_IDS = 200
BET_PAUSE = 2.0
"""After someone else's bet, how long before the shooter may roll (spec §4)."""
SHOOTER_AWAY = 30.0
"""How long the dice wait for a shooter who has gone."""
SEAT_HELD = 600.0
"""How long a seat is kept for a player who has gone."""
HISTORY_CAP = 10_000
"""Past this many actions a table can no longer be replayed (ADR 0021)."""

_running: set[asyncio.Task[Any]] = set()
"""Work that must finish even if whoever asked for it is gone. Held here so it is not collected."""

Dice = Callable[[], tuple[int, int]]
Clock = Callable[[], float]


def secure_dice() -> tuple[int, int]:
    return secrets.randbelow(6) + 1, secrets.randbelow(6) + 1


def event(name: str, **fields: object) -> None:
    """One structured log line. Never pass a token, a table code or a player's name."""
    log.info(json.dumps({"event": name, **fields}, separators=(",", ":")))


class TableFull(Exception):
    """The table has no seat left."""


class Busy(Exception):
    """The server cannot take another table or player just now."""


class NotSaved(Exception):
    """The store refused or failed. Nothing changed, at the table or in the log."""


class Unrestorable(Exception):
    """A stored room cannot be rebuilt: it is frozen, not by today's rules, or does not replay."""


class Bucket:
    """A token bucket."""

    def __init__(self, burst: int, per_second: float, clock: Clock = time.monotonic) -> None:
        self.burst = burst
        self.per_second = per_second
        self.clock = clock
        self.allowance = float(burst)
        self.then = clock()

    def allow(self) -> bool:
        now = self.clock()
        self.allowance = min(self.burst, self.allowance + (now - self.then) * self.per_second)
        self.then = now
        if self.allowance < 1:
            return False
        self.allowance -= 1
        return True


COUNTED = (
    "tables_created",
    "joined",
    "rolls",
    "rejected",
    "disconnects",
    "errors",
    "restored",
    "frozen",
    "store_errors",
)
"""Counted since the server started (spec §7). They are lost with everything else on restart."""


@dataclass
class Player:
    seat: str
    name: str
    token: str
    color: int
    connection: object | None = None
    """Whoever holds the seat now. A newer connection takes it over."""
    away_since: float | None = None
    seen: OrderedDict[str, None] = field(default_factory=OrderedDict)
    net: int | None = None
    settlements: list[messages.SettlementView] = field(default_factory=list)
    token_hash: str = ""
    """What the store keeps. A seat restored after a restart has no `token` until it comes back."""

    def __post_init__(self) -> None:
        if not self.token_hash:
            self.token_hash = digest(self.token)


@dataclass
class Table:
    code: str
    id: str
    """The room's id in the log and in logs. Not the code, which would let a reader join."""
    clock: Clock
    last_seen: float
    counts: Counter[str] = field(default_factory=Counter)
    """Shared by every table on the server."""
    state: engine.TableState = field(default_factory=engine.new_table)
    players: dict[str, Player] = field(default_factory=dict)
    dice: tuple[int, int] | None = None
    bet_at: dict[str, float] = field(default_factory=dict)
    seats_given: int = 0
    news: str | None = None
    """An announcement waiting for the next broadcast."""
    store: OffloadedStore | None = None
    seq: int = 0
    """The last sequence number written for this room."""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    history: list[engine.Action] | None = field(default_factory=list)
    """Every accepted action that had events, for replay. None once past `HISTORY_CAP`: a log with
    no beginning cannot be replayed, so it is dropped, never cut short."""

    async def exclusive[T](self, work: Callable[[], Awaitable[T]]) -> T:
        """Run `work` with the table to itself, and to the end even if the caller is cancelled.

        A cancelled caller must not leave a write in the log that the table never kept, nor
        free the lock while it is still in flight.
        """

        async def run() -> T:
            async with self.lock:
                return await work()

        task = asyncio.ensure_future(run())
        _running.add(task)
        task.add_done_callback(_running.discard)
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # Seen, if no one is.
        return await asyncio.shield(task)

    # Seats

    async def join(self, name: str) -> Player:
        if len(self.players) >= SEATS:
            raise TableFull
        seat = f"p{self.seats_given + 1}"
        color = min(set(range(SEATS)) - {p.color for p in self.players.values()})
        player = Player(seat, name.strip(), secrets.token_urlsafe(32), color)
        # The record goes first: if the join then fails, a record nobody uses is all that is left.
        await self._record(player)
        await self._apply(engine.Join(seat))
        self.seats_given += 1
        self.players[seat] = player
        self.counts["joined"] += 1
        event("joined", table=self.id, seat=seat, seats=len(self.players))
        return player

    def by_token(self, token: str) -> Player | None:
        # compare_digest, so the time taken says nothing about how close a guess was.
        wanted = digest(token)
        found = next(
            (p for p in self.players.values() if secrets.compare_digest(p.token_hash, wanted)),
            None,
        )
        if found is not None:
            found.token = token
        return found

    async def _record(self, player: Player) -> None:
        """Keep the part of a seat that is not an event: name, colour, hashed token."""
        if self.store is None:
            return
        try:
            await self.store.put_seat(
                self.id, SeatRecord(player.seat, player.name, player.color, player.token_hash)
            )
        except StoreError as error:
            self._failed(error)

    async def rename(self, player: Player, name: str) -> None:
        name = name.strip()
        if name != player.name:
            player.name = name
            # Shown for now. If the store fails, the next time the name is told, it is kept.
            with suppress(NotSaved):
                await self._record(player)

    def _failed(self, error: Exception) -> NotSaved:
        self.counts["store_errors"] += 1
        event("store_error", table=self.id, why=type(error).__name__)
        raise NotSaved from error

    async def _forget(self, seat: str) -> None:
        """The seat has left the log. Its record goes after, so none is ever missing."""
        if self.store is None:
            return
        try:
            await self.store.drop_seat(self.id, seat)
        except StoreError:
            self.counts["store_errors"] += 1  # An orphan record does no harm.

    def connect(self, player: Player, connection: object) -> object | None:
        """Give the seat to a connection. Returns the one it replaces."""
        previous, player.connection = player.connection, connection
        player.away_since = None
        return previous

    def disconnect(self, player: Player, connection: object) -> bool:
        if player.connection is not connection:
            return False
        player.connection = None
        player.away_since = self.clock()
        self.last_seen = self.clock()
        return True

    @property
    def empty_handed(self) -> bool:
        """Nobody is connected."""
        return all(p.connection is None for p in self.players.values())

    async def tick(self) -> bool:
        """Act on players who have gone. True if the table changed."""
        return await self.exclusive(self._tick)

    async def _tick(self) -> bool:
        now = self.clock()
        changed = False
        for player in list(self.players.values()):
            if player.away_since is None or now - player.away_since < SEAT_HELD:
                continue
            try:
                await self._apply(engine.Leave(player.seat), origin="server")
            except engine.Rejected, NotSaved:
                continue  # A bet is still to be decided, or the store failed. Try again later.
            await self._forget(player.seat)
            del self.players[player.seat]
            event("seat_released", table=self.id, seat=player.seat)
            changed = True
        return await self._move_dice(now) or changed

    async def _move_dice(self, now: float) -> bool:
        shooter = self.players.get(self.state.shooter or "")
        if shooter is None or shooter.away_since is None:
            return False
        if now - shooter.away_since < SHOOTER_AWAY or self.empty_handed:
            return False
        # Pass to the left until the dice reach someone who is here.
        try:
            while (holder := self.players[self.state.shooter or ""]).connection is None:
                await self._apply(
                    engine.PassDice(holder.seat, self.state.roll_number), origin="server"
                )
        except NotSaved:
            return True  # Some passes may have been kept. Try the rest on the next tick.
        event("dice_moved_on", table=self.id, seat=self.state.shooter)
        return True

    # Requests

    async def handle(
        self, player: Player, message: messages.Change, dice: Dice
    ) -> messages.Refused | None:
        """Apply one request. None means it was accepted, or had already been dealt with."""
        return await self.exclusive(lambda: self._handle(player, message, dice))

    async def _handle(
        self, player: Player, message: messages.Change, dice: Dice
    ) -> messages.Refused | None:
        # A message sent twice changes nothing (spec §5, ADR 0007).
        if message.id in player.seen:
            return None
        player.seen[message.id] = None
        while len(player.seen) > REMEMBERED_IDS:
            player.seen.popitem(last=False)

        seat = player.seat
        where = {"table": self.id, "seat": seat, "roll": self.state.roll_number}
        before = self.state
        try:
            match message:
                case messages.PlaceBet():
                    bet = _bet(message.spot)
                    await self._apply(
                        engine.SetBet(seat, bet, message.amount, message.roll), request=message.id
                    )
                    spot = message.spot.model_dump(mode="json")
                    event("bet", **where, spot=spot, amount=message.amount)
                case messages.Working():
                    await self._apply(
                        engine.SetWorking(seat, message.number, message.working, message.roll),
                        request=message.id,
                    )
                    event("working", **where, number=message.number, working=message.working)
                case messages.RollDice():
                    await self._roll(player, message.roll, dice, message.id)
                case messages.Pedantic():
                    await self._apply(engine.SetPedantic(seat, message.on), request=message.id)
                    # Said once, and only if something changed. The name is never logged.
                    if self.state != before:
                        word = "enabled" if message.on else "disabled"
                        self.news = f"Pedantic mode {word} for {player.name}"
                        event("pedantic", **where, on=message.on)
                case messages.Refill():
                    await self._apply(engine.Refill(seat), request=message.id)
                    event("refill", **where)
                case messages.PassDice():
                    await self._apply(engine.PassDice(seat, message.roll), request=message.id)
                    event("passed", **where)
                case messages.Leave():
                    await self._apply(engine.Leave(seat), request=message.id)
                    await self._forget(seat)
                    del self.players[seat]
                    event("left", **where)
        except engine.Rejected as rejected:
            self.counts["rejected"] += 1
            event("rejected", **where, code=rejected.code)
            return messages.Refused(
                type="rejected", id=message.id, code=rejected.code, reason=rejected.reason
            )
        except NotSaved:
            # Nothing changed, so the same request may be sent again and must not be ignored.
            player.seen.pop(message.id, None)
            return messages.Refused(
                type="rejected",
                id=message.id,
                code="not_saved",
                reason="Couldn't save that. Try again.",
            )
        except _StillBetting:
            self.counts["rejected"] += 1
            event("rejected", **where, code="still_betting")
            return messages.Refused(
                type="rejected",
                id=message.id,
                code="still_betting",
                reason="Bets are still going down.",
            )
        # Only chips that actually moved or switched hold the shooter back.
        if isinstance(message, messages.PlaceBet | messages.Working) and self.state != before:
            self.bet_at[seat] = self.clock()
        return None

    async def _apply(
        self, action: engine.Action, *, origin: str = "seat", request: str | None = None
    ) -> engine.Result:
        """The one place a table changes. Decide, write the log, and only then keep the result."""
        result = engine.apply(self.state, action)
        if self.store is not None and result.events:
            await self._write(action, result.events, origin, request)
        self.state = result.state
        if result.events and self.history is not None:
            self.history.append(action)
            if len(self.history) > HISTORY_CAP:
                self.history = None
        return result

    async def _write(
        self,
        action: engine.Action,
        events: tuple[engine.Event, ...],
        origin: str,
        request: str | None,
    ) -> None:
        assert self.store is not None
        body = engine.action_to_json(action)
        assert isinstance(body, dict)
        cause: dict[str, engine.Json] = {
            "id": secrets.token_urlsafe(12),
            "origin": origin,
            "seat": action.player,
            "type": body["type"],
            "body": body,
            "request_id": request,
        }
        entries = [Entry(secrets.token_urlsafe(12), e.type, e.v, cause, e.data) for e in events]
        try:
            await self.store.append(self.id, self.seq, entries)
        except StoreError as error:
            self._failed(error)
        self.seq += len(entries)

    def take_news(self) -> str | None:
        news, self.news = self.news, None
        return news

    def pause_left(self) -> float:
        """Seconds the shooter must still wait because someone else just bet."""
        others = [at for seat, at in self.bet_at.items() if seat != self.state.shooter]
        return max(0.0, max(others) + BET_PAUSE - self.clock()) if others else 0.0

    async def _roll(self, player: Player, roll_number: int, dice: Dice, request: str) -> None:
        before = self.state
        action_for = player.seat
        # Refuse for the usual reasons first, and only then for the pause.
        engine.apply(before, engine.Roll(action_for, 1, 1, roll_number))
        if self.pause_left() > 0:
            raise _StillBetting
        die1, die2 = dice()
        result = await self._apply(
            engine.Roll(action_for, die1, die2, roll_number), request=request
        )
        self.dice = die1, die2
        self.bet_at.clear()
        self.counts["rolls"] += 1
        for other in self.players.values():
            mine = [s for s in result.settlements if s.player == other.seat]
            other.settlements = [
                messages.SettlementView(
                    spot=_spot(s.bet),
                    outcome=s.outcome,
                    amount=s.amount,
                    paid=s.paid,
                    returned=s.returned,
                )
                for s in mine
            ]
            decided = [s for s in mine if s.outcome is not engine.Outcome.MOVED]
            other.net = sum(s.paid - s.collected for s in decided) if decided else None
        # Enough on one line to explain a disputed roll.
        event(
            "roll",
            table=self.id,
            seat=action_for,
            roll=roll_number,
            dice=[die1, die2],
            point_before=before.point,
            point_after=self.state.point,
            bets_before=[
                {"seat": seat, **asdict(bet), "amount": amount}
                for (seat, bet), amount in before.bets.items()
            ],
            working=sorted(before.working),
            settlements=[
                {
                    "seat": s.player,
                    **asdict(s.bet),
                    "outcome": s.outcome,
                    "amount": s.amount,
                    "paid": s.paid,
                    "returned": s.returned,
                }
                for s in result.settlements
            ],
            bankrolls={s.player: s.bankroll for s in self.state.seats},
        )

    # Views

    def replay(self, player: Player, request: str) -> messages.History | messages.Refused:
        """What the table's history is, for one player. Reads only, so it takes no lock: the
        state and the history change together, with nothing awaited between them."""
        if self.history is None:
            return messages.Refused(
                type="rejected",
                id=request,
                code="no_replay",
                reason="This table has gone on too long to replay.",
            )
        event("history", table=self.id, seat=player.seat, actions=len(self.history))
        # The engine's JSON and Pydantic's are the same plain values under two names.
        settings = cast(JsonValue, engine.settings_to_json(self.state.settings))
        actions = cast(list[JsonValue], [engine.action_to_json(a) for a in self.history])
        return messages.History(
            type="history",
            id=request,
            rules_version=engine.RULES_VERSION,
            settings=cast(dict[str, JsonValue], settings),
            actions=cast(list[dict[str, JsonValue]], actions),
            state=engine.canonical_json(engine.state_to_json(self.state)),
        )

    def view(
        self,
        player: Player,
        *,
        ack: str | None = None,
        notice: str | None = None,
        announcement: str | None = None,
    ) -> messages.State:
        state, seat = self.state, player.seat
        mine = state.seat(seat)
        assert mine is not None
        held = [bet for owner, bet in state.bets if owner == seat]
        offered = [
            engine.PASS,
            engine.PASS_ODDS,
            engine.COME,
            *(engine.place(n) for n in engine.POINT_NUMBERS),
        ]
        # Come bets that have moved to a number, and the odds spot behind each.
        for number in engine.POINT_NUMBERS:
            if engine.come(number) in held:
                offered += [engine.come(number), engine.come_odds(number)]

        spots = []
        for bet in offered:
            options = engine.spot_options(state, seat, bet)
            up = bet.kind is engine.BetKind.PLACE and options.amount > 0
            spots.append(
                messages.SpotView(
                    spot=_spot(bet),
                    amount=options.amount,
                    step=options.step,
                    low=options.low,
                    high=options.high,
                    removable=options.removable,
                    working=(seat, bet.number) in state.working if up else None,
                )
            )

        others: dict[engine.Bet, list[str]] = {}
        for owner, bet in state.bets:
            if owner != seat:
                others.setdefault(bet, []).append(owner)

        shooter = state.shooter == seat
        last_roll = None
        if self.dice:
            die1, die2 = self.dice
            last_roll = messages.LastRoll(die1=die1, die2=die2, settlements=player.settlements)

        return messages.State(
            type="state",
            v=messages.VERSION,
            token=player.token,
            table=self.code,
            ref=self.id,
            you=seat,
            notice=notice,
            announcement=announcement,
            ack=ack,
            bankroll=mine.bankroll,
            point=state.point,
            roll=state.roll_number,
            roll_blocked=self._roll_blocked(seat),
            wait_ms=round(self.pause_left() * 1000) if shooter else 0,
            can_refill=mine.bankroll < state.settings.starting_bankroll,
            low_on_chips=mine.bankroll < engine.smallest_bet(state, seat),
            can_pass=shooter and len(state.seats) > 1,
            leave_blocked=_refusal(state, engine.Leave(seat)),
            players=[self._player_view(self.players[s.player], s) for s in state.seats],
            spots=spots,
            others=[
                messages.OthersOnSpot(spot=_spot(bet), seats=seats) for bet, seats in others.items()
            ],
            last_roll=last_roll,
        )

    def _player_view(self, player: Player, seat: engine.Seat) -> messages.PlayerView:
        return messages.PlayerView(
            seat=player.seat,
            name=player.name,
            color=player.color,
            bankroll=seat.bankroll,
            away=player.connection is None,
            shooter=self.state.shooter == player.seat,
            pedantic=seat.pedantic,
            net=player.net,
        )

    def _roll_blocked(self, seat: str) -> str | None:
        shooter = self.state.shooter
        if shooter is not None and shooter != seat:
            return f"{self.players[shooter].name} has the dice."
        # Ask the engine, which is pure: try a roll and throw the result away.
        return _refusal(self.state, engine.Roll(seat, 1, 1, self.state.roll_number))


class _StillBetting(Exception):
    pass


def opening(settings: engine.Settings) -> Entry:
    """The first entry of a room. Its cause is the opening of the table, not an action."""
    opened = engine.table_opened(settings)
    cause: dict[str, engine.Json] = {
        "id": secrets.token_urlsafe(12),
        "origin": "server",
        "seat": None,
        "type": "open_table",
        "body": None,
        "request_id": None,
    }
    return Entry(secrets.token_urlsafe(12), opened.type, opened.v, cause, opened.data)


def _shape(type_: str, v: int, data: dict[str, engine.Json]) -> str:
    return engine.canonical_json({"type": type_, "v": v, "data": data})


def _refusal(state: engine.TableState, action: engine.Action) -> str | None:
    try:
        engine.apply(state, action)
    except engine.Rejected as rejected:
        return rejected.reason
    return None


def _bet(spot: messages.Spot) -> engine.Bet:
    try:
        return engine.Bet(spot.kind, spot.number)
    except ValueError:
        raise engine.Rejected(engine.Rejection.NOT_NOW, "There is no such spot.") from None


def _spot(bet: engine.Bet) -> messages.Spot:
    return messages.Spot(kind=bet.kind, number=bet.number)


class Tables:
    def __init__(
        self,
        *,
        limit: int = 200,
        idle_seconds: float = 12 * 60 * 60,
        clock: Clock = time.monotonic,
        store: EventStore | None = None,
    ) -> None:
        self.store = OffloadedStore(store) if store is not None else None
        """Where rooms are kept. None: memory only."""
        self._opening: dict[str, tuple[asyncio.Lock, int]] = {}
        """A lock for each code being found, restored or made, so a code gets one table. The
        number beside it counts those holding or waiting for it."""
        self.limit = limit
        self.idle_seconds = idle_seconds
        self.clock = clock
        self._by_code: dict[str, Table] = {}
        self.counts: Counter[str] = Counter()
        self.started = clock()
        # Across everyone: new seats are limited, since each takes memory.
        self.joins = Bucket(burst=40, per_second=0.5, clock=clock)

    def __len__(self) -> int:
        return len(self._by_code)

    def __iter__(self) -> Iterator[Table]:
        return iter(list(self._by_code.values()))

    def close(self) -> None:
        if self.store is not None:
            self.store.close()

    async def sit(
        self, code: str | None, token: str | None, name: str
    ) -> tuple[Table, Player, str | None]:
        """Find or make the table and the seat. Returns a notice for the player, if any."""
        code = code or secrets.token_urlsafe(12)
        for _ in range(3):
            async with self._opening_lock(code):
                table = self._by_code.get(code)
                notice = None
                if table is None and self.store is not None:
                    table, notice = await self._restore(code)
                known = bool(table and token and table.by_token(token))
                if table is not None:
                    table.last_seen = self.clock()
                if not known:
                    if not self.joins.allow():
                        raise Busy
                    if table is None:
                        # A link to a table that is gone starts it again under the same code, so
                        # everyone who has the link still meets.
                        if token and notice is None:
                            notice = "The server restarted, so the table has started over."
                        table = await self._create(code)
                    elif token:
                        notice = "Your old seat was given up while you were away."
            assert table is not None
            seated = await table.exclusive(partial(self._seat, table, token, name, notice))
            if seated is not None:
                return seated
        raise Busy

    @asynccontextmanager
    async def _opening_lock(self, code: str) -> AsyncIterator[None]:
        lock, users = self._opening.get(code, (asyncio.Lock(), 0))
        self._opening[code] = lock, users + 1
        try:
            async with lock:
                yield
        finally:
            lock, users = self._opening[code]
            if users == 1:
                del self._opening[code]
            else:
                self._opening[code] = lock, users - 1

    async def _seat(
        self, table: Table, token: str | None, name: str, notice: str | None
    ) -> tuple[Table, Player, str | None] | None:
        """With the table to ourselves: take the seat. None if the table was dropped meanwhile."""
        if self._by_code.get(table.code) is not table:
            return None
        player = table.by_token(token) if token else None
        if player is not None:
            await table.rename(player, name)
            return table, player, None
        try:
            return table, await table.join(name), notice
        except NotSaved:
            raise Busy from None

    async def _create(self, code: str) -> Table:
        self._make_room()
        table = Table(
            code=code,
            id=secrets.token_urlsafe(16),
            clock=self.clock,
            last_seen=self.clock(),
            counts=self.counts,
            store=self.store,
        )
        if self.store is not None:
            first = opening(table.state.settings)
            try:
                await self.store.create_room(table.id, digest(code), [first])
            except StoreError as error:
                self.counts["store_errors"] += 1
                event("store_error", table=table.id, why=type(error).__name__)
                raise Busy from error
            table.seq = 1
        self._by_code[code] = table
        self.counts["tables_created"] += 1
        event("table_created", table=table.id, tables=len(self))
        return table

    async def _restore(self, code: str) -> tuple[Table | None, str | None]:
        """Rebuild a table from the log. A room that cannot be is frozen and starts again."""
        store = self.store
        assert store is not None
        try:
            found = await store.find_room(digest(code))
        except StoreError as error:
            raise self._unreachable(error) from error
        if found is None:
            return None, None
        room = found.room
        self._make_room()
        try:
            table = await self._rebuild(store, room, code)
        except StoreError as error:
            raise self._unreachable(error) from error
        except Unrestorable as why:
            try:
                await store.freeze(room, str(why))
            except StoreError as error:
                raise self._unreachable(error) from error
            self.counts["frozen"] += 1
            event("room_frozen", table=room, why=str(why))
            return None, "That table was played under older rules, so this is a new one."
        self._by_code[code] = table
        self.counts["restored"] += 1
        event("table_restored", table=table.id, seats=len(table.players), seq=table.seq)
        return table, None

    def _unreachable(self, error: StoreError) -> Busy:
        self.counts["store_errors"] += 1
        event("store_error", why=type(error).__name__)
        return Busy()

    async def _rebuild(self, store: OffloadedStore, room: str, code: str) -> Table:
        log = await store.read(room, 0)
        if not log or log[0].type != "crapless.table_opened":
            raise Unrestorable("no table_opened")
        if log[0].data.get("rules_version") != engine.RULES_VERSION:
            raise Unrestorable("rules_version")
        if [e.seq for e in log] != list(range(1, len(log) + 1)):
            raise Unrestorable("gap in the log")
        # One action at a time: its events share a cause, and every logged action was accepted.
        try:
            actions: list[engine.Action] = []
            last = None
            for entry in log[1:]:
                if entry.cause["id"] != last:
                    last = entry.cause["id"]
                    body = entry.cause["body"]
                    assert isinstance(body, dict)
                    actions.append(engine.action_from_json(body))
            settings = log[0].data["settings"]
            assert isinstance(settings, dict)
            # Off the event loop (ADR 0015): a long room is many calls, and the core releases
            # the GIL, so other tables keep moving while this one is rebuilt.
            replayed = await asyncio.to_thread(
                engine.replay, engine.settings_from_json(settings), actions
            )
        except (engine.Diverged, ValueError, KeyError, AssertionError) as error:
            raise Unrestorable(f"replay: {error}") from error
        same = await asyncio.to_thread(
            lambda: (
                [_shape(e.type, e.v, e.data) for e in replayed.events]
                == [_shape(e.type, e.v, e.data) for e in log]
            )
        )
        if not same:
            raise Unrestorable("events differ from the rules")

        table = Table(
            code=code,
            id=room,
            clock=self.clock,
            last_seen=self.clock(),
            counts=self.counts,
            state=replayed.state,
            store=store,
            seq=log[-1].seq,
            history=actions if len(actions) <= HISTORY_CAP else None,
        )
        records = {r.seat: r for r in await store.seats(room)}
        for seat in replayed.state.seats:
            record = records.get(seat.player)
            if record is None:
                raise Unrestorable(f"seat {seat.player} has no record")
            table.players[seat.player] = Player(
                seat.player,
                record.name,
                "",
                record.color,
                away_since=self.clock(),
                token_hash=record.token_hash,
            )
        # Seat ids are never reused, so the next one follows the highest ever given.
        given = (re.fullmatch(r"p(\d+)", str(e.data["seat"])) for e in log if e.type == SEATED)
        table.seats_given = max((int(m[1]) for m in given if m), default=0)
        # What was asked can be asked again after a restart, and changes nothing (spec §5).
        for entry in log[1:]:
            who, request = entry.cause["seat"], entry.cause["request_id"]
            if isinstance(who, str) and isinstance(request, str) and who in table.players:
                seen = table.players[who].seen
                seen[request] = None
                while len(seen) > REMEMBERED_IDS:
                    seen.popitem(last=False)
        return table

    def stats(self) -> dict[str, int]:
        """Totals only: nothing about any one table or player."""
        return {
            "uptime_seconds": int(self.clock() - self.started),
            "tables_open": len(self),
            "players_connected": sum(
                p.connection is not None for table in self for p in table.players.values()
            ),
            **{name: self.counts[name] for name in COUNTED},
        }

    async def tick(self) -> list[Table]:
        """Let every table act on absent players. Returns those that changed."""
        tables = list(self)
        results = await asyncio.gather(*(t.tick() for t in tables), return_exceptions=True)
        changed = [t for t, r in zip(tables, results, strict=True) if r is True]
        for table in changed:
            # Not while something else holds it: a seat may be about to be taken.
            if not table.players and not table.lock.locked():
                self._drop(table)
        for result in results:
            if isinstance(result, BaseException):
                raise result  # After every table has had its turn.
        return changed

    def _drop(self, table: Table) -> None:
        if self._by_code.pop(table.code, None):
            event("table_closed", table=table.id)

    def _make_room(self) -> None:
        """Drop tables nobody has used for a long time, and if full, the longest unused."""
        now = self.clock()
        unused = sorted(
            (t for t in self if t.empty_handed and not t.lock.locked()), key=lambda t: t.last_seen
        )
        for table in unused:
            if now - table.last_seen < self.idle_seconds and len(self) < self.limit:
                break
            self._drop(table)
        if len(self) >= self.limit:
            raise Busy
