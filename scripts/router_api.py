"""Local API for the claims router web page.

Serves the held-out claims and routes each one with the same model, prompt and
input rules as scripts/route_claims.py.

The model sees only the six fields the prompt lists. handler_queue is sent to
the page for comparison, never to the model.

Each answer is saved in results/heldout_router_responses.jsonl, keyed by claim,
model and prompt version, so a claim is only sent to the model once.

Endpoints:
  GET  /api/claims                 all claims, with any saved router answer
  POST /api/claims/<claim_id>/route route one claim (or return its saved answer)

Usage: .venv/bin/python scripts/router_api.py   (listens on 127.0.0.1:8001)
The web page's dev server starts this for you.
"""

import csv
import hashlib
import json
import re
import threading
import time
import urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from route_claims import (
    INPUT_FIELDS,
    MAX_ATTEMPTS,
    MODEL,
    PROMPT_FILE,
    QUEUES,
    SECONDS_BETWEEN_CALLS,
    RateLimited,
    build_input,
    call_model,
    load_api_key,
    parse_answer,
)

ROOT = Path(__file__).resolve().parent.parent
CLAIMS_CSV = ROOT / "data" / "hurricane_claims_holdout_20.csv"
CACHE_FILE = ROOT / "results" / "heldout_router_responses.jsonl"
HOST, PORT = "127.0.0.1", 8001

# Fields the page shows. The model still only sees INPUT_FIELDS.
PAGE_FIELDS = [
    "claim_id",
    "property_address",
    "property_type",
    "date_filed",
    "form_damage_type",
    "form_occupancy_status",
    "form_damage_description",
    "estimated_loss",
    "inspection_date",
    "field_photo_notes",
    "handler_queue",
]

ROUTE_PATH = re.compile(r"^/api/claims/(?P<claim_id>[A-Za-z0-9-]+)/route$")


class Router:
    """Routes claims one at a time, so the free model's rate limit holds."""

    def __init__(self):
        self.system_prompt = PROMPT_FILE.read_text(encoding="utf-8")
        self.prompt_version = hashlib.sha256(self.system_prompt.encode()).hexdigest()[:12]
        self.api_key = load_api_key()
        self.claims = self._load_claims()
        self.answers = self._load_cache()
        self.lock = threading.Lock()
        self.last_call = 0.0

    def _load_claims(self):
        with CLAIMS_CSV.open(newline="", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        claims = {}
        for row in rows:
            missing = [k for k in PAGE_FIELDS if k not in row]
            if missing:
                raise SystemExit(f"{CLAIMS_CSV.name} is missing columns: {missing}")
            claims[row["claim_id"]] = {k: row[k].strip() for k in PAGE_FIELDS}
            build_input(row)  # stop now if the answer key would reach the model
        if len(claims) != len(rows):
            raise SystemExit(f"{CLAIMS_CSV.name} has repeated claim IDs.")
        return claims

    def _load_cache(self):
        answers = {}
        if CACHE_FILE.exists():
            for line in CACHE_FILE.read_text(encoding="utf-8").splitlines():
                entry = json.loads(line)
                if entry["model"] == MODEL and entry["prompt_version"] == self.prompt_version:
                    answers[entry["claim_id"]] = entry
        return answers

    def listing(self):
        return {
            "model": MODEL,
            "prompt_version": self.prompt_version,
            "queues": QUEUES,
            "claims": [self._with_answer(c) for c in self.claims.values()],
        }

    def _with_answer(self, claim):
        answer = self.answers.get(claim["claim_id"])
        router = (
            {k: answer[k] for k in ("routers_queue", "reason", "routed_at")} if answer else None
        )
        return {**claim, "router": router}

    def route(self, claim_id):
        """Return the claim with its router answer, calling the model if needed."""
        claim = self.claims[claim_id]
        with self.lock:
            if claim_id not in self.answers:
                self.answers[claim_id] = self._ask_model(claim)
        return self._with_answer(claim)

    def _ask_model(self, claim):
        claim_text = build_input(claim)
        raw, parsed, error = "", None, ""
        for _ in range(MAX_ATTEMPTS):
            wait = self.last_call + SECONDS_BETWEEN_CALLS - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                raw = call_model(self.api_key, self.system_prompt, claim_text)
                parsed = parse_answer(raw)
                error = "" if parsed else "The model's answer did not match the required format."
            except (RuntimeError, urllib.error.URLError, TimeoutError) as failure:
                error = str(failure)
            finally:
                self.last_call = time.monotonic()
            if parsed:
                break
        if not parsed:
            raise RuntimeError(f"Could not route {claim['claim_id']} after {MAX_ATTEMPTS} tries: {error}")

        entry = {
            "claim_id": claim["claim_id"],
            "model": MODEL,
            "prompt_version": self.prompt_version,
            "routers_queue": parsed[0],
            "reason": parsed[1],
            "raw_answer": raw,
            "routed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        CACHE_FILE.parent.mkdir(exist_ok=True)
        with CACHE_FILE.open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry


class Handler(BaseHTTPRequestHandler):
    router = None

    def do_GET(self):
        if self.path == "/api/claims":
            self._send(200, self.router.listing())
        else:
            self._send(404, {"error": "Not found."})

    def do_POST(self):
        match = ROUTE_PATH.match(self.path)
        if not match:
            return self._send(404, {"error": "Not found."})
        claim_id = match["claim_id"]
        if claim_id not in self.router.claims:
            return self._send(404, {"error": f"No claim {claim_id}."})
        try:
            self._send(200, self.router.route(claim_id))
        except RateLimited:
            self._send(429, {"error": "OpenRouter's free-model limit was reached. Try again later."})
        except RuntimeError as failure:
            self._send(502, {"error": str(failure)})

    def _send(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        print(f"[router-api] {self.command} {self.path} -> {args[1] if len(args) > 1 else ''}")


def main():
    Handler.router = Router()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    routed = len(Handler.router.answers)
    print(f"[router-api] {len(Handler.router.claims)} claims ({routed} already routed) "
          f"with {MODEL} on http://{HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
