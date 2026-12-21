"""Ask Render how the live service is doing and write the answer down.

Run by .github/workflows/watch.yml with a read-only key (services, deploys, logs). It:
  1. reads the latest deploys and fails if the newest one failed;
  2. searches the service's logs for the last few hours for the lines that mean trouble
     (`core_diff`, `core_error`, `store_error`, `room_frozen`) and counts them;
  3. reads /stats.json, which resets whenever the instance restarts;
  4. prints one JSON record and, under GitHub Actions, adds it to the run summary.

The record holds counts and a deploy commit, never a log line, so nothing a player typed can end up
here. Render keeps logs for seven days; the workflow keeps each record as an artifact for longer.
Fails (exit 1) on a failed deploy or any trouble line. A sleeping free instance is not trouble.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

API = "https://api.render.com/v1"
TROUBLE = ("core_diff", "core_error", "store_error", "room_frozen")
BAD_DEPLOY = {"build_failed", "update_failed", "pre_deploy_failed", "canceled"}
HOURS = 7  # The job runs every six hours; the extra hour makes the windows overlap.


def get(url: str, key: str | None = None) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read())


def trouble_count(key: str, owner: str, service: str, since: datetime, word: str) -> int:
    """How many log lines in the window contain `word`. Pages through the answer."""
    total = 0
    start = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    end = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for _ in range(20):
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
            return total
        start = page["nextStartTime"]
        end = page["nextEndTime"]
    return total


def main() -> int:
    key = os.environ["RENDER_API_KEY"]
    service = os.environ["RENDER_SERVICE_ID"]
    site = os.environ["SITE"]

    info = get(f"{API}/services/{service}", key)
    deploys = [d["deploy"] for d in get(f"{API}/services/{service}/deploys?limit=3", key)]
    latest = deploys[0]
    since = datetime.now(UTC) - timedelta(hours=HOURS)
    # The quotes matter: the five-minute `summary` line holds fields called core_diffs, core_errors
    # and store_errors, which a bare search for core_diff would count as trouble.
    lines = {
        w: trouble_count(key, info["ownerId"], service, since, f'"event":"{w}"') for w in TROUBLE
    }
    # A line the workflow's own wake-up request writes. If this is 0 the log search is not seeing
    # the logs, and a row of zeros above means nothing. Reported, not failed: logs can lag.
    canary = trouble_count(key, info["ownerId"], service, since, "healthz")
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
        "log_lines_last_hours": HOURS,
        "log_lines": lines,
        "log_search_canary": canary,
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
    problems += [f"{n} '{w}' log lines" for w, n in lines.items() if n]
    if problems:
        print("PROBLEM: " + "; ".join(problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
