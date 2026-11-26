"""Signal detectors (PRD 08 4.3.1). S1: trial registry changes of Chinese sponsors' phase 2/3 trials.

Plain steps, rules from research/rules/s1.json (only people change it; its version goes on every signal):
  1. read new ClinicalTrials versions from Fabric's change feed after the cursor;
  2. ask Fabric for each version's field-by-field diff against its previous version;
  3. ask Atlas who the trial belongs to (sponsor, its country) and its phase;
  4. keep trials in scope, check the triggers, and give each hit its reason tags.
No scores: the order is the fixed tag order of the rules file."""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bioradar.adapters.atlas import AtlasError
from bioradar.adapters.fabric import CURRENT

log = logging.getLogger("bioradar")

RULES_DIR = Path(__file__).parent / "rules"
SOURCE = "clinicaltrials"


def rules(name="s1") -> dict:
    return json.loads((RULES_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _value(side):
    return side.get("value") if isinstance(side, dict) and side.get("present") else None


def _date(text):
    for fmt in ("%Y-%m-%d", "%Y-%m"):
        try:
            return datetime.strptime(str(text), fmt).replace(tzinfo=UTC)
        except (TypeError, ValueError):
            continue
    return None


def triggers(diff: dict, first_posted: str | None, rule: dict, now: datetime) -> list[dict]:
    """What in this version crossed a threshold. A first adoption counts only as a new registration posted
    within the rule's days; otherwise it has nothing to compare."""
    t = rule["triggers"]
    if not diff.get("from_version_id"):
        posted = _date(first_posted)
        if posted and now - posted <= timedelta(days=t["new_registration_days"]):
            return [{"kind": "new_registration", "field": "study_first_post_date", "new": first_posted}]
        return []
    hits = []
    for c in diff.get("changes") or []:
        if not c.get("material"):
            continue
        field, old, new = c["field"], _value(c.get("old_value")), _value(c.get("new_value"))
        hit = {"field": field, "old": old, "new": new}
        if field == "status" and new in t["status_to"]:
            hits.append(hit | {"kind": f"status:{new}"})
        elif field == "enrollment" and isinstance(old, int) and isinstance(new, int) and old > 0:
            if (old - new) / old >= t["enrollment_drop_ratio"]:
                hits.append(hit | {"kind": "enrollment_drop"})
        elif field == "primary_outcomes" and t["primary_outcome_changed"]:
            hits.append(hit | {"kind": "primary_outcome_change", "detail": c.get("detail")})
        elif field == "primary_completion_date":
            if (c.get("detail") or {}).get("days", 0) >= t["primary_completion_delay_days"]:
                hits.append(hit | {"kind": "completion_delay", "detail": c.get("detail")})
        elif field == "lead_sponsor" and t["sponsor_changed"]:
            hits.append(hit | {"kind": "sponsor_change"})
    return hits


def in_scope(trial: dict | None, rule: dict) -> bool:
    if not trial:
        return False
    sponsor = trial.get("sponsor") or {}
    phases = set(trial.get("phase") or [])
    return sponsor.get("country") in rule["scope"]["sponsor_country"] and bool(
        phases & set(rule["scope"]["phases"])
    )


def tags(trial: dict, facts: dict, hits: list[dict], rule: dict) -> list[str]:
    """The reason tags, in the rules' fixed order. 涉及江苏: a trial site in Jiangsu."""
    out = []
    sites = facts.get("locations") or []
    if any("jiangsu" in str((s or {}).get("state") or "").lower() for s in sites if isinstance(s, dict)):
        out.append("jiangsu")
    if "PHASE3" in (trial.get("phase") or []):
        out.append("phase3")
    if any(h["kind"] in rule["bad_news"] for h in hits):
        out.append("bad_news")
    return out


def order_key(signal_tags, sources: int, rule: dict) -> list:
    """Sort key: each tag of the fixed order present (0) before absent (1), then more sources first."""
    return [0 if name in signal_tags else 1 for name in rule["order"] if name != "sources"] + [-sources]


def _facts(fabric, record_id, version_id, cutoff):
    item = fabric._get(
        f"/api/fabric/versions/{version_id}",
        {
            "source_id": SOURCE,
            "source_record_id": record_id,
            "is_demo": "false",
            "mode": CURRENT,
            "cutoff": cutoff,
        },
    )
    return item.get("facts") or {}


def _first_posted(fabric, record_id, version_id, cutoff):
    """studyFirstPostDateStruct.date from the version's original record (not projected into facts)."""
    response = fabric.client.get(
        f"/api/fabric/versions/{version_id}/raw",
        params={
            "source_id": SOURCE,
            "source_record_id": record_id,
            "is_demo": "false",
            "mode": CURRENT,
            "cutoff": cutoff,
        },
        headers={"Authorization": f"Bearer {fabric.settings.fabric_read_token}"},
    )
    if response.status_code >= 400:
        return None
    try:
        raw = response.json()
    except ValueError:
        return None
    return (
        ((raw.get("protocolSection") or {}).get("statusModule") or {}).get("studyFirstPostDateStruct") or {}
    ).get("date")


def s1_round(fabric, atlas, *, after: int, pages: int = 20, now: datetime | None = None):
    """One pass over the feed after `after`. Returns (signals, new cursor, counts)."""
    rule, now = rules("s1"), now or datetime.now(UTC)
    cutoff = now.isoformat()
    signals, counts, cursor = [], {"versions": 0, "in_scope": 0, "hits": 0}, after
    for _ in range(pages):
        items, end = fabric.changes(SOURCE, is_demo=False, after=cursor, limit=100)
        if not items:
            break
        cursor = end
        counts["versions"] += len(items)
        ids = [d["version_id"] for d in items]
        for i in range(0, len(ids), 20):  # Atlas asks the model per new sponsor; keep each call short
            try:
                atlas.sync_trials(ids[i : i + 20])
            except AtlasError as exc:  # a slow model call; unsynced trials read as out of scope this round
                counts["sync_failed"] = counts.get("sync_failed", 0) + 1
                log.warning("atlas sync failed: %s", exc)
        diffs = fabric.registry_changes(SOURCE, ids, is_demo=False, mode=CURRENT, cutoff=cutoff)
        for doc in items:
            trial = atlas.trial(doc["record_id"])
            if not in_scope(trial, rule):
                continue
            counts["in_scope"] += 1
            diff = diffs.get(doc["version_id"]) or {}
            first = (
                _first_posted(fabric, doc["record_id"], doc["version_id"], cutoff)
                if not diff.get("from_version_id")
                else None
            )
            hits = triggers(diff, first, rule, now)
            if not hits:
                continue
            counts["hits"] += 1
            facts = _facts(fabric, doc["record_id"], doc["version_id"], cutoff)
            signal_tags = tags(trial, facts, hits, rule)
            signals.append(
                {
                    "signal_type": "S1",
                    "rules_version": rule["version"],
                    "object_key": doc["record_id"],
                    "version_id": doc["version_id"],
                    "from_version_id": diff.get("from_version_id"),
                    "title": doc.get("title") or "",
                    "url": doc.get("url"),
                    "first_seen_at": doc.get("first_seen_at"),
                    "triggers": hits,
                    "tags": signal_tags,
                    "order_key": order_key(signal_tags, 1, rule),
                    "trial": trial,
                    "diff": diff.get("changes") or [],
                    "text": doc.get("text") or "",
                }
            )
    return signals, cursor, counts
