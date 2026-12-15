"""Route every storm claim to a handler queue with an LLM, then compare.

Sends each claim to the model with prompts/storm_claims_routing_prompt.md as
the system prompt, then joins the router's answers with handler_queue.

The model sees only the six fields the prompt lists. handler_queue is the
answer key: it is never sent, and is joined in only after routing.

Responses are cached in results/router_responses.jsonl, keyed by claim, model
and prompt version, so a rerun only calls the model for claims still missing.
That lets a run that hits a rate limit pick up where it stopped.

Needs OPENROUTER_API_KEY, set in the environment or in a .env file at the
project root. .env is git-ignored.

Usage:
  .venv/bin/python scripts/route_claims.py              # route all claims
  .venv/bin/python scripts/route_claims.py --limit 3    # try a few first
"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLAIMS_CSV = ROOT / "data" / "hurricane_claims_200.csv"
PROMPT_FILE = ROOT / "prompts" / "storm_claims_routing_prompt.md"
RESULTS_DIR = ROOT / "results"
CACHE_FILE = RESULTS_DIR / "router_responses.jsonl"
OUTPUT_CSV = RESULTS_DIR / "router_vs_handler.csv"

MODEL = "meta/muse-ember-1.1:free"
API_URL = "https://openrouter.ai/api/v1/chat/completions"
EXPECTED_COUNT = 200

# The only fields the model sees, in the order the prompt lists them.
INPUT_FIELDS = [
    "claim_id",
    "property_type",
    "form_damage_type",
    "form_occupancy_status",
    "form_damage_description",
    "field_photo_notes",
]
QUEUES = ["Urgent Unlivable", "Major Structural", "Routine Repair", "Minor Cosmetic"]

SECONDS_BETWEEN_CALLS = 3.5  # free models allow about 20 requests a minute
MAX_ATTEMPTS = 3  # per claim, covering network errors and malformed answers
ANSWER = re.compile(
    r"^\s*Queue:\s*(?P<queue>.+?)\s*\n\s*Reason:\s*(?P<reason>.+?)\s*$", re.DOTALL
)


class RateLimited(Exception):
    pass


def load_api_key():
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    env_file = ROOT / ".env"
    if not key and env_file.exists():
        for line in env_file.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip().removeprefix("export ").strip() == "OPENROUTER_API_KEY":
                key = value.strip().strip("'\"")
    if not key:
        sys.exit("OPENROUTER_API_KEY is not set. Add it to your environment or to .env.")
    return key


def load_claims():
    with CLAIMS_CSV.open(newline="", encoding="utf-8-sig") as f:
        claims = list(csv.DictReader(f))
    ids = [c["claim_id"] for c in claims]
    if len(claims) != EXPECTED_COUNT or len(set(ids)) != len(ids):
        sys.exit(f"Expected {EXPECTED_COUNT} unique claims, found {len(set(ids))} of {len(ids)}.")
    return claims


def build_input(claim):
    """Return the text the model sees, built only from INPUT_FIELDS."""
    text = "\n".join(f"{field}: {claim[field].strip()}" for field in INPUT_FIELDS)
    leaked = [q for q in QUEUES if q.lower() in text.lower()]
    if "handler_queue" in text or leaked:
        raise ValueError(f"{claim['claim_id']}: answer key would leak into the input ({leaked}).")
    return text


def call_model(api_key, system_prompt, claim_text):
    body = json.dumps(
        {
            "model": MODEL,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": claim_text},
            ],
        }
    ).encode()
    request = urllib.request.Request(
        API_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-Title": "storm-claims-router",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:300]
        if error.code == 429:
            raise RateLimited(detail) from error
        raise RuntimeError(f"HTTP {error.code}: {detail}") from error
    if "error" in data:
        raise RuntimeError(f"API error: {json.dumps(data['error'])[:300]}")
    content = (data["choices"][0]["message"].get("content") or "").strip()
    if not content:
        raise RuntimeError("Empty answer from the model.")
    return content


def parse_answer(raw):
    """Return (queue, reason), or None if the answer breaks the format."""
    text = re.sub(r"^```\w*\s*|\s*```$", "", raw.strip())
    match = ANSWER.match(text)
    if not match or "\n" in match["reason"]:
        return None
    queue = match["queue"].strip().strip("`*")
    return (queue, match["reason"].strip()) if queue in QUEUES else None


def load_cache(prompt_version):
    cache = {}
    if CACHE_FILE.exists():
        for line in CACHE_FILE.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            if entry["model"] == MODEL and entry["prompt_version"] == prompt_version:
                cache[entry["claim_id"]] = entry
    return cache


def route(claims, api_key, system_prompt, prompt_version, limit):
    cache = load_cache(prompt_version)
    todo = [c for c in claims if c["claim_id"] not in cache][:limit]
    print(f"{len(cache)} claims already routed; routing {len(todo)} now with {MODEL}.")

    RESULTS_DIR.mkdir(exist_ok=True)
    with CACHE_FILE.open("a", encoding="utf-8") as out:
        for n, claim in enumerate(todo, 1):
            claim_id = claim["claim_id"]
            raw, parsed, error = "", None, ""
            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    raw = call_model(api_key, system_prompt, build_input(claim))
                    parsed = parse_answer(raw)
                    error = "" if parsed else "Answer did not match the required format."
                except RateLimited as limited:
                    print(f"\nRate limited by OpenRouter at {claim_id}: {limited}")
                    print("Progress is saved. Run the script again later to continue.")
                    return
                except (RuntimeError, urllib.error.URLError, TimeoutError) as failure:
                    error = str(failure)
                time.sleep(SECONDS_BETWEEN_CALLS)
                if parsed:
                    break
            if not parsed:
                # Leave it out of the cache so the next run retries it.
                print(f"  {claim_id}: failed after {MAX_ATTEMPTS} attempts: {error}")
                continue
            entry = {
                "claim_id": claim_id,
                "model": MODEL,
                "prompt_version": prompt_version,
                "routers_queue": parsed[0],
                "reason": parsed[1],
                "raw_answer": raw,
                "routed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            out.write(json.dumps(entry, ensure_ascii=False) + "\n")
            out.flush()
            print(f"  [{n}/{len(todo)}] {claim_id}: {parsed[0]}")


def write_comparison(claims, prompt_version):
    """Join the router's answers with handler_queue, one row per claim."""
    cache = load_cache(prompt_version)
    rows = []
    for claim in claims:
        answer = cache.get(claim["claim_id"], {})
        routers_queue = answer.get("routers_queue", "")
        rows.append(
            {
                "claim_id": claim["claim_id"],
                "routers_queue": routers_queue,
                "reason": answer.get("reason", ""),
                "handler_queue": claim["handler_queue"],
                "match": "" if not routers_queue else routers_queue == claim["handler_queue"],
            }
        )
    with OUTPUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    routed = [r for r in rows if r["routers_queue"]]
    matched = sum(r["match"] is True for r in routed)
    print(f"\nWrote {len(rows)} rows to {OUTPUT_CSV.relative_to(ROOT)}")
    print(f"Routed {len(routed)} of {len(rows)} claims.", end=" ")
    if routed:
        print(f"Router matched handler_queue on {matched} of {len(routed)} ({matched / len(routed):.1%}).")
    else:
        print()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, help="route at most this many new claims")
    args = parser.parse_args()

    system_prompt = PROMPT_FILE.read_text(encoding="utf-8")
    prompt_version = hashlib.sha256(system_prompt.encode()).hexdigest()[:12]
    claims = load_claims()
    try:
        for claim in claims:
            build_input(claim)  # check every input for leaks before any call
    except ValueError as leak:
        sys.exit(str(leak))

    route(claims, load_api_key(), system_prompt, prompt_version, args.limit)
    write_comparison(claims, prompt_version)


if __name__ == "__main__":
    main()
