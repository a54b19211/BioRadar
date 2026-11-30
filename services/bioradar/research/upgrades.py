"""The two upgrade events of S1 (M12): the first phase 3 of a drug in an indication, and a multinational
pharma appearing among the collaborators for the first time. Their class is `upgrade`: below a deviation,
above normal.

Plain steps, thresholds in rules/s1.json (`upgrade`):
  mnc_partner_new  the collaborators of this version minus those of the previous one; one of the new ones is
                   an INDUSTRY party whose name is on mnc.json. No previous version, no event.
  first_phase3     the signal already has a trigger event (new registration, recruiting soon or now), the
                   version is phase 3, and Atlas says it is the suspected first phase 3 of one of the
                   trial's drug x indication pairs. Once per trial: a later version of a trial that got it
                   before gets none."""

from bioradar.adapters.atlas import AtlasError
from bioradar.research import detectors

DETAIL_KEYS = ("drug", "drug_name", "drug_query", "mesh", "term", "prior_count", "query", "checked_at")


def _names(side):
    """The collaborators one side of the diff holds; None when it keeps only a hash (value unknown)."""
    if not isinstance(side, dict) or not side.get("present"):
        return []
    value = side.get("value")
    return detectors._items(value) if isinstance(value, list) else None


def _collaborators_change(diff: dict):
    return next(
        (c for c in diff.get("changes") or [] if c.get("field") == "collaborators" and c.get("material")),
        None,
    )


def mnc_partner_new(diff, facts, rule, mnc_rule, previous_facts):
    """(events, check) for M12-R2. check is "partial" when the previous list could not be read."""
    change = _collaborators_change(diff)
    if change is None or not diff.get("from_version_id"):
        return [], None
    cfg = rule["upgrade"]["mnc_partner_new"]
    new = _names(change.get("new_value"))
    if new is None:
        new = detectors._items(facts.get("collaborators"))
    old = _names(change.get("old_value"))
    if old is None:
        previous = previous_facts() if previous_facts else None
        if previous is None:
            return [], "partial"
        old = detectors._items(previous.get("collaborators"))
    known = {detectors.norm(x.get("name")) for x in old}
    names, orgs = [], []
    for item in new:
        name = str(item.get("name") or "")
        found = detectors.mnc_orgs(name, mnc_rule) if item.get("class") == cfg["industry_class"] else []
        if found and detectors.norm(name) not in known and name not in names:
            names.append(name)
            orgs += [o for o in found if o not in orgs]
    if not names:
        return [], None
    event = {
        "kind": "mnc_partner_new",
        "class": "upgrade",
        "field": "collaborators",
        "old": None,
        "new": names,
        "detail": {"names": names, "mnc": orgs},
    }
    return [event], None


def earlier_first_phase3(nct: str, version_id: str, before=None) -> bool:
    """True when another S1 signal of the trial, stored earlier than `before` (now: any), has first_phase3."""
    from sqlalchemy import select

    from bioradar import db

    with db.session() as sess:
        rows = sess.scalars(
            select(db.InsightSignal).where(
                db.InsightSignal.signal_type == "S1",
                db.InsightSignal.object_key == nct,
                db.InsightSignal.version_id != version_id,
            )
        )
        return any(
            has_first_phase3((r.payload or {}).get("events") or [])
            and (before is None or r.created_at < before)
            for r in rows
        )


def has_first_phase3(events: list[dict]) -> bool:
    return any(e.get("kind") == "first_phase3" for e in events)


def first_phase3(evts, facts, trial, rule, atlas, first_done):
    """(events, check) for M12-R1. check: "ok" (answered), "failed" (Atlas could not), None (not asked)."""
    nct = (trial or {}).get("nct")
    if atlas is None or not nct:
        return [], None
    cfg, phase = rule["upgrade"]["first_phase3"], facts.get("phase")
    if not any(e["kind"] in cfg["trigger_kinds"] for e in evts):
        return [], None
    if cfg["phase"] not in (phase if isinstance(phase, list) else [phase]) or (
        first_done and first_done(nct)
    ):
        return [], None
    try:
        answer = atlas.first_phase3(nct)
    except AtlasError:
        return [], "failed"
    if not answer or not answer.get("applicable") or not answer.get("suspected_first"):
        return [], "ok"
    zero = [
        {k: c.get(k) for k in DETAIL_KEYS} for c in answer.get("checks") or [] if c.get("prior_count") == 0
    ]
    detail = {
        "first_posted": answer.get("first_posted"),
        "checks": zero,
        "lines_total": len(answer.get("checks") or []),
    }
    event = {
        "kind": "first_phase3",
        "class": "upgrade",
        "field": "phase",
        "old": None,
        "new": "PHASE3",
        "detail": detail,
    }
    return [event], "ok"


def upgrade_events(evts, diff, facts, trial, rule, mnc_rule, atlas, previous_facts, first_done):
    """The upgrade events of one version and the check state: failed beats partial beats ok."""
    mnc, mnc_check = mnc_partner_new(diff, facts, rule, mnc_rule, previous_facts)
    first, first_check = first_phase3(evts, facts, trial, rule, atlas, first_done)
    checks = [c for c in (first_check, mnc_check) if c]
    check = next((c for c in ("failed", "partial", "ok") if c in checks), None)
    return mnc + first, check


def previous_loader(fabric, doc: dict, diff: dict, cutoff: str):
    """previous_facts for evaluate: the previous version's facts, read from Fabric only when asked for."""
    if not diff.get("from_version_id"):
        return None

    def load():
        try:
            version = detectors.fetch_version(fabric, doc["record_id"], diff["from_version_id"], cutoff)
        except Exception:  # an unreadable previous version means "not known", never a crash of the round
            return None
        return (version or {}).get("facts") or None

    return load


def count_check(counts: dict, result: dict) -> None:
    check = result.get("upgrade_check")
    if check == "ok":
        counts["first_phase3_checked"] = counts.get("first_phase3_checked", 0) + 1
    elif check == "failed":
        counts["first_phase3_failed"] = counts.get("first_phase3_failed", 0) + 1
