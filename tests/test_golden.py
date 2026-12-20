"""The golden traces (docs/golden-traces.md): fixed action lists and what the engine did with them.

They are the check a Rust core is held to, so they must not drift unseen and must cover every
rule the engine can refuse, every event and every way a bet can end.
"""

import json
import runpy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from crapless.engine import (
    Json,
    Rejection,
    TableState,
    action_from_json,
    canonical_json,
    replay,
    settings_from_json,
    state_to_json,
)

ROOT = Path(__file__).parent
SCRIPT: dict[str, Any] = runpy.run_path(str(ROOT.parent / "scripts" / "golden_export.py"))
SCENARIOS: Path = ROOT / "golden" / "scenarios"
TRACES: Path = ROOT / "golden" / "traces"
render: Callable[..., str] = SCRIPT["render"]
trace_text: Callable[..., str] = SCRIPT["trace_text"]

NAMES = sorted(p.stem for p in SCENARIOS.glob("*.json"))
REGENERATE = "uv run python scripts/golden_export.py traces"


def load(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(path.read_text())
    return loaded


def test_there_are_scenarios_and_each_has_a_trace() -> None:
    assert len(NAMES) >= 10
    assert sorted(p.stem for p in TRACES.glob("*.json")) == NAMES, f"run: {REGENERATE}"


@pytest.mark.parametrize("name", NAMES)
def test_the_trace_is_what_the_engine_does_now(name: str) -> None:
    scenario = load(SCENARIOS / f"{name}.json")
    assert (TRACES / f"{name}.json").read_text() == trace_text(scenario), (
        f"{name} has drifted. If the engine's behaviour changed on purpose, run: {REGENERATE}"
    )


@pytest.mark.parametrize("name", NAMES)
def test_files_are_in_the_canonical_form(name: str) -> None:
    for folder, key in ((SCENARIOS, "actions"), (TRACES, "steps")):
        path = folder / f"{name}.json"
        loaded = load(path)
        header = {k: v for k, v in loaded.items() if k != key}
        assert path.read_text() == render(header, key, loaded[key])
        assert not _has_float(loaded)


def _has_float(value: object) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, list):
        return any(_has_float(v) for v in value)
    if isinstance(value, dict):
        return any(_has_float(v) for v in value.values())
    return False


@pytest.mark.parametrize("name", NAMES)
def test_the_accepted_actions_replay_to_the_same_state_and_events(name: str) -> None:
    scenario = load(SCENARIOS / f"{name}.json")
    trace = load(TRACES / f"{name}.json")
    steps = trace["steps"]
    accepted = [s for s in steps if s["result"] == "accepted"]
    played = replay(
        settings_from_json(scenario["settings"]), [action_from_json(s["action"]) for s in accepted]
    )
    wire = [{"type": e.type, "v": e.v, "data": e.data} for e in played.events]
    stored = [trace["opened"]] + [e for s in accepted for e in s["events"]]
    assert wire == stored
    last = steps[-1]["state"]
    state = json.loads(canonical_json(_without_settings(played.state)))
    assert state == last


def _without_settings(state: TableState) -> Json:
    obj = state_to_json(state)
    assert isinstance(obj, dict)
    return {k: v for k, v in obj.items() if k != "settings"}


def all_steps() -> list[dict[str, Any]]:
    return [step for name in NAMES for step in load(TRACES / f"{name}.json")["steps"]]


def test_a_refused_step_changes_nothing_and_says_why() -> None:
    for name in NAMES:
        steps = load(TRACES / f"{name}.json")["steps"]
        before = None
        for step in steps:
            if step["result"] == "rejected":
                assert step["events"] == []
                assert step["code"] in {str(c) for c in Rejection}
                if before is not None:
                    assert step["state"] == before
            else:
                assert step["code"] is None
            before = step["state"]


def test_the_traces_cover_every_refusal_event_and_ending() -> None:
    steps = all_steps()
    codes = {s["code"] for s in steps if s["result"] == "rejected"}
    assert codes == {str(c) for c in Rejection}

    events = [e for s in steps for e in s["events"]]
    types = {e["type"] for e in events}
    assert types == {
        "crapless." + name
        for name in (
            "seat_joined",
            "seat_left",
            "bankroll_refilled",
            "pedantic_set",
            "bet_set",
            "working_set",
            "dice_rolled",
            "bet_settled",
            "point_changed",
            "shooter_changed",
        )
    }

    settled = [e["data"] for e in events if e["type"] == "crapless.bet_settled"]
    assert {d["outcome"] for d in settled} == {"win", "lose", "returned", "moved"}
    seen = {(d["bet"]["kind"], d["outcome"]) for d in settled}
    for kind in ("pass", "pass_odds", "come", "come_odds", "place"):
        assert (kind, "win") in seen, kind
        assert (kind, "lose") in seen or kind == "pass_odds" or kind == "come_odds", kind
    assert ("come", "moved") in seen
    assert ("come_odds", "returned") in seen


def test_events_are_core_layer_only() -> None:
    for step in all_steps():
        for event in step["events"]:
            assert set(event) == {"type", "v", "data"}
