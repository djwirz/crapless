# Runbook

## A disputed roll
1. Ask for the **Table ref** and **last roll #**, shown at the bottom of the players panel. Neither lets anyone join the table. The ref is the room's id, 22 random characters; it is also the key in a store if one is on.
2. In the Render dashboard, open the `crapless` service and its **Logs** page. Widen the time range (it starts at the last hour) and search for the ref.
3. Find the line with `"event":"roll"` and that `"roll"` number.

| Field | Meaning |
|---|---|
| `seat` | Who threw. Seats are `p1`, `p2` and so on, in the order people sat. |
| `dice` | The two faces. |
| `point_before`, `point_after` | `null` is a come-out. |
| `bets_before` | Every bet on the table when the dice landed. |
| `working` | Place bets turned on for a come-out. |
| `settlements` | What happened to each bet: `outcome`, `amount`, `paid`, `returned`. |
| `bankrolls` | Every seat's bankroll afterwards. |

Check `settlements` against the rules in [spec §4](spec.md#4-rules-v1). Earlier `bet`, `working`, `pedantic`, `refill`, `passed` and `rejected` lines with the same ref show how the table got there. A `rejected` line with `stale_roll` is a bet that arrived after the dice. A Place bet of 4 on 2, 3, 11 or 12 means that seat had pedantic mode on when it was made.

**Limits.** Render's [logging docs](https://render.com/docs/logging) (read November 2026) give seven days of retention on the free workspace, and drop lines above a few thousand a minute. They do not say whether logs survive a redeploy or a sleep. This procedure has been checked against the app's log lines, not yet tried in Render's dashboard.

## Is it healthy?
- `/healthz` answers `{"status":"ok"}`.
- `/stats` shows totals since the last restart. `Errors` should be 0; if it is not, search the logs for `error`.
- A `summary` line with the same totals is logged every five minutes while anyone is connected.
- The first visit after about fifteen quiet minutes takes about a minute while the server wakes.

## Releasing
Merging to `main` deploys once CI passes. Store writes run on four threads; one table's writes go one at a time. A deploy restarts the server. With `DATABASE_URL` set, tables are rebuilt from Neon when their links are next opened; without it, every table starts over.

When Render reports a successful deploy to GitHub, the **Smoke check** workflow asks the live site for `/healthz` and the page, waiting through a cold start and retrying once. It shows that the site answers, not which commit is serving. It can also be run by hand from the Actions tab.

## Rooms kept in a store (ADR 0012, ADR 0013)
On the live site only when `DATABASE_URL` is set on Render (ADR 0014). `DATABASE_URL` (the pooled Neon URL) keeps rooms in Postgres; `CRAPLESS_DB` (a file path) keeps them in SQLite, which is for trying it locally, since Render's free tier wipes local files. Neither set: memory only. On Render, paste the pooled Neon URL into the service's environment as `DATABASE_URL` (the Blueprint declares it with `sync: false`); remove it to go back to memory only. The schema is made on first start. For Neon, read a room with `neon connection-string` and `psql`: `SELECT seq, type, data FROM events WHERE room = 'REF' ORDER BY seq`.
- **Log lines.** `table_restored` (a table was rebuilt from its log), `room_frozen` with a `why` (rules version, a gap, events that differ from what the rules derive, a seat without a record), `store_error` (a write or read failed; players see `not_saved` or "busy"). `/stats` totals and the five-minute `summary` carry `restored`, `frozen` and `store_errors`.
- **Reading a room.** `sqlite3 FILE "SELECT seq, type, data FROM events WHERE room = 'REF' ORDER BY seq"`. `cause` says who asked and whether the server did it (`origin`). Neither the invite code nor a seat token is in the file, only their hashes, but the `seats` table holds display names.
- **A frozen room** keeps its log and is never written to again; its link opens a new room.
- **Clearing a room.** Delete the file, or its rows, while the server is stopped. There is no automatic deletion of old rooms yet.

## Trying the native core (ADR 0018)
The server can run on the Rust core, on Python, or on Python with the core checking its answers. Which is `CRAPLESS_ENGINE` in the service's environment on Render (declared in `render.yaml` with `sync: false`, so set it in the dashboard; unset means `python`). Changing it restarts the service.
1. **`shadow`.** Python decides and players see only its answers. The core is asked the same questions. Play a table, then open `/stats`: **Rules** says `shadow`, and **Core differed from Python**, **Core failed where Python did not** and **Store errors** should all be 0. In the logs, search for `core_differs` and `core_error` (each has the table ref, the call, the action's type and how it differed, never a name) and for `engine_ready` at start-up (mode and the core's version).
2. **`core`.** When shadow has stayed at 0 through a few real tables, set `core` and play on a phone. The same three numbers apply.
3. **Back.** Set `CRAPLESS_ENGINE` to `python`, or delete it. Tables come back only if `DATABASE_URL` is set.
- **The server will not start** if the value is not `python`, `core` or `shadow`, or if the core cannot be loaded or fails its start-up check. The log names the variable and why, and Render keeps the previous deploy. It never falls back to Python by itself.
- **The build needs the wheel.** `render.yaml` builds with `--extra core`, which downloads the wheel from the rules-core GitHub Release named in `pyproject.toml` and checks its hash from `uv.lock`. If that download fails the deploy fails; the old deploy keeps serving.
- **A new core:** change the tag in the three wheel URLs in `pyproject.toml`, run `uv lock`, check the three hashes in the diff against the release's `SHA256SUMS`, and let CI's `core` job pass.
- Whether the live default should become `core` is Dan's call, in its own pull request.

## Privacy
Logs hold seat numbers and table refs. They never hold names, seat tokens or table codes. `/stats` holds totals only. A store file, when one is used, holds seat numbers, dice, hashed codes and tokens, and display names in its `seats` table.
