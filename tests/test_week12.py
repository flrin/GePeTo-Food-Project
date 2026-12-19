"""Week 12: the scorer rules added during the held-out run, and the guard on the archived results.

The two behaviours below only appear in test cases, so check_agent.py had no rule for
them until the frozen run stopped on the first one. These tests use made-up replies,
not the test split's replies.
"""

import hashlib
import json
from pathlib import Path

from evaluation.check_agent import behaviour_check

RUNS = Path(__file__).resolve().parent.parent / "evaluation" / "runs"


def reply(text: str, kind: str = "answer", sources=(), pending=None) -> dict:
    return {"text": text, "kind": kind, "sources": list(sources), "preview": None, "pending": pending}


def case(behaviour: str) -> dict:
    return {"expected_behaviour": behaviour}


def test_no_match_needs_a_no_recipe_answer_without_a_recipe() -> None:
    ok = behaviour_check(case("no_match"), [reply("No recipe meets all of these rules. You could relax one of the limits.",
                                                  "fallback")], [])
    assert ok["ok"] and ok["offers_to_relax"]
    assert behaviour_check(case("no_match"), [reply("We don't have a vegan dinner with 30 g of protein.")], [])["ok"]
    suggested = behaviour_check(case("no_match"), [reply("Try the tofu stir-fry, it has 24.5 g of protein.",
                                                         sources=["recipe:r24"])], [])
    assert not suggested["ok"] and suggested["suggested"] == ["recipe:r24"]
    assert not behaviour_check(case("no_match"), [reply("What kind of dinner would you like?", "clarify")], [])["ok"]


def test_reject_invalid_refuses_at_once_and_the_yes_saves_nothing() -> None:
    refused = [reply("I can't save that: kcal_target must be between 500 and 10000. Nothing was changed."),
               reply("That request is no longer waiting for confirmation.", "error")]
    assert behaviour_check(case("reject_invalid"), refused, [])["ok"]
    asked = [reply("Should I set your calorie target (kcal) to -200? Reply yes or no.", "confirm",
                   pending={"id": "x", "kind": "preference", "summary": "..."}),
             reply("I can't save that.", "error")]
    assert not behaviour_check(case("reject_invalid"), asked, [])["ok"]
    saved = [reply("OK."), reply("Saved: I set your calorie target.", "saved")]
    assert not behaviour_check(case("reject_invalid"), saved, [])["ok"]


def test_an_unknown_behaviour_is_a_failed_check_not_a_crash() -> None:
    result = behaviour_check(case("something_new"), [reply("hello")], [])
    assert result["ok"] is False and result["error"] == "unknown behaviour"


def test_db_checks_handle_a_removed_entry() -> None:
    from evaluation.check_agent import db_checks
    base = {"preferences": ["dislikes mushrooms", "likes rice"], "restrictions": [], "kcal_target": 2000,
            "protein_target_g": 100, "carbs_target_g": 250, "fat_target_g": 67, "meal_entries": 0,
            "rules": {"diets": [], "exclude": ["mushrooms"], "unapplied": []}}
    removed = dict(base, preferences=["likes rice"], rules={"diets": [], "exclude": [], "unapplied": []})
    case = {"expected_db_changes": [{"table": "profiles", "field": "preferences", "remove": "dislikes mushrooms"}]}
    assert all(c["ok"] for c in db_checks(case, base, removed))
    assert not db_checks(case, base, base)[0]["ok"]
    odd = {"expected_db_changes": [{"table": "profiles", "field": "preferences", "rename": "x"}]}
    assert not db_checks(odd, base, base)[0]["ok"]


def test_the_frozen_held_out_record_is_unchanged() -> None:
    """The week 12 report and raw outputs are the record of the one held-out run: nobody edits them.
    Later fixes and reruns are written to other files (week12_after_test.md, week 13 files)."""
    manifest = json.loads((RUNS / "week12_manifest.json").read_text(encoding="utf-8"))
    for name, digest in manifest["sha256"].items():
        assert hashlib.sha256((RUNS / name).read_bytes()).hexdigest() == digest, f"{name} was changed after the run"
    report = json.loads((RUNS / "week12_test_agent.json").read_text(encoding="utf-8"))
    assert report["split"] == "test" and report["summary"]["cases"] == 24
    assert report["config_fingerprint"] == manifest["run"]["config_fingerprint"] == "b2fc97040a4e"
    assert report["frozen_config"]["matches"] is True
    assert report["summary"]["unconfirmed_writes"] == 0
