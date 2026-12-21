"""A reference core: the Python engine behind the boundary a Rust core will have.

Everything crosses as JSON text (docs/core-boundary.md). This is the only place Python's own
types meet the JSON, so the rest of the suite can drive any core through `core_adapter`.
It reaches the engine by its submodules, so `core_adapter.install` cannot replace what it calls.

It also reads strictly (ADR 0016): the engine trusts its callers and raises on bad input, but a
core that crosses a language boundary must turn bad input into an answer. `malformed` is input
that is not valid JSON or not the right shape or holds a number outside the bounds; `bad_settings`
is settings that parse but break the limits `Settings` checks. Both exist only here, at the
boundary, not in `Rejection`.
"""

import json
from collections.abc import Callable, Mapping

from crapless.engine.actions import Action
from crapless.engine.apply import apply, new_table
from crapless.engine.canonical import (
    Json,
    action_from_json,
    canonical_json,
    settings_from_json,
    spot_options_to_json,
    state_from_json,
    state_to_json,
)
from crapless.engine.events import derive_events
from crapless.engine.model import POINT_NUMBERS, Bet, BetKind, Rejected, TableState
from crapless.engine.settings import Settings
from crapless.engine.spots import smallest_bet, spot_options

MAX_SAFE = 2**53 - 1
"""JavaScript's largest safe integer: every integer on the boundary lies within it (ADR 0016)."""
MAX_CHIPS = 10**9
"""Chip amounts and limits in settings are at most this, so that sums cannot overflow i64."""


class Malformed(Exception):
    """Input that is not valid JSON, not the right shape, or holds a number out of bounds."""


class BadSettings(Exception):
    """Settings that parse but break a limit `Settings` checks."""


def _int(value: object) -> bool:
    return type(value) is int


def _load(text: str) -> Json:
    def pairs(items: list[tuple[str, Json]]) -> dict[str, Json]:
        found: dict[str, Json] = {}
        for key, value in items:
            if key in found:
                raise Malformed(f"duplicate key {key!r}")
            found[key] = value
        return found

    def whole(digits: str) -> int:
        number = int(digits)
        if abs(number) > MAX_SAFE:
            raise Malformed("an integer is outside +-(2^53 - 1)")
        return number

    def constant(name: str) -> Json:
        raise Malformed(f"{name} is not JSON")

    try:
        loaded: Json = json.loads(
            text, object_pairs_hook=pairs, parse_int=whole, parse_constant=constant
        )
    except (ValueError, RecursionError) as error:
        if isinstance(error, Malformed):
            raise
        raise Malformed(f"not valid JSON: {error}") from error
    return loaded


def _object(value: Json, what: str, keys: tuple[str, ...]) -> dict[str, Json]:
    if not isinstance(value, dict):
        raise Malformed(f"{what} must be an object")
    if set(value) != set(keys):
        raise Malformed(f"{what} must have exactly the fields {', '.join(keys)}")
    return value


def _list(value: Json, what: str) -> list[Json]:
    if not isinstance(value, list):
        raise Malformed(f"{what} must be a list")
    return value


def _text(value: Json, what: str) -> str:
    if not isinstance(value, str):
        raise Malformed(f"{what} must be text")
    return value


def _whole(value: Json, what: str) -> int:
    if not _int(value):
        raise Malformed(f"{what} must be a whole number")
    assert isinstance(value, int)
    return value


def _flag(value: Json, what: str) -> bool:
    if not isinstance(value, bool):
        raise Malformed(f"{what} must be true or false")
    return value


def _bet(value: Json) -> Bet:
    fields = _object(value, "a bet", ("kind", "number"))
    kind, number = fields["kind"], fields["number"]
    if kind not in {str(k) for k in BetKind}:
        raise Malformed(f"no bet kind {kind!r}")
    at = None if number is None else _whole(number, "a bet's number")
    try:
        return Bet(BetKind(str(kind)), at)
    except ValueError as error:
        raise Malformed(str(error)) from error


def _settings(value: Json) -> Settings:
    """Settings as the boundary reads them. Raises `BadSettings` for a limit `Settings` checks."""
    fields = _object(
        value,
        "settings",
        (
            "min_bet",
            "pedantic_place_min",
            "max_bet",
            "odds_multiple",
            "place_pays",
            "come_odds_on_come_out",
            "starting_bankroll",
        ),
    )
    for name in ("min_bet", "pedantic_place_min", "max_bet", "odds_multiple", "starting_bankroll"):
        if _whole(fields[name], name) > MAX_CHIPS:
            raise Malformed(f"{name} is above {MAX_CHIPS}")
    _flag(fields["come_odds_on_come_out"], "come_odds_on_come_out")
    pays = fields["place_pays"]
    if not isinstance(pays, dict):
        raise Malformed("place_pays must be an object")
    for key, pair in pays.items():
        if not key.isdigit() or str(int(key)) != key:
            raise Malformed(f"place_pays has a bad number {key!r}")
        parts = _list(pair, "a place pay")
        if len(parts) != 2:
            raise Malformed("a place pay must be [numerator, denominator]")
        _whole(parts[0], "a place pay")
        if _whole(parts[1], "a place pay") == 0:
            raise Malformed("a place pay cannot have 0 as its denominator")
    try:
        return settings_from_json(fields)
    except ValueError as error:
        raise BadSettings(str(error)) from error


def _table(value: Json) -> TableState:
    fields = _object(
        value,
        "a state",
        ("settings", "seats", "shooter", "point", "roll_number", "bets", "working"),
    )
    try:
        _settings(fields["settings"])
    except BadSettings as error:
        raise Malformed(f"the state holds bad settings: {error}") from error
    players: list[str] = []
    for seat in _list(fields["seats"], "seats"):
        entry = _object(seat, "a seat", ("player", "bankroll", "pedantic"))
        player = _text(entry["player"], "a seat's player")
        if player in players:
            raise Malformed(f"{player!r} has two seats")
        players.append(player)
        _whole(entry["bankroll"], "a bankroll")
        _flag(entry["pedantic"], "pedantic")
    shooter = fields["shooter"]
    if shooter is not None and _text(shooter, "the shooter") not in players:
        raise Malformed("the shooter has no seat")
    point = fields["point"]
    if point is not None and _whole(point, "the point") not in POINT_NUMBERS:
        raise Malformed("the point must be null or a point number")
    _whole(fields["roll_number"], "roll_number")
    spots: set[tuple[str, Bet]] = set()
    for entry_json in _list(fields["bets"], "bets"):
        entry = _object(entry_json, "a bet entry", ("seat", "bet", "amount"))
        player = _text(entry["seat"], "a bet's seat")
        if player not in players:
            raise Malformed(f"a bet belongs to {player!r}, who has no seat")
        spot = (player, _bet(entry["bet"]))
        if spot in spots:
            raise Malformed("a spot is listed twice")
        spots.add(spot)
        _whole(entry["amount"], "a bet's amount")
    for pair in _list(fields["working"], "working"):
        parts = _list(pair, "a working entry")
        if len(parts) != 2 or _text(parts[0], "a working player") not in players:
            raise Malformed("a working entry must be [a seated player, a number]")
        _whole(parts[1], "a working number")
    return state_from_json(fields)


def _action(value: Json) -> Action:
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        raise Malformed("an action must be an object with a type")
    shapes: Mapping[str, tuple[str, ...]] = {
        "join": ("type", "player"),
        "leave": ("type", "player"),
        "refill": ("type", "player"),
        "set_pedantic": ("type", "player", "on"),
        "set_bet": ("type", "player", "bet", "amount", "roll_number"),
        "set_working": ("type", "player", "number", "working", "roll_number"),
        "pass_dice": ("type", "player", "roll_number"),
        "roll": ("type", "player", "die1", "die2", "roll_number"),
    }
    kind = str(value["type"])
    if kind not in shapes:
        raise Malformed(f"unknown action type {kind!r}")
    fields = _object(value, "an action", shapes[kind])
    _text(fields["player"], "a player")
    if "on" in fields:
        _flag(fields["on"], "on")
    if "working" in fields:
        _flag(fields["working"], "working")
    for name in ("number", "roll_number"):
        if name in fields:
            _whole(fields[name], name)
    if "bet" in fields:
        _bet(fields["bet"])
    # An amount or a die is not checked here: the rules refuse a wrong one (`bad_amount`,
    # `bad_dice`), so a float, string, bool or null reaches them.
    return action_from_json(fields)


def _refusal(rejected: Rejected) -> str:
    return _refuse(str(rejected.code), rejected.reason)


def _refuse(code: str, reason: str) -> str:
    return canonical_json({"ok": False, "code": code, "reason": reason})


def _guarded(call: Callable[[], str]) -> str:
    """Answer in JSON whatever the input: a rule's refusal, `malformed` or `bad_settings`."""
    try:
        return call()
    except Malformed as error:
        return _refuse("malformed", str(error))
    except BadSettings as error:
        return _refuse("bad_settings", str(error))
    except Rejected as rejected:
        return _refusal(rejected)


def new_game_json(settings: str) -> str:
    return _guarded(lambda: canonical_json(state_to_json(new_table(_settings(_load(settings))))))


def apply_json(state: str, action: str) -> str:
    def run() -> str:
        before = _table(_load(state))
        do: Action = _action(_load(action))
        result = apply(before, do)
        events: list[Json] = [
            {"type": e.type, "v": e.v, "data": e.data} for e in derive_events(before, do, result)
        ]
        return canonical_json({"ok": True, "state": state_to_json(result.state), "events": events})

    return _guarded(run)


def spot_options_json(state: str, player: str, bet: str) -> str:
    def run() -> str:
        options = spot_options(_table(_load(state)), player, _bet(_load(bet)))
        return canonical_json({"ok": True, "options": spot_options_to_json(options)})

    return _guarded(run)


def smallest_bet_json(state: str, player: str) -> str:
    return _guarded(lambda: json.dumps(smallest_bet(_table(_load(state)), player)))
