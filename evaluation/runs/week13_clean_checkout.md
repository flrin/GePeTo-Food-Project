# Week 13: installation and startup from a clean checkout

What we checked: that someone with only the repository can follow [`docs/SETUP.md`](../../docs/SETUP.md), get the demo running and see the same answers we do. We did it on 19 Dec 2026 with the week 13 branch, in a new folder, with a new virtual environment and nothing copied from our working copy. All commands ran with `HF_HUB_OFFLINE=1`.

## What was already on the machine

To be honest about what "clean" means here:

- **Not reused** from our working copy: the code, the virtual environment, the database (`gepeto.db`), the indexes (`indexes/`), and any `.streamlit` folder in the home directory (there was none).
- **Reused** from the machine: the Ollama container with `qwen2.5:3b` already pulled, the Hugging Face cache with `all-MiniLM-L6-v2`, and pip's download cache. So the timings below don't include the 1.9 GB model download, and `pip install` was faster than on a machine that never downloaded the packages. Week 12 already tested those downloads in its fresh clone.

## Transcript (shortened, paths replaced with `<clone>`)

```text
$ git clone --branch week13-feedback-fixes https://github.com/dobrerares/GePeTo-Food-Project.git clean
$ cd clean && git status --short | wc -l
0
$ python3 -m venv .venv && source .venv/bin/activate
$ pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
$ pip install -e ".[dev]"                                      # both: 1 min 53 s
$ python -m gepeto.importer foods data/foods_300.jsonl --no-index
foods: inserted=300 updated=0 unchanged=0 rejected=0  ->  <clone>/gepeto.db
$ python -m gepeto.importer recipes data/recipes.json
recipes: inserted=30 updated=0 unchanged=0 rejected=0  ->  <clone>/gepeto.db
published v0001: 330 records, 330 chunks (max 143 tokens), embedded 330, reused 0, superseded 0  ->  <clone>/indexes
$ python scripts/seed_profiles.py
added profile 1: Ana (fictional)
...
5 profiles in <clone>/gepeto.db                                # data step: 13 s
$ python -m gepeto.frozen check
{"frozen": true, "label": "week13-demo", "fingerprint": "e0ac85b3ef0d", "matches": true, "model_checked": true, "differences": []}
$ python -m pytest -q
234 passed, 2 skipped, 1 warning in 78.80s
$ git status --short --ignored
!! .venv/   !! gepeto.db   !! gepeto.egg-info/   !! indexes/   !! __pycache__ folders
$ uvicorn gepeto.api:app --port 8000 &
$ streamlit run ui/app.py &
$ ss -ltn | grep -E ':8000|:8501'
LISTEN 0 2048 127.0.0.1:8000 0.0.0.0:*
LISTEN 0 2048 127.0.0.1:8501 0.0.0.0:*
$ curl -s localhost:8000/api/health
{"ok":true,"db":"<clone>/gepeto.db"}
$ curl -s localhost:8000/api/model          # name, digest, frozen_config
qwen2.5:3b  357c53fb659c...  week13-demo  e0ac85b3ef0d  matches: true
$ curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8501
200
$ python scripts/demo_check.py --date 2026-12-19
11/11 demo checks passed                                       # twice in a row (runs 3 and 4)
```

After the setup, `git status` shows no changed or untracked files, only the ignored ones. The setup doesn't write anything into tracked files.

## Problems found, and what we did

| # | Problem | Why it matters | What we did |
| --- | --- | --- | --- |
| 1 | `streamlit run ui/app.py` started in the background never came up (no port 8501). On a machine where Streamlit has never run, it first asks for an email address on the terminal. Without a terminal it waits there forever. In week 12 we started it from an interactive terminal, so we pressed Enter without noticing. | The demo UI doesn't start from a script, a service, or anything without a terminal. | [`.streamlit/config.toml`](../../.streamlit/config.toml): `server.headless = true`. It skips the question and doesn't try to open a browser. After `git pull` the UI came up on `127.0.0.1:8501` and answered with HTTP 200. Not part of the frozen configuration. |
| 2 | Demo run 1 played every demo step in **one** conversation: **6/12**. After several unrelated turns, the model answered "How many calories do I have left today?" with "Please use a tool ...", did not ask which cheese, did not say cooked rice is missing, and failed on "I like mushrooms now". Each of these steps, sent as the first message of a new conversation, gave the right answer (we checked them one by one with the traces). | The controller sends the last 8 messages as history. With a 3B model, unrelated earlier turns make the next answer worse. Our evaluation never sees this, because every golden case is a new conversation. | **Not fixed this week.** Changing the history would change the frozen configuration after the final regression runs. The demo uses the Chat tab's **New conversation** button between topics, which is how the UI is meant to be used. It is in the known limitations ([`README.md`](../../README.md), week 13). |
| 3 | Demo run 2 (new conversation per topic): **8/12**. The suggestion this time came as the checked template, and then the typed "I ate one serving of the tofu vegetable stir-fry for dinner, log it." was answered with "What is the food you had?". So nothing was saved, and the next two steps failed because of that ("1800 kcal left" was right for an empty diary). | A follow-up that refers back to the previous reply is fragile when that reply is a template. | The suggestion reply already has a **Save** button (a 1-serving preview, the path traced in the RFC). The demo now clicks it instead of typing "log it". |
| 4 | The first reply is worded differently from run to run, even at temperature 0 (run 3: "A portion of Tofu vegetable stir-fry is 1 serving, which is 430 kcal ..."; run 2: the checked template). The facts are the same. The other nine replies were word for word the same in runs 3 and 4. | Someone repeating the demo will see other sentences. | The demo checks look at facts (the recipe source, 430 kcal, the kind of reply, the database), not at sentences. [`docs/DEMO.md`](../../docs/DEMO.md) says which parts can vary. |

Runs 3 and 4 (the final demo script, commit `1395192`) passed **11/11** both times. All four runs are in [`week13_demo_runs.txt`](week13_demo_runs.txt), and run 3 with every reply is in [`week13_demo_run.json`](week13_demo_run.json).

## Afterwards

We stopped both servers and checked that ports 8000 and 8501 were free again. Ollama was only reachable on `127.0.0.1:11434` the whole time.
