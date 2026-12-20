"""A reference core: the Python engine behind the boundary a Rust core will have.

Everything crosses as JSON text (docs/core-boundary.md). This is the only place Python's own
types meet the JSON, so the rest of the suite can drive any core through `core_adapter`.
It reaches the engine by its submodules, so `core_adapter.install` cannot replace what it calls.
"""

import json

from crapless.engine.actions import Action
from crapless.engine.apply import apply, new_table
from crapless.engine.canonical import (
    Json,
    action_from_json,
    bet_from_json,
    canonical_json,
    settings_from_json,
    spot_options_to_json,
    state_from_json,
    state_to_json,
)
from crapless.engine.events import derive_events
from crapless.engine.model import Rejected, TableState
from crapless.engine.spots import smallest_bet, spot_options


def _refusal(rejected: Rejected) -> str:
    return canonical_json({"ok": False, "code": str(rejected.code), "reason": rejected.reason})


def _state(text: str) -> TableState:
    return state_from_json(json.loads(text))


def new_game_json(settings: str) -> str:
    return canonical_json(state_to_json(new_table(settings_from_json(json.loads(settings)))))


def apply_json(state: str, action: str) -> str:
    before = _state(state)
    do: Action = action_from_json(json.loads(action))
    try:
        result = apply(before, do)
    except Rejected as rejected:
        return _refusal(rejected)
    events: list[Json] = [
        {"type": e.type, "v": e.v, "data": e.data} for e in derive_events(before, do, result)
    ]
    return canonical_json({"ok": True, "state": state_to_json(result.state), "events": events})


def spot_options_json(state: str, player: str, bet: str) -> str:
    try:
        options = spot_options(_state(state), player, bet_from_json(json.loads(bet)))
    except Rejected as rejected:
        return _refusal(rejected)
    return canonical_json({"ok": True, "options": spot_options_to_json(options)})


def smallest_bet_json(state: str, player: str) -> str:
    return json.dumps(smallest_bet(_state(state), player))
