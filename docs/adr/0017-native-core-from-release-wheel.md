# 17. Crapless tests against the native core from a pinned release wheel

Date: 2026-12-21
Status: Accepted. The crapless side of rules-core ADR 0003 and ADR 0006 (slice 5).

## Context
rules-core builds the Rust core as the Python module `crapless_core` and publishes wheels as GitHub Release assets. Crapless has to run its whole suite through it (`CRAPLESS_CORE=crapless_core`, ADR 0011) and compare it with the Python engine, without the server depending on it yet.

## Decision
- `tests/core.lock` names the release tag and the SHA-256 of each wheel (Linux, macOS Intel, macOS Apple silicon).
- `scripts/install_core.py` downloads the wheel for this machine from that repository's release, **refuses to install it if the hash differs**, and installs it into the project environment.
- CI has a `core` job: install the pinned wheel, run the whole suite including the property file through it, then run `scripts/differential.py`.
- `uv.lock`, `pyproject.toml` and `render.yaml` are **not** changed. The server does not use the core until rules-core slice 6, and that change will pin the wheel in `uv.lock`.
- `scripts/differential.py` replays seeded random walks through the reference core and the native core from the same state text, with damaged copies of each action and `spot_options`/`smallest_bet` for every seat and spot, and requires identical text. Only the code of `malformed` and `bad_settings` is compared, not the sentence (ADR 0016).

## Consequences
- Changing the core is a tag in rules-core, then a one-file diff here (tag and hashes) that must pass this job.
- The job needs the network to reach GitHub. If the release disappears the job fails loudly, not silently.
- The job takes about eight minutes, the longest in the repo; it is kept whole rather than split because the property file is the strongest check.
- Not covered by this job: the macOS wheels (rules-core's release workflow tests them) and Render's build (slice 6).

## Correction (2026-12-21)
The "about eight minutes" above was an estimate made before the job had run. In CI it took about 1 minute 20 seconds: the whole suite, property file included, 1329 passed in about 61 seconds, and the differential run made 162,445 identical comparisons. The decision stands; the reason given for keeping the job whole (the property file is the strongest check) is not weakened, and it did not need splitting. Also, the pin in `uv.lock` that this ADR left to slice 6 came with ADR 0018.
