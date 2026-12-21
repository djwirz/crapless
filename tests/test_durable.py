"""Rooms that survive a restart (ADR 0012): the store's contract, and invariants 1 to 5 across it.

Nothing here opens a socket. `Tables` and `Table.handle` are driven directly with fixed dice and a
clock the test controls, and a "restart" is a new `Tables` on the same store.
"""

import asyncio
import json
import os
import secrets
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from crapless import engine
from crapless.server import messages
from crapless.server.store import (
    Conflict,
    Entry,
    EventStore,
    MemoryStore,
    OffloadedStore,
    SeatRecord,
    SqliteStore,
    StoreError,
    digest,
)
from crapless.server.store_postgres import PostgresStore
from crapless.server.tables import (
    BET_PAUSE,
    SHOOTER_AWAY,
    Busy,
    Player,
    Table,
    Tables,
    opening,
)

PASS = messages.Spot(kind=engine.BetKind.PASS, number=None)
ROOT = Path(__file__).parent
CODE = "A" * 12 + "bcdefghijkl"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Dice:
    def __init__(self) -> None:
        self.next: list[tuple[int, int]] = []

    def __call__(self) -> tuple[int, int]:
        return self.next.pop(0)


ids = count()


def ask(table: Table, player: Player, dice: Dice, message: str, **fields: Any) -> Any:
    """Send a request as a player would. Returns what `handle` returns: None, or a refusal."""
    fields.setdefault("id", f"m{next(ids)}")
    if message in ("bet", "roll", "pass", "working"):
        fields.setdefault("roll", table.state.roll_number)
    request = messages.client_message.validate_json(json.dumps({"type": message, **fields}))
    assert not isinstance(request, messages.Hello)
    return asyncio.run(table.handle(player, request, dice))


def sit(
    tables: Tables, name: str, token: str | None = None, code: str = CODE
) -> tuple[Table, Player, str | None]:
    table, player, notice = asyncio.run(tables.sit(code, token, name))
    table.connect(player, object())
    return table, player, notice


def bankroll(table: Table, seat: str = "p1") -> int:
    found = table.state.seat(seat)
    assert found is not None
    return found.bankroll


def canon(table: Table) -> str:
    return engine.canonical_json(engine.state_to_json(table.state))


POSTGRES = os.environ.get("CRAPLESS_TEST_DATABASE_URL")
"""A direct (not pooled) Postgres URL, such as a Neon dev branch. Each test has its own schema."""


@pytest.fixture(
    params=[
        "memory",
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(not POSTGRES, reason="CRAPLESS_TEST_DATABASE_URL is not set"),
        ),
    ]
)
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[EventStore]:
    if request.param == "memory":
        yield MemoryStore()
    elif request.param == "sqlite":
        sqlite = SqliteStore(str(tmp_path / "rooms.db"))
        yield sqlite
        sqlite.close()
    else:
        assert POSTGRES
        postgres = PostgresStore(POSTGRES, schema=f"test_{secrets.token_hex(6)}")
        yield postgres
        postgres.drop_schema()
        postgres.close()


def entry(name: str = "seat_joined", **data: Any) -> Entry:
    return Entry(f"e{next(ids)}", f"crapless.{name}", 1, {"id": "c", "seat": None}, data)


# The contract every store keeps


def test_a_room_is_found_by_the_hash_of_its_code_and_holds_its_entries(store: EventStore) -> None:
    store.create_room("r1", digest("code"), [entry("table_opened")])
    room = store.find_room(digest("code"))
    assert room is not None
    assert room.room == "r1"
    assert store.find_room(digest("other")) is None
    store.append("r1", 1, [entry(seat="p1"), entry(seat="p2")])
    assert [e.seq for e in store.read("r1", 0)] == [1, 2, 3]
    assert [e.seq for e in store.read("r1", 2)] == [3]
    assert store.read("r1", 0)[2].data == {"seat": "p2"}
    assert all(e.recorded_at.endswith("Z") for e in store.read("r1", 0))


def test_an_append_that_does_not_follow_is_refused_and_changes_nothing(store: EventStore) -> None:
    store.create_room("r1", digest("code"), [entry("table_opened")])
    for wrong in (0, 2, 5):
        with pytest.raises(Conflict):
            store.append("r1", wrong, [entry()])
    assert len(store.read("r1", 0)) == 1
    store.append("r1", 1, [entry()])
    with pytest.raises(Conflict):
        store.append("r1", 1, [entry()])  # The room has moved on.
    assert len(store.read("r1", 0)) == 2


def test_an_open_room_owns_its_code_until_it_is_frozen(store: EventStore) -> None:
    store.create_room("r1", digest("code"), [entry("table_opened")])
    with pytest.raises(Conflict):
        store.create_room("r2", digest("code"), [entry("table_opened")])
    assert store.find_room(digest("code")) is not None
    store.freeze("r1", "rules_version")
    assert store.find_room(digest("code")) is None
    store.create_room("r2", digest("code"), [entry("table_opened")])
    found = store.find_room(digest("code"))
    assert found is not None
    assert found.room == "r2"
    assert len(store.read("r1", 0)) == 1  # A frozen log is kept.


def test_appending_to_no_room_is_an_error(store: EventStore) -> None:
    with pytest.raises(StoreError):
        store.append("none", 0, [entry()])


def test_seat_records_are_kept_replaced_and_dropped(store: EventStore) -> None:
    store.create_room("r1", digest("code"), [entry("table_opened")])
    store.put_seat("r1", SeatRecord("p1", "Ana", 0, digest("t1")))
    store.put_seat("r1", SeatRecord("p2", "Bo", 1, digest("t2")))
    store.put_seat("r1", SeatRecord("p1", "Anna", 0, digest("t1")))
    assert [(s.seat, s.name) for s in store.seats("r1")] == [("p1", "Anna"), ("p2", "Bo")]
    store.drop_seat("r1", "p1")
    store.drop_seat("r1", "p1")
    assert [s.seat for s in store.seats("r1")] == ["p2"]


def test_a_sqlite_room_is_there_after_the_file_is_reopened(tmp_path: Path) -> None:
    path = str(tmp_path / "rooms.db")
    first = SqliteStore(path)
    first.create_room("r1", digest("code"), [entry("table_opened")])
    first.append("r1", 1, [entry(seat="p1")])
    first.close()
    second = SqliteStore(path)
    assert [e.seq for e in second.read("r1", 0)] == [1, 2]
    assert second.find_room(digest("code")) is not None
    second.close()


@pytest.mark.skipif(not POSTGRES, reason="CRAPLESS_TEST_DATABASE_URL is not set")
def test_postgres_opens_a_new_connection_when_neon_has_closed_the_old_one() -> None:
    assert POSTGRES
    postgres = PostgresStore(POSTGRES, schema=f"test_{secrets.token_hex(6)}")
    try:
        postgres.create_room("r1", digest("code"), [entry("table_opened")])
        assert postgres._local.conn is not None
        postgres._local.conn.close()  # What an idle Neon compute does to a connection.
        assert [e.seq for e in postgres.read("r1", 0)] == [1]
        mine = [entry(seat="p1")]
        postgres.append("r1", 1, mine)
        postgres.append("r1", 1, mine)  # The same write, tried again after a drop: kept once.
        assert [e.seq for e in postgres.read("r1", 0)] == [1, 2]
    finally:
        postgres.drop_schema()
        postgres.close()


# A table across a restart


class World:
    """A server on one file. `restart` throws the server away and starts another on the file."""

    def __init__(self, path: Path, *, postgres: str | None = None) -> None:
        self.path = str(path)
        self.postgres = postgres
        self.schema = f"test_{secrets.token_hex(6)}"
        self.clock = Clock()
        self.dice = Dice()
        self.stores: list[SqliteStore | PostgresStore] = []
        self.open()

    def open(self) -> None:
        if self.postgres:
            self.store: SqliteStore | PostgresStore = PostgresStore(
                self.postgres, schema=self.schema
            )
        else:
            self.store = SqliteStore(self.path, synchronous="OFF")
        self.stores.append(self.store)
        self.tables = Tables(clock=self.clock, store=self.store)

    def restart(self) -> None:
        self.tables.close()
        self.store.close()
        self.open()

    def close(self) -> None:
        self.tables.close()
        for store in self.stores:
            store.close()  # Closing twice is harmless.
        if self.postgres:
            cleaner = PostgresStore(self.postgres, schema=self.schema)
            cleaner.drop_schema()
            cleaner.close()

    def sit(self, name: str, token: str | None = None) -> tuple[Table, Player, str | None]:
        return sit(self.tables, name, token)

    def ask(self, table: Table, player: Player, message: str, **fields: Any) -> Any:
        return ask(table, player, self.dice, message, **fields)

    def room_ids(self) -> list[str]:
        db = sqlite3.connect(self.path)
        try:
            return [row[0] for row in db.execute("SELECT room FROM rooms ORDER BY created_at")]
        finally:
            db.close()


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    w = World(tmp_path / "rooms.db")
    yield w
    w.close()


@pytest.mark.skipif(not POSTGRES, reason="CRAPLESS_TEST_DATABASE_URL is not set")
def test_a_table_comes_back_from_postgres_after_a_restart(tmp_path: Path) -> None:
    w = World(tmp_path / "unused.db", postgres=POSTGRES)
    try:
        table, ana, bo = play_a_little(w)
        before, ref = canon(table), table.id
        w.restart()
        again, ana2, _ = w.sit("Ana", ana.token)
        _, bo2, notice = w.sit("Bo", bo.token)
        assert (again.id, canon(again), ana2.seat, bo2.seat, notice) == (
            ref,
            before,
            "p1",
            "p2",
            None,
        )
        assert w.ask(again, ana2, "bet", spot={"kind": "pass", "number": None}, amount=10) is None
        w.restart()
        third, _, _ = w.sit("Ana", ana.token)
        assert third.state.bets == again.state.bets
        assert [e.seq for e in w.store.read(ref, 0)] == list(
            range(1, len(w.store.read(ref, 0)) + 1)
        )
    finally:
        w.close()


def play_a_little(w: World) -> tuple[Table, Player, Player]:
    table, ana, _ = w.sit("Ana")
    _, bo, _ = sit(w.tables, "Bo", code=table.code)
    assert w.ask(table, ana, "bet", spot={"kind": "pass", "number": None}, amount=10) is None
    assert w.ask(table, bo, "bet", spot={"kind": "place", "number": 6}, amount=12) is None
    w.clock.now += BET_PAUSE + 1
    w.dice.next = [(3, 3)]  # A point of 6. Bo's Place bet is on.
    assert w.ask(table, ana, "roll") is None
    w.dice.next = [(2, 4)]
    w.clock.now += BET_PAUSE + 1
    assert w.ask(table, ana, "roll") is None  # Ana makes her point and Bo's 6 wins.
    return table, ana, bo


def test_a_table_comes_back_after_a_restart_as_it_was(world: World) -> None:
    table, ana, bo = play_a_little(world)
    before, ref, code = canon(table), table.id, table.code
    assert table.state.roll_number == 2
    world.restart()

    again, ana2, notice = world.sit("Ana", ana.token)
    assert (again.id, again.code, canon(again)) == (ref, code, before)
    assert (ana2.seat, notice) == ("p1", None)
    assert ana2.token == ana.token
    _, bo2, bo_notice = world.sit("Bo", bo.token)
    assert (bo2.seat, bo2.color, bo_notice) == ("p2", bo.color, None)
    assert again is not table
    assert world.tables.counts["restored"] == 1
    assert again.state.shooter == "p1"
    # Chips still add up, and a new player gets a new seat.
    _, cy, _ = world.sit("Cy", None)
    assert cy.seat == "p3"
    assert world.room_ids() == [ref]


def test_a_repeated_request_changes_nothing_after_a_restart(world: World) -> None:
    table, ana, _ = world.sit("Ana")
    spot = {"kind": "pass", "number": None}
    assert world.ask(table, ana, "bet", spot=spot, amount=10, id="once") is None
    stored = len(world.store.read(table.id, 0))
    world.restart()
    again, ana2, _ = world.sit("Ana", ana.token)
    assert world.ask(again, ana2, "bet", spot=spot, amount=10, id="once") is None
    assert len(world.store.read(again.id, 0)) == stored
    assert again.state.bets == table.state.bets
    # A new id is a new request: setting the same total changes nothing and appends nothing.
    assert world.ask(again, ana2, "bet", spot=spot, amount=10) is None
    assert len(world.store.read(again.id, 0)) == stored


def test_a_stranger_does_not_get_a_restored_seat(world: World) -> None:
    _, ana, _ = world.sit("Ana")
    world.restart()
    again, intruder, notice = world.sit("Mal", "not-her-token")
    assert intruder.seat == "p2"
    assert notice == "Your old seat was given up while you were away."
    assert again.by_token(ana.token) is not None
    assert [p.name for p in again.players.values()] == ["Ana", "Mal"]


def test_leaving_survives_a_restart(world: World) -> None:
    table, ana, _ = world.sit("Ana")
    _, bo, _ = sit(world.tables, "Bo", code=table.code)
    assert world.ask(table, bo, "leave") is None
    world.restart()
    again, _, _ = world.sit("Ana", ana.token)
    assert [s.player for s in again.state.seats] == ["p1"]
    assert [p.seat for p in again.players.values()] == ["p1"]
    _, cy, _ = world.sit("Cy")
    assert cy.seat == "p3"  # Seat ids are never reused.


def test_dice_passed_after_an_absence_are_kept_and_say_who_did_it(world: World) -> None:
    table, ana, _ = world.sit("Ana")
    _, bo, _ = sit(world.tables, "Bo", code=table.code)
    world.restart()
    again, ana2, _ = world.sit("Ana", ana.token)
    bo2 = again.by_token(bo.token)
    assert bo2 is not None
    world.clock.now += SHOOTER_AWAY + 1
    again.disconnect(ana2, again.players["p1"].connection or object())  # Ana drops again.
    again.connect(bo2, object())
    assert (
        asyncio.run(again.tick()) is False
    )  # Ana was never marked away: she has not yet been seen.
    ana2.away_since = world.clock.now - SHOOTER_AWAY - 1
    ana2.connection = None
    assert asyncio.run(again.tick()) is True
    assert again.state.shooter == "p2"
    last = [e for e in world.store.read(again.id, 0) if e.type == "crapless.shooter_changed"][-1]
    assert last.cause["origin"] == "server"
    assert last.cause["type"] == "pass_dice"
    world.restart()
    third, _, _ = world.sit("Bo", bo.token)
    assert third.state.shooter == "p2"


def test_a_seat_left_a_long_time_is_given_up_and_logged_as_the_server(world: World) -> None:
    table, ana, _ = world.sit("Ana")
    table.disconnect(ana, ana.connection or object())
    world.clock.now += 10_000
    asyncio.run(table.tick())
    assert not table.players
    assert world.store.seats(table.id) == []
    left = [e for e in world.store.read(table.id, 0) if e.type == "crapless.seat_left"]
    assert [e.cause["origin"] for e in left] == ["server"]


# What the log holds and what it does not


def test_no_token_code_or_name_is_in_the_log_or_the_files(world: World, tmp_path: Path) -> None:
    table, ana, _ = world.sit("Zebedee")
    world.ask(table, ana, "bet", spot={"kind": "pass", "number": None}, amount=10)
    world.dice.next = [(3, 4)]
    world.clock.now += 5
    world.ask(table, ana, "roll")
    world.store.close()
    world.open()
    db = sqlite3.connect(world.path)
    texts = []
    for name in ("rooms", "events"):
        rows = db.execute(f"SELECT * FROM {name}").fetchall()
        texts.append(json.dumps(rows))
    seats = db.execute("SELECT * FROM seats").fetchall()
    db.close()
    text = " ".join(texts)
    assert ana.token not in text and table.code not in text and "Zebedee" not in text
    assert table.id in text
    assert ana.token not in json.dumps(seats) and table.code not in json.dumps(seats)
    assert ana.token_hash in json.dumps(seats)
    for path in Path(world.path).parent.glob("rooms.db*"):
        raw = path.read_bytes()
        assert ana.token.encode() not in raw
        assert table.code.encode() not in raw


def test_the_room_id_is_random_long_and_not_the_code(world: World) -> None:
    table, _, _ = world.sit("Ana")
    other, _, _ = sit(world.tables, "Bo", code="B" * 23)
    assert len(table.id) >= 22 and table.id != table.code != other.id
    assert table.id != other.id


# A store that fails: invariant 1, nothing changes unless it was kept


class Flaky:
    """A store that fails on chosen appends and otherwise is the memory store."""

    def __init__(self) -> None:
        self.inner = MemoryStore()
        self.fail_from: int | None = None
        self.appends = 0

    def append(self, room: str, expected_seq: int, entries: list[Entry]) -> None:
        self.appends += 1
        if self.fail_from is not None and self.appends >= self.fail_from:
            raise StoreError("disk full")
        self.inner.append(room, expected_seq, entries)

    def __getattr__(self, name: str) -> Callable[..., Any]:
        return getattr(self.inner, name)  # type: ignore[no-any-return]


def test_a_failed_write_changes_nothing_and_the_same_request_can_be_sent_again() -> None:
    flaky, dice, clock = Flaky(), Dice(), Clock()
    tables = Tables(clock=clock, store=flaky)
    table, ana, _ = sit(tables, "Ana")
    spot = {"kind": "pass", "number": None}
    flaky.fail_from = flaky.appends + 1
    before, kept = canon(table), len(flaky.inner.read(table.id, 0))
    refused = ask(table, ana, dice, "bet", spot=spot, amount=10, id="same")
    assert refused is not None and refused.code == "not_saved"
    assert (canon(table), len(flaky.inner.read(table.id, 0))) == (before, kept)
    assert tables.counts["store_errors"] == 1
    flaky.fail_from = None
    assert ask(table, ana, dice, "bet", spot=spot, amount=10, id="same") is None
    assert table.state.bets[("p1", engine.PASS)] == 10
    assert len(flaky.inner.read(table.id, 0)) == kept + 1


def test_a_roll_whose_write_fails_is_not_settled_and_the_bet_stays() -> None:
    flaky, dice, clock = Flaky(), Dice(), Clock()
    tables = Tables(clock=clock, store=flaky)
    table, ana, _ = sit(tables, "Ana")
    ask(table, ana, dice, "bet", spot={"kind": "pass", "number": None}, amount=10)
    clock.now += 5
    dice.next = [(3, 4), (3, 4)]
    flaky.fail_from = flaky.appends + 1
    refused = ask(table, ana, dice, "roll")
    assert refused is not None and refused.code == "not_saved"
    assert table.state.roll_number == 0 and bankroll(table) == 990
    flaky.fail_from = None
    assert ask(table, ana, dice, "roll") is None
    assert bankroll(table) == 1010


def test_a_join_that_cannot_be_kept_is_refused_with_busy() -> None:
    flaky = Flaky()
    tables = Tables(clock=Clock(), store=flaky)
    sit(tables, "Ana")
    flaky.fail_from = flaky.appends + 1
    with pytest.raises(Busy):
        asyncio.run(tables.sit(CODE, None, "Bo"))
    table = next(iter(tables))
    assert [p.seat for p in table.players.values()] == ["p1"]
    assert [s.player for s in table.state.seats] == ["p1"]


def test_a_store_that_is_down_when_a_table_is_opened_gives_busy() -> None:
    class Down(MemoryStore):
        def create_room(self, room: str, code_hash: str, entries: list[Entry]) -> None:
            raise StoreError("down")

    tables = Tables(clock=Clock(), store=Down())
    with pytest.raises(Busy):
        asyncio.run(tables.sit(None, None, "Ana"))
    assert len(tables) == 0


def test_a_room_that_has_moved_on_elsewhere_refuses_writes() -> None:
    store, dice, clock = MemoryStore(), Dice(), Clock()
    tables = Tables(clock=clock, store=store)
    table, ana, _ = sit(tables, "Ana")
    store.append(table.id, table.seq, [entry("seat_joined", seat="elsewhere")])  # Another writer.
    refused = ask(table, ana, dice, "bet", spot={"kind": "pass", "number": None}, amount=10)
    assert refused is not None and refused.code == "not_saved"
    assert not table.state.bets


# Rooms that cannot be rebuilt are frozen, and the link starts a new one


def test_a_room_from_other_rules_is_frozen_and_its_link_opens_a_new_room(world: World) -> None:
    table = play_a_little(world)[0]
    old = table.id
    world.store.close()
    db = sqlite3.connect(world.path)
    row = db.execute("SELECT data FROM events WHERE room = ? AND seq = 1", (old,)).fetchone()
    data = json.loads(row[0])
    data["rules_version"] = engine.RULES_VERSION + 1
    db.execute("UPDATE events SET data = ? WHERE room = ? AND seq = 1", (json.dumps(data), old))
    db.commit()
    db.close()
    world.open()

    new, ana2, notice = world.sit("Ana", "an old token")
    assert notice == "That table was played under older rules, so this is a new one."
    assert new.id != old and new.code == CODE
    assert [s.player for s in new.state.seats] == ["p1"]
    assert new.state.roll_number == 0
    assert world.tables.counts["frozen"] == 1
    assert ana2.seat == "p1"
    assert world.room_ids() == [old, new.id]
    # The old log is kept, read-only, and the new room is what the code opens from now on.
    assert len(world.store.read(old, 0)) > 1
    found = world.store.find_room(digest(CODE))
    assert found is not None and found.room == new.id
    world.restart()
    again, _, no_notice = world.sit("Ana", ana2.token)
    assert (again.id, no_notice) == (new.id, None)


@pytest.mark.parametrize("tamper", ["die", "event_removed", "unknown_action", "no_seat_record"])
def test_a_log_that_does_not_replay_to_its_own_events_is_frozen(world: World, tamper: str) -> None:
    table, _, _ = play_a_little(world)
    world.store.close()
    db = sqlite3.connect(world.path)
    if tamper == "die":
        row = db.execute(
            "SELECT seq, data FROM events WHERE type = 'crapless.dice_rolled' LIMIT 1"
        ).fetchone()
        data = json.loads(row[1])
        data["total"] += 1
        db.execute("UPDATE events SET data = ? WHERE seq = ?", (json.dumps(data), row[0]))
    elif tamper == "event_removed":
        db.execute("DELETE FROM events WHERE type = 'crapless.point_changed'")
    elif tamper == "unknown_action":
        db.execute(
            "UPDATE events SET cause = json_set(cause, '$.body.type', 'cheat') WHERE seq = 2"
        )
    else:
        db.execute("DELETE FROM seats WHERE seat = 'p2'")
    db.commit()
    db.close()
    world.open()
    new, _, notice = world.sit("Ana", None)
    assert notice is not None and new.id != table.id
    assert world.tables.counts["frozen"] == 1
    assert world.tables.counts["errors"] == 0


def test_a_code_that_was_never_a_room_just_opens_one(world: World) -> None:
    table, _, notice = world.sit("Ana")
    assert notice is None
    assert world.tables.counts["frozen"] == world.tables.counts["restored"] == 0
    assert world.store.find_room(digest(table.code)) is not None


def test_a_store_that_is_down_on_restore_gives_busy_and_freezes_nothing(world: World) -> None:
    table, _, _ = world.sit("Ana")
    world.restart()
    world.store.close()  # Every call now fails.
    with pytest.raises(Busy):
        asyncio.run(world.tables.sit(table.code, None, "Ana"))
    assert world.tables.counts["frozen"] == 0
    world.open()
    again, _, _ = world.sit("Ana", None)
    assert again.id == table.id


# Golden scenarios, kept and rebuilt (invariant 4: every bet pays what the rules say)

SCENARIOS = sorted((ROOT / "golden" / "scenarios").glob("*.json"))


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
def test_golden_scenarios_rebuild_to_the_traces_final_state(path: Path, world: World) -> None:
    scenario = json.loads(path.read_text())
    trace = json.loads((ROOT / "golden" / "traces" / path.name).read_text())
    cfg = engine.settings_from_json(scenario["settings"])
    table = Table(
        code=CODE,
        id="golden",
        clock=world.clock,
        last_seen=0,
        state=engine.new_table(cfg),
        store=OffloadedStore(world.store),
        seq=1,
    )
    world.store.create_room("golden", digest(CODE), [opening(cfg)])
    for step in trace["steps"]:
        action = engine.action_from_json(step["action"])
        try:
            asyncio.run(table._apply(action))
        except engine.Rejected:
            assert step["result"] == "rejected"
            continue
        assert step["result"] == "accepted"
        if isinstance(action, engine.Join):
            world.store.put_seat("golden", SeatRecord(action.player, action.player, 0, "x"))
        if isinstance(action, engine.Leave):
            world.store.drop_seat("golden", action.player)
    world.restart()
    assert world.tables.store is not None
    rebuilt = asyncio.run(world.tables._rebuild(world.tables.store, "golden", CODE))
    expected = trace["steps"][-1]["state"]
    got = engine.state_to_json(rebuilt.state)
    assert {k: v for k, v in got.items() if k != "settings"} == expected
    events = [(e.type, e.v, e.data) for step in trace["steps"] for e in map(_event, step["events"])]
    stored = [(e.type, e.v, e.data) for e in world.store.read("golden", 1)]
    assert stored == events


def _event(e: dict[str, Any]) -> engine.Event:
    return engine.Event(e["type"], e["v"], e["data"])


# Invariants 1 to 5 across random restarts

PLAYERS = ["Ana", "Bo", "Cy"]
SPOTS = st.sampled_from(
    [
        {"kind": "pass", "number": None},
        {"kind": "pass_odds", "number": None},
        {"kind": "come", "number": None},
        {"kind": "place", "number": 6},
        {"kind": "place", "number": 8},
        {"kind": "place", "number": 4},
    ]
)


class Restarting(RuleBasedStateMachine):
    """The real tables, a real file, and now and then a restart in the middle."""

    @initialize()
    def start(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.world = World(Path(self.dir.name) / "rooms.db")
        self.seen_seq = 0
        self.issued = 0
        self.house = 0
        self.tokens: dict[str, str] = {}
        self.accepted: list[tuple[str, dict[str, Any]]] = []
        self.table: Table | None = None
        self.join("Ana")
        self.join("Bo")

    def teardown(self) -> None:
        self.world.close()
        self.dir.cleanup()

    def current(self) -> Table:
        assert self.table is not None
        return self.table

    def player(self, name: str) -> Player | None:
        token = self.tokens.get(name)
        return self.current().by_token(token) if token else None

    def settle_books(self) -> None:
        """Read what the log gained since the last look and keep the books from it."""
        for stored in self.world.store.read(self.current().id, self.seen_seq):
            self.seen_seq = stored.seq
            data: Any = stored.data
            match stored.type:
                case "crapless.seat_joined":
                    self.issued += data["bankroll"]
                case "crapless.bankroll_refilled":
                    self.issued += data["to"] - data["from"]
                case "crapless.seat_left":
                    self.issued -= data["bankroll"] + sum(b["amount"] for b in data["bets"])
                case "crapless.bet_settled":
                    self.house += data["paid"] - (
                        data["amount"] if data["outcome"] == "lose" else 0
                    )

    def check(self) -> None:
        table = self.current()
        self.settle_books()
        state = table.state
        chips = sum(s.bankroll for s in state.seats) + sum(state.bets.values())
        assert chips == self.issued + self.house  # Invariant 2
        shooters = [p for p in state.seats if state.shooter == p.player]
        assert len(shooters) == (1 if state.seats else 0)  # Invariant 5
        # Invariant 3: each roll is numbered once, and settles each bet at most once.
        log = self.world.store.read(table.id, 0)
        numbers = [e.data["roll_number"] for e in log if e.type == "crapless.dice_rolled"]
        assert numbers == list(range(len(numbers)))
        settled: set[tuple[object, str]] = set()
        number: object = -1
        for e in log:
            if e.type == "crapless.dice_rolled":
                number = e.data["roll_number"]
            if e.type == "crapless.bet_settled":
                key = (number, engine.canonical_json({"s": e.data["seat"], "b": e.data["bet"]}))
                assert key not in settled
                settled.add(key)
        # Invariant 4 and the log agree: what is stored is what the rules derive.
        actions = []
        last = None
        for e in (
            self.world.store.read(table.id, 1)[1:] if False else self.world.store.read(table.id, 1)
        ):
            if e.cause["id"] != last:
                last = e.cause["id"]
                body = e.cause["body"]
                assert isinstance(body, dict)
                actions.append(engine.action_from_json(body))
        replayed = engine.replay(state.settings, actions)
        assert replayed.state == state
        assert [(e.type, e.data) for e in replayed.events] == [
            (e.type, e.data) for e in self.world.store.read(table.id, 0)
        ]

    @invariant()
    def invariants_hold(self) -> None:
        if hasattr(self, "world") and self.table is not None:
            self.check()

    @rule(name=st.sampled_from(PLAYERS))
    def join(self, name: str) -> None:
        if name in self.tokens and self.player(name) is not None:
            return
        try:
            table, player, _ = (
                self.world.sit(name, None)
                if self.table is None
                else sit(self.world.tables, name, None, self.table.code)
            )
        except Busy:
            return
        self.table = table
        self.tokens[name] = player.token

    @rule(name=st.sampled_from(PLAYERS), spot=SPOTS, amount=st.sampled_from([0, 5, 10, 12, 30]))
    def bet(self, name: str, spot: dict[str, Any], amount: int) -> None:
        if (player := self.player(name)) is not None:
            self.world.ask(self.current(), player, "bet", spot=spot, amount=amount)

    @rule(name=st.sampled_from(PLAYERS), d1=st.integers(1, 6), d2=st.integers(1, 6))
    def roll(self, name: str, d1: int, d2: int) -> None:
        if (player := self.player(name)) is not None:
            self.world.clock.now += BET_PAUSE + 1
            self.world.dice.next = [(d1, d2)]
            self.world.ask(self.current(), player, "roll")

    @rule(name=st.sampled_from(PLAYERS))
    def refill(self, name: str) -> None:
        if (player := self.player(name)) is not None:
            self.world.ask(self.current(), player, "refill")

    @rule(name=st.sampled_from(PLAYERS))
    def pass_the_dice(self, name: str) -> None:
        if (player := self.player(name)) is not None:
            self.world.ask(self.current(), player, "pass")

    @rule(name=st.sampled_from(PLAYERS))
    def leave(self, name: str) -> None:
        if (player := self.player(name)) is not None:
            self.world.ask(self.current(), player, "leave")
            if player.seat not in self.current().players:  # A locked bet refuses a leave.
                del self.tokens[name]

    @rule()
    def restart(self) -> None:
        table = self.current()
        before, ref = canon(table), table.id
        self.world.restart()
        reached = None
        for name, token in list(self.tokens.items()):
            got, player, notice = self.world.sit(name, token)
            assert notice is None and player.token == token
            reached = got
        if reached is None:
            # Everyone had left: the room is still there, and the next join finds it.
            reached, _, _ = self.world.sit("Zed", None)
            zed = next(p for p in reached.players.values() if p.name == "Zed")
            self.tokens["Zed"] = zed.token
            self.seen_seq = 0
            self.issued = self.house = 0
            self.table = reached
            self.settle_books()
            return
        assert reached.id == ref and canon(reached) == before
        self.table = reached
        assert self.world.tables.counts["restored"] >= 1


TestRestarting = Restarting.TestCase
TestRestarting.settings = settings(
    max_examples=40,
    stateful_step_count=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
