"""The first real card (a phase 2 trial of a Chinese company, week 2026-11-30): the registry difference
between the two versions as one material, the three watched fields written by the program (old -> new,
with the estimated / actual type and the date precision), Chinese words for the registry codes, the gate
sentence, the link of the material, and the standing list of silent trials that lets a trial go. The
contact names are made-up values. SQLite, no network."""

import re
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bioradar import db, vocab
from bioradar.app import app
from bioradar.config import settings
from bioradar.research import cards, overdue, trial_view

NCT = "NCT07028268"
URL = f"https://clinicaltrials.gov/study/{NCT}"
HEAD = "登记方在 2026-11-30 公布的更新中，"


def side(value):
    return {"present": value is not None, "value": value}


def change(field, old, new, **detail):
    return {
        "field": field,
        "material": True,
        "old_value": side(old),
        "new_value": side(new),
        "detail": detail,
    }


SITE = {
    "zip": "000000",
    "city": "Guangzhou",
    "state": "Guangdong",
    "country": "China",
    "facility": "Test Hospital",
}
OLD_SITE = {
    **SITE,
    "status": "RECRUITING",
    "contacts": [{"name": "Test Contact A", "role": "PRINCIPAL_INVESTIGATOR"}],
}

DIFF = [
    change(
        "_unmapped", None, None, changed_paths=["/protocolSection/contactsLocationsModule/centralContacts"]
    ),
    change("enrollment", 210, 240, delta=30),
    change("enrollment_type", "ESTIMATED", "ACTUAL"),
    change("locations", [OLD_SITE], [SITE], count_before=1, count_after=1),
    change("primary_completion_date", "2025-12", "2026-12", days=365, direction="later", precision="month"),
    change("status", "RECRUITING", "ACTIVE_NOT_RECRUITING"),
]
EVENTS = [
    {
        "kind": "completion_delay",
        "class": "deviation",
        "field": "primary_completion_date",
        "old": "2025-12",
        "new": "2026-12",
        "detail": {"days": 365, "direction": "later", "precision": "month"},
    },
    {
        "kind": "status:ACTIVE_NOT_RECRUITING",
        "class": "normal",
        "field": "status",
        "old": "RECRUITING",
        "new": "ACTIVE_NOT_RECRUITING",
        "detail": None,
    },
]
FACTS = {
    "phase": ["PHASE2"],
    "status": "ACTIVE_NOT_RECRUITING",
    "enrollment": 240,
    "enrollment_type": "ACTUAL",
    "primary_completion_date": "2026-12",
    "primary_completion_date_type": "ESTIMATED",
    "design_info": {"allocation": "RANDOMIZED"},
    "interventions": [{"type": "DRUG"}],
    "lead_sponsor": {"name": "Suzhou Test Pharma Co., Ltd.", "class": "INDUSTRY"},
}
CURRENT = {"facts": FACTS, "first_seen_at": "2026-12-01T07:00:00Z"}
PREVIOUS = {"source_updated_at": {"value": "2025-12-31"}, "first_seen_at": "2026-11-27T05:00:00Z"}


def signal(**kw):
    return {
        "signal_type": "S1",
        "object_key": NCT,
        "version_id": "v2",
        "from_version_id": "v1",
        "title": "A Trial of a Test Injection",
        "url": URL,
        "events": EVENTS,
        "gate": {"pass": True, "is_drug": True, "industry": True, "weights": ["key_trial"]},
        "scope": {"china_sponsor": True, "jiangsu_site": False},
        "event_date": "2026-11-30",
        "first_seen_at": "2026-12-01T07:00:00Z",
        "trial": {
            "phase": ["PHASE2"],
            "sponsor": {
                "name": "Suzhou Test Pharma Co., Ltd.",
                "country": "CN",
                "country_method": "model",
                "china": True,
            },
        },
        "diff": DIFF,
        "text": "registry text",
        **kw,
    }


def test_the_three_watched_fields_are_written_old_to_new_with_their_types():
    texts = [f["text"] for f in cards.template_facts(signal(), CURRENT)]
    assert texts == [
        HEAD + "主要完成日期由 2025-12（预计）改为 2026-12（预计），推迟约一年（登记只精确到月）。",
        HEAD + "试验状态由“招募中”改为“进行中，不再招募”。",
        HEAD + "入组人数由预计 210 人改为实际 240 人。",
    ]
    assert not any(re.search(r"[A-Z]{4,}", t) for t in texts)


def test_the_difference_is_one_material_with_the_link_and_both_collection_days():
    mats = cards.materials(signal(), CURRENT, PREVIOUS)
    m1 = mats[0]
    assert m1["url"] == URL and mats[1]["url"] == URL
    lines = m1["text"].split("\n")
    assert f"原文网址：{URL}" in lines
    assert (
        "采集日：上一版 2026-11-27，本版 2026-12-01；官方网站只显示最新一版，上一版以我们当时存下的原件为准"
        in lines
    )
    assert lines[lines.index("两版差别（旧 → 新）：") + 1 :][:3] == [
        "主要完成日期：2025-12（预计） → 2026-12（预计）；推迟约一年（登记只精确到月）",
        "试验状态：招募中 → 进行中，不再招募",
        "入组人数：210（预计） → 240（实际）",
    ]
    assert lines[-1] == "同一次更新里还改了：登记原件里的其他内容，试验点"
    # every value of every program sentence is word for word in m1 (what BioCheck is given to judge by)
    assert cards.missing_values(cards.template_facts_with_values(signal(), CURRENT), m1["text"]) == []


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("2025-12-15", "2026-03-20", "推迟 95 天"),
        ("2025-12", "2026-05", "推迟约 5 个月（登记只精确到月）"),
        ("2025-12", "2026-12", "推迟约一年（登记只精确到月）"),
        ("2025-12", "2027-03", "推迟约一年 3 个月（登记只精确到月）"),
        ("2025-12", "2027-12", "推迟约两年（登记只精确到月）"),
        ("2025-12-15", "2026-12", "推迟约一年（登记只精确到月）"),
        ("2026-06", "2026-03", "提前约 3 个月（登记只精确到月）"),
        ("2026-06-30", "2026-06-01", "提前 29 天"),
        ("2026-06", "2026-06-20", "只是同一个月内的调整（登记只精确到月）"),
        ("2026-06", "2026-06", None),
    ],
)
def test_how_far_the_date_moved_follows_the_precision(old, new, expected):
    assert cards.shift_text(old, new) == expected


@pytest.mark.parametrize(
    ("old_type", "new_type", "text"),
    [
        ("ESTIMATED", "ACTUAL", "入组人数由预计 210 人改为实际 240 人"),
        ("ACTUAL", "ACTUAL", "实际入组人数由 210 人改为 240 人"),
        ("ESTIMATED", "ESTIMATED", "预计入组人数由 210 人改为 240 人"),
        ("ACTUAL", "ESTIMATED", "入组人数由实际 210 人改回预计 240 人"),
        (None, None, "入组人数由 210 人改为 240 人"),
    ],
)
def test_enrollment_sentence_by_the_two_types(old_type, new_type, text):
    assert cards._enrollment_after(210, 240, old_type, new_type) == text


def test_only_the_type_changing_still_gives_an_enrollment_sentence_and_no_change_gives_none():
    diff = [change("enrollment_type", "ESTIMATED", "ACTUAL")]
    got = cards.template_facts(signal(events=[], diff=diff), CURRENT)
    assert [f["text"] for f in got] == [HEAD + "入组人数由预计 240 人改为实际 240 人。"]
    assert cards.template_facts(signal(events=[], diff=[change("locations", [], [])]), CURRENT) == []


def test_a_date_change_that_is_no_event_is_written_too():
    diff = [change("primary_completion_date", "2026-01-10", "2026-02-20")]
    got = [f["text"] for f in cards.template_facts(signal(events=[], diff=diff), CURRENT)]
    assert got == [HEAD + "主要完成日期由 2026-01-10（预计）改为 2026-02-20（预计），推迟 41 天。"]


def test_the_key_trial_line_names_the_type_of_the_enrollment():
    line = cards._key_trial_line(signal(), FACTS)
    assert line == "关键试验：随机对照，实际入组 240 人"
    estimated = {**FACTS, "enrollment_type": "ESTIMATED"}
    diff = [change("enrollment", 210, 240), change("enrollment_type", "ESTIMATED", "ESTIMATED")]
    assert cards._key_trial_line(signal(diff=diff), estimated) == "关键试验：随机对照，预计入组 240 人"


def test_why_opens_with_the_gates_in_one_sentence_and_shows_no_registry_code():
    lines = cards.why(signal(), CURRENT)
    assert lines[0] == (
        "进范围：二期、中国申办方；有份量：关键试验（随机对照、入组不少于 200 人）；"
        "事件：主要完成日期推迟 180 天以上"
    )
    assert lines[1] == "对象：药物试验，二期"
    assert "（登记库类别 企业）" in lines[2]
    assert "关键试验：随机对照，实际入组 240 人" in lines
    assert not any(re.search(r"[A-Z]{4,}", x) for x in lines)


def test_the_gate_sentence_for_other_phases_scopes_and_events():
    sig = signal(
        scope={"china_sponsor": False, "jiangsu_site": True},
        trial={"phase": ["PHASE2", "PHASE3"], "sponsor": {}},
        gate={"weights": ["key_trial", "jiangsu_site"]},
        events=[
            {"kind": "enrollment_cut", "class": "deviation", "field": "enrollment", "old": 10, "new": 5},
            {
                "kind": "status:TERMINATED",
                "class": "deviation",
                "field": "status",
                "old": None,
                "new": "TERMINATED",
            },
            {"kind": "status:COMPLETED", "class": "normal", "field": "status"},
        ],
    )
    assert cards.gate_sentence(sig, FACTS) == (
        "进范围：二/三期、江苏有试验点；有份量：关键试验（三期）、江苏有试验点；"
        "事件：预计入组人数下调 30% 以上、试验状态变为“已终止”"
    )


def test_event_names_use_the_word_list():
    assert cards.event_text("status:ACTIVE_NOT_RECRUITING") == "状态变为 进行中，不再招募"
    assert cards.event_text("enrollment_cut") == "预计人数下调"


def test_one_word_table_for_the_site():
    assert vocab.zh("status", "ACTIVE_NOT_RECRUITING") == "进行中，不再招募"
    assert [
        vocab.zh("status", k)
        for k in ("NOT_YET_RECRUITING", "SUSPENDED", "TERMINATED", "WITHDRAWN", "UNKNOWN")
    ] == [
        "尚未招募",
        "已暂停",
        "已终止",
        "已撤回",
        "状态不明",
    ]
    assert (
        vocab.zh("sponsor_class", "INDUSTRY") == "企业"
        and vocab.zh("sponsor_class", "OTHER") == "其他（高校、医院等）"
    )
    assert (
        vocab.zh("sponsor_class", "NIH") == "美国国立卫生研究院"
        and vocab.zh("sponsor_class", "AMBIG") == "不明"
    )
    assert vocab.zh("value_type", "ESTIMATED") == "预计" and vocab.zh("value_type", "ACTUAL") == "实际"
    assert vocab.zh("status", "SOMETHING_NEW") == "SOMETHING_NEW"  # a code the table lacks is shown as it is
    assert [
        vocab.phase_zh(x)
        for x in (["PHASE1", "PHASE2"], "PHASE2/PHASE3", ["PHASE3"], ["EARLY_PHASE1", "PHASE4"], None)
    ] == [
        "一/二期",
        "二/三期",
        "三期",
        "早期一期/四期",
        "",
    ]
    assert set(vocab.tables()) == {"source", "phase", "status", "sponsor_class", "value_type", "country", "reg_list", "reg_stage", "recall_class"}


@pytest.fixture
def client():
    c = TestClient(app)
    c.post("/api/session", json={"credential": settings().dev_credential})
    return c


def test_the_vocab_endpoint_gives_the_tables(client):
    got = client.get("/api/vocab")
    assert got.status_code == 200 and got.json()["status"]["RECRUITING"] == "招募中"


def test_the_prompt_asks_for_at_most_three_specific_gaps_and_the_type_of_enrollment():
    assert "缺口最多写 3 条" in cards.SYSTEM and "是否达到计划" in cards.SYSTEM


# --- the compare of /api/trials gives the type of the date and the enrollment ---


class Fabric:
    def __init__(self, diff):
        self.diff = diff

    def _get(self, path, params):
        record = {"source_record_id": NCT, "version_id": "v2", "title": "T", "facts": FACTS}
        return {"items": [record]}

    def registry_changes(self, source, version_ids, **kw):
        return {"v2": self.diff}


def test_trial_compare_carries_the_old_and_new_type():
    diff = {"state": "processed", "from_version_id": "v1", "changes": DIFF}
    got = trial_view.trial_view(NCT, Fabric(diff))["compare"]["changes"]
    by = {c["field"]: c for c in got}
    assert by["enrollment"] == {
        "field": "enrollment",
        "old": "210",
        "new": "240",
        "old_type": "ESTIMATED",
        "new_type": "ACTUAL",
    }
    assert (
        by["primary_completion_date"]["old_type"] == by["primary_completion_date"]["new_type"] == "ESTIMATED"
    )
    assert "old_type" not in by["status"]
    assert (
        by["primary_completion_date"]["old_precision"]
        == by["primary_completion_date"]["new_precision"]
        == "month"
    )
    assert trial_view.precision("2026-03-20") == "day" and trial_view.precision("2026-03") == "month"
    assert trial_view.precision("2026") is None and trial_view.precision(None) is None


# --- the standing list of silent trials: a trial the registry has moved on from leaves it ---

NOW = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)  # Tuesday 2026-12-01 noon Beijing, the week of 2026-11-30
WEEK = date(2026, 11, 30)


def due(nct, **over):
    base = {
        "nct": nct,
        "title": "t",
        "phases": ["PHASE3"],
        "lead_sponsor": "Acme",
        "lead_class": "INDUSTRY",
        "collaborators": [],
        "sponsor_country": "CN",
        "needs_review": False,
        "due_date": "2025-12-31",
        "overdue_days": 335,
        "kind": "open_recruiting",
        "update_kind": "never_updated",
        "last_update_posted": None,
        "jiangsu_site": False,
    }
    return {**base, **over}


class Atlas:
    def __init__(self, items):
        self.items, self.calls = items, []

    def due(self, window, as_of, *, limit=20000):
        self.calls.append((window, as_of))
        return {
            "as_of": as_of,
            "pull_id": 3,
            "pull_finished_at": "2026-12-01T07:21:36+00:00",
            "count": len(self.items),
            "truncated": False,
            "items": self.items,
        }


@pytest.fixture
def reasons():
    return lambda nct, as_of: f"原因 {nct}"


def test_intake_takes_a_trial_out_when_atlas_no_longer_lists_it_and_keeps_the_history(reasons):
    first = overdue.intake(
        now=datetime(2026, 11, 30, 1, tzinfo=UTC), atlas=Atlas([due("NCT01"), due("NCT02")]), why_of=reasons
    )
    assert first["stock"] == 2 and first["cleared"] == 0
    second = overdue.intake(
        now=NOW, atlas=Atlas([due("NCT02", overdue_days=336), due("NCT03")]), why_of=reasons
    )
    assert second["cleared"] == 1 and second["new"] == 1
    assert [r["nct"] for r in overdue.listing()] == ["NCT02", "NCT03"]
    assert overdue.listing()[0]["overdue_days"] == 336 and overdue.listing()[0]["stock"] is True
    gone = overdue.listing(cleared=True)
    assert [(r["nct"], r["cleared_on"], r["cleared_reason"]) for r in gone] == [
        ("NCT01", "2026-12-01", "原因 NCT01")
    ]
    with db.session() as s:  # the signal is still stored
        assert s.scalar(select(db.InsightSignal.id).where(db.InsightSignal.object_key == "NCT01"))
    again = overdue.intake(now=NOW, atlas=Atlas([due("NCT01"), due("NCT02"), due("NCT03")]), why_of=reasons)
    assert again["cleared"] == 0 and [r["nct"] for r in overdue.listing()] == ["NCT01", "NCT02", "NCT03"]
    assert overdue.listing(cleared=True) == []


def test_the_reason_a_trial_left_is_read_from_the_registry_record():
    day = date(2026, 12, 1)
    view = lambda status, due_date: {"fields": {"status": status, "primary_completion_date": due_date}}  # noqa: E731
    assert overdue.clear_reason("N", day, view("COMPLETED", "2026-01")) == "试验状态变为“已完成”"
    assert overdue.clear_reason("N", day, view("WITHDRAWN", None)) == "试验状态变为“已撤回”"
    assert (
        overdue.clear_reason("N", day, view("ACTIVE_NOT_RECRUITING", "2026-12"))
        == "主要完成日期改为 2026-12，还没到"
    )
    assert (
        overdue.clear_reason("N", day, view("RECRUITING", "2027-03-05"))
        == "主要完成日期改为 2027-03-05，还没到"
    )
    assert overdue.clear_reason("N", day, view("RECRUITING", "2025-01-01")) == "登记更新后不再算到期没有动静"


def test_the_week_in_progress_is_as_of_today_and_one_that_is_over_as_of_its_sunday(reasons):
    assert overdue.as_of_for(WEEK, NOW) == date(2026, 12, 1)
    assert overdue.as_of_for(date(2026, 11, 23), NOW) == date(2026, 11, 29)
    overdue.intake(now=NOW, atlas=Atlas([due("NCT01"), due("NCT02")]), why_of=reasons)
    atlas = Atlas([due("NCT09")])
    current = overdue.stock_of(WEEK, atlas, NOW)  # read from the stored list, no question to Atlas
    assert (current["count"], current["as_of"], atlas.calls) == (2, "2026-12-01", [])
    past = overdue.stock_of(date(2026, 11, 23), atlas, NOW)
    assert (past["count"], past["as_of"]) == (1, "2026-11-29") and atlas.calls == [("overdue", "2026-11-29")]
    overdue.calendar_of(WEEK, atlas, NOW)
    assert atlas.calls[-1] == ("upcoming", "2026-12-01")


def test_the_overdue_endpoint_leaves_out_what_was_cleared_and_can_show_it(client, reasons):
    overdue.intake(
        now=datetime(2026, 11, 30, 1, tzinfo=UTC), atlas=Atlas([due("NCT01"), due("NCT02")]), why_of=reasons
    )
    overdue.intake(now=NOW, atlas=Atlas([due("NCT02")]), why_of=reasons)
    assert [r["nct"] for r in client.get("/api/overdue").json()] == ["NCT02"]
    gone = client.get("/api/overdue?cleared=true").json()
    assert [(r["nct"], r["cleared_on"]) for r in gone] == [("NCT01", "2026-12-01")]
    assert overdue._row(due("NCT02", phases=["PHASE2", "PHASE3"]))["phase"] == "二/三期"


def test_gaps_and_direction_may_not_name_what_the_material_lacks_and_the_fixed_words_are_plain():
    assert "不写材料里没有的名称" in cards.SYSTEM and "宁可不写" in cards.SYSTEM
    assert cards.GAP_SOURCE == "还没有对照申办方自己的公告和新闻稿（公告还在采集中）。"
    assert cards.WHY_LAST.startswith("目前只按五条判断份量：") and "这两条还没接上" in cards.WHY_LAST
    # a card written with the earlier words is still recognised by a refresh
    assert cards.GAP_SOURCE.startswith(
        cards.GAP_PREFIXES
    ) and "未核对申办方的公告和新闻稿（公告源尚未接入）。".startswith(cards.GAP_PREFIXES)



def test_a_card_view_hides_the_models_fact_sentences_and_what_rests_on_them():
    """12-01 evening: until the cards are rewritten the program's sentences show and the model's do not."""
    body = {
        "happened": [
            {"id": "f1", "kind": "fact", "text": "p", "cites": ["m1"], "uses": []},
            {"id": "f4", "kind": "fact", "text": "m", "cites": ["m2"], "uses": []},
        ],
        "logic": [
            {"id": "i1", "kind": "inference", "text": "a", "cites": [], "uses": ["f1"]},
            {"id": "i2", "kind": "inference", "text": "b", "cites": [], "uses": ["f1", "f4"]},
        ],
    }
    check = {"sentences": [{"id": "f1", "verdict": cards.PROGRAM_OK}, {"id": "f4", "verdict": "supported"}]}
    got = cards.without_model_facts(body, check)
    assert [x["id"] for x in got["happened"]] == ["f1"] and [x["id"] for x in got["logic"]] == ["i1"]
    assert [x["id"] for x in cards.without_model_facts(body, None)["happened"]] == []
