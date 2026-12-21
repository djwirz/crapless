"""Input a core must refuse at the boundary (docs/core-boundary.md, ADR 0016).

`tests/golden/malformed.json` is the shared list: the same cases are run against the Rust core,
which has its own copy. It is written by hand because the inputs are the point. Here each case
goes through the reference core, which reads strictly; the Python engine itself is not involved
and does not change.
"""

import json
from pathlib import Path
from types import ModuleType
from typing import Any

import core_reference
import pytest
from core_adapter import make

from crapless.engine import Join, Rejected, Settings, canonical_json
from crapless.engine.apply import new_table as plain_new_table

VECTORS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "golden" / "malformed.json").read_text()
)
CASES: list[dict[str, Any]] = VECTORS["cases"]
SETTINGS_TEXT = canonical_json(VECTORS["settings"])
JOIN_ANA = '{"player":"ana","type":"join"}'


def bases() -> dict[str, str]:
    empty = core_reference.new_game_json(SETTINGS_TEXT)
    joined = json.loads(core_reference.apply_json(empty, JOIN_ANA))
    return {
        "settings": SETTINGS_TEXT,
        "empty_table": empty,
        "one_seat": canonical_json(joined["state"]),
    }


def build(spec: dict[str, Any]) -> str:
    if "text" in spec:
        text: str = spec["text"]
        return text
    text = bases()[spec["base"]]
    for old, new in spec["edits"]:
        assert text.count(old) == 1, f"{old!r} must occur exactly once in {spec['base']}"
        text = text.replace(old, new)
    return text


def answer(case: dict[str, Any]) -> dict[str, Any]:
    if case["call"] == "new_game_json":
        out = core_reference.new_game_json(build(case["settings"]))
    else:
        out = core_reference.apply_json(build(case["state"]), build(case["action"]))
    result: dict[str, Any] = json.loads(out)
    return result


def test_the_list_has_every_kind_of_case() -> None:
    assert {c["code"] for c in CASES} == {"malformed", "bad_settings", "bad_amount", "bad_dice"}
    assert len({c["name"] for c in CASES}) == len(CASES)


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c['call']}: {c['name']}")
def test_each_case_gets_its_code(case: dict[str, Any]) -> None:
    out = answer(case)
    assert out["ok"] is False, out
    assert out["code"] == case["code"], out
    assert out["reason"]


def test_an_accepted_action_is_still_accepted() -> None:
    out = json.loads(core_reference.apply_json(bases()["empty_table"], JOIN_ANA))
    assert out["ok"] is True


def _core_that_answers(text: str) -> ModuleType:
    core = ModuleType("fake_core")
    core.new_game_json = lambda settings: text  # type: ignore[attr-defined]
    core.apply_json = lambda state, action: text  # type: ignore[attr-defined]
    core.smallest_bet_json = lambda state, player: text  # type: ignore[attr-defined]
    return core


def refusal(code: str) -> str:
    return canonical_json({"ok": False, "code": code, "reason": "why"})


def test_the_adapter_turns_bad_settings_into_the_error_settings_raises() -> None:
    core = make(_core_that_answers(refusal("bad_settings")))
    with pytest.raises(ValueError, match="why") as error:
        core.new_table(Settings())
    assert not isinstance(error.value, Rejected)


def test_the_adapter_turns_malformed_into_an_error_not_a_rule() -> None:
    core = make(_core_that_answers(refusal("malformed")))
    state = plain_new_table()
    for call in (
        lambda: core.new_table(Settings()),
        lambda: core.apply(state, Join("ana")),
        lambda: core.smallest_bet(state, "ana"),
    ):
        with pytest.raises(ValueError, match="malformed: why") as error:
            call()
        assert not isinstance(error.value, Rejected)


def test_a_rule_refusal_is_still_rejected() -> None:
    core = make(_core_that_answers(refusal("not_seated")))
    with pytest.raises(Rejected) as error:
        core.apply(plain_new_table(), Join("ana"))
    assert error.value.code.value == "not_seated"
