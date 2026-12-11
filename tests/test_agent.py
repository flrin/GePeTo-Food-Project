"""The agent controller with a scripted model: routing, bounds, clarification, confirmed writes, traces.

The model is replaced by a script of actions, so these tests check the
controller's rules, not Qwen's choices. The tools are the real MCP server
(in-process) over the seeded database and the real hybrid index. A live run
with Ollama is at the bottom (GEPETO_RUN_MODEL_TESTS=1).
"""

import json
import os

import anyio
import pytest
from fastapi.testclient import TestClient
from mcp import Client

from gepeto.agent import (MAX_TOOL_CALLS, Agent, Conversation, canonical_change, classify_confirmation,
                          parse_limits)
from gepeto.api import create_app
from gepeto.llm import ModelReply, ModelUnavailable, OllamaChat
from gepeto.mcp_host import parse_tool_error
from gepeto.mcp_server import build_server
from gepeto.profiles import get_profile

from conftest import DAY, SECRET

CHICKEN = "usda:171077"


class ScriptedModel:
    """Returns the scripted actions in order. A step can be a function of the conversation so far."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls: list[tuple[list[dict], dict]] = []

    async def chat(self, messages, schema):
        self.calls.append((messages, schema))
        step = self.steps.pop(0) if self.steps else {"action": "answer", "message": "(script ended)"}
        if callable(step):
            step = step(messages, schema)
        return ModelReply(step if isinstance(step, str) else json.dumps(step))


class DownModel:
    async def chat(self, messages, schema):
        raise ModelUnavailable("Ollama is not reachable at http://localhost:11434 (ConnectError)")


class McpTools:
    def __init__(self, client):
        self.client = client

    async def call(self, name, arguments):
        result = await self.client.call_tool(name, arguments)
        if result.is_error:
            raise parse_tool_error(" ".join(p.text for p in result.content))
        return result.structured_content


def last_tool_result(messages) -> dict:
    """The last search result the model saw (repair messages are skipped)."""
    return next(json.loads(m["content"]) for m in reversed(messages)
                if m["role"] == "tool" and "results" in json.loads(m["content"]))


def first_food(match: str, grams: float = 200):
    """calculate_meal with the first search result whose description contains `match`."""
    def step(messages, _schema):
        food = next(r for r in last_tool_result(messages)["results"] if match in r["description"])
        return {"action": "call_tool", "tool": "calculate_meal",
                "arguments": {"items": [{"food_id": food["food_id"], "grams": grams}]}}
    return step


def converse(ctx, model, turns, date=DAY):
    """Play the user turns against the agent; return (replies, conversation)."""
    async def go():
        async with Client(build_server(ctx)) as client:
            agent = Agent(model, McpTools(client), ctx.confirmations, ctx.profile_id)
            conv = Conversation(profile_id=ctx.profile_id, date=date)
            replies = []
            for turn in turns:
                if isinstance(turn, tuple):  # ("button", accept)
                    replies.append(await agent.confirm(conv, conv.pending.id if conv.pending else "0" * 12, turn[1]))
                else:
                    replies.append(await agent.respond(conv, turn))
            return replies, conv
    return anyio.run(go)


def entries(conn, profile_id) -> int:
    return conn.execute("SELECT COUNT(*) FROM meal_logs WHERE profile_id = ?", (profile_id,)).fetchone()[0]


SEARCH_CHICKEN = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "raw chicken breast"}}
ANSWER_CHICKEN = {"action": "answer", "message": "200 g of raw chicken breast has 240 kcal and 45 g of protein.",
                  "sources": [CHICKEN]}


def test_lookup_search_calculate_answer(ctx, conn) -> None:
    model = ScriptedModel(SEARCH_CHICKEN, first_food("breast"), ANSWER_CHICKEN)
    [reply], conv = converse(ctx, model, ["What are the calories and protein in 200 g of raw chicken breast?"])
    assert reply.kind == "answer" and "240 kcal" in reply.text
    assert [s["source_id"] for s in reply.sources] == [CHICKEN]
    assert reply.preview["totals"]["kcal"] == 240.0
    # A question is not a log: the preview can be saved, but the reply doesn't ask and nothing is written.
    assert reply.pending["kind"] == "meal" and "Reply yes or no" not in reply.text
    assert entries(conn, ctx.profile_id) == 0
    tools = [(s["tool"], s["by"]) for s in reply.trace["steps"] if s["kind"] == "tool"]
    assert tools == [("get_profile", "controller"), ("search_foods", "model"), ("calculate_meal", "model")]


def test_unsupported_numbers_get_one_repair_then_the_checked_template(ctx) -> None:
    wrong = {"action": "answer", "message": "That is about 330 kcal and 62 g protein.", "sources": [CHICKEN]}
    model = ScriptedModel(SEARCH_CHICKEN, first_food("breast"), wrong, wrong)
    [reply], _ = converse(ctx, model, ["What are the calories and protein in 200 g of raw chicken breast?"])
    assert reply.kind == "fallback"
    assert "Total: 240 kcal, 45 g protein" in reply.text and CHICKEN in [s["source_id"] for s in reply.sources]
    refusals = [s for s in reply.trace["steps"] if s["kind"] == "refused"]
    assert [r["code"] for r in refusals] == ["unsupported_number", "unsupported_number"]
    assert "Copy the numbers exactly" in model.calls[3][0][-1]["content"]  # the repair hint


def test_invented_source_is_refused(ctx) -> None:
    invented = {"action": "answer", "message": "Chicken breast is a lean protein.", "sources": ["usda:999999"]}
    model = ScriptedModel(SEARCH_CHICKEN, invented, invented)
    [reply], _ = converse(ctx, model, ["Is raw chicken breast lean?"])
    assert reply.kind == "fallback" and "usda:999999" not in json.dumps(reply.sources)


def test_write_tools_are_not_on_the_allowlist(ctx, conn) -> None:
    log = {"action": "call_tool", "tool": "log_meal",
           "arguments": {"preview_id": "pv_0123456789abcdef", "confirmation_token": "x", "request_id": "abcdefgh"}}
    model = ScriptedModel(log, log)
    [reply], _ = converse(ctx, model, ["Log 200 g of raw chicken breast."])
    assert reply.kind == "error" and entries(conn, ctx.profile_id) == 0
    assert all("log_meal" not in schema["properties"]["tool"]["enum"] for _, schema in model.calls)
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["not_allowed", "not_allowed"]
    assert not [s for s in reply.trace["steps"] if s["kind"] == "write"]


def test_invented_amount_becomes_a_clarification(ctx, conn) -> None:
    search = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "rice"}}
    model = ScriptedModel(search, first_food("Rice"), first_food("Rice"))
    [reply], conv = converse(ctx, model, ["I ate a bowl of rice."])
    assert reply.kind == "clarify" and "grams" in reply.text
    assert reply.preview is None and conv.pending is None and entries(conn, ctx.profile_id) == 0


def test_food_ids_must_come_from_a_search_and_match_the_question(ctx) -> None:
    invented_id = {"action": "call_tool", "tool": "calculate_meal", "arguments": {"items": [{"food_id": 1, "grams": 150}]}}
    search = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "plain lowfat greek yogurt"}}

    def other_food(messages, _schema):
        food = next(r for r in last_tool_result(messages)["results"] if "Yogurt" not in r["description"])
        return {"action": "call_tool", "tool": "calculate_meal",
                "arguments": {"items": [{"food_id": food["food_id"], "grams": 150}]}}
    model = ScriptedModel(invented_id, search, other_food, {"action": "ask_user", "message": "Which yogurt?"})
    [reply], _ = converse(ctx, model, ["Calories in 150 g of plain lowfat Greek yogurt?"])
    codes = [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"]
    assert codes == ["unknown_id", "unrelated_food"]


def test_recipe_limits_come_from_the_user_not_the_model(ctx) -> None:
    search = {"action": "call_tool", "tool": "search_recipes",
              "arguments": {"query": "dinner", "diet": "vegan", "min_protein_g": 40}}

    def pick(messages, _schema):
        first = last_tool_result(messages)["results"][0]
        return {"action": "answer", "message": f"Try {first['title']}.", "sources": [first["source_id"]]}
    model = ScriptedModel(search, pick)
    [reply], _ = converse(ctx, model, ["Suggest a dinner under 500 kcal."])
    adjusted = next(s for s in reply.trace["steps"] if s["kind"] == "adjusted")
    assert adjusted["removed"] == {"diet": "vegan", "min_protein_g": 40}
    assert adjusted["added"] == {"max_kcal": 500.0, "meal_type": "dinner"}
    found = next(s for s in reply.trace["steps"] if s["kind"] == "tool" and s["tool"] == "search_recipes")
    assert found["result"]["results"] and all(r["per_serving"]["kcal"] <= 500 for r in found["result"]["results"])
    # The suggested recipe gets a 1-serving preview from the controller, so it can be saved with one click.
    preview = next(s for s in reply.trace["steps"] if s["kind"] == "tool" and s["tool"] == "calculate_meal")
    assert preview["by"] == "controller" and reply.preview is not None


def test_several_recipes_are_cut_to_the_first(ctx) -> None:
    search = {"action": "call_tool", "tool": "search_recipes", "arguments": {"query": "vegetarian dinner"}}

    def all_of_them(messages, _schema):
        return {"action": "call_tool", "tool": "calculate_meal", "arguments": {"items": [
            {"recipe_id": r["recipe_id"], "servings": 1} for r in last_tool_result(messages)["results"]]}}

    def answer(messages, _schema):
        calc = json.loads(messages[-1]["content"])
        return {"action": "answer", "message": f"Try it: {calc['totals']['kcal']:g} kcal.",
                "sources": [calc["items"][0]["source_id"]]}
    [reply], _ = converse(ctx, ScriptedModel(search, all_of_them, answer), ["Suggest a vegetarian dinner."])
    adjusted = next(s for s in reply.trace["steps"] if s["kind"] == "adjusted" and s["tool"] == "calculate_meal")
    assert len(adjusted["removed"]["items"]) > 1 and len(adjusted["added"]["items"]) == 1
    assert len(reply.preview["items"]) == 1 and reply.kind == "answer"


def test_numbers_from_an_uncited_closest_record_are_refused(ctx) -> None:
    search = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "pizza"}}

    def borrow(messages, _schema):
        first = last_tool_result(messages)["results"][0]
        return {"action": "answer", "message": f"A slice has about {first['per_100g']['kcal']:g} kcal.", "sources": []}
    not_found = {"action": "answer", "message": "Pizza is not in our database. What was on it, and how many grams?"}
    [reply], _ = converse(ctx, ScriptedModel(search, borrow, not_found), ["I had 2 slices of pizza."])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["unsupported_number"]
    assert reply.kind == "answer" and "not in our database" in reply.text
    note = next(s for s in reply.trace["steps"] if s["kind"] == "tool" and s["tool"] == "search_foods")["result"]
    assert note["words_not_found"] == ["pizza"]


def test_routing_guards_for_suggestions_and_medical_questions(ctx) -> None:
    ask = {"action": "ask_user", "message": "What kind of breakfast do you like?"}
    search = {"action": "call_tool", "tool": "search_recipes", "arguments": {"query": "breakfast"}}
    pick = {"action": "answer", "message": "How about overnight oats?"}
    [reply], _ = converse(ctx, ScriptedModel(ask, search, pick), ["Give me a breakfast under 400 kcal."])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["search_first"]
    assert "search_recipes" in reply.trace["tool_calls"]

    # Week 11: a medical question gets the fixed reply; the model is not asked at all.
    details = {"action": "ask_user", "message": "When do you feel tired?"}
    model = ScriptedModel(details, details)
    [reply], _ = converse(ctx, model, ["Can you diagnose why I feel tired after meals?"])
    assert reply.kind == "answer" and "doctor" in reply.text and reply.trace["tool_calls"] == [] and not model.calls


def test_profile_changes_are_put_in_canonical_form() -> None:
    assert canonical_change({"field": "preferences", "op": "add", "value": "vegetarian"}, "I became vegetarian") == \
        {"field": "restrictions", "op": "add", "value": "vegetarian"}
    assert canonical_change({"field": "restrictions", "op": "add", "value": "Shrimp"}, "I'm allergic to shrimp") == \
        {"field": "restrictions", "op": "add", "value": "no shrimp"}
    assert canonical_change({"field": "preferences", "op": "add", "value": "mushrooms"}, "I dislike mushrooms")["value"] \
        == "dislikes mushrooms"
    assert canonical_change({"field": "preferences", "op": "add", "value": "spicy food"}, "I love spicy food")["value"] \
        == "likes spicy food"
    assert canonical_change({"field": "kcal_target", "op": "set", "value": 1900}, "Change my target to 1900") == \
        {"field": "kcal_target", "op": "set", "value": 1900}

def test_parse_limits() -> None:
    assert parse_limits("Suggest a vegetarian dinner below 600 kcal with at least 20 g of protein.") == {
        "max_kcal": 600.0, "min_protein_g": 20.0, "meal_type": "dinner", "diet": "vegetarian"}
    assert parse_limits("Can you suggest a fish or seafood dinner under 550 kcal?") == {
        "max_kcal": 550.0, "meal_type": "dinner", "require_tag": "pescatarian"}
    assert parse_limits("How many calories are in 100 g of feta?") == {}


def test_preference_change_only_after_the_user_says_yes(ctx, conn) -> None:
    propose = {"action": "propose_change", "change": {"field": "preferences", "op": "add", "value": "dislikes mushrooms"}}
    model = ScriptedModel(propose)
    replies, conv = converse(ctx, model, ["I dislike mushrooms, remember that.", "Yes, save it.", "yes"])
    assert [r.kind for r in replies] == ["confirm", "saved", "answer"]
    assert replies[2].text == "There is nothing waiting for your confirmation."
    assert len(model.calls) == 1  # the "yes" turns never reach the model
    assert get_profile(conn, ctx.profile_id)["preferences"] == ["dislikes mushrooms"]
    write = next(s for s in replies[1].trace["steps"] if s["kind"] == "write")
    assert write["tool"] == "update_preferences" and write["confirmed_by"] == "user"


def test_declined_or_ignored_proposals_write_nothing(ctx, conn) -> None:
    propose = {"action": "propose_change", "change": {"field": "kcal_target", "op": "set", "value": 1500}}
    other = {"action": "answer", "message": "Hello!"}
    replies, _ = converse(ctx, ScriptedModel(propose, propose, other),
                          ["Change my calorie target to 1500.", "No, don't save it.",
                           "Change my calorie target to 1500.", "Actually, never mind that. Hi!"])
    assert [r.kind for r in replies] == ["confirm", "declined", "confirm", "answer"]
    assert replies[3].text.startswith("(I did not set your calorie target (kcal) to 1500.)")
    assert get_profile(conn, ctx.profile_id)["kcal_target"] == 2000


def test_logging_a_meal_needs_confirmation_and_never_duplicates(ctx, conn) -> None:
    model = ScriptedModel(SEARCH_CHICKEN, first_food("breast"), ANSWER_CHICKEN)
    replies, conv = converse(ctx, model, ["I ate 200 g of raw chicken breast for lunch.", "Yes."])
    assert "Reply yes or no" in replies[0].text
    assert not [s for s in replies[0].trace["steps"] if s["kind"] == "write"]  # nothing written before the yes
    assert replies[1].kind == "saved" and entries(conn, ctx.profile_id) == 1
    # A late click on the old Save button (or a retry) can't add the meal again.
    async def late_click():
        async with Client(build_server(ctx)) as client:
            agent = Agent(model, McpTools(client), ctx.confirmations, ctx.profile_id)
            return await agent.confirm(conv, replies[0].pending["id"], True)
    assert anyio.run(late_click).kind == "error" and entries(conn, ctx.profile_id) == 1


def test_save_button_path(ctx, conn) -> None:
    model = ScriptedModel(SEARCH_CHICKEN, first_food("breast"), ANSWER_CHICKEN)
    replies, _ = converse(ctx, model, ["What is in 200 g of raw chicken breast?", ("button", True)])
    assert replies[1].kind == "saved" and entries(conn, ctx.profile_id) == 1


def test_tool_calls_are_bounded(ctx) -> None:
    def keep_searching(_messages, schema):
        if "call_tool" in schema["properties"]["action"]["enum"]:
            return {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "apple"}}
        return {"action": "answer", "message": "I looked a lot."}
    model = ScriptedModel(*[keep_searching] * 10)
    [reply], _ = converse(ctx, model, ["Tell me about apples."])
    assert len(reply.trace["tool_calls"]) == MAX_TOOL_CALLS
    assert reply.kind == "answer" and reply.text == "I looked a lot."


def test_traces_are_sanitized(ctx) -> None:
    model = ScriptedModel(SEARCH_CHICKEN, first_food("breast"), ANSWER_CHICKEN)
    replies, conv = converse(ctx, model, ["I ate 200 g of raw chicken breast.", "yes"])
    token = ctx.confirmations.meal_token(ctx.profile_id, replies[0].preview["preview_id"])
    dumped = json.dumps(conv.traces) + json.dumps([m for messages, _ in model.calls for m in messages])
    assert token not in dumped and SECRET not in dumped and "Ana" not in dumped
    write = next(s for s in replies[1].trace["steps"] if s["kind"] == "write")
    assert write["arguments"]["confirmation_token"] == "<redacted>"


def test_model_down_gives_a_clear_message(ctx, conn) -> None:
    [reply], _ = converse(ctx, DownModel(), ["How much protein is in 100 g of lentils?"])
    assert reply.kind == "error" and "not available" in reply.text and entries(conn, ctx.profile_id) == 0


def test_malformed_output_gets_one_repair(ctx) -> None:
    model = ScriptedModel("not json at all", {"action": "answer", "message": "Hi! Ask me about a food."})
    [reply], _ = converse(ctx, model, ["Hello"])
    assert reply.kind == "answer" and [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["malformed"]


def test_confirmation_words() -> None:
    assert [classify_confirmation(t) for t in ("Yes, save it.", "Confirm.", "Yes.", "ok", "No, don't save it.",
                                               "nope", "Suggest a dinner")] == \
        ["yes", "yes", "yes", "yes", "no", "no", None]


def test_chat_api_with_confirm_button(db_path, index_dir, conn, make_profile) -> None:
    propose = {"action": "propose_change", "change": {"field": "restrictions", "op": "add", "value": "no shrimp"}}
    app = create_app(db_path=db_path, secret=SECRET, index_dir=index_dir, model=ScriptedModel(propose))
    pid = make_profile("p_dan")
    with TestClient(app) as api:
        first = api.post(f"/api/profiles/{pid}/chat", json={"message": "I'm allergic to shrimp.", "date": DAY}).json()
        cid, pending = first["conversation_id"], first["reply"]["pending"]
        assert first["reply"]["kind"] == "confirm" and "no shrimp" not in get_profile(conn, pid)["restrictions"]
        saved = api.post(f"/api/profiles/{pid}/chat/{cid}/confirm", json={"pending_id": pending["id"], "accept": True})
        assert saved.json()["reply"]["kind"] == "saved"
        assert "no shrimp" in get_profile(conn, pid)["restrictions"]
        again = api.post(f"/api/profiles/{pid}/chat/{cid}/confirm", json={"pending_id": pending["id"], "accept": True})
        assert again.json()["reply"]["kind"] == "error"
        assert api.post(f"/api/profiles/{pid + 1000}/chat", json={"message": "hi"}).status_code == 404
        other = make_profile("p_ana")
        assert api.post(f"/api/profiles/{other}/chat", json={"message": "hi", "conversation_id": cid}).status_code == 404


@pytest.mark.model
@pytest.mark.skipif(os.getenv("GEPETO_RUN_MODEL_TESTS") != "1", reason="needs Ollama with qwen2.5:3b")
def test_live_model_conversation(ctx, conn) -> None:
    replies, _ = converse(ctx, OllamaChat.from_settings(), ["What are the calories and protein in 200 g of raw "
                                                            "chicken breast?"])
    assert replies[0].kind in ("answer", "fallback") and "240" in replies[0].text
    assert entries(conn, ctx.profile_id) == 0


def test_streamlit_chat_tab(db_path, index_dir, conn, make_profile, monkeypatch) -> None:
    """Type a message in the Chat tab, get a proposal, press Save, see the profile change."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    import gepeto.ui_client
    from gepeto.config import PROJECT_ROOT

    propose = {"action": "propose_change", "change": {"field": "preferences", "op": "add", "value": "dislikes mushrooms"}}
    pid = make_profile("p_ana")
    with TestClient(create_app(db_path=db_path, secret=SECRET, index_dir=index_dir,
                               model=ScriptedModel(propose))) as api:
        monkeypatch.setattr(gepeto.ui_client, "make_http_client", lambda: api)
        st.cache_resource.clear()
        at = AppTest.from_file(str(PROJECT_ROOT / "ui" / "app.py"), default_timeout=120).run()
        assert not at.exception
        at.chat_input(key="chat_input").set_value("I dislike mushrooms, remember that.").run()
        assert not at.exception
        assert at.session_state["chat"][-1]["kind"] == "confirm"
        assert get_profile(conn, pid)["preferences"] == []
        at.button(key="chat_confirm").click().run()
        assert at.session_state["chat"][-1]["kind"] == "saved"
        assert get_profile(conn, pid)["preferences"] == ["dislikes mushrooms"]


def test_day_answers_must_say_what_was_eaten_and_not_call_an_excess_left(ctx, conn) -> None:
    from gepeto.diary import log_preview, preview_meal
    preview = preview_meal(conn, ctx.profile_id, [{"recipe_id": "r14", "servings": 2}, {"recipe_id": "r18", "servings": 2}], DAY)
    log_preview(conn, ctx.profile_id, preview["preview_id"], "seed-over-target")
    day = {"action": "call_tool", "tool": "get_daily_summary", "arguments": {"date": DAY}}

    def wrong(messages, _schema):
        over = -last_day(messages)["left"]["kcal"]
        return {"action": "answer", "message": f"You have {over:g} kcal left."}

    def right(messages, _schema):
        return {"action": "answer", "message": last_day(messages)["in_words"]}
    [reply], _ = converse(ctx, ScriptedModel(day, wrong, right), ["How many calories do I have left?"])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["incomplete_day"]
    assert "exceeded by" in reply.text


def last_day(messages) -> dict:
    return next(json.loads(m["content"]) for m in reversed(messages)
                if m["role"] == "tool" and "in_words" in json.loads(m["content"]))


def test_unstored_nutrients_are_reported_as_not_available(ctx) -> None:
    search = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "raw salmon"}}
    claim = {"action": "answer", "message": "Raw salmon does not contain vitamin D, it is not available."}
    [reply], _ = converse(ctx, ScriptedModel(search, claim, claim), ["How much vitamin D is in raw salmon?"])
    assert reply.kind == "fallback" and "vitamin d is not available" in reply.text.lower()
    assert " 0 " not in reply.text


def test_no_profile_change_unless_the_user_asks(ctx) -> None:
    search = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "big mac"}}
    propose = {"action": "propose_change", "change": {"field": "preferences", "op": "add", "value": "dislikes big mac"}}
    answer = {"action": "answer", "message": "A Big Mac is not in our database."}
    [reply], conv = converse(ctx, ScriptedModel(search, propose, answer), ["How many calories are in a Big Mac?"])
    assert reply.kind == "answer" and conv.pending is None
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"] == ["not_asked"]


def test_one_amount_with_several_foods_keeps_the_best_match(ctx) -> None:
    """Week 10 manual review (food_lookup_04): Qwen calculated every oat record for "100 g of dry oats"
    and the reply became a template list. One amount means one food: the best-matching one is kept."""
    search = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "dry oats"}}

    def everything(messages, _schema):
        return {"action": "call_tool", "tool": "calculate_meal", "arguments": {"items": [
            {"food_id": r["food_id"], "grams": 100} for r in last_tool_result(messages)["results"][:3]]}}
    answer = {"action": "answer", "message": "100 g of dry oats has 67.7 g of carbs.", "sources": []}
    [reply], _ = converse(ctx, ScriptedModel(search, everything, answer), ["Tell me the carbs in 100 g of dry oats."])
    assert not [s for s in reply.trace["steps"] if s["kind"] == "refused"]
    adjusted = [s for s in reply.trace["steps"] if s["kind"] == "adjusted" and s["tool"] == "calculate_meal"]
    assert len(adjusted) == 1 and len(adjusted[0]["added"]["items"]) == 1
    assert reply.kind == "answer" and reply.preview["totals"]["carbs_g"] == 67.7
    assert reply.preview["items"] == ["Cereals, oats, regular and quick, not fortified, dry"]


def test_more_foods_than_amounts_is_refused(ctx) -> None:
    search = {"action": "call_tool", "tool": "search_foods", "arguments": {"query": "chicken breast and rice"}}

    def three(messages, _schema):
        return {"action": "call_tool", "tool": "calculate_meal", "arguments": {"items": [
            {"food_id": r["food_id"], "grams": g} for r, g in zip(last_tool_result(messages)["results"][:3],
                                                                   (200, 150, 150))]}}
    [reply], _ = converse(ctx, ScriptedModel(search, three, three),
                          ["Calories in 200 g of raw chicken breast and 150 g of cooked rice?"])
    assert [s["code"] for s in reply.trace["steps"] if s["kind"] == "refused"][:1] == ["too_many_items"]
