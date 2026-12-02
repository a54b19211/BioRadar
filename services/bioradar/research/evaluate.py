"""Replay evaluation (M33): take a true event, run the detectors on what existed before the Monday after it,
and say whether the event reached that week's brief.

    python -m bioradar.research.evaluate --check-bank | --check-fixtures
    python -m bioradar.research.evaluate --case <id> [--dry-run]
    python -m bioradar.research.evaluate --all [--prospective] [--dry-run]
    python -m bioradar.research.evaluate --report

Runs S1 (trial registry) and S2 (CDE M21 + FDA M23). In --dry-run (Stage 1 preview) mode nothing is written
to PostgreSQL, Atlas, or disk: it verifies pipeline wiring and lists why each case is missing data or rules,
without reporting official judgeable counts or official scores. Nothing here asks a model, nothing here asks
Atlas to sync, and no verdict reads the clock: every date comes from the case and from as_of.
The last line printed is one JSON line."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from bioradar import db
from bioradar.research import detectors, evaluate_s2, s2

ROOT = Path(__file__).resolve().parents[3]
EVAL_DIR = ROOT / "tests" / "eval"
OUT_DIR = "/data/tmp"
RULES_DIR = detectors.RULES_DIR
STAGE1_DISCLAIMER = (
    "阶段 1 预演（双日期未做实，国别/归属仍用当前口径与模型判，"
    "仅验证链路与缺资料原因，不作正式可判题数和正式分数）"
)

KEYS = (
    "id signal event strong_ids event_date date_kind expect_card why rule_basis source_url source_level "
    "pending replay labeled_by labeled_at frozen_after"
).split()
SIGNALS = ("S1", "S2", "S3", "S4")
PENDING = (None, "fixture", "cde", "first_hand")
REPLAY = ("now", "fixture", "needs_cde", "needs_filings", "no_source")
MISS_REASONS = ("no_data", "identity", "out_of_scope", "gate", "no_event", "over_quota", "rule_missing")
MUST_HAVE = ("NCT07687459", "NDA 220425", "NCT07955909")
COUNTRY_TAG = "country"
FIXTURE_SOURCES = ("official_history", "old_backup", "fabric_current", "aact_monthly")
# what the S1 detector reads from a version's facts: the changes it turns into events
DIFF_FIELDS = (
    "status enrollment enrollment_type primary_outcomes primary_completion_date lead_sponsor has_results"
).split()


class BankError(Exception):
    pass


# ---------------------------------------------------------------- the question bank


def ident_key(text) -> str:
    """A strong id as it is compared: upper case, no spaces; an application number keeps its digits only."""
    key = re.sub(r"[\s_]+", "", str(text)).upper()
    match = re.fullmatch(r"(?:NDA|BLA|BL|ANDA)(\d+)", key)
    return match.group(1) if match else key


def ids_of(c: dict, related: bool = False) -> list[str]:
    """The strong ids of a case, flat. The bank writes them as a list, or as {kind: [ids]} (nct, code, ticker,
    ...); a kind ending in _related is a trial looked at alongside, not the case's own."""
    ids = c["strong_ids"]
    if isinstance(ids, dict):
        return [str(i) for k, v in ids.items() if related or not k.endswith("_related") for i in v]
    return [str(i) for i in ids]


def _day(value, name):
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise BankError(f"{name} is not a date: {value}") from exc


def _check_case(c: dict) -> None:
    cid = c.get("id", "?")
    missing = [k for k in KEYS if k not in c]
    if missing:
        raise BankError(f"{cid}: missing keys {missing}")
    if c["signal"] not in SIGNALS:
        raise BankError(f"{cid}: signal {c['signal']}")
    if c["expect_card"] not in (True, False, "disputed"):
        raise BankError(f"{cid}: expect_card must be true, false or disputed")
    if c["pending"] not in PENDING or c["replay"] not in REPLAY:
        raise BankError(f"{cid}: pending or replay out of range")
    if c["source_level"] not in ("first_hand", "second_hand"):
        raise BankError(f"{cid}: source_level")
    if not isinstance(c["strong_ids"], (list, dict)) or not ids_of(c):
        raise BankError(f"{cid}: strong_ids must be a list, or kinds of lists, that is not empty")
    for key in ("rule_basis", "tags"):
        if not isinstance(c.get(key, []), list):
            raise BankError(f"{cid}: {key} must be a list")
    day, frozen = _day(c["event_date"], f"{cid}.event_date"), _day(c["frozen_after"], f"{cid}.frozen_after")
    if day is None and not c["pending"]:
        raise BankError(f"{cid}: no event_date and pending is empty")
    if frozen is not None and not (day and day > frozen):
        raise BankError(f"{cid}: a prospective case's event_date must be later than frozen_after")


def load_bank(path=None) -> tuple[list[dict], str, str | None]:
    """(cases, sha256 of the file, the bank's own version). Anything wrong raises BankError."""
    path = Path(path or EVAL_DIR / "cases.json")
    try:
        raw = path.read_bytes()
        doc = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise BankError(f"cannot read the bank: {exc}") from exc
    cases = doc.get("cases") if isinstance(doc, dict) else None
    if not isinstance(cases, list):
        raise BankError("the bank has no 'cases' list")
    for c in cases:
        for key in ("pending", "frozen_after", "event_date"):
            if c.get(key) == "":  # an empty string and null both mean "not set"
                c[key] = None
        _check_case(c)
    ids = [c["id"] for c in cases]
    if len(set(ids)) != len(ids):
        raise BankError("duplicate case ids")
    return cases, hashlib.sha256(raw).hexdigest(), doc.get("bank_version")


def check_bank(cases: list[dict]) -> dict:
    """The numbers of acceptance A1."""
    # a scored question is any that is not disputed; one still pending counts here and not in the two groups
    scored = [c for c in cases if c["expect_card"] != "disputed"]
    ids = {ident_key(i) for c in cases for i in ids_of(c, True)}
    must = {k: ident_key(k) in ids for k in MUST_HAVE}
    must["taiwan_case"] = any("taiwan" in (c.get("tags") or []) for c in cases)
    out = {
        "cases": len(cases),
        "scored": len(scored),
        "expect_true": sum(c["expect_card"] is True for c in scored),
        "expect_false": sum(c["expect_card"] is False for c in scored),
        "signals_covered": sorted({c["signal"] for c in scored}),
        "must_have": must,
        "no_date_without_pending": sum(1 for c in cases if not c["event_date"] and not c["pending"]),
    }
    problems = []
    if out["scored"] < 20 or out["expect_true"] < 8 or out["expect_false"] < 8:
        problems.append("scored cases: need 20, and 8 of each answer")
    if out["signals_covered"] != list(SIGNALS):
        problems.append("every signal needs a scored case")
    problems += [f"missing must-have case {k}" for k, ok in must.items() if not ok]
    return {**out, "problems": problems}


def case_print(c: dict) -> dict:
    """What a later run compares an old case by: its tags, event date and strong ids (append-only bank)."""
    return {
        "tags": sorted(c.get("tags") or []),
        "event_date": c["event_date"],
        "strong_ids": sorted(ident_key(i) for i in ids_of(c, True)),
    }


# ---------------------------------------------------------------- dates


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def as_of_of(c: dict) -> date:
    """The first Monday after the event (after event + 14 days for S4, which waits two weeks)."""
    day = date.fromisoformat(c["event_date"])
    if c["signal"] == "S4":
        day += timedelta(days=14)
    return monday_of(day) + timedelta(days=7)


def target_week(c: dict) -> date:
    return monday_of(date.fromisoformat(c["event_date"]))


def _at(day: date) -> datetime:
    """as_of as the instant the rules call 'now' (midnight Beijing time)."""
    return datetime(day.year, day.month, day.day, tzinfo=detectors.BEIJING)


# ---------------------------------------------------------------- fixtures: hand-copied old versions

STAMPS = {
    "official_history": ("copied_by", "copied_at", "version_no", "last_update_post_date"),
    "old_backup": ("copied_by", "copied_at", "collected_at", "last_update_post_date"),
    # monthly AACT archive (CTTI): month precision, the change happened between two archived months
    "aact_monthly": ("copied_by", "copied_at", "archive_month", "last_update_post_date"),
    # the same version as the one in the old backup (same update-posted date), read from Fabric's current copy
    "fabric_current": ("copied_by", "copied_at", "last_update_post_date"),
}


def load_fixture(nct: str, root=None) -> dict | None:
    """{'before': ..., 'after': ...} of tests/eval/fixtures/<nct>/, or None when either file is not there."""
    folder = Path(root or EVAL_DIR / "fixtures") / nct
    try:
        return {
            side: json.loads((folder / f"{side}.json").read_text(encoding="utf-8"))
            for side in ("before", "after")
        }
    except (OSError, ValueError):
        return None


def fixture_problems(fx: dict) -> list[str]:
    """What a fixture lacks: its source, and the four stamps that source needs (A4)."""
    out = []
    for side, f in fx.items():
        stamps = STAMPS.get(f.get("source"))
        if stamps is None:
            out.append(f"{side}: source must be one of {FIXTURE_SOURCES}")
            continue
        out += [f"{side}: {k} is empty" for k in stamps if f.get(k) in (None, "")]
        if not isinstance(f.get("facts"), dict):
            out.append(f"{side}: facts is missing")
    return out


def check_fixtures(cases: list[dict], root=None) -> dict:
    """Acceptance A4: every fixture folder is complete; every replay=fixture case has its files."""
    base = Path(root or EVAL_DIR / "fixtures")
    folders = sorted(p.name for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
    bad = {}
    for nct in folders:
        fx = load_fixture(nct, base)
        problems = fixture_problems(fx) if fx else ["before.json or after.json is not there"]
        if problems:
            bad[nct] = problems
    wanted = [c for c in cases if c["replay"] == "fixture"]
    have = [c["id"] for c in wanted if any(i in folders and i not in bad for i in _ncts(c))]
    return {
        "fixture_dirs": len(folders),
        "complete": len(folders) - len(bad),
        "incomplete": bad,
        "cases_fixture": len(wanted),
        "cases_fixture_with_files": len(have),
    }


def _ncts(c) -> list[str]:
    return [i.upper() for i in ids_of(c) if i.upper().startswith("NCT")]


def _canon(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _parse_date(value):
    parts = str(value).split("-") if isinstance(value, str) else []
    try:
        if len(parts) == 3:
            return date(int(parts[0]), int(parts[1]), int(parts[2])), "day"
        if len(parts) == 2:
            return date(int(parts[0]), int(parts[1]), 1), "month"
    except ValueError:
        pass
    return None, None


def _date_detail(old, new) -> dict:
    """Same reading as Fabric's registry diff: a month alone counts as its first day."""
    (a, pa), (b, pb) = _parse_date(old), _parse_date(new)
    if not (a and b):
        return {}
    days = (b - a).days
    return {
        "days": days,
        "precision": "day" if pa == pb == "day" else "month",
        "direction": "later" if days > 0 else "earlier" if days < 0 else "same_at_precision",
    }


def _names(items) -> list[str]:
    out = []
    for item in items if isinstance(items, list) else []:
        name = (
            item if isinstance(item, str) else (item.get("name") or item.get("measure") or item.get("label"))
        )
        if name:
            out.append(str(name))
    return out


def _detail(key, old, new) -> dict:
    if key == "primary_completion_date":
        return _date_detail(old, new)
    if key == "primary_outcomes":
        before, after = _names(old), _names(new)
        added, removed = [x for x in after if x not in before], [x for x in before if x not in after]
        return (
            {"added": added, "removed": removed} if added or removed else {"same_names_content_changed": True}
        )
    if key == "enrollment" and isinstance(old, int) and isinstance(new, int):
        return {"delta": new - old}
    return {}


def _stored(facts: dict, key: str) -> dict:
    return {"present": True, "value": facts[key]} if key in facts else {"present": False}


def fixture_diff(before: dict, after: dict) -> dict:
    """The difference of two hand-copied versions, in the shape of Fabric's registry diff, for the fields the
    S1 events read. A field copied on one side only is not a change (it is a gap in the copy), so it is left
    out; the author copies a field on both sides or on neither."""
    changes = []
    for key in DIFF_FIELDS:
        if key not in before or key not in after or _canon(before[key]) == _canon(after[key]):
            continue
        changes.append(
            {
                "field": key,
                "material": True,
                "old_value": _stored(before, key),
                "new_value": _stored(after, key),
                "detail": _detail(key, before[key], after[key]),
            }
        )
    return {"from_version_id": "fixture:before", "changes": changes}


# ---------------------------------------------------------------- sources of the S1 replay


class Sources:
    """Read-only Fabric and Atlas lookups for S1 and S2 replay. Atlas is never asked to sync (that asks a
    model); read_only_atlas defaults to True in Stage 1 so first_phase3 reads only cached claims and never
    writes to Atlas (pass read_only_atlas=False explicitly only when full live lookup is intended)."""

    def __init__(self, fabric, atlas, cutoff: str, *, read_only_atlas: bool = True):
        self.fabric = fabric
        self.atlas = evaluate_s2.ReadOnlyAtlas(atlas) if (read_only_atlas and atlas is not None) else atlas
        self.cutoff = cutoff
        self._s2_cache: dict[tuple, list[dict]] = {}
        self._recall_index: dict[str, dict[str, list[dict]]] = {}
        self._country_cache: dict[str, dict] = {}

    def version(self, nct):
        data = self.fabric._get(
            "/api/fabric/records",
            {
                "source_id": detectors.SOURCE,
                "is_demo": "false",
                "mode": "current",
                "cutoff": self.cutoff,
                "source_record_ids": nct,
                "limit": 1,
            },
        )
        items = data.get("items") or []
        return items[0] if items else None

    def diff(self, version):
        vid = version["version_id"]
        found = self.fabric.registry_changes(
            detectors.SOURCE, [vid], is_demo=False, mode="current", cutoff=self.cutoff
        )
        return found.get(vid) or {}

    def history(self, nct):
        """The trial's older versions from AACT's monthly archives, read through Fabric (M65)."""
        return self.fabric.registry_history([nct]).get(nct) or {}

    def first_posted(self, version):
        return detectors._first_posted(
            self.fabric, version["source_record_id"], version["version_id"], self.cutoff
        )

    def trial(self, nct):
        return self.atlas.trial(nct)

    def s2_records(self, source_id: str, terms: list[str], cutoff: str) -> list[dict]:
        """Matching S2 records from Fabric at cutoff. Large recall source is indexed once per cutoff."""
        if source_id == evaluate_s2.FDA_RECALL_SOURCE:
            idx = self._recall_index.get(cutoff)
            if idx is None:
                idx = evaluate_s2.build_recall_index(self.fabric, cutoff, ident_key)
                self._recall_index[cutoff] = idx
            seen, out = set(), []
            for term in terms:
                for v in idx.get(ident_key(term), []):
                    if v["version_id"] not in seen:
                        seen.add(v["version_id"])
                        out.append(v)
            return out
        key = (source_id, tuple(terms), cutoff)
        if key not in self._s2_cache:
            self._s2_cache[key] = evaluate_s2.fetch_records(self.fabric, source_id, terms, cutoff)
        return self._s2_cache[key]

    def s2_diffs(self, source_id: str, version_ids: list[str], cutoff: str) -> dict:
        if not version_ids:
            return {}
        return self.fabric.version_differences(
            source_id, version_ids, is_demo=False, mode="current", cutoff=cutoff
        )

    def company_countries(self, names: list[str]) -> list[dict]:
        clean = [n for n in names if n]
        missing = [n for n in clean if n not in self._country_cache]
        if missing and self.atlas is not None:
            for row in self.atlas.company_countries(missing) or []:
                if row.get("name"):
                    self._country_cache[row["name"]] = row
                if row.get("name_norm"):
                    self._country_cache[row["name_norm"]] = row
        out, seen = [], set()
        for n in clean:
            row = self._country_cache.get(n) or self._country_cache.get(evaluate_s2.s2_fda.norm_org(n))
            if row and row.get("name_norm") not in seen:
                seen.add(row.get("name_norm"))
                out.append(row)
        return out


def _updated(version) -> date | None:
    stamp = (version.get("source_updated_at") or {}).get("value")
    return _parse_date(stamp)[0] if stamp else None


def _unjudged(reason) -> dict:
    return {"state": "unjudged", "reason": reason}


def _fixture_material(c, nct, root) -> dict:
    fx = load_fixture(nct, root)
    if fx is None or fixture_problems(fx):
        return _unjudged("no_data")
    before, after = fx["before"], fx["after"]
    human = after.get("sponsor_country")
    if COUNTRY_TAG in (c.get("tags") or []) and not (human and after.get("country_source")):
        return _unjudged(
            "no_data"
        )  # the answer turns on the country: a person must write it, with its source
    facts = after["facts"]
    trial = None
    if human:
        trial = {
            "sponsor": {
                "country": human,
                "country_method": "human",
                "china": str(human).strip().upper() in ("CN", "CHN", "CHINA"),  # the person wrote the country
            },
            "phase": facts.get("phase") or [],
        }
    return {
        "state": "ok",
        "via": "fixture",
        "fixture_source": after["source"],
        "version": {"facts": facts, "source_updated_at": {"value": after["last_update_post_date"]}},
        "diff": fixture_diff(before.get("facts") or {}, facts),
        "first_posted": None,
        "event_day": date.fromisoformat(after["last_update_post_date"]),
        "trial": trial,
        "substitute": False,
    }


def _history_facts(row: dict) -> dict:
    """An archived version's tracked items, written like the facts of a fixture or of Fabric's current version."""
    f = dict(row.get("facts") or {})
    sponsor = f.pop("lead_sponsor", None)
    out = {k: v for k, v in f.items() if v not in (None, [], "")}
    if sponsor:
        out["lead_sponsor"] = {"name": sponsor}
    return out


def _created(row: dict) -> date | None:
    return _parse_date(str(row.get("snapshot_created_at") or "")[:10])[0]


def _align_dates(before: dict, after: dict) -> dict:
    """An archive writes the primary completion date to the day, the current version sometimes to the month:
    the same month is not a change."""
    b, a = before.get("primary_completion_date"), after.get("primary_completion_date")
    if isinstance(b, str) and isinstance(a, str) and len(a) == 7 and b[:7] == a:
        return {**before, "primary_completion_date": a}
    return before


def _human_country(c) -> tuple[str | None, str | None]:
    given = c.get("sponsor_country") or {}
    return given.get("country"), given.get("source")


def _history_material(c, nct, src) -> dict:
    """The event of a case read from older versions (M65): the version before the event is the last archived
    one taken before the event day, the version after it the first archived one taken on or after that day, or,
    when there is none, Fabric's current version. The archive is by month: the change happened between two
    archived months; the event day is the one the bank states."""
    if c.get("event_date") in (None, ""):
        return _unjudged("no_data")
    day = date.fromisoformat(c["event_date"])
    versions = [r for r in (src.history(nct).get("versions") or []) if _created(r)]
    versions.sort(key=_created)
    before = [r for r in versions if _created(r) < day]
    if not before:
        return _unjudged("no_data")
    later = [r for r in versions if _created(r) >= day]
    current = src.version(nct)
    now_facts = dict((current or {}).get("facts") or {})
    if later:
        after_facts, via = _history_facts(later[0]), "aact_monthly"
    else:
        if current is None:
            return _unjudged("no_data")
        after_facts, via = dict(now_facts), "aact_monthly+fabric_current"
    before_facts = _align_dates(_history_facts(before[-1]), after_facts)
    if via == "aact_monthly":
        # an archive keeps only the tracked items; what the gate reads (drug or not, industry sponsor) does not change
        # between versions, so it is taken from Fabric's current version, on both sides alike
        for side in (before_facts, after_facts):
            for key, value in now_facts.items():
                if key not in DIFF_FIELDS:
                    side.setdefault(key, value)
            mine, theirs = side.get("lead_sponsor") or {}, now_facts.get("lead_sponsor") or {}
            if mine.get("name") and mine.get("name") == theirs.get("name"):
                side["lead_sponsor"] = theirs
    country, source = _human_country(c)
    if COUNTRY_TAG in (c.get("tags") or []) and not (country and source):
        return _unjudged("no_data")  # the answer turns on the country: a person must write it, with its source
    trial = None
    if country:
        trial = {
            "sponsor": {
                "country": country,
                "country_method": "human",
                "china": str(country).strip().upper() in ("CN", "CHN", "CHINA"),
            },
            "phase": after_facts.get("phase") or [],
        }
    return {
        "state": "ok",
        "via": "history",
        "fixture_source": via,
        "version": {"facts": after_facts, "source_updated_at": {"value": day.isoformat()}},
        "diff": fixture_diff(before_facts, after_facts),
        "first_posted": None,
        "event_day": day,
        "trial": trial,
        "substitute": False,
    }


def _fabric_material(nct, as_of, src) -> dict:
    version = src.version(nct)
    if version is None:
        return _unjudged("no_data")
    updated = _updated(version)
    if updated is not None and updated <= as_of:
        diff = src.diff(version)
        if diff.get("state") not in ("processed", "first_adoption"):
            return _unjudged("no_data")
        first = None if diff.get("from_version_id") else src.first_posted(version)
        return _ok_fabric(version, diff, first, updated, False)
    # the version here is newer than as_of: it may stand in for the first version of a new registration
    first = src.first_posted(version)
    posted = _parse_date(first)[0] if first else None
    if posted is None or posted > as_of:
        return _unjudged("no_data")
    return _ok_fabric(version, {}, first, posted, True)


def _ok_fabric(version, diff, first, event_day, substitute) -> dict:
    return {
        "state": "ok",
        "via": "fabric_current_substitute" if substitute else "fabric",
        "version": version,
        "diff": diff,
        "first_posted": first,
        "event_day": event_day,
        "trial": None,
        "substitute": substitute,
    }


def load_material(c, as_of, src, root=None) -> dict:
    ncts = _ncts(c)
    if not ncts:
        return _unjudged("identity")
    nct = ncts[0]
    if c["replay"] != "fixture":
        m = _fabric_material(nct, as_of, src)
    elif root is not None:  # a folder of hand-copied versions: only the tests give one
        m = _fixture_material(c, nct, root)
    else:  # the real replay reads older versions through Fabric (M65)
        m = _history_material(c, nct, src)
    if m["state"] != "ok":
        return m
    if m["trial"] is None:  # the country is Atlas's, read as it is now (a model's answer: flagged)
        m["trial"] = src.trial(nct)
        m["used_model_country"] = bool(
            m["trial"] and (m["trial"].get("sponsor") or {}).get("country_method") == "model"
        )
    else:
        m["used_model_country"] = False
    if m["trial"] and not m["trial"].get("phase"):
        m["trial"] = {**m["trial"], "phase": (m["version"].get("facts") or {}).get("phase") or []}
    return m


# ---------------------------------------------------------------- the S1 decision


def _gate_gaps(gate: dict) -> list[str]:
    gaps = [k for k in ("is_drug", "industry") if not gate.get(k)]
    return gaps + ([] if gate.get("weights") else ["weights"])


def _is_fp3_uncached(nct, atlas, res) -> bool:
    ro_miss = bool(
        nct and isinstance(atlas, evaluate_s2.ReadOnlyAtlas) and atlas.had_first_phase3_miss(nct)
    )
    return ro_miss or bool(res and res.get("upgrade_check") == "failed")


def decide(c, m, as_of: date, rule, mnc, atlas=None, first_done=None) -> dict:
    """Would the S1 rules have put this event in the brief of the week it happened in, looking from as_of?"""
    if m["trial"] is None:
        return {"pushed": False, "miss": "identity"}
    if not detectors.in_scope(m["trial"], (m["version"] or {}).get("facts") or {}, rule):
        return {"pushed": False, "miss": "out_of_scope"}
    nct = (_ncts(c) or [None])[0]
    res = detectors.evaluate(
        trial={"nct": nct, **m["trial"]},
        version=m["version"],
        diff=m["diff"],
        first_posted=m["first_posted"],
        rule=rule,
        mnc_rule=mnc,
        now=_at(as_of),
        atlas=atlas,  # as online: Atlas answers first_phase3 (M12); replay does not read InsightSignal
        first_done=first_done,
    )
    extra = {"first_phase3_uncached": True} if _is_fp3_uncached(nct, atlas, res) else {}
    if (
        res is not None
        and m["substitute"]
        and not any(e["kind"] == "new_registration" for e in res["events"])
    ):
        return {"unjudged": "no_data"}  # a later version stands in only for a new registration
    if res is None or res["disposition"] == "ledger":
        return {
            "pushed": False,
            "miss": "no_event",
            "events": [e["kind"] for e in (res or {}).get("events", [])],
            **extra,
        }
    week = target_week(c)
    if not week <= m["event_day"] < week + timedelta(days=7):
        return {"pushed": False, "miss": "no_event", "note": "event outside the case's week"}
    out = {
        "events": [e["kind"] for e in res["events"]],
        "gate": res["gate"],
        "order_key": res["order_key"],
        **extra,
    }
    if res["disposition"] == "listed":
        return {**out, "pushed": False, "miss": "gate", "gate_gaps": _gate_gaps(res["gate"])}
    return {**out, "pushed": True}


def run_s1(c, as_of, src, root) -> dict:
    rule, mnc = detectors.rules("s1"), detectors.mnc()
    m = load_material(c, as_of, src, root)
    if m["state"] != "ok":
        return {"unjudged": m["reason"]}
    atlas = getattr(src, "atlas", None)
    first_done = getattr(src, "first_done", None)
    d = decide(c, m, as_of, rule, mnc, atlas, first_done)
    if "unjudged" in d:
        return d
    d.update(via=m["via"], used_model_country=m["used_model_country"], event_day=m["event_day"].isoformat())
    if m.get("fixture_source"):
        d["fixture_source"] = m["fixture_source"]
    if not d["pushed"] and c["expect_card"] is True:
        later = decide(c, m, as_of + timedelta(days=7), rule, mnc, atlas, first_done)
        d["late"] = bool(later.get("pushed"))
    return d


RUNNERS = {"S1": run_s1, "S2": evaluate_s2.run_s2}

# a module counts as connected when its rules file (or the key a later module adds) is in the repository
MODULE_PROBES = {
    "M1": lambda r: True,
    "M4": lambda r: True,
    "M11": lambda r: True,  # first-phase-3 uplift: M12 rules are in the repository
    "M12": lambda r: "first_phase3" in str(r("s1")),  # M12 adds the first_phase3 upgrade rule to s1.json
    "M21": lambda r: (RULES_DIR / "s2.json").exists(),
    "M23": lambda r: (RULES_DIR / "s2.json").exists() and "fda" in (r("s2") or {}),
    "M30": lambda r: (RULES_DIR / "s3.json").exists(),
    "M31": lambda r: (RULES_DIR / "s4.json").exists(),
}


def modules_missing(c) -> list[str]:
    return [m for m in c["rule_basis"] if not MODULE_PROBES.get(m, lambda r: False)(detectors.rules)]


# ---------------------------------------------------------------- one case, one verdict


def _verdict(out: dict) -> str:
    if out.get("rule_missing"):
        return "rule_missing"
    if "unjudged" in out:
        return "unjudged"
    return "pushed" if out["pushed"] else "not_pushed"


def _bucket(c, verdict: str) -> str:
    """Where the case counts. Disputed and pending cases are run but never enter the two groups."""
    if c["expect_card"] == "disputed":
        return "disputed"
    if c["pending"]:
        return "pending"
    kinds = {"rule_missing": "rule_missing", "unjudged": "unjudged", "unrecognized": "unrecognized"}
    return kinds.get(verdict, "scored")


def _outcome(c, as_of, src, root) -> dict:
    """What the case's runner says, or why there is nothing to say yet."""
    missing, runner = modules_missing(c), RUNNERS.get(c["signal"])
    # an empty rule_basis says no module would push this kind of event: the replay column decides
    if as_of is None:  # no event date yet (the case is still pending)
        return {"unjudged": "no_data"}
    if missing or (runner is None and c["rule_basis"]):
        return {"rule_missing": True, "missing_modules": missing or [f"runner:{c['signal']}"]}
    if c["replay"] not in ("now", "fixture"):
        return {"unjudged": "no_data"}  # waiting for a source (CDE, filings) or none exists
    if runner is None:
        return {"rule_missing": True, "missing_modules": [f"runner:{c['signal']}"]}
    return runner(c, as_of, src, root)


def _explain(rec: dict, c, verdict: str, out: dict) -> None:
    """The reason fields of the record that go with its verdict."""
    if verdict == "rule_missing":
        rec["miss_reason"], rec["missing_modules"] = "rule_missing", out["missing_modules"]
    elif verdict == "unjudged":
        rec["unjudged_reason"] = out["unjudged"]
    elif verdict == "unrecognized":
        rec["not_pushed_because"] = "identity"
    elif verdict == "not_pushed":
        rec["not_pushed_because"] = out["miss"]
        if c["expect_card"] is True:
            rec["miss_reason"] = out["miss"]
            rec["late"] = bool(out.get("late"))
            rec["gate_gaps"] = out.get("gate_gaps")
    elif c["expect_card"] is False:
        rec["pushed_by"] = {"events": out.get("events"), "weights": (out.get("gate") or {}).get("weights")}


def judge(c, src, root=None) -> dict:
    """The verdict on one case. Nothing here reads the clock."""
    as_of = as_of_of(c) if c["event_date"] is not None else None
    out = _outcome(c, as_of, src, root)
    verdict = _verdict(out)
    if verdict == "not_pushed" and out["miss"] == "identity" and c["expect_card"] is False:
        verdict = "unrecognized"  # Atlas does not know the id: "not pushed" here is not a right answer
    rec = {
        "id": c["id"],
        "signal": c["signal"],
        "expect_card": c["expect_card"],
        "verdict": verdict,
        "bucket": _bucket(c, verdict),
        "as_of": as_of.isoformat() if as_of else None,
        "target_week": target_week(c).isoformat() if as_of else None,
        "frozen_after": c["frozen_after"],
        **{
            k: out[k]
            for k in (
                "via",
                "fixture_source",
                "used_model_country",
                "events",
                "order_key",
                "event_day",
                "s2_source",
                "s2_list",
                "s2_disposition",
                "country_info",
                "native_blocked",
                "first_phase3_uncached",
            )
            if k in out
        },
    }
    _explain(rec, c, verdict, out)
    return rec


def apply_quota(records: list[dict], per_week: int, signal: str = "S1") -> None:
    """The weekly quota, simulated among the bank's own cases only (Fabric's other signals of that week
    are not replayed): over the quota, the later ones in the fixed order become over_quota."""
    weeks: dict[str, list[dict]] = {}
    for r in records:
        if r["signal"] == signal and r["verdict"] == "pushed":
            weeks.setdefault(r["target_week"], []).append(r)
    for rows in weeks.values():
        rows.sort(key=lambda r: r["id"])  # the fixed order: tags, then newer event first, then id
        rows.sort(key=lambda r: r["event_day"], reverse=True)
        rows.sort(key=lambda r: r["order_key"])
        for r in rows[per_week:]:
            r.update(verdict="not_pushed", not_pushed_because="over_quota", quota_assessed="bank_only")
            if r["expect_card"] is True:
                r.update(miss_reason="over_quota", late=False, gate_gaps=None)
            r.pop("pushed_by", None)


# ---------------------------------------------------------------- the numbers


def _group(rows: list[dict]) -> dict:
    return {"pushed": sum(r["verdict"] == "pushed" for r in rows), "judgeable": len(rows)}


def _by_signal(scored: list[dict]) -> dict:
    per = {}
    for s in SIGNALS:
        mine = [r for r in scored if r["signal"] == s]
        per[s] = {
            "should_push": _group([r for r in mine if r["expect_card"] is True]),
            "should_not_push": _group([r for r in mine if r["expect_card"] is False]),
        }
    return per


def _misses(scored: list[dict]) -> list[dict]:
    keys = ("id", "signal", "miss_reason", "gate_gaps", "late")
    return [
        {k: r.get(k) for k in keys} for r in scored if r["expect_card"] is True and r["verdict"] != "pushed"
    ]


def _false_pushes(scored: list[dict]) -> list[dict]:
    return [
        {"id": r["id"], "signal": r["signal"], **r["pushed_by"]}
        for r in scored
        if r["expect_card"] is False and r["verdict"] == "pushed"
    ]


def tally(records: list[dict]) -> dict:
    """Two groups per signal, never merged into one score; the singled-out kinds listed by case."""
    scored = [r for r in records if r["bucket"] == "scored"]
    kinds = ("unjudged", "unrecognized", "pending", "rule_missing", "disputed")
    single = {b: [r["id"] for r in records if r["bucket"] == b] for b in kinds}
    return {
        "by_signal": _by_signal(scored),
        "single": single,
        "single_counts": {b: len(v) for b, v in single.items()},
        "late": [r["id"] for r in scored if r.get("late")],
        "current_substitute": [r["id"] for r in records if r.get("via") == "fabric_current_substitute"],
        "misses": _misses(scored),
        "false_pushes": _false_pushes(scored),
    }


def _has_key(obj, names=("score", "total")) -> bool:
    if isinstance(obj, dict):
        return any(k in names or _has_key(v, names) for k, v in obj.items())
    return isinstance(obj, list) and any(_has_key(v, names) for v in obj)


# ---------------------------------------------------------------- freeze, official, practice


def rules_versions(rules_dir=None) -> dict:
    out = {}
    for p in sorted(Path(rules_dir or RULES_DIR).glob("*.json")):
        raw = p.read_bytes()
        out[p.name] = json.loads(raw).get("version") or hashlib.sha256(raw).hexdigest()[:12]
    return out


def git_state() -> tuple[str, bool]:
    """(commit, working tree has changes that are not committed)."""

    def run(*args):
        return subprocess.run(
            ["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True
        ).stdout

    try:
        return run("rev-parse", "HEAD").strip(), bool(run("status", "--porcelain").strip())
    except (OSError, subprocess.CalledProcessError):
        return "unknown", True


def judge_official(sess, *, mode, bank_sha, rules_key, prints, dirty) -> tuple[bool, list[str], bool]:
    """(official, why not, practice). Only the first run of a bank on a set of rules counts; a changed old
    case or a dirty tree takes that away. Practice: the rules differ from those of the very first run."""
    runs = list(
        sess.scalars(
            select(db.EvalRun)
            .where(db.EvalRun.mode.in_(("all", "prospective")))
            .order_by(db.EvalRun.created_at)
        )
    )
    why = ["uncommitted changes"] if dirty else []
    if any(
        r.official and r.mode == mode and r.bank_sha256 == bank_sha and r.rules_key == rules_key for r in runs
    ):
        why.append("not the first run on this bank and these rules")
    last = next((r for r in reversed(runs) if r.official and r.mode == mode), None)
    if last is not None:
        changed = sorted(i for i, p in (last.case_prints or {}).items() if prints.get(i) != p)
        if changed:
            why.append(f"old cases changed or gone: {changed}")
    first = next((r for r in runs if r.mode == "all"), None)
    return not why, why, first is not None and first.rules_key != rules_key


# ---------------------------------------------------------------- the run


def _apply_quotas(records: list[dict]) -> None:
    apply_quota(records, detectors.rules("s1")["quota"]["cards_per_week"], signal="S1")
    if (RULES_DIR / "s2.json").exists():
        apply_quota(records, s2.rules()["quota"]["cards_per_week"], signal="S2")


def _build_result(
    *, started, mode, bank_sha, bank_version, rules, commit, dirty, official, why, practice, records, numbers,
    preview: bool,
) -> dict:
    out = {
        "run_started": started,
        "mode": mode,
        "bank_sha256": bank_sha,
        "bank_version": bank_version,
        "rules": rules,
        "commit": commit,
        "dirty": dirty,
        "official": official,
        "not_official_because": why,
        "practice": practice,
        "cases": records,
        "tally": numbers,
        "over_quota_assessed": "bank_only",
    }
    if preview:
        out["preview"] = True
        out["official_tally_disabled"] = True
        out["stage1_disclaimer"] = STAGE1_DISCLAIMER
        out["tally"] = {
            "disabled_in_preview": True,
            "reason": STAGE1_DISCLAIMER,
            "current_substitute": numbers["current_substitute"],
        }
    return out


def run_all(
    cases, src, *, mode, bank_sha, bank_version, root=None, git=git_state, dry_run: bool = False
) -> dict:
    """Run the chosen cases. With dry_run=True (Stage 1 preview), writes nothing to DB or disk."""
    started = datetime.now(UTC).isoformat()  # only written down, never read by a verdict
    commit, dirty = git()
    rules = rules_versions()
    rules_key = hashlib.sha256(_canon(rules).encode()).hexdigest()
    prints = {c["id"]: case_print(c) for c in cases}
    chosen = [c for c in cases if bool(c["frozen_after"]) == (mode == "prospective")]
    records = [judge(c, src, root) for c in chosen]
    _apply_quotas(records)
    numbers = tally(records)
    if dry_run:
        why = ["stage1_dry_run_only"] + (["uncommitted changes"] if dirty else [])
        for r in records:
            r["practice"] = False
        return _build_result(
            started=started, mode=mode, bank_sha=bank_sha, bank_version=bank_version, rules=rules,
            commit=commit, dirty=dirty, official=False, why=why, practice=False, records=records,
            numbers=numbers, preview=True,
        )
    with db.session() as s:
        official, why, practice = judge_official(
            s, mode=mode, bank_sha=bank_sha, rules_key=rules_key, prints=prints, dirty=dirty
        )
        for r in records:
            r["practice"] = bool(practice and not r["frozen_after"])
        result = _build_result(
            started=started, mode=mode, bank_sha=bank_sha, bank_version=bank_version, rules=rules,
            commit=commit, dirty=dirty, official=official, why=why, practice=practice, records=records,
            numbers=numbers, preview=False,
        )
        s.add(
            db.EvalRun(
                mode=mode,
                bank_sha256=bank_sha,
                rules=rules,
                rules_key=rules_key,
                commit=commit,
                dirty=dirty,
                official=official,
                practice=practice,
                case_prints=prints,
                result=result,
            )
        )
    out = Path(OUT_DIR) / f"eval-{rules.get('s1.json', 'norules')}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    result["file"] = str(out)
    return result


def _signal_pipeline(rows: list[dict]) -> dict:
    per = {}
    for s in SIGNALS:
        mine = [r for r in rows if r["signal"] == s]
        per[s] = {
            "cases": len(mine),
            "pipeline_ran": sum(r["verdict"] in ("pushed", "not_pushed") for r in mine),
            "rule_missing": sum(r["verdict"] == "rule_missing" for r in mine),
            "unjudged": sum(r["verdict"] == "unjudged" for r in mine),
        }
    return per


def _preview_diagnostics(rows: list[dict]) -> dict:
    return {
        "disclaimer": STAGE1_DISCLAIMER,
        "by_signal_pipeline": _signal_pipeline(rows),
        "by_verdict": {
            v: sum(r["verdict"] == v for r in rows)
            for v in ("pushed", "not_pushed", "unjudged", "rule_missing", "unrecognized")
        },
        "current_substitute": [r["id"] for r in rows if r.get("via") == "fabric_current_substitute"],
        "model_country": [r["id"] for r in rows if r.get("used_model_country")],
        "native_blocked": {r["id"]: r["native_blocked"] for r in rows if r.get("native_blocked")},
        "first_phase3_uncached": [r["id"] for r in rows if r.get("first_phase3_uncached")],
    }


def _preview_summary(result: dict) -> dict:
    """Machine-readable Stage 1 preview summary: omits scored/missed fields so it cannot be misread."""
    rows = result["cases"]
    diag = _preview_diagnostics(rows)
    return {
        "mode": result["mode"],
        "preview": True,
        "official": False,
        "official_tally_disabled": True,
        "stage1_disclaimer": result.get("stage1_disclaimer") or STAGE1_DISCLAIMER,
        "cases": len(rows),
        "with_verdict": sum(bool(r["verdict"]) for r in rows),
        "has_score_key": _has_key(result),
        "rules_version": result["rules"].get("s1.json"),
        "s2_rules_version": result["rules"].get("s2.json"),
        "commit": result["commit"],
        "bank_sha256": result["bank_sha256"],
        "not_official_because": result["not_official_because"],
        "practice": False,
        "current_substitute": diag["current_substitute"],
        "file": result.get("file"),
        "stage1_diagnostics": diag,
    }


def summary(result: dict) -> dict:
    """The last line printed: the numbers of acceptance A2, A5, A6 (or guarded preview JSON in Stage 1)."""
    if result.get("preview"):
        return _preview_summary(result)
    rows, t = result["cases"], result["tally"]
    misses = t["misses"]
    return {
        "mode": result["mode"],
        "cases": len(rows),
        "with_verdict": sum(bool(r["verdict"]) for r in rows),
        "has_score_key": _has_key(result),
        "rules_version": result["rules"].get("s1.json"),
        "s2_rules_version": result["rules"].get("s2.json"),
        "commit": result["commit"],
        "bank_sha256": result["bank_sha256"],
        "official": result["official"],
        "not_official_because": result["not_official_because"],
        "practice": result["practice"],
        "buckets": {
            b: sum(r["bucket"] == b for r in rows)
            for b in ("scored", "unjudged", "unrecognized", "pending", "rule_missing", "disputed")
        },
        "pending": {"in_result": t["single_counts"]["pending"], "in_tally": 0},
        "disputed": {"in_result": t["single_counts"]["disputed"], "in_tally": 0},
        "missed": len(misses),
        "missed_with_reason": sum(m["miss_reason"] in MISS_REASONS for m in misses),
        "miss_reasons": {k: sum(m["miss_reason"] == k for m in misses) for k in MISS_REASONS},
        "current_substitute": t["current_substitute"],
        "file": result.get("file"),
    }


def _preview_report_lines(result: dict) -> list[str]:
    """Stage 1 preview report: pipeline verification & gap inventory only, no official score wording."""
    rows = result["cases"]
    diag = _preview_diagnostics(rows)
    lines = [
        f"【阶段 1 预演】{result.get('stage1_disclaimer') or STAGE1_DISCLAIMER}",
        f"规则版本 S1={result['rules'].get('s1.json')} S2={result['rules'].get('s2.json')}；"
        f"提交 {result['commit'][:10]}；题库 {result['bank_sha256'][:12]}；非正式只读预演",
    ]
    for s in SIGNALS:
        mine = [r for r in rows if r["signal"] == s]
        ran = sum(r["verdict"] in ("pushed", "not_pushed") for r in mine)
        rm = sum(r["verdict"] == "rule_missing" for r in mine)
        uj = sum(r["verdict"] == "unjudged" for r in mine)
        lines.append(
            f"{s} 链路摸底：共 {len(mine)} 题，跑通链路 {ran} 题，规则未接入 {rm} 题，缺资料 {uj} 题"
        )
    if diag["current_substitute"]:
        lines.append(f"使用现行库原件替代历史版本：{', '.join(diag['current_substitute'])}")
    if diag["model_country"]:
        lines.append(f"依赖模型判国别（未人核）：{', '.join(diag['model_country'])}")
    if diag["native_blocked"]:
        lines.append(f"真实首次采集日会被首次灌库/窗口拦截：{len(diag['native_blocked'])} 题")
    if diag["first_phase3_uncached"]:
        lines.append(f"只读保护跳过未缓存 first_phase3：{', '.join(diag['first_phase3_uncached'])}")
    lines.append("注：阶段 1 仅验证链路与缺资料归因，正式可判题数与正式回放成绩待阶段 2 双日期做实后再报。")
    return lines


def report_lines(result: dict) -> list[str]:
    """Acceptance A8: the two groups per signal, the singled-out counts, where the misses went."""
    if result.get("preview"):
        return _preview_report_lines(result)
    t = result["tally"]
    lines = [
        f"规则版本 {result['rules'].get('s1.json')}；提交 {result['commit'][:10]}；"
        f"题库 {result['bank_sha256'][:12]}；"
        f"{'正式' if result['official'] else '非正式'}{'；练习题' if result['practice'] else ''}"
    ]
    for s, g in t["by_signal"].items():
        a, b = g["should_push"], g["should_not_push"]
        lines.append(
            f"{s}：该推 {a['judgeable']} 道里推上来 {a['pushed']} 道；"
            f"不该推 {b['judgeable']} 道里推上来 {b['pushed']} 道"
        )
    lines.append(
        "单列："
        + "、".join(f"{k} {n} 道" for k, n in t["single_counts"].items())
        + f"；迟到 {len(t['late'])} 道"
    )
    if t["current_substitute"]:
        lines.append(f"用现行版代替的新登记题：{', '.join(t['current_substitute'])}")
    lines += [f"漏：{m['id']} {m['miss_reason']} {m.get('gate_gaps') or ''}" for m in t["misses"]]
    lines += [f"错推：{m['id']} 事件 {m['events']} 份量 {m['weights']}" for m in t["false_pushes"]]
    lines.append("这类 fixture 题验的是规则，不验采集；被名额挤掉只在题库自己的题之间模拟。")
    return lines


# ---------------------------------------------------------------- command line


def _sources(*, read_only_atlas: bool = True):
    from bioradar.adapters.atlas import Atlas
    from bioradar.adapters.fabric import Fabric
    from bioradar.config import settings

    cfg = settings()
    return Sources(Fabric(cfg), Atlas(cfg), datetime.now(UTC).isoformat(), read_only_atlas=read_only_atlas)


def _emit(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, default=str))


def latest(mode="all"):
    with db.session() as s:
        row = s.scalar(
            select(db.EvalRun).where(db.EvalRun.mode == mode).order_by(db.EvalRun.created_at.desc()).limit(1)
        )
        return None if row is None else {**row.result, "created_at": row.created_at.isoformat()}


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="回放评测（M33）")
    ap.add_argument("--check-bank", action="store_true")
    ap.add_argument("--check-fixtures", action="store_true")
    ap.add_argument("--case")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--prospective", action="store_true")
    ap.add_argument(
        "--dry-run", action="store_true", help="只读预演：不写库、不落盘，不触发未缓存的 Atlas 写"
    )
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--bank")
    return ap


def main(argv=None, src=None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    try:
        cases, bank_sha, bank_version = load_bank(args.bank)
    except BankError as exc:
        _emit({"error": "bank", "detail": str(exc)})
        return 2
    if args.check_bank:
        out = check_bank(cases)
        _emit(out)
        return 1 if out["problems"] else 0
    if args.check_fixtures:
        out = check_fixtures(cases)
        _emit(out)
        return 1 if out["incomplete"] else 0
    if args.report:
        result = latest()
        if result is None:
            _emit({"error": "no run yet"})
            return 1
        print("\n".join(report_lines(result)))
        _emit(result["tally"])
        return 0
    if args.case:
        found = [c for c in cases if c["id"] == args.case]
        if not found:
            _emit({"error": "no such case", "id": args.case})
            return 2
        got = judge(found[0], src or _sources())
        versions = rules_versions()
        payload = {
            "rules_version": versions.get("s1.json"),
            "s2_rules_version": versions.get("s2.json"),
            "case": got,
        }
        if args.dry_run:
            payload |= {
                "preview": True,
                "official_tally_disabled": True,
                "stage1_disclaimer": STAGE1_DISCLAIMER,
            }
        _emit(payload)
        return 0
    if args.all:
        mode = "prospective" if args.prospective else "all"
        result = run_all(
            cases,
            src or _sources(),
            mode=mode,
            bank_sha=bank_sha,
            bank_version=bank_version,
            dry_run=args.dry_run,
        )
        if args.dry_run:
            print("\n".join(report_lines(result)))
        _emit(summary(result))
        return 0
    ap.print_usage()
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # never print connection strings, tokens, or env values on failure
        _emit({"error": type(exc).__name__})
        sys.exit(1)
