"""Lets the unchanged tests drive any core that offers the boundary (docs/core-boundary.md).

`make` wraps a core module in functions with the engine's own signatures: they write the state
and action as JSON text, call the core once, and rebuild Python's types from the answer.
`install` swaps them in for `crapless.engine.apply` and the rest, which is what the tests and the
server call.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import crapless.engine as engine
from crapless.engine.canonical import (
    action_to_json,
    bet_from_json,
    bet_to_json,
    canonical_json,
    settings_to_json,
    spot_options_from_json,
    state_from_json,
    state_to_json,
)
from crapless.engine.model import Outcome, Rejected, Rejection, Result, Settlement
from crapless.engine.settings import Settings


@dataclass(frozen=True)
class Core:
    apply: Callable[[engine.TableState, engine.Action], Result]
    new_table: Callable[[Settings | None], engine.TableState]
    spot_options: Callable[[engine.TableState, str, engine.Bet], engine.SpotOptions]
    smallest_bet: Callable[[engine.TableState, str], int]


def _checked(text: str) -> dict[str, Any]:
    answer: dict[str, Any] = json.loads(text)
    if not answer["ok"]:
        raise Rejected(Rejection(answer["code"]), answer["reason"])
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
        return state_from_json(json.loads(core.new_game_json(text)))

    def spot_options(state: engine.TableState, player: str, bet: engine.Bet) -> engine.SpotOptions:
        answer = _checked(
            core.spot_options_json(_state_text(state), player, canonical_json(bet_to_json(bet)))
        )
        return spot_options_from_json(answer["options"])

    def smallest_bet(state: engine.TableState, player: str) -> int:
        value = json.loads(core.smallest_bet_json(_state_text(state), player))
        assert type(value) is int
        return value

    return Core(apply, new_table, spot_options, smallest_bet)


def install(core: ModuleType) -> Core:
    """Make `crapless.engine.apply` and the rest go through `core`, before tests import them."""
    wrapped = make(core)
    vars(engine).update(
        apply=wrapped.apply,
        new_table=wrapped.new_table,
        spot_options=wrapped.spot_options,
        smallest_bet=wrapped.smallest_bet,
    )
    return wrapped
