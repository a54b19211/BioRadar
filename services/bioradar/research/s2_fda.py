"""S2 (M23): the FDA's complete response letters (fda_crl) and drug recalls (fda_api_enforcement).

Plain steps, rules from research/rules/s2.json ("fda" block; only people change them):
  1. a version first seen before `first_load_until` came in with the first whole load: history, no signal;
  2. only a version with no previous one can be new (a recall whose status is updated later is not new again);
  3. letter: only letter_type COMPLETE RESPONSE; the company's country comes from Atlas's sponsor table:
        China (CN/HK/MO)            -> card, unless the letter is two years older than the day we first saw it
        Taiwan                      -> the weekly table, a row of its own
        unknown / waiting review    -> the weekly table, "国别待核"
        other countries             -> nothing
  4. recall: the FDA's own country field; China -> card when it is a Class I recall or the firm's city / name is
     Jiangsu's, else the weekly table; Taiwan -> the weekly table, a row of its own; other countries nothing;
  5. the rows of one recall event (event id + firm) are one signal, the other rows go to `also`.
Nothing here asks a model; the card's wording is in research/s2_fda_cards.py."""

import hashlib
import re
import unicodedata
from datetime import UTC, date, datetime

from bioradar.research import detectors, parse_gate

CRL = "fda_crl"
RECALL = "fda_recall"
LISTS = (CRL, RECALL)
CN_CODES = frozenset({"CN", "HK", "MO"})  # the same rule as Atlas's census.is_china_sponsor
ORG_SUFFIXES = {
    "inc",
    "ltd",
    "co",
    "llc",
    "corp",
    "corporation",
    "limited",
    "company",
    "plc",
    "gmbh",
    "sa",
    "ag",
    "bv",
}
RECALL_WORD = {"Class I": "一级召回", "Class II": "二级召回", "Class III": "三级召回"}
NOTE_CITY = "按城市名判，同名城市可能不在江苏"
NOTE_TAIZHOU = "Taizhou 可能是江苏泰州，也可能是浙江台州，没判"


def is_fda_source(source: str, rule: dict) -> bool:
    """The two FDA sources are named in the rules file (fda.sources), not here."""
    return source in rule["fda"]["sources"]


def fda_rule(rule: dict) -> dict:
    return rule["fda"]


def day_of(value) -> date | None:
    """The Beijing day of a first_seen_at text."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(detectors.BEIJING).date()


def is_history(version: dict, rule: dict) -> bool:
    """True for what came in with the first whole load (11-27 / 11-28): history, never new."""
    try:
        cut = datetime.fromisoformat(fda_rule(rule)["first_load_until"].replace("Z", "+00:00"))
        seen = datetime.fromisoformat(str(version.get("first_seen_at")).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return True  # a time we cannot read is not shown as new
    return seen < cut


def norm_org(name: str) -> str:
    """Atlas's normalize_name(org=True): the sponsor table is keyed by it."""
    s = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", name or "").lower()).strip()
    words = s.split()
    while len(words) > 1 and words[-1] in ORG_SUFFIXES:
        words.pop()
    return " ".join(words)


class CountryBook:
    """The company -> country answers of Atlas (GET /api/census/company-countries). A China answer (CN / HK / MO)
    counts as China only when a person has confirmed it: method reviewed, or review_state confirmed; the model's
    own "China" that no one has confirmed is "pending" (国别待核（模型判为中国）), and one a person rejected is
    not China. The sponsor table's answer stands as it is. TW is Taiwan, any other country is "other"; "unknown"
    and a name Atlas did not answer are "pending": no card, the weekly table says 国别待核."""

    METHODS = {"reviewed": "人复核", "model": "模型判定", "sponsor_table": "申办方表"}

    def __init__(self, rows: list[dict]):
        self.rows = {r["name_norm"]: r for r in rows or [] if r.get("name_norm")}

    def judge(self, company: str) -> dict:
        row = self.rows.get(norm_org(company))
        if row is None:
            return {
                "verdict": "pending",
                "country": None,
                "method": None,
                "why": "Atlas 没有判过这家公司的国别",
            }
        country, state = row.get("country"), row.get("review_state")
        method = self.METHODS.get(row.get("method"), row.get("method") or "")
        if state == "confirmed":
            method = self.METHODS["reviewed"]
        if not country or country == "unknown":
            return {"verdict": "pending", "country": None, "method": method, "why": "国家判不出"}
        if country in CN_CODES:
            if state == "rejected":
                return {"verdict": "other", "country": country, "method": method, "why": ""}
            if row.get("method") == "model" and state != "confirmed":
                return {"verdict": "pending", "country": country, "method": method, "why": "模型判为中国"}
            verdict = "china"
        elif country == "TW":
            verdict = "taiwan"
        else:
            verdict = "other"
        return {"verdict": verdict, "country": country, "method": method, "why": ""}


def load_book(atlas, names: list[str]) -> CountryBook:
    """The book of the company names of one batch of letters (Atlas answers up to 100 names a call)."""
    return CountryBook(atlas.company_countries(names))


def jiangsu_of(texts: list[str], city: str | None, rule: dict) -> dict | None:
    """The Jiangsu label of a letter or a recall, judged by names only: "Jiangsu" in the company name or address
    -> {"basis": "jiangsu", words}; only a Jiangsu city's pinyin (the city field, or in the name) ->
    {"basis": "city", words, note}. Taizhou is never a hit (it may be Zhejiang's): the caller writes its note."""
    cfg = fda_rule(rule)
    blob = " ".join(t for t in texts if t)
    found = [
        w for w in cfg["jiangsu_words"] if re.search(rf"(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])", blob, re.I)
    ]
    if found:
        return {"basis": "jiangsu", "words": found, "note": None}
    cities = {c.lower(): c for c in cfg["jiangsu_cities"]}
    words = []
    if city and city.strip().lower() in cities:
        words.append(cities[city.strip().lower()])
    for lower, name in cities.items():
        if name not in words and re.search(rf"(?<![A-Za-z]){re.escape(lower)}(?![A-Za-z])", blob, re.I):
            words.append(name)
    return {"basis": "city", "words": words, "note": NOTE_CITY} if words else None


def taizhou(texts: list[str], city: str | None) -> bool:
    return bool(re.search(r"(?<![A-Za-z])taizhou(?![A-Za-z])", " ".join([city or "", *texts]), re.I))


def iso_us(text) -> str | None:
    """A letter date written month/day/year -> YYYY-MM-DD; None when it is not one."""
    m = re.fullmatch(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*", str(text or ""))
    if not m:
        return None
    try:
        return date(int(m[3]), int(m[1]), int(m[2])).isoformat()
    except ValueError:
        return None


def iso_day(text) -> str | None:
    m = re.fullmatch(r"\s*(\d{4})-(\d{2})-(\d{2})\s*", str(text or ""))
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return None


def years_before(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year - years)
    except ValueError:  # 29 February
        return day.replace(year=day.year - years, day=28)


def _event(kind: str, cls: str, **more) -> dict:
    return {"kind": kind, "class": cls, "field": None, **more}


def _facts(version: dict) -> dict:
    return version.get("facts") or {}


# ---- letters -------------------------------------------------------------------------------------------------


def crl_of(version: dict) -> dict:
    """The fields of one letter, as the original has them (letter date both as written and as YYYY-MM-DD)."""
    f = _facts(version)
    stated = version.get("source_published_at")
    stated = stated.get("value") if isinstance(stated, dict) else stated
    nums = [str(n) for n in (f.get("application_numbers") or []) if n]
    return {
        "company": (f.get("company_name") or "").strip(),
        "letter_date": iso_day(stated) or iso_us(f.get("letter_date")),
        "letter_date_raw": f.get("letter_date"),
        "application_numbers": nums,
        "letter_type": f.get("letter_type") or "",
        "file_name": f.get("file_name") or "",
    }


def header_of(version: dict, n: int = 600, *, parse_gate_passed: bool | None = None) -> str:
    """Only read openFDA PDF-extracted `facts.text[:n]` when the version passed the PDF parse gate."""
    passed = (
        parse_gate_passed
        if parse_gate_passed is not None
        else parse_gate.version_has_passed_mark(version)
    )
    if passed is not True:
        return ""
    return (_facts(version).get("text") or "")[:n]


def crl_signal(
    version: dict,
    info: dict,
    rule: dict,
    book: CountryBook,
    *,
    parse_gate_passed: bool | None = None,
) -> dict | None:
    cfg = fda_rule(rule)
    if info.get("from_version_id") or is_history(version, rule):
        return None
    crl = crl_of(version)
    if crl["letter_type"] != cfg["crl_letter_type"] or not crl["company"]:
        return None
    seen = day_of(version.get("first_seen_at"))
    if seen is None:
        return None
    judged = book.judge(crl["company"])
    crl |= {
        "country": judged["country"],
        "country_method": judged["method"],
        "country_verdict": judged["verdict"],
    }
    if judged["verdict"] == "other":
        return None
    letter = crl["letter_date"]
    old = letter is None or date.fromisoformat(letter) < years_before(seen, cfg["crl_old_years"])
    jiang = jiangsu_of([crl["company"], header_of(version, parse_gate_passed=parse_gate_passed)], None, rule)
    if judged["verdict"] == "taiwan":
        event = _event("fda_crl_taiwan", "normal", date=letter)
    elif judged["verdict"] == "pending":
        event = _event("fda_crl_unverified", "normal", date=letter, why=judged["why"])
    elif old:
        event = _event("fda_crl_old", "normal", date=letter)
    else:
        event = _event("fda_crl", "upgrade", date=letter)
    tags = (["jiangsu_applicant"] if jiang and event["kind"] == "fda_crl" else []) + [CRL]
    nums = "、".join(crl["application_numbers"]) or "无"
    prefix = "【台湾】" if event["kind"] == "fda_crl_taiwan" else ""
    row = (
        f"{prefix}美国药监局（FDA）完整回应函：信函日期 {letter or '未知'}，我们首次采到 {seen.isoformat()}，"
        f"公司 {crl['company']}，申请号 {nums}。"
    )
    return _signal(
        version, rule, CRL, [event], tags, {"crl": crl, "jiangsu": jiang},
        applicant=crl["company"], accept_no=(crl["application_numbers"] or [None])[0], product="",
        event_date=letter or seen.isoformat(), row_text=row, dedupe=f"crl:{version['source_record_id']}",
        weights=["jiangsu_applicant"] if "jiangsu_applicant" in tags else [],
    )  # fmt: skip


# ---- recalls -------------------------------------------------------------------------------------------------


def recall_of(version: dict) -> dict:
    f = _facts(version)
    x, st = f.get("extra") or {}, f.get("structured") or {}
    return {
        "firm": (x.get("recalling_firm") or st.get("manufacturer") or "").strip(),
        "country": (x.get("country") or "").strip(),
        "city": (x.get("city") or "").strip(),
        "state": (x.get("state") or "").strip(),
        "classification": (x.get("recall_class") or "").strip(),
        "reason": (x.get("reason_for_recall") or "").strip(),
        "product": (x.get("product_description") or st.get("title") or "").strip(),
        "event_id": str(x.get("event_id") or ""),
        "recall_number": x.get("recall_number") or "",
        "initiation_date": x.get("recall_initiation_date") or "",
        "status": x.get("status") or "",
        "publish_date": iso_day(st.get("publish_date")),
    }


def wanted_recall(version: dict) -> bool:
    """Cheap first look (no model, no diff): a China or Taiwan recall."""
    return ((_facts(version).get("extra") or {}).get("country") or "").strip() in ("China", "Taiwan")


def recall_signal(version: dict, info: dict, rule: dict) -> dict | None:
    if info.get("from_version_id") or is_history(version, rule) or not wanted_recall(version):
        return None
    seen = day_of(version.get("first_seen_at"))
    r = recall_of(version)
    if seen is None or not r["firm"]:
        return None
    texts = [r["firm"], r["state"]]
    jiang = jiangsu_of(texts, r["city"], rule)
    class_i = r["classification"] == "Class I"
    note = NOTE_TAIZHOU if taizhou(texts, r["city"]) else None
    if r["country"] == "Taiwan":
        event = _event("fda_recall_taiwan", "normal", date=r["publish_date"])
    elif class_i or jiang:
        event = _event(RECALL, "upgrade", date=r["publish_date"])
    else:
        event = _event(RECALL, "normal", date=r["publish_date"])
    tags = []
    if event["class"] == "upgrade" or event["kind"] == RECALL:
        tags = (["class_i"] if class_i else []) + (["jiangsu_city"] if jiang else [])
    tags.append(RECALL)
    word = RECALL_WORD.get(r["classification"], r["classification"] or "未分级")
    prefix = "【台湾】" if r["country"] == "Taiwan" else ""
    row = (
        f"{prefix}美国药监局（FDA）{r['publish_date'] or ''}公布召回：召回企业 {r['firm']}（{r['city'] or '城市不详'}，{r['country']}），"
        f"{word}；召回原因：{r['reason'] or '无'}。"
    )
    key = hashlib.sha1(f"{r['event_id'] or version['source_record_id']}|{r['firm']}".encode()).hexdigest()[
        :20
    ]
    sig = _signal(
        version, rule, RECALL, [event], tags, {"recall": r, "jiangsu": jiang, "city_note": note},
        applicant=r["firm"], accept_no=None, product=r["product"], event_date=r["publish_date"] or seen.isoformat(),
        row_text=row, dedupe=f"recall:{key}",
        weights=[w for w in ("class_i",) if class_i] + (["jiangsu_city"] if jiang else []),
    )  # fmt: skip
    sig["also_info"] = {"recall_number": r["recall_number"], "product": r["product"][:200]}
    return sig


def _signal(version, rule, code, events, tags, extra, *, applicant, accept_no, product, event_date, row_text,
            dedupe, weights) -> dict:  # fmt: skip
    prefix = "crl" if code == CRL else "recall"
    disposition = "card" if any(e["class"] == "upgrade" for e in events) else "listed"
    return {
        "signal_type": "S2",
        "rules_version": rule["version"],
        "object_key": f"regulatory:fda:{prefix}:{version['source_record_id']}",
        "record_id": version["source_record_id"],
        "source_id": version["source_id"],
        "version_id": version["version_id"],
        "from_version_id": None,
        "title": version.get("title") or "",
        "url": version.get("source_url")
        if code == CRL
        else None,  # a recall has only the interface address: not shown
        "first_seen_at": version.get("first_seen_at"),
        "events": events,
        "event_class": "upgrade" if disposition == "card" else "normal",
        "gate": {"pass": True, "weights": weights},
        "disposition": disposition,
        "tags": tags,
        "order_key": detectors.order_key(tags, rule),
        "event_date": event_date,
        "week": detectors.week_of(version["first_seen_at"]),
        "list": code,
        "category": "美国药监局完整回应函" if code == CRL else "美国药监局药品召回",
        "drug_name": product,
        "applicant": applicant,
        "stage": None,
        "accept_no": accept_no,
        "row_text": row_text,
        "dedupe_key": hashlib.sha1(dedupe.encode()).hexdigest()[:20],
        "also": [],
        **extra,
    }


def candidate(version: dict, rule: dict) -> bool:
    """Worth asking Fabric for the version's differences: not history, and (letters) a complete response or
    (recalls) from China or Taiwan."""
    if is_history(version, rule):
        return False
    if version.get("source_id") == "fda_crl":
        return crl_of(version)["letter_type"] == fda_rule(rule)["crl_letter_type"]
    return wanted_recall(version)


def detect(
    version: dict,
    info: dict,
    rule: dict,
    book: CountryBook | None,
    *,
    parse_gate_passed: bool | None = None,
) -> dict | None:
    if version.get("source_id") == "fda_crl":
        if book is None:
            return None
        return crl_signal(version, info, rule, book, parse_gate_passed=parse_gate_passed)
    return recall_signal(version, info, rule)
