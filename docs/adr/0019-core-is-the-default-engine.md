# 19. The native core is the server's default engine

Date: 2026-12-27
Status: Accepted. Changes the default of ADR 0018; its three modes and its refusal to start stay.

## Context
ADR 0018 made `python` the default until the core had run clean on the live site. rules-core slice 6 asks for the site to run on the core for a while with no `store_error`s and no rejected-differently report, and for a table to have been played on a phone. The site was set to `CRAPLESS_ENGINE=core` on 2026-12-21, so Render does build and run the pinned wheel, which ADR 0018 had left unproved.

## What was seen
From Render's logs, counts only, read 2026-12-27 by the watch (`scripts/render_watch.py`, which now first waits until the search shows its own request):
- **The week to 2026-12-27:** no `core_diff`, `core_error`, `store_error`, `room_frozen`, `error on table` or `error while ticking`. 4 tables made, 3 restored, 8 joins, 47 rolls. This includes the shadow trial.
- **From about 21:30 UTC on 2026-12-21 until 2026-12-27:** one table restored, no join and no roll. The site was on the core but idle.
- **2026-12-27, a table on a phone:** 1 table, 1 join, 6 rolls, no trouble lines.

From Dan: shadow mode was on with play before `core` was set, the site is on `core`, and play on a phone went well.

## Options considered
1. **Wait for more play.** Stronger evidence, but the games are played rarely and going back is one setting.
2. **Make `core` the default now.**

## Decision
Option 2. Unset or empty `CRAPLESS_ENGINE` means `core`. The tests ask for `python` unless told otherwise, so the Python engine stays tested until slice 7.

## Why
The live site already runs this way, so the change alters what a new or reset environment does, not what players get.

## Consequences
- **The evidence is thin.** Play on the core is small, and the logs do not say which engine answered or whether a person or the scripted player rolled.
- **In `core` mode nothing compares the two engines.** The difference report rests on the shadow trial and CI's differential run.
- **One visible difference:** the core lists bets and settlements by seat, then spot, which is the order `docs/events.md` gives; the Python engine used the order the bets went down, which that file says is not part of the contract. On the page this is the order of the spoken result lines and of elements drawn at different places. Amounts and outcomes are the same. The live site has shown the core's order since the switch. The browser test's kept screens are re-recorded to it; the GIF was not.
- To go back, set `CRAPLESS_ENGINE=python`. Removing the variable no longer does.
- The broadcast cost measured in ADR 0018 has still not been measured on Render.
- This does not start slice 7. The Python engine stays.
