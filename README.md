# Storm Claims Router

After a hurricane, an insurer can face thousands of property claims at once. Each needs to reach the right team quickly, and families in homes that are no longer safe need to be seen first.

This project routes hurricane claims into four handler queues using an LLM guided by a written routing prompt. It compares each decision with the queue a human handler chose, and includes a review page where a handler can open any claim and see where the router disagreed.

![Review page showing a claim where the router and the handler chose different queues](docs/review-page.jpg)

## The queues

| Queue | When a claim goes here |
|---|---|
| Urgent Unlivable | The damage is so serious, or the home so unsafe, that the family has to move out |
| Major Structural | The roof structure, walls, foundation or floor framing is damaged, but the home is not shown to be unsafe |
| Routine Repair | The home is livable and sound, but something needs a proper repair, such as a contained leak |
| Minor Cosmetic | Only outside or surface items are damaged, and no water got in |

## Routing rules

The full prompt is in [`prompts/storm_claims_routing_prompt.md`](prompts/storm_claims_routing_prompt.md). Its main rules:

1. **Photo notes beat the claim form.** Policyholders often understate damage ("just a few shingles") or overstate it ("the house is destroyed"). The field inspector's photo notes decide.
2. **Unlivable means the family has to move out.** If the photo notes say the home is unsafe or not habitable, the claim is Urgent Unlivable, even when the damage is also structural.
3. **Thin evidence goes to Urgent Unlivable.** Empty or unclear photo notes are treated as urgent, because an unsafe home must not wait in a slower queue.
4. **One queue only.** If a claim fits two queues, the more urgent one wins.

The model sees only six fields: claim ID, property type, damage type, occupancy status, the family's description and the photo notes. The handler's queue is the answer key. It is never sent to the model, and is joined in only after routing.

## Results

Routed with `meta/muse-ember-1.1:free` through OpenRouter, in a single run at temperature 0.

**200-claim set:** the router matched the handler on 171 of 200 claims (85.5%).

| Handler's queue | Router: Urgent | Router: Major | Router: Routine | Router: Minor |
|---|---|---|---|---|
| Urgent Unlivable (58) | **58** | 0 | 0 | 0 |
| Major Structural (44) | 17 | **25** | 2 | 0 |
| Routine Repair (62) | 0 | 6 | **53** | 3 |
| Minor Cosmetic (36) | 0 | 0 | 1 | **35** |

- **Every Urgent Unlivable claim was routed as urgent.** No unsafe home was sent to a slower queue.
- **8 of the 29 differences follow rule 2.** In each one, the photo notes say the home is unsafe, while the handler chose Major Structural. Counting those as correct, the router matched 179 of 200 (89.5%).
- **Most of the rest trace back to the prompt's wording.** The router read any open roof section as "open to the sky", and any wet subfloor as structural damage.

**20-claim held-out set:** these claims were kept back and never used while writing the prompt. The router matched the handler on 17 of 20. The most serious miss is LM-GC-0210: the router sent it to Routine Repair, but the handler chose Urgent Unlivable. The unit itself was dry, but the building had no power and the family was living in a hotel. The prompt does not yet treat a loss of building services as unlivable.

## How it works

```
data/hurricane_claims_200.csv ──► scripts/route_claims.py ──► results/router_vs_handler.csv
                                        │
                prompts/storm_claims_routing_prompt.md + OpenRouter model

data/hurricane_claims_holdout_20.csv ──► scripts/router_api.py ──► web/ (React review page)
```

- **`scripts/route_claims.py`** sends each claim to the model, checks that the answer uses the required two-line format, and saves it. Answers are cached by claim, model and prompt version, so a run that hits a rate limit resumes where it stopped.
- **`scripts/router_api.py`** is a small local API for the review page. It reuses the same routing code. The OpenRouter key stays on the server side and never reaches the browser.
- **`web/`** is the React review page. A handler can pick a claim and see the family's claim form, the photo notes, both queues side by side and the router's reason. Disagreements are flagged in the list and on the claim.
- **`scripts/build_claim_records.py`** is an earlier data-preparation step on a separate 181-claim workbook. It reads the workbook with [Docling](https://github.com/docling-project/docling) and writes one JSON record per claim. It also flags claims where the form and photo notes disagree, occupancy is unclear, or policy numbers and addresses repeat.

## Project layout

```
data/       synthetic claims: the 200-claim set, the 20-claim held-out set and the 181-claim workbook
prompts/    the routing prompt
scripts/    routing, the review page's API and the workbook data preparation
results/    router answers and the router-vs-handler comparison
records/    one JSON record per workbook claim, plus the flagged-claims list
web/        the React review page
```

## Running it

You need Python 3.12, Node.js and an [OpenRouter](https://openrouter.ai) API key.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Then add your key after `OPENROUTER_API_KEY=` in `.env`. Git ignores that file.

Route the 200 claims and write the comparison:

```bash
.venv/bin/python scripts/route_claims.py
```

Start the review page at http://localhost:5173. This also starts the local API.

```bash
cd web && npm install && npm run dev
```

OpenRouter limits how many free-model requests you can make each day. Both the script and the page save every answer, so you can stop and continue later without losing progress.

## About the data

All claims are synthetic, made up for this project. They do not describe real people, properties or policies.

The 181-claim workbook and the 200-claim CSV are separate datasets that reuse claim IDs. LM-GC-0013 in the workbook is a different claim from LM-GC-0013 in the CSV. The router and the review page use only the CSV files.

## Next steps

- **Tighten the prompt's boundaries.** Clarify open roofs and wet subfloors, and decide whether a building without power or water counts as unlivable.
- **Measure consistency.** Route each claim several times to see how often the model changes its answer.
- **Alert on families at risk.** Flag claims where the family reports staying in a home the photo notes call unsafe.
