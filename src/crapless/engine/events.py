"""Events: what an accepted action did, derived from `apply`'s result (ADR 0011).

Nothing here decides anything. `apply` stays the one function that decides state; these are
facts read off its result, in a fixed order, for the log and for a second implementation to match.
The wrapper the room runtime adds (id, room, seq, cause) is not part of an `Event`.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from crapless.engine.actions import (
    Action,
    Join,
    Leave,
    PassDice,
    Refill,
    Roll,
    SetBet,
    SetPedantic,
    SetWorking,
)
from crapless.engine.apply import apply, new_table
from crapless.engine.canonical import Json, bet_to_json, settings_to_json, spot_key
from crapless.engine.model import Rejected, Result, TableState
from crapless.engine.settings import Settings

RULES_VERSION = 1
"""Raised when a rule change alters what a past action sequence does (ADR 0011)."""

PREFIX = "crapless."


@dataclass(frozen=True)
class Event:
    type: str
    """`crapless.<name>`."""
    v: int
    """The version of this type. A change to its fields is a new version."""
    data: dict[str, Json]


class Diverged(Exception):
    """A logged action the engine now refuses: the log and the rules no longer agree."""


@dataclass(frozen=True)
class Replayed:
    state: TableState
    events: tuple[Event, ...]
    """Starts with `table_opened`."""


def _event(name: str, **data: Json) -> Event:
    return Event(PREFIX + name, 1, dict(data))


def table_opened(settings: Settings) -> Event:
    """The first entry of a room. Its cause is the opening of the table, not an action."""
    return _event("table_opened", settings=settings_to_json(settings), rules_version=RULES_VERSION)


def derive_events(before: TableState, action: Action, result: Result) -> tuple[Event, ...]:
    """The events of one accepted action. An accepted action that changed nothing has none."""
    after = result.state
    if after == before and not result.settlements:
        return ()

    events: list[Event] = []
    match action:
        case Join(player):
            seat = after.seat(player)
            assert seat
            events.append(_event("seat_joined", seat=player, bankroll=seat.bankroll))
        case Leave(player):
            seat = before.seat(player)
            assert seat
            taken = sorted(
                ((b, amount) for (p, b), amount in before.bets.items() if p == player),
                key=lambda item: spot_key(item[0]),
            )
            events.append(
                _event(
                    "seat_left",
                    seat=player,
                    bankroll=seat.bankroll,
                    bets=[{"bet": bet_to_json(b), "amount": amount} for b, amount in taken],
                )
            )
        case Refill(player):
            old, new = before.seat(player), after.seat(player)
            assert old and new
            events.append(
                _event(
                    "bankroll_refilled", seat=player, **{"from": old.bankroll, "to": new.bankroll}
                )
            )
        case SetPedantic(player, on):
            events.append(_event("pedantic_set", seat=player, on=on))
        case SetBet(player, bet):
            events.append(
                _event(
                    "bet_set",
                    seat=player,
                    bet=bet_to_json(bet),
                    **{"from": before.bet(player, bet), "to": after.bet(player, bet)},
                )
            )
        case SetWorking(player, number, working):
            events.append(_event("working_set", seat=player, number=number, working=working))
        case PassDice():
            pass
        case Roll(player, die1, die2, roll_number):
            events.append(
                _event(
                    "dice_rolled",
                    seat=player,
                    die1=die1,
                    die2=die2,
                    total=die1 + die2,
                    roll_number=roll_number,
                )
            )
            order = {seat.player: index for index, seat in enumerate(before.seats)}
            for s in sorted(result.settlements, key=lambda s: (order[s.player], spot_key(s.bet))):
                events.append(
                    _event(
                        "bet_settled",
                        seat=s.player,
                        bet=bet_to_json(s.bet),
                        outcome=str(s.outcome),
                        amount=s.amount,
                        paid=s.paid,
                        returned=s.returned,
                    )
                )

    if before.point != after.point:
        events.append(_event("point_changed", **{"from": before.point, "to": after.point}))
    if before.shooter != after.shooter:
        events.append(_event("shooter_changed", **{"from": before.shooter, "to": after.shooter}))
    return tuple(events)


def replay(settings: Settings, actions: Iterable[Action]) -> Replayed:
    """Rebuild a table from its logged actions, with the events they derive.

    Raises `Diverged` if an action is refused: a log holds only accepted actions.
    """
    state = new_table(settings)
    events = [table_opened(settings)]
    for action in actions:
        try:
            result = apply(state, action)
        except Rejected as rejected:
            raise Diverged(f"{action} is refused: {rejected.code}") from rejected
        events.extend(derive_events(state, action, result))
        state = result.state
    return Replayed(state, tuple(events))
