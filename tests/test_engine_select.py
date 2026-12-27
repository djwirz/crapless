"""The engine switch, shadow mode and the refusal to start without a core (ADR 0018)."""

import importlib
import json
import re
import tomllib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import crapless_core
import pytest
import test_durable
from fastapi.testclient import TestClient
from test_server import Clock, seated

from crapless import engine
from crapless.engine import canonical_json
from crapless.server import app as server
from crapless.server import engine_select
from crapless.server.tables import Tables

ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def python_again() -> Iterator[None]:
    """Whatever a test installs is taken out again."""
    yield
    engine_select.install("python", Counter(), lambda *a, **k: None)


def test_the_engine_is_the_core_unless_asked() -> None:
    assert engine_select.mode_from({}) == "core"
    assert engine_select.mode_from({"CRAPLESS_ENGINE": ""}) == "core"
    for mode in ("python", "shadow", "core"):
        assert engine_select.mode_from({"CRAPLESS_ENGINE": mode}) == mode


def test_an_unknown_engine_stops_the_server_starting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CRAPLESS_ENGINE", "rust")
    with pytest.raises(engine_select.EngineUnavailable, match="must be one of"):
        server.create_app(tables=Tables())


@pytest.mark.parametrize("mode", ["shadow", "core"])
def test_a_core_that_will_not_import_stops_the_server_starting(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = importlib.import_module

    def refuse(name: str) -> ModuleType:
        if name == "crapless_core":
            raise ImportError("wrong platform")
        return real(name)

    monkeypatch.setattr(importlib, "import_module", refuse)
    monkeypatch.setenv("CRAPLESS_ENGINE", mode)
    with pytest.raises(
        engine_select.EngineUnavailable, match=r"cannot be used on .*wrong platform"
    ):
        server.create_app(tables=Tables())


def test_python_does_not_import_the_core(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(name: str) -> ModuleType:
        raise AssertionError(name)

    monkeypatch.setattr(importlib, "import_module", never)
    monkeypatch.setenv("CRAPLESS_ENGINE", "python")
    server.create_app(tables=Tables())


def test_a_server_told_nothing_loads_the_core(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded: list[str] = []
    real = importlib.import_module

    def note(name: str) -> ModuleType:
        loaded.append(name)
        return real(name)

    monkeypatch.setattr(importlib, "import_module", note)
    monkeypatch.delenv("CRAPLESS_ENGINE", raising=False)
    server.create_app(tables=Tables())
    assert loaded == ["crapless_core"]


def test_a_core_that_answers_wrongly_at_the_self_check_stops_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = SimpleNamespace(
        new_game_json=crapless_core.new_game_json,
        apply_json=lambda s, a: '{"ok":false,"code":"not_now","reason":"x"}',
    )
    monkeypatch.setattr(importlib, "import_module", lambda name: broken)
    with pytest.raises(engine_select.EngineUnavailable):
        engine_select.load_core()


def _lying_core() -> ModuleType:
    """The real core, except that its events say a roll's total and every payout are one too
    many. (`core` mode reads settlements from the core's events, so this reaches the server.)"""

    def apply_json(state: str, action: str) -> str:
        answer = json.loads(crapless_core.apply_json(state, action))
        for e in answer.get("events", []):
            if e["type"] == "crapless.dice_rolled":
                e["data"]["total"] += 1
            if e["type"] == "crapless.bet_settled":
                e["data"]["paid"] += 1
        return canonical_json(answer)

    core = ModuleType("lying_core")
    vars(core).update(
        new_game_json=crapless_core.new_game_json,
        apply_json=apply_json,
        spot_options_json=crapless_core.spot_options_json,
        smallest_bet_json=crapless_core.smallest_bet_json,
    )
    return core


def _play_one_roll() -> engine.TableState:
    state = engine.new_table()
    for who in ("a", "b"):
        state = engine.apply(state, engine.Join(who)).state
    state = engine.apply(state, engine.SetBet("a", engine.PASS, 10, 0)).state
    return engine.apply(state, engine.Roll("a", 3, 3, 0)).state


def test_shadow_counts_a_difference_and_still_answers_from_python(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    expected = _play_one_roll()
    monkeypatch.setattr(engine_select, "load_core", _lying_core)
    counts: Counter[str] = Counter()
    caplog.set_level("INFO")
    lines: list[dict[str, Any]] = []
    engine_select.install("shadow", counts, lambda name, **f: lines.append({"event": name, **f}))
    assert _play_one_roll() == expected
    assert counts["core_diffs"] == 1 and counts["core_errors"] == 0
    assert lines == [{"event": "core_diff", "table": None, "where": "apply:Roll", "what": "events"}]


def test_shadow_counts_a_core_that_raises_and_still_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = _lying_core()

    def boom(state: str, action: str) -> str:
        raise RuntimeError("secret table state")

    core.apply_json = boom  # type: ignore[attr-defined]
    monkeypatch.setattr(engine_select, "load_core", lambda: core)
    counts: Counter[str] = Counter()
    lines: list[dict[str, Any]] = []
    engine_select.install("shadow", counts, lambda name, **f: lines.append({"event": name, **f}))
    _play_one_roll()
    assert counts["core_errors"] > 0 and counts["core_diffs"] == 0
    assert "secret" not in json.dumps(lines)  # Only the kind of error, never its words.


def test_shadow_with_the_real_core_finds_nothing_to_report() -> None:
    counts: Counter[str] = Counter()
    engine_select.install("shadow", counts, lambda *a, **k: None)
    state = _play_one_roll()
    for seat in state.seats:
        engine.smallest_bet(state, seat.player)
        engine.spot_options(state, seat.player, engine.PASS)
    with pytest.raises(engine.Rejected):
        engine.apply(state, engine.Roll("nobody", 1, 1, 0))
    assert counts["core_diffs"] == 0 and counts["core_errors"] == 0


@pytest.mark.parametrize("mode", ["python", "shadow", "core"])
def test_a_server_plays_a_table_on_each_engine(
    mode: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CRAPLESS_ENGINE", mode)
    dice = test_durable.Dice()
    dice.next = [(3, 3), (2, 4)]
    clock = Clock()
    tables = Tables(clock=clock)
    app = server.create_app(dice=dice, tables=tables, static=tmp_path / "none", tick_seconds=0.01)
    with TestClient(app) as client, seated(client, "Ana", "Bo") as [ana, bo]:
        assert ana.bet({"kind": "pass", "number": None}, 10)["type"] != "rejected"
        assert bo.bet({"kind": "place", "number": 6}, 12)["type"] != "rejected"
        clock.now += 60
        ana.ask(type="roll")
        clock.now += 60
        ana.ask(type="roll")
        stats = client.get("/stats.json").json()
    assert stats["rolls"] == 2
    assert (stats["store_errors"], stats["core_diffs"], stats["core_errors"]) == (0, 0, 0)
    assert "Core differences" in client.get("/stats").text


@pytest.mark.parametrize("mode", ["shadow", "core"])
def test_a_room_played_on_python_comes_back_the_same_on_the_core(mode: str, tmp_path: Path) -> None:
    world = test_durable.World(tmp_path / "rooms.db")
    try:
        table, ana, _ = test_durable.play_a_little(world)
        before = test_durable.canon(table)
        engine_select.install(mode, world.tables.counts, lambda *a, **k: None)
        world.restart()  # Tables.close() then a new Tables on the same file.
        engine_select.install(mode, world.tables.counts, lambda *a, **k: None)
        again, _, notice = world.sit("Ana", ana.token)
        assert (test_durable.canon(again), notice) == (before, None)
        assert world.tables.counts["restored"] == 1 and world.tables.counts["frozen"] == 0
        assert world.tables.counts["core_diffs"] == 0
    finally:
        world.close()


def test_a_core_that_changes_an_old_room_freezes_it_instead_of_serving_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = test_durable.World(tmp_path / "rooms.db")
    try:
        table, ana, _ = test_durable.play_a_little(world)
        monkeypatch.setattr(engine_select, "load_core", _lying_core)
        world.restart()
        engine_select.install("core", world.tables.counts, lambda *a, **k: None)
        new, _, notice = world.sit("Ana", ana.token)
        assert notice is not None and new.id != table.id
        assert world.tables.counts["frozen"] == 1
    finally:
        world.close()


def test_the_lock_files_name_the_same_wheels() -> None:
    """tests/core.lock (the CI hash check) and uv.lock (the server) must not drift."""
    lock = (ROOT / "tests" / "core.lock").read_text()
    tag = re.search(r"^tag = (\S+)$", lock, re.M)
    assert tag
    hashes = dict(
        (name, digest)
        for digest, name in (line.split() for line in lock.splitlines() if line.endswith(".whl"))
    )
    uv = tomllib.loads((ROOT / "uv.lock").read_text())
    package = next(p for p in uv["package"] if p["name"] == "crapless-core")
    assert package["version"] in tag.group(1)
    for source in uv["package"]:
        if source["name"] != "crapless-core":
            continue
        name = source["source"]["url"].rsplit("/", 1)[1]
        assert f"/download/{tag.group(1)}/" in source["source"]["url"]
        assert hashes[name] == source["wheels"][0]["hash"].removeprefix("sha256:")
