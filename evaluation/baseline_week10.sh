#!/usr/bin/env bash
# Milestone 2 experiment table: the baseline configuration on the held-out cases.
#
# Baseline = the week 10 controller (prompt w10.7, commit a587274, the head of PR #8).
# Everything else is the same as the frozen week 11 configuration: the model build,
# the decoding settings, the data files, chunking, embeddings and hybrid retrieval
# (git diff a587274 20e8823 changes none of those files).
#
# The week 10 scorer can't score three test-only fields (no_match, reject_invalid,
# a 'remove' change), so the same week 12 scorer rules are applied to it
# (evaluation/baseline_week10_scorer.patch). Both configurations are scored the same way.
#
#     bash evaluation/baseline_week10.sh            # needs Ollama with qwen2.5:3b, about 15 min on CPU
set -euo pipefail
ROOT=$(git rev-parse --show-toplevel)
WORK=${BASELINE_DIR:-$(mktemp -d)/gepeto-week10}
git -C "$ROOT" worktree add --detach "$WORK" a587274
git -C "$WORK" apply "$ROOT/evaluation/baseline_week10_scorer.patch"
cd "$WORK"
python evaluation/check_agent.py --split test \
    --out "$ROOT/evaluation/runs/m2_baseline_week10_test_agent.json" \
    --traces "$ROOT/evaluation/runs/m2_baseline_week10_test_traces.jsonl"
git -C "$ROOT" worktree remove --force "$WORK"
