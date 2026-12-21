"""Compare the native core with the Python reference core, text for text.

    uv run python scripts/differential.py                  # the fixed seeds (what CI runs)
    uv run python scripts/differential.py --seeds 200 --steps 300

Seeded random walks (the same mix as the golden scenarios) are replayed through both cores from
the same state text. After each step the two answers must be identical bytes, refusal sentences
included. The sentence of `malformed` and `bad_settings` is not compared (ADR 0016);
everything else is.
Beside every real action it also tries damaged copies (loose numbers, missing or extra
fields, strangers) and asks both cores what each seat may do with each spot. The first
difference is printed and the exit status is 1 (docs/core-boundary.md).
"""

import argparse
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "scripts")]

import core_reference  # noqa: E402
import golden_export  # noqa: E402

from crapless.engine import Settings  # noqa: E402
from crapless.engine.canonical import action_to_json, bet_to_json, canonical_json, settings_to_json  # noqa: E402

# Values that are wrong in some way a core must answer, not crash on. Not here: -0, integers
# beyond 2**64 and lone surrogates, the documented differences (rules-core ADR 0005).
LOOSE: list[Any] = [0, -1, 1, 7, 1000, 2**53, 1.0, 2.5, True, None, "5", [], {}]
FIXED_SEEDS = list(range(1, 13))
OTHER_SETTINGS = Settings(starting_bankroll=40, come_odds_on_come_out=True)


def damaged(action: dict[str, Any]) -> list[dict[str, Any]]:
    """Copies of one action, each wrong in one way."""
    out: list[dict[str, Any]] = [{**action, "player": "nobody"}, {**action, "extra": 1}]
    for key in action:
        if key == "type":
            continue
        out.append({k: v for k, v in action.items() if k != key})
        out.extend({**action, key: value} for value in LOOSE)
    out.append({**action, "type": "nonsense"})
    return out


class Mismatch(Exception):
    pass


SENTENCE_FREE = ("malformed", "bad_settings")  # ADR 0016: only the code is shared for these


def code_only(text: str) -> str | None:
    """The code of a boundary-only refusal, whose sentence the two cores word differently."""
    try:
        answer = json.loads(text)
    except ValueError:
        return None
    if (
        isinstance(answer, dict)
        and answer.get("ok") is False
        and answer.get("code") in SENTENCE_FREE
    ):
        return str(answer["code"])
    return None


def same(what: str, reference: str, native: str) -> None:
    if reference == native:
        return
    if (code := code_only(reference)) is not None and code == code_only(native):
        return
    raise Mismatch(f"{what}\n  reference: {reference}\n  native:    {native}")


def walk(native: ModuleType, name: str, seed: int, steps: int, settings: Settings | None) -> int:
    script = golden_export.random_walk(name, seed, steps, settings)
    settings_text = canonical_json(settings_to_json(script.settings))
    state = core_reference.new_game_json(settings_text)
    same(f"{name}: new_game_json", state, native.new_game_json(settings_text))
    spots = [canonical_json(bet_to_json(b)) for b in golden_export._spots()]
    compared = 0
    for action in script.actions:
        raw = action_to_json(action)
        assert isinstance(raw, dict)
        for variant in [raw, *damaged(raw)]:
            text = canonical_json(variant)
            same(
                f"{name}: apply_json {text}",
                core_reference.apply_json(state, text),
                native.apply_json(state, text),
            )
            compared += 1
        answer = json.loads(core_reference.apply_json(state, canonical_json(raw)))
        if not answer["ok"]:
            continue
        state = canonical_json(answer["state"])
        players = [seat["player"] for seat in answer["state"]["seats"]] + ["nobody"]
        for player in players:
            same(
                f"{name}: smallest_bet_json {player}",
                core_reference.smallest_bet_json(state, player),
                native.smallest_bet_json(state, player),
            )
            for spot in spots:
                same(
                    f"{name}: spot_options_json {player} {spot}",
                    core_reference.spot_options_json(state, player, spot),
                    native.spot_options_json(state, player, spot),
                )
                compared += 1
    return compared


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=len(FIXED_SEEDS))
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--core", default="crapless_core")
    args = parser.parse_args()
    native = importlib.import_module(args.core)
    seeds = FIXED_SEEDS if args.seeds == len(FIXED_SEEDS) else list(range(1, args.seeds + 1))
    total = 0
    try:
        for seed in seeds:
            settings = OTHER_SETTINGS if seed % 4 == 0 else None
            total += walk(native, f"walk-{seed}", seed, args.steps, settings)
    except Mismatch as difference:
        print(f"DIFFERENT: {difference}")
        return 1
    print(f"identical: {total} comparisons over {len(seeds)} walks of {args.steps} steps")
    return 0


if __name__ == "__main__":
    sys.exit(main())
