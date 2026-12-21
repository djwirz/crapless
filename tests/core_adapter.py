"""Lets the unchanged tests drive any core (docs/core-boundary.md). The adapter lives in
`crapless.engine_core` so the server uses the same one (ADR 0018)."""

from crapless.engine_core import Core, install, make

__all__ = ["Core", "install", "make"]
