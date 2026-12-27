"""Ask Render how the live service is doing and write the answer down.

Run by .github/workflows/watch.yml with a read-only key (services, deploys, logs). It:
  1. reads the latest deploys and fails if the newest one failed;
  2. asks for `/healthz` and searches the logs until that request's line appears, waiting a few
     minutes at most, so that what it searches next is there to be found;
  3. counts, over the last `HOURS`, the lines that mean trouble and the lines that mean play;
  4. reads /stats.json, which resets whenever the instance restarts;
  5. prints one JSON record and, under GitHub Actions, adds it to the run summary.

The record holds counts and a deploy commit, never a log line, so nothing a player typed can end up
here. Render keeps logs for seven days; the workflow keeps each record as an artifact for longer.
Fails (exit 1) on a failed deploy, any trouble line, or a log search that never sees its own
request. A sleeping free instance is not trouble, and nor is a window with no play.

`core_diff` and `core_error` are only logged in shadow mode (ADR 0018). In core mode a core that
fails shows as one of the server's own error lines.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

API = "https://api.render.com/v1"
# Events `event()` writes. The quotes matter: the five-minute `summary` line holds fields called
# core_diffs, core_errors and store_errors, which a bare search for core_diff would count.
TROUBLE_EVENTS = ("core_diff", "core_error", "store_error", "room_frozen")
# Plain lines from `log.exception` in server/app.py.
TROUBLE_TEXT = ("error on table", "error while ticking")
PLAY_EVENTS = ("table_created", "table_restored", "joined", "roll", "rejected")
BAD_DEPLOY = {"build_failed", "update_failed", "pre_deploy_failed", "canceled"}
# The job is due every six hours, but GitHub has started it as much as thirteen apart.
DEFAULT_HOURS = 24
MAX_PAGES = 20
CANARY_TRIES = 11
CANARY_WAIT_SECONDS = 30


def get(url: str, key: str | None = None) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read())


def line_count(key: str, owner: str, service: str, since: datetime, word: str) -> tuple[int, bool]:
    """How many log lines since `since` contain `word`, and whether there were more to read."""
    total = 0
    start = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    end = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for _ in range(MAX_PAGES):
        query = urllib.parse.urlencode(
            {
                "ownerId": owner,
                "resource": service,
                "text": word,
                "startTime": start,
                "endTime": end,
                "direction": "forward",
                "limit": 100,
            }
        )
        page = get(f"{API}/logs?{query}", key)
        total += len(page.get("logs", []))
        if not page.get("hasMore"):
            return total, False
        start = page["nextStartTime"]
        end = page["nextEndTime"]
    return total, True


def wait_for_canary(key: str, owner: str, service: str, site: str) -> int | None:
    """Ask for `/healthz` until the logs show it. Returns the seconds waited, or None if never.

    Only lines from just before this run count (the workflow's wake-up included), so an earlier
    run's requests cannot stand in for this one's.
    """
    started = datetime.now(UTC)
    since = started - timedelta(minutes=3)
    for attempt in range(CANARY_TRIES):
        if attempt:
            time.sleep(CANARY_WAIT_SECONDS)
        try:
            get(f"{site}/healthz")
        except (urllib.error.URLError, TimeoutError) as error:
            print(f"healthz: {type(error).__name__}", file=sys.stderr)
        if line_count(key, owner, service, since, "healthz")[0]:
            return int((datetime.now(UTC) - started).total_seconds())
    return None


def main() -> int:
    key = os.environ["RENDER_API_KEY"]
    service = os.environ["RENDER_SERVICE_ID"]
    site = os.environ["SITE"]

    info = get(f"{API}/services/{service}", key)
    deploys = [d["deploy"] for d in get(f"{API}/services/{service}/deploys?limit=3", key)]
    latest = deploys[0]
    owner = info["ownerId"]
    hours = int(os.environ.get("HOURS") or DEFAULT_HOURS)
    waited = wait_for_canary(key, owner, service, site)
    since = datetime.now(UTC) - timedelta(hours=hours)
    truncated: list[str] = []

    def count(label: str, text: str) -> int:
        total, more = line_count(key, owner, service, since, text)
        if more:
            truncated.append(label)
        return total

    trouble = {w: count(w, f'"event":"{w}"') for w in TROUBLE_EVENTS}
    trouble |= {w: count(w, w) for w in TROUBLE_TEXT}
    play = {w: count(w, f'"event":"{w}"') for w in PLAY_EVENTS}
    try:
        stats = get(f"{site}/stats.json")
    except (urllib.error.URLError, TimeoutError) as error:
        stats = {"unreachable": type(error).__name__}

    record = {
        "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "deploy": {
            "status": latest["status"],
            "commit": (latest.get("commit") or {}).get("id", "")[:7],
            "finished": latest.get("finishedAt"),
        },
        "log_lines_last_hours": hours,
        "log_lines": trouble,
        "play_lines": play,
        "counts_cut_short": truncated,
        "log_search_saw_this_run_after_seconds": waited,
        "stats": stats,
    }
    print(json.dumps(record, indent=2))

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(f"```json\n{json.dumps(record, indent=2)}\n```\n")
    with open("render-watch.json", "w", encoding="utf-8") as out:
        json.dump(record, out)

    problems = []
    if latest["status"] in BAD_DEPLOY:
        problems.append(f"latest deploy is {latest['status']}")
    problems += [f"{n} '{w}' log lines" for w, n in trouble.items() if n]
    if waited is None:
        problems.append(
            "the log search never saw this run's own request, so its zeros mean nothing"
        )
    if problems:
        print("PROBLEM: " + "; ".join(problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
