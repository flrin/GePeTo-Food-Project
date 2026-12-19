# Setup guide (week 12, checked again from a clean checkout in week 13)

This guide takes you from an empty folder to the working chat demo. We tested it from a fresh clone on 19 Dec 2026 (week 12) and again from a clean checkout of the week 13 code ([`evaluation/runs/week13_clean_checkout.md`](../evaluation/runs/week13_clean_checkout.md)), on Ubuntu 24.04 with Python 3.12, 8 CPU cores, 16 GB RAM and no GPU. On that machine every command below worked as written. Everything runs locally; the only network access is the first download of the packages and the models.

If something here doesn't work for you, please open an issue with the command and the error. We only had one machine type to try it on.

## What you need

| | |
| --- | --- |
| Python | 3.10 or newer (we use 3.12) |
| Disk | about 2.2 GB for the virtual environment (with CPU-only PyTorch) + 1.9 GB for the model |
| RAM | 8 GB is enough; the model uses about 2.5 GB |
| Ollama | 0.40.21, installed or in Docker (Docker is what we use) |
| Network | only for the first setup: pip packages, the embedding model (`all-MiniLM-L6-v2`, about 90 MB from Hugging Face), `qwen2.5:3b` (1.9 GB) and, if you want, the USDA zip |

## 1. Get the code and install it

```bash
git clone https://github.com/flrin/GePeTo-Food-Project.git
cd GePeTo-Food-Project
git checkout v0.6-week12-progress        # the week 12 tagged version (see "The tagged version" below);
                                         # leave this line out for the current (week 13) code

python3 -m venv .venv && source .venv/bin/activate
pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu   # optional: CPU-only PyTorch (much smaller)
pip install -e ".[dev]"
```

Every Python dependency is pinned in [`pyproject.toml`](../pyproject.toml). On our machine the two `pip install` lines took about 40 s and 2 min.

## 2. Start the model

With Docker (this is what we use, and the image tag pins the Ollama version):

```bash
docker run -d --name gepeto-ollama -p 127.0.0.1:11434:11434 -v gepeto-ollama:/root/.ollama ollama/ollama:0.40.21
docker exec gepeto-ollama ollama pull qwen2.5:3b
```

Or with Ollama installed: `ollama pull qwen2.5:3b`.

The port is bound to `127.0.0.1`, so the model is only reachable from this computer. The frozen configuration expects the model build with digest `357c53fb659c...9e4b` (Q4_K_M). If `ollama pull` ever gives you a different build, the app still works, but `frozen_config.matches` (step 5) will say `false` and the held-out evaluation refuses to run.

## 3. Build the database and the search indexes

There are two ways. Both give the same 300 foods and 30 recipes.

**A. From the frozen data files in the repo (quick, no USDA download).** These are the exact files that the evaluation and the frozen configuration use:

```bash
python -m gepeto.importer foods data/foods_300.jsonl --no-index   # 300 foods, values per 100 g
python -m gepeto.importer recipes data/recipes.json               # 30 recipes, then builds both indexes
python scripts/seed_profiles.py                                   # the 5 fictional profiles
```

**B. Everything from the original USDA release** (the week 7 path; it downloads a 6 MB zip and checks its SHA-256):

```bash
python scripts/download_usda.py
python scripts/select_foods.py        # rewrites data/source_manifest.csv and data/foods_300.jsonl (identical, it's deterministic)
python -m gepeto.importer usda data/raw/FoodData_Central_sr_legacy_food_csv_2018-04 --manifest data/source_manifest.csv
python -m gepeto.importer recipes data/recipes.json
python scripts/seed_profiles.py
```

The first index build downloads the embedding model. After that you can set `HF_HUB_OFFLINE=1`, so nothing tries the network any more. The database goes to `gepeto.db` and the indexes to `indexes/`. Neither is committed. To start over, delete both and run step 3 again.

## 4. Run the app

```bash
uvicorn gepeto.api:app --port 8000      # terminal 1: API + MCP host + agent controller
streamlit run ui/app.py                 # terminal 2: open http://127.0.0.1:8501
```

Both only listen on `127.0.0.1`. For Streamlit this comes from [`.streamlit/config.toml`](../.streamlit/config.toml), which is a week 12 fix: before it, `streamlit run` listened on every network interface. Since week 13 the same file also runs Streamlit headless: on a machine where Streamlit never ran, it otherwise asks for an email on the terminal first, and if started without a terminal (in the background, from a script) it waits there and never comes up. Pick a profile in the sidebar; the Chat tab is the first one. The first chat message takes longer (up to about a minute) because Ollama loads the model; after that a turn takes about 10-45 s on CPU.

## 5. Check that it is the frozen configuration

```bash
curl -s localhost:8000/api/health        # {"ok": true, "db": ".../gepeto.db"}
curl -s localhost:8000/api/model         # model build + "frozen_config": {"label": "week13-demo", "fingerprint": "e0ac85b3ef0d", "matches": true, ...}
                                         # (at the week 12 tag: "week11-demo", "b2fc97040a4e")
python -m gepeto.frozen check            # the same check from the command line
pytest                                   # the tests, no model needed (they use a scripted model)
```

If `matches` is `false`, the `differences` list says what is different, for example another model digest.

## 6. The demo

[`docs/DEMO.md`](DEMO.md) is the step-by-step demo with the expected replies. With the API running, `python scripts/demo_check.py` plays it through the API and checks every step.

## Environment variables

None of them is required: the defaults are what we use.

| Variable | Default | What it changes |
| --- | --- | --- |
| `GEPETO_DB` | `gepeto.db` in the repo | SQLite database (profiles, foods, recipes, diary) |
| `GEPETO_INDEX_DIR` | `indexes/` in the repo | Chroma + BM25 index versions |
| `GEPETO_OLLAMA_URL` | `http://localhost:11434` | Where Ollama runs |
| `GEPETO_MODEL` | `qwen2.5:3b` | The chat model (anything else is not the frozen configuration) |
| `GEPETO_API_URL` | `http://127.0.0.1:8000` | Where the Streamlit UI finds the API |
| `GEPETO_CONFIRM_SECRET` | a new random secret every time the API starts | The HMAC secret for confirmed writes. Only set it if you need confirmations to survive a restart. |
| `HF_HUB_OFFLINE` | unset | Set it to `1` after the first run, so the embedding model is never fetched again |
| `GEPETO_RUN_MODEL_TESTS` | unset | Set it to `1` to also run the 2 tests that need Ollama (`pytest -m model`) |

## If something goes wrong

| What you see | Why, and what to do |
| --- | --- |
| The chat says *"The language model is not available right now ... Nothing was changed."* | Ollama isn't running or the model isn't pulled. Run step 2. The diary form keeps working without it. |
| An error that the embedding model can't be found or `huggingface.co` can't be reached | `HF_HUB_OFFLINE=1` was set before the embedding model was ever downloaded. Unset it for the first index build. |
| `frozen_config.matches: false` | See `differences`. Usually it's another Ollama model build. The app works, but its answers may differ from our reports. |
| `address already in use` | Another process uses port 8000 or 8501. Use `--port` and, for the UI, `GEPETO_API_URL`. |
| The chat search finds nothing | The index wasn't built. Run `python -m gepeto.index status`, then `python -m gepeto.index build`. |
| `streamlit run` prints "Welcome to Streamlit! ... Email:" and the UI never opens | You are running it from outside the repo folder, so `.streamlit/config.toml` (headless) isn't read. Start it from the repo folder, or add `--server.headless true`. |
| The answers get strange after many messages on different topics | Known limitation (week 13): the 3B model gets confused by long, mixed conversations. Click **New conversation** in the Chat tab when you change topic. |

## The tagged version

The week 12 progress version is the git tag **`v0.6-week12-progress`** (package version 0.6.0). The tag points at the last commit of the week 12 pull request. That version contains:

- the frozen configuration `week11-demo` (fingerprint `b2fc97040a4e`, [`config/demo.json`](../config/demo.json));
- the held-out evaluation that was run on it ([`evaluation/runs/week12_test_report.md`](../evaluation/runs/week12_test_report.md));
- the demo fixes listed in [`evaluation/runs/week12_after_test.md`](../evaluation/runs/week12_after_test.md);
- this guide.

```bash
git fetch --tags && git checkout v0.6-week12-progress
```

The tag was pushed to our fork. Whoever merges the week 12 pull request into `flrin/GePeTo-Food-Project` should also push it there. The merge keeps the same commit, so the tag stays valid:

```bash
git fetch https://github.com/dobrerares/GePeTo-Food-Project.git tag v0.6-week12-progress
git push upstream v0.6-week12-progress
```
