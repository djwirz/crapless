"""The `CRAPLESS_ENGINE` switch (ADR 0018): what it picks, how it fails, and what shadow reports.

Most of this uses the reference core (the Python engine behind the JSON boundary) as the
"native" side, so it runs without the wheel. The tests marked `native` need the real wheel and
are skipped where it is not installed (the `core` CI job installs it).
"""

import importlib
import json
import sys
from collections import Counter
from types import ModuleType, SimpleNamespace
from typing import Any

import core_reference
import pytest

from crapless import engine
from crapless.core_boundary import make
from crapless.server.rules import (
    CoreRules,
    EngineSwitchError,
    PythonRules,
    ShadowRules,
    from_environment,
)
from crapless.server.tables import Tables

native = pytest.mark.skipif(
    importlib.util.find_spec("crapless_core") is None, reason="the native core is not installed"
)


def reference(name: str) -> ModuleType:
    assert name == "crapless_core"
    return core_reference


def wrong(name: str) -> ModuleType:
    """A core that is off by one chip in every state it writes."""

    def apply_json(state: str, action: str) -> str:
        answer: dict[str, Any] = json.loads(core_reference.apply_json(state, action))
        if answer["ok"] and answer["state"]["seats"]:
            answer["state"]["seats"][0]["bankroll"] += 1
        return json.dumps(answer)

    return SimpleNamespace(  # type: ignore[return-value]
        new_game_json=core_reference.new_game_json,
        apply_json=apply_json,
        spot_options_json=core_reference.spot_options_json,
        smallest_bet_json=core_reference.smallest_bet_json,
    )


def broken(name: str) -> ModuleType:
    """A core that loads and then crashes."""

    def explode(*_: object) -> str:
        raise RuntimeError("boom")

    return SimpleNamespace(  # type: ignore[return-value]
        new_game_json=core_reference.new_game_json,
        apply_json=explode,
        spot_options_json=explode,
        smallest_bet_json=explode,
    )


def test_python_is_the_default() -> None:
    assert isinstance(from_environment({}), PythonRules)
    assert from_environment({"CRAPLESS_ENGINE": "python"}).mode == "python"


def test_python_never_touches_the_core_module() -> None:
    def refuse(name: str) -> ModuleType:
        raise AssertionError("imported the core")

    assert from_environment({"CRAPLESS_ENGINE": "python"}, load=refuse).mode == "python"


def test_core_and_shadow_are_chosen_by_name() -> None:
    assert isinstance(from_environment({"CRAPLESS_ENGINE": "core"}, load=reference), CoreRules)
    assert isinstance(from_environment({"CRAPLESS_ENGINE": "shadow"}, load=reference), ShadowRules)


@pytest.mark.parametrize("value", ["Core", "rust", "", "python "])
def test_an_unknown_value_stops_the_server_and_does_not_fall_back(value: str) -> None:
    with pytest.raises(EngineSwitchError, match="CRAPLESS_ENGINE"):
        from_environment({"CRAPLESS_ENGINE": value})


@pytest.mark.parametrize("mode", ["core", "shadow"])
def test_a_core_that_cannot_be_imported_stops_the_server(mode: str) -> None:
    def missing(name: str) -> ModuleType:
        raise ModuleNotFoundError(f"No module named {name!r}")

    with pytest.raises(EngineSwitchError, match=r"CRAPLESS_ENGINE.*crapless_core.*cannot"):
        from_environment({"CRAPLESS_ENGINE": mode}, load=missing)


def test_tables_stop_when_the_wheel_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "crapless_core", None)  # makes `import crapless_core` fail
    monkeypatch.setenv("CRAPLESS_ENGINE", "core")
    with pytest.raises(EngineSwitchError, match="uv sync --extra core"):
        Tables()


def test_a_module_without_the_boundary_stops_the_server() -> None:
    with pytest.raises(EngineSwitchError, match="lacks"):
        from_environment({"CRAPLESS_ENGINE": "core"}, load=lambda _: ModuleType("empty"))


def test_a_core_that_answers_its_start_up_check_wrongly_stops_the_server() -> None:
    with pytest.raises(EngineSwitchError, match="differently"):
        from_environment({"CRAPLESS_ENGINE": "core"}, load=wrong)


def test_a_core_that_crashes_its_start_up_check_stops_the_server() -> None:
    with pytest.raises(EngineSwitchError, match="start-up check"):
        from_environment({"CRAPLESS_ENGINE": "shadow"}, load=broken)


def test_tables_read_the_switch_at_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CRAPLESS_ENGINE", "rust")
    with pytest.raises(EngineSwitchError):
        Tables()
    monkeypatch.setenv("CRAPLESS_ENGINE", "python")
    assert Tables().rules.mode == "python"


def play(rules: Any) -> None:
    """A short game through `rules`: two seats, a bet each, a point, a seven-out."""
    state = rules.new_table()
    for action in (
        engine.Join("p1"),
        engine.Join("p2"),
        engine.SetBet("p1", engine.PASS, 10, 0),
        engine.SetBet("p2", engine.place(6), 12, 0),
        engine.Roll("p1", 2, 2, 0),
        engine.Roll("p1", 3, 4, 1),
    ):
        state = rules.apply(state, action).state
    rules.spot_options(state, "p1", engine.PASS)
    rules.smallest_bet(state, "p1")
    with pytest.raises(engine.Rejected):
        rules.apply(state, engine.Roll("p2", 1, 1, state.roll_number))


def test_shadow_with_an_honest_core_reports_nothing(caplog: pytest.LogCaptureFixture) -> None:
    counts: Counter[str] = Counter()
    shadow = from_environment({"CRAPLESS_ENGINE": "shadow"}, load=reference).bind("room1", counts)
    with caplog.at_level("INFO", logger="crapless"):
        play(shadow)
    assert counts["core_differs"] == 0
    assert counts["core_errors"] == 0
    assert "core_differs" not in caplog.text


def test_shadow_reports_a_difference_and_still_answers_as_python(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counts: Counter[str] = Counter()
    # Skip the start-up check, which would stop a core this wrong, to see the report.
    shadow = ShadowRules(PythonRules(), CoreRules(make(wrong("crapless_core")))).bind(
        "room1", counts
    )
    with caplog.at_level("INFO", logger="crapless"):
        joined = shadow.apply(shadow.new_table(), engine.Join("p1"))
    assert joined.state.seats[0].bankroll == 1000  # Python's answer, not the core's
    assert counts["core_differs"] == 1
    lines = [json.loads(r.message) for r in caplog.records if "core_differs" in r.message]
    assert lines == [
        {
            "event": "core_differs",
            "table": "room1",
            "what": "apply",
            "action": "Join",
            "how": "value",
        }
    ]


def test_shadow_reports_a_core_that_crashes_where_python_did_not(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counts: Counter[str] = Counter()
    shadow = ShadowRules(PythonRules(), CoreRules(make(broken("crapless_core")))).bind("r", counts)
    with caplog.at_level("INFO", logger="crapless"):
        shadow.apply(shadow.new_table(), engine.Join("p1"))
    assert counts["core_errors"] == 1
    assert counts["core_differs"] == 0
    assert "RuntimeError" in caplog.text
    assert "boom" not in caplog.text  # the type only: a message could carry anything


def test_shadow_lets_a_rule_refusal_through_unchanged() -> None:
    counts: Counter[str] = Counter()
    shadow = from_environment({"CRAPLESS_ENGINE": "shadow"}, load=reference).bind("r", counts)
    state = shadow.apply(shadow.new_table(), engine.Join("p1")).state
    with pytest.raises(engine.Rejected) as refused:
        shadow.apply(state, engine.Roll("p1", 3, 4, 99))
    assert refused.value.code is engine.Rejection.STALE_ROLL
    assert counts["core_differs"] == 0


def test_replay_through_the_core_equals_the_engine() -> None:
    actions: list[engine.Action] = [
        engine.Join("p1"),
        engine.Join("p2"),
        engine.SetBet("p1", engine.PASS, 10, 0),
        engine.Roll("p1", 3, 4, 0),
    ]
    settings = engine.Settings()
    core = from_environment({"CRAPLESS_ENGINE": "core"}, load=reference)
    assert core.replay(settings, actions) == engine.replay(settings, actions)
    refused: list[engine.Action] = [engine.Roll("p1", 3, 4, 0)]
    with pytest.raises(engine.Diverged):
        core.replay(settings, refused)


@native
@pytest.mark.parametrize("mode", ["core", "shadow"])
def test_the_real_wheel_starts_and_plays(mode: str) -> None:
    counts: Counter[str] = Counter()
    play(from_environment({"CRAPLESS_ENGINE": mode}).bind("r", counts))
    assert counts["core_differs"] == counts["core_errors"] == 0
