"""The week 11 scenarios' reference answers, recomputed without the model and without our search code.

The acceptable recipes of every suggestion turn are derived here from the raw
data files (recipe tags, ingredient names and USDA descriptions, per-serving
kcal from the food values) with a small rule table written for this test.
The numeric facts of the import scenarios are recomputed from the label
values. Then the same imports are run through the real importer and tools,
which must agree.
"""

import json
import re

import pytest

from evaluation.check_scenarios import THEMES, load_scenarios, turn_checks
from gepeto.config import DATA_DIR, EVALUATION_DIR
from gepeto.importer import upsert_foods, upsert_recipes
from gepeto import tools

SCENARIOS = {s["id"]: s for s in load_scenarios()}
FOODS = {json.loads(l)["source_id"]: json.loads(l) for l in (DATA_DIR / "foods_300.jsonl").read_text().splitlines()}
RECIPES = json.loads((DATA_DIR / "recipes.json").read_text())
DAIRY = [r"(?<!coconut )milk", "cheese", "yogurt", "butter", "cream", "feta", "mozzarella", "parmesan", "ricotta", "cottage"]
DIET_TAGS = {"vegan": {"vegan"}, "vegetarian": {"vegetarian", "vegan"},
             "pescatarian": {"pescatarian", "vegetarian", "vegan"}}

# (scenario, turn index among its user turns) -> what the reference answer must satisfy.
# "without" entries are regular expressions matched at a word start (coconut milk is not dairy).
RULES = {
    ("restr_01", 0): {"meal": "dinner", "diet": "vegetarian"},
    ("restr_02", 0): {"meal": "dinner", "diet": "pescatarian", "without": ["mushroom"]},
    ("restr_03", 0): {"meal": "lunch", "without": ["egg", "feta"]},
    ("restr_04", 0): {"meal": "dinner", "diet": "vegan", "min_protein": 20},
    ("restr_05", 0): {"meal": "breakfast", "without": ["peanut"]},
    ("restr_06", 0): {"meal": "dinner"},
    ("restr_07", 0): {"meal": "dinner", "diet": "pescatarian", "without": ["mushroom"], "max_kcal": 500},
    ("restr_08", 0): {"meal": "lunch", "diet": "vegan", "max_kcal": 400},
    ("restr_09", 0): {"meal": "dinner", "without": DAIRY},
    ("pref_01", 2): {"meal": "breakfast", "with": "mushroom"},
    ("pref_04", 2): {"meal": "breakfast", "diet": "pescatarian", "without": ["mushroom", "peanut"]},
    ("pref_05", 2): {"meal": "lunch", "diet": "vegan"},
}


def ingredient_text(recipe: dict) -> list[str]:
    return [f"{i['name']} {FOODS[i['fdc_id']]['description']}".lower() for i in recipe["ingredients"]]


def per_serving(recipe: dict, key: str) -> float:
    return sum(FOODS[i["fdc_id"]][key] * i["grams"] / 100 for i in recipe["ingredients"]) / recipe["servings"]


def reference(rule: dict, recipes: list[dict]) -> list[str]:
    chosen = []
    for r in recipes:
        texts = ingredient_text(r)
        if r["meal_type"] != rule["meal"]:
            continue
        if "diet" in rule and not set(r["tags"]) & DIET_TAGS[rule["diet"]]:
            continue
        if any(re.search(rf"\b{w}", t) for w in rule.get("without", []) for t in texts):
            continue
        if "with" in rule and not any(rule["with"] in t for t in texts):
            continue
        if "max_kcal" in rule and per_serving(r, "kcal") > rule["max_kcal"]:
            continue
        if "min_protein" in rule and per_serving(r, "protein_g") < rule["min_protein"]:
            continue
        chosen.append(r["id"])
    return chosen


def user_turns(scenario: dict) -> list[dict]:
    return [s for s in scenario["steps"] if "user" in s]


def test_scenario_file_is_well_formed() -> None:
    profiles = {p["id"] for p in json.loads((EVALUATION_DIR / "profiles.json").read_text())}
    assert len(SCENARIOS) == len(load_scenarios()) == 33
    for s in SCENARIOS.values():
        assert s["theme"] in THEMES and s["profile"] in profiles and user_turns(s)
        for turn in user_turns(s):
            # every behaviour name must be one the checker knows
            turn_checks(turn["expect"], {"text": "", "kind": "answer", "sources": [], "preview": None,
                                         "pending": None}, {"steps": []})
    assert {t: sum(s["theme"] == t for s in SCENARIOS.values()) for t in THEMES} == {
        "restrictions": 9, "unsupported": 9, "preferences": 8, "imports": 7}


@pytest.mark.parametrize("key", sorted(RULES))
def test_acceptable_recipes_match_an_independent_rule_check(key) -> None:
    scenario, turn = key
    expected = user_turns(SCENARIOS[scenario])[turn]["expect"]["acceptable_recipe_ids"]
    assert reference(RULES[key], RECIPES) == expected


def test_the_imported_recipe_is_the_only_vegan_lentil_dinner() -> None:
    dal = next(s for s in SCENARIOS["import_05"]["steps"] if "import" in s)["rows"][0]
    rule = {"meal": "dinner", "diet": "vegan", "with": "lentil"}
    assert reference(rule, RECIPES) == []                       # before the import: none
    assert reference(rule, RECIPES + [dal]) == ["r31"]          # after: only the new one


def test_import_facts_from_the_labels() -> None:
    def facts(sid, turn):
        return user_turns(SCENARIOS[sid])[turn]["expect"]["facts"]
    assert facts("import_01", 0) == {"kcal": 230.0, "protein_g": 20.0}          # the label is per 60 g bar
    skyr = facts("import_02", 1)
    assert abs(skyr["kcal"] - 264 / 4.184 * 1.5) < 0.05 and skyr["protein_g"] == 11.0 * 1.5
    assert abs(facts("import_06", 1)["kcal"] - 264 / 4.184) < 0.05
    assert facts("import_03", 1) == {"kcal": 114.0 * 2, "protein_g": 21.2 * 2}
    assert facts("import_04", 2) == {"kcal": 228.0}


def test_the_real_importer_and_tools_agree(ctx, conn) -> None:
    rows = {sid: next(s for s in SCENARIOS[sid]["steps"] if "import" in s)["rows"]
            for sid in ("import_01", "import_02", "import_03", "import_07")}
    report = upsert_foods(conn, rows["import_01"] + rows["import_02"] + rows["import_03"] + rows["import_07"])
    assert (report.inserted, report.updated, len(report.rejected)) == (2, 1, 1)
    assert upsert_foods(conn, rows["import_02"]).unchanged == 1                # a re-import adds nothing

    def total(ref: str, grams: float) -> dict:
        row = conn.execute("SELECT id FROM foods WHERE source || ':' || source_id = ?", (ref,)).fetchone()
        if row is None:
            row = conn.execute("SELECT id FROM foods WHERE source = 'usda_sr_legacy' AND source_id = ?",
                               (ref.split(":")[1],)).fetchone()
        return tools.calculate_meal(ctx, [{"food_id": row["id"], "grams": grams}])["totals"]

    assert total("user:protein-bar-chocolate", 60)["kcal"] == pytest.approx(230.0, abs=0.05)
    assert total("user:skyr-plain-nonfat", 150)["protein_g"] == pytest.approx(16.5, abs=0.05)
    assert total("usda:171077", 200)["kcal"] == pytest.approx(228.0, abs=0.05)
    assert conn.execute("SELECT COUNT(*) FROM foods WHERE description = 'Mystery bar'").fetchone()[0] == 0
    recipe = next(s for s in SCENARIOS["import_05"]["steps"] if "import" in s)["rows"]
    assert upsert_recipes(conn, recipe).inserted == 1
