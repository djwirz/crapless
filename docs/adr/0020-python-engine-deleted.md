# 20. The Python engine is deleted; the rules are the Rust core

Date: 2026-12-27
Status: Accepted. Slice 7 of rules-core's spec (its ADR 0008). Ends the switch of ADR 0018 and 0019 and the reference core of ADR 0011.

## Context
The live site has run on the core since 2026-12-21, on very little play. The spec had this step wait for more.

## Options considered
1. **Wait for more play**, keeping a way back by one setting.
2. **Delete now** and harden once the planned work is built.

## Decision
Option 2, Dan's call: the user base is small. `src/crapless/engine/` keeps the table types and calls the core; the Python rules, the switch, shadow mode, the reference core, the differential run and the golden traces are removed. The server logs the events the core returns.

## Why
One set of rules to change. The rules, house-edge, property and server tests here still run, against the pinned wheel.

## Consequences
- No switch back: redeploy an older commit.
- A rule change is made in rules-core and released as a new wheel before it can happen here.
- A stored room restores only if the core derives the events in its log. A test restores one written by the Python engine.
- Every test now pays the cost of the JSON boundary.
