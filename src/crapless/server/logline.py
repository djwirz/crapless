"""The server's structured log lines."""

import json
import logging

log = logging.getLogger("crapless")


def event(name: str, **fields: object) -> None:
    """One structured log line. Never pass a token, a table code or a player's name."""
    log.info(json.dumps({"event": name, **fields}, separators=(",", ":")))
