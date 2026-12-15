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
5. **No basic services means unlivable.** A home or building with no power, no running water, or no working pumps or sewer is Urgent Unlivable, even if the home itself is dry. This rule was added after the held-out check, described below.

The model sees only six fields: claim ID, property type, damage type, occupancy status, the family's description and the photo notes. The handler's queue is the answer key. It is never sent to the model, and is joined in only after routing.

## Results

Routed with `meta/muse-ember-1.1:free` through OpenRouter, in a single run at temperature 0.

### 200-claim set

These results come from the prompt before rule 5 was added. The router matched the handler on 171 of 200 claims (85.5%).

| Handler's queue | Router: Urgent | Router: Major | Router: Routine | Router: Minor |
|---|---|---|---|---|
| Urgent Unlivable (58) | **58** | 0 | 0 | 0 |
| Major Structural (44) | 17 | **25** | 2 | 0 |
| Routine Repair (62) | 0 | 6 | **53** | 3 |
| Minor Cosmetic (36) | 0 | 0 | 1 | **35** |

- **Every Urgent Unlivable claim was routed as urgent.** No unsafe home was sent to a slower queue.
- **8 of the 29 differences follow rule 2.** In each one, the photo notes say the home is unsafe, while the handler chose Major Structural. Counting those as correct, the router matched 179 of 200 (89.5%).
- **Most of the rest trace back to the prompt's wording.** The router read any open roof section as "open to the sky", and any wet subfloor as structural damage.

### 20-claim held-out set

These claims were kept back and not used while writing the prompt. With the original prompt, the router matched the handler on 17 of 20.

The most serious miss was LM-GC-0210. The router sent it to Routine Repair, but the handler chose Urgent Unlivable. The unit itself was dry, but the building had no power and its water pumps were out, and the family was living in a hotel. Rule 5 was added to cover this case.

With rule 5, the router matches 18 of 20. LM-GC-0210 now goes to Urgent Unlivable, and no other claim changed queue. This second score is no longer a clean held-out result, because LM-GC-0210 shaped the new rule. The two remaining differences are judgment calls between neighbouring queues: stripped siding on a dry home (LM-GC-0202) and a destroyed detached garage (LM-GC-0212).

### Calm form, wrecked home

In three held-out claims, the family's form describes minor damage, but the photo notes show a home that cannot be lived in. All three families say they are still staying in the home.

| Claim | Family's form says | Photo notes show | Router's queue |
|---|---|---|---|
| LM-GC-0201 | "A few shingles blew off the back slope" | Rear two thirds of the roof decking gone, sky visible from both back bedrooms | Urgent Unlivable |
| LM-GC-0205 | "Some skirting came loose and a window screen tore" | Home shifted about 30 inches off its piers, tagged unsafe to enter | Urgent Unlivable |
| LM-GC-0208 | "Wind took part of the porch roof and some shingles" | No habitable roof over the east half, ceilings collapsed, water inside | Urgent Unlivable |

The router followed the photo notes in all three. The review page marks these families as **At risk**, so a handler can see them first.

### Testing the lost-services rule

To check rule 5 without reusing the held-out set, six new synthetic claims were written for it, in [`data/prompt_tests/lost_services_claims.csv`](data/prompt_tests/lost_services_claims.csv). Four describe homes that have lost power or water. Two are controls where services have been restored, and should stay in Routine Repair. The expected queues were set by hand from the routing rules.

| Claim | Situation | Expected | Before rule 5 | After rule 5 |
|---|---|---|---|---|
| TEST-LS-01 | Condo building with no power or water | Urgent Unlivable | Urgent Unlivable | Urgent Unlivable |
| TEST-LS-02 | Failed well pump, septic backing up | Urgent Unlivable | Urgent Unlivable | Urgent Unlivable |
| TEST-LS-03 | No power to the home | Urgent Unlivable | Routine Repair | Urgent Unlivable |
| TEST-LS-04 | Water line sheared, no water service | Urgent Unlivable | Routine Repair | Urgent Unlivable |
| TEST-LS-05 | Control: power and water restored | Routine Repair | Routine Repair | Routine Repair |
| TEST-LS-06 | Control: building services back on | Routine Repair | Routine Repair | Routine Repair |

The original prompt got 4 of 6 as expected, and the prompt with rule 5 got all 6. Six claims show that the rule works as written, but they are too few to measure accuracy.

## How it works

```
data/hurricane_claims_200.csv ──► scripts/route_claims.py ──► results/router_vs_handler.csv
                                        │
                prompts/storm_claims_routing_prompt.md + OpenRouter model

data/hurricane_claims_holdout_20.csv ──► scripts/router_api.py ──► web/ (React review page)

data/prompt_tests/*.csv ──► scripts/compare_prompts.py ──► results/prompt_check_*.csv
```

- **`scripts/route_claims.py`** sends each claim to the model, checks that the answer uses the required two-line format, and saves it. Answers are cached by claim, model and prompt version, so a run that hits a rate limit resumes where it stopped.
- **`scripts/router_api.py`** is a small local API for the review page. It reuses the same routing code. The OpenRouter key stays on the server side and never reaches the browser.
- **`web/`** is the React review page. A handler can pick a claim and see the family's claim form, the photo notes, both queues side by side and the router's reason. Disagreements are flagged in the list and on the claim. Families who say they are staying in a home that the photo notes call unsafe, or that the router sends to Urgent Unlivable, are marked **At risk** and have their own filter.
- **`scripts/compare_prompts.py`** routes the same claims with two versions of the prompt and writes a before-and-after comparison. It is for testing a prompt change on new claims, so the held-out set stays a fair test.
- **`scripts/build_claim_records.py`** is an earlier data-preparation step on a separate 181-claim workbook. It reads the workbook with [Docling](https://github.com/docling-project/docling) and writes one JSON record per claim. It also flags claims where the form and photo notes disagree, occupancy is unclear, or policy numbers and addresses repeat.

## Project layout

```
data/       synthetic claims: the 200-claim set, the 20-claim held-out set and the 181-claim workbook
            prompt_tests/ holds the claims written to test prompt changes
prompts/    the routing prompt
scripts/    routing, prompt comparison, the review page's API and the workbook data preparation
results/    router answers, the router-vs-handler comparison and prompt checks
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

Route the 200 claims and write the comparison. Answers are saved per prompt version, so after a prompt change this routes every claim again.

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

- **Rerun the 200-claim set with rule 5.** Check that the new rule does not move claims into Urgent Unlivable that belong elsewhere.
- **Tighten the prompt's boundaries.** Clarify when an open roof section counts as open to the sky, and when a wet subfloor counts as structural damage.
- **Measure consistency.** Route each claim several times to see how often the model changes its answer.
- **Build a fresh held-out set.** The current one helped shape rule 5, so a new set is needed for a clean score.
