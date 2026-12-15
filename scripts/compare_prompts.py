"""Route the same claims with two versions of the prompt and compare them.

Use it to check a prompt change on claims written for that change, so the
held-out set stays a fair test.

The claims CSV needs the six fields the model sees, plus expected_queue. The
model never sees expected_queue.

Answers are cached in results/prompt_check_responses.jsonl, keyed by claim,
model and prompt version.

Usage:
  .venv/bin/python scripts/compare_prompts.py \\
      --claims data/prompt_tests/lost_services_claims.csv \\
      --before old_prompt.md --after prompts/storm_claims_routing_prompt.md \\
      --out results/prompt_check_lost_services.csv
"""

import argparse
import csv
import hashlib
import json
import sys
import time
import urllib.error
from pathlib import Path

from route_claims import (
    MAX_ATTEMPTS,
    MODEL,
    SECONDS_BETWEEN_CALLS,
    RateLimited,
    build_input,
    call_model,
    load_api_key,
    parse_answer,
)

ROOT = Path(__file__).resolve().parent.parent
CACHE_FILE = ROOT / "results" / "prompt_check_responses.jsonl"


def load_cache():
    cache = {}
    if CACHE_FILE.exists():
        for line in CACHE_FILE.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            cache[(entry["claim_id"], entry["model"], entry["prompt_version"])] = entry
    return cache


def ask(api_key, prompt, version, claim, cache):
    key = (claim["claim_id"], MODEL, version)
    if key in cache:
        return cache[key]
    error = ""
    for _ in range(MAX_ATTEMPTS):
        try:
            raw = call_model(api_key, prompt, build_input(claim))
            parsed = parse_answer(raw)
            error = "" if parsed else "Answer did not match the required format."
        except RateLimited:
            sys.exit("Rate limited by OpenRouter. Progress is saved; run again later.")
        except (RuntimeError, urllib.error.URLError, TimeoutError) as failure:
            parsed, error = None, str(failure)
        time.sleep(SECONDS_BETWEEN_CALLS)
        if parsed:
            entry = {
                "claim_id": claim["claim_id"],
                "model": MODEL,
                "prompt_version": version,
                "routers_queue": parsed[0],
                "reason": parsed[1],
            }
            CACHE_FILE.parent.mkdir(exist_ok=True)
            with CACHE_FILE.open("a", encoding="utf-8") as out:
                out.write(json.dumps(entry, ensure_ascii=False) + "\n")
            cache[key] = entry
            return entry
    sys.exit(f"{claim['claim_id']}: no valid answer after {MAX_ATTEMPTS} tries: {error}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--claims", type=Path, required=True)
    parser.add_argument("--before", type=Path, required=True, help="prompt file before the change")
    parser.add_argument("--after", type=Path, required=True, help="prompt file after the change")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    with args.claims.open(newline="", encoding="utf-8-sig") as f:
        claims = list(csv.DictReader(f))
    try:
        for claim in claims:
            build_input(claim)
    except ValueError as leak:
        sys.exit(str(leak))

    prompts = {}
    for label, path in (("before", args.before), ("after", args.after)):
        text = path.read_text(encoding="utf-8")
        prompts[label] = (text, hashlib.sha256(text.encode()).hexdigest()[:12])

    api_key, cache, rows = load_api_key(), load_cache(), []
    for claim in claims:
        row = {"claim_id": claim["claim_id"], "expected_queue": claim["expected_queue"]}
        for label, (text, version) in prompts.items():
            answer = ask(api_key, text, version, claim, cache)
            row[f"{label}_queue"] = answer["routers_queue"]
            row[f"{label}_reason"] = answer["reason"]
        rows.append(row)
        print(f"  {claim['claim_id']}: before {row['before_queue']}, after {row['after_queue']}")

    with args.out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    for label, (_, version) in prompts.items():
        right = sum(r[f"{label}_queue"] == r["expected_queue"] for r in rows)
        print(f"{label} ({version}): {right} of {len(rows)} as expected")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
