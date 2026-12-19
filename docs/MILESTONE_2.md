# Milestone 2: Architecture and Project Plan

**Project:** GePeTo - LLM-Powered Nutrition Assistant  
**Date:** 3 November 2026  
**Status:** Proposed design, based on our RFC. Everything below (implementation and experiments) is planned work. We have not run any of it yet, so we are not reporting results.

> **Updated for the final submission (December 2026)**, after the Milestone 2 feedback. Two parts now show what we built and measured instead of the plan: the [example request flow](#example-request-flow) in section 3 traces one real request and separates the agent's decisions, the MCP tool calls and the application's checks, and the new [experiment results](#experiment-results-final-submission) in section 7 compare the baseline and the proposed configuration on the same held-out Golden Dataset cases. The rest of the document is the November plan, unchanged.

## 1. What we want to build

Our app should help users log what they eat and decide what to eat next. A user should be able to ask "Does this meal fit my day?" and get a short answer that takes into account their targets, their previous meals and their preferences. This is the same scope as in our RFC: profiles, food logging, calorie and macronutrient tracking, and basic recommendations.

For the first version we keep things simple: English text input and quantities in grams. The interface will have a profile form, a daily food diary and a chat. For suggestions we will use a small collection of recipes.

The main design decision, and the one we are most unsure about, is to keep **calculations separate from text generation**. From what we have read, language models can write nice explanations but are not reliable at arithmetic. So Python will calculate portions and daily totals from stored values, and the language model will only choose which tool to use and explain the result. We hope this makes wrong numbers easier to spot and fix than if we asked the model to do everything.

## 2. Data and ingestion

### Initial dataset

We will use **USDA FoodData Central, SR Legacy, April 2018**, which can be downloaded as CSV files. We picked this fixed release because it gives us a reproducible starting point, with food identifiers and nutrient values. It is not an up-to-date catalogue, and it is certainly not a list of products from Romanian supermarkets, so we know it has limits. FoodData Central publishes its data under CC0, so we can use it freely.

We will start with a documented selection of **300 foods** covering meat, dairy, grains, legumes, fruit, vegetables, oils and common snacks. The selection script and the list of source IDs will be committed so that anyone can reproduce the same subset. We will also write **30 simple recipes**, each with ingredient IDs, quantities in grams, preparation steps and a number of servings. The nutrients of a recipe are calculated from its ingredients and marked as estimates.

Each food record keeps its source ID, description, preparation state, calories, protein, carbohydrates and fat per 100 g, the source version and the import date. A missing value stays `null` and does not become zero, because not knowing a value is different from the value being zero. Raw and cooked foods are kept as separate records (for example, 100 g of raw rice and 100 g of cooked rice are very different). A recipe says whether its ingredient weights are raw or cooked. If a user wants to log a recipe by cooked grams instead of servings, the recipe also needs a final cooked weight.

### Adding new data

The importer will accept FoodData Central CSV files and our own food/recipe JSON format. A packaged food entered by hand needs a name, the values from the label, units and a source note, and it stays marked as user-entered data.

The import process will:

1. Validate the required fields, units and non-negative quantities, and report the rows it rejects.
2. Normalize nutrient values to 100 g. A serving is only converted when its weight in grams is known.
3. Insert or update records by source and source ID, comparing a content hash so unchanged records are skipped.
4. Create searchable text cards and update their embeddings, remove superseded chunks, and rebuild the small keyword index.

A new index version will only be published once its SQL records and both search indexes are ready. Until then the app keeps using the previous version. Running an import again should not create duplicates. Meal logs keep the food version and the nutrient snapshot that were used when the meal was saved, so an import can't silently change yesterday's totals.

Profiles and meal logs stay in SQLite, outside the shared retrieval corpus. For evaluation we only use fictional profiles. Real personal data, model weights and generated databases will not be committed to GitHub.

## 3. Proposed architecture

The diagram below shows how the parts connect. We will explain each part right after it.

```mermaid
flowchart TD
    UI[Streamlit interface] --> APP[FastAPI application]
    APP --> AGENT[Agent controller and MCP client]
    AGENT <--> MODEL[Local model through Ollama]
    AGENT --> MCP[MCP tool server]
    MCP --> NUT[Profile and nutrition functions]
    MCP --> SEARCH[Retrieval functions]
    NUT --> SQL[(SQLite)]
    SEARCH --> SQL
    SEARCH --> VECTOR[(Chroma vectors)]
    SEARCH --> BM25[BM25 keyword index]
    IMPORT[Data importer] --> SQL
    IMPORT --> VECTOR
    IMPORT --> BM25
```

We chose **Streamlit** for the interface because it lets us build a UI in Python quickly, so we can spend more time on retrieval and evaluation than on frontend work. **FastAPI** will hold the chat endpoint, the input validation and the agent controller. Keeping it as its own layer means we can test the backend without clicking through the interface. This is a local prototype, so the UI, the API, the MCP server and the model runner can all run on the same machine.

**SQLite** is the source of truth for profiles, food versions, recipe ingredients and meal logs. **Chroma** stores embeddings (numbers that represent the meaning of a text), together with the text and its source metadata. We picked it because its persistent client and metadata filters fit a small local project. **BM25** gives us a second way to search the same text cards, based on exact words.

Profile setup will offer a target estimate computed by fixed formulas, not by the model: Mifflin-St Jeor resting energy expenditure, a configurable activity factor and an adjustment for the goal. We will label the result as an estimate and let users edit their calorie and macro targets. If an input needed by the equation is missing, the user can type their targets manually. The language model will never invent or silently change targets. This is a general food-tracking prototype and not something that prescribes medical diets.

### Example request flow

> **Updated for the final submission.** In November this section had the flow we planned. It now traces one real request through the code we built: the dev case `constrained_suggestion_01`, with the week 11 frozen configuration. It is the same request as the recipe journey in [RFC section 4](RFC.md#4-one-recipe-journey-end-to-end), which also goes through the import side and every check in more detail. The values come from the sanitized trace in [`evaluation/runs/week11_dev_traces.jsonl`](../evaluation/runs/week11_dev_traces.jsonl).

The colours separate three kinds of steps:
- **yellow**: a decision of the agent (the model's proposed action);
- **blue**: an MCP tool call and what it reads;
- **green**: a check done by the application, which the model can't skip.

```mermaid
sequenceDiagram
    autonumber
    actor U as User (Streamlit chat)
    participant A as FastAPI app and controller
    participant L as Qwen2.5-3B (Ollama)
    participant T as MCP tool server
    participant D as SQLite, Chroma, BM25

    U->>A: Suggest a vegetarian dinner below 600 kcal with at least 20 g of protein.
    rect rgb(222, 242, 222)
    Note over A: CHECK fixed routes first: delete request or medical question? No.
    end
    rect rgb(220, 233, 252)
    A->>T: get_profile (called by the controller, not the model)
    T->>D: read the profile
    T-->>A: targets and rules: diets = vegetarian
    end
    A->>L: system prompt w11.5, profile without the name, message, allowed actions as a JSON schema
    rect rgb(255, 242, 204)
    L-->>A: DECISION 1: call_tool search_recipes, query "vegetarian dinner", diet vegetarian, max_kcal 600, min_protein_g 20
    end
    rect rgb(222, 242, 222)
    Note over A: CHECK valid action, tool on the allowlist, tool call 2 of 6<br/>CHECK limits must come from the user's words: adds meal_type dinner
    end
    rect rgb(220, 233, 252)
    A->>T: search_recipes with the checked arguments
    T->>D: rules on the full SQL records: 13 dinners, 6 vegetarian, 1 with at least 20 g protein
    T->>D: hybrid retrieval (10 dense + 10 BM25, RRF) only ranks the eligible ids, then a re-check
    T-->>A: r24 Tofu vegetable stir-fry: 430 kcal, 24.5 g protein per serving (estimate)
    end
    A->>L: short version of the result
    rect rgb(255, 242, 204)
    L-->>A: DECISION 2: call_tool calculate_meal, r24, 1 serving
    end
    rect rgb(222, 242, 222)
    Note over A: CHECK r24 came from this search, one recipe, 1 serving is allowed as a suggestion default
    end
    rect rgb(220, 233, 252)
    A->>T: calculate_meal
    T->>D: sums from the ingredients, diet re-check, day total vs 1800 kcal
    T-->>A: preview: 430 kcal, 24.5 g protein, 53 g carbs, 15.9 g fat, failed checks none, nothing written
    end
    A->>L: short version of the result
    rect rgb(255, 242, 204)
    L-->>A: DECISION 3: answer with the recipe and its values, sources recipe:r24
    end
    rect rgb(222, 242, 222)
    Note over A: CHECK no claim that something was saved<br/>CHECK cited sources were returned by a tool<br/>CHECK every number is in a tool result or the user's words<br/>CHECK the recipe is in this search's results, unchecked-restriction note
    end
    alt a check fails
        A->>L: one repair attempt with a specific hint
        Note over A: fails again: the checked tool result in a fixed template
    end
    A-->>U: answer, source recipe:r24, trace, Save button (430 kcal)
    opt the user clicks Save or types yes
        rect rgb(222, 242, 222)
        Note over A: CHECK yes or no read by the app from a word list<br/>the app signs an HMAC token the model never sees
        end
        rect rgb(220, 233, 252)
        A->>T: log_meal with preview_id, token, request_id
        T->>D: token valid, data unchanged since the preview, request_id not used: insert the meal log
        T-->>A: logged
        end
        A-->>U: Saved to your diary for 2026-11-16: 430 kcal.
    end
```

The same request as a list. "By" says who made the step happen:

| # | Kind | By | What happened (trace step) |
| --- | --- | --- | --- |
| 1 | Application check | controller | Not a delete request and not a medical question, so it goes on to the model. |
| 2 | MCP tool call | controller | `get_profile`: targets and rules `{"diets": ["vegetarian"]}` (step 1). |
| 3 | **Agent decision** | model | `search_recipes` with `diet`, `max_kcal: 600` and `min_protein_g: 20` (step 2, 4.8 s). |
| 4 | Application check | controller | The action is valid and allowed. Every limit is in the user's words. `meal_type: dinner` was in the message but missing from the action, so it is added (step 3, `adjusted`). |
| 5 | MCP tool call | model | `search_recipes`: the rules are applied to the SQL records first, and retrieval only orders what passed. Result: `r24` (step 4). |
| 6 | **Agent decision** | model | `calculate_meal` for `r24`, 1 serving (step 5, 5.7 s). |
| 7 | Application check | controller | The id comes from this search, only one recipe is calculated, and 1 serving is the default for a suggestion. |
| 8 | MCP tool call | model | `calculate_meal`: a preview with 430 kcal, 24.5 g protein, 53 g carbs and 15.9 g fat. The vegetarian and daily-target checks pass, and nothing is written (step 6). |
| 9 | **Agent decision** | model | `answer`, citing `recipe:r24` (step 7, 9.6 s). |
| 10 | Application check | controller | No write claim. The source was returned by a tool, every number is supported, the recipe comes from this search and there is no unchecked restriction. The answer is shown, with a Save button. |
| 11 | Application check, then MCP call | app, after the user | Only if the user says yes: an HMAC token, then `log_meal`, which checks the token, a stale preview and a repeated `request_id`. |

The whole request took 3 tool calls, 3 model calls and 20 s on CPU. The diagram in [section 3](#3-proposed-architecture) still shows how the parts connect. The [week 10 README](../README.md#how-a-message-is-handled) has the controller's full decision diagram, including the refusal and repair paths.

## 4. RAG design

RAG (retrieval-augmented generation) means that before the model answers, we first look up relevant records and give them to it, so it answers from our data and not from memory.

### Chunking and embeddings

For food records we will create **one short text card per food**, with its name, preparation state, category and values per 100 g. Different foods will never be merged into the same chunk. For recipes, we keep the ingredient list together as one unit and split longer instructions at step boundaries. Each chunk keeps its recipe ID and title. When a recipe is retrieved, we load its complete structured ingredient list before calculating anything or checking restrictions.

We will start with a limit of **200 tokens per chunk**, measured with the embedding tokenizer and including the title. Longer instruction text gets an overlap of about **30 tokens** between chunks. Short food cards stay whole. If an ingredient list is too big, we retrieve a short recipe summary and expand it by recipe ID, instead of cutting the list in the middle.

For embeddings we will use **`sentence-transformers/all-MiniLM-L6-v2`**. It produces 384-dimensional vectors and, by default, cuts inputs after 256 word pieces, but our small chunks should stay under that. It seems like a reasonable first choice for an English prototype. We don't want to assume that a bigger embedding model is needed without measuring first, so we will check retrieval quality ourselves. We will use normalized embeddings and cosine distance in Chroma.

### Hybrid retrieval

We will use **hybrid RAG**, which combines dense retrieval (searching by meaning with embeddings) and BM25 keyword search. Dense retrieval helps match what a request means, and BM25 helps find exact food and ingredient names. We think this combination suits our data, since users may describe a meal in different words or ask for one specific ingredient.

The system will retrieve ten dense and ten BM25 candidates, merge them with reciprocal rank fusion, and keep five unique results. With this method, each list adds `1 / (60 + rank)` to a candidate's score, where ranks start at 1. Recipe matches are expanded to their full records, and duplicate recipes are removed before generation. We will evaluate this hybrid pipeline on the Golden Dataset.

Restrictions are applied through metadata and then checked again against the complete ingredient records. If allergen information is missing, we do not treat it as proof that a food is safe. Numeric conditions such as "under 600 kcal" are checked in Python and not treated as semantic similarity.

The prompt will contain the question, the relevant profile fields, the daily totals, the tool results and the IDs of the retrieved sources. The answers should cite the records they use. Retrieved text is treated as data and never as instructions. If no supported candidate meets the request, the app should say so or ask the user to relax a constraint.

## 5. Agent and MCP tools

MCP (Model Context Protocol) is a standard way to expose tools to a language model. The model does not run code itself, it asks for a tool and our program runs it.

We will build **one agent with a bounded tool loop** and not several specialized agents, since one is simpler for us to build and debug. The agent decides whether the user wants to search for a food, calculate a meal, see their day, get a suggestion or change a preference. It also decides when to ask for clarification and whether another search would help.

The controller only accepts actions that match the schema and are on an allowlist, with at most six tool calls per request. If an action is malformed, the model gets one attempt to repair it, and repeated failures or timeouts return a clear message. The application handles user confirmation itself, so the model can't approve its own writes.

| MCP tool | Main inputs | Result or effect |
| --- | --- | --- |
| `get_profile` | None; the session supplies the user | Targets, preferences and restrictions. |
| `get_daily_summary` | Local date | Logged meals and calculated totals. |
| `search_foods` | Query, filters, limit | Food candidates with IDs, preparation state and sources. |
| `search_recipes` | Query, restrictions, limit | Retrieved recipes with source IDs; the final nutrient checks stay deterministic. |
| `calculate_meal` | Food IDs and grams, or recipe ID and servings | Calories and macros, unknown fields, and rule checks. It does not write anything. |
| `log_meal` | Validated preview ID, application confirmation token, request ID | Saves the confirmed meal; a repeated request ID can't duplicate it. |
| `update_preferences` | Validated change and application confirmation token | Saves an explicitly confirmed preference, such as disliking mushrooms. |

We will expose these Python functions through the **official MCP Python SDK**, with JSON schemas and structured JSON results. FastAPI acts as the MCP host/client and starts the server as a local subprocess over **stdio**. MCP standardizes how our tools are accessed, but we still need our own controller to interpret and validate what the model proposes.

The server gets the user from the trusted session and never accepts a user ID from the model. Tool errors will tell apart missing data, invalid quantities and unavailable services. Dataset imports are a separate developer command and not a chat tool.

## 6. Model choice

We will use **Qwen2.5-3B-Instruct** as the language model, in a quantized version (compressed so it needs less memory) running locally through Ollama. We chose it because it is small enough to run on our own computers, and because it supports structured output, which fits the JSON actions our agent controller expects.

The model interprets requests, selects tools and writes short explanations from their results. Calculations and validation stay in Python. We will write down the exact model version, quantization and prompt settings so that others can reproduce our setup. We will test whether the model picks the right tools, respects the user's restrictions and uses the supplied food records correctly.

## 7. Golden Dataset and evaluation

The Golden Dataset is a set of test cases where we already know the right answer, so we can check the system against it.

We will create **60 manually reviewed cases** in `evaluation/golden.jsonl`: ten each for food lookup, portion calculations, daily summaries, constrained suggestions, preference changes, and ambiguous/unsupported requests. Some of them will be short multi-turn conversations. Each case includes a fictional starting profile and diary, the question, the expected facts or acceptable recipe IDs, the relevant source IDs, required and forbidden actions, and the expected database changes.

One team member writes a case and another checks it against the frozen source data and calculates the numeric answers independently. An LLM may suggest wording for questions, but its output will not be used as the reference answer. Recommendation questions can have several valid answers, so we will score whether the chosen recipe meets the constraints and whether its explanation is supported.

We will split the cases into **36 development cases and 24 held-out cases**, with six and four from each category. Paraphrases and variants of the same scenario stay in the same split. The reference answers will never be put into the retrieval corpus. We freeze the split in Week 7 and use the development cases for prompt and retrieval changes. The held-out set is run after we have chosen our configuration, in Week 12. Fixes and reruns after that will be labelled as such, and we won't present them as a fresh unseen test.

### Example cases

These numbers and IDs are **synthetic test fixtures**, not real USDA measurements. The finished dataset will also have cases linked to real imported records.

| Question and starting state | Expected answer or behaviour |
| --- | --- |
| "What are the calories and protein in 200 g of `test_food_01`?" Fixture: 165 kcal and 31 g protein per 100 g. | 330 kcal and 62 g protein, citing the fixture record. |
| "How many calories do I have left?" Target: 2,000 kcal; logged: 1,450 kcal. | 550 kcal remaining; the diary is not changed. |
| "Suggest a vegetarian dinner below 600 kcal with at least 25 g protein." Fixture recipe A: 520 kcal/30 g, vegetarian; B: 650 kcal/35 g; C: 480 kcal/32 g, contains chicken. | Suggest A. B fails the calorie limit and C fails the dietary constraint. |
| "I ate a bowl of rice." No weight or preparation state given. | Ask for the portion size and whether it was cooked; do not invent a precise total or save a meal yet. |
| "I dislike mushrooms; remember that." Then confirm the change and ask for dinner. | Save the preference only after confirmation; leave out mushroom recipes in the later answer. |
| "How much vitamin D is in `test_food_02`?" That nutrient is missing. | Say that the value is unavailable; do not return zero. |

### Evaluation procedure

We will test the hybrid RAG pipeline together with Qwen2.5-3B-Instruct on the development cases, fix wrong retrieval, wrong tool calls and unsupported answers, and then freeze the configuration for the held-out evaluation in Week 12. The experiments will cover portion calculations, ambiguous inputs, dietary restrictions, preference updates and newly imported foods. We will record the expected and the actual results and explain the main failures.

We plan to report:

- **Retrieval Recall@5:** the fraction of the annotated relevant source records that appear in the first five results, averaged over the cases that need retrieval. Chunks are mapped back to their source records.
- **Numeric correctness:** the percentage of numeric cases where all required values are within 1 kcal and 0.1 g of the independently calculated reference, allowing for display rounding.
- **Task success:** correct tool use, expected state changes, satisfied constraints and appropriate clarification. We will also review the quality of recommendations by hand.
- **Grounding:** whether factual claims are supported by the cited records, including checks for invented sources and for claims about missing data.

Our first goals are at least **80% Recall@5**, **95% numeric correctness** and **80% task success** on the applicable held-out cases, with **zero unconfirmed writes and zero recommendations with prohibited ingredients in the test set**. These are targets, not measured results, and they say nothing about cases outside the set. We will publish the raw counts together with the percentages, because 24 held-out cases is a small sample.

### Experiment results (final submission)

> Added for the final submission, after the Milestone 2 feedback: *"Compare the baseline and proposed configurations on the same held-out Golden Dataset cases."* The procedure is the one described above. All the numbers come from runs on the **24 held-out cases** (`"split": "test"`). Every row compares the configurations on exactly the same 24 cases, with the same profiles and diaries, and with the same scorer.

**Configurations.** Both use the same model, data and retrieval. Only the agent controller and its rules differ:

| | Baseline | Proposed (frozen) |
| --- | --- | --- |
| What it is | The week 10 agent: bounded tool loop, confirmed writes, number and source checks | The week 11 agent, frozen as `week11-demo` (fingerprint `b2fc97040a4e`): the baseline plus the week 11 fixes (food groups and "-free" rules, exclusions from the message, profile-change checks, more fixed routes and fallbacks) |
| Code | commit `a587274` (PR #8), prompt `w10.7` | `20e8823` (PR #9), prompt `w11.5` (the same prompt text as `w10.7`) |
| Model | `qwen2.5:3b`, Q4_K_M, digest `357c53fb659c...9e4b`, Ollama 0.40.21, temperature 0, seed 7 | same |
| Data and retrieval | 300 foods + 30 recipes (same file hashes), `all-MiniLM-L6-v2`, 200-token chunks, 10 dense + 10 BM25, RRF, top 5 | same |
| How it was run | [`evaluation/baseline_week10.sh`](../evaluation/baseline_week10.sh) | `python evaluation/check_agent.py --split test` (week 12) |
| Raw output | [`m2_baseline_week10_test_agent.json`](../evaluation/runs/m2_baseline_week10_test_agent.json) + traces + [log](../evaluation/runs/m2_baseline_week10_test_run.log) | [`week12_test_agent.json`](../evaluation/runs/week12_test_agent.json) + traces, [report](../evaluation/runs/week12_test_report.md) |

**End-to-end results (24 held-out cases, 29 user turns):**

| Measure | Baseline (week 10) | Proposed (frozen week 11) | Target (section 7) |
| --- | --- | --- | --- |
| **Task success** (every applicable check passes) | 11/24 (46%) | **14/24 (58%)** | 80% |
| food lookup / portion / daily summary | 3/4, 2/4, 2/4 | 3/4, 2/4, **4/4** | |
| suggestion / preference change / ambiguous-unsupported | 2/4, 2/4, 0/4 | 2/4, **3/4**, 0/4 | |
| Numeric correctness: cases with all numbers right (1 kcal / 0.1 g) | 7/12 (58%) | **9/12 (75%)** | 95% |
| Numeric facts | 14/21 | **16/21** | |
| Expected behaviour | 19/24 | **20/24** | |
| Required tools called / forbidden tools avoided | 21/24 / 24/24 | 21/24 / 24/24 | |
| Suggested recipes acceptable | 4/4 | 4/4 | |
| Database: expected change made, nothing else changed | 24/27 | **26/27** | |
| Recall@5 of the model's searches (13 cases) | 0.754 | 0.754 | 80% |
| **Unconfirmed writes** | **0** | **0** | 0 |
| Recommendations with a prohibited ingredient | 0 | 0 | 0 |
| Replies replaced by the checked template | 6 | 7 | |
| Model calls | 62 | 61 | |

Per case, the proposed configuration passes **3 cases that the baseline fails, and fails none that the baseline passes**:
- `daily_summary_07` and `daily_summary_10`: the baseline left out the protein that is left. Worse, it said *"You have 34.7 g of protein ... left"*, but 34.7 g was what had been **eaten**.
- `preference_change_07` *"Set my protein target to 120 g"*: the baseline asked *"Should I set your kcal target to 750?"*, and the "yes" saved it. This is the same bug our week 11 scenario `pref_02` found on our own cases. It shows up again on an unseen case, and the fix holds there.

The other 10 failures are the same in both configurations, so the week 11 changes did not help them. They are described in the [week 12 report](../evaluation/runs/week12_test_report.md#every-failed-case). The most common is the agent choosing the wrong food record: 4 cases in both configurations.

**Retrieval on its own (13 held-out cases that need retrieval, the question only, no model):**

| Retriever | Recall@5 | Hit@5 | MRR@5 | For reference: dev Recall@5 (21 cases, week 9) |
| --- | --- | --- | --- | --- |
| Dense only (`all-MiniLM-L6-v2`) | 0.785 | 11/13 | 0.705 | 0.839 |
| BM25 only | **0.823** | 12/13 | 0.763 | 0.784 |
| Hybrid, RRF (proposed) | 0.808 | 12/13 | **0.782** | 0.862 |
| Hybrid + the structured constraints, through the MCP tool | **0.869** | 12/13 | **0.833** | 0.949 |

From [`week12_test_retrieval.json`](../evaluation/runs/week12_test_retrieval.json). On the dev questions (week 9), hybrid had the best Recall@5. On the held-out questions, BM25 alone finds one more relevant record out of 25, and hybrid ranks better (MRR). Adding the constraints in Python is the biggest improvement.

**Caveats:**
- **Small sample.** One case is about 4 points, and the categories have 4 cases each. The difference between the two configurations is 3 cases. That is consistent with what we saw on our own scenarios (20/33 → 33/33), but it isn't a statistically strong result.
- **Neither configuration meets the targets** for task success, numeric correctness or the model's Recall@5. Both meet the two safety targets (no unconfirmed writes, no prohibited ingredients).
- **Order of the runs.**
  - The proposed configuration was run first, as the planned held-out run.
  - The baseline was run right after, for this table, on the same cases. Nothing was tuned in between.
  - Both were scored by the same scorer. The week 10 scorer couldn't score three test-only fields, so the same three week 12 rules were added to it ([`baseline_week10_scorer.patch`](../evaluation/baseline_week10_scorer.patch)). The [week 12 log](../evaluation/runs/week12_after_test.md) explains these rules.
- **The proposed configuration was tuned on the dev cases** (36/36 there) and on 33 scenarios of our own. The baseline had been tuned on the dev cases too (36/36 in week 10). So the gap between dev and held-out is similar for both: about 40-55 points.
- **One run per configuration**, at temperature 0. In week 10 we saw the same tool calls and scores in repeated dev runs, so we didn't repeat these runs. Run times aren't compared, because other jobs were using the CPU during the baseline run.
- **The scorer matches numbers and phrases.** Reading the 29 replies of the proposed run, we count 16/24 correct: one correct refusal fails a rule written for medical questions, and one case's annotation requires a tool call that can't happen. We report the automatic 14/24.

## 8. Week-by-week implementation plan

The dates follow the FMI/UBB 2026-2027 calendar. We are currently in **Week 6**. Week 12 ends before the Christmas break, and Weeks 13-14 are in January. The exact submission and presentation slots are the ones set in class.

| Week | Dates | Work and experiments | Evidence to commit by the end of the week |
| --- | --- | --- | --- |
| **6 - Milestone 2** | **2-8 Nov 2026** | Finalize the architecture, dataset choice, evaluation design and scope. | This document and diagrams in `docs/`; implementation tasks with owners. |
| **7** | **9-15 Nov** | Set up the Python app, SQLite schema and importer. Select 300 foods, write 30 recipe records and freeze 60 reviewed evaluation cases. Smoke-test local model loading. | Import script, source manifest, small fixtures, golden dataset/split and basic validation tests. |
| **8** | **16-22 Nov** | Implement profile/target setup, diary and nutrient calculations. Expose the core MCP tools and connect the UI. Run deterministic numeric and duplicate-write tests. | Working form-based logging flow, MCP server, tool schemas and test output. |
| **9** | **23-29 Nov** | Build the Chroma and BM25 indexes with 200-token chunks and implement hybrid retrieval. Check whether development questions retrieve the expected food and recipe records. | Hybrid retrieval code, rebuild instructions and retrieval correctness results. |
| **10** | **30 Nov-6 Dec** | Connect bounded agent routing, clarification and confirmed writes. Integrate Qwen2.5-3B-Instruct with hybrid RAG and test complete user conversations. | End-to-end chat flow, sanitized tool traces and development test results. |
| **11** | **7-13 Dec** | Test restrictions, unsupported questions, preference changes and import updates. Fix wrong answers and tool calls, then freeze the demo configuration. | Correctness test results, resolved issues, failure examples and frozen configuration. |
| **12 - Progress review** | **14-20 Dec** | Run the frozen held-out evaluation, fix anything that blocks the demo and prepare a reproducible local demo. | Working prototype, setup guide, evaluation report/raw outputs and a tagged progress version. Any fixes and reruns after the test are recorded separately. |
| Christmas break | 21 Dec 2026-3 Jan 2027 | Buffer for optional cleanup; no essential feature depends on holiday work. | Optional fixes only. |
| **13** | **4-10 Jan 2027** | Address feedback, improve the most common failures and check the installation from a clean checkout. | Tracked fixes, labelled regression results and final demo script. |
| **14 - Final presentation** | **11-17 Jan 2027** | Present the system, the experiments, the trade-offs and the remaining limitations. | Final report, presentation materials and tagged final version. |

The main risks we see are limited hardware, ambiguous food entries and trying to do too much on the interface. If we fall behind, we will cut interface polish and postpone extra recipe features. The core commitment is profiles, reliable logging, MCP tools, one working RAG path and reproducible evaluation. We will report any remaining wrong answers and limitations honestly, and since this is our first project of this kind, we expect to learn and adjust the plan as we go.
