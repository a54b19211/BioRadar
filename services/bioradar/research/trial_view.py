"""One trial as the registry has it now (M58): the few items the 业务全景 page shows for a worked example, read from
Fabric's current version of the record, and, when Fabric holds an earlier version, what changed against it.
Read only; nothing is stored. Nothing here is a fixed value."""

import re
from datetime import UTC, datetime

from bioradar.adapters.fabric import Fabric
from bioradar.config import settings

SOURCE = "clinicaltrials"
NCT = re.compile(r"^NCT\d{8}$")
# (field in Fabric's facts and registry diff, key the page shows)
FIELDS = (
    ("lead_sponsor", "sponsor"),
    ("phase", "phase"),
    ("status", "status"),
    ("start_date", "start_date"),
    ("primary_completion_date", "primary_completion_date"),
    ("enrollment", "enrollment"),
    ("locations", "sites"),
    ("primary_outcomes", "primary_outcome"),
)


def _show(field: str, value) -> str | None:
    """A registry value as plain text; None when the registry has none."""
    if value is None or value == "" or value == []:
        return None
    if field == "lead_sponsor":
        return value.get("name") if isinstance(value, dict) else str(value)
    if field == "phase":
        return "/".join(value) if isinstance(value, list) else str(value)
    if field == "locations":
        return str(len(value)) if isinstance(value, list) else str(value)
    if field == "primary_outcomes":
        rows = value if isinstance(value, list) else [value]
        names = [o.get("measure") if isinstance(o, dict) else str(o) for o in rows]
        return "；".join(n for n in names if n) or None
    return str(value)


def _side(side):
    return side.get("value") if isinstance(side, dict) and side.get("present") else None


def _facts_of(record: dict) -> dict:
    facts = record.get("facts") or {}
    out = {key: _show(field, facts.get(field)) for field, key in FIELDS}
    out["enrollment_type"] = facts.get("enrollment_type")
    out["primary_completion_type"] = facts.get("primary_completion_date_type")
    return out


def trial_view(nct: str, fabric: Fabric | None = None, now: datetime | None = None) -> dict | None:
    """None when Fabric holds no such trial. Raises when Fabric cannot answer."""
    fabric = fabric or Fabric(settings())
    at = (now or datetime.now(UTC)).isoformat()
    page = fabric._get(
        "/api/fabric/records",
        {
            "source_id": SOURCE,
            "is_demo": "false",
            "mode": "current",
            "cutoff": at,
            "limit": 1,
            "source_record_ids": [nct],
        },
    )
    items = [i for i in page.get("items") or [] if i.get("source_record_id") == nct]
    if not items:
        return None
    record = items[0]
    out = {
        "nct": nct,
        "title": record.get("title") or "",
        "url": record.get("source_url") or f"https://clinicaltrials.gov/study/{nct}",
        "first_seen_at": record.get("first_seen_at"),
        "fields": _facts_of(record),
        "compare": None,
    }
    try:
        diff = (
            fabric.registry_changes(SOURCE, [record["version_id"]], is_demo=False, mode="current", cutoff=at).get(
                record["version_id"]
            )
            or {}
        )
    except Exception:  # the current version is worth showing without the comparison
        diff = {}
    if diff.get("state") == "processed" and diff.get("from_version_id"):
        labels = dict(FIELDS)
        changes = []
        for c in diff.get("changes") or []:
            key = labels.get(c.get("field"))
            if key is None:
                continue
            old, new = _show(c["field"], _side(c.get("old_value"))), _show(c["field"], _side(c.get("new_value")))
            if old != new:
                changes.append({"field": key, "old": old, "new": new})
        out["compare"] = {"changes": changes}
    return out
