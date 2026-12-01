"""The checks behind the acceptance commands of the data-holdings page (M55): A6 (every listed field has its
key in a current record of
its column), the banned words (A2), the zero counts (A4), the category sums against Fabric's reconciliation
(A1)."""

import json
import re

from bioradar.inventory.build import fabric_columns, plan_rows, plans_of, rows_by_plan
from bioradar.inventory.data import check_fields as check_text

BANNED = ("fabric_", "atlas_", "watch_id", "payload", "verdict", "not_read")
PROVENANCE_KEYS = (
    "source_url",
    "first_seen_at",
)  # source_updated_at is empty on many records, so it is only reported
ZERO = re.compile(r"(?<![\d,])0 (?:条|项|份|篇|家|个)")


def column_keys(column: dict, rows: dict) -> set[str] | None:
    """The keys one current record of each plan of the column has, together; None when no plan of it has any
    data."""
    own = [rows[p] for p in plans_of(column) if p in rows and rows[p].get("stored")]
    return {k for row in own for k in row.get("record_keys") or []} if own else None


def atlas_found(field: dict, counts: dict | None) -> bool | None:
    """A field of "我们整理出来的": found when Atlas has a claim of one of its predicates (or any object);
    None
    when Atlas cannot say."""
    if counts is None:
        return None
    wanted = field["atlas"]
    if wanted.get("objects"):
        return any((counts.get("kinds") or {}).values())
    return any((counts.get("predicates") or {}).get(p, 0) > 0 for p in wanted.get("predicates", []))


def fields_report(catalog: dict, fields: dict, snapshot: dict, counts: dict | None) -> dict:
    """A6: {"found": n, "missing": [...], "unchecked": [...], "empty_text": [...],
    "provenance_missing": [...],
    "ok": bool}.
    Per field and per column it lists: found (any one of the field's keys is in the column's record),
    missing (the column has data and
    none is), unchecked (the column has no data yet: 待验, not a failure)."""
    rows, report = (
        rows_by_plan(snapshot),
        {"found": 0, "missing": [], "unchecked": [], "provenance_missing": []},
    )
    for category in catalog["categories"]:
        by_id = {c["id"]: c for c in category["columns"]}
        for field in (fields.get("categories", {}).get(category["id"]) or {}).get("fields", []):
            tag = f"{category['id']}/{field['name']}"
            if field.get("atlas"):
                got = atlas_found(field, counts)
                if got:
                    report["found"] += 1
                else:
                    report["unchecked"].append(tag)
                continue
            for column_id in field.get("columns", []):
                keys = column_keys(by_id[column_id], rows)
                if keys is None:
                    report["unchecked"].append(f"{tag}@{column_id}")
                elif any(k in keys for k in field["keys"]):
                    report["found"] += 1
                else:
                    report["missing"].append(f"{tag}@{column_id}")
    for category in catalog["categories"]:
        for column in fabric_columns(category):
            keys = column_keys(column, rows)
            if keys is not None:
                for k in PROVENANCE_KEYS:
                    if k in keys:
                        continue
                    # a column whose records carry no address of their own shows its official page instead
                    # (the page says so); that is listed apart and is not a missing key
                    if k == "source_url" and column.get("official_url"):
                        report.setdefault("page_only", []).append(column["id"])
                    else:
                        report["provenance_missing"].append(f"{column['id']}:{k}")
    report["empty_text"] = check_text(catalog, fields)
    report["ok"] = not report["missing"] and not report["empty_text"] and not report["provenance_missing"]
    return report


def strings(value, skip=("samples",)):
    """Every key and every text in a page view, except the sample block (their titles are original words, A2
    leaves them out)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in skip:
                continue
            yield key
            yield from strings(item, skip)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item, skip)
    elif isinstance(value, str):
        yield value


def banned_report(texts: list[str]) -> dict:
    """The six words of A2 and the zero counts of A4 in the given texts: {word: how many}, "zero_counts":
    [...]."""
    joined = "\n".join(texts)
    return {"banned": {word: joined.count(word) for word in BANNED}, "zero_counts": ZERO.findall(joined)}


UNITS = "项条份篇家个种"
COUNT_WORDS = re.compile(r"(?<![\d,.])\d[\d,]*\s?[" + UNITS + r"](?![一-鿿])")
BIG_NUMBER = re.compile(r"(?<![\d,.\-:T])\d{1,3}(?:,\d{3})+(?![\d])")


def hardcoded_report(paths) -> list[dict]:
    """A9: a count written into the two list files or the page code ("1,448 项", "228,268"). Style blocks are
    not read; a year, a page size or a number without a counting unit is not a count."""
    found = []
    for path in paths:
        raw = path.read_text(encoding="utf-8")
        raw = re.sub(r"<style[\s\S]*?</style>", "", raw)
        raw = re.sub(r"/\*[\s\S]*?\*/|^\s*//.*$", "", raw, flags=re.M)
        found += [
            {"file": path.name, "text": m.group()}
            for m in list(COUNT_WORDS.finditer(raw)) + list(BIG_NUMBER.finditer(raw))
        ]
    return found


def file_texts(*paths) -> list[str]:
    """The words of the hand-written files and the page file, for the same search (their key names are not
    words of the page)."""
    texts = []
    for path in paths:
        raw = path.read_text(encoding="utf-8")
        texts.append(
            raw
            if path.suffix != ".json"
            else "\n".join(strings(json.loads(raw), skip=("keys", "plans", "atlas")))
        )
    return texts


def sums_report(catalog: dict, snapshot: dict, live: dict | None, coverage_rows: list[dict]) -> list[dict]:
    """A1: per category, the nightly snapshot's stored over its plans against Fabric's reconciliation over the
    same plans (the heavy
    numbers: always equal right after the snapshot); and the count the page shows now (nightly plus arrived
    since) against the same
    reconciliation (the light numbers: equal only while nothing is being written)."""
    snap, now_rows, live = (
        rows_by_plan(snapshot),
        plan_rows(snapshot, live),
        {row["watch_id"]: row for row in coverage_rows},
    )
    out = []
    for category in catalog["categories"]:
        plans = [p for column in fabric_columns(category) for p in plans_of(column)]
        if not plans:
            continue
        a, b = (
            sum((snap.get(p) or {}).get("stored", 0) for p in plans),
            sum((live.get(p) or {}).get("stored", 0) for p in plans),
        )
        c = sum((now_rows.get(p) or {}).get("stored", 0) for p in plans)
        out.append(
            {
                "category": category["id"],
                "snapshot_sum": a,
                "coverage_sum": b,
                "equal": a == b,
                "page_sum": c,
                "page_equal": c == b,
            }
        )
    return out
