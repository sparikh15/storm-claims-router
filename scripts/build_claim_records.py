"""Build one JSON record per claim from the 181-claim workbook.

Reads data/hurricane_claims_181.xlsx with Docling and writes
records/<claim_id>.json, plus records/flagged_claims.json listing every claim
with at least one flag.

This workbook is a separate dataset from data/hurricane_claims_200.csv, which
the router uses. The two reuse claim IDs, but an ID names a different claim in
each.

The workbook has a single sheet where each row already holds the claim form,
its photo notes and its handler queue, so photo notes are taken from the
claim's own row. photo_notes_ref cannot be used as a lookup key here: many refs
appear on several claims, each with different notes. Those refs are flagged.

Form values are kept as filed. Where the form and the photo notes disagree, the
record is flagged and trusted_source points at the photo notes.

The mismatch and occupancy checks are wording rules, not a reading of the
claim. Treat them as a prompt for review.

Usage: .venv/bin/python scripts/build_claim_records.py
"""

import json
import re
from collections import defaultdict
from pathlib import Path

from docling.document_converter import DocumentConverter

ROOT = Path(__file__).resolve().parent.parent
WORKBOOK = ROOT / "data" / "hurricane_claims_181.xlsx"
RECORDS_DIR = ROOT / "records"
FLAGGED_LIST = RECORDS_DIR / "flagged_claims.json"
EXPECTED_COUNT = 181

FORM_FIELDS = [
    "policy_number",
    "date_filed",
    "property_address",
    "county",
    "state",
    "property_type",
    "form_damage_type",
    "form_occupancy_status",
    "form_damage_description",
    "estimated_loss",
]
PHOTO_FIELDS = ["photo_notes_ref", "field_photo_notes", "inspection_date"]
COLUMNS = ["claim_id", *FORM_FIELDS, *PHOTO_FIELDS, "handler_queue"]

LAKE_CHARLES = re.compile(r"\b(?:lake|lk\.?|l\.)\s*charl(?:es|e|s)\b", re.IGNORECASE)


def rx(*patterns):
    return re.compile("|".join(patterns), re.IGNORECASE)


# --- Form vs photo notes -----------------------------------------------------

# The form plays the damage down.
FORM_MINOR = rx(
    r"\bminor\b",
    r"\bnothing (?:major|serious)\b",
    r"\b(?:just|only) a (?:little|few)\b",
    r"\b(?:a few|some) shingles\b",
    r"\ba few inches of water\b",
    r"\broof leak\b",
    r"\bbalcony railing\b",
    r"\bceiling stain\b",
)
# The photos show serious damage.
PHOTO_SEVERE = rx(
    r"\bsky visible\b",
    r"\b(?:not|un)\s?safe to (?:occupy|enter|stay)",
    r"\bunsafe\b",
    r"\bnot habitable\b",
    r"\bdecking (?:gone|open|exposed)\b",
    r"\bexposed roof decking\b",
    r"\bpartial roof loss\b",
    r"\bbefore the home is safe\b",
    r"\bwater spread through the unit\b",
)
# The form says the home is wrecked or opened up.
FORM_SEVERE = rx(
    r"\b(?:house|back of the house) is destroyed\b",
    r"\bwall of the house is gone\b",
    r"\bhalf of the house is gone\b",
    r"\bhouse looks (?:open|wrecked)\b",
    r"\bripped off the whole side\b",
    r"\bwall looks like it could come down\b",
)
# The photos say the home itself is sound.
PHOTO_INTACT = rx(
    r"\bhouse (?:structure |is )?intact\b",
    r"\bhouse walls and roof intact\b",
    r"\bhouse is secure\b",
)
# Specific points where the two sources contradict each other.
DETAIL_CONFLICTS = [
    (
        "Form says rain got inside; photos show a dry interior with no staining.",
        rx(r"\brain got in\b"),
        rx(r"ceilings are dry and no water staining"),
    ),
    (
        "Form says the siding is damaged; photos show it intact.",
        rx(r"\bsiding\b[^.]*\bcracked\b"),
        rx(r"\bsiding intact\b"),
    ),
    (
        "Form says the garage is damaged; photos show the garage roof intact.",
        rx(r"\bgarage is damaged\b"),
        rx(r"\bgarage roof intact\b"),
    ),
    (
        "Form says daylight shows through the roof; photos show no exposed decking.",
        rx(r"\bsee daylight\b"),
        rx(r"\bdecking not exposed\b"),
    ),
]


def find_mismatch(form_text, photo_text):
    """Return (type, reason) when the form and photo notes disagree, else None."""
    if FORM_SEVERE.search(form_text) and PHOTO_INTACT.search(photo_text):
        return (
            "form_overstates_damage",
            "Form describes severe damage; photos show the home itself intact.",
        )
    if FORM_MINOR.search(form_text) and PHOTO_SEVERE.search(photo_text):
        return (
            "form_understates_damage",
            "Form describes limited damage; photos show serious or unsafe damage.",
        )
    for reason, form_rule, photo_rule in DETAIL_CONFLICTS:
        if form_rule.search(form_text) and photo_rule.search(photo_text):
            return "detail_conflict", reason
    return None


# --- Occupancy ---------------------------------------------------------------

OCCUPANCY_CLUES = {
    "Relocated - with family": rx(
        r"\bwith (?:my |our )?(?:sister|brother|parents|family|relatives)\b",
        r"\bfamily (?:took|has taken) us in\b",
    ),
    "Relocated - hotel": rx(r"\bhotel\b"),
    "Relocated - shelter": rx(r"\bshelter\b"),
    "Staying in home": rx(
        r"\bstill (?:living|staying|sleeping|in the (?:house|other half))\b",
        r"\bstaying (?:put|here|in the (?:house|unit))\b",
        r"\bsleeping (?:at|in) the house\b",
    ),
    "Unoccupied": rx(
        r"\bnobody (?:is|has been) living\b",
        r"\b(?:is|been) empty\b",
        r"\bmoved out\b",
    ),
    "Not staying inside the home": rx(
        r"\bsleeping in the car\b", r"\bscared to go in\b"
    ),
}


def find_occupancy_issue(status, form_text):
    if status.strip().lower() == "unknown":
        return "Occupancy is Unknown on the form."
    # "have not moved out" is not evidence that the home is empty.
    text = re.sub(r"\bnot moved out\b", "", form_text, flags=re.IGNORECASE)
    clues = [name for name, rule in OCCUPANCY_CLUES.items() if rule.search(text)]
    if clues and status not in clues:
        return f"Form status is '{status}' but the description suggests: {', '.join(clues)}."
    return None


# --- Reading and building ----------------------------------------------------


def read_rows():
    doc = DocumentConverter().convert(WORKBOOK).document
    if len(doc.tables) != 1:
        raise SystemExit(f"Expected 1 table in {WORKBOOK.name}, found {len(doc.tables)}.")
    frame = doc.tables[0].export_to_dataframe(doc=doc)
    if list(frame.columns) != COLUMNS:
        raise SystemExit(f"Unexpected columns: {list(frame.columns)}")
    rows = [{k: str(v).strip() for k, v in r.items()} for r in frame.to_dict("records")]
    blanks = [(r["claim_id"], k) for r in rows for k, v in r.items() if not v]
    if blanks:
        raise SystemExit(f"Blank values found: {blanks}")
    return rows


def normalize_lake_charles(row):
    """Fix Lake Charles spellings in place; return the original values changed."""
    originals = {}
    for field, value in row.items():
        fixed = LAKE_CHARLES.sub("Lake Charles", value)
        if fixed != value:
            originals[field] = value
            row[field] = fixed
    return originals


def index_claims(rows, field):
    groups = defaultdict(list)
    for row in rows:
        groups[re.sub(r"[\W_]+", " ", row[field]).lower().strip()].append(row["claim_id"])
    return {claim: ids for ids in groups.values() for claim in ids}


def build_records(rows):
    originals = {row["claim_id"]: normalize_lake_charles(row) for row in rows}
    shared = {
        "photo_notes_ref_reused": index_claims(rows, "photo_notes_ref"),
        "policy_number_repeated": index_claims(rows, "policy_number"),
        "property_address_repeated": index_claims(rows, "property_address"),
    }

    records = {}
    for row in rows:
        claim_id = row["claim_id"]
        if claim_id in records:
            raise SystemExit(f"Duplicate claim_id: {claim_id}")
        form_text = row["form_damage_description"]
        flags = {}

        mismatch = find_mismatch(form_text, row["field_photo_notes"])
        if mismatch:
            flags["form_photo_mismatch"] = {"type": mismatch[0], "reason": mismatch[1]}

        occupancy = find_occupancy_issue(row["form_occupancy_status"], form_text)
        if occupancy:
            flags["occupancy_issue"] = {"reason": occupancy}

        for flag, claims in shared.items():
            others = [c for c in claims[claim_id] if c != claim_id]
            if others:
                flags[flag] = {"other_claim_ids": others}

        record = {field: row[field] for field in COLUMNS}
        record["estimated_loss"] = int(float(row["estimated_loss"]))
        # Only set where the two sources disagree.
        record["trusted_source"] = "field_photo_notes" if mismatch else None
        record["flags"] = flags
        record["original_values"] = originals[claim_id]
        records[claim_id] = record
    return records


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main():
    records = build_records(read_rows())
    if len(records) != EXPECTED_COUNT:
        raise SystemExit(f"Expected {EXPECTED_COUNT} records, built {len(records)}.")

    RECORDS_DIR.mkdir(exist_ok=True)
    for claim_id, record in records.items():
        write_json(RECORDS_DIR / f"{claim_id}.json", record)

    on_disk = len([p for p in RECORDS_DIR.glob("*.json") if p != FLAGGED_LIST])
    if on_disk != EXPECTED_COUNT:
        raise SystemExit(f"Expected {EXPECTED_COUNT} claim files in records/, found {on_disk}.")

    flagged = [
        {"claim_id": claim_id, "flags": record["flags"]}
        for claim_id, record in records.items()
        if record["flags"]
    ]
    write_json(FLAGGED_LIST, flagged)

    counts = defaultdict(int)
    for record in records.values():
        for flag in record["flags"]:
            counts[flag] += 1
    print(f"Wrote {on_disk} records to {RECORDS_DIR.relative_to(ROOT)}/")
    print(f"Listed {len(flagged)} flagged claims in {FLAGGED_LIST.relative_to(ROOT)}")
    for flag, count in sorted(counts.items()):
        print(f"  {flag}: {count}")
    print(f"  Lake Charles spelling fixed: {sum(bool(r['original_values']) for r in records.values())}")


if __name__ == "__main__":
    main()
