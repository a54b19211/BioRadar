"""The data-holdings page (M55) built from what the databases say now and the two hand-written files.

Three inputs:
  snapshot  Fabric's nightly reconciliation (fetch/inventory.py): per plan the count at that time, the
  site's own total, the gap, the
            verdict, the time span; the date it was reconciled. These are the "heavy" numbers: complete or
            not, gap, span.
  live      Fabric's light numbers that follow collection (fetch/inventory_live.py): per plan how many
  records arrived since that
            reconciliation, when the newest arrived, which plan is being collected now, the newest 20. The
            count on the page is the
            nightly count plus these. A number that could not be read this round is the last one with its
            time (as_of); one never read
            is shown as the nightly count with the reconciliation's time.
  counts    Atlas's counts for the "我们整理出来的" category.
Every word on the page comes from catalog.json, fields.json or status.py. A missing input never raises: the
page then has the same
categories, columns and field descriptions, the counts say 还没开始采 and the samples 暂时没有 (R9). No
number is made up: what could not
be read is None, and the page writes 暂时读不到."""

import re
from datetime import datetime

from bioradar.inventory import status as st
from bioradar.inventory.data import load_catalog, load_fields
from bioradar.inventory.privacy import strip_contacts

EMPTY_SNAPSHOT = {"snapshot_at": None, "watches": [], "samples": []}
SAMPLES = 20
NO_SAMPLES = "暂时没有"
STALE_AFTER = (
    90  # seconds: a light number older than this against the round's time is shown with its own time
)


def plans_of(column: dict) -> list[str]:
    return column.get("plans") or []


def date_plans(category: dict) -> list[str]:
    """The plans of the columns that take their date from the table window's rule (date_from_rows)."""
    return [p for c in fabric_columns(category) if c.get("date_from_rows") for p in plans_of(c)]


def fabric_columns(category: dict) -> list[dict]:
    return [c for c in category["columns"] if c.get("kind") != "atlas" and c.get("enabled", True)]


def fill(template: str, numbers: dict) -> str:
    """ "其中中国 {china_orgs|家}" with the numbers: "12 家"; a number the database cannot give yet, or 0, is
    written 还没统计 (a 0 is never shown)."""

    def one(found):
        value = numbers.get(found.group(1))
        return f"{value:,} {found.group(2)}" if isinstance(value, int) and value > 0 else st.NOT_COUNTED

    text = re.sub(r"\{(\w+)\|([^}]*)\}", one, template)
    # a phrase the numbers already carry whole ({drug_text}); one that cannot be given reads 还没统计
    return re.sub(r"\{(\w+)\}", lambda m: str(numbers.get(m.group(1)) or st.NOT_COUNTED), text)


def rounded(n: int) -> str:
    """"约 5.9 万" for a big count, "约 8,581" for a small one."""
    return f"约 {n / 10000:.1f} 万" if n >= 10000 else f"约 {n:,}"


def drug_phrases(counts: dict) -> dict:
    """12-02 ruling: the drug line says only what is linked, and how far it is checked; the 95 thousand names are not a
    drug count. From Atlas's drug_linking: linked, linked_ai_pass_pending_teacher, linked_teacher_passed, names_unchecked
    (names_unsure is not shown). Not given: nothing is made up."""
    link = counts.get("drug_linking")
    if not isinstance(link, dict) or not isinstance(link.get("linked"), int) or not isinstance(link.get("names_unchecked"), int):
        return {}
    pending, passed = link.get("linked_ai_pass_pending_teacher") or 0, link.get("linked_teacher_passed") or 0
    detail = counts.get("drugs_detail")
    merged = detail.get("merged") if isinstance(detail, dict) and isinstance(detail.get("merged"), int) else 0  # 规则并的也是认上的
    total = link["linked"] + merged
    if not passed and not merged:
        how = "AI 抽检通过、待老师复看"
    else:
        parts = [f"{pending:,} 个 AI 抽检通过、待老师复看"] if pending else []
        parts += [f"{passed:,} 个老师复看通过"] if passed else []
        parts += [f"{merged:,} 个规则并"] if merged else []
        how = "其中 " + "，".join(parts)
    linked, rest = f"认上的药 {total:,} 个", f"另有药名{rounded(link['names_unchecked'])}个还没核"
    return {"drug_linked_text": linked, "drug_note": f"（{how}），{rest}", "drug_text": f"{linked}（{how}），{rest}"}


def atlas_numbers(counts: dict | None) -> dict:
    counts = counts or {}
    kinds = counts.get("kinds") or {}
    numbers = {name: kinds.get(name) for name in ("org", "drug", "trial", "condition", "application")}
    numbers.update(
        {
            name: counts.get(name)
            for name in ("china_orgs", "jiangsu_orgs", "drugs_with_target", "trials_linked")
        }
    )
    numbers.update(drug_phrases(counts))
    return numbers


def rows_by_plan(snapshot: dict) -> dict:
    return {row["watch_id"]: row for row in snapshot.get("watches") or []}


def seconds_between(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()


def plan_rows(snapshot: dict, live: dict | None) -> dict:
    """{plan: row}: the nightly row with the light numbers put in. stored is the count now (nightly + arrived
    since), gap is the nightly
    gap less what arrived, as_of is when that count was true, stale says it is older than this round,
    last_at the newest arrival,
    collecting that this plan is being written now. A plan with no nightly row has no starting point and is
    not counted."""
    rows = {
        r["watch_id"]: dict(
            r,
            collecting=False,
            # 12-02 ruling: 正在采 is only for a first full read or a back-fill not yet at the bottom. A plan that
            # has been read to the bottom and is level with the site (or has no site total to be level with) and
            # is now read again is the daily update, not "still filling".
            first_pass=not (r.get("bottom_reached_at") and r.get("verdict") in ("ok", "unknown")),
            stale=False,
            as_of=snapshot.get("snapshot_at"),
            base_stored=r["stored"],
            base_gap=r.get("gap"),
            last_at=r.get("last_success_at"),
            # Fabric's light layer: is there an active run, is the entry in the scheduler's list (None: not said)
            active_run=((live or {}).get("plan_runs") or {}).get(r["watch_id"], {}).get("active_run"),
            in_schedule=((live or {}).get("plan_runs") or {}).get(r["watch_id"], {}).get("in_schedule"),
        )
        for r in snapshot.get("watches") or []
    }
    asked = (live or {}).get("asked_at")
    for source in ((live or {}).get("sources") or {}).values():
        added = source.get("added")
        # "added" is counted from the start of the snapshot that was newest when it was counted. One counted
        # before this snapshot (an older read of the light layer, or a remembered one) starts from the old
        # snapshot and already sits inside this one's stored: it is not added again.
        before = seconds_between(snapshot.get("snapshot_at"), source.get("added_as_of"))
        old_count = before is not None and before < 0
        for plan, n in (added or {}).items():
            row = rows.get(plan)
            if row is None:
                continue
            if old_count:
                n = None
            if n is not None:
                row["stored"] += n
                if isinstance(row.get("gap"), int) and row["gap"] > 0:
                    row["gap"] = max(row["gap"] - n, 0)
                row["as_of"] = source.get("added_as_of")
            lag = seconds_between(row["as_of"], asked)
            row["stale"] = n is None or (lag is not None and lag > STALE_AFTER)
            row["collecting"] = source.get("collecting_plan") == plan
            if len(added) == 1 or row["collecting"]:
                row["last_at"] = max(filter(None, [row["last_at"], source.get("newest_at")]), default=None)
        # a source that belongs whole to its plan(s) (one plan, or the shared topic searches): the count is what the database
        # holds now (Fabric's one grouped count), so a batch that was in flight when the nightly count was taken is not
        # lost; the gap is the nightly gap less what the count grew by
        total = source.get("total")
        if source.get("whole") and isinstance(total, int):
            for plan in added or {}:
                row = rows.get(plan)
                if row is not None:
                    grown = total - row["base_stored"]
                    row["stored"] = total
                    if isinstance(row["base_gap"], int) and row["base_gap"] > 0:
                        row["gap"] = max(row["base_gap"] - grown, 0)
        # being written now comes from the light layer alone: a source whose new rows could not be split
        # by plan (added empty or without a number) still says which plan is being written
        plan = source.get("collecting_plan")
        if plan in rows:
            rows[plan]["collecting"] = True
    return rows


def column_times(own: list[dict]) -> tuple:
    """Over a column's plan rows: the earliest dates, the latest dates, the newest arrivals, the
    as-of times of the numbers that
    are older than this round, and the site's own total when every plan has one."""
    firsts = [r["earliest_date"] for r in own if r.get("earliest_date")]
    lasts = [r["latest_date"] for r in own if r.get("latest_date")]
    done = [r["last_at"] for r in own if r.get("last_at")]
    stale = [r["as_of"] for r in own if r["stale"] and r["stored"]]
    totals = [r.get("site_total") for r in own]
    site = sum(totals) if totals and all(isinstance(t, int) for t in totals) else None
    return firsts, lasts, done, stale, site


def live_status(collecting: bool, status: dict, ui: dict, routine: bool = False) -> dict:
    """Being read now comes before every other state: 正在采 (kind live) for a column or a category with a plan
    that Fabric says is being written for the first full read or a back-fill (`collecting`). The state it would
    otherwise have goes on inside (_state). Being read again only as the daily update (`routine`) changes
    nothing: a complete one stays 已采齐 and says 每天更新 after it."""
    if collecting:
        return {"kind": "live", "text": ui["collecting"]}
    if routine and status["kind"] == st.OK and status["text"] == st.WORDS[st.OK]:
        return {"kind": st.OK, "text": status["text"] + ui["routine"]}
    return status


def column_stored(column: dict, own: list[dict]) -> int:
    """What a column holds: its plans' counts added. A column marked shared_total (the six topic searches share
    one source, an article can be found by several; Fabric gives every plan row the whole source's count and says
    the rows overlap) is that one count, not the plans added."""
    counts = [r["stored"] for r in own]
    return (max(counts, default=0)) if column.get("shared_total") else sum(counts)


def fabric_column(column: dict, rows: dict, now: datetime, ui: dict) -> dict:
    """One column row of a fabric category: counts added over its plans, the state over its plans."""
    own = [rows[p] for p in plans_of(column) if p in rows]
    stored = column_stored(column, own)
    kind, gap = st.combine(
        [
            st.plan_state(rows.get(p), column.get("fixed_status"))
            for p in plans_of(column)
            if not (stored and st.is_empty_and_even(rows.get(p)))
        ],
        mixed_gap=True,
    )
    if stored and column.get("fixed_status") == st.LATEST_MARK:
        kind, gap = st.LATEST, None  # read once, a plan of it not yet read does not make it 还在补
    firsts, lasts, done, stale, site = column_times(own)
    filling = any(r["collecting"] and r["first_pass"] for r in own)
    problems = [p for p in (st.run_problem(r, now) for r in own) if p]
    problem = st.STUCK if st.STUCK in problems else (st.UNQUEUED if problems else None)
    shown = live_status(
        filling,
        st.status(kind, gap),
        ui,
        routine=any(r["collecting"] for r in own) and not filling,
    )
    if problem and not filling:
        shown = {"kind": problem, "text": st.problem_text(problem, max(done, default=None))}
    else:
        shown = st.with_last_read(shown, max(done, default=None))
    if stored and column.get("fixed_text") and kind == st.PAUSED and not problem and not filling:
        shown = {"kind": st.OK, "text": column["fixed_text"]}  # the column says in its own words what a stopped read means
    return {
        "id": column["id"],
        "name": column["name"],
        "note": column.get("note", ""),
        "url": column.get("official_url"),
        "stored": stored,
        "table": stored > 0,
        "count": st.count_text(stored, column.get("unit", "条")),
        "status": shown,
        "span": st.span_text(
            min(firsts, default=None), max(lasts, default=None), column.get("since_text", ""), now.date()
        ),
        "fresh": st.clock(max(done, default=None), "计划中" if not stored else "—"),
        "collecting": any(r["collecting"] for r in own),
        "date_label": column.get("date_label"),
        "as_of": st.clock(min(stale, default=None), None) if stale else None,
        "site_total": site,
        "site_note": ui["site_total_note"].format(n=f"{site:,}", unit=column.get("unit", "条"))
        if site
        else None,
        "_first": min(firsts, default=None),
        "_last": max(lasts, default=None),
        "_done": max(done, default=None),
        "_state": (kind, gap),
        "_filling": filling,
        "_problem": problem,
    }


def atlas_column(column: dict, numbers: dict, ui: dict) -> dict:
    """One column row of "我们整理出来的": the number from Atlas; nothing counted yet reads 还没开始采."""
    value = numbers.get(column["count_key"])
    has = isinstance(value, int) and value > 0
    kind = st.SHORT if has else st.NONE
    shown = numbers.get(column.get("count_text_key") or "")  # a column whose count line is a phrase (the drug line)
    return {
        "id": column["id"],
        "name": column["name"],
        "note": fill(column.get("note", ""), numbers),
        "url": None,
        "stored": value if has else 0,
        "table": has,
        "count": shown or (st.WORDS[st.NONE] if column.get("count_text_key") else st.count_text(value or 0, column.get("unit", "个"))),
        "status": {"kind": st.OK, "text": st.ONGOING} if has else st.status(kind, None),  # no site total to reconcile
        "span": column.get("since_text", ""),
        "fresh": ui["made_fresh"] if has else "计划中",
        "collecting": False,
        "as_of": None,
        "site_total": None,
        "site_note": None,
        "_first": None,
        "_last": None,
        "_done": None,
        "_state": (kind, None),
        "_filling": False,
        "_problem": None,
    }


def unfiled_by_category(catalog: dict, rows: dict, live: dict | None) -> dict:
    """{category: originals that hang on no entry of the list, or None when not readable}. Fabric's light layer gives, for
    a source with several plans, how many current records the source holds ("total"); what the plans' counts on this
    page do not add up to is the unfiled part (a record whose entry key is no plan's). A source with one plan, or the
    shared-total topic searches, has none. Each source's part goes to the first category that has one of its plans."""
    owner, shared = {}, set()
    for category in catalog["categories"]:
        for column in category["columns"]:
            if column.get("kind") == "atlas":
                continue
            for plan in plans_of(column):
                owner.setdefault(plan, category["id"])
                if column.get("shared_total"):
                    shared.add(plan)
    out = {c["id"]: 0 for c in catalog["categories"] if not any(x.get("kind") == "atlas" for x in c["columns"])}
    for source in ((live or {}).get("sources") or {}).values():
        plans = list((source.get("added") or {}).keys())
        if source.get("whole") or len(plans) < 2 or any(p in shared for p in plans):
            continue
        category = next((owner[p] for p in plans if p in owner), None)
        if category not in out:
            continue
        total = source.get("total")
        if total is None or out[category] is None:
            out[category] = None
            continue
        out[category] += max(total - sum(rows[p]["stored"] for p in plans if p in rows), 0)
    return out


def unfiled_column(category: dict, count: int | None, ui: dict) -> dict:
    """The last row of a category: originals of the category's sources that hang on no entry above (so the category's
    total, and the page's total, always add up to what the database holds)."""
    unit = category.get("unit", "条")
    known = count is not None
    return {
        "id": "_unfiled",
        "name": ui["unfiled_name"],
        "note": ui["unfiled_note"],
        "url": None,
        "stored": count or 0,
        "table": False,
        "count": (f"{count:,} {unit}" if count else ui["unfiled_none"]) if known else st.NOT_COUNTED,
        "status": {"kind": st.OK if not count else st.SHORT, "text": ui["unfiled_ok"] if not count else ui["unfiled_some"]},
        "span": "",
        "fresh": "—",
        "collecting": False,
        "date_label": None,
        "as_of": None,
        "site_total": None,
        "site_note": None,
        "_first": None,
        "_last": None,
        "_done": None,
        "_state": None,
        "_filling": False,
        "_problem": None,
    }


def category_columns(category: dict, rows: dict, numbers: dict, now: datetime, ui: dict, unfiled=0) -> list[dict]:
    out = []
    for column in category["columns"]:
        if column.get("enabled", True):
            out.append(
                atlas_column(column, numbers, ui)
                if column.get("kind") == "atlas"
                else fabric_column(column, rows, now, ui)
            )
    if not any(c.get("kind") == "atlas" for c in category["columns"]):
        out.append(unfiled_column(category, unfiled, ui))
    return out


def category_summary(
    category: dict, columns: list[dict], numbers: dict, now: datetime, ui: dict | None = None
) -> dict:
    """The card of one category on the overview page (and the numbers at the top of its own page). All columns
    alike: that state;
    any mix: 还在补 only. A category of only latest-segment entries ignores the ones not started."""
    stored = sum(c["stored"] for c in columns)
    firsts, lasts = [c["_first"] for c in columns if c["_first"]], [c["_last"] for c in columns if c["_last"]]
    done = [c["_done"] for c in columns if c["_done"]]
    states = [c["_state"] for c in columns if c["_state"]]
    latest_only = bool(columns) and all(
        c.get("fixed_status") == st.LATEST_MARK for c in category["columns"] if c.get("enabled", True)
    )
    if latest_only:
        # a category of only "latest segment" entries: one not started yet does not hold the others back
        states = [x for x in states if x[0] != st.NONE] or states
    kind, gap = st.combine(states, mixed_gap=False)
    if {k for k, _ in states} == {st.OK, st.LATEST}:
        kind, gap = st.OK, None  # every entry complete or "latest segment only": nothing is missing
    made = any(c.get("kind") == "atlas" for c in category["columns"])
    filling = any(c["_filling"] for c in columns)
    count = st.count_text(stored, category.get("unit", "条"))
    if category.get("count_template") and stored:
        count = fill(category["count_template"], numbers)
    span = (
        category.get("span_text", "")
        if category.get("span_fixed") or latest_only  # only the newest segment: no "from year" to claim
        else st.span_text(
            min(firsts, default=None), max(lasts, default=None), category.get("span_text", ""), now.date()
        )
    )
    return {
        "id": category["id"],
        "name": category["name"],
        "what": category["what"],
        "status": live_status(
            filling,
            {"kind": st.OK, "text": st.ONGOING} if made else st.status(kind, gap),  # no reconciliation to say more
            ui or load_catalog()["ui"],
            routine=any(c["collecting"] for c in columns) and not filling,
        ),
        "count": count,
        "span": span,
        "fresh": st.clock(max(done, default=None), category.get("fresh_text", "计划中")),
        "collecting": any(c["collecting"] for c in columns),
        "source": category.get("source_text", ""),
        "stored": stored,
        # what the category is underneath the "正在采" that may cover it (the sentence at the top counts by it)
        "_kind": "made" if made else kind,
        "_filling": filling,
        # entries of the category that are stuck (said beside the category's own state, never instead of it)
        "stuck": sum(1 for c in columns if c["_problem"] == st.STUCK),
        "unqueued": sum(1 for c in columns if c["_problem"] == st.UNQUEUED),
    }


def plain_sentence(cards: list[dict], ui: dict) -> str:
    """The one plain sentence at the top of the overview, counted from the cards now: "8 类里 3 类已采齐，4 类正在采，
    1 类只采最近一段"，then each of the other states that is not empty (还在补、还没开始采、已暂停, and the category we put
    together ourselves). A category being written now is counted as 正在采 whatever it would otherwise be."""
    counts: dict[str, int] = {}
    for card in cards:
        name = "live" if card["_filling"] else card["_kind"]
        counts[name] = counts.get(name, 0) + 1
    text = ui["plain"].format(
        total=len(cards),
        ok=counts.get(st.OK, 0),
        live=counts.get("live", 0),
        latest=counts.get(st.LATEST, 0),
    )
    for name in (st.SHORT, st.NONE, st.PAUSED, "made"):
        if counts.get(name):
            text += ui["plain_" + name].format(n=counts[name])
    return text


def sample_dict(
    s: dict, column: str, live: bool, spec: dict | None = None, dates: dict | None = None
) -> dict:
    """spec is the column's list entry: its own date label, and its official page for a record that has
    no address of its own (then url_is_page says so). dates is {version: date} as the table window has
    it, for a column that takes its date from there (the light layer uses the default rule)."""
    spec = spec or {}
    dated = (dates or {}).get(s["version_id"]) if spec.get("date_from_rows") else None
    own = s.get("url")
    return {
        "title": s["title"],
        "column": column,
        "dated": dated or s.get("dated") or "—",
        "date_label": spec.get("date_label"),
        "arrived": st.clock(s.get("received_at"), ""),
        "url": own or spec.get("official_url"),
        "url_is_page": bool(not own and spec.get("official_url")),
        "body": strip_contacts(s.get("body_head")),
        "attachments": s.get("attachments") or [],
        "admin_notice": bool(s.get("admin_notice")),
        "_sort": s.get("received_at") or s.get("dated") or "",
        "_version": s["version_id"],
        "_live": live,
    }


def samples_of(category: dict, snapshot: dict, live: dict | None, dates: dict | None = None) -> list[dict]:
    """The newest 20 of the category. From the light layer (what was stored last, newest first)
    when it has any
    for these columns;
    otherwise the nightly list (newest by official date)."""
    names = {plan: column["name"] for column in fabric_columns(category) for plan in plans_of(column)}
    specs = {plan: column for column in fabric_columns(category) for plan in plans_of(column)}
    fresh = [
        sample_dict(s, names[s["watch_id"]], True, specs[s["watch_id"]], dates)
        for source in ((live or {}).get("sources") or {}).values()
        for s in source.get("samples") or []
        if s.get("watch_id") in names
    ]
    if fresh:
        fresh.sort(key=lambda s: s["_sort"], reverse=True)
        return fresh[:SAMPLES]
    old = [
        dict(
            sample_dict(s, names[s["watch_id"]], False, specs[s["watch_id"]]),
            _sort=(s.get("dated") or "", -s["rank"]),
        )
        for s in snapshot.get("samples") or []
        if s["watch_id"] in names
    ]
    old.sort(key=lambda s: s["_sort"], reverse=True)
    return old[:SAMPLES]


def field_rows(category_id: str, fields: dict) -> dict:
    given = (fields.get("categories") or {}).get(category_id) or {}
    return {
        "rows": [
            {"name": f["name"], "use": f["use"], "example": f["example"], "where": f["where"]}
            for f in given.get("fields", [])
        ],
        "note": given.get("note", ""),
    }


def reading(live: dict | None, snapshot: dict) -> dict:
    """What the page says about its own freshness: when the numbers were read, when reconciled, whether the
    light layer was readable."""
    return {
        "read_at": st.clock_seconds((live or {}).get("asked_at")),
        "live_ok": bool(live and live.get("sources")),
        "reconciled_at": st.clock(snapshot.get("snapshot_at"), None),
    }


def ticker_pool(category: dict, snapshot: dict, live: dict | None) -> list[dict]:
    """The category's newest samples that may roll in the 刚刚入库 line: Fabric tags administrative
    notices (the review centre's hiring, Party work, budgets, purchasing; fetch/admin_notice.json) and
    those stay out of it. They are only tagged: the columns, the samples below and the table window
    still have them."""
    return [s for s in samples_of(category, snapshot, live) if not s.get("admin_notice")]


LEDGER_EMPTY = {"ok": False}


def ledger_card(got: dict | None) -> dict:
    """The status card as the page shows it: Fabric's card with every line run through the contact
    filter. Fabric writes the words (Chinese, no internal ids); nothing is added here.
    Missing: {"ok": false}."""
    card = (got or {}).get("card")
    if not isinstance(card, dict) or not isinstance(card.get("columns"), list):
        return dict(LEDGER_EMPTY)
    columns = [
        {
            "title": str(c.get("title", "")),
            "big": str(c.get("big", "")),
            "unit": str(c.get("unit", "")),
            "lines": clean_lines(c.get("lines")),
            "red": clean_lines(c.get("red")),
        }
        for c in card["columns"]
    ]
    red = clean_lines(card.get("red"))
    return {"ok": True, "generated_at": card.get("generated_at"), "columns": columns, "red": red}


def clean_lines(items) -> list[str]:
    return [strip_contacts(str(x)) for x in items or []]


def ticker_samples(category: dict, samples: list[dict], catalog: dict) -> list[tuple]:
    """One category's newest stored samples for the 刚刚入库 line, as (sort key, title, arrived). A category listed in
    catalog["ticker_since"] (the papers: their query was narrowed to human drugs and diseases on 2026-12-02, and the
    stored papers cannot be told apart by the old and new query) shows only what arrived at or after that time."""
    since = (catalog.get("ticker_since") or {}).get(category["id"])
    if since:
        cut = datetime.fromisoformat(since)
        samples = [s for s in samples if arrived_after(s["_sort"], cut)]
    return [(s["_sort"], s["title"], s["arrived"]) for s in samples]


def arrived_after(stamp, cut: datetime) -> bool:
    try:
        when = datetime.fromisoformat(str(stamp))
    except ValueError:
        return False
    return when >= cut if when.tzinfo else when.replace(tzinfo=cut.tzinfo) >= cut


TICKER_MAX = 8


def rolling(per_category: list[list[tuple]]) -> list[dict]:
    """The 刚刚入库 line takes turns across the categories (trials, review, notices, papers ...): the newest of each in
    catalog order, then the second newest of each, up to TICKER_MAX. Before, the four newest overall, which one busy
    category (the papers) filled entirely."""
    lines = []
    for rank in range(max((len(c) for c in per_category), default=0)):
        for items in per_category:
            if rank < len(items) and len(lines) < TICKER_MAX:
                lines.append({"title": items[rank][1], "arrived": items[rank][2]})
    return lines


def overview(
    snapshot: dict | None, live: dict | None, counts: dict | None, now: datetime, catalog=None
) -> dict:
    catalog, snapshot = catalog or load_catalog(), snapshot or EMPTY_SNAPSHOT
    ui, numbers, rows = catalog["ui"], atlas_numbers(counts), plan_rows(snapshot or EMPTY_SNAPSHOT, live)
    unfiled = unfiled_by_category(catalog, rows, live)
    cards, columns_total, collecting, tick = [], 0, 0, []
    for category in catalog["categories"]:
        columns = category_columns(category, rows, numbers, now, ui, unfiled.get(category["id"], 0))
        card = category_summary(category, columns, numbers, now)
        cards.append(card)
        if not any(c.get("kind") == "atlas" for c in category["columns"]):
            columns_total += len([c for c in columns if c["id"] != "_unfiled"])
            collecting += card["collecting"]
            tick.append(
                ticker_samples(
                    category, [s for s in ticker_pool(category, snapshot, live)[:4] if s["_live"]], catalog
                )
            )
    largest = max((c["stored"] for c in cards if c["id"] != "made"), default=0)
    originals = sum(c["stored"] for c in cards if c["id"] != "made")
    return {
        **reading(live, snapshot),
        "ui": ui,
        "intro": catalog["intro"],
        "plain": plain_sentence(cards, ui),
        "total": f"{originals:,}" if originals else st.WORDS[st.NONE],
        "facts": [
            {"label": ui["total_categories"], "value": f"{len(cards)} 类"},
            {"label": ui["total_columns"], "value": f"{columns_total} 个"},
            {"label": ui["total_collecting"], "value": f"{collecting} 类"},
        ],
        "ticker": rolling(tick),
        "categories": [
            {
                **{k: v for k, v in c.items() if k != "stored"},
                "share": round(c["stored"] / largest * 100) if largest and c["id"] != "made" else 0,
                "has_data": c["stored"] > 0,
            }
            for c in cards
        ],
        "provenance": catalog["provenance"],
    }


def numbers(snapshot: dict | None, live: dict | None, counts: dict | None, now: datetime, catalog=None) -> dict:
    """The plain numbers the 业务全景 page reads (M58): original counts by category, Atlas's object counts,
    the graph base when Atlas reports one. A number
    that cannot be read is None; nothing is made up."""
    catalog, snapshot = catalog or load_catalog(), snapshot or EMPTY_SNAPSHOT
    ui, nums, rows = catalog["ui"], atlas_numbers(counts), plan_rows(snapshot, live)
    unfiled = unfiled_by_category(catalog, rows, live)
    stored, by_column, status_by_column = {}, {}, {}
    for category in catalog["categories"]:
        if any(c.get("kind") == "atlas" for c in category["columns"]):
            continue
        columns = category_columns(category, rows, nums, now, ui, unfiled.get(category["id"], 0))
        stored[category["id"]] = sum(c["stored"] for c in columns)
        for column in columns:  # one source alone, e.g. "trials/ct" is ClinicalTrials.gov only
            by_column[f"{category['id']}/{column['id']}"] = column["stored"]
            status_by_column[f"{category['id']}/{column['id']}"] = column["status"]["text"]
    kinds = (counts or {}).get("kinds")
    return {
        **reading(live, snapshot),
        "counts_ok": counts is not None,
        "originals": sum(stored.values()),
        "originals_by_category": stored,
        "originals_by_column": by_column,
        "status_by_column": status_by_column,
        "objects": {k: v for k, v in (kinds or {}).items() if isinstance(v, int)},
        "drug_text": nums.get("drug_text"),
        "graph": (counts or {}).get("graph"),
    }


def category_page(
    category_id: str,
    snapshot: dict | None,
    live: dict | None,
    counts: dict | None,
    now: datetime,
    catalog=None,
    fields=None,
    dates: dict | None = None,
) -> dict | None:
    catalog, fields = catalog or load_catalog(), fields or load_fields()
    category = next((c for c in catalog["categories"] if c["id"] == category_id), None)
    if category is None:
        return None
    snapshot = snapshot or EMPTY_SNAPSHOT
    numbers = atlas_numbers(counts)
    rows = plan_rows(snapshot, live)
    columns = category_columns(
        category, rows, numbers, now, catalog["ui"], unfiled_by_category(catalog, rows, live).get(category["id"], 0)
    )
    summary = category_summary(category, columns, numbers, now)
    made = any(c.get("kind") == "atlas" for c in category["columns"])
    return {
        **reading(live, snapshot),
        "ui": catalog["ui"],
        **{
            k: summary[k]
            for k in ("id", "name", "what", "status", "count", "span", "fresh", "source", "collecting", "stuck", "unqueued")
        },
        "sources": category.get("sources", []),
        "columns": [{k: v for k, v in c.items() if k != "stored"} for c in columns],
        "fields": field_rows(category["id"], fields),
        "samples": [] if made else samples_of(category, snapshot, live, dates),
        "no_samples": NO_SAMPLES,
    }


def public(value):
    """What goes out to the page: every key that starts with an underscore (internal numbers, version refs)
    removed."""
    if isinstance(value, dict):
        return {k: public(v) for k, v in value.items() if not k.startswith("_")}
    if isinstance(value, list):
        return [public(v) for v in value]
    return value
