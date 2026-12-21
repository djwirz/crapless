# 14. Keep tables in Neon when DATABASE_URL is set, and say only that tables can start over

Date: 2026-12-20
Status: Accepted. Supersedes ADR 0009. Builds on ADR 0011, 0012 and 0013.

## Context
ADR 0012 and 0013 built the store and the Neon adapter and left it off. Turning it on for the live site changes what players are told (spec §5), the Blueprint and the page's small print. Dan chose the wording below and to declare the variable in `render.yaml`. Setting its value on Render is Dan's own step, so this change can merge before the store is on.

## Options considered
1. **Keep the old line** ("Tables start over when the server sleeps"). False once the store is on.
2. **Say tables are kept.** False until the variable is set, and false for a room that is frozen or when Neon is down.
3. **"Tables can start over."** True with or without the store.

## Decision
- `render.yaml` declares `DATABASE_URL` with `sync: false`: the pooled Neon URL is pasted into Render's dashboard and never enters the repo. Unset, the server is memory-only exactly as under ADR 0009. Set, tables are kept (ADR 0012, 0013).
- The line under the dice reads "Play money only. Tables can start over." The server's notices ("The server restarted, so the table has started over", "...played under older rules, so this is a new one") are unchanged and are the specific words.
- Spec §5 and §6 now describe both cases.

## Why
The wording must be true on the day this merges, which may be before the variable is set, and afterwards. It also stays true when a room is frozen or Neon is unreachable.

## Consequences
- ADR 0009's decision (Render's free tier, memory only) is replaced by "Render's free tier, with tables kept in Neon when it is configured".
- Turning the store on is not tried: nothing here has run on Render with Neon. The first action after a quiet spell now waits for Render to wake and for Neon's compute to wake. Writes took about 120 ms from a laptop (ADR 0013); from Render they are unmeasured, and every table waits while one is in flight.
- The Neon project holds display names (the seat table), so the privacy note ADR 0003 asks for before sharing widely should say so.
- If writes from Render are too slow, the store becomes asynchronous in a later ADR.
