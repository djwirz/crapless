"""The server needs the rules core: it refuses to start without one, and a room written by the
Python engine before it was deleted still comes back (ADR 0020)."""

import importlib
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import test_durable

from crapless import engine
from crapless.server import app as server
from crapless.server.store import Entry, SeatRecord, digest
from crapless.server.tables import Tables

STORED = Path(__file__).parent / "stored" / "room-from-python-engine.json"


def test_a_core_that_will_not_import_stops_the_server_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(name: str) -> ModuleType:
        raise ImportError("wrong platform")

    monkeypatch.setattr(importlib, "import_module", refuse)
    with pytest.raises(engine.CoreUnavailable, match=r"cannot be used on .*wrong platform"):
        server.create_app(tables=Tables())


def test_a_core_that_answers_wrongly_stops_the_server_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = SimpleNamespace(new_game_json=lambda s: "not json")
    monkeypatch.setattr(importlib, "import_module", lambda name: broken)
    with pytest.raises(engine.CoreUnavailable):
        server.create_app(tables=Tables())


def test_a_room_written_by_the_python_engine_comes_back(tmp_path: Path) -> None:
    room = json.loads(STORED.read_text())
    world = test_durable.World(tmp_path / "rooms.db")
    try:
        entries = [Entry(**entry) for entry in room["entries"]]
        world.store.create_room(room["room"], digest(test_durable.CODE), entries[:1])
        world.store.append(room["room"], 1, entries[1:])
        for seat in room["seats"]:
            world.store.put_seat(room["room"], SeatRecord(**seat))
        table, _, _ = world.sit("Cy")
        assert table.id == room["room"]
        assert world.tables.counts["restored"] == 1 and world.tables.counts["frozen"] == 0
        stored, now = room["state"], json.loads(test_durable.canon(table))
        assert (now["bets"], now["point"], now["roll_number"]) == (
            stored["bets"],
            stored["point"],
            stored["roll_number"],
        )
    finally:
        world.close()
