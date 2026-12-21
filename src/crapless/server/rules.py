"""Which rules the server asks: the Python engine, the native core, or both (ADR 0018).

`CRAPLESS_ENGINE` picks one when the server starts:

- `python` (the default): the Python engine, as before.
- `core`: the native core (rules-core, the `crapless_core` module) decides.
- `shadow`: the Python engine decides and players see its answers; the core is asked the same
  questions and any difference is logged and counted, with no names in it.

A value that is not one of these, or a core that cannot be imported or fails its start-up check,
stops the server from starting. It never falls back to the Python engine on its own.
"""

import importlib
import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from importlib import metadata
from types import ModuleType
from typing import Any, Protocol, TypeVar, cast

from crapless import engine
from crapless.core_boundary import Core, make
from crapless.server.logline import event

VARIABLE = "CRAPLESS_ENGINE"
MODULE = "crapless_core"
MODES = ("python", "core", "shadow")


T = TypeVar("T")


class EngineSwitchError(RuntimeError):
    """The switch asks for something this server cannot do. Raised at start-up, to stop it."""


class Rules(Protocol):
    """What the server asks of the rules. The same four functions as the boundary, and replay."""

    mode: str

    def bind(self, table: str, counts: Counter[str]) -> Rules:
        """The same rules, reporting differences for one table into the shared counts."""
        ...

    def new_table(self, settings: engine.Settings | None = None) -> engine.TableState: ...

    def apply(self, state: engine.TableState, action: engine.Action) -> engine.Result: ...

    def spot_options(
        self, state: engine.TableState, player: str, bet: engine.Bet
    ) -> engine.SpotOptions: ...

    def smallest_bet(self, state: engine.TableState, player: str) -> int: ...

    def replay(
        self, settings: engine.Settings, actions: Iterable[engine.Action]
    ) -> engine.Replayed: ...


class PythonRules:
    """The Python engine. It reaches the functions by name each time, so a test that swaps
    `crapless.engine.apply` for a core (`CRAPLESS_CORE`) still takes effect."""

    mode = "python"

    def bind(self, table: str, counts: Counter[str]) -> PythonRules:
        return self

    def new_table(self, settings: engine.Settings | None = None) -> engine.TableState:
        return engine.new_table(settings)

    def apply(self, state: engine.TableState, action: engine.Action) -> engine.Result:
        return engine.apply(state, action)

    def spot_options(
        self, state: engine.TableState, player: str, bet: engine.Bet
    ) -> engine.SpotOptions:
        return engine.spot_options(state, player, bet)

    def smallest_bet(self, state: engine.TableState, player: str) -> int:
        return engine.smallest_bet(state, player)

    def replay(
        self, settings: engine.Settings, actions: Iterable[engine.Action]
    ) -> engine.Replayed:
        return engine.replay(settings, actions)


class CoreRules:
    """The native core, behind the JSON boundary of docs/core-boundary.md."""

    mode = "core"

    def __init__(self, native: Core) -> None:
        self._core = native

    def bind(self, table: str, counts: Counter[str]) -> CoreRules:
        return self

    def new_table(self, settings: engine.Settings | None = None) -> engine.TableState:
        return self._core.new_table(settings)

    def apply(self, state: engine.TableState, action: engine.Action) -> engine.Result:
        return self._core.apply(state, action)

    def spot_options(
        self, state: engine.TableState, player: str, bet: engine.Bet
    ) -> engine.SpotOptions:
        return self._core.spot_options(state, player, bet)

    def smallest_bet(self, state: engine.TableState, player: str) -> int:
        return self._core.smallest_bet(state, player)

    def replay(
        self, settings: engine.Settings, actions: Iterable[engine.Action]
    ) -> engine.Replayed:
        """`engine.replay`, with the core deciding each action. Events are still derived here."""
        state = self.new_table(settings)
        events = [engine.table_opened(settings)]
        for action in actions:
            try:
                result = self.apply(state, action)
            except engine.Rejected as rejected:
                raise engine.Diverged(f"{action} is refused: {rejected.code}") from rejected
            events.extend(engine.derive_events(state, action, result))
            state = result.state
        return engine.Replayed(state, tuple(events))


@dataclass(frozen=True)
class _Answer:
    """What one side said: a result, a refusal by the rules, or a crash."""

    kind: str  # "ok", "refused" or "error"
    value: Any
    raised: Exception | None = None

    def give(self) -> Any:
        if self.raised is not None:
            raise self.raised
        return self.value


def _ask(call: Callable[[], Any]) -> _Answer:
    try:
        return _Answer("ok", call())
    except engine.Rejected as rejected:
        return _Answer("refused", (rejected.code, rejected.reason), rejected)
    except Exception as error:
        return _Answer("error", type(error).__name__, error)


def _by_spot(settlements: Iterable[engine.Settlement]) -> list[engine.Settlement]:
    """The core writes settlements in the canonical order, so compare them by spot."""
    return sorted(settlements, key=lambda s: (s.player, s.bet.kind, s.bet.number or 0))


def _result_key(result: engine.Result) -> tuple[Any, ...]:
    return result.state, _by_spot(result.settlements)


def _replayed_key(replayed: engine.Replayed) -> tuple[Any, ...]:
    return replayed.state, replayed.events


def _how(python: _Answer, native: _Answer, key: Callable[[Any], Any]) -> str | None:
    """Where the two answers part, in words that hold no name, or None if they agree. A crash on
    both sides is agreement: the caller sees the Python one."""
    if python.kind != native.kind:
        return f"{python.kind} then {native.kind}"
    if python.kind == "error":
        return None
    if python.kind == "refused":
        (py_code, py_reason), (co_code, co_reason) = python.value, native.value
        if py_code != co_code:
            return f"code {py_code.value} then {co_code.value}"
        return None if py_reason == co_reason else "reason"
    return None if key(python.value) == key(native.value) else "value"


class ShadowRules:
    """Python decides. The core is asked the same thing, and a difference is written down."""

    mode = "shadow"

    def __init__(
        self,
        python: Rules,
        native: Rules,
        table: str | None = None,
        counts: Counter[str] | None = None,
    ) -> None:
        self._python = python
        self._native = native
        self._table = table
        self._counts = counts if counts is not None else Counter()

    def bind(self, table: str, counts: Counter[str]) -> ShadowRules:
        return ShadowRules(self._python, self._native, table, counts)

    def _both(
        self,
        what: str,
        action: str,
        python: Callable[[], T],
        native: Callable[[], T],
        key: Callable[[T], Any] = lambda value: value,
    ) -> T:
        mine, theirs = _ask(python), _ask(native)
        if how := _how(mine, theirs, key):
            if theirs.kind == "error" and mine.kind != "error":
                self._counts["core_errors"] += 1
                event("core_error", table=self._table, what=what, action=action, error=theirs.value)
            else:
                self._counts["core_differs"] += 1
                event("core_differs", table=self._table, what=what, action=action, how=how)
        return cast(T, mine.give())

    def new_table(self, settings: engine.Settings | None = None) -> engine.TableState:
        return self._both(
            "new_table",
            "",
            lambda: self._python.new_table(settings),
            lambda: self._native.new_table(settings),
        )

    def apply(self, state: engine.TableState, action: engine.Action) -> engine.Result:
        return self._both(
            "apply",
            type(action).__name__,
            lambda: self._python.apply(state, action),
            lambda: self._native.apply(state, action),
            _result_key,
        )

    def spot_options(
        self, state: engine.TableState, player: str, bet: engine.Bet
    ) -> engine.SpotOptions:
        return self._both(
            "spot_options",
            "",
            lambda: self._python.spot_options(state, player, bet),
            lambda: self._native.spot_options(state, player, bet),
        )

    def smallest_bet(self, state: engine.TableState, player: str) -> int:
        return self._both(
            "smallest_bet",
            "",
            lambda: self._python.smallest_bet(state, player),
            lambda: self._native.smallest_bet(state, player),
        )

    def replay(
        self, settings: engine.Settings, actions: Iterable[engine.Action]
    ) -> engine.Replayed:
        logged = list(actions)
        return self._both(
            "replay",
            "",
            lambda: self._python.replay(settings, logged),
            lambda: self._native.replay(settings, logged),
            _replayed_key,
        )


def _load(name: str, load: Callable[[str], ModuleType]) -> ModuleType:
    try:
        module = load(name)
    except ImportError as error:
        raise EngineSwitchError(
            f"{VARIABLE} asks for the native core, but the module {name!r} cannot be imported "
            f"({error}). Install it with `uv sync --extra core`, or set {VARIABLE}=python."
        ) from error
    missing = [
        f
        for f in ("new_game_json", "apply_json", "spot_options_json", "smallest_bet_json")
        if not hasattr(module, f)
    ]
    if missing:
        raise EngineSwitchError(f"the module {name!r} lacks {', '.join(missing)}")
    return module


def _check(python: Rules, native: Rules) -> None:
    """A table and one join, asked of both. Catches a wheel that loads but does not work."""
    try:
        opened = native.new_table()
        joined = native.apply(opened, engine.Join("p1"))
    except Exception as error:
        raise EngineSwitchError(
            f"the native core fails its start-up check ({type(error).__name__}: {error})"
        ) from error
    start = python.new_table()
    if opened != start or _result_key(joined) != _result_key(
        python.apply(start, engine.Join("p1"))
    ):
        raise EngineSwitchError("the native core answers its start-up check differently")


def from_environment(
    environ: Mapping[str, str] | None = None,
    *,
    load: Callable[[str], ModuleType] = importlib.import_module,
) -> Rules:
    """The rules the environment asks for. Raises `EngineSwitchError` if it cannot give them."""
    mode = (os.environ if environ is None else environ).get(VARIABLE, "python")
    if mode not in MODES:
        raise EngineSwitchError(f"{VARIABLE}={mode!r} is not one of {', '.join(MODES)}")
    python = PythonRules()
    if mode == "python":
        return python
    native = CoreRules(make(_load(MODULE, load)))
    _check(python, native)
    try:
        version = metadata.version("crapless-core")
    except metadata.PackageNotFoundError:
        version = "unknown"
    event("engine_ready", mode=mode, core=version)
    return native if mode == "core" else ShadowRules(python, native)
