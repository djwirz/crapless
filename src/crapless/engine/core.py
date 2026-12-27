"""The rules, which live in the Rust core (rules-core, ADR 0020): text in, text out.

`crapless_core` is the wheel pinned in `uv.lock`. These four functions turn the server's types
into its canonical JSON and back. Its contract is rules-core's docs/core-boundary.md.
"""

import importlib
import json
import platform
from types import ModuleType
from typing import Any

from crapless.engine.actions import Action, Join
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
from crapless.engine.model import (
    Bet,
    Event,
    Outcome,
    Rejected,
    Rejection,
    Result,
    Settlement,
    TableState,
)
from crapless.engine.settings import Settings
from crapless.engine.spots import SpotOptions


class CoreUnavailable(RuntimeError):
    """The core cannot be used. The server does not start."""


def _core() -> ModuleType:
    return importlib.import_module("crapless_core")


def check() -> None:
    """Load the core and make it answer once, or say which platform it failed on."""
    where = f"{platform.system()} {platform.machine()}, Python {platform.python_version()}"
    try:
        apply(new_table(), Join("check"))
    except Exception as error:
        raise CoreUnavailable(f"the rules core cannot be used on {where}: {error!r}") from error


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


def _state_text(state: TableState) -> str:
    return canonical_json(state_to_json(state))


def apply(state: TableState, action: Action) -> Result:
    answer = _checked(
        _core().apply_json(_state_text(state), canonical_json(action_to_json(action)))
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
    events = tuple(Event(e["type"], e["v"], e["data"]) for e in answer["events"])
    return Result(state_from_json(answer["state"]), settlements, events)


def new_table(settings: Settings | None = None) -> TableState:
    text = canonical_json(settings_to_json(settings or Settings()))
    answer: dict[str, Any] = json.loads(_core().new_game_json(text))
    if answer.get("ok") is False:
        raise _refused(answer)
    return state_from_json(answer)


def spot_options(state: TableState, player: str, bet: Bet) -> SpotOptions:
    answer = _checked(
        _core().spot_options_json(_state_text(state), player, canonical_json(bet_to_json(bet)))
    )
    return spot_options_from_json(answer["options"])


def smallest_bet(state: TableState, player: str) -> int:
    value = json.loads(_core().smallest_bet_json(_state_text(state), player))
    if isinstance(value, dict):
        raise _refused(value)
    assert type(value) is int
    return value
