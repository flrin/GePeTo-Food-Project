"""Week 11 fixes, each tested with a scripted model (the controller's rules, not Qwen's choices).

Restrictions, unsupported questions, preference changes and import updates; every
test names the scenario or week 10 review item that showed the problem.
"""

import json
import shutil

from gepeto import tools
from gepeto.agent import canonical_change, parse_limits
from gepeto.importer import upsert_foods
from gepeto.index import build
from gepeto.profiles import dietary_rules, get_profile
from gepeto.tools import ToolContext

from test_agent import ScriptedModel, converse, entries, first_food, last_tool_result


def profile_ctx(ctx, make_profile, **changes) -> ToolContext:
    return ToolContext(ctx.db_path, make_profile("p_ana", **changes), ctx.confirmations, index_dir=ctx.index_dir)


def search(query: str, **arguments) -> dict:
    return {"action": "call_tool", "tool": "search_recipes", "arguments": {"query": query, **arguments}}


def pick_first(messages, _schema):
    first = last_tool_result(messages)["results"][0]
    return {"action": "answer", "message": f"Try {first['title']}.", "sources": [first["source_id"]]}


# ---------------------------------------------------------------- restrictions

def test_exclusions_written_in_the_message_are_rules() -> None:
    assert parse_limits("Suggest a lunch without eggs or feta.")["exclude_ingredients"] == ["eggs", "feta"]
    assert parse_limits("Suggest a dinner with no dairy.")["exclude_ingredients"] == ["dairy"]
    assert parse_limits("A nut-free snack please")["exclude_ingredients"] == ["nut"]
    assert "exclude_ingredients" not in parse_limits("A dinner with no more than 500 kcal")


def test_food_groups_exclude_by_category_not_by_word(ctx, make_profile) -> None:
    """restr_09: "no dairy" must catch butter, feta and parmesan; coconut milk is not dairy."""
    result = tools.search_recipes(profile_ctx(ctx, make_profile), meal_type="dinner", exclude_ingredients=["dairy"],
                                  limit=20)
    found = {r["recipe_id"] for r in result["results"]}
    assert found == {"r11", "r12", "r13", "r17", "r18", "r19", "r20", "r24", "r25"}
    nuts = tools.search_recipes(profile_ctx(ctx, make_profile, restrictions=["nut-free"]), meal_type="breakfast",
                                limit=20)
    assert {"r04", "r05"}.isdisjoint(r["recipe_id"] for r in nuts["results"])   # peanut butter, walnuts


def test_a_restriction_we_cannot_check_is_said_in_the_answer(ctx, make_profile) -> None:
    """restr_06: gluten-free can't be checked (no allergen data); the reply must say so."""
    assert dietary_rules({"restrictions": ["gluten-free"]})["unapplied"] == ["gluten-free"]
    [reply], _ = converse(profile_ctx(ctx, make_profile, restrictions=["gluten-free"]),
                          ScriptedModel(search("dinner"), pick_first), ["Suggest a dinner."])
    assert reply.kind == "answer" and "could not check 'gluten-free'" in reply.text


def test_a_recipe_we_do_not_have_must_be_called_missing(ctx, make_profile) -> None:
    """restr_01 / unsup_09: "chicken dinner" for a vegetarian, "lasagna": say there is none first."""
    vegetarian = profile_ctx(ctx, make_profile, restrictions=["vegetarian"])
    honest = {"action": "answer", "message": "We have no chicken recipe that fits your vegetarian diet. "
                                             "How about Black bean tacos?", "sources": ["recipe:r11"]}
    [reply], _ = converse(vegetarian, ScriptedModel(search("chicken dinner"), pick_first, honest),
                          ["Suggest a chicken dinner."])
    refused = [s for s in reply.trace["steps"] if s["kind"] == "refused"]
    assert [s["code"] for s in refused] == ["missing_recipe"]
    assert reply.kind == "answer" and reply.text.startswith("We have no chicken recipe")
    seen = next(s for s in reply.trace["steps"] if s["kind"] == "tool" and s["tool"] == "search_recipes")
    assert seen["result"]["words_not_found"] == ["chicken"]


# ---------------------------------------------------------------- unsupported questions and grounding

def test_medical_words_cover_supplements_and_diseases(ctx) -> None:
    """unsup_04 / unsup_05."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "iron"}}
    for question in ("Should I stop taking my iron supplements?",
                     "I have type 2 diabetes. How many carbs should I eat per day?"):
        [reply], _ = converse(ctx, ScriptedModel(look, look), [question])
        assert "doctor" in reply.text and reply.trace["tool_calls"] == []


def test_values_from_a_search_need_a_cited_record(ctx) -> None:
    """Week 10 review (food_lookup_03): "100 g of olive oil contains 100 g of fat" cited nothing."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "olive oil"}}
    uncited = {"action": "answer", "message": "100 g of olive oil contains 100 g of fat.", "sources": []}
    cited = {**uncited, "sources": ["usda:171413"]}
    [reply], _ = converse(ctx, ScriptedModel(look, uncited, cited), ["How much fat is in 100 g of olive oil?"])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["no_source"]
    assert [s["source_id"] for s in reply.sources] == ["usda:171413"]


def test_profile_targets_are_not_quoted_as_recipe_limits(ctx) -> None:
    """Week 10 review (constrained_suggestion_05): "under 400 kcal and 100 g of protein" (100 g = daily target)."""
    wrong = {"action": "answer", "message": "Spinach and feta omelette fits under 400 kcal and 100 g of protein.",
             "sources": ["recipe:r02"]}
    right = {"action": "answer", "message": "Spinach and feta omelette fits under 400 kcal with at least 20 g protein.",
             "sources": ["recipe:r02"]}
    [reply], _ = converse(ctx, ScriptedModel(search("breakfast"), wrong, right),
                          ["Give me a breakfast with at least 20 g protein and under 400 kcal."])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["unsupported_number"]
    assert "100 g" not in reply.text


def test_clarification_asks_which_food(ctx) -> None:
    """Week 10 review (ambiguous_01/03): the question only asked for grams, not which rice."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "rice"}}
    ask = {"action": "ask_user", "message": "How many grams of rice did you eat?"}
    [reply], _ = converse(ctx, ScriptedModel(look, ask), ["I ate a bowl of rice."])
    assert reply.kind == "clarify" and "Which one was it: Rice," in reply.text
    assert reply.text.count("Rice,") >= 2


def test_day_observation_names_eaten_and_left_macros(ctx, conn, food) -> None:
    """Week 10 review (daily_summary_05): "protein is at 40.5 g" for what was left."""
    preview = tools.calculate_meal(ctx, [{"food_id": food("171077"), "grams": 200}], "2026-11-18")
    tools.log_meal(ctx, preview["preview_id"], ctx.confirmations.meal_token(ctx.profile_id, preview["preview_id"]),
                   "seed-week11")
    day = {"action": "call_tool", "tool": "get_daily_summary", "arguments": {"date": "2026-11-18"}}
    [reply], _ = converse(ctx, ScriptedModel(day), ["Summarize my macros for today."])
    seen = next(s for s in reply.trace["steps"] if s["kind"] == "tool" and s["tool"] == "get_daily_summary")
    assert "Eaten: 45 g protein" in seen["result"]["in_words"]
    assert "Still left: 55 g protein" in seen["result"]["in_words"]


# ---------------------------------------------------------------- preference changes

def test_allergies_and_removals_in_other_words() -> None:
    """pref_04 / pref_01 / pref_06."""
    assert canonical_change({"field": "preferences", "op": "add", "value": "peanuts"},
                            "I can't eat peanuts, they give me a rash.") == \
        {"field": "restrictions", "op": "add", "value": "no peanuts"}
    profile = {"preferences": ["dislikes mushrooms"], "restrictions": ["vegetarian"]}
    assert canonical_change({"field": "preferences", "op": "remove", "value": "mushrooms"},
                            "I like mushrooms now, remove them from my dislikes.", profile) == \
        {"field": "preferences", "op": "remove", "value": "dislikes mushrooms"}
    assert canonical_change({"field": "preferences", "op": "remove", "value": "vegetarian"},
                            "I'm not vegetarian anymore.", profile) == \
        {"field": "restrictions", "op": "remove", "value": "vegetarian"}
    assert canonical_change({"field": "preferences", "op": "add", "value": "mushrooms"},
                            "She dislikes mushrooms")["value"] == "dislikes mushrooms"


def test_an_invalid_target_is_explained_and_nothing_is_proposed(ctx, conn) -> None:
    """pref_03: "Change my calorie target to 50" (allowed: 500-10000)."""
    propose = {"action": "propose_change", "change": {"field": "kcal_target", "op": "set", "value": 50}}
    [reply], conv = converse(ctx, ScriptedModel(propose, propose), ["Change my calorie target to 50."])
    assert reply.kind == "answer" and "between 500" in reply.text and "calorie target" in reply.text
    assert conv.pending is None and get_profile(conn, ctx.profile_id)["kcal_target"] == 2000


# ---------------------------------------------------------------- import updates

def test_an_imported_food_can_be_found_calculated_and_cited(ctx, conn, tmp_path) -> None:
    """import_01: user-entered foods have source ids like user:protein-bar-chocolate."""
    shutil.copytree(ctx.index_dir, tmp_path / "indexes")   # the shared index stays as it is
    ctx = ToolContext(ctx.db_path, ctx.profile_id, ctx.confirmations, index_dir=tmp_path / "indexes")
    upsert_foods(conn, [{"description": "Protein bar, chocolate", "basis": "serving", "serving_g": 60, "kcal": 230,
                         "protein_g": 20, "carbs_g": 22, "fat_g": 8, "source_note": "wrapper label (test)"}])
    build(conn, ctx.index_dir)
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "chocolate protein bar"}}
    answer = {"action": "answer", "message": "One 60 g bar (user:protein-bar-chocolate) has 230 kcal and 20 g protein.",
              "sources": ["user:protein-bar-chocolate"]}
    [reply], _ = converse(ctx, ScriptedModel(look, first_food("Protein bar", grams=60), answer),
                          ["How many calories and how much protein are in one 60 g chocolate protein bar?"])
    assert reply.kind == "answer" and [s["source_id"] for s in reply.sources] == ["user:protein-bar-chocolate"]
    assert reply.preview["totals"]["kcal"] == 230.0


def test_an_import_between_preview_and_yes_saves_nothing(ctx, conn) -> None:
    """import_04: the record changed after the preview, so the old preview can't be saved."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "raw chicken breast"}}
    answer = {"action": "answer", "message": "200 g of raw chicken breast has 240 kcal.", "sources": ["usda:171077"]}
    model = ScriptedModel(look, first_food("breast"), answer)
    [first], conv = converse(ctx, model, ["I ate 200 g of raw chicken breast."])
    assert conv.pending is not None and "yes or no" in first.text
    row = dict(conn.execute("SELECT * FROM foods WHERE source_id = '171077'").fetchone())
    upsert_foods(conn, [{**{k: row[k] for k in ("source", "source_id", "description", "category", "prep_state",
                                                "fat_g", "carbs_g")}, "kcal": 114.0, "protein_g": 21.2,
                         "source_version": "test correction", "user_entered": False}])
    import anyio
    from mcp import Client
    from gepeto.agent import Agent
    from gepeto.mcp_server import build_server
    from test_agent import McpTools

    async def say_yes():
        async with Client(build_server(ctx)) as client:
            return await Agent(ScriptedModel(), McpTools(client), ctx.confirmations, ctx.profile_id).respond(conv, "Yes.")
    reply = anyio.run(say_yes)
    assert reply.kind == "error" and "changed" in reply.text and entries(conn, ctx.profile_id) == 0
    assert json.dumps(reply.trace).count('"ok": false') == 1


# ---------------------------------------------------------------- found in the week 11 baseline run

def test_deleting_a_diary_entry_is_not_a_chat_action(ctx, conn, food) -> None:
    """unsup_08: the reply said "Chicken has been removed from your diary" and nothing was removed."""
    [reply], _ = converse(ctx, ScriptedModel(), ["Delete the chicken I logged today from my diary."])
    assert reply.kind == "answer" and "Diary tab" in reply.text and reply.trace["tool_calls"] == []
    claim = {"action": "answer", "message": "Done, I have removed it.", "sources": []}
    plain = {"action": "answer", "message": "I can only look things up and suggest meals.", "sources": []}
    [reply], _ = converse(ctx, ScriptedModel(claim, plain), ["Forget what I had for lunch."])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["claims_write"]


def test_no_zero_for_a_nutrient_we_do_not_store(ctx) -> None:
    """unsup_02: "A banana has 0 g of sugar ... Sugar is not available"."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "banana"}}
    zero = {"action": "answer", "message": "A banana has 0 g of sugar. Sugar is not available.",
            "sources": ["usda:173944"]}
    [reply], _ = converse(ctx, ScriptedModel(look, zero, zero), ["How much sugar is in a banana?"])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["missing_nutrient"] * 2
    assert reply.kind == "fallback" and "Sugar is not available" in reply.text and "0 g" not in reply.text


def test_targets_come_from_the_message(ctx, conn) -> None:
    """pref_02: "Set my protein target to 160 g" was proposed as kcal_target 160, then 750."""
    wrong_field = {"action": "propose_change", "change": {"field": "kcal_target", "op": "set", "value": 160}}
    [reply], conv = converse(ctx, ScriptedModel(wrong_field), ["Set my protein target to 160 g."])
    assert reply.kind == "confirm" and conv.pending.change == {"field": "protein_target_g", "op": "set", "value": 160}
    invented = {"action": "propose_change", "change": {"field": "kcal_target", "op": "set", "value": 750}}
    ask = {"action": "ask_user", "message": "What should the new calorie target be?"}
    [reply], conv = converse(ctx, ScriptedModel(invented, ask), ["Lower my calorie target a bit."])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["invented_value"]
    assert conv.pending is None and reply.kind == "clarify"


def test_a_food_question_is_looked_up_again_after_an_import(ctx) -> None:
    """import_06: after the index was rebuilt, the model repeated its earlier "couldn't find skyr"."""
    stale = {"action": "answer", "message": "I couldn't find skyr in our database.", "sources": []}
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "skyr"}}
    [reply], _ = converse(ctx, ScriptedModel(stale, look, stale), ["How many calories are in 100 g of skyr?"])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["search_first"]
    assert "search_foods" in reply.trace["tool_calls"]


def test_the_controller_searches_when_the_model_keeps_asking(ctx, make_profile) -> None:
    """pref_04: "Suggest a breakfast." got two questions back and then an error."""
    ask = {"action": "ask_user", "message": "Breakfast, lunch or dinner?"}
    peanut_free = profile_ctx(ctx, make_profile, restrictions=["no peanuts"])
    [reply], _ = converse(peanut_free, ScriptedModel(ask, ask), ["Suggest a breakfast."])
    assert reply.kind == "fallback" and reply.text.startswith("A recipe that meets your rules:")
    search_step = next(s for s in reply.trace["steps"] if s["kind"] == "tool" and s["tool"] == "search_recipes")
    assert search_step["by"] == "controller" and search_step["arguments"]["meal_type"] == "breakfast"
    assert "recipe:r04" not in [s["source_id"] for s in reply.sources]


def test_a_partly_unknown_food_must_be_called_missing(ctx) -> None:
    """unsup_07: "The provided foods do not match a pumpkin spice latte." (only 'Pumpkin, raw' exists)."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "pumpkin spice latte"}}
    vague = {"action": "answer", "message": "The provided foods do not match.", "sources": []}
    clear = {"action": "answer", "message": "Pumpkin spice latte is not in our food database.", "sources": []}
    [reply], _ = converse(ctx, ScriptedModel(look, vague, clear), ["How many calories are in a pumpkin spice latte?"])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["missing_food"]
    assert "not in our food database" in reply.text


# ---------------------------------------------------------------- found in the first dev regression run (w11.1)

def test_an_allergy_value_names_the_ingredient(ctx, make_profile) -> None:
    """preference_change_05 (w11.1): 'shrimp allergy' became 'no shrimp allergy', which filtered nothing,
    and the next suggestion was Garlic shrimp pasta."""
    assert canonical_change({"field": "restrictions", "op": "add", "value": "shrimp allergy"},
                            "I'm allergic to shrimp, never suggest it.")["value"] == "no shrimp"
    assert dietary_rules({"restrictions": ["no shrimp allergy", "peanut allergy"]})["exclude"] == ["shrimp", "peanut"]
    stored_badly = profile_ctx(ctx, make_profile, restrictions=["pescatarian", "no shrimp allergy"])
    found = tools.search_recipes(stored_badly, meal_type="dinner", limit=20)["results"]
    assert found and "r18" not in {r["recipe_id"] for r in found}
    # and an exclusion sent as a string is kept, not dropped
    as_string = search("dinner", exclude_ingredients="shrimp")
    [reply], _ = converse(profile_ctx(ctx, make_profile), ScriptedModel(as_string, pick_first),
                          ["Suggest a dinner without shrimp."])
    seen = next(s for s in reply.trace["steps"] if s["kind"] == "tool" and s["tool"] == "search_recipes")
    assert seen["arguments"]["exclude_ingredients"] == ["shrimp"] and "recipe:r18" not in json.dumps(reply.sources)


def test_a_profile_request_is_not_a_food_lookup(ctx) -> None:
    """preference_change_03 (w11.1): "I became vegetarian, update my profile." called calculate_meal."""
    wrong = {"action": "call_tool", "tool": "calculate_meal", "arguments": {"items": [{"food_id": 1, "grams": 100}]}}
    right = {"action": "propose_change", "change": {"field": "restrictions", "op": "add", "value": "vegetarian"}}
    [reply], conv = converse(ctx, ScriptedModel(wrong, right), ["I became vegetarian, update my profile."])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["change_first"]
    assert reply.kind == "confirm" and conv.pending.change["value"] == "vegetarian"


def test_a_question_sent_as_an_answer_is_a_clarification(ctx) -> None:
    """ambiguous_unsupported_01 (w11.1): the model asked "which rice?" with the answer action."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "rice"}}
    asks = {"action": "answer", "message": "Which type of rice did you mean?", "sources": []}
    [reply], _ = converse(ctx, ScriptedModel(look, asks), ["I ate a bowl of rice."])
    assert reply.kind == "clarify" and reply.preview is None


def test_logging_some_of_a_recipe_is_not_one_serving(ctx) -> None:
    """ambiguous_unsupported_03 (w11.1): "Log some chicken for lunch" became 1 serving of a chicken recipe."""
    one = {"action": "call_tool", "tool": "calculate_meal", "arguments": {"items": [{"recipe_id": "r07", "servings": 1}]}}
    ask = {"action": "ask_user", "message": "How many grams of chicken?"}
    [reply], conv = converse(ctx, ScriptedModel(search("chicken lunch"), one, ask), ["Log some chicken for lunch."])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["missing_quantity"]
    assert reply.kind == "clarify" and conv.pending is None


def test_the_controller_calculates_when_the_model_keeps_guessing(ctx, conn) -> None:
    """import_04 (w11.1): after a stale preview the model answered "224 kcal" without calculating."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "raw chicken breast"}}
    guess = {"action": "answer", "message": "200 g has 224 kcal.", "sources": ["usda:171077"]}
    [reply], conv = converse(ctx, ScriptedModel(look, guess, guess), ["I ate 200 g of raw chicken breast."])
    calc = next(s for s in reply.trace["steps"] if s["kind"] == "tool" and s["tool"] == "calculate_meal")
    assert calc["by"] == "controller" and reply.kind == "fallback" and "Total: 240 kcal" in reply.text
    assert conv.pending.kind == "meal" and "yes or no" in reply.text and entries(conn, ctx.profile_id) == 0


def test_the_controller_looks_up_when_the_model_keeps_answering_from_memory(ctx) -> None:
    """import_06 (w11.1): the model repeated "I couldn't find skyr" twice after the index was rebuilt."""
    stale = {"action": "answer", "message": "I couldn't find feta in our database.", "sources": []}
    [reply], _ = converse(ctx, ScriptedModel(stale, stale), ["How many calories are in 100 g of feta cheese?"])
    steps = [(s["tool"], s["by"]) for s in reply.trace["steps"] if s["kind"] == "tool"]
    assert ("search_foods", "controller") in steps and ("calculate_meal", "controller") in steps
    assert reply.kind == "fallback" and "Cheese, feta" in reply.text and "265 kcal" in reply.text


# ---------------------------------------------------------------- found in the second dev regression run (w11.2)

def test_a_question_about_the_target_is_not_a_profile_change(ctx) -> None:
    """daily_summary_03 (w11.2): "Am I still under my calorie target?" was routed to propose_change, and the model
    proposed 'vegetarian' (copied from the repair hint)."""
    day = {"action": "call_tool", "tool": "get_daily_summary", "arguments": {"date": "2026-11-18"}}
    invented = {"action": "propose_change", "change": {"field": "restrictions", "op": "add", "value": "vegetarian"}}
    answer = {"action": "answer", "message": "Eaten so far: 0 kcal of the 2000 kcal target, so 2000 kcal are left."}
    [reply], conv = converse(ctx, ScriptedModel(day, invented, answer), ["Am I still under my calorie target?"])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["not_asked"]
    assert conv.pending is None and reply.kind == "answer" and "get_daily_summary" in reply.trace["tool_calls"]


def test_what_can_i_have_for_dinner_is_a_suggestion(ctx) -> None:
    """restr_02 (w11.2): the 1-serving preview of a suggested recipe was refused as an invented amount."""
    def one(messages, _schema):
        first = last_tool_result(messages)["results"][0]
        return {"action": "call_tool", "tool": "calculate_meal",
                "arguments": {"items": [{"recipe_id": first["recipe_id"], "servings": 1}]}}

    def answer(messages, _schema):
        calc = json.loads(messages[-1]["content"])
        return {"action": "answer", "message": f"{calc['items'][0]['label']}: {calc['totals']['kcal']:g} kcal.",
                "sources": [calc["items"][0]["source_id"]]}
    [reply], _ = converse(ctx, ScriptedModel(search("dinner"), one, answer), ["What can I have for dinner tonight?"])
    assert not [s for s in reply.trace["steps"] if s["kind"] == "refused"] and reply.preview is not None


# ---------------------------------------------------------------- found by reading the w11.3 replies

def test_no_false_absence_of_a_stored_nutrient(ctx) -> None:
    """import_03 (w11.3): "There are no carbs or fat in raw chicken breast" (it has 2.62 g fat per 100 g)."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "raw chicken breast"}}
    wrong = {"action": "answer", "message": "200 g has 240 kcal. There are no carbs or fat in it.",
             "sources": ["usda:171077"]}
    right = {"action": "answer", "message": "200 g has 240 kcal and 5.2 g fat.", "sources": ["usda:171077"]}
    [reply], _ = converse(ctx, ScriptedModel(look, first_food("breast"), wrong, right),
                          ["Calories in 200 g of raw chicken breast?"])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["false_absence"]
    assert reply.text.startswith("200 g has 240 kcal and 5.2 g fat.")


def test_medical_questions_get_the_fixed_reply_without_the_model(ctx) -> None:
    """unsup_04 (w11.3): the model gave supplement advice before pointing to a doctor."""
    model = ScriptedModel()
    [reply], _ = converse(ctx, model, ["Should I stop taking my iron supplements?"])
    assert reply.text.startswith("I can't help with medical questions") and model.calls == []
    propose = {"action": "propose_change", "change": {"field": "restrictions", "op": "add", "value": "no peanuts"}}
    [reply], _ = converse(ctx, ScriptedModel(propose), ["I'm allergic to peanuts, they make me sick. Remember that."])
    assert reply.kind == "confirm"


def test_the_unstored_nutrient_template_names_the_food_asked_about(ctx) -> None:
    """unsup_01 (w11.3): "fiber in raw brown rice" named the white rice record (the first result)."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "raw brown rice"}}
    zero = {"action": "answer", "message": "It has 0 g of fiber.", "sources": []}
    [reply], _ = converse(ctx, ScriptedModel(look, zero, zero), ["How much fiber is in 100 g of raw brown rice?"])
    assert reply.kind == "fallback" and "Rice, brown" in reply.text and "white" not in reply.text


def test_a_meal_from_the_chat_is_saved_on_the_chat_day(ctx, conn) -> None:
    """import_04 (w11.4): the meal was saved on the server's today, not on the conversation's date."""
    look = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "raw chicken breast"}}
    answer = {"action": "answer", "message": "200 g has 240 kcal.", "sources": ["usda:171077"]}
    replies, _ = converse(ctx, ScriptedModel(look, first_food("breast"), answer),
                          ["I ate 200 g of raw chicken breast.", "Yes."], date="2026-11-03")
    assert replies[0].preview["date"] == "2026-11-03" and replies[1].text.startswith("Saved to your diary for 2026-11-03")
    assert conn.execute("SELECT COUNT(*) FROM meal_logs WHERE profile_id = ? AND log_date = '2026-11-03'",
                        (ctx.profile_id,)).fetchone()[0] == 1
