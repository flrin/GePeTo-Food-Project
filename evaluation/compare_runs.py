"""Week 13: compare a pre-fix run with a post-fix run, case by case.

The pre-fix files are never changed. Because week 13 also changed one scorer
rule (refuse_unsupported, see week13_fixes.md), the pre-fix replies are
scored a second time here with the week 13 scorer, so that a case that only
passes because of the new rule is not counted as a controller fix:

    pre-fix (as stored)  - the result in the old file, old scorer
    pre-fix (w13 scorer) - the same stored replies, behaviour re-checked with today's rule
    post-fix             - the new run (already scored with today's rule)

Works for check_agent.py outputs (dev and test) and check_scenarios.py outputs.

    python evaluation/compare_runs.py evaluation/runs/week12_test_agent.json evaluation/runs/week13_test_agent.json
    python evaluation/compare_runs.py --markdown pre.json post.json      # a table for the report
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_agent import behaviour_check, load_cases  # noqa: E402


def load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def rescored(result: dict, cases: dict) -> bool:
    """The stored replies of an agent case, with the behaviour check of today's scorer."""
    case = cases.get(result["id"])
    if case is None or "replies" not in result:      # scenarios: no scorer change, keep the stored result
        return result["success"]
    checks = [behaviour_check(case, result["replies"], result.get("model_tools", []))
              if c["check"].startswith("behaviour:") else c for c in result["checks"]]
    return all(c["ok"] for c in checks)


def compare(pre: dict, post: dict) -> dict:
    cases = {c["id"]: c for c in load_cases()}
    before = {r["id"]: r for r in pre["results"]}
    after = {r["id"]: r for r in post["results"]}
    rows = []
    for case_id in sorted(before.keys() | after.keys()):
        old, new = before.get(case_id), after.get(case_id)
        row = {"id": case_id,
               "pre": old["success"] if old else None,
               "pre_w13_scorer": rescored(old, cases) if old else None,
               "post": new["success"] if new else None,
               "failed_checks_post": [c["check"] for c in new["checks"] if not c["ok"]] if new else []}
        if row["pre_w13_scorer"] is not None and row["post"] is not None:
            row["change"] = ("fixed" if row["post"] and not row["pre_w13_scorer"]
                             else "regressed" if row["pre_w13_scorer"] and not row["post"]
                             else "same")
        rows.append(row)

    def total(key: str) -> str:
        values = [r[key] for r in rows if r[key] is not None]
        return f"{sum(values)}/{len(values)}"

    return {"pre": total("pre"), "pre_w13_scorer": total("pre_w13_scorer"), "post": total("post"),
            "fixed": [r["id"] for r in rows if r.get("change") == "fixed"],
            "regressed": [r["id"] for r in rows if r.get("change") == "regressed"],
            "rows": rows}


def markdown(result: dict) -> str:
    mark = {True: "ok", False: "FAIL", None: "-"}
    lines = ["| Case | Pre-fix (as stored) | Pre-fix (w13 scorer) | Post-fix | Change | Still failing (post) |",
             "|---|---|---|---|---|---|"]
    for r in result["rows"]:
        lines.append(f"| {r['id']} | {mark[r['pre']]} | {mark[r['pre_w13_scorer']]} | {mark[r['post']]} | "
                     f"{r.get('change', '-')} | {', '.join(r['failed_checks_post'])} |")
    lines.append(f"| **total** | **{result['pre']}** | **{result['pre_w13_scorer']}** | **{result['post']}** | "
                 f"{len(result['fixed'])} fixed, {len(result['regressed'])} regressed | |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pre")
    parser.add_argument("post")
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args()
    result = compare(load(args.pre), load(args.post))
    if args.markdown:
        print(markdown(result))
    else:
        print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    main()
