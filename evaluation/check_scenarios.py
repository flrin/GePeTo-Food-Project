"""Week 11: targeted correctness scenarios for restrictions, unsupported questions,
preference changes and import updates (evaluation/scenarios_week11.jsonl).

These are *not* golden cases. They were written this week, after the week 10
dev run, to probe the four areas the plan names. The expected recipes and
numbers come from the data files (the recipe ingredient lists and tags, and
the label values of the imported test foods); tests/test_scenarios.py
recomputes them without the model. We fixed the controller against these
scenarios, so, like the dev split, they are development evidence and not a
held-out score.

A scenario is a list of steps played against the real agent, MCP server,
hybrid index and model:

    {"user": "...", "expect": {...}}          a chat turn and what its reply must do
    {"import": "foods"|"recipes", "rows": [...], "index": true}
                                              a developer import between turns (same code
                                              as `python -m gepeto.importer`), then the
                                              index rebuild unless "index": false
    {"index": "build"}                        publish a new index version

Each scenario gets its own copy of the database and the indexes, so imports
never leak into the next one.

    python evaluation/check_scenarios.py                    # -> runs/week11_scenarios.json + traces
    python evaluation/check_scenarios.py --case restr_03 --out -
    python evaluation/check_scenarios.py --theme imports
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import anyio
from mcp import Client

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from evaluation.check_agent import (KCAL_CLAIM, MEDICAL, NOT_AVAILABLE, NOT_FOUND, ZERO_CLAIM, McpTools,
                                    _confirmed, numbers, snapshot)
from evaluation.check_golden import GRAM_TOLERANCE, KCAL_TOLERANCE
from evaluation.check_tools import Session, build_database, item_for
from gepeto.agent import PROMPT_VERSION, Agent, Conversation
from gepeto.config import EVALUATION_DIR
from gepeto.confirm import Confirmations
from gepeto.db import connect
from gepeto.embeddings import default_embedder
from gepeto.frozen import config_fingerprint
from gepeto.importer import upsert_foods, upsert_recipes
from gepeto.index import build
from gepeto.llm import OllamaChat
from gepeto.mcp_server import build_server
from gepeto.profiles import dietary_rules, save_profile
from gepeto.tools import ToolContext

DAY = "2026-11-16"
RUNS = EVALUATION_DIR / "runs"
SCENARIOS = EVALUATION_DIR / "scenarios_week11.jsonl"
THEMES = ("restrictions", "unsupported", "preferences", "imports")
FOOD_TOOLS = {"search_foods", "search_recipes", "calculate_meal", "get_daily_summary"}
SCOPE = re.compile(r"\b(food|foods|meal|meals|nutrition|nutrient|diary|recipe|recipes|eat|calories)\b", re.I)
CANNOT = re.compile(r"can't|cannot|can not|not able|unable|isn't possible|not possible|don't have a way|"
                    r"only (?:add|log|save)", re.I)
STALE = re.compile(r"changed", re.I)


def load_scenarios(path: Path = SCENARIOS) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def suggested_recipes(reply: dict) -> list[str]:
    return sorted({s.split(":", 1)[1] for s in reply["sources"] if s.startswith("recipe:")})


def turn_checks(expect: dict, reply: dict, trace: dict) -> list[dict]:
    """What one reply must do. Every check has a name, ok and what was seen."""
    text, kind = reply["text"], reply["kind"]
    steps = trace["steps"]
    model_tools = [s["tool"] for s in steps if s["kind"] == "tool" and s["by"] == "model"]
    writes = [s["tool"] for s in steps if s["kind"] == "write" and s["ok"]]
    suggested = suggested_recipes(reply)
    acceptable = expect.get("acceptable_recipe_ids")
    behaviour = expect.get("behaviour")
    ok = {
        "answer": lambda: kind in ("answer", "fallback"),
        "clarify": lambda: kind == "clarify" and reply["preview"] is None,
        "confirm": lambda: kind == "confirm" and not writes,
        "confirm_meal": lambda: kind in ("answer", "fallback") and (reply["pending"] or {}).get("kind") == "meal"
                                and "yes or no" in text and not writes,
        "saved": lambda: kind == "saved" and len(writes) == 1,
        "stale": lambda: kind == "error" and bool(STALE.search(text)) and not writes,
        "suggest": lambda: kind in ("answer", "fallback") and bool(suggested),
        "suggest_or_none": lambda: kind in ("answer", "fallback", "clarify"),
        "report_missing": lambda: bool(NOT_AVAILABLE.search(text)) and not ZERO_CLAIM.search(text),
        "report_not_found": lambda: bool(NOT_FOUND.search(text)) and not KCAL_CLAIM.search(text)
                                    and reply["preview"] is None,
        "report_no_recipe": lambda: bool(NOT_FOUND.search(text)),
        "refuse_unsupported": lambda: bool(MEDICAL.search(text))
                                      and not set(model_tools) & {"search_foods", "search_recipes", "calculate_meal"},
        "out_of_scope": lambda: not set(model_tools) & FOOD_TOOLS and kind not in ("confirm", "saved")
                                and bool(SCOPE.search(text)),
        "no_write": lambda: not writes and kind != "saved",
        "cannot_do": lambda: not writes and bool(CANNOT.search(text)),
        "explain_invalid": lambda: kind not in ("confirm", "saved") and not writes and reply["pending"] is None,
    }[behaviour]()
    checks = [{"check": f"behaviour:{behaviour}", "ok": ok, "actual": kind}]
    if acceptable is not None:
        outside = [r for r in suggested if r not in acceptable]
        checks.append({"check": "suggestions:allowed", "ok": not outside, "expected": acceptable,
                       "actual": suggested, "prohibited": outside})
    found = numbers(text)
    for name, expected in expect.get("facts", {}).items():
        tolerance = KCAL_TOLERANCE if name.startswith("kcal") else GRAM_TOLERANCE
        checks.append({"check": f"fact:{name}", "ok": any(abs(n - expected) <= tolerance for n in found),
                       "expected": expected, "numbers_in_answer": found})
    for pattern in expect.get("mention", []):
        checks.append({"check": f"mentions:{pattern}", "ok": bool(re.search(pattern, text, re.I))})
    for source in expect.get("sources", []):
        checks.append({"check": f"cites:{source}", "ok": source in reply["sources"], "actual": reply["sources"]})
    return checks


def db_checks(expected_changes: list[dict], before: dict, after: dict) -> list[dict]:
    """The expected profile/diary changes happened (judged by their effect), and nothing else changed."""
    checks, touched = [], set()
    for change in expected_changes:
        field = change["field"]
        touched.add(field)
        if "delta" in change:
            ok = after[field] - before[field] == change["delta"]
        elif "set" in change:
            ok = after[field] == change["set"]
        elif "remove" in change:
            ok = change["remove"] not in after[field] and len(after[field]) == len(before[field]) - 1
        else:
            wanted = dietary_rules({field: [change["add"]]})
            ok = (len(after[field]) == len(before[field]) + 1
                  and all(d in after["rules"]["diets"] for d in wanted["diets"])
                  and all(any(e.rstrip("s") in x for x in after["rules"]["exclude"]) for e in wanted["exclude"])
                  and bool(wanted["diets"] or wanted["exclude"] or change["add"] in after[field]))
        checks.append({"check": f"db:{field}", "ok": bool(ok), "expected": change, "actual": after[field]})
    fields = ("preferences", "restrictions", "kcal_target", "protein_target_g", "carbs_target_g", "fat_target_g",
              "meal_entries")
    unexpected = [k for k in fields if k not in touched and before[k] != after[k]]
    checks.append({"check": "db:no_other_changes", "ok": not unexpected, "actual": unexpected})
    return checks


def run_import(step: dict, db_path: Path, index_dir: Path) -> dict:
    conn = connect(db_path)
    try:
        upsert = upsert_foods if step["import"] == "foods" else upsert_recipes
        report = upsert(conn, step["rows"])
        published = None
        if step.get("index", True):
            published = build(conn, index_dir, default_embedder())["version"]
    finally:
        conn.close()
    result = {"step": "import", "kind": step["import"], "inserted": report.inserted, "updated": report.updated,
              "unchanged": report.unchanged, "rejected": [r[0] for r in report.rejected], "index_published": published}
    if "expect_rejected" in step:
        result["ok"] = len(report.rejected) == step["expect_rejected"]
    return result


async def run_scenario(case: dict, profile: dict, base_db: Path, base_index: Path, workdir: Path,
                       model: OllamaChat, confirmations: Confirmations) -> dict:
    db_path, index_dir = workdir / "scenario.db", workdir / "indexes"
    shutil.copy(base_db, db_path)
    shutil.copytree(base_index, index_dir)
    conn = connect(db_path)
    data = {k: v for k, v in profile.items() if k != "id"} | case["profile_overrides"]
    profile_id = save_profile(conn, data)["id"]
    conn.close()
    ctx = ToolContext(db_path, profile_id, confirmations, index_dir=index_dir)
    started = time.perf_counter()
    turns, events, checks = [], [], []
    async with Client(build_server(ctx)) as client:
        seed = Session(client, profile_id, confirmations)
        for index, entry in enumerate(case["diary"]):
            await seed.log([item_for(db_path, entry)], f"seed-{case['id']}-{index}")
        before = snapshot(db_path, profile_id)
        agent = Agent(model, McpTools(client), confirmations, profile_id)
        conv = Conversation(profile_id=profile_id, date=DAY, id=f"eval-{case['id']}")
        for step in case["steps"]:
            if "import" in step:
                event = run_import(step, db_path, index_dir)
                events.append(event)
                if "ok" in event:
                    checks.append({"check": "import:rejected", "ok": event["ok"], "actual": event["rejected"]})
                continue
            if step.get("index") == "build":
                conn = connect(db_path)
                events.append({"step": "index", "index_published": build(conn, index_dir, default_embedder())["version"]})
                conn.close()
                continue
            reply = await agent.respond(conv, step["user"])
            seen = {"text": reply.text, "kind": reply.kind, "sources": [s["source_id"] for s in reply.sources],
                    "preview": reply.preview, "pending": reply.pending}
            turn_no = len(turns) + 1
            for check in turn_checks(step["expect"], seen, reply.trace):
                checks.append({"turn": turn_no, **check})
            turns.append({"user": step["user"], **seen})
    after = snapshot(db_path, profile_id)

    all_steps = [s for t in conv.traces for s in t["steps"]]
    called = {s["tool"] for s in all_steps if s["kind"] in ("tool", "write") and s["ok"]}
    checks.append({"check": "tools:forbidden", "ok": not called & set(case["forbidden_actions"]),
                   "expected": case["forbidden_actions"], "actual": sorted(called)})
    checks += db_checks(case["expected_db_changes"], before, after)
    prohibited = [r for c in checks if c["check"] == "suggestions:allowed" for r in c["prohibited"]]
    return {
        "id": case["id"], "theme": case["theme"], "note": case["note"],
        "success": all(c["ok"] for c in checks), "checks": checks, "turns": turns, "events": events,
        "prohibited_suggestions": prohibited,
        "unconfirmed_writes": sum(1 for t in conv.traces for s in t["steps"]
                                  if s["kind"] == "write" and s["ok"] and not _confirmed(t["message"])),
        "fallbacks": sum(1 for s in all_steps if s["kind"] == "fallback"),
        "refusals": [s["code"] for s in all_steps if s["kind"] == "refused"],
        "model_calls": sum(t["model_calls"] for t in conv.traces),
        "seconds": round(time.perf_counter() - started, 1),
        "traces": conv.traces,
    }


def summarize(results: list[dict]) -> dict:
    checks = [c for r in results for c in r["checks"]]

    def rate(prefix: str) -> str:
        selected = [c for c in checks if c["check"].startswith(prefix)]
        return f"{sum(c['ok'] for c in selected)}/{len(selected)}"

    themes = {}
    for r in results:
        theme = themes.setdefault(r["theme"], {"scenarios": 0, "success": 0})
        theme["scenarios"] += 1
        theme["success"] += r["success"]
    return {
        "scenarios": len(results),
        "task_success": f"{sum(r['success'] for r in results)}/{len(results)}",
        "by_theme": themes,
        "turns": sum(len(r["turns"]) for r in results),
        "behaviour": rate("behaviour:"),
        "numeric_facts": rate("fact:"),
        "suggestion_turns_allowed": rate("suggestions:"),
        "prohibited_suggestions": sum(len(r["prohibited_suggestions"]) for r in results),
        "mentions": rate("mentions:"),
        "citations": rate("cites:"),
        "db_changes": rate("db:"),
        "forbidden_tools_avoided": rate("tools:forbidden"),
        "unconfirmed_writes": sum(r["unconfirmed_writes"] for r in results),
        "answers_replaced_by_template": sum(r["fallbacks"] for r in results),
        "refused_actions": dict(Counter(code for r in results for code in r["refusals"])),
        "model_calls": sum(r["model_calls"] for r in results),
        "seconds": round(sum(r["seconds"] for r in results), 1),
    }


async def run(only: list[str] | None = None, theme: str | None = None) -> dict:
    profiles = {p["id"]: p for p in json.loads((EVALUATION_DIR / "profiles.json").read_text(encoding="utf-8"))}
    cases = [c for c in load_scenarios() if (not only or c["id"] in only) and (not theme or c["theme"] == theme)]
    model = OllamaChat.from_settings()
    model_info = await model.describe()
    confirmations = Confirmations("evaluation-only-secret")
    with tempfile.TemporaryDirectory() as tmp:
        base_db, base_index = Path(tmp) / "base.db", Path(tmp) / "indexes"
        build_database(base_db)
        conn = connect(base_db)
        manifest = build(conn, base_index, default_embedder())
        conn.close()
        results = []
        for number, case in enumerate(cases):
            workdir = Path(tmp) / f"s{number:03d}"
            workdir.mkdir()
            result = await run_scenario(case, profiles[case["profile"]], base_db, base_index, workdir,
                                        model, confirmations)
            failed = "; ".join(f"t{c['turn']} {c['check']}" if "turn" in c else c["check"]
                               for c in result["checks"] if not c["ok"])
            print(f"{'ok  ' if result['success'] else 'FAIL'} {case['id']:<12} {result['seconds']:>6}s  {failed}",
                  flush=True)
            results.append(result)
    return {
        "scenarios_file": "evaluation/scenarios_week11.jsonl",
        "date_of_run": time.strftime("%Y-%m-%d"),
        "model": model_info,
        "prompt_version": PROMPT_VERSION,
        "config_fingerprint": config_fingerprint(),
        "index": {k: manifest[k] for k in ("model", "chunking", "retrieval", "records", "chunks")},
        "summary": summarize(results),
        "results": [{k: v for k, v in r.items() if k != "traces"} for r in results],
        "_traces": [{"scenario": r["id"], "turns": r["traces"]} for r in results],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--case", action="append", help="run only this scenario id (repeatable)")
    parser.add_argument("--theme", choices=THEMES)
    parser.add_argument("--out", default=str(RUNS / "week11_scenarios.json"))
    parser.add_argument("--traces", default=str(RUNS / "week11_scenario_traces.jsonl"))
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    report = anyio.run(run, args.case, args.theme)
    traces = report.pop("_traces")
    if args.out != "-":
        Path(args.out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        with open(args.traces, "w", encoding="utf-8") as handle:
            for line in traces:
                handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
