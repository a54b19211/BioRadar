"""S2 (M21): the Drug Evaluation Center's four lists - 突破性治疗品种, 优先审评品种, 药品试验数据保护, 附条件批准上市品种.

Plain steps, rules from research/rules/s2.json (only people change them; the s2 version goes on every signal):
  1. read the new versions of cde_gs and cde_ftjpz from Fabric's change feed after each source's cursor;
  2. a version with no previous one is "new" only when its date is not earlier than 30 days before the day
     we first saw it (the lists came in whole once: the history must not all count as new);
  3. a record whose stage went from 拟纳入（公示中） to 已纳入 is the same thing's second step: ledger only;
  4. a list entry that is new on btd / priority / conditional is a card signal, data protection is ledger only,
     a drug already on the 附条件批准 list that gets one more indication is listed (the weekly table) only;
  5. two records with the same content are one event (both stay in the signal's `also`).
The data-protection end dates of the next four weeks go to the weekly brief's calendar.
M23 adds two FDA sources (research/s2_fda.py): complete response letters and drug recalls; what came in with the
first whole load is history, a later new record is the new one.

    python -m bioradar.research.s2 --dry-run          print what a round would write, write nothing
    python -m bioradar.research.s2                    detect and store the signals (no card)
    python -m bioradar.research.s2 --week 2026-11-23  write the week's S2 cards (quota in s2.json)
    python -m bioradar.research.s2 --week 2026-11-23 --only <object_key>
    python -m bioradar.research.s2 --week 2026-11-23 --rewrite    supersede the week's S2 cards, write them again
    python -m bioradar.research.s2 --week 2026-11-23 --redo <object_key>,<object_key>   only those, off the quota
    python -m bioradar.research.s2 --refit-order      after a rules version that changes `order`: write the sort key again
"""

import argparse
import hashlib
import json
import logging
import re
import sys
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select

from bioradar import db
from bioradar.adapters.atlas import Atlas
from bioradar.adapters.fabric import CURRENT, Fabric
from bioradar.config import settings
from bioradar.research import cards, detectors, s2_fda
from bioradar.vocab import zh

log = logging.getLogger("bioradar")

SIGNAL = "S2"
PAGE = 100
MAX_PAGES = 400
NEW_STAGE_WORD = "新纳入名单"
INDICATION = re.compile(r"^(?P<text>.*?)（批准日期\s*(?P<date>\d{4}-\d{2}-\d{2})，状态\s*(?P<state>[^，）]*)")
DATE_FIELDS = {  # the data-protection and notice dates by the name the original gives them
    "approval": "批准日期",
    "end": "数据保护截止日期",
}
EVENT_TEXT = {
    "stage_change": "公示阶段由拟纳入改为已纳入",
    "stage_other": "公示阶段不是纳入",
    "conditional_new_indication": "新增适应症",
    "fda_crl": "新公开的完整回应函",
    "fda_crl_old": "完整回应函（信函日期早于首次采到两年以上）",
    "fda_crl_unverified": "完整回应函（国别待核）",
    "fda_crl_taiwan": "完整回应函（台湾）",
    "fda_recall": "新公布的召回",
    "fda_recall_taiwan": "召回（台湾）",
}


def rules() -> dict:
    return detectors.rules("s2")


def cursor_name(source: str) -> str:
    """The cursor of a source; the column holds 20 characters, so a long source id has its short name in the rules."""
    return rules().get("cursor_names", {}).get(source) or f"s2_{source}"


def iso(text) -> str | None:
    """A date as the lists write it (2026-11-23 or 2026年11月25日) in YYYY-MM-DD; None when it is not one."""
    t = str(text or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t) or re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日", t)
    if not m:
        return None
    try:
        return date(*(int(x) for x in m.groups())).isoformat()
    except ValueError:
        return None


def beijing_day(value) -> date | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(detectors.BEIJING).date()


def object_id(list_code: str, record_id: str) -> str:
    """The Atlas object of a list entry (M20-R1): regulatory:cde_list:<list>:<fabric record id>."""
    return f"regulatory:cde_list:{list_code}:{record_id}"


def parse(version: dict, rule: dict | None = None) -> dict | None:
    """One Fabric version of a list entry -> its fields in plain form; None when it is not one of the four
    lists. Nothing is guessed: a value the original does not have stays empty."""
    rule = rule or rules()
    st = ((version.get("facts") or {}).get("structured")) or {}
    code = rule["lists"].get(st.get("category"))
    if code is None:
        return None
    fields = {k: str(v) for k, v in (st.get("fields") or {}).items() if v is not None}
    rec = {
        "list": code,
        "category": st.get("category"),
        "fields": fields,
        "drug": fields.get("药品名称", ""),
        "applicant": fields.get("注册申请人") or fields.get("上市许可持有人") or "",
        "applicant_key": "注册申请人" if fields.get("注册申请人") else "上市许可持有人",
        "stage": fields.get("公示阶段") or None,
        "accept_no": fields.get("受理号") or None,
        "publish_date": iso(st.get("publish_date")),
        "notice_date": iso(fields.get("公示日期")),
        "indications": [],
    }
    if code == "conditional":
        rec["indications"] = _indications(fields)
    if code == "data_protection":
        rec["approval_date"] = iso(fields.get(DATE_FIELDS["approval"])) or rec["publish_date"]
        rec["protection_end"] = iso(fields.get(DATE_FIELDS["end"]))
        rec["protection_period"] = fields.get("数据保护期") or None
    return rec


def _indications(fields: dict) -> list[dict]:
    """The indications of a conditional entry (适应症1, 适应症2 ...), each with its approval date and state."""
    out = []
    for key in sorted((k for k in fields if re.fullmatch(r"适应症\d+", k)), key=lambda k: int(k[3:])):
        m = INDICATION.match(fields[key])
        out.append(
            {
                "key": key,
                "line": fields[key],
                "text": m["text"] if m else fields[key],
                "date": m["date"] if m else None,
                "state": m["state"] if m else None,
            }
        )
    return out


def jiangsu_words(applicant: str, rule: dict | None = None) -> list[str]:
    """R4: the Jiangsu place names the applicant's name has (judged by the name, not by where it is registered)."""
    words = (rule or rules())["jiangsu_applicant"]["words"]
    return [w for w in words if w in (applicant or "")]


def jiangsu(applicant: str, rule: dict | None = None) -> bool:
    return bool(jiangsu_words(applicant, rule))


def _event(kind: str, cls: str, **more) -> dict:
    return {"kind": kind, "class": cls, "field": more.pop("field", None), **more}


def events_of(rec: dict, first_day: date, previous: dict | None, rule: dict | None = None) -> list[dict]:
    """The events of one version. `first_day` is the Beijing day we first saw the record (the first version's
    first_seen_at); `previous` is the previous version parsed, None for a first version."""
    rule = rule or rules()
    window = timedelta(days=rule["new_window_days"])
    since = (first_day - window).isoformat()
    code = rec["list"]
    if code == "conditional":
        return _conditional_events(rec, previous, first_day, since)
    if previous is not None:
        before, after = rule["stage_before"], rule["stage_after"]
        if rec["stage"] == after and previous.get("stage") == before:
            return [_event("stage_change", "normal", field="公示阶段", old=before, new=after)]
        return []
    day = rec["approval_date"] if code == "data_protection" else (rec["notice_date"] or rec["publish_date"])
    if not day or day < since:
        return []
    kind = f"list_new:{code}"
    if code == "data_protection":
        return [_event(kind, "normal", date=day)]
    if rec["stage"] not in rule["stages_new"]:  # 终止程序 and the like: written down, no card
        return [_event("stage_other", "normal", date=day, stage=rec["stage"])]
    return [_event(kind, "upgrade", date=day, stage=rec["stage"])]


def _conditional_events(rec: dict, previous: dict | None, first_day: date, since: str) -> list[dict]:
    """附条件批准: the earliest approval date says whether the drug is new on the list (the 公示日期 column of
    the original is the latest one, never the first); a drug already on it with one more indication is only
    listed."""
    dated = [i for i in rec["indications"] if i["date"]]
    if not dated:
        return []
    if previous is None:
        first = min(dated, key=lambda i: (i["date"], i["key"]))
        if first["date"] >= since:
            return [_event("list_new:conditional", "upgrade", date=first["date"], indication=first["key"])]
        latest = max(dated, key=lambda i: (i["date"], i["key"]))
        if latest["date"] >= since:
            return [
                _event("conditional_new_indication", "normal", date=latest["date"], indication=latest["key"])
            ]
        return []
    known = {i["text"] for i in previous.get("indications") or []}
    added = [i for i in dated if i["text"] not in known and i["date"] >= since]
    if not added:
        return []
    latest = max(added, key=lambda i: (i["date"], i["key"]))
    return [_event("conditional_new_indication", "normal", date=latest["date"], indication=latest["key"])]


def disposition_of(events: list[dict]) -> str:
    if any(e["class"] == "upgrade" for e in events):
        return "card"
    if any(e["kind"] == "conditional_new_indication" for e in events):
        return "listed"
    return "ledger"


def indication_of(rec: dict, event: dict) -> dict | None:
    return next((i for i in rec["indications"] if i["key"] == event.get("indication")), None)


def sentence(rec: dict, event: dict) -> tuple[str, list[tuple]]:
    """(the one fact sentence the program writes for the event, [(m1 line name, value) ...] the values it
    carries: each must be that line of m1 word for word). 12-01 wording; a date is written as the original
    has it (the data-protection list only has a 批准日期)."""
    f, drug = rec["fields"], rec["drug"]
    who = (rec["applicant_key"], rec["applicant"])
    kind = event["kind"]
    if kind == "list_new:conditional" or kind == "conditional_new_indication":
        ind = indication_of(rec, event)
        lead = "列入附条件批准上市品种" if kind == "list_new:conditional" else "新增适应症"
        text = f"{drug}（持有人 {rec['applicant']}）{lead}，适应症原文：“{ind['text']}”，批准日期 {ind['date']}。"
        return text, [("药品名称", drug), who, (ind["key"], ind["text"])]
    if kind == "list_new:data_protection":
        text = (
            f"{drug}（持有人 {rec['applicant']}）药品试验数据保护，批准日期 {rec['approval_date']}，"
            f"保护期 {rec['protection_period'] or '无'}，数据保护截止日期 {rec['protection_end'] or '无'}。"
        )
        return text, [("药品名称", drug), who]
    if kind == "stage_change":
        text = f"{drug}（申请人 {rec['applicant']}）的公示阶段由“{event['old']}”改为“{event['new']}”。"
        return text, [("药品名称", drug), who, ("公示阶段", event["new"])]
    if kind == "stage_other":
        text = f"{drug}（申请人 {rec['applicant']}）在{rec['category']}名单里的公示阶段为“{event['stage']}”。"
        return text, [("药品名称", drug), who, ("公示阶段", event["stage"])]
    day = f.get("公示日期") or rec["publish_date"]
    stage_word = zh("reg_stage", rec["stage"])
    text = (
        f"国家药监局药品审评中心在 {day} 公示：{drug}（申请人 {rec['applicant']}）"
        f"{stage_word}{zh('reg_list', rec['list'])}。"
    )
    return text, [("公示日期", day), ("药品名称", drug), who]


def dedupe_key(rec: dict, events: list[dict]) -> str:
    """Two records with every field the same (and the same events) are one event."""
    body = [rec["list"], sorted(rec["fields"].items()), [e["kind"] for e in events]]
    return hashlib.sha1(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]


def signal_of(version: dict, rec: dict, events: list[dict], first_seen, from_version_id, rule: dict) -> dict:
    code = rec["list"]
    tags = (["jiangsu_applicant"] if jiangsu(rec["applicant"], rule) else []) + [code]
    primary = next((e for e in events if e["class"] == "upgrade"), events[0])
    text, _ = sentence(rec, primary)
    return {
        "signal_type": SIGNAL,
        "rules_version": rule["version"],
        "object_key": object_id(code, version["source_record_id"]),
        "record_id": version["source_record_id"],
        "source_id": version["source_id"],
        "version_id": version["version_id"],
        "from_version_id": from_version_id,
        "title": version.get("title") or "",
        "url": version.get("source_url") or version.get("entry"),
        "first_seen_at": version.get("first_seen_at"),
        "events": events,
        "event_class": "upgrade" if any(e["class"] == "upgrade" for e in events) else "normal",
        "gate": {"pass": True, "weights": ["jiangsu_applicant"] if "jiangsu_applicant" in tags else []},
        "disposition": disposition_of(events),
        "tags": tags,
        "order_key": detectors.order_key(tags, rule),
        "event_date": primary.get("date") or beijing_day(version.get("first_seen_at")).isoformat(),
        "week": detectors.week_of(version["first_seen_at"]),
        "list": code,
        "category": rec["category"],
        "drug_name": rec["drug"],
        "applicant": rec["applicant"],
        "stage": rec["stage"],
        "accept_no": rec["accept_no"],
        "row_text": text,
        "dedupe_key": dedupe_key(rec, events),
        "also": [],
    }


def detect(fabric, version: dict, info: dict, rule: dict, cutoff: str) -> dict | None:
    """One raw feed item (a Fabric version record) -> its signal, None when it has no event.
    `info` is Fabric's version-differences answer for it (from_version_id when it has a previous version)."""
    rec = parse(version, rule)
    if rec is None:
        return None
    previous = None
    before = info.get("from_version_id")
    if before:
        old = detectors.fetch_version(
            fabric, version["source_record_id"], before, cutoff, source=version["source_id"]
        )
        previous = parse(old, rule)
        if previous is None:
            return None
    first_day = beijing_day(version.get("first_seen_at"))  # the day we first saw this version
    if first_day is None:
        return None
    events = events_of(rec, first_day, previous, rule)
    return signal_of(version, rec, events, version.get("first_seen_at"), before, rule) if events else None


def merge_duplicates(signals: list[dict], known: dict | None = None) -> tuple[list[dict], dict]:
    """(signals with the duplicates folded into the first, {dedupe_key: [also ...]} for the ones that belong to a
    signal stored earlier). The duplicates' record ids stay in `also`; the Atlas objects of both stay."""
    known, kept, order, late = known or {}, {}, [], {}
    for sig in signals:
        key = sig["dedupe_key"]
        other = {
            "object_key": sig["object_key"],
            "version_id": sig["version_id"],
            **(sig.get("also_info") or {}),
        }
        if key in known:
            late.setdefault(key, []).append(other)
        elif key in kept:
            kept[key]["also"].append(other)
        else:
            kept[key] = sig
            order.append(key)
    return [kept[k] for k in order], late


def s2_round(
    fabric, *, after: dict, now: datetime | None = None, pages: int = MAX_PAGES, book=None, atlas=None
):
    """One pass over the sources after their cursors. Returns (signals, new cursors, counts). `book` is the
    company -> country table of the FDA letters; it is read from Atlas only when a letter needs it."""
    rule = rules()
    now = now or datetime.now(UTC)
    cutoff = now.isoformat()
    signals, cursors = [], dict(after)
    counts = {"versions": 0, "hits": 0}
    for source in rule["sources"]:
        fda = s2_fda.is_fda_source(source, rule)
        cursor = cursors.get(source, 0)
        for _ in range(pages):
            items, end = fabric.changes_raw(source, is_demo=False, after=cursor, limit=PAGE)
            if not items:
                break
            cursor = end
            counts["versions"] += len(items)
            work = [v for v in items if s2_fda.candidate(v, rule)] if fda else items
            if not work:
                continue
            ids = [d["version_id"] for d in work]
            diffs = fabric.version_differences(source, ids, is_demo=False, mode=CURRENT, cutoff=cutoff)
            page_book = book
            if source == "fda_crl" and book is None:  # Atlas judges the companies of this batch of letters
                names = [s2_fda.crl_of(v)["company"] for v in work]
                page_book = s2_fda.load_book(atlas or Atlas(settings()), names)
            for version in work:
                info = diffs.get(version["version_id"]) or {}
                if fda:
                    signal = s2_fda.detect(version, info, rule, page_book)
                else:
                    signal = detect(fabric, version, info, rule, cutoff)
                if signal is not None:
                    signals.append(signal)
                    counts["hits"] += 1
        cursors[source] = cursor
    return signals, cursors, counts


def _known(sess) -> dict:
    """{dedupe_key: (signal id, payload)} of the S2 signals already stored."""
    rows = sess.execute(
        select(db.InsightSignal.id, db.InsightSignal.payload).where(db.InsightSignal.signal_type == SIGNAL)
    )
    return {p.get("dedupe_key"): (i, p) for i, p in rows if p.get("dedupe_key")}


def queue_s2(signals: list[dict]) -> dict:
    """Store the new signals (cards.queue: once per type and version); a duplicate of a signal stored earlier is
    folded into that signal's `also`."""
    with db.session() as sess:
        known = _known(sess)
    fresh, late = merge_duplicates(signals, known)
    added = cards.queue(fresh)
    if late:
        with db.session() as sess:
            for key, extra in late.items():
                row = sess.get(db.InsightSignal, known[key][0])
                have = {a["version_id"] for a in row.payload.get("also") or []} | {row.version_id}
                more = [a for a in extra if a["version_id"] not in have]
                if more:
                    row.payload = {**row.payload, "also": [*(row.payload.get("also") or []), *more]}
    return {"queued": added, "folded": len(signals) - len(fresh)}


def refit_order_keys(dry_run: bool = False) -> dict:
    """After a rules version that changes `order` (M23 put fda_crl first and fda_recall last): write the sort key
    of every stored S2 signal and S2 card again from its tags, move the signal to the new rules version and
    keep a history row of it. Nothing else changes: not the events, not the disposition, not a card. A signal
    whose key already has the new length is left alone."""
    rule = rules()
    want, done = len(rule["order"]), {"signals": 0, "cards": 0}
    with db.session() as sess:
        for row in sess.scalars(select(db.InsightSignal).where(db.InsightSignal.signal_type == SIGNAL)):
            if len(row.order_key or []) == want:
                continue
            done["signals"] += 1
            if dry_run:
                continue
            key = detectors.order_key(row.tags or [], rule)
            row.order_key = key
            row.rules_version = rule["version"]
            row.payload = {**row.payload, "order_key": key, "rules_version": rule["version"]}
            sess.add(
                db.InsightSignalHistory(
                    signal_id=row.id,
                    rules_version=rule["version"],
                    event_class=row.event_class,
                    disposition=row.disposition,
                    events=(row.payload or {}).get("events") or [],
                    gate=row.gate,
                    card_status=None,
                )
            )
        for card in sess.scalars(select(db.InsightCard).where(db.InsightCard.signal_type == SIGNAL)):
            if len(card.order_key or []) != want:
                done["cards"] += 1
                if not dry_run:
                    card.order_key = detectors.order_key(card.tags or [], rule)
    return {"refit_order": True, "dry_run": dry_run, **done}


def _read_cursors(sess) -> dict:
    out = {}
    for source in rules()["sources"]:
        row = sess.get(db.InsightCursor, cursor_name(source))
        out[source] = row.value if row else 0
    return out


def round_s2(*, now=None) -> dict:
    """Detect -> queue. Writes no card (`--week` does). The cursors move only after the signals are stored."""
    fabric = Fabric(settings())
    with db.session() as sess:
        after = _read_cursors(sess)
    signals, cursors, counts = s2_round(fabric, after=after, now=now)
    counts |= queue_s2(signals)
    with db.session() as sess:
        for source, value in cursors.items():
            cards._cursor(sess, cursor_name(source)).value = value
    log.info("insight s2 round: %s", counts)
    return counts


# ---- the weekly brief: s2_cards, s2_listed, the calendar -------------------------------------------------


def event_text(kind: str) -> str:
    if kind.startswith("list_new:"):
        return "新纳入" + zh("reg_list", kind.split(":", 1)[1])
    return EVENT_TEXT.get(kind) or kind


def _fda_reason(kinds: set, p: dict) -> str | None:
    """Why an FDA letter or recall has no card (M23)."""
    if "fda_crl_old" in kinds:
        letter = (p.get("crl") or {}).get("letter_date")
        return "信函日期比我们首次采到早两年以上，只进周表" if letter else "信函日期缺失，不判新旧，只进周表"
    if "fda_crl_unverified" in kinds:
        return "国别待核：" + (
            next(e for e in p["events"] if e["kind"] == "fda_crl_unverified").get("why") or ""
        )
    if "fda_recall_taiwan" in kinds:
        return "台湾地区的企业单列，不出卡"
    if "fda_crl_taiwan" in kinds:
        return "台湾单列，不触发出卡"
    if "fda_recall" in kinds:
        return "不是一级召回，企业也没判出在江苏，只进周表" + (
            f"；{p['city_note']}" if p.get("city_note") else ""
        )
    return None


def _reason(sig: db.InsightSignal) -> str:
    kinds = {e["kind"] for e in (sig.payload or {}).get("events") or []}
    if sig.card_state == "over_quota":
        return "超出本周名额"
    if fda := _fda_reason(kinds, sig.payload or {}):
        return fda
    if "list_new:data_protection" in kinds:
        return "数据保护只入账，不出卡"
    if "conditional_new_indication" in kinds:
        return "药已在名单里，只是新增适应症，不出卡"
    if "stage_change" in kinds:
        return "同一条记录的第二步，只入账"
    if "stage_other" in kinds:
        return "公示阶段不是纳入，只入账"
    return ""


def listed_row(sig: db.InsightSignal, reason: str | None = None) -> dict:
    p = sig.payload or {}
    return {
        "object_key": sig.object_key,
        "list": p.get("list"),
        "list_zh": zh("reg_list", p.get("list")),
        "drug_name": p.get("drug_name"),
        "applicant": p.get("applicant"),
        "event_date": sig.event_date.isoformat() if sig.event_date else None,
        "events": [event_text(e["kind"]) for e in p.get("events") or []],
        "text": p.get("row_text"),
        "reason": reason if reason is not None else _reason(sig),
        "tags": sig.tags,
        "url": p.get("url"),
        "same_content_records": 1 + len(p.get("also") or []),
    }


def _jiangsu_view(p: dict) -> dict:
    """The Jiangsu label of a card for the page: the words, and how it was judged (CDE lists: by the name)."""
    if p.get("list") in s2_fda.LISTS:
        j = p.get("jiangsu") or {}
        return {
            "jiangsu_words": j.get("words") or [],
            "jiangsu_basis": j.get("basis"),
            "city_note": p.get("city_note"),
        }
    return {"jiangsu_words": jiangsu_words(p.get("applicant")), "jiangsu_basis": "name", "city_note": None}


def _order(sig: db.InsightSignal) -> tuple:
    return (sig.order_key, -(sig.event_date or date.min).toordinal(), sig.object_key)


def week_sections(week: date) -> tuple[list[dict], list[dict]]:
    """(s2_cards, s2_listed) of the week. s2_listed holds what has no card: over quota, listed, ledger (the data
    protection entries among them) and a card the check held back."""
    with db.session() as sess:
        sigs = list(
            sess.scalars(
                select(db.InsightSignal).where(
                    db.InsightSignal.signal_type == SIGNAL, db.InsightSignal.week == week
                )
            )
        )
        rows = sess.execute(
            select(db.InsightCard, db.InsightSignal)
            .join(db.InsightSignal, db.InsightSignal.id == db.InsightCard.signal_id)
            .where(
                db.InsightCard.week == week,
                db.InsightCard.status == "ready",
                db.InsightCard.signal_type == SIGNAL,
            )
        ).all()
        rows.sort(key=lambda r: _order(r[1]))
        marks = cards.marks_of(sess, [c.signal_id for c, _ in rows])
        made = [
            {
                **cards.card_view(c, marks.get(c.signal_id, [])),
                "object_key": s.object_key,
                "list": (s.payload or {}).get("list"),
                **_jiangsu_view(s.payload or {}),
                "event_date": s.event_date.isoformat() if s.event_date else None,
            }
            for c, s in rows
        ]
        carded = {s.id for _, s in rows}
        held = {
            c.signal_id
            for c in sess.scalars(
                select(db.InsightCard).where(
                    db.InsightCard.signal_id.in_([s.id for s in sigs]), db.InsightCard.status == "withheld"
                )
            )
        }
    listed = []
    for sig in sorted(sigs, key=_order):
        if sig.id in carded:
            continue
        if sig.disposition != "card" or sig.card_state == "over_quota":
            listed.append(listed_row(sig))
        elif sig.id in held:
            listed.append(listed_row(sig, "卡里的事实句没有通过核对，已扣下"))
    return made, listed


def calendar_of(week: date, atlas=None, now: datetime | None = None) -> list[dict]:
    """The dates coming in the four weeks after the day the week's figures are as of (same window as B1's
    calendar): 数据保护到期 (every entry of the data-protection list, new or old), and 公示截止 of the entries
    still in their notice period. Empty when Atlas cannot say."""
    from bioradar.research import overdue

    rule = rules()
    start = overdue.as_of_for(week, now)
    end = start + timedelta(days=rule["calendar_days"])
    out = []
    try:
        atlas = atlas or Atlas(settings())
        for item in (atlas.regulatory("data_protection") or {}).get("regulatory") or []:
            due = (item.get("protection") or {}).get("end")
            if due and start.isoformat() <= due <= end.isoformat():
                out.append(
                    _calendar_row(
                        "data_protection_end",
                        due,
                        item,
                        f"数据保护到期：{item.get('drug_name')}（{item.get('applicant')}）",
                    )
                )
        since = (start - timedelta(days=60)).isoformat()
        for code in ("btd", "priority"):
            for item in (atlas.regulatory(code, since=since) or {}).get("regulatory") or []:
                due = (item.get("dates") or {}).get("公示截止日期")
                if (
                    item.get("stage") == rule["stage_before"]
                    and due
                    and start.isoformat() <= due <= end.isoformat()
                ):
                    out.append(
                        _calendar_row(
                            "notice_end",
                            due,
                            item,
                            f"公示截止：{item.get('drug_name')}（{item.get('applicant')}）",
                        )
                    )
    except Exception as exc:
        log.warning("brief s2 calendar: %s", exc)
        return []
    return sorted(out, key=lambda r: (r["due_date"], r["type"], r["object_id"]))


def _calendar_row(kind: str, due: str, item: dict, title: str) -> dict:
    return {
        "type": kind,
        "due_date": due,
        "title": title,
        "drug_name": item.get("drug_name"),
        "holder": item.get("applicant"),
        "accept_no": item.get("accept_no"),
        "approval_no": item.get("approval_no"),
        "protection_period": (item.get("protection") or {}).get("period"),
        "list": item.get("list"),
        "object_id": item.get("object_id"),
    }


# ---- dry run -----------------------------------------------------------------------------------------------


def preview(now: datetime | None = None, atlas=None) -> dict:
    """What a round and the week's card run would do, written nowhere: signals by event, the cards each week
    would get (quota), the weekly table, the calendar. Reads Fabric from the stored cursors and the radar's
    own tables; moves no cursor."""
    rule = rules()
    now = now or datetime.now(UTC)
    fabric = Fabric(settings())
    with db.session() as sess:
        after = _read_cursors(sess)
        known = _known(sess)
        have = set(
            sess.scalars(select(db.InsightSignal.version_id).where(db.InsightSignal.signal_type == SIGNAL))
        )
        ready = {}
        for wk, n in sess.execute(
            select(db.InsightCard.week, func.count())
            .where(db.InsightCard.signal_type == SIGNAL, db.InsightCard.status == "ready")
            .group_by(db.InsightCard.week)
        ):
            ready[wk.isoformat()] = n
    signals, _, counts = s2_round(fabric, after=after, now=now)
    signals = [s for s in signals if s["version_id"] not in have]
    fresh, late = merge_duplicates(signals, {k: v for k, v in known.items()})
    by_event: dict[str, int] = {}
    for sig in fresh:
        for e in sig["events"]:
            by_event[e["kind"]] = by_event.get(e["kind"], 0) + 1
    weeks: dict[str, dict] = {}
    quota = rule["quota"]["cards_per_week"]
    for sig in sorted(fresh, key=lambda s: (s["order_key"], s["object_key"])):
        w = weeks.setdefault(sig["week"], {"card_signals": 0, "cards": 0, "over_quota": 0, "listed": 0})
        if sig["disposition"] != "card":
            w["listed"] += 1
        elif w["cards"] + ready.get(sig["week"], 0) < quota:
            w["card_signals"] += 1
            w["cards"] += 1
        else:
            w["card_signals"] += 1
            w["over_quota"] += 1
            w["listed"] += 1
    from bioradar.research import overdue

    start = overdue.as_of_for(_monday(now), now)
    calendar = calendar_of(_monday(now), atlas, now)
    return {
        "dry_run": True,
        "versions_read": counts["versions"],
        "signals": len(fresh),
        "folded_duplicates": len(signals) - len(fresh) + sum(len(v) for v in late.values()),
        "by_event": by_event,
        "cards_by_week": weeks,
        "cards": sum(w["cards"] for w in weeks.values()),
        "weekly_table": sum(w["listed"] for w in weeks.values()),
        "calendar_as_of": start.isoformat(),
        "calendar": len(calendar),
    }


def _monday(now: datetime) -> date:
    today = now.astimezone(detectors.BEIJING).date()
    return today - timedelta(days=today.weekday())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="S2 round (no argument), --dry-run (write nothing), or --week [--only OBJECT_KEY]"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print what a round would write; write nothing"
    )
    parser.add_argument(
        "--refit-order",
        action="store_true",
        help="write the sort key of the stored S2 signals again after `order` changed (with --dry-run: only count)",
    )
    parser.add_argument("--week", help="Monday of the week, YYYY-MM-DD: write that week's S2 cards")
    parser.add_argument("--only", help="with --week: this object only, off the quota")
    parser.add_argument(
        "--rewrite", action="store_true", help="with --week: supersede the week's S2 cards first"
    )
    parser.add_argument(
        "--redo", help="with --week: supersede and write again these object keys (comma-separated) only"
    )
    return parser


def main(argv=None) -> None:
    parser = _parser()
    args = parser.parse_args(argv)
    if (args.only or args.rewrite or args.redo) and not args.week:
        parser.error("--only, --rewrite and --redo need --week")
    if args.redo and (args.only or args.rewrite):
        parser.error("--redo is not used with --only or --rewrite")
    if args.dry_run and (args.week or args.only):
        parser.error("--dry-run is used on its own")
    if args.refit_order:
        out = refit_order_keys(dry_run=args.dry_run)
    elif args.dry_run:
        out = preview()
    elif args.week:
        date.fromisoformat(args.week)
        if args.redo:
            out = cards.redo(settings(), args.week, [x for x in args.redo.split(",") if x], SIGNAL)
        elif args.only:
            out = cards.write_only(settings(), args.week, args.only)
        else:
            done = {"superseded": cards.rewrite_week(args.week, SIGNAL)} if args.rewrite else {}
            out = {**done, **cards.write_week(settings(), args.week, signal_type=SIGNAL)}
    else:
        out = round_s2()
    print(json.dumps(out, ensure_ascii=False, default=str))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main(sys.argv[1:])
