"""The frozen demo configuration (week 11, refrozen in week 13) and a check that the running setup matches it.

Everything that can change an answer is listed here and written to
config/demo.json when we freeze: the model build (Ollama digest), decoding
settings, the exact system prompt (hash), the controller limits, the code that
decides an answer (hashes, since week 13), the embedding
model revision, chunking and retrieval settings, and hashes of the data and
evaluation files. Week 12 runs the held-out split against this file, and
`evaluation/check_agent.py --split test` refuses to run if anything differs.

    python -m gepeto.frozen check        # compare the code, the data and the live model with config/demo.json
    python -m gepeto.frozen write        # (re)freeze: only when a change is deliberate, and say so in the README

Changing any listed value after the freeze is allowed, but it is then a new
configuration: write it again and label the results as a rerun.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

from .config import DATA_DIR, EVALUATION_DIR, PROJECT_ROOT, Settings

FROZEN_PATH = PROJECT_ROOT / "config" / "demo.json"
HASHED_FILES = {
    "foods": DATA_DIR / "foods_300.jsonl",
    "recipes": DATA_DIR / "recipes.json",
    "source_manifest": DATA_DIR / "source_manifest.csv",
    "golden": EVALUATION_DIR / "golden.jsonl",
    "profiles": EVALUATION_DIR / "profiles.json",
}
CODE_FILES = ("agent", "search", "profiles", "diary", "nutrition", "tools", "retrieval", "index", "chunks",
              "embeddings", "llm", "mcp_server")
NOTES = {
    "week11-demo": "Week 11 demo configuration. The held-out split (week 12) is run against exactly this. "
                   "Any change after this date is a new configuration and its results are reruns.",
    "week13-demo": "Week 13 demo configuration (after the week 12 feedback fixes). The week 11 one is kept in "
                   "evaluation/runs/week12_frozen_config.json. Test split results with this configuration are "
                   "post-fix reruns, not a new held-out result.",
}
MODEL_BUILD_KEYS = ("name", "digest", "family", "parameter_size", "quantization", "format")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def current_config() -> dict:
    """The configuration as the code and the data files define it right now."""
    from . import agent, chunks, embeddings, index, llm, retrieval
    return {
        "model": {"name": Settings.model_name, "options": llm.OPTIONS, "keep_alive": llm.KEEP_ALIVE,
                  "timeout_s": llm.TIMEOUT_S},
        "prompt": {"version": agent.PROMPT_VERSION, "sha256": _sha256(agent.SYSTEM_PROMPT.encode("utf-8")),
                   "history_messages": agent.HISTORY_MESSAGES},
        "controller": {"max_tool_calls": agent.MAX_TOOL_CALLS, "max_model_calls": agent.MAX_MODEL_CALLS,
                       "max_repairs": agent.MAX_REPAIRS, "max_message_chars": agent.MAX_MESSAGE_CHARS,
                       "model_tools": list(agent.MODEL_TOOLS)},
        "embedding": {"name": embeddings.MODEL_NAME, "revision": embeddings.MODEL_REVISION,
                      "dimensions": embeddings.DIMENSIONS},
        "chunking": {"max_tokens": chunks.CHUNK_TOKENS, "overlap_tokens": chunks.OVERLAP_TOKENS},
        "retrieval": {"dense_candidates": retrieval.DEPTH, "bm25_candidates": retrieval.DEPTH,
                      "rrf_k": retrieval.RRF_K, "keep": retrieval.KEEP, "bm25": index.BM25_PARAMS},
        "files": {name: _sha256(path.read_bytes()) for name, path in HASHED_FILES.items()},
        # Week 13: the code that decides an answer. In week 11 only the prompt was hashed, so a controller
        # change would not have changed the fingerprint unless we also bumped PROMPT_VERSION by hand.
        "code": {name: _sha256((PROJECT_ROOT / "gepeto" / f"{name}.py").read_bytes()) for name in CODE_FILES},
    }


def config_fingerprint(config: dict | None = None) -> str:
    """A short id of the configuration, written into every evaluation report."""
    payload = json.dumps(config or current_config(), sort_keys=True, separators=(",", ":"))
    return _sha256(payload.encode("utf-8"))[:12]


def load_frozen(path: Path = FROZEN_PATH) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _flatten(value, prefix: str = "") -> dict:
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out.update(_flatten(item, f"{prefix}{key}."))
        return out
    return {prefix.rstrip("."): value}


def differences(frozen: dict, model_info: dict | None = None, config: dict | None = None) -> list[str]:
    """Human-readable differences between the frozen file and what is running."""
    expected, actual = _flatten(frozen["config"]), _flatten(config or current_config())
    found = [f"{key}: frozen {expected.get(key)!r}, now {actual.get(key)!r}"
             for key in sorted(set(expected) | set(actual)) if expected.get(key) != actual.get(key)]
    if model_info is not None:
        for key in MODEL_BUILD_KEYS:
            if frozen["model_build"].get(key) != model_info.get(key):
                found.append(f"model_build.{key}: frozen {frozen['model_build'].get(key)!r}, "
                             f"now {model_info.get(key)!r}")
    return found


def status(model_info: dict | None = None) -> dict:
    """For /api/model and the reports: is the running setup the frozen one?"""
    frozen = load_frozen()
    if frozen is None:
        return {"frozen": False, "matches": None, "differences": ["config/demo.json does not exist"]}
    diff = differences(frozen, model_info)
    return {"frozen": True, "frozen_on": frozen["frozen_on"], "label": frozen["label"],
            "fingerprint": frozen["fingerprint"], "matches": not diff,
            "model_checked": model_info is not None, "differences": diff}


def freeze(model_info: dict, label: str) -> dict:
    config = current_config()
    document = {
        "label": label,
        "frozen_on": date.today().isoformat(),
        "fingerprint": config_fingerprint(config),
        "model_build": {key: model_info.get(key) for key in MODEL_BUILD_KEYS}
                       | {"ollama_version": model_info.get("ollama_version")},
        "config": config,
        "note": NOTES.get(label, f"{label} configuration. Any change after this date is a new configuration "
                                 "and its results are reruns."),
    }
    FROZEN_PATH.parent.mkdir(exist_ok=True)
    FROZEN_PATH.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return document


def _describe_model() -> dict | None:
    import anyio
    from .llm import ModelUnavailable, OllamaChat
    try:
        return anyio.run(OllamaChat.from_settings().describe)
    except ModelUnavailable as exc:
        print(f"model not checked: {exc}", file=sys.stderr)
        return None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["check", "write"])
    parser.add_argument("--label", default="week13-demo")
    args = parser.parse_args(argv)
    model_info = _describe_model()
    if args.command == "write":
        if model_info is None:
            sys.exit("Ollama must be running to record the exact model build")
        document = freeze(model_info, args.label)
        print(f"froze {document['label']} ({document['fingerprint']}) -> {FROZEN_PATH}")
        return
    result = status(model_info)
    print(json.dumps(result, indent=2))
    if not result["matches"] or not result.get("model_checked"):
        sys.exit(1)


if __name__ == "__main__":
    main()
