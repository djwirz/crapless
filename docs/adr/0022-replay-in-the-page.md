# 22. The page replays a table with the core from the release package

Date: 2026-12-27
Status: Accepted. The page side of slice 8 of [rules-core's replay spec](https://github.com/djwirz/rules-core/blob/main/docs/slice-8-replay.md); builds on ADR 0017 and ADR 0021.

## Context
The server answers `history` (ADR 0021). To replay it the page needs the rules core. Until now the page held no rules, and Render's build has no Rust.

## Options considered
1. **The WebAssembly package attached to the rules-core release**, pinned by URL in `web/package.json` with its hash in the lockfile (rules-core ADR 0009).
2. **Have the server replay and send the steps.** No new dependency, but it is not what the slice is for, and it spends Render's small CPU.
3. **A second replay written in TypeScript.** Two sets of rules to keep the same.

## Decision
Option 1.

- The package and the wheel come from the same release tag. A test fails if they differ.
- It is fetched only when Replay is first opened.
- The page only derives again what the server decided. It shows nothing unless every action is accepted and the last state is, byte for byte, the server's.
- A call into the core that throws is not caught and retried: the page says it cannot replay until reloaded (rules-core ADR 0010).

## Why
One set of rules on both sides, no new account or secret, and no Rust on Render.

## Consequences
- A core bump now moves two pins: `pyproject.toml` (with `uv.lock`) and `web/package.json` (with its lockfile).
- The deploy depends on the GitHub release for the page too, as it already did for the wheel.
- `npm ci` refuses a package whose contents no longer match the lockfile's hash. Tried with npm 10.9 and an empty cache; with the good copy already cached it installs that copy.
- A replay of a room at the 10,000 cap takes about a second on a laptop and several seconds with its CPU slowed. Not timed on a phone (rules-core `docs/performance.md`).
