"""The small rules of the data-holdings page (M55): what a plan, a column or a category is called ("齐不齐"),
how a count,
a time span and a freshness are written. Pure functions over the snapshot rows; no I/O.

The status words are fixed, five of them:
  ok      已采齐
  short   还在补 (with "，差 N 条" when every short plan has a known gap)
  none    还没开始采 (also: the plan has no data in the database; a count of 0 is never shown)
  latest  只采最近一段 (only a column the list marks so, i.e. no site total and a read that stops at the segment
          limit, and only while the database has data for it; before that 还没开始采, while reading 正在采)
  paused  已暂停 (the plan is not scheduled any more but has data: the real count is shown)
A category that mixes several states shows only 还在补 (complete + latest-only entries: 已采齐)."""

from datetime import date, datetime, timedelta, timezone

OK, SHORT, NONE, LATEST, PAUSED, STUCK, UNQUEUED = "ok", "short", "none", "latest", "paused", "stuck", "unqueued"
STUCK_AFTER = timedelta(hours=6)  # an unfinished entry with no new read for this long is shown 卡住, never 在跑
LATEST_MARK = "只看最新"  # what catalog.json writes in fixed_status for such a column
WORDS = {OK: "已采齐", SHORT: "还在补", NONE: "还没开始采", LATEST: "只采最近一段", PAUSED: "已暂停"}
ONGOING = "持续整理中"  # the category of what we put together ourselves: no site total to reconcile against
NOT_COUNTED = "还没统计"  # only for the numbers of the "我们整理出来的" category
BEIJING = timezone(timedelta(hours=8))


def plan_state(row: dict | None, fixed: str | None) -> tuple[str, int | None]:
    """(kind, gap) of one plan from its snapshot row. No row or no data: none. Data but not scheduled: paused.
    Marked
    latest-only in the list: latest. Otherwise by the reconciliation verdict: ok, or short with the gap when
    it is known."""
    if not row or not row.get("stored"):
        return NONE, None
    # a latest-only column is never "paused": it is meant to keep just the newest
    if fixed == LATEST_MARK:
        return LATEST, None
    if not row.get("scheduled") and row.get("state") != "running":  # a back-fill under way is still being filled
        return PAUSED, None
    if row.get("verdict") == "ok":
        return OK, None
    gap = row.get("gap")
    return SHORT, gap if isinstance(gap, int) and gap > 0 else None


def with_last_read(shown: dict, moment: str | None) -> dict:
    """The words of an entry's run, each with the time it was last read: 在跑, 采完 (a complete one, 已采齐 inside a
    column), and the ones in between (还在补, 只采最近一段, 已暂停). Nothing read: the words alone."""
    text = shown["text"].replace(WORDS[OK], "采完", 1) if shown["kind"] == OK else shown["text"]
    if moment and shown["kind"] in ("live", OK, SHORT, LATEST, PAUSED):
        text += f"，最后读取 {clock(moment, None)}"
    return {**shown, "text": text}


def run_problem(row: dict | None, now: datetime) -> str | None:
    """12-02 ruling, for an entry Fabric says is running (state running) that is not complete (verdict not ok), holds data,
    is not being written now (collecting) and has had no new read for STUCK_AFTER (last_at: Fabric's last success or the
    newest arrival; none known counts as too long for 没排上 only):
      stuck     there is an active run (or Fabric did not say) but it has read nothing new: 卡住
      unqueued  Fabric says there is no active run and the entry is not in the scheduler's list (list unknown counts as
                not in it): nobody is pushing it on, 调度没排上
    Anything else (read lately, in the list and between runs, complete) is None: the usual state words."""
    if not row or row.get("state") != "running" or row.get("verdict") == "ok" or row.get("collecting"):
        return None
    if not row.get("stored"):
        return None
    last = row.get("last_at")
    if last and now - datetime.fromisoformat(last) <= STUCK_AFTER:
        return None
    if row.get("active_run") is False:
        return None if row.get("in_schedule") is True else UNQUEUED  # in the list: the scheduler will pick it up
    # a read time that cannot be told (an entry that shares its source with others and is not being written) is no
    # proof of a stall: only a known old read says stuck
    return STUCK if last else None


def problem_text(kind: str, moment: str | None) -> str:
    """ "卡住，最后读取 12-01 16:05" / "没排上，最后读取 12-01 16:05" (Beijing); no read known: "没有读取记录"."""
    word = "卡住" if kind == STUCK else "没排上"
    return f"{word}，最后读取 {clock(moment, None)}" if moment else f"{word}，没有读取记录"


def is_empty_and_even(row: dict | None) -> bool:
    """A plan that holds nothing and whose reconciliation says nothing is missing (verdict ok): the site
    has no record for it either. Beside plans that hold data it is not "还没开始采", it is complete."""
    return bool(row) and not row.get("stored") and row.get("scheduled") and row.get("verdict") == "ok"


def combine(states: list[tuple[str, int | None]], mixed_gap: bool) -> tuple[str, int | None]:
    """One state from several. All alike: that state (short: the gaps added when all are known). A mix of ok
    and short:
    short, with the gaps added only if mixed_gap is true and every short member's gap is known. Any other
    mix: short, no number."""
    if not states:
        return NONE, None
    kinds = {kind for kind, _ in states}
    shorts = [gap for kind, gap in states if kind == SHORT]
    known = shorts and all(gap is not None for gap in shorts)
    if len(kinds) == 1:
        return (SHORT, sum(shorts) if known else None) if kinds == {SHORT} else (next(iter(kinds)), None)
    if kinds <= {OK, SHORT} and mixed_gap:
        return SHORT, sum(shorts) if known else None
    return SHORT, None


def status(kind: str, gap: int | None) -> dict:
    text = WORDS[kind] + (f"，差 {gap:,} 条" if kind == SHORT and gap else "")
    return {"kind": kind, "text": text}


def count_text(stored: int, unit: str) -> str:
    """ "1,448 项"; nothing stored: "还没开始采" (never 0)."""
    return f"{stored:,} {unit}" if stored else WORDS[NONE]


def span_text(earliest: str | None, latest: str | None, written: str, today: date) -> str:
    """The span of the dates in the database: "2016 年至今" when the newest is recent, "2016–2021 年"
    otherwise. Without
    dates: the words the list gives."""
    if not earliest or not latest:
        return written
    first, last = int(earliest[:4]), int(latest[:4])
    if last >= today.year - 1:
        return f"{first} 年至今"
    return f"{first} 年" if first == last else f"{first}–{last} 年"


def fresh_text(moment: str | None, now: datetime, written: str) -> str:
    """ "今天" or "N 天前" (Beijing dates); no time known: the words the list gives."""
    if not moment:
        return written
    then = datetime.fromisoformat(moment).astimezone(BEIJING).date()
    days = (now.astimezone(BEIJING).date() - then).days
    return "今天" if days <= 0 else f"{days} 天前"


def clock(moment: str | None, written: str | None) -> str | None:
    """A moment as Beijing "11-30 21:02"; no moment known: the words given."""
    if not moment:
        return written
    return datetime.fromisoformat(moment).astimezone(BEIJING).strftime("%m-%d %H:%M")


def clock_seconds(moment: str | None) -> str | None:
    """ "21:02:15" in Beijing time (the page's "数据更新于")."""
    return datetime.fromisoformat(moment).astimezone(BEIJING).strftime("%H:%M:%S") if moment else None


def date_key(value: str | None) -> str:
    """Sorts dates written YYYY, YYYY-MM or YYYY-MM-DD; none sorts last in a descending order."""
    return value or ""
