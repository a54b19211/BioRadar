"""S2 (regulatory) replay runner and read-only Atlas guard for M33 evaluation.

Supports M21 (CDE four lists via research/s2.py) and M23 (FDA CRL & drug recalls via research/s2_fda.py).
Stage 1 runs in dry-run preview mode: verifies pipeline wiring, records why each case cannot be judged or
where it stops, and marks current-version substitutes and model-judged countries. Never reads the wall clock.
"""

from datetime import UTC, date, datetime, timedelta

from bioradar.adapters.atlas import AtlasError
from bioradar.research import detectors, s2, s2_fda

CDE_SOURCES = ("cde_gs", "cde_ftjpz")
FDA_CRL_SOURCE = "fda_crl"
FDA_RECALL_SOURCE = "fda_api_enforcement"
MAX_RECORD_PAGES = 250


class ReadOnlyAtlas:
    """Read-only wrapper around Atlas for evaluation dry-runs.

    GET /api/objects/trials/{nct}/first-phase3 writes a claim to Atlas and calls the external official API
    on a cache miss. In dry-run mode we never call that endpoint; instead we read any cached
    trial.first_phase3 claim already returned by GET /api/objects/trials/{nct} and record cache misses.
    """

    def __init__(self, inner):
        self._inner = inner
        self._trials: dict[str, dict | None] = {}
        self.first_phase3_misses: set[str] = set()

    def trial(self, nct: str):
        key = str(nct).strip().upper()
        if key not in self._trials:
            self._trials[key] = self._inner.trial(nct)
        return self._trials[key]

    def drug_regulatory(self, object_id: str):
        return self._inner.drug_regulatory(object_id)

    def company_countries(self, names: list[str]):
        return self._inner.company_countries(names)

    def first_phase3(self, nct: str):
        key = str(nct).strip().upper()
        t = self.trial(key)
        claims = [c for c in (t or {}).get("claims") or [] if c.get("predicate") == "trial.first_phase3"]
        if claims:
            latest = max(claims, key=lambda c: c.get("claim_id") or 0)
            val = latest.get("value")
            if isinstance(val, dict):
                return {"nct": key, **val, "cached": True}
        self.first_phase3_misses.add(key)
        raise AtlasError("http_503", "first_phase3_uncached_readonly")

    def had_first_phase3_miss(self, nct: str) -> bool:
        return str(nct).strip().upper() in self.first_phase3_misses


def fetch_records(fabric, source_id: str, terms: list[str] | None, cutoff: str) -> list[dict]:
    """Read matching current-mode records from Fabric without triggering any write."""
    out: list[dict] = []
    cursor = None
    for _ in range(MAX_RECORD_PAGES):
        params = {
            "source_id": source_id,
            "is_demo": "false",
            "mode": "current",
            "cutoff": cutoff,
            "limit": 100,
        }
        if terms:
            params["terms"] = terms
        if cursor:
            params["cursor"] = cursor
        data = fabric._get("/api/fabric/records", params)
        batch = data.get("items") or []
        out.extend(batch)
        cursor = data.get("next_cursor")
        if not cursor or not batch:
            break
    return out


def build_recall_index(fabric, cutoff: str, ident_key) -> dict[str, list[dict]]:
    """Index fda_api_enforcement records by normalized recall_number (avoids query_budget on large source)."""
    index: dict[str, list[dict]] = {}
    for v in fetch_records(fabric, FDA_RECALL_SOURCE, None, cutoff):
        rnum = s2_fda.recall_of(v).get("recall_number")
        if rnum:
            index.setdefault(ident_key(rnum), []).append(v)
    return index


def _parse_ts(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _as_of_cutoff(as_of: date, src_cutoff: str | None) -> str:
    at = datetime(as_of.year, as_of.month, as_of.day, tzinfo=detectors.BEIJING)
    bound = _parse_ts(src_cutoff)
    return min(at, bound).isoformat() if bound is not None else at.isoformat()


def _sids_dict(c: dict) -> dict:
    raw = c.get("strong_ids")
    return raw if isinstance(raw, dict) else {}


def _flat_ids(c: dict) -> list[str]:
    raw = c.get("strong_ids")
    if isinstance(raw, dict):
        return [str(x) for k, vals in raw.items() if not k.endswith("_related") for x in vals]
    return [str(x) for x in (raw or [])]


def _text_hit(needle: str, hay: str) -> bool:
    a, b = needle.strip(), hay.strip()
    return bool(a and b and (a in b or b in a))


def _match_cde_gs(c: dict, version: dict, ident_key) -> bool:
    rec = s2.parse(version)
    if rec is None:
        return False
    sids = _sids_dict(c)
    accs = {ident_key(x) for x in sids.get("cde_acceptance") or [] if x}
    if accs:
        return bool(rec["accept_no"] and ident_key(rec["accept_no"]) in accs)
    drugs = [str(x) for x in sids.get("drug_name") or [] if x]
    return any(_text_hit(d, rec["drug"]) for d in drugs)


def _match_cde_ftjpz(c: dict, version: dict) -> bool:
    rec = s2.parse(version)
    if rec is None or rec["list"] != "conditional":
        return False
    drugs = [str(x) for x in _sids_dict(c).get("drug_name") or [] if x]
    return any(_text_hit(d, rec["drug"]) for d in drugs)


def _cde_date_match(day: str, version: dict) -> bool:
    rec = s2.parse(version)
    if rec is None:
        return False
    if rec["list"] == "conditional":
        return any(i.get("date") == day for i in rec["indications"])
    if rec["list"] == "data_protection":
        return rec.get("approval_date") == day
    return (rec.get("notice_date") or rec.get("publish_date")) == day


def _match_fda_crl(c: dict, version: dict, ident_key) -> bool:
    sids = _sids_dict(c)
    apps = {ident_key(x) for x in (sids.get("fda_application") or _flat_ids(c)) if x}
    crl = s2_fda.crl_of(version)
    return bool(apps & {ident_key(x) for x in crl["application_numbers"]})


def _crl_date_match(day: str, version: dict) -> bool:
    return s2_fda.crl_of(version).get("letter_date") == day


def _match_fda_recall(c: dict, version: dict, ident_key) -> bool:
    sids = _sids_dict(c)
    rnums = {ident_key(x) for x in (sids.get("recall_number") or _flat_ids(c)) if x}
    rnum = s2_fda.recall_of(version).get("recall_number")
    return bool(rnum and ident_key(rnum) in rnums)


def _narrow_by_date(day: str | None, versions: list[dict], check) -> list[dict]:
    if not day or len(versions) <= 1:
        return versions
    exact = [v for v in versions if check(day, v)]
    return exact or versions


def _read_versions(src, source_id: str, terms: list[str], match_fn, date_fn, c: dict, as_of: date):
    """Read versions visible by as_of first; fall back to current copy for pre-collection events."""
    src_cutoff = getattr(src, "cutoff", None)
    as_of_iso = _as_of_cutoff(as_of, src_cutoff)
    hits = [v for v in src.s2_records(source_id, terms, as_of_iso) if match_fn(v)]
    hits = _narrow_by_date(c.get("event_date"), hits, date_fn) if date_fn else hits
    if hits:
        return hits, as_of_iso, False
    if src_cutoff and src_cutoff != as_of_iso:
        hits = [v for v in src.s2_records(source_id, terms, src_cutoff) if match_fn(v)]
        hits = _narrow_by_date(c.get("event_date"), hits, date_fn) if date_fn else hits
        if hits:
            return hits, src_cutoff, True
    return [], as_of_iso, False


def _trim_future_indications(version: dict, as_of: date) -> dict:
    """For a substituted conditional-approval record, drop indications approved after as_of."""
    facts = version.get("facts") or {}
    st = facts.get("structured") or {}
    fields = st.get("fields") or {}
    if not fields:
        return version
    limit = as_of.isoformat()
    kept = {}
    for k, v in fields.items():
        if k.startswith("适应症") and k[3:].isdigit():
            m = s2.INDICATION.match(str(v))
            if m and m["date"] > limit:
                continue
        kept[k] = v
    return {**version, "facts": {**facts, "structured": {**st, "fields": kept}}}


def _sim_version(version: dict, c: dict, as_of: date, is_conditional: bool) -> dict:
    v = _trim_future_indications(version, as_of) if is_conditional else version
    return {**v, "first_seen_at": f"{c['event_date']}T08:00:00+08:00"}


def _in_case_week(c: dict, event_day: str | None) -> bool:
    if not event_day:
        return False
    day = date.fromisoformat(event_day)
    target = date.fromisoformat(c["event_date"])
    week = target - timedelta(days=target.weekday())
    return week <= day < week + timedelta(days=7)


def _pick_cde_source_and_terms(c: dict) -> list[tuple[str, list[str], bool]]:
    """Ordered (source_id, query_terms, is_ftjpz) attempts for an M21 CDE case."""
    sids = _sids_dict(c)
    accs = [str(x) for x in sids.get("cde_acceptance") or [] if x]
    drugs = [str(x) for x in sids.get("drug_name") or [] if x]
    if accs:
        return [("cde_gs", accs, False)]
    if drugs:
        return [("cde_ftjpz", drugs, True), ("cde_gs", drugs, False)]
    flat = _flat_ids(c)
    return [("cde_gs", flat, False)] if flat else []


def _collect_cde_hits(c: dict, as_of: date, src, ident_key):
    for source_id, terms, is_ftjpz in _pick_cde_source_and_terms(c):
        if is_ftjpz:
            match_fn = lambda v: _match_cde_ftjpz(c, v)  # noqa: E731
        else:
            match_fn = lambda v: _match_cde_gs(c, v, ident_key)  # noqa: E731
        hits, read_cutoff, sub = _read_versions(
            src, source_id, terms, match_fn, _cde_date_match, c, as_of
        )
        if hits:
            return source_id, hits, read_cutoff, sub
    return None, [], None, False


def _cde_signal_verdict(c: dict, sig: dict | None, rule: dict, extra: dict) -> dict:
    if sig is None:
        return {"pushed": False, "miss": "no_event", **extra}
    evts = [e["kind"] for e in sig.get("events") or []]
    day = sig.get("event_date")
    base = {
        **extra,
        "events": evts,
        "order_key": sig.get("order_key"),
        "event_day": day,
        "s2_list": sig.get("list"),
        "s2_disposition": sig.get("disposition"),
        "gate": sig.get("gate"),
    }
    if not _in_case_week(c, day):
        return {**base, "pushed": False, "miss": "no_event", "note": "event outside the case's week"}
    if sig.get("disposition") == "card" and sig.get("list") in rule.get("card_lists", []):
        return {**base, "pushed": True}
    return {**base, "pushed": False, "miss": "no_event"}


def _run_cde(c: dict, as_of: date, src, rule: dict, ident_key) -> dict:
    source_id, hits, read_cutoff, sub = _collect_cde_hits(c, as_of, src, ident_key)
    if not hits:
        return {"unjudged": "no_data"}
    diffs = src.s2_diffs(source_id, [v["version_id"] for v in hits], read_cutoff)
    fabric = getattr(src, "fabric", None)
    signals, native_blocked = [], None
    for v in hits:
        info = diffs.get(v["version_id"]) or {}
        if sub and s2.detect(fabric, v, info, rule, read_cutoff) is None:
            native_blocked = "new_window"
        v_use = _sim_version(v, c, as_of, source_id == "cde_ftjpz") if sub else v
        sig = s2.detect(fabric, v_use, info, rule, read_cutoff)
        if sig is not None:
            signals.append(sig)
    fresh, _ = s2.merge_duplicates(signals)
    fresh.sort(
        key=lambda s: (s.get("disposition") != "card", s.get("order_key") or [], s.get("object_key") or "")
    )
    sig = fresh[0] if fresh else None
    extra = {
        "via": "fabric_current_substitute" if sub else "fabric",
        "used_model_country": False,
        "s2_source": source_id,
        **({"native_blocked": native_blocked} if native_blocked else {}),
    }
    return _cde_signal_verdict(c, sig, rule, extra)


def _fda_crl_country(book: s2_fda.CountryBook, company: str) -> tuple[dict, bool]:
    raw = book.rows.get(s2_fda.norm_org(company))
    judged = book.judge(company)
    used_model = bool(raw and raw.get("method") == "model" and raw.get("review_state") != "confirmed")
    info = {
        "company": company,
        "country": judged["country"],
        "method": raw.get("method") if raw else None,
        "review_state": raw.get("review_state") if raw else None,
        "verdict": judged["verdict"],
        "why": judged["why"],
    }
    return info, used_model


def _fda_crl_verdict(c: dict, sig: dict | None, country_info: dict, extra: dict) -> dict:
    if sig is None:
        miss = "out_of_scope" if country_info.get("verdict") == "other" else "no_event"
        return {"pushed": False, "miss": miss, **extra}
    evts = [e["kind"] for e in sig.get("events") or []]
    day = sig.get("event_date")
    base = {
        **extra,
        "events": evts,
        "order_key": sig.get("order_key"),
        "event_day": day,
        "s2_list": sig.get("list"),
        "s2_disposition": sig.get("disposition"),
        "gate": sig.get("gate"),
    }
    if not _in_case_week(c, day):
        return {**base, "pushed": False, "miss": "no_event", "note": "event outside the case's week"}
    if sig.get("disposition") == "card":
        return {**base, "pushed": True}
    if "fda_crl_unverified" in evts:
        why = country_info.get("why") or "pending"
        return {**base, "pushed": False, "miss": "gate", "gate_gaps": [f"country_unverified:{why}"]}
    if "fda_crl_taiwan" in evts:
        return {**base, "pushed": False, "miss": "out_of_scope"}
    if "fda_crl_old" in evts:
        return {**base, "pushed": False, "miss": "gate", "gate_gaps": ["crl_older_than_2_years"]}
    return {**base, "pushed": False, "miss": "no_event"}


def _sim_fda_rule(rule: dict) -> dict:
    return {**rule, "fda": {**rule["fda"], "first_load_until": "1970-01-01T00:00:00Z"}}


def _detect_fda_crl(hits, diffs, c, as_of, sub, rule, book):
    rule_use = _sim_fda_rule(rule) if sub else rule
    signals, native_blocked = [], None
    for v in hits:
        if sub and s2_fda.is_history(v, rule):
            native_blocked = "first_load_until"
        v_use = _sim_version(v, c, as_of, False) if sub else v
        sig = s2_fda.detect(v_use, diffs.get(v["version_id"]) or {}, rule_use, book)
        if sig is not None:
            signals.append(sig)
    signals.sort(key=lambda s: (s.get("disposition") != "card", s.get("order_key") or []))
    return (signals[0] if signals else None), native_blocked


def _run_fda_crl(c: dict, as_of: date, src, rule: dict, ident_key) -> dict:
    sids = _sids_dict(c)
    raw_apps = sids.get("fda_application") or _flat_ids(c)
    terms = [ident_key(x) for x in raw_apps if x]
    if not terms:
        return {"unjudged": "identity"}
    hits, read_cutoff, sub = _read_versions(
        src, FDA_CRL_SOURCE, terms, lambda v: _match_fda_crl(c, v, ident_key), _crl_date_match, c, as_of
    )
    if not hits:
        return {"unjudged": "no_data"}
    diffs = src.s2_diffs(FDA_CRL_SOURCE, [v["version_id"] for v in hits], read_cutoff)
    companies = [s2_fda.crl_of(v)["company"] for v in hits if s2_fda.crl_of(v)["company"]]
    book = s2_fda.CountryBook(src.company_countries(companies))
    sig, native_blocked = _detect_fda_crl(hits, diffs, c, as_of, sub, rule, book)
    country_info, used_model = _fda_crl_country(book, companies[0] if companies else "")
    extra = {
        "via": "fabric_current_substitute" if sub else "fabric",
        "used_model_country": used_model,
        "country_info": country_info,
        "s2_source": FDA_CRL_SOURCE,
        **({"native_blocked": native_blocked} if native_blocked else {}),
    }
    return _fda_crl_verdict(c, sig, country_info, extra)


def _fda_recall_verdict(c: dict, sig: dict | None, country_info: dict, extra: dict) -> dict:
    if sig is None:
        miss = "out_of_scope" if country_info.get("country") not in ("China", "Taiwan") else "no_event"
        return {"pushed": False, "miss": miss, **extra}
    evts = [e["kind"] for e in sig.get("events") or []]
    day = sig.get("event_date")
    base = {
        **extra,
        "events": evts,
        "order_key": sig.get("order_key"),
        "event_day": day,
        "s2_list": sig.get("list"),
        "s2_disposition": sig.get("disposition"),
        "gate": sig.get("gate"),
    }
    if not _in_case_week(c, day):
        return {**base, "pushed": False, "miss": "no_event", "note": "event outside the case's week"}
    if sig.get("disposition") == "card":
        return {**base, "pushed": True}
    if "fda_recall_taiwan" in evts:
        return {**base, "pushed": False, "miss": "out_of_scope"}
    return {**base, "pushed": False, "miss": "gate", "gate_gaps": ["not_class_i_or_jiangsu"]}


def _run_fda_recall(c: dict, as_of: date, src, rule: dict, ident_key) -> dict:
    sids = _sids_dict(c)
    rnums = [ident_key(x) for x in (sids.get("recall_number") or _flat_ids(c)) if x]
    if not rnums:
        return {"unjudged": "identity"}
    hits, read_cutoff, sub = _read_versions(
        src, FDA_RECALL_SOURCE, rnums, lambda v: _match_fda_recall(c, v, ident_key), None, c, as_of
    )
    if not hits:
        return {"unjudged": "no_data"}
    diffs = src.s2_diffs(FDA_RECALL_SOURCE, [v["version_id"] for v in hits], read_cutoff)
    rule_use = _sim_fda_rule(rule) if sub else rule
    signals, native_blocked = [], None
    for v in hits:
        if sub and s2_fda.is_history(v, rule):
            native_blocked = "first_load_until"
        v_use = _sim_version(v, c, as_of, False) if sub else v
        sig = s2_fda.detect(v_use, diffs.get(v["version_id"]) or {}, rule_use, None)
        if sig is not None:
            signals.append(sig)
    fresh, _ = s2.merge_duplicates(signals)
    fresh.sort(key=lambda s: (s.get("disposition") != "card", s.get("order_key") or []))
    sig = fresh[0] if fresh else None
    r0 = s2_fda.recall_of(hits[0])
    country_info = {
        "firm": r0["firm"],
        "country": r0["country"],
        "city": r0["city"],
        "classification": r0["classification"],
        "method": "fda_source",
    }
    extra = {
        "via": "fabric_current_substitute" if sub else "fabric",
        "used_model_country": False,
        "country_info": country_info,
        "s2_source": FDA_RECALL_SOURCE,
        **({"native_blocked": native_blocked} if native_blocked else {}),
    }
    return _fda_recall_verdict(c, sig, country_info, extra)


def run_s2(c: dict, as_of: date, src, root=None) -> dict:
    """S2 replay runner for M21 (CDE lists) and M23 (FDA CRL & drug recalls)."""
    from bioradar.research.evaluate import ident_key

    basis = set(c.get("rule_basis") or [])
    rule = s2.rules()
    if "M21" in basis:
        return _run_cde(c, as_of, src, rule, ident_key)
    if "M23" in basis:
        sids = _sids_dict(c)
        if sids.get("recall_number") or c.get("date_kind") == "fda_recall_publish_date":
            return _run_fda_recall(c, as_of, src, rule, ident_key)
        return _run_fda_crl(c, as_of, src, rule, ident_key)
    return {"rule_missing": True, "missing_modules": ["runner:S2"]}
