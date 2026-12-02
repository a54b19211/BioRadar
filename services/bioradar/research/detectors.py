"""Signal detectors (PRD 08 4.3.1). S1: trial registry changes of Chinese sponsors' phase 2/3 trials.

Plain steps, rules from research/rules/s1.json and mnc.json (only people change them; the s1 version goes on
every signal):
  1. read new ClinicalTrials versions from Fabric's change feed after the cursor;
  2. ask Fabric for each version's field-by-field diff against its previous version;
  3. ask Atlas who the trial belongs to (sponsor, its country) and its phase;
  4. keep trials in scope; list the events of the version (deviation / normal), run the object gate, and
     decide where the signal goes (card / listed / ledger), with its sort tags.
No scores: the order is the fixed tag order of the rules file."""

import json
import logging
import re
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from bioradar.adapters.atlas import AtlasError
from bioradar.adapters.fabric import CURRENT

log = logging.getLogger("bioradar")

RULES_DIR = Path(__file__).parent / "rules"
SOURCE = "clinicaltrials"
STOPPED = ("status:TERMINATED", "status:SUSPENDED", "status:WITHDRAWN")
BEIJING = timezone(timedelta(hours=8))


def rules(name="s1") -> dict:
    return json.loads((RULES_DIR / f"{name}.json").read_text(encoding="utf-8"))


def mnc() -> dict:
    return rules("mnc")


def norm(text) -> str:
    """Lower case, anything but letters and digits to a space, spaces merged and trimmed."""
    return " ".join(re.sub(r"[\W_]+", " ", str(text if text is not None else "").lower()).split())


def _value(side):
    return side.get("value") if isinstance(side, dict) and side.get("present") else None


def _date(text):
    for fmt in ("%Y-%m-%d", "%Y-%m"):
        try:
            return datetime.strptime(str(text), fmt).replace(tzinfo=UTC)
        except (TypeError, ValueError):
            continue
    return None


def _is_int(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _event(kind, cls, c, detail=None):
    return {
        "kind": kind,
        "class": cls,
        "field": c["field"],
        "old": _value(c.get("old_value")),
        "new": _value(c.get("new_value")),
        "detail": detail,
    }


def _enrollment_type(diff, facts):
    for c in diff.get("changes") or []:
        if c.get("field") == "enrollment_type":
            return _value(c.get("new_value"))
    return (facts or {}).get("enrollment_type")


def _status(c, facts, diff, rule):
    new = _value(c.get("new_value"))
    if not isinstance(new, str):
        return []
    cls = "deviation" if new in rule["events"]["deviation"]["status_to"] else "normal"
    return [_event(f"status:{new}", cls, c)]


def _enrollment(c, facts, diff, rule):
    old, new = _value(c.get("old_value")), _value(c.get("new_value"))
    if not (_is_int(old) and _is_int(new) and old > 0):
        return []
    if (old - new) / old < rule["events"]["deviation"]["enrollment_drop_ratio"]:
        return []
    actual = _enrollment_type(diff, facts) == "ACTUAL"
    return [_event("under_enrolled" if actual else "enrollment_cut", "deviation", c, c.get("detail"))]


def _outcome_name(item) -> str:
    if isinstance(item, dict):
        item = item.get("measure") or item.get("name")
    return norm(item)


def pair_outcomes(added, removed) -> tuple[list, list]:
    """Pair each added name with the first unpaired removed name that equals it or contains / is contained
    in it; returns the added and removed items (as given) left unpaired. A name that is empty once
    normalised carries no information: it takes no part in the pairing and is not left over (M4-R9)."""
    free = [(n, x) for x in removed if (n := _outcome_name(x))]
    left = []
    for item in added:
        name = _outcome_name(item)
        if not name:
            continue
        pair = next((i for i, (r, _) in enumerate(free) if name == r or name in r or r in name), None)
        if pair is None:
            left.append(item)
        else:
            del free[pair]
    return left, [x for _, x in free]


def _leftover(added, removed) -> bool:
    """True when any name stays unpaired on either side (see pair_outcomes)."""
    left_added, left_removed = pair_outcomes(added, removed)
    return bool(left_added or left_removed)


def _primary_outcomes(c, facts, diff, rule):
    detail = c.get("detail") or {}
    swap = _leftover(detail.get("added") or [], detail.get("removed") or [])
    kind, cls = ("primary_outcome_swap", "deviation") if swap else ("primary_outcome_wording", "normal")
    return [_event(kind, cls, c, c.get("detail"))]


def _completion(c, facts, diff, rule):
    detail = c.get("detail") or {}
    days, direction = detail.get("days"), detail.get("direction")
    if not _is_int(days):
        return []
    if direction == "later" and days >= rule["events"]["deviation"]["primary_completion_delay_days"]:
        return [_event("completion_delay", "deviation", c, detail)]
    if direction == "earlier" and abs(days) >= rule["events"]["normal"]["completion_earlier_days"]:
        return [_event("completion_earlier", "normal", c, detail)]
    return []


def _sponsor_name(side):
    return side.get("name") if isinstance(side, dict) else side


def _sponsor(c, facts, diff, rule):
    old, new = _value(c.get("old_value")), _value(c.get("new_value"))
    if norm(_sponsor_name(old)) == norm(_sponsor_name(new)):
        return []
    return [_event("sponsor_change", "deviation", c)]


def _results(c, facts, diff, rule):
    return [_event("results_posted", "normal", c)] if _value(c.get("new_value")) is True else []


CHANGE_HANDLERS = {
    "status": _status,
    "enrollment": _enrollment,
    "primary_outcomes": _primary_outcomes,
    "primary_completion_date": _completion,
    "lead_sponsor": _sponsor,
    "has_results": _results,
}


def _new_registration(first_posted, rule, now):
    posted = _date(first_posted)
    if posted and now - posted <= timedelta(days=rule["events"]["normal"]["new_registration_days"]):
        return [
            {
                "kind": "new_registration",
                "class": "normal",
                "field": "study_first_post_date",
                "old": None,
                "new": first_posted,
                "detail": None,
            }
        ]
    return []


def events(diff: dict, facts: dict, first_posted: str | None, rule: dict, now: datetime) -> list[dict]:
    """What in this version is an event, [{kind, class, field, old, new, detail}]. A first adoption (no
    previous version) is only a new registration, when first posted within the rule's days."""
    if not diff.get("from_version_id"):
        return _new_registration(first_posted, rule, now)
    out = []
    for c in diff.get("changes") or []:
        handler = CHANGE_HANDLERS.get(c.get("field"))
        if c.get("material") and handler:
            out += handler(c, facts, diff, rule)
    return out


def event_class(evts: list[dict]) -> str:
    """deviation if any event is one; else upgrade if any is one; else normal (M12-R3)."""
    classes = {e["class"] for e in evts}
    return "deviation" if "deviation" in classes else "upgrade" if "upgrade" in classes else "normal"


def sponsor_is_china(trial: dict | None) -> bool:
    """Atlas says whether the sponsor is a Chinese one (M7-R5, 7.0 item 17); the radar does not judge. A trial
    without a sponsor is not. A sponsor block with no `china` is an error: no second way (M13 ruling 2)."""
    sponsor = (trial or {}).get("sponsor")
    if not sponsor:
        return False
    if "china" not in sponsor:
        raise AtlasError("sponsor_china_missing", "Atlas gave no sponsor.china for " + str(trial.get("nct")))
    return bool(sponsor["china"])


def _place(value) -> str:
    """A place as it is compared (M13 ruling 8): the text before the first comma, normalised, a closing 'city'
    dropped. Huai'an and Huaian stay two spellings; the list holds both."""
    name = norm(str(value or "").split(",")[0])
    return name[: -len(" city")] if name.endswith(" city") else name


def jiangsu_sites(facts: dict, cfg: dict) -> list[dict]:
    """The sites in Jiangsu (M13-R2): the state holds `jiangsu`; or the country is China, the state names no
    province, and the city or the state is one of the Jiangsu cities. Suzhou and Taizhou count only through
    the state (other provinces have towns of the same name)."""
    cities = {_place(c) for c in cfg["cities"]}
    provinces = [f" {norm(p)} " for p in cfg["provinces"]]
    out = []
    for site in _items((facts or {}).get("locations")):
        if cfg["state_contains"] in str(site.get("state") or "").lower():
            out.append(site)
        elif norm(site.get("country")) == "china" and not any(
            p in f" {norm(site.get('state'))} " for p in provinces
        ):
            if _place(site.get("city")) in cities or _place(site.get("state")) in cities:
                out.append(site)
    return out


def in_scope(trial: dict | None, facts: dict, rule: dict) -> dict | None:
    """M13-R1: phase 2 or 3, and a Chinese sponsor (Atlas's verdict) or a site in Jiangsu. Returns
    {china_sponsor, jiangsu_site} for a trial in scope, None otherwise."""
    if not trial or not set(trial.get("phase") or []) & set(rule["scope"]["phases"]):
        return None
    china = sponsor_is_china(trial)
    cfg = rule["object_gate"]["weights"]["jiangsu_site"]
    site = bool(rule["scope"]["jiangsu_site"] and jiangsu_sites(facts, cfg))
    return {"china_sponsor": china, "jiangsu_site": site} if china or site else None


def _items(value):
    return [x for x in value or [] if isinstance(x, dict)]


def _is_drug(facts, gate):
    return any(i.get("type") in gate["drug_types"] for i in _items(facts.get("interventions")))


def _industry(facts, gate):
    lead = facts.get("lead_sponsor")
    if isinstance(lead, dict) and lead.get("class") == gate["industry_class"]:
        return True
    return any(c.get("class") == gate["industry_class"] for c in _items(facts.get("collaborators")))


def _planned(facts, diff):
    sizes = [facts.get("enrollment")]
    sizes += [_value(c.get("old_value")) for c in diff.get("changes") or [] if c.get("field") == "enrollment"]
    return max((x for x in sizes if _is_int(x)), default=None)


def _key_trial(facts, diff, cfg):
    phase = facts.get("phase")
    if cfg["phase"] in (phase if isinstance(phase, list) else [phase]):
        return True
    allocation = (facts.get("design_info") or {}).get("allocation")
    planned = _planned(facts, diff)
    return allocation == "RANDOMIZED" and planned is not None and planned >= cfg["randomized_min_enrollment"]


def mnc_orgs(name, mnc_rule) -> list[str]:
    """The names of the multinational list's entries whose keyword is in `name` as a whole word: no letter or
    digit (Unicode) right before or after it, so roche is not found in Rochester (M4-R10)."""
    text = str(name or "").lower()
    found = []
    for org in mnc_rule.get("orgs") or []:
        for k in org.get("keywords") or []:
            if k and re.search(rf"(?<![^\W_]){re.escape(k.lower())}(?![^\W_])", text):
                found.append(org.get("name"))
                break
    return found


def mnc_match(name, mnc_rule) -> bool:
    return bool(mnc_orgs(name, mnc_rule))


def _mnc_partner(facts, mnc_rule):
    return any(
        c.get("class") == "INDUSTRY" and mnc_match(c.get("name"), mnc_rule)
        for c in _items(facts.get("collaborators"))
    )


def abroad_countries(facts: dict, trial: dict | None, cfg: dict) -> list[str]:
    """M13-R3: the sites' countries on the rule's list, in its order; empty unless the sponsor is Chinese
    and not a US-China dual headquarters (those already have a head office in the US)."""
    sponsor = (trial or {}).get("sponsor") or {}
    if not sponsor.get("china") or sponsor.get("dual_hq"):
        return []
    present = {str(s.get("country") or "") for s in _items((facts or {}).get("locations"))}
    return [c for c in cfg["countries"] if c in present]


CHINA_REGIONS = ("Hong Kong", "Macau", "Taiwan")  # on the card they are not "foreign countries"


def site_countries_abroad(facts: dict) -> tuple[list[str], list[str]]:
    """(the countries of the sites other than China and its three regions, the regions that have a site), each
    once, in the order the sites list them. What the card tells the reader; the label itself is abroad_countries."""
    seen: list[str] = []
    for site in _items((facts or {}).get("locations")):
        name = str(site.get("country") or "")
        if name and name != "China" and name not in seen:
            seen.append(name)
    return [c for c in seen if c not in CHINA_REGIONS], [c for c in CHINA_REGIONS if c in seen]


DEV_CODE_PREFIX = "drug:dev_code:"


def _reg_evidence_row(drug: dict, item: dict, day: str, cfg: dict) -> dict | None:
    listed = str(item.get("source_date") or "")[:10]
    if item.get("list") not in cfg["lists"] or item.get("stage") not in cfg["stages"]:
        return None
    if not listed or listed > day:  # a list date after the event is not back-written onto it
        return None
    row = {
        "drug": drug.get("name"),
        "drug_id": drug["object_id"],
        "list": item["list"],
        "stage": item["stage"],
        "list_date": listed,
        "regulatory_id": item.get("object_id"),
    }
    if item.get("version_id"):
        row["version_id"] = item["version_id"]
    return row


def regulatory_designations(
    trial: dict | None, event_date, cfg: dict, atlas
) -> tuple[list[dict], str | None]:
    """M22-R1: (evidence, check). A test drug of the trial that is a dev_code object and is named by an
    entry of a CDE list on the rule's lists, at the rule's stage, whose list date is not later than the
    event date: one evidence row per list (the earliest such entry). Only the dev_code objects count; no
    name matching. check: "failed" (Atlas could not answer: no weight, and it is not a "no"), else None."""
    day = str(event_date or "")[:10]
    test_drugs = (trial or {}).get("test_drugs") or []
    drugs = [d for d in test_drugs if str(d.get("object_id") or "").startswith(DEV_CODE_PREFIX)]
    if atlas is None or not drugs or not day:
        return [], None
    best: dict[tuple[str, str], dict] = {}
    for drug in drugs:
        try:
            answer = atlas.drug_regulatory(drug["object_id"])
        except AtlasError:
            return [], "failed"
        for item in (answer or {}).get("regulatory") or []:
            row = _reg_evidence_row(drug, item, day, cfg)
            if row is None:
                continue
            key = (drug["object_id"], row["list"])
            if key not in best or row["list_date"] < best[key]["list_date"]:
                best[key] = row
    return sorted(best.values(), key=lambda r: (r["list"], r["list_date"], r["drug_id"])), None


def gate(
    facts: dict,
    diff: dict,
    rule: dict,
    mnc_rule: dict,
    trial: dict | None = None,
    atlas=None,
    event_date=None,
) -> dict:
    """The object gate: a drug, an industry party, and at least one weight."""
    cfg, facts = rule["object_gate"], facts or {}
    w = cfg["weights"]
    weights = []
    if _key_trial(facts, diff, w["key_trial"]):
        weights.append("key_trial")
    if _mnc_partner(facts, mnc_rule):
        weights.append("mnc_partner")
    if jiangsu_sites(facts, w["jiangsu_site"]):
        weights.append("jiangsu_site")
    if abroad_countries(facts, trial, w["going_abroad"]):
        weights.append("going_abroad")
    reg, reg_check = regulatory_designations(trial, event_date, w["regulatory_designation"], atlas)
    if reg:
        weights.append("regulatory_designation")
    is_drug, industry = _is_drug(facts, cfg), _industry(facts, cfg)
    passed = is_drug and industry and bool(weights)
    out = {"is_drug": is_drug, "industry": industry, "weights": weights, "pass": passed}
    if reg:
        out["regulatory"] = reg
    if reg_check:
        out["reg_check"] = reg_check
    return out


def disposition(cls: str, gate_result: dict) -> str:
    if cls in ("deviation", "upgrade"):
        return "card" if gate_result["pass"] else "listed"
    return "ledger"


def signal_tags(evts: list[dict], gate_result: dict) -> list[str]:
    """Sort tags in the rules' fixed order: jiangsu, key_trial, stopped, upgrade."""
    out = []
    if "jiangsu_site" in gate_result["weights"]:
        out.append("jiangsu")
    if "key_trial" in gate_result["weights"]:
        out.append("key_trial")
    if any(e["kind"] in STOPPED for e in evts):
        out.append("stopped")
    if any(e.get("class") == "upgrade" for e in evts):
        out.append("upgrade")
    return out


def order_key(tags: list[str], rule: dict) -> list[int]:
    """Sort key: each tag of the fixed order present (0) before absent (1)."""
    return [0 if name in tags else 1 for name in rule["order"]]


def week_of(first_seen_at) -> str:
    """Monday (ISO date) of the Beijing-time week the instant falls in."""
    if isinstance(first_seen_at, str):
        first_seen_at = datetime.fromisoformat(first_seen_at.replace("Z", "+00:00"))
    if first_seen_at.tzinfo is None:
        first_seen_at = first_seen_at.replace(tzinfo=UTC)
    day: date = first_seen_at.astimezone(BEIJING).date()
    return (day - timedelta(days=day.weekday())).isoformat()


def _version_params(record_id, cutoff, source=SOURCE):
    return {
        "source_id": source,
        "source_record_id": record_id,
        "is_demo": "false",
        "mode": CURRENT,
        "cutoff": cutoff,
    }


def fetch_version(fabric, record_id, version_id, cutoff, source=SOURCE) -> dict:
    """The whole version document (facts, source dates, first_seen_at ...); `source` is the trials' unless
    another source's record is asked for (S2 reads the lists of cde_gs and cde_ftjpz)."""
    return fabric._get(f"/api/fabric/versions/{version_id}", _version_params(record_id, cutoff, source)) or {}


def _first_posted(fabric, record_id, version_id, cutoff):
    """studyFirstPostDateStruct.date from the version's original record (not projected into facts)."""
    response = fabric.client.get(
        f"/api/fabric/versions/{version_id}/raw",
        params=_version_params(record_id, cutoff),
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


def _event_date(version: dict):
    for key in ("source_updated_at", "source_published_at"):
        value = (version.get(key) or {}).get("value")
        if value:
            return value
    return None


def evaluate(
    *,
    trial,
    version,
    diff,
    first_posted,
    rule,
    mnc_rule,
    now,
    atlas=None,
    previous_facts=None,
    first_done=None,
    scope=None,
) -> dict | None:
    """Events, class, gate, disposition, tags and order of one version; None when it has no event.
    The upgrade events (M12) come after the others: `atlas` is asked for first_phase3 (no atlas, no check),
    `previous_facts()` gives the previous version's facts when the diff keeps only a hash, and
    `first_done(nct)` says whether an earlier signal of the trial already carries first_phase3."""
    from bioradar.research import upgrades

    facts = version.get("facts") or {}
    evts = events(diff, facts, first_posted, rule, now)
    more, check = upgrades.upgrade_events(
        evts, diff, facts, trial, rule, mnc_rule, atlas, previous_facts, first_done
    )
    evts = evts + more
    if not evts:
        return None
    cls, g = event_class(evts), gate(facts, diff, rule, mnc_rule, trial, atlas, _event_date(version))
    tags = signal_tags(evts, g)
    return {
        "events": evts,
        "event_class": cls,
        "gate": g,
        "disposition": disposition(cls, g),
        "tags": tags,
        "order_key": order_key(tags, rule),
        "event_date": _event_date(version),
        "week": week_of(version["first_seen_at"]) if version.get("first_seen_at") else None,
        "upgrade_check": check,
        "scope": scope,
    }


def _signal(rule, doc, diff, trial, version, result):
    return {
        "signal_type": "S1",
        "rules_version": rule["version"],
        "object_key": doc["record_id"],
        "version_id": doc["version_id"],
        "from_version_id": diff.get("from_version_id"),
        "title": doc.get("title") or "",
        "url": doc.get("url"),
        "first_seen_at": doc.get("first_seen_at"),
        **result,
        "trial": trial,
        "diff": diff.get("changes") or [],
        "text": doc.get("text") or "",
    }


def _site_countries(trial: dict) -> list:
    """The latest trial.site_countries claim Atlas holds; [] without one."""
    claims = [c for c in trial.get("claims") or [] if c.get("predicate") == "trial.site_countries"]
    return (claims[-1].get("value") if claims else None) or []


def _version_in_scope(fabric, doc: dict, trial: dict | None, rule: dict, cutoff: str):
    """(version, scope) of a feed item; scope None when out of scope. The version text is read once. For a
    trial of a non-Chinese sponsor it is read only when one of its sites could be in China (Atlas's list)."""
    if not trial or not set(trial.get("phase") or []) & set(rule["scope"]["phases"]):
        return None, None
    if not sponsor_is_china(trial) and "China" not in _site_countries(trial):
        return None, None
    version = fetch_version(fabric, doc["record_id"], doc["version_id"], cutoff)
    return version, in_scope(trial, version.get("facts") or {}, rule)


def _seen_at(doc: dict, default: datetime) -> datetime:
    """When the feed first showed the version (a reread judges "new" as it was then); `default` if unknown."""
    try:
        moment = datetime.fromisoformat(str(doc.get("first_seen_at")).replace("Z", "+00:00"))
    except ValueError:
        return default
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _read_doc(fabric, atlas, doc: dict, diff: dict, run: dict) -> dict | None:
    """One feed item -> its signal; None when Atlas has no such trial, it is out of scope, or has no event."""
    from bioradar.research import upgrades

    counts, rule = run["counts"], run["rule"]
    trial = atlas.trial(doc["record_id"])
    if trial is None and run["reread"]:
        counts["not_in_atlas"] = counts.get("not_in_atlas", 0) + 1
    version, scope = _version_in_scope(fabric, doc, trial, rule, run["cutoff"])
    if scope is None:
        counts["out_of_scope"] = counts.get("out_of_scope", 0) + 1
        return None
    counts["in_scope"] += 1
    counts["in_scope_jiangsu"] = counts.get("in_scope_jiangsu", 0) + (not scope["china_sponsor"])
    first = (
        _first_posted(fabric, doc["record_id"], doc["version_id"], run["cutoff"])
        if not diff.get("from_version_id")
        else None
    )
    result = evaluate(
        trial=trial,
        version=version,
        diff=diff,
        first_posted=first,
        rule=rule,
        mnc_rule=run["mnc_rule"],
        now=_seen_at(doc, run["now"]) if run["reread"] else run["now"],
        atlas=atlas,
        previous_facts=upgrades.previous_loader(fabric, doc, diff, run["cutoff"]),
        first_done=lambda nct, vid=doc["version_id"]: (
            nct in run["firsts"] or upgrades.earlier_first_phase3(nct, vid)
        ),
        scope=scope,
    )
    if result is None:
        return None
    upgrades.count_check(counts, result)
    if upgrades.has_first_phase3(result["events"]):
        run["firsts"].add(doc["record_id"])
    counts["hits"] += 1
    return _signal(rule, doc, diff, trial, version, result)


def _sync_page(atlas, items: list[dict], counts: dict) -> None:
    ids = [d["version_id"] for d in items]
    for i in range(0, len(ids), 20):  # Atlas asks the model per new sponsor; keep each call short
        try:
            atlas.sync_trials(ids[i : i + 20])
        except AtlasError as exc:  # a slow model call; unsynced trials read as out of scope this round
            counts["sync_failed"] = counts.get("sync_failed", 0) + 1
            log.warning("atlas sync failed: %s", exc)


def s1_round(
    fabric,
    atlas,
    *,
    after: int,
    pages: int = 20,
    now: datetime | None = None,
    skip: set | None = None,
    reread: bool = False,
):
    """One pass over the feed after `after`. Returns (signals, new cursor, counts). A reread (M13-R5) does
    not ask Atlas to sync (only trials Atlas already has are read), skips the versions in `skip` (they
    have a signal) and judges "new registration" at the time the feed first showed the version."""
    now = now or datetime.now(UTC)
    run = {
        "rule": rules("s1"),
        "mnc_rule": mnc(),
        "now": now,
        "cutoff": now.isoformat(),
        "reread": reread,
        "firsts": set(),
        "counts": {"versions": 0, "in_scope": 0, "hits": 0},
    }
    signals, cursor = [], after
    for _ in range(pages):
        items, end = fabric.changes(SOURCE, is_demo=False, after=cursor, limit=100)
        if not items:
            break
        cursor = end
        run["counts"]["versions"] += len(items)
        if reread:
            known = [d for d in items if d["version_id"] in (skip or ())]
            run["counts"]["skipped_known"] = run["counts"].get("skipped_known", 0) + len(known)
            items = [d for d in items if d not in known]
        else:
            _sync_page(atlas, items, run["counts"])
        ids = [d["version_id"] for d in items]
        diffs = (
            fabric.registry_changes(SOURCE, ids, is_demo=False, mode=CURRENT, cutoff=run["cutoff"])
            if ids
            else {}
        )
        for doc in items:
            signal = _read_doc(fabric, atlas, doc, diffs.get(doc["version_id"]) or {}, run)
            if signal is not None:
                signals.append(signal)
    return signals, cursor, run["counts"]
