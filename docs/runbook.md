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

## Which engine (ADR 0018, ADR 0019)
`CRAPLESS_ENGINE` in Render's dashboard: unset or `core` (the native core answers), `shadow` (Python answers; the core is checked against it on every call), `python` (the Python engine). Changing it restarts the service. A bad value, or a core that will not import or answer on this platform, stops the server starting, and Render keeps the old instance.
- `/stats.json` holds the same totals as `/stats`. `core_diffs` is calls where the core's text was not the Python engine's, `core_errors` is calls where it raised.
- In the logs search `core_diff` and `core_error`: each line has the table ref (when there is one), which call (`where`) and which part differed (`what`: `state`, `events`, `code`, `reason`, `options`). Never a state, a name or a code. Any `core_diff` is a bug in the port, or an ADR: the Python engine is right until it is deleted.
- Counts reset at every restart or sleep, and the Smoke check runs just after a deploy, so it cannot show a week's history. The five-minute `summary` line carries the counts while anyone is connected; read those and the `core_diff` lines over the trial.
- To go back: set `CRAPLESS_ENGINE=python`. Removing the variable does not go back: unset means `core`.
- **A second hand when nobody is free:** `scripts/bot_player.py` sits at a table over the WebSocket and plays it: pass line, odds, come bets, and rolling when it has the dice. It decides only from what `state` allows, so it has no rules of its own, and it counts any `rejected`. Pass the invite code in `CRAPLESS_TABLE` (never as an argument, and the script never prints it): `CRAPLESS_TABLE=... uv run --no-sync python scripts/bot_player.py --site https://crapless.onrender.com --rolls 25`. Play money only. It takes a seat, so stop it when done; a seat left behind shows as away.
- **Watch the live service** workflow (`watch.yml`, due every six hours, or by hand): asks Render, with a read-only key (`RENDER_API_KEY` in Actions secrets; services, deploys and logs, no environment variables), for the latest deploy and then counts log lines over the last 24 hours (GitHub starts scheduled jobs late, so the windows overlap widely; a run by hand takes up to 168, all Render keeps). Trouble: `core_diff`, `core_error`, `store_error`, `room_frozen`, `error on table`, `error while ticking`. Play: tables made or restored, joins, rolls, refusals. It also reads `/stats.json`. It first asks for `/healthz` and waits until the log search shows that request. It fails on a failed deploy, any trouble line, or a search that never sees its own request. Each run's record (counts and a commit, never a log line) is in the run summary and kept as the `render-watch` artifact for 90 days, so the evidence outlasts Render's seven days of logs. Revoke the key in Render's Account settings to stop it.
- **What the counts can say.** `core_diff` and `core_error` are only written in `shadow` mode, so in `core` mode their zeros say nothing: a core that fails there shows as `error on table` or `error while ticking`. A roll by the scripted player looks like anyone else's.

## Releasing
Merging to `main` deploys once CI passes. Store writes run on four threads; one table's writes go one at a time. A deploy restarts the server. With `DATABASE_URL` set, tables are rebuilt from Neon when their links are next opened; without it, every table starts over.

When Render reports a successful deploy to GitHub, the **Smoke check** workflow asks the live site for `/healthz` and the page, waiting through a cold start and retrying once. It shows that the site answers, not which commit is serving. It can also be run by hand from the Actions tab.

## Rooms kept in a store (ADR 0012, ADR 0013)
On the live site only when `DATABASE_URL` is set on Render (ADR 0014). `DATABASE_URL` (the pooled Neon URL) keeps rooms in Postgres; `CRAPLESS_DB` (a file path) keeps them in SQLite, which is for trying it locally, since Render's free tier wipes local files. Neither set: memory only. On Render, paste the pooled Neon URL into the service's environment as `DATABASE_URL` (the Blueprint declares it with `sync: false`); remove it to go back to memory only. The schema is made on first start. For Neon, read a room with `neon connection-string` and `psql`: `SELECT seq, type, data FROM events WHERE room = 'REF' ORDER BY seq`.
- **Log lines.** `table_restored` (a table was rebuilt from its log), `room_frozen` with a `why` (rules version, a gap, events that differ from what the rules derive, a seat without a record), `store_error` (a write or read failed; players see `not_saved` or "busy"). `/stats` totals and the five-minute `summary` carry `restored`, `frozen` and `store_errors`.
- **Reading a room.** `sqlite3 FILE "SELECT seq, type, data FROM events WHERE room = 'REF' ORDER BY seq"`. `cause` says who asked and whether the server did it (`origin`). Neither the invite code nor a seat token is in the file, only their hashes, but the `seats` table holds display names.
- **A frozen room** keeps its log and is never written to again; its link opens a new room.
- **Clearing a room.** Delete the file, or its rows, while the server is stopped. There is no automatic deletion of old rooms yet.

## Privacy
Logs hold seat numbers and table refs. They never hold names, seat tokens or table codes. `/stats` holds totals only. A store file, when one is used, holds seat numbers, dice, hashed codes and tokens, and display names in its `seats` table.
