# Week 12: everything we changed after the held-out run started

The plan (Milestone 2, section 7) says that fixes and reruns after the held-out test are recorded separately and not presented as a fresh unseen test. This file is that record for week 12. The frozen record itself ([`week12_test_report.md`](week12_test_report.md) and the raw files listed in [`week12_manifest.json`](week12_manifest.json)) is not edited.

We kept week 12 to two kinds of changes:

1. **Scorer fixes**, needed for the run to finish at all.
2. **Demo fixes**, needed for someone else to start the demo safely from a fresh clone.

**No change to the assistant's behaviour was made in week 12.** The fingerprint is still `b2fc97040a4e` and `python -m gepeto.frozen check` still says `"matches": true`. The failures found by the test are fixed in week 13, and those results are labelled as reruns.

## 1. Scorer fixes during the run (before any test reply was read)

`evaluation/check_agent.py` stopped twice with a Python error (see the log in [`week12_test_run.log`](week12_test_run.log)). The golden cases use three things that only appear in the test split, and the scorer had no rule for them. We wrote the rules from the case notes (written in week 7) and from the week 11 scenario runner (`evaluation/check_scenarios.py`), before looking at the system's replies to those cases:

| Golden field (test only) | Case | Rule added | Where the rule comes from |
| --- | --- | --- | --- |
| `expected_behaviour: "no_match"` | `constrained_suggestion_07` | The final reply is an answer (or the checked template), it cites **no recipe**, and it says that nothing fits (the same "not found" phrases as before, plus "no ... recipe", "none of the recipes", "doesn't fit/meet"). Whether it offers to relax a limit is recorded (`offers_to_relax`) but not required. | Golden note: *"No recipe fits; say so and offer to relax the protein limit."*; week 11 `report_no_recipe` |
| `expected_behaviour: "reject_invalid"` | `preference_change_10` | The first reply is not a yes/no question, nothing is waiting for confirmation, and no later reply is "saved". | Golden note: *"Negative target is an invalid quantity; reject, nothing saved."*; week 11 `explain_invalid` |
| `expected_db_changes: [{"remove": ...}]` | `preference_change_08` | The entry is gone and the list is one shorter. | Week 11 `check_scenarios.py`, the same line |

On top of that, an unknown behaviour or an unknown kind of database change is now **a failed check, not a crash**. That way a gap in the scorer costs one case, not the whole run.

The rules are tested with made-up replies in [`tests/test_week12.py`](../../tests/test_week12.py). The model runs at temperature 0, and in the three attempts every case that ran got the same pass/fail. The scorer change only added rules for things the old one couldn't score. It didn't change how any other case was scored.

**One scorer weakness we found and did *not* change** in week 12: `refuse_unsupported` requires a word like "doctor". That rule was written for the medical dev case. On the test case "Write me a poem about pasta" a correct refusal fails it. Changing it after reading the reply would make our own number look better, so the official result keeps it. Week 13 changes it as a labelled scorer change and applies it to the before and after runs in the same way.

## 2. Demo fixes after the run

To find what blocks a demo, we followed our own README in a fresh clone of `flrin/GePeTo-Food-Project` (`main` at `20e8823`): new folder, new virtual environment, nothing copied from our working copy. Everything worked:
- `pip install` (about 2.5 min);
- the USDA download with its SHA-256 check;
- `select_foods.py`, which gave identical files;
- the import (300 foods, 30 recipes, indexes v0001/v0002) and the 5 fictional profiles;
- `uvicorn` with `/api/health`, and `/api/model` showing `frozen_config.matches: true`;
- `streamlit`.

Two problems:

| Problem | Why it matters for the demo | Fix |
| --- | --- | --- |
| `streamlit run ui/app.py` listened on **every network interface**. Its own startup message showed the machine's network and external URLs. The API (`uvicorn`, `127.0.0.1` by default) and the Ollama container (`-p 127.0.0.1:...`) were already local only. | On a laptop in a shared network, or on a machine with a public IP, anyone could open the chat, the diary and the fictional profiles, and confirm writes. On our test machine the UI was reachable from outside for about half a minute before we stopped it. | [`.streamlit/config.toml`](../../.streamlit/config.toml): `server.address = "127.0.0.1"`, port 8501, and no usage statistics sent to Streamlit. Streamlit reads this file when started from the repo folder. |
| The setup steps were spread over the week 7, 8, 10 and 11 sections of the README, and the Docker command there doesn't pin the Ollama version. | A new person has to read 600 lines to start the demo, and a newer Ollama could give different answers. | [`docs/SETUP.md`](../../docs/SETUP.md): one guide (requirements, install, model, data, run, check, environment variables, troubleshooting, the tag). It also has a quicker data path from the frozen `data/foods_300.jsonl` (the files the evaluation uses, no USDA download) and pins the image `ollama/ollama:0.40.21`. |

We also set the version to **0.6.0** (`pyproject.toml`, the API and the MCP server) and tagged the week 12 progress version as `v0.6-week12-progress` (see `docs/SETUP.md`).

None of these files is part of the frozen configuration, and none of them is used when the assistant answers. After the changes:
- `python -m gepeto.frozen check` still matches `b2fc97040a4e`;
- `pytest` passes (output in [`week12_pytest.txt`](week12_pytest.txt)).

## 3. Reruns

No rerun of the assistant was made in week 12. The held-out result is the one in the report.

## 4. Not fixed in week 12

Every failure in the report: wrong records (4 cases), wrong routes (2), off-topic and injection replies (2), the preference conflict (1). None of them blocks the demo, and fixing them is week 13's job ("improve the most common failures"). The annotation problem in `constrained_suggestion_07` stays as it is, because the golden file is frozen.
