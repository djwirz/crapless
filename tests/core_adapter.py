"""Lets the unchanged tests drive any core that offers the boundary (docs/core-boundary.md).

`install` swaps the functions `crapless.core_boundary.make` builds in for `crapless.engine.apply`
and the rest, which is what the tests call. (The server does not patch anything: ADR 0018.)
"""

from types import ModuleType

import crapless.engine as engine
from crapless.core_boundary import Core, make

__all__ = ["Core", "install", "make"]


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
