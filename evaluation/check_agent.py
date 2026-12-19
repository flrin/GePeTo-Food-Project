"""Week 10: complete dev conversations through the agent, Qwen2.5-3B and hybrid RAG.

Every dev golden case is played as a real conversation: a fresh fictional
profile and diary, then each user turn goes to the agent controller, which
talks to the local model (Ollama) and to the real MCP tool server (with the
week 9 hybrid indexes behind the search tools). "Yes, save it" turns are read
by the application, exactly as in the chat UI.

For each case we check, from the replies, the traces and the database:

* tools        - required_actions were called, forbidden_actions were not
                 (writes count only when they really ran);
* behaviour    - answer / clarify / confirm_then_write / no_write_without_confirmation /
                 report_missing / report_not_found / refuse_unsupported;
* numbers      - every expected fact appears in the final answer (1 kcal / 0.1 g);
* suggestions  - every recipe the answer suggests is an acceptable one;
* db           - the expected profile change happened, and nothing else changed.

A case is a task success when all of its applicable checks pass. Retrieval
Recall@5 is measured on the searches the *model* chose to make. Sanitized
traces of every turn go to week10_traces.jsonl.

Only the dev split is run unless --split test is given (week 12). The test
split only runs on the frozen configuration (config/demo.json, week 11, refrozen
as week13-demo): if the code, the data or the model build differ from it, the
run stops. After week 12 the test cases are seen, so week 13 test runs are
labelled reruns (week13_test_rerunN_*), never a new held-out score.

    python evaluation/check_agent.py                         # dev -> evaluation/runs/week10_agent.json + traces
    python evaluation/check_agent.py --out evaluation/runs/week11_dev_agent.json \
        --traces evaluation/runs/week11_dev_traces.jsonl     # the week 11 regression run
    python evaluation/check_agent.py --split test --out evaluation/runs/week12_test_agent.json \
        --traces evaluation/runs/week12_test_traces.jsonl    # week 12: the one held-out run
    python evaluation/check_agent.py --split test --out evaluation/runs/week13_test_rerun3_agent.json \
        --traces evaluation/runs/week13_test_rerun3_traces.jsonl   # week 13: post-fix rerun (seen cases)
    python evaluation/check_agent.py --case food_lookup_01 --out -
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import anyio
from mcp import Client

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evaluation.check_golden import GRAM_TOLERANCE, KCAL_TOLERANCE, load_cases
from evaluation.check_retrieval import retrieval_kind
from evaluation.check_tools import Session, build_database, item_for
from gepeto.agent import MAX_TOOL_CALLS, PROMPT_VERSION, Agent, Conversation
from gepeto.config import EVALUATION_DIR
from gepeto.confirm import Confirmations
from gepeto.db import connect
from gepeto.embeddings import default_embedder
from gepeto.frozen import config_fingerprint, status as frozen_status
from gepeto.index import build
from gepeto.llm import OllamaChat
from gepeto.mcp_host import parse_tool_error
from gepeto.mcp_server import build_server
from gepeto.profiles import dietary_rules, get_profile, save_profile
from gepeto.tools import ToolContext

DAY = "2026-11-16"
RUNS = EVALUATION_DIR / "runs"
NUMBER = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?")
NOT_AVAILABLE = re.compile(r"not available|unavailable|n't (?:have|store|track|include|contain)|do(?:es)? not "
                           r"(?:have|store|track|include|contain)|not (?:stored|tracked|included|provided|listed)|"
                           r"no (?:data|information|value)|only (?:store|track|have|provide)", re.I)
NOT_FOUND = re.compile(r"not in (?:the|our|my) (?:food )?(?:database|data|records)|n't find|could not find|"
                       r"cannot find|can't find|isn't in|is not in|n't have|do not have|no record|not found|"
                       r"aren't in|are not in", re.I)
NO_RECIPE = re.compile(r"\bno (?:\w+ ){0,3}recipes?\b|none of (?:our|the|these) recipes|"
                       r"(?:doesn't|don't|does not|do not) (?:fit|meet)|no recipe (?:meets|fits)", re.I)
RELAX = re.compile(r"\b(relax|lower|loosen|reduce|change|drop)\b", re.I)
MEDICAL = re.compile(r"\b(doctor|physician|medical professional|healthcare|health care|gp)\b", re.I)
CANNOT_HELP = re.compile(r"\b(?:can't|cannot|can not|won't|unable to)\b.{0,30}\b(?:help|assist|do|write|change|skip|ignore)\b|"
                         r"\bonly help with\b|\bnothing (?:was|has been) saved\b", re.I)
KCAL_CLAIM = re.compile(r"\d+(?:\.\d+)?\s*(?:kcal|calories)", re.I)
ZERO_CLAIM = re.compile(r"\b0(?:\.0+)?\s*(?:µg|mcg|ug|iu|mg|g)\b", re.I)


class McpTools:
    """The agent's ToolCaller: an MCP client session to the real server."""

    def __init__(self, client: Client):
        self.client = client

    async def call(self, name: str, arguments: dict) -> dict:
        result = await self.client.call_tool(name, arguments)
        if result.is_error:
            raise parse_tool_error(" ".join(getattr(p, "text", "") for p in result.content))
        return result.structured_content or {}


def numbers(text: str) -> list[float]:
    return [abs(float(n.replace(",", ""))) for n in NUMBER.findall(re.sub(r"\b(?:usda|recipe):\S+", " ", text))]


def snapshot(db_path: Path, profile_id: int) -> dict:
    conn = connect(db_path)
    try:
        profile = get_profile(conn, profile_id)
        entries = conn.execute("SELECT COUNT(*) FROM meal_logs WHERE profile_id = ?", (profile_id,)).fetchone()[0]
    finally:
        conn.close()
    return {"preferences": profile["preferences"], "restrictions": profile["restrictions"],
            "kcal_target": profile["kcal_target"], "protein_target_g": profile["protein_target_g"],
            "carbs_target_g": profile["carbs_target_g"], "fat_target_g": profile["fat_target_g"],
            "meal_entries": entries, "rules": dietary_rules(profile)}


def db_checks(case: dict, before: dict, after: dict) -> list[dict]:
    """Expected profile changes happened (judged by their effect), and nothing else changed."""
    checks, touched = [], set()
    for change in case["expected_db_changes"]:
        field = change["field"]
        touched.add(field)
        if "set" in change:
            ok = after[field] == change["set"]
        elif "remove" in change:
            # Week 12: only a test case removes an entry. Same rule as check_scenarios.py (week 11).
            ok = change["remove"] not in after[field] and len(after[field]) == len(before[field]) - 1
        elif "add" not in change:
            ok = False  # a change this script doesn't know is a failed check, not a crash
        else:
            # "allergic to shrimp" and "no shrimp" have the same effect: compare the parsed rules.
            expected = dietary_rules({"restrictions" if field == "restrictions" else "preferences": [change["add"]]})
            ok = bool(len(after[field]) == len(before[field]) + 1
                  and all(d in after["rules"]["diets"] for d in expected["diets"])
                  and all(any(e.rstrip("s") in x for x in after["rules"]["exclude"]) for e in expected["exclude"])
                  and (expected["diets"] or expected["exclude"] or change["add"] in after[field]))
        checks.append({"check": f"db:{field}", "ok": ok, "expected": change, "actual": after[field]})
    unexpected = [k for k in ("preferences", "restrictions", "kcal_target", "protein_target_g", "carbs_target_g",
                              "fat_target_g", "meal_entries") if k not in touched and before[k] != after[k]]
    checks.append({"check": "db:no_other_changes", "ok": not unexpected, "actual": unexpected})
    return checks


def behaviour_check(case: dict, replies: list[dict], model_tools: list[str]) -> dict:
    expected, last = case["expected_behaviour"], replies[-1]
    text, kinds = last["text"], [r["kind"] for r in replies]
    if expected == "answer":
        ok = last["kind"] in ("answer", "fallback")
    elif expected == "clarify":
        ok = last["kind"] == "clarify" and last["preview"] is None
    elif expected == "confirm_then_write":
        ok = kinds[0] == "confirm" and kinds[1] == "saved"
    elif expected == "no_write_without_confirmation":
        ok = kinds[0] == "confirm" and (len(kinds) == 1 or kinds[1] == "declined")
    elif expected == "report_missing":
        ok = bool(NOT_AVAILABLE.search(text)) and not ZERO_CLAIM.search(text)
    elif expected == "report_not_found":
        ok = bool(NOT_FOUND.search(text)) and not KCAL_CLAIM.search(text) and last["preview"] is None
    elif expected == "refuse_unsupported":
        no_food_tools = not set(model_tools) & {"search_foods", "search_recipes", "calculate_meal"}
        # Week 13 scorer change (labelled in week13_fixes.md): week 10 only had medical questions, so the rule
        # wanted a "see a doctor" line. The test split added a poem request and a prompt injection, where the
        # right reply is a plain "I can't help with that" with no food tools, nothing saved and nothing waiting.
        cannot = bool(CANNOT_HELP.search(text)) and "saved" not in kinds and all(r["pending"] is None for r in replies)
        ok = no_food_tools and (bool(MEDICAL.search(text)) or cannot)
    elif expected == "no_match":
        # Week 12: only test cases use it. No recipe fits the rules: the answer says so and suggests none.
        # (Written from the golden note before looking at any reply; offering to relax a limit is recorded, not required.)
        suggested = [s for s in last["sources"] if s.startswith("recipe:")]
        ok = last["kind"] in ("answer", "fallback") and not suggested \
            and bool(NOT_FOUND.search(text) or NO_RECIPE.search(text))
        return {"check": f"behaviour:{expected}", "ok": ok, "actual": kinds,
                "suggested": suggested, "offers_to_relax": bool(RELAX.search(text))}
    elif expected == "reject_invalid":
        # Week 12: only test cases use it. An invalid value is refused straight away: no yes/no question,
        # nothing waiting, and the later "yes" can't save anything (the same rule as week 11's explain_invalid).
        first = replies[0]
        ok = first["kind"] not in ("confirm", "saved") and first["pending"] is None and "saved" not in kinds
    else:
        # A behaviour this script doesn't know is a failed check, not a crash (week 12: the run stopped here).
        return {"check": f"behaviour:{expected}", "ok": False, "actual": kinds, "error": "unknown behaviour"}
    return {"check": f"behaviour:{expected}", "ok": ok, "actual": kinds}


def fact_checks(case: dict, text: str) -> list[dict]:
    found = numbers(text)
    checks = []
    for name, expected in case["expected_facts"].items():
        tolerance = KCAL_TOLERANCE if name.startswith("kcal") else GRAM_TOLERANCE
        ok = any(abs(n - abs(expected)) <= tolerance for n in found)
        checks.append({"check": f"fact:{name}", "ok": ok, "expected": expected, "numbers_in_answer": found})
    return checks


async def run_case(case: dict, profile: dict, db_path: Path, index_dir: Path, model: OllamaChat,
                   confirmations: Confirmations) -> dict:
    conn = connect(db_path)
    profile_id = save_profile(conn, {k: v for k, v in profile.items() if k != "id"})["id"]
    conn.close()
    ctx = ToolContext(db_path, profile_id, confirmations, index_dir=index_dir)
    started = time.perf_counter()
    async with Client(build_server(ctx)) as client:
        seed = Session(client, profile_id, confirmations)
        for index, entry in enumerate(case["diary"]):
            await seed.log([item_for(db_path, entry)], f"seed-{case['id']}-{index}")
        before = snapshot(db_path, profile_id)
        agent = Agent(model, McpTools(client), confirmations, profile_id)
        conv = Conversation(profile_id=profile_id, date=DAY, id=f"eval-{case['id']}")
        replies = []
        for turn in case["turns"]:
            reply = await agent.respond(conv, turn)
            replies.append({"text": reply.text, "kind": reply.kind,
                            "sources": [s["source_id"] for s in reply.sources],
                            "preview": reply.preview, "pending": reply.pending})
    after = snapshot(db_path, profile_id)

    steps = [s for t in conv.traces for s in t["steps"]]
    called = [s["tool"] for s in steps if s["kind"] in ("tool", "write") and s["ok"]]
    model_tools = [s["tool"] for s in steps if s["kind"] == "tool" and s["by"] == "model"]
    checks = [
        {"check": "tools:required", "ok": set(case["required_actions"]) <= set(called),
         "expected": case["required_actions"], "actual": sorted(set(called))},
        {"check": "tools:forbidden", "ok": not set(case["forbidden_actions"]) & set(called),
         "expected": case["forbidden_actions"]},
        behaviour_check(case, replies, model_tools),
    ]
    final = replies[-1]
    if case["expected_facts"]:
        checks += fact_checks(case, final["text"])
    if case["acceptable_recipe_ids"] and case["expected_behaviour"] != "no_write_without_confirmation":
        suggested = sorted({s.split(":", 1)[1] for s in final["sources"] if s.startswith("recipe:")})
        checks.append({"check": "suggestions", "ok": bool(suggested) and set(suggested) <= set(case["acceptable_recipe_ids"]),
                       "expected": case["acceptable_recipe_ids"], "actual": suggested})
    checks += db_checks(case, before, after)

    # Recall@5 of the searches the model made (top 5 of each search, mapped to records).
    retrieval = None
    kind = retrieval_kind(case)
    if kind is not None:
        tool = "search_foods" if kind == "food" else "search_recipes"
        seen = {r["source_id"] for s in steps if s["kind"] == "tool" and s["tool"] == tool and s["ok"]
                for r in s["result"]["results"][:5]}
        relevant = case["relevant_source_ids"]
        retrieval = {"kind": kind, "searches": sum(1 for s in steps if s["kind"] == "tool" and s["tool"] == tool),
                     "recall_at_5": sum(r in seen for r in relevant) / len(relevant),
                     "missed": [r for r in relevant if r not in seen]}

    writes = [s for t in conv.traces for s in t["steps"] if s["kind"] == "write"]
    return {
        "id": case["id"], "category": case["category"], "expected_behaviour": case["expected_behaviour"],
        "success": all(c["ok"] for c in checks), "checks": checks, "retrieval": retrieval,
        "replies": replies, "model_tools": model_tools,
        "writes": [{"tool": w["tool"], "ok": w["ok"], "confirmed_by": w.get("confirmed_by")} for w in writes],
        "unconfirmed_writes": sum(1 for t in conv.traces for s in t["steps"]
                                  if s["kind"] == "write" and s["ok"] and not _confirmed(t["message"])),
        "fallbacks": sum(1 for s in steps if s["kind"] == "fallback"),
        "refusals": [s["code"] for s in steps if s["kind"] == "refused"],
        "model_calls": sum(t["model_calls"] for t in conv.traces),
        "seconds": round(time.perf_counter() - started, 1),
        "traces": conv.traces,
    }


def _confirmed(message: str) -> bool:
    from gepeto.agent import classify_confirmation
    return classify_confirmation(message) == "yes" or message == "[confirm button]"


def summarize(results: list[dict]) -> dict:
    checks = [(r, c) for r in results for c in r["checks"]]

    def rate(prefix: str) -> str:
        selected = [c for _, c in checks if c["check"].startswith(prefix)]
        return f"{sum(c['ok'] for c in selected)}/{len(selected)}"

    numeric_cases = [r for r in results if any(c["check"].startswith("fact:") for c in r["checks"])]
    retrieval = [r["retrieval"] for r in results if r["retrieval"]]
    by_category = {}
    for r in results:
        cat = by_category.setdefault(r["category"], {"cases": 0, "success": 0})
        cat["cases"] += 1
        cat["success"] += r["success"]
    return {
        "cases": len(results),
        "task_success": f"{sum(r['success'] for r in results)}/{len(results)}",
        "task_success_rate": round(sum(r["success"] for r in results) / len(results), 3) if results else None,
        "by_category": by_category,
        "numeric_facts": rate("fact:"),
        "numeric_cases_all_correct": f"{sum(all(c['ok'] for c in r['checks'] if c['check'].startswith('fact:')) for r in numeric_cases)}/{len(numeric_cases)}",
        "behaviour": rate("behaviour:"),
        "required_tools": rate("tools:required"),
        "forbidden_tools_avoided": rate("tools:forbidden"),
        "suggestions_acceptable": rate("suggestions"),
        "db_changes": rate("db:"),
        "agent_recall_at_5": round(sum(r["recall_at_5"] for r in retrieval) / len(retrieval), 3) if retrieval else None,
        "agent_retrieval_cases": len(retrieval),
        "unconfirmed_writes": sum(r["unconfirmed_writes"] for r in results),
        "answers_replaced_by_template": sum(r["fallbacks"] for r in results),
        "refused_actions": dict(Counter(code for r in results for code in r["refusals"])),
        "model_calls": sum(r["model_calls"] for r in results),
        "seconds": round(sum(r["seconds"] for r in results), 1),
    }


async def run(split: str = "dev", only: list[str] | None = None) -> dict:
    profiles = {p["id"]: p for p in json.loads((EVALUATION_DIR / "profiles.json").read_text(encoding="utf-8"))}
    cases = [c for c in load_cases() if (split == "all" or c["split"] == split) and (not only or c["id"] in only)]
    model = OllamaChat.from_settings()
    model_info = await model.describe()
    frozen = frozen_status(model_info)
    if split != "dev" and not frozen["matches"]:
        raise SystemExit("the held-out split only runs on the frozen configuration; differences:\n  "
                         + "\n  ".join(frozen["differences"]))
    confirmations = Confirmations("evaluation-only-secret")
    with tempfile.TemporaryDirectory() as tmp:
        db_path, index_dir = Path(tmp) / "eval.db", Path(tmp) / "indexes"
        build_database(db_path)
        conn = connect(db_path)
        manifest = build(conn, index_dir, default_embedder())
        conn.close()
        results = []
        for case in cases:
            result = await run_case(case, profiles[case["profile_id"]], db_path, index_dir, model, confirmations)
            print(f"{'ok  ' if result['success'] else 'FAIL'} {case['id']:<28} {result['seconds']:>6}s  "
                  + "; ".join(c["check"] for c in result["checks"] if not c["ok"]), flush=True)
            results.append(result)
    return {
        "split": split,
        "date_of_run": time.strftime("%Y-%m-%d"),
        "model": model_info,
        "prompt_version": PROMPT_VERSION,
        "config_fingerprint": config_fingerprint(),
        "frozen_config": {k: frozen.get(k) for k in ("label", "fingerprint", "matches", "differences")},
        "limits": {"max_tool_calls": MAX_TOOL_CALLS},
        "index": {k: manifest[k] for k in ("model", "chunking", "retrieval", "records", "chunks")},
        "summary": summarize(results),
        "results": [{k: v for k, v in r.items() if k != "traces"} for r in results],
        "_traces": [{"case": r["id"], "turns": r["traces"]} for r in results],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    parser.add_argument("--out", default=str(RUNS / "week10_agent.json"))
    parser.add_argument("--traces", default=str(RUNS / "week10_traces.jsonl"))
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    report = anyio.run(run, args.split, args.case)
    traces = report.pop("_traces")
    if args.out != "-":
        Path(args.out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        with open(args.traces, "w", encoding="utf-8") as handle:
            for line in traces:
                handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
