"""Lets the tests and the server drive any core that offers the boundary (docs/core-boundary.md).

`make` wraps a core module in functions with the engine's own signatures: they write the state
and action as JSON text, call the core once, and rebuild Python's types from the answer.
`install` swaps them in for `crapless.engine.apply` and the rest, which is what the tests and the
server call. `make_shadow` is the same four functions answering from the Python engine while
checking the core's text against it (ADR 0018).
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import crapless.engine as engine
from crapless.engine.apply import apply as plain_apply
from crapless.engine.apply import new_table as plain_new_table
from crapless.engine.canonical import (
    Json,
    action_to_json,
    bet_from_json,
    bet_to_json,
    canonical_json,
    settings_to_json,
    spot_options_from_json,
    spot_options_to_json,
    state_from_json,
    state_to_json,
)
from crapless.engine.model import Outcome, Rejected, Rejection, Result, Settlement
from crapless.engine.settings import Settings
from crapless.engine.spots import smallest_bet as plain_smallest_bet
from crapless.engine.spots import spot_options as plain_spot_options


@dataclass(frozen=True)
class Core:
    apply: Callable[[engine.TableState, engine.Action], Result]
    new_table: Callable[[Settings | None], engine.TableState]
    spot_options: Callable[[engine.TableState, str, engine.Bet], engine.SpotOptions]
    smallest_bet: Callable[[engine.TableState, str], int]


def _refused(answer: dict[str, Any]) -> Exception:
    """What the engine itself would have raised. `bad_settings` is the `ValueError` that
    `Settings` raises; `malformed` is input the engine would crash on, so it is an error too, not
    a rule (ADR 0016). Anything else is a rule's refusal."""
    code, reason = answer["code"], answer["reason"]
    if code == "bad_settings":
        return ValueError(reason)
    if code == "malformed":
        return ValueError(f"malformed: {reason}")
    return Rejected(Rejection(code), reason)


def _checked(text: str) -> dict[str, Any]:
    answer: dict[str, Any] = json.loads(text)
    if not answer["ok"]:
        raise _refused(answer)
    return answer


def _state_text(state: engine.TableState) -> str:
    return canonical_json(state_to_json(state))


def make(core: ModuleType) -> Core:
    def apply(state: engine.TableState, action: engine.Action) -> Result:
        answer = _checked(
            core.apply_json(_state_text(state), canonical_json(action_to_json(action)))
        )
        # The core says what each settled bet did in its events; a settlement is the same facts.
        settlements = tuple(
            Settlement(
                player=e["data"]["seat"],
                bet=bet_from_json(e["data"]["bet"]),
                outcome=Outcome(e["data"]["outcome"]),
                amount=e["data"]["amount"],
                paid=e["data"]["paid"],
                returned=e["data"]["returned"],
            )
            for e in answer["events"]
            if e["type"] == "crapless.bet_settled"
        )
        return Result(state_from_json(answer["state"]), settlements)

    def new_table(settings: Settings | None = None) -> engine.TableState:
        text = canonical_json(settings_to_json(settings or Settings()))
        answer: dict[str, Any] = json.loads(core.new_game_json(text))
        if answer.get("ok") is False:
            raise _refused(answer)
        return state_from_json(answer)

    def spot_options(state: engine.TableState, player: str, bet: engine.Bet) -> engine.SpotOptions:
        answer = _checked(
            core.spot_options_json(_state_text(state), player, canonical_json(bet_to_json(bet)))
        )
        return spot_options_from_json(answer["options"])

    def smallest_bet(state: engine.TableState, player: str) -> int:
        value = json.loads(core.smallest_bet_json(_state_text(state), player))
        if isinstance(value, dict):
            raise _refused(value)
        assert type(value) is int
        return value

    return Core(apply, new_table, spot_options, smallest_bet)


def install(core: ModuleType) -> Core:
    """Make `crapless.engine.apply` and the rest go through `core`, before tests import them."""
    return _swap(make(core))


def _swap(wrapped: Core) -> Core:
    vars(engine).update(
        apply=wrapped.apply,
        new_table=wrapped.new_table,
        spot_options=wrapped.spot_options,
        smallest_bet=wrapped.smallest_bet,
    )
    return wrapped


PLAIN = Core(plain_apply, plain_new_table, plain_spot_options, plain_smallest_bet)
"""The Python engine by its submodules, which `install` never replaces."""


def _refusal_text(rejected: Rejected) -> str:
    return canonical_json({"code": rejected.code.value, "ok": False, "reason": rejected.reason})


def _first_difference(got: str, expected: str) -> str:
    """Which part of two answers differs, in words that carry no table data."""
    try:
        a, b = json.loads(got), json.loads(expected)
    except ValueError:
        return "not_json"
    if not isinstance(a, dict) or not isinstance(b, dict):
        return "shape"
    if a.get("ok") != b.get("ok"):
        return "ok"
    for key in ("code", "reason", "state", "events", "options"):
        if a.get(key) != b.get(key):
            return key
    return "other"


def make_shadow(core: ModuleType, report: Callable[[str, str, str], None]) -> Core:
    """The Python engine's answers, each checked against the core's.

    `report(kind, where, what)` hears `diff` (the core's text is not the oracle's) and `error`
    (the core raised). It is never given a state, an action's contents, a name or a code. A core
    that fails or disagrees changes nothing a player sees.
    """

    def check(where: str, ask: Callable[[], str], expected: str) -> None:
        try:
            got = ask()
        except Exception as error:
            report("error", where, type(error).__name__)
            return
        if got != expected:
            report("diff", where, _first_difference(got, expected))

    def apply(state: engine.TableState, action: engine.Action) -> Result:
        try:
            result = plain_apply(state, action)
        except Rejected as rejected:
            expected = _refusal_text(rejected)
            check(
                f"apply:{rejected.code.value}",
                lambda: core.apply_json(_state_text(state), canonical_json(action_to_json(action))),
                expected,
            )
            raise
        events: list[Json] = [
            {"type": e.type, "v": e.v, "data": e.data}
            for e in engine.derive_events(state, action, result)
        ]
        expected = canonical_json(
            {"ok": True, "state": state_to_json(result.state), "events": events}
        )
        check(
            f"apply:{type(action).__name__}",
            lambda: core.apply_json(_state_text(state), canonical_json(action_to_json(action))),
            expected,
        )
        return result

    def new_table(settings: Settings | None = None) -> engine.TableState:
        table = plain_new_table(settings)
        check(
            "new_table",
            lambda: core.new_game_json(canonical_json(settings_to_json(settings or Settings()))),
            canonical_json(state_to_json(table)),
        )
        return table

    def spot_options(state: engine.TableState, player: str, bet: engine.Bet) -> engine.SpotOptions:
        def ask() -> str:
            return str(
                core.spot_options_json(_state_text(state), player, canonical_json(bet_to_json(bet)))
            )

        try:
            options = plain_spot_options(state, player, bet)
        except Rejected as rejected:
            check("spot_options", ask, _refusal_text(rejected))
            raise
        check(
            "spot_options",
            ask,
            canonical_json({"ok": True, "options": spot_options_to_json(options)}),
        )
        return options

    def smallest_bet(state: engine.TableState, player: str) -> int:
        smallest = plain_smallest_bet(state, player)
        check(
            "smallest_bet",
            lambda: core.smallest_bet_json(_state_text(state), player),
            json.dumps(smallest),
        )
        return smallest

    return Core(apply, new_table, spot_options, smallest_bet)


def install_shadow(core: ModuleType, report: Callable[[str, str, str], None]) -> Core:
    """Answer from the Python engine and check the core beside it."""
    return _swap(make_shadow(core, report))


def current() -> Core:
    """The four functions as `crapless.engine` has them now."""
    return Core(engine.apply, engine.new_table, engine.spot_options, engine.smallest_bet)


def restore(before: Core) -> None:
    """Put back what `current` returned before an install."""
    _swap(before)
