# RFC: LLM-Powered Nutrition Assistant

> **Update (December 2026).** Sections 1-3 are the original RFC. Section 4 was added after the Milestone 1 feedback (*"trace one recipe journey end to end: show where retrieved information and sourced nutrition data enter, and how the system checks them before presenting the recipe"*). It follows one real request through the code we have now.

## 1. Problem Definition

A lot of people who want to lose weight, gain muscle or just stay where they are write down what they eat. The problem we noticed is that the numbers alone don't really tell you what to eat next. The same meal can fit your goals very differently depending on how big the portion is and what you already ate earlier that day. Taste matters too: if the app suggests something you don't like, you will just ignore it.

With this project we want to make that decision a bit easier. The idea is to put food logging and short, personal explanations or meal suggestions in the same place.

## 2. State of the Art

We looked at a few existing tools to see what is already out there.

MyFitnessPal lets users record meals and track calories and macronutrients (protein, carbs, fat). It works well as a food diary, but the user still has to figure out by themselves what the numbers mean for the next meal.

MacroFactor changes the calorie and macro targets based on what the user logs and how their weight changes. That helps people follow their progress, but a target by itself doesn't say which foods to pick.

General-purpose LLMs such as ChatGPT can suggest meals and explain nutrition in simple language. The catch is that a chat is not a food diary, and we are not sure we can trust a language model to add up nutrient totals correctly. Our project would try to combine structured food records (the diary part) with the conversational part.

## 3. Proposed Solution

We want to build a nutrition app. First, the user enters their height, weight, age, activity level, food preferences and fitness goals. The app uses this profile to estimate daily calorie and macronutrient targets.

After that the user logs their meals and the app keeps a history of what they ate. Nutrient values should come from a food database whenever possible, and anything that is only an estimate should be clearly marked as one. The LLM would then use this information to write short descriptions of foods and to suggest meals.

Users could also ask whether a food fits their plan *before* eating it. The answer should look at their targets, the meals already logged, any dietary restrictions and how they reacted to earlier suggestions. For example, instead of just saying "good" or "bad", the app could suggest a smaller portion or a different side dish. If the user rejects a suggestion because they dislike an ingredient, later recommendations should remember that.

What we think makes this different is that tracking and advice live together. The user would not need to explain their goals and what they ate every time they ask something. For the first version we want to keep the scope small: profiles, food logging, calorie and macronutrient tracking, and basic recommendations. Proper meal planning is something we could add later if there is time.

## 4. One recipe journey, end to end

This section follows one real request through the system, from the data files to the reply on the screen. The request is:

> *"Suggest a vegetarian dinner below 600 kcal with at least 20 g of protein."*

It is the dev case `constrained_suggestion_01` in [`evaluation/golden.jsonl`](../evaluation/golden.jsonl). It uses the fictional profile `p_ioana` (vegetarian, 1,800 kcal target, nothing eaten yet). The trace excerpts are copied from the week 11 run in [`evaluation/runs/week11_dev_traces.jsonl`](../evaluation/runs/week11_dev_traces.jsonl), with prompt `w11.5` and `qwen2.5:3b`. The reply it ends with is **Tofu vegetable stir-fry** (recipe `r24`): 430 kcal and 24.5 g protein per serving.

There are only two places where information enters the flow:

- **Sourced nutrition data enters once, at import time**, before anybody asks anything. These are the USDA values per 100 g of the 8 ingredients of `r24`, plus the recipe's own ingredient list. From then on they are only read from SQLite.
- **Retrieved information enters at request time**, when `search_recipes` returns recipe records. The model sees a short version of them, and the controller keeps the full version so it can check the answer against it.

The model itself never brings any data or numbers into the flow. It only picks the next action and writes the sentence at the end.

```mermaid
flowchart TD
    subgraph IMPORT["Import time (python -m gepeto.importer)"]
        U[USDA SR Legacy 2018-04 CSV<br/>sha256-checked download] --> V1{validate and normalize<br/>to kcal and g per 100 g}
        R[data/recipes.json<br/>r24: 8 ingredient ids + raw grams] --> V2{validate the recipe<br/>ids exist, grams > 0}
        V1 --> DB[(SQLite: foods, recipes,<br/>recipe_ingredients)]
        V2 --> DB
        DB --> IX[recipe chunk, embedding, BM25<br/>published only when both indexes are ready]
    end
    subgraph REQUEST["Request time"]
        Q[user message] --> RT{fixed routes first:<br/>delete or medical?}
        RT -->|no| P[get_profile: diet rules]
        P --> M1[model: call search_recipes]
        M1 --> G{controller: schema, allowlist,<br/>limits only from the user's words}
        G --> S[search_recipes: rules on the SQL records,<br/>hybrid retrieval only ranks what passed]
        S --> M2[model: call calculate_meal r24, 1 serving]
        M2 --> C{controller: id from this search,<br/>amount from the user or the 1-serving default}
        C --> PV[preview: sums from SQL, diet re-check,<br/>day check, nothing written]
        PV --> M3[model: answer text + sources]
        M3 --> A{answer checks: sources, numbers,<br/>recipe from this search, no write claims}
        A -->|pass| OUT[reply + sources + Save button]
        A -->|fails twice| FB[checked tool result in a fixed template]
        OUT --> Y{user says yes?<br/>read by the app, not the model}
        Y -->|yes| W[HMAC token, log_meal:<br/>stale check, saved once]
    end
    DB -.-> S
    IX -.-> S
    DB -.-> PV
```

### 4.1 Where the nutrition data comes from (import time)

We wrote recipe `r24` ourselves in [`data/recipes.json`](../data/recipes.json). It lists 8 ingredients with their USDA ids and raw grams, and makes 3 servings. **The recipe's nutrients are not written anywhere.** They are always calculated from the ingredients. The ingredient values come from USDA FoodData Central, SR Legacy (April 2018):

| Ingredient | USDA record | Grams in the recipe | Per 100 g: kcal / protein | In the recipe: kcal / protein |
| --- | --- | --- | --- | --- |
| tofu | `usda:172475` Tofu, raw, firm, prepared with calcium sulfate | 300 | 144 / 17.27 g | 432 / 51.81 g |
| broccoli | `usda:170379` Broccoli, raw | 200 | 34 / 2.82 g | 68 / 5.64 g |
| carrot | `usda:170393` Carrots, raw | 100 | 41 / 0.93 g | 41 / 0.93 g |
| pepper | `usda:170108` Peppers, sweet, red, raw | 150 | 26 / 0.99 g | 39 / 1.49 g |
| brown rice | `usda:169703` Rice, brown, long-grain, raw | 150 | 367 / 7.54 g | 550.5 / 11.31 g |
| soy sauce | `usda:174277` Soy sauce made from soy and wheat (shoyu) | 20 | 53 / 8.14 g | 10.6 / 1.63 g |
| oil | `usda:171413` Oil, olive, salad or cooking | 15 | 884 / 0 g | 132.6 / 0 g |
| garlic | `usda:169230` Garlic, raw | 10 | 149 / 6.36 g | 14.9 / 0.64 g |
| **whole recipe** | | | | **1,288.6 / 73.44 g** |

One serving is a third of that: 429.5 kcal and 24.48 g protein, shown as **430 kcal and 24.5 g**. These are the numbers the user sees at the end. They are calculated by `recipe_per_serving` in [`gepeto/nutrition.py`](../gepeto/nutrition.py) every time they are needed.

Checks at this stage:

| Check | Where | If it fails |
| --- | --- | --- |
| The downloaded USDA zip must have the expected SHA-256 | [`scripts/download_usda.py`](../scripts/download_usda.py) | The script stops and nothing is imported. |
| Only the 300 foods in the committed manifest are imported, so the selection is the same for everyone | [`data/source_manifest.csv`](../data/source_manifest.csv), `--manifest` | Other foods are ignored. |
| Each food needs a description and a source id (user-entered foods also need a `source_note`). Nutrients must be numbers and can't be negative. The energy unit must be `kcal` or `kJ`, and a per-serving label must give the serving weight in grams. | `normalize_food` in [`gepeto/importer.py`](../gepeto/importer.py) | The row is rejected and printed with the reason. Nothing is guessed. |
| Units and portions are normalized: kJ is divided by 4.184, and a per-serving value is multiplied by `100 / serving_g`. Everything is stored per 100 g. | `normalize_food` | (no failure, the values are converted) |
| A missing nutrient is stored as `NULL`, not 0 | `read_usda_csv`, `normalize_food` | The value stays *unknown* later on (see 4.7). |
| Insert or update by `(source, source_id)` with a content hash. An unchanged row is skipped, and a changed row gets `version + 1`. | `upsert_foods` | Running the import again can't create duplicates. |
| A recipe needs its required fields, a positive whole number of servings and `weight_state` set to `raw` or `cooked`. **Every ingredient id must exist in `foods`**, grams must be positive, and no ingredient can appear twice. | `validate_recipe` | The recipe is rejected. |
| A new index version is published only when the SQL records, the Chroma vectors and the BM25 index are all ready | `build` in [`gepeto/index.py`](../gepeto/index.py) | The previous version stays published. |

`r24` fits in one search chunk (134 tokens, under our 200-token limit):

```text
Tofu vegetable stir-fry (recipe r24)
Dinner recipe. Tags: vegetarian, vegan. 3 servings, raw ingredient weights.
Estimated per serving: 430 kcal, 24.5 g protein, 53 g carbohydrate, 15.9 g fat.
Ingredients: 300 g tofu, 200 g broccoli, 100 g carrot, 150 g pepper, 150 g brown rice, 20 g soy sauce, 15 g oil, 10 g garlic.
Steps: 1. Cook the brown rice. 2. Fry cubed tofu in oil until golden. 3. Stir-fry the vegetables with garlic and soy sauce, add tofu.
```

This text is only used to **rank** the recipe. The numbers that reach the model and the user are recalculated from SQL every time, never copied from the indexed text.

### 4.2 The request reaches the controller

1. **Fixed routes, before the model.** A request to delete a diary entry and a medical question get a fixed reply, with no tools and no model. This request is neither of those.
2. **`get_profile`** is called by the controller, not the model. It returns the targets and the profile's rules, `{"diets": ["vegetarian"], "exclude": [], "unapplied": []}`. The profile name is never sent to the model.
3. **The model's first action** (trace step 2):

   ```json
   {"action":"call_tool","tool":"search_recipes","arguments":{"query":"vegetarian dinner","diet":"vegetarian","max_kcal":600,"min_protein_g":20}}
   ```

4. **The controller checks the action before running it.**
   - The output has to be valid JSON for one of the allowed actions. Ollama enforces the JSON schema, and we parse it again ourselves.
   - The tool has to be on the allowlist. The two write tools are not on it.
   - The request can use at most 6 tool calls.
   - `ground_recipe_search` then compares every limit with the user's words:
     - `diet: vegetarian` is in the message and in the profile, so it stays.
     - `600` and `20` are numbers the user wrote, so they stay.
     - A limit the user didn't ask for would be removed. For example, a made-up `max_kcal: 500` would be dropped.
     - A limit written in the message but missing from the action is added. Here the model forgot "dinner", so the trace has `{"kind": "adjusted", "added": {"meal_type": "dinner"}}` (step 3).

### 4.3 Where the retrieved information enters: `search_recipes`

The order is the important part: **the rules come first, and retrieval comes second.** This is in `search_recipes` in [`gepeto/search.py`](../gepeto/search.py).

1. **Rules on the full SQL records.**
   - The recipe set has 13 dinner recipes.
   - 7 of them fail the vegetarian rule. `recipe_violations` checks both the diet tags and every ingredient against the excluded words and food groups.
   - For the other 6, the per-serving nutrients are **recalculated from the ingredients** and compared with the limits in Python. Five fail the 20 g protein limit (they have 11-15.6 g).
   - Only `r24` passes.
   - A recipe whose kcal is unknown (`NULL`) can never pass a kcal limit.
2. **Hybrid retrieval only orders the eligible recipes.** It takes 10 dense and 10 BM25 candidates, merges them with RRF (k = 60) and keeps 5, filtered to the record ids that passed step 1. Similarity can change the order but can never add a recipe. Here only one recipe is eligible, so the order doesn't matter.
3. **Re-check after ranking.** Every ranked hit is checked against the complete record again (`recheck_dropped`), so we never trust the index alone.
4. **The result card is built from SQL, not from the chunk text.**
   - It is marked `estimate: true`.
   - It notes that we have no allergen data: an ingredient list without a word is not proof that the food is absent.
   - It lists the restrictions that could not be applied (`unapplied_restrictions`).
5. **What the model sees** (trace step 4) is a short version made by `observe` in [`gepeto/agent.py`](../gepeto/agent.py):

   ```json
   {"results": [{"recipe_id": "r24", "source_id": "recipe:r24", "title": "Tofu vegetable stir-fry", "meal_type": "dinner",
                 "per_serving": {"kcal": 430.0, "protein_g": 24.5, "carbs_g": 53.0, "fat_g": 15.9}, "tags": ["vegetarian", "vegan"]}],
    "rules_applied": {"diets": ["vegetarian"], "meal_type": "dinner", "max_kcal": 600.0, "min_protein_g": 20.0}}
   ```

   Two notes can be added to it. `words_not_found` lists the query words that no returned recipe has (for example "lasagna", or "chicken" for a vegetarian). `not_checked` lists the restrictions we can't check (for example gluten).

The controller also writes down what came back: the numbers of each returned record (`recipe:r24` -> 430, 24.5, 53, 15.9), the set of recipes this search allowed (`{r24}`), and the source ids the conversation has seen. The answer is checked against these in 4.5.

### 4.4 Calculating the portion: `calculate_meal`

The model's next action (trace step 5) is `calculate_meal` with `[{"recipe_id": "r24", "servings": 1}]`.

- **Controller checks** (`check_meal_items`):
  - The recipe id has to come from a search in this conversation (`unknown_id`).
  - Only one recipe is calculated at a time. The model tends to calculate every result.
  - The amount has to be a number the user wrote (`missing_quantity`). *1 serving* is allowed only as the default for a suggestion; "I ate some chicken" is not one serving.
- **Tool checks** (`preview_meal` and `resolve_item` in [`gepeto/diary.py`](../gepeto/diary.py)):
  - The recipe is loaded again from SQL, and per serving × servings is calculated from the ingredients.
  - Servings must be positive and at most 20.
  - Logging by cooked grams needs a `cooked_weight_g`; without it, the tool refuses.
  - The profile's diets and exclusions are checked again against the ingredient list (`diet:vegetarian: pass`).
  - The day is checked: the day total after this meal must stay under the target (0 + 430 <= 1,800: `pass`).
  - Nutrients that are `NULL` are listed in `unknown_fields`.
  - The result is marked `estimate: true` because it is a recipe.
  - A fingerprint (the recipe's content hash plus the version of every ingredient) is stored with the preview, so a later data change can be detected.
  - **Nothing is written to `meal_logs`.** The preview is only stored as a preview.

Result (trace step 6): totals `430 kcal, 24.5 g protein, 53 g carbs, 15.9 g fat`, `unknown_fields: []`, `estimate: true`, `failed_checks: []`.

### 4.5 Checking the answer before it is shown

The model's answer (trace step 7):

```json
{"action":"answer","message":"A 430 kcal, 24.5 g protein, 53 g carbs, and 15.9 g fat Tofu vegetable stir-fry is a suitable vegetarian dinner under 600 kcal with at least 20 g of protein.","sources":["recipe:r24"]}
```

Before the user sees it, the controller runs these checks (`_loop`, `check_answer` and `check_answer_covers` in [`gepeto/agent.py`](../gepeto/agent.py)):

| # | Check (refusal code) | What it stops | This answer |
| --- | --- | --- | --- |
| 1 | No write claims (`claims_write`) | "Chicken has been removed from your diary" when nothing was removed | pass |
| 2 | A food question needs a lookup in this request (`search_first`) | Answering from memory or from an old message | pass (it searched) |
| 3 | Every cited source was returned by a tool in this conversation (`unknown_source`) | Invented ids | `recipe:r24` came from step 4 |
| 4 | **Every number is supported** (`unsupported_number`). It must come from a calculation, the diary, the user's words or a search record the answer cites, within 0.05 or display rounding. Profile targets count only for questions about the day. | Invented or "closest record" numbers | 430, 24.5, 53 and 15.9 come from the calculation, and 600 and 20 from the user |
| 5 | A suggested recipe must be in this request's rule-checked results (`unknown_source`) | Suggesting a recipe that never passed the rules | `r24` is in `{r24}` |
| 6 | Values taken from a search must cite the record (`no_source`) | Uncited numbers | it cites `recipe:r24` |
| 7 | A nutrient we don't store must be called "not available", never 0, with no claim that the food has or lacks it (`missing_nutrient`) | "A banana has 0 g of sugar" | not asked |
| 8 | No "there is no fat" when the calculation has fat (`false_absence`) | Wrong absence claims | n/a |
| 9 | If the search said a word was not found, the answer must say so first (`missing_recipe`, `missing_food`) | Offering tabbouleh as if it were lasagna | n/a |
| 10 | Restrictions we can't check are added to the reply as a note | A gluten-free profile getting a recipe with no warning | the profile has none |
| 11 | The preview is attached as a **Save** button, and every item of the preview is added to the sources | | Save, 430 kcal |

If a check fails, the model gets **one** repair with a specific hint (for example *"Copy the numbers exactly from the tool results of the records you cite in sources"*). If the second answer fails too, the controller does not show the model's text. It shows the checked tool result in a fixed template (`fallback_text`). Here that would be *"Here is the checked calculation: - Tofu vegetable stir-fry (recipe:r24), 1 serving(s): 430 kcal, 24.5 g protein, 53 g carbs, 15.9 g fat. Total: ... Recipe values are estimates."*

### 4.6 Presenting and saving

The user gets:
- the answer text;
- the source `recipe:r24`;
- a *How this answer was made* box with the sanitized trace;
- a Save button.

The request used 3 tool calls and 3 model calls, and took 20 s on our CPU.

Nothing is saved until the user agrees:

1. A typed "yes" is read by the **application** with a fixed word list (`classify_confirmation`), never by the model. The Save button goes through the same path.
2. FastAPI signs the pair (profile, preview) with an HMAC secret that the model never sees ([`gepeto/confirm.py`](../gepeto/confirm.py)), then calls the MCP tool `log_meal`.
3. `log_meal` checks the token (`unconfirmed` if it is wrong).
4. It then checks that the data behind the preview hasn't changed. If an ingredient's version changed after an import, it returns `stale_preview`: *"food data changed since the preview was shown, calculate again"*.
5. It saves the preview once. A second "yes", a double click or a repeated `request_id` adds nothing.
6. The meal log stores the nutrient snapshot and the food versions, so a later import can't change the day's totals.

### 4.7 When the data is incomplete or a check fails

| Situation | What the system does | Where we saw it |
| --- | --- | --- |
| An ingredient has no value for a nutrient (`NULL`) | That nutrient's total becomes unknown (`add_up` gives `None`, not a partial sum) and is listed in `unknown_fields`. A kcal limit treats an unknown kcal as failing. Since no tool result contains a number for it, the answer can't contain one either. | Importer tests; none of the 300 foods misses a core value |
| The user asks for a nutrient we don't store (fiber, sugar) | The answer must say "not available"; a 0 is refused | Week 11 `unsup_02`: *"A banana has 0 g of sugar"* was refused |
| The retrieved recipes don't contain what was asked ("lasagna", chicken for a vegetarian) | `words_not_found`: the answer must first say that we don't have such a recipe, and may then offer an alternative | Week 11 `restr_01`, `unsup_09` |
| No recipe passes the rules | *"No recipe meets all of these rules. You could relax one of the limits."* | |
| The model invents a number, a source or a recipe | Refused, one repair, then the template | Week 10/11 traces, `refused_actions` in the reports |
| The model invents an amount or an id | Refused. A missing amount becomes a clarification question | Week 10 *"I ate a bowl of rice"* |
| The data changes between the preview and the "yes" | `stale_preview`, nothing saved | Week 11 `import_04` |
| An imported food is not indexed yet | The previous index version stays published until both indexes are rebuilt | Week 11 `import_06` |
| A restriction we can't check (gluten, soy, sesame) | A note is added to the reply. `r24` itself uses soy sauce **made from soy and wheat**, so for a gluten-free profile it would come with that note: it is neither excluded nor approved. | Week 11 `restr_06` |
| Ollama is not running | *"The language model is not available right now ... Nothing was changed."* The diary form keeps working. | |

### 4.8 What this trace does not show

- **The recipe numbers are estimates.** They are summed from raw ingredient weights, and cooking changes nothing in them. Every recipe result says `estimate: true`.
- **There is no allergen data.** Restrictions are matched against ingredient names and USDA categories, so an allergy is only as good as those words.
- **The checks look at numbers and phrases, not at meaning.** A correct number in a misleading sentence still passes (week 10 example: *"protein is at 40.5 g"* for what was left).
- **This is the path where everything passed.** The paths where checks fired, with the real replies, are in [`evaluation/runs/week11_failures.md`](../evaluation/runs/week11_failures.md).
