"""Which rules engine the server runs on (ADR 0018).

`CRAPLESS_ENGINE` is `core` (the default, ADR 0019: the native core answers), `shadow` (the
Python engine answers and the native core is checked against it on every call) or `python` (the
Python engine; the core is not even imported). Read once at start. A value it does not know, or a
core that will not import or answer, stops the server from starting: it never runs on a core it
cannot use.
"""

import importlib
import json
import os
import platform
from collections import Counter
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from types import ModuleType

from crapless import engine_core
from crapless.engine import Settings, canonical_json, settings_to_json

_before: engine_core.Core | None = None

MODES = ("python", "shadow", "core")

table_ref: ContextVar[str | None] = ContextVar("table_ref", default=None)
"""The table whose action is being decided, so a difference can say where (never its code)."""


class EngineUnavailable(RuntimeError):
    """The engine asked for cannot be used. The server does not start."""


def mode_from(environ: Mapping[str, str]) -> str:
    mode = environ.get("CRAPLESS_ENGINE", "core").strip() or "core"
    if mode not in MODES:
        raise EngineUnavailable(f"CRAPLESS_ENGINE must be one of {', '.join(MODES)}, not {mode!r}")
    return mode


def load_core() -> ModuleType:
    """Import the native core and make it answer once, or say which platform it failed on."""
    where = f"{platform.system()} {platform.machine()}, Python {platform.python_version()}"
    try:
        core = importlib.import_module("crapless_core")
        state = json.loads(core.new_game_json(canonical_json(settings_to_json(Settings()))))
        answer = json.loads(
            core.apply_json(
                canonical_json(state),
                canonical_json({"type": "join", "player": "check"}),
            )
        )
        if answer.get("ok") is not True:
            raise EngineUnavailable("the core refused a join at a new table")
    except EngineUnavailable:
        raise
    except Exception as error:
        raise EngineUnavailable(f"the native core cannot be used on {where}: {error!r}") from error
    return core


def install(mode: str, counts: Counter[str], log_event: Callable[..., None]) -> None:
    """Make the engine functions go through the chosen engine. `python` puts them back."""
    global _before
    if _before is not None:  # Only what this module put there: a test's own core is left alone.
        engine_core.restore(_before)
        _before = None
    if mode == "python":
        return
    core = load_core()
    _before = engine_core.current()
    if mode == "core":
        engine_core.install(core)
        return

    def report(kind: str, where: str, what: str) -> None:
        counts["core_diffs" if kind == "diff" else "core_errors"] += 1
        log_event(f"core_{kind}", table=table_ref.get(), where=where, what=what)

    engine_core.install_shadow(core, report)


def chosen() -> str:
    return mode_from(os.environ)
