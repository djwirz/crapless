"""The log of a table: how it opens, and rebuilding it from its actions (ADR 0011).

The core derives the events of each action; `Result.events` carries them. Only opening a table,
which is not an action, and replaying a log are done here.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from crapless.engine.actions import Action
from crapless.engine.canonical import settings_to_json
from crapless.engine.core import apply, new_table
from crapless.engine.model import Event, Rejected, TableState
from crapless.engine.settings import Settings

RULES_VERSION = 1
"""Raised when a rule change alters what a past action sequence does (ADR 0011)."""


class Diverged(Exception):
    """A logged action the rules now refuse: the log and the rules no longer agree."""


@dataclass(frozen=True)
class Replayed:
    state: TableState
    events: tuple[Event, ...]
    """Starts with `table_opened`."""


def table_opened(settings: Settings) -> Event:
    """The first entry of a room. Its cause is the opening of the table, not an action."""
    data = {"settings": settings_to_json(settings), "rules_version": RULES_VERSION}
    return Event("crapless.table_opened", 1, data)


def replay(settings: Settings, actions: Iterable[Action]) -> Replayed:
    """Rebuild a table from its logged actions, with their events.

    Raises `Diverged` if an action is refused: a log holds only accepted actions.
    """
    state = new_table(settings)
    events = [table_opened(settings)]
    for action in actions:
        try:
            result = apply(state, action)
        except Rejected as rejected:
            raise Diverged(f"{action} is refused: {rejected.code}") from rejected
        events.extend(result.events)
        state = result.state
    return Replayed(state, tuple(events))
