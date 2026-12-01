"""One trial as the registry has it now (M58): the few items the 业务全景 page shows for a worked example, read from
Fabric's current version of the record, and, when Fabric holds an earlier version, what changed against it.
Read only; nothing is stored. Nothing here is a fixed value."""

import re
from datetime import UTC, datetime

from bioradar.adapters.fabric import Fabric
from bioradar.config import settings
from bioradar.research import detectors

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
    out["primary_completion_precision"] = precision(facts.get("primary_completion_date"))
    return out


def precision(text) -> str | None:
    """How exactly a registry date is given: "day" (2026-03-20), "month" (2026-03), None otherwise."""
    return (
        {10: "day", 7: "month"}.get(len(str(text)))
        if re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", str(text))
        else None
    )


# the field whose old and new value carry a type (estimated / actual), and the diff field that holds the type
TYPED = {"enrollment": "enrollment_type", "primary_completion_date": "primary_completion_date_type"}


def _types(field: str, diff: dict, facts: dict) -> dict:
    """{old_type, new_type} of a typed field: the type's own change when the diff has one, else the type the
    version has (both sides)."""
    name = TYPED[field]
    change = next((c for c in diff.get("changes") or [] if c.get("field") == name), None)
    here = facts.get(name)
    if change is None:
        return {"old_type": here, "new_type": here}
    return {"old_type": _side(change.get("old_value")), "new_type": _side(change.get("new_value"))}


def _previous_seen(fabric, nct: str, version_id: str, at: str) -> str | None:
    """When we first collected the earlier version (the registry site shows only the newest one, so this is
    the day of the copy we kept); None when Fabric cannot say."""
    try:
        return (detectors.fetch_version(fabric, nct, version_id, at) or {}).get("first_seen_at")
    except Exception:  # the comparison is worth showing without the day
        return None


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
            fabric.registry_changes(
                SOURCE, [record["version_id"]], is_demo=False, mode="current", cutoff=at
            ).get(record["version_id"])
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
            old, new = (
                _show(c["field"], _side(c.get("old_value"))),
                _show(c["field"], _side(c.get("new_value"))),
            )
            types = _types(c["field"], diff, record.get("facts") or {}) if c["field"] in TYPED else {}
            if c["field"] == "primary_completion_date":
                types |= {"old_precision": precision(old), "new_precision": precision(new)}
            if old != new or (types and types.get("old_type") != types.get("new_type")):
                changes.append({"field": key, "old": old, "new": new, **types})
        out["compare"] = {
            "changes": changes,
            "from_version_id": diff["from_version_id"],
            "previous_first_seen_at": _previous_seen(fabric, nct, diff["from_version_id"], at),
        }
    return out


def ready_card(nct: str) -> dict | None:
    """The newest ready card of this trial (M58): what the 业务全景 page shows under "一张卡是怎么来的". Only what
    the page needs; None when the trial has no ready card. Read only."""
    from sqlalchemy import select

    from bioradar import db
    from bioradar.research import cards

    with db.session() as s:
        row = s.execute(
            select(db.InsightCard, db.InsightSignal)
            .join(db.InsightSignal, db.InsightSignal.id == db.InsightCard.signal_id)
            .where(
                db.InsightSignal.object_key == nct,
                db.InsightCard.status == "ready",
                db.InsightCard.signal_type == "S1",
            )
            .order_by(db.InsightCard.created_at.desc())
            .limit(1)
        ).first()
        if row is None:
            return None
        card, sig = row
        body = card.body or {}
        hidden = settings().hide_model_facts
        if hidden:  # only what the program wrote: the model's sentences and views are held back
            body = {**cards.without_model_facts(body, card.check), "counter": [], "gaps": [], "direction": ""}
        return {
            "id": card.id,
            "nct": nct,
            "week": card.week.isoformat() if card.week else None,
            "event_date": sig.event_date.isoformat() if sig.event_date else None,
            "events": [cards.event_text(e["kind"]) for e in (sig.payload or {}).get("events") or []],
            "tags": card.tags,
            "body": {k: body.get(k) for k in ("happened", "why", "counter", "gaps", "direction")},
            "materials": card.materials,
        }
