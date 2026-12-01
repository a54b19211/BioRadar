"""S2 (M21): the CDE lists - what counts as new, the events, the signals and their quota, the card face (fact
sentence, gate sentence, material, the program's own check), the weekly brief sections and the calendar.
SQLite, fake Fabric / Atlas / model / BioCheck."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import func, select

from bioradar import db, vocab
from bioradar.config import settings
from bioradar.research import brief, cards, detectors, s2, s2_cards

WEEK = date(2026, 11, 23)
NOW = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)  # 17:30 Beijing, a Tuesday
SEEN = "2026-11-28T12:02:12.038485Z"  # 20:02 Beijing on the 28th: the week of 11-23
RULE = s2.rules()


def version(category, fields, publish, *, rid="r1", vid="v1", seen=SEEN, source="cde_gs", seq=1):
    return {
        "source_id": source,
        "source_record_id": rid,
        "version_id": vid,
        "title": f"{category}：{fields.get('药品名称')}",
        "source_url": "https://www.cde.org.cn/main/xxgk/listpage/abc",
        "first_seen_at": seen,
        "published_seq": seq,
        "facts": {"structured": {"category": category, "publish_date": publish, "fields": fields}},
    }


def btd_fields(
    day="2026-11-23", stage="拟纳入（公示中）", applicant="苏州宜联生物医药有限公司", drug="注射用YL202"
):
    return {
        "受理号": "CXSL2200455",
        "公示日期": day,
        "公示阶段": stage,
        "申请日期": "2026-10-21",
        "药品名称": drug,
        "注册申请人": applicant,
        "公示截止日期": "2026-11-30",
    }


def btd(day="2026-11-23", stage="拟纳入（公示中）", **kw):
    applicant = kw.pop("applicant", "苏州宜联生物医药有限公司")
    return version("突破性治疗品种", btd_fields(day, stage, applicant), day, **kw)


IND_A = "本品联合达雷妥尤单抗和地塞米松适用于治疗多发性骨髓瘤成人患者。"
IND_B = "本品单药适用于治疗存在HER2激活突变的非小细胞肺癌成人患者。"


def conditional(dates, **kw):
    """A conditional entry: the indications in order, each with its approval date."""
    fields = {"药品名称": "塞伐艾替尼片", "上市许可持有人": "Bayer HealthCare Pharmaceuticals Inc."}
    texts = [IND_A, IND_B, "第三个适应症。"]
    for i, d in enumerate(dates, 1):
        fields[f"适应症{i}"] = (
            f"{texts[i - 1]}（批准日期 {d}，状态 所附条件研究进行中，注册证有效期至 2031-11-02）"
        )
    return version("附条件批准上市品种", fields, max(dates), source="cde_ftjpz", **kw)


def protection(approval="2026年11月25日", end="2030年11月24日", **kw):
    fields = {
        "状态": "已公示",
        "受理号": "CXHS2600062",
        "批准文号": "国药准字H20260072",
        "批准日期": approval,
        "药品名称": "佐来曲替尼口崩片",
        "数据保护期": "4年",
        "上市许可持有人": "北京诺诚健华医药科技有限公司",
        "数据保护截止日期": end,
    }
    return version("药品试验数据保护", fields, s2.iso(approval), **kw)


def events(v, previous=None):
    rec = s2.parse(v)
    first = s2.beijing_day(v["first_seen_at"])
    return [e["kind"] for e in s2.events_of(rec, first, s2.parse(previous) if previous else None)]


# ---- what is new ------------------------------------------------------------------------------------------


def test_a_date_inside_thirty_days_of_first_seen_is_new_and_older_history_is_not():
    assert events(btd("2026-11-23")) == ["list_new:btd"]
    assert events(btd("2026-10-29")) == ["list_new:btd"]  # first seen 11-28: exactly 30 days
    assert events(btd("2026-10-28", "已纳入")) == []  # one day older: history that came in whole


def test_the_first_seen_day_is_the_beijing_day():
    late = "2026-11-28T17:00:00Z"  # 01:00 on the 29th in Beijing: the window starts 10-30
    assert events(btd("2026-10-29", seen=late)) == []
    assert events(btd("2026-10-30", seen=late)) == ["list_new:btd"]


def test_priority_entry_that_is_not_a_listing_is_written_down_but_not_carded():
    v = version("优先审评品种", btd_fields("2026-11-09", "终止程序"), "2026-11-09")
    assert events(v) == ["stage_other"]
    assert s2.disposition_of(s2.events_of(s2.parse(v), date(2026, 11, 29), None)) == "ledger"


def test_stage_change_is_the_second_step_and_ledger_only():
    before, after = btd(vid="v1"), btd(stage="已纳入", vid="v2", seen="2026-12-01T01:00:00Z")
    got = s2.events_of(s2.parse(after), date(2026, 12, 1), s2.parse(before))
    assert [e["kind"] for e in got] == ["stage_change"]
    assert got[0]["old"] == "拟纳入（公示中）" and got[0]["new"] == "已纳入"
    assert s2.disposition_of(got) == "ledger"
    # a later version that changes nothing about the stage is no event
    assert s2.events_of(s2.parse(after), date(2026, 12, 2), s2.parse(after)) == []


def test_data_protection_is_new_by_its_approval_date_and_only_goes_to_the_ledger():
    v = protection()
    assert events(v) == ["list_new:data_protection"]
    got = s2.events_of(s2.parse(v), date(2026, 11, 28), None)
    assert got[0]["class"] == "normal" and s2.disposition_of(got) == "ledger"
    assert events(protection("2026年8月1日", "2030年8月1日")) == []


def test_conditional_new_on_the_list_is_judged_by_the_earliest_approval_date():
    assert events(conditional(["2026-11-03"])) == ["list_new:conditional"]
    # the original's 公示日期 column is the latest date: it must not stand for the first approval
    old_drug_new_indication = conditional(["2026-11-03", "2026-04-14"])
    assert events(old_drug_new_indication) == ["conditional_new_indication"]
    assert events(conditional(["2026-11-03", "2024-04-14"])) == ["conditional_new_indication"]
    assert events(conditional(["2025-11-03", "2024-04-14"])) == []
    got = s2.events_of(s2.parse(old_drug_new_indication), date(2026, 11, 28), None)
    assert s2.disposition_of(got) == "listed"


def test_a_later_version_with_one_more_indication_is_only_listed():
    before = conditional(["2026-04-14"], vid="v1")
    after = conditional(["2026-04-14", "2026-11-03"], vid="v2")  # indication 2 is the new one
    got = s2.events_of(s2.parse(after), date(2026, 11, 28), s2.parse(before))
    assert [e["kind"] for e in got] == ["conditional_new_indication"]
    assert got[0]["date"] == "2026-11-03"
    assert s2.events_of(s2.parse(before), date(2026, 11, 28), s2.parse(before)) == []


def test_jiangsu_applicant_is_judged_by_the_name():
    assert s2.jiangsu("苏州宜联生物医药有限公司") and s2.jiangsu("江苏恒瑞医药股份有限公司")
    assert not s2.jiangsu("海南普利制药股份有限公司") and not s2.jiangsu("")


# ---- the signal ---------------------------------------------------------------------------------------------


def one_signal(v, previous_id=None):
    rec = s2.parse(v)
    evs = s2.events_of(rec, s2.beijing_day(v["first_seen_at"]), None)
    return s2.signal_of(v, rec, evs, v["first_seen_at"], previous_id, RULE)


def test_signal_fields_and_the_order_of_the_rules():
    a = one_signal(btd())
    assert a["object_key"] == "regulatory:cde_list:btd:r1" and a["signal_type"] == "S2"
    assert a["disposition"] == "card" and a["event_class"] == "upgrade"
    assert a["tags"] == ["jiangsu_applicant", "btd"] and a["order_key"] == [1, 0, 0, 1, 1, 1]
    assert a["week"] == "2026-11-23" and a["event_date"] == "2026-11-23"
    b = one_signal(btd(applicant="海南普利制药股份有限公司", vid="v9", rid="r9"))
    p = one_signal(
        version(
            "优先审评品种", btd_fields("2026-11-09", "已纳入", "某公司"), "2026-11-09", rid="r8", vid="v8"
        )
    )
    c = one_signal(conditional(["2026-11-03"], rid="r7", vid="v7"))
    keys = sorted([p, c, b, a], key=lambda s: s["order_key"])
    assert [s["list"] for s in keys] == ["btd", "btd", "conditional", "priority"]
    assert keys[0]["tags"][0] == "jiangsu_applicant"  # jiangsu_applicant → btd → conditional → priority


def test_same_content_records_are_one_event_and_both_stay_in_also():
    a = one_signal(btd(rid="r1", vid="v1"))
    b = one_signal(btd(rid="r2", vid="v2"))
    other = one_signal(btd("2026-11-12", "已纳入", rid="r3", vid="v3"))
    kept, late = s2.merge_duplicates([a, b, other])
    assert [k["object_key"] for k in kept] == [a["object_key"], other["object_key"]]
    assert kept[0]["also"] == [{"object_key": b["object_key"], "version_id": "v2"}] and late == {}
    kept2, late2 = s2.merge_duplicates([b], {a["dedupe_key"]: ("id", a)})
    assert kept2 == [] and list(late2) == [a["dedupe_key"]]


# ---- the round, the store and the week's quota ---------------------------------------------------------------


class FakeFabric:
    """The change feed of the two sources; `froms` {version: previous version}, `docs` {version: its document}."""

    def __init__(self, feed, docs=None, froms=None):
        self.feed, self.docs, self.froms, self.asked = feed, dict(docs or {}), dict(froms or {}), []

    def changes_raw(self, source, *, is_demo, after=0, limit=100):
        items = [v for v in self.feed if v["source_id"] == source and v["published_seq"] > after][:limit]
        return items, max([after] + [v["published_seq"] for v in items])

    def version_differences(self, source, version_ids, *, is_demo, mode, cutoff):
        return {v: {"state": "first_adoption"} for v in version_ids} | {
            v: {"state": "compared", "from_version_id": self.froms[v]} for v in version_ids if v in self.froms
        }

    def _get(self, path, params):
        self.asked.append(params["source_id"])
        return self.docs[path.rsplit("/", 1)[1]]


def test_round_reads_both_sources_by_cursor_and_ignores_the_history():
    feed = [
        btd(rid="a", vid="va", seq=1),
        btd("2025-03-01", "已纳入", rid="b", vid="vb", seq=2),  # history
        conditional(["2026-11-03"], rid="c", vid="vc", seq=1),
        protection(rid="d", vid="vd", seq=3),
    ]
    signals, cursors, counts = s2.s2_round(FakeFabric(feed), after={}, now=NOW)
    assert sorted(s["list"] for s in signals) == ["btd", "conditional", "data_protection"]
    assert cursors == {"cde_gs": 3, "cde_ftjpz": 1, "fda_crl": 0, "fda_api_enforcement": 0} and counts == {"versions": 4, "hits": 3}
    again, _, _ = s2.s2_round(FakeFabric(feed), after=cursors, now=NOW)
    assert again == []


def test_a_stage_change_reads_the_previous_version_of_the_same_source():
    old = btd(vid="v1")
    new = btd(stage="已纳入", vid="v2", seq=2, seen="2026-12-01T01:00:00Z")
    fabric = FakeFabric([new], docs={"v1": old}, froms={"v2": "v1"})
    signals, _, _ = s2.s2_round(fabric, after={"cde_gs": 1}, now=NOW)
    assert [s["events"][0]["kind"] for s in signals] == ["stage_change"]
    assert signals[0]["disposition"] == "ledger" and fabric.asked == ["cde_gs"]


def stored(rows):
    """Store the S2 signals of fake entries; returns the stored signals."""
    sigs = [one_signal(v) for v in rows]
    s2.queue_s2(sigs)
    return sigs


def test_queue_stores_once_folds_duplicates_and_leaves_s1_alone():
    a, b = btd(rid="r1", vid="v1"), btd(rid="r2", vid="v2")
    assert s2.queue_s2([one_signal(a), one_signal(b)]) == {"queued": 1, "folded": 1}
    assert s2.queue_s2([one_signal(a)])["queued"] == 0  # the same version again
    late = btd(rid="r3", vid="v3")
    assert s2.queue_s2([one_signal(late)]) == {"queued": 0, "folded": 1}
    with db.session() as s:
        row = s.scalars(select(db.InsightSignal)).one()
        assert row.card_state == "queued" and row.week == WEEK
        assert [x["version_id"] for x in row.payload["also"]] == ["v2", "v3"]


class Conf:
    biocheck_url, biocheck_token, service_timeout_seconds = "x", "", 1


DOCS: dict = {}


@pytest.fixture
def model(monkeypatch):
    """The model answers a draft with a fact of its own (S2 drops it); BioCheck refuses the ids in `refused`."""
    state = {"refused": set(), "sent": []}
    DOCS.clear()

    def chat(s, stage, system, payload, cls, **kw):
        state["payload"] = payload
        draft = cards.CardDraft(
            happened=[cards.Line(id="f9", kind="fact", text="模型事实", cites=["m1"])],
            logic=[cards.Line(id="f9", kind="fact", text="模型事实", cites=["m1"])],
            counter=["名单收录不是批准"],
            gaps=["没有适应症"],
            direction="可写名单收录",
        )
        return draft, {"model": "fake"}

    def post(name, url, token, path, body, timeout):
        assert all("url" not in m and "label" not in m for m in body["materials"])
        state["sent"].append([x["id"] for x in body["sentences"]])
        return {
            "sentences": [
                {"id": x["id"], "verdict": "unsupported" if x["id"] in state["refused"] else "ok"}
                for x in body["sentences"]
            ]
        }

    monkeypatch.setattr(cards.llm, "chat_json", chat)
    monkeypatch.setattr(cards.services, "_post", post)
    monkeypatch.setattr(detectors, "fetch_version", lambda fabric, rid, vid, cutoff, source=None: DOCS[vid])
    return state


def remember(*versions):
    for v in versions:
        DOCS[v["version_id"]] = v
    return versions


def card_rows():
    with db.session() as s:
        return list(s.scalars(select(db.InsightCard).order_by(db.InsightCard.created_at)))


def test_write_week_gives_s2_three_cards_off_its_own_quota(model):
    rows = remember(
        *[
            btd(rid=f"r{i}", vid=f"v{i}", day=f"2026-11-{10 + i}", stage="已纳入", applicant=f"公司{i}")
            for i in range(5)
        ]
    )
    stored(rows)
    with db.session() as s:  # an S1 card of the same week must not use up the S2 quota
        s.add(
            db.InsightCard(
                signal_id="s1-signal", signal_type="S1", day="2026-11-25", week=WEEK, status="ready",
                body={}, check={}, materials=[], tags=[], order_key=[], rules_version="s1.t",
            )
        )  # fmt: skip
    out = cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2")
    assert out == {"ready": 3, "withheld": 0, "failed": 0, "over_quota": 2}
    assert [c.signal_type for c in card_rows()].count("S2") == 3
    assert cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2") == {
        "ready": 0, "withheld": 0, "failed": 0, "over_quota": 0,
    }  # fmt: skip
    with db.session() as s:
        states = [
            r.card_state
            for r in s.scalars(select(db.InsightSignal).where(db.InsightSignal.signal_type == "S2"))
        ]
        assert sorted(states) == ["done", "done", "done", "over_quota", "over_quota"]


def test_the_s1_week_run_still_ignores_s2_signals(model):
    stored(remember(btd()))
    out = cards.write_week(settings(), WEEK.isoformat(), now=NOW)
    assert out == {"ready": 0, "withheld": 0, "failed": 0, "over_quota": 0}


def test_card_face_for_a_btd_entry(model):
    (v,) = remember(btd())
    sig = stored([v])[0]
    card = s2_cards.write_card(Conf, sig, v)
    assert card["status"] == "ready"
    body, mat = card["body"], card["materials"][0]
    assert [x["text"] for x in body["happened"]] == [
        "国家药监局药品审评中心在 2026-11-23 公示：注射用YL202（申请人 苏州宜联生物医药有限公司）拟纳入突破性治疗品种。"
    ]  # the model's own fact (f9) is not there
    assert body["logic"] == [] and body["counter"] == ["名单收录不是批准"]
    assert body["why"][0] == (
        "进范围：药审中心官方名单“突破性治疗品种”；有份量：申请人名称含“苏州”（按名称判，不是注册地核实）；"
        "事件：新纳入名单，公示日期 2026-11-23 在我们首次采到（2026-11-28）前 30 天内"
    )
    assert body["gaps"][-1] == s2_cards.GAP_LIST
    assert mat["label"] == "可直接引用（官方栏目）" and mat["url"] == sig["url"]
    lines = mat["text"].split("\n")
    for row in ("受理号：CXSL2200455", "药品名称：注射用YL202", "注册申请人：苏州宜联生物医药有限公司",
                "公示日期：2026-11-23", "公示阶段：拟纳入（公示中）", "名单：突破性治疗品种"):  # fmt: skip
        assert row in lines
    assert "这类名单没有单条网址，这是官方栏目页" in mat["text"]
    f1 = next(r for r in card["check"]["sentences"] if r["id"] == "f1")
    assert f1["verdict"] == cards.PROGRAM_OK and "程序对着原件栏目核" in f1["reason"]
    assert all("f1" not in ids for ids in model["sent"])  # the program's own sentence is not sent to BioCheck


def test_card_face_for_a_conditional_entry_quotes_the_earliest_indication(model):
    (v,) = remember(conditional(["2026-11-03"]))
    sig = stored([v])[0]
    card = s2_cards.write_card(Conf, sig, v)
    assert card["status"] == "ready"
    assert card["body"]["happened"][0]["text"] == (
        f"塞伐艾替尼片（持有人 Bayer HealthCare Pharmaceuticals Inc.）列入附条件批准上市品种，"
        f"适应症原文：“{IND_A}”，批准日期 2026-11-03。"
    )
    assert card["body"]["gaps"][-1] == s2_cards.GAP_CONDITIONAL
    assert (
        "有份量：无（按名单本身进卡）" in card["body"]["why"][0]
        and "最早批准日期 2026-11-03" in card["body"]["why"][0]
    )


def test_a_sentence_the_program_cannot_check_holds_the_card(model):
    (v,) = remember(btd())
    sig = stored([v])[0]
    sig["drug_name"] = "别的药"  # the stored signal and the original no longer say the same
    card = s2_cards.write_card(Conf, sig, v)
    assert card["status"] == "withheld" and card["check"]["template_fact_rejected"] is True
    f1 = next(r for r in card["check"]["sentences"] if r["id"] == "f1")
    assert f1["verdict"] == cards.PROGRAM_NO


def test_program_check_names_what_differs():
    v = btd(stage="已纳入")
    rec, sig = s2.parse(v), one_signal(v)
    event = sig["events"][0]
    text, parts = s2.sentence(rec, event)
    m1 = s2_cards.m1_text(sig, rec)
    assert s2_cards.program_check(sig, rec, event, text, parts, m1)[0] is True
    bad = text.replace("2026-11-23", "2026-11-24")
    assert s2_cards.program_check(sig, rec, event, bad, parts, m1) == (
        False,
        "句子里没有它自己的值：2026-11-23",
    )
    assert not s2_cards.program_check(
        sig, rec, event, text, parts, m1.replace("公示日期：2026-11-23", "公示日期：2026-11-22")
    )[0]
    cond = conditional(["2026-11-03", "2026-04-14"])
    crec = s2.parse(cond)
    cevent = {
        "kind": "list_new:conditional",
        "class": "upgrade",
        "indication": "适应症1",
        "date": "2026-11-03",
    }
    ctext, cparts = s2.sentence(crec, cevent)
    csig = {**one_signal(cond), "events": [cevent]}
    ok, why = s2_cards.program_check(csig, crec, cevent, ctext, cparts, s2_cards.m1_text(csig, crec))
    assert not ok and "最早" in why  # the latest date must not pass for the first approval


def test_the_word_tables_are_the_sites_one_table():
    assert (
        vocab.zh("reg_list", "btd") == "突破性治疗品种"
        and vocab.zh("reg_list", "conditional") == "附条件批准上市品种"
    )
    assert vocab.zh("reg_stage", "拟纳入（公示中）") == "拟纳入" and vocab.zh("reg_stage", "新词") == "新词"
    assert {"reg_list", "reg_stage", "country"} <= set(vocab.tables())
    assert cards.event_text("list_new:priority") == "新纳入优先审评品种"
    assert cards.event_text("conditional_new_indication") == "新增适应症"
    assert cards.event_text("completion_delay") == "主要完成日期推迟"


def test_s1_quota_is_six_and_s2_three():
    assert detectors.rules("s1")["quota"]["cards_per_week"] == 6
    assert s2.rules()["quota"]["cards_per_week"] == 3


# ---- the weekly brief ------------------------------------------------------------------------------------------


def test_week_sections_split_cards_from_the_weekly_table(model):
    rows = remember(
        btd(rid="a", vid="va", applicant="甲公司"),
        btd("2026-11-12", "已纳入", rid="b", vid="vb", applicant="乙公司"),
        btd("2026-11-09", "已纳入", rid="c", vid="vc", applicant="丙公司"),
        btd("2026-11-06", "已纳入", rid="d", vid="vd", applicant="丁公司"),
        protection(rid="p", vid="vp"),
        conditional(["2026-11-03", "2026-04-14"], rid="k", vid="vk"),
    )
    stored(rows)
    cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2")
    made, listed = s2.week_sections(WEEK)
    assert [c["list"] for c in made] == ["btd"] * 3 and made[0]["signal_type"] == "S2"
    reasons = {r["drug_name"] + "|" + r["list"]: r["reason"] for r in listed}
    assert reasons["注射用YL202|btd"] == "超出本周名额"  # the fourth of the four btd entries
    assert reasons["佐来曲替尼口崩片|data_protection"] == "数据保护只入账，不出卡"
    assert reasons["塞伐艾替尼片|conditional"] == "药已在名单里，只是新增适应症，不出卡"
    assert len(listed) == 3 and listed[0]["list_zh"] in (
        "突破性治疗品种",
        "药品试验数据保护",
        "附条件批准上市品种",
    )
    assert next(r for r in listed if r["list"] == "data_protection")["text"].startswith(
        "佐来曲替尼口崩片（持有人 北京诺诚健华"
    )


class FakeAtlas:
    def __init__(self, dp, notices=()):
        self.dp, self.notices = dp, list(notices)

    def regulatory(self, code, since=None):
        return {
            "regulatory": self.dp
            if code == "data_protection"
            else [n for n in self.notices if n["list"] == code]
        }


def dp_item(drug, holder, end):
    return {"object_id": f"regulatory:cde_list:data_protection:{drug}", "list": "data_protection", "drug_name": drug,
            "applicant": holder, "accept_no": "CXHS1", "approval_no": "国药准字H1", "protection": {"end": end, "period": "6年"}}  # fmt: skip


def test_calendar_has_the_data_protection_end_dates_of_the_next_four_weeks():
    atlas = FakeAtlas(
        [
            dp_item("乙药", "乙公司", "2026-12-28"),
            dp_item("甲药", "甲公司", "2026-12-10"),
            dp_item("丙药", "丙公司", "2026-12-29"),  # day 28: still in
            dp_item("丁药", "丁公司", "2026-12-30"),  # day 29: out
            dp_item("戊药", "戊公司", "2026-11-30"),  # gone by
        ],
        [{"object_id": "n1", "list": "btd", "stage": "拟纳入（公示中）", "drug_name": "注射用YL202",
          "applicant": "苏州宜联", "dates": {"公示截止日期": "2026-12-03"}}],
    )  # fmt: skip
    got = s2.calendar_of(date(2026, 11, 30), atlas, NOW)  # the week is not over: as of today, 12-01
    assert [(r["due_date"], r["title"]) for r in got] == [
        ("2026-12-03", "公示截止：注射用YL202（苏州宜联）"),
        ("2026-12-10", "数据保护到期：甲药（甲公司）"),
        ("2026-12-28", "数据保护到期：乙药（乙公司）"),
        ("2026-12-29", "数据保护到期：丙药（丙公司）"),
    ]
    assert got[1]["type"] == "data_protection_end" and got[1]["approval_no"] == "国药准字H1"


def test_calendar_is_empty_when_atlas_cannot_say():
    class Down:
        def regulatory(self, *a, **k):
            raise RuntimeError("down")

    assert s2.calendar_of(date(2026, 11, 30), Down(), NOW) == []


def test_week_brief_carries_s2_cards_listed_rows_and_a_merged_calendar(model, monkeypatch):
    stored(remember(btd(), protection(rid="p", vid="vp")))
    cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2")
    monkeypatch.setattr(
        brief.overdue, "calendar_of", lambda week, atlas=None: [{"nct": "NCT1", "due_date": "2026-12-05"}]
    )
    monkeypatch.setattr(brief.overdue, "stock_of", lambda week, atlas=None: None)
    monkeypatch.setattr(brief.overdue, "new_of_week", lambda week: [])
    monkeypatch.setattr(s2, "calendar_of", lambda week, atlas=None, now=None: [
        {"type": "data_protection_end", "due_date": "2026-12-01", "title": "数据保护到期：甲药（甲公司）", "accept_no": "A"},
        {"type": "data_protection_end", "due_date": "2026-12-09", "title": "数据保护到期：乙药（乙公司）", "accept_no": "B"},
    ])  # fmt: skip

    class F:
        def latest(self, source, *, is_demo):
            return None

    out = brief.week_brief(WEEK, fabric=F(), atlas=object())
    assert [c["signal_type"] for c in out["s2_cards"]] == ["S2"] and len(out["s2_listed"]) == 1
    assert out["cards"] == [] and out["counts"]["s2_cards"] == 1 and out["counts"]["s2_listed"] == 1
    assert [r.get("nct") or r["accept_no"] for r in out["calendar"]] == ["A", "NCT1", "B"]


# ---- the dry run ------------------------------------------------------------------------------------------------


def test_the_dry_run_counts_and_writes_nothing(monkeypatch):
    feed = [
        btd(rid="a", vid="va", seq=1),
        btd("2026-11-12", "已纳入", rid="b", vid="vb", seq=2),
        btd("2026-11-12", "已纳入", rid="b2", vid="vb2", seq=3),  # same content as b
        btd("2025-01-01", "已纳入", rid="h", vid="vh", seq=4),  # history
        protection(rid="p", vid="vp", seq=5),
        conditional(["2026-11-03", "2026-04-14"], rid="k", vid="vk", seq=1),
    ]
    monkeypatch.setattr(s2, "Fabric", lambda s: FakeFabric(feed))
    atlas = FakeAtlas([dp_item("甲药", "甲公司", "2026-12-10")])
    with db.session() as s:
        s.add(db.InsightCursor(name="s2_cde_gs", value=0))
        before = (
            s.scalar(select(func.count()).select_from(db.InsightSignal)),
            s.get(db.InsightCursor, "s2_cde_gs").value,
        )
    out = s2.preview(NOW, atlas)
    assert out["dry_run"] is True and out["versions_read"] == 6
    assert out["signals"] == 4 and out["folded_duplicates"] == 1
    assert out["by_event"] == {
        "list_new:btd": 2,
        "list_new:data_protection": 1,
        "conditional_new_indication": 1,
    }
    assert (
        out["cards"] == 2
        and out["weekly_table"] == 2
        and out["cards_by_week"]["2026-11-23"]["over_quota"] == 0
    )
    assert out["calendar"] == 1
    with db.session() as s:
        after = (
            s.scalar(select(func.count()).select_from(db.InsightSignal)),
            s.get(db.InsightCursor, "s2_cde_gs").value,
        )
    assert before == after == (0, 0)


# ---- 12-01 night: the card face after the product's review ----------------------------------------------------------


class AtlasWith:
    """Atlas's answer for an acceptance number: the entries of the lists it was announced on."""

    def __init__(self, items=None, down=False):
        self.items, self.down = items, down

    def __call__(self, s):
        return self

    def application_regulatory(self, accept_no):
        if self.down:
            raise RuntimeError("atlas down")
        return {"regulatory": self.items}


def earlier(day, stage, code="btd", oid="regulatory:cde_list:btd:old"):
    return {"object_id": oid, "list": code, "stage": stage, "source_date": day, "dates": {"公示日期": day}}


def test_background_line_says_the_same_acceptance_number_was_announced_before(model, monkeypatch):
    (v,) = remember(btd("2026-11-23", "已纳入"))
    sig = stored([v])[0]
    items = [
        earlier("2026-11-12", "拟纳入（公示中）"),
        earlier("2026-11-01", "拟纳入（公示中）"),
        earlier("2026-11-23", "已纳入", oid="x"),
    ]
    monkeypatch.setattr(s2_cards, "Atlas", AtlasWith(items))
    card = s2_cards.write_card(Conf, sig, v)
    assert card["status"] == "ready"  # still a new listing
    why = card["body"]["why"]
    assert "背景：同一受理号 CXSL2200455 此前已于 2026-11-12 公示（拟纳入突破性治疗品种）。" in why
    assert why.index(why[-1]) == len(why) - 1 and why[-1] == s2_cards.WHY_LAST


def test_no_background_without_an_earlier_entry_a_number_or_atlas(model, monkeypatch):
    (v,) = remember(btd("2026-11-23", "已纳入"))
    sig = stored([v])[0]
    rec, event = s2.parse(v), sig["events"][0]
    own = earlier("2026-11-23", "已纳入", oid=sig["object_key"])
    for atlas in (
        AtlasWith([own, earlier("2026-12-01", "已纳入", oid="later")]),
        AtlasWith(down=True),
        AtlasWith(None),
    ):
        monkeypatch.setattr(s2_cards, "Atlas", atlas)
        assert s2_cards.background_line(Conf, sig, rec, event) is None
    rec["accept_no"] = "无"
    monkeypatch.setattr(s2_cards, "Atlas", AtlasWith([earlier("2026-11-01", "已纳入")]))
    assert s2_cards.background_line(Conf, sig, rec, event) is None


def test_material_has_no_internal_object_number_and_the_jiangsu_label_names_the_place(model):
    (v,) = remember(btd("2026-11-23", "已纳入", applicant="江苏南京某药业有限公司"))
    sig = stored([v])[0]
    card = s2_cards.write_card(Conf, sig, v)
    assert "regulatory:" not in card["materials"][0]["text"] and "对象：" not in card["materials"][0]["text"]
    why = card["body"]["why"]
    assert "有份量：申请人名称含“江苏”、“南京”（按名称判，不是注册地核实）" in why[0]
    assert not any(line.startswith("申请人名称含") for line in why)  # said once, in the gate sentence
    assert s2.jiangsu_words("无锡某药") == ["无锡"] and s2.jiangsu_words("某药") == []


def test_rewrite_supersedes_only_the_weeks_cards_of_that_signal_type(model):
    rows = remember(
        btd(rid="a", vid="va", applicant="甲公司"),
        btd("2026-11-12", "已纳入", rid="b", vid="vb", applicant="乙公司"),
    )
    sigs = stored(rows)
    cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2")
    with db.session() as s:  # an S1 ready card of the same week stays
        s.add(db.InsightCard(signal_id="s1-signal", signal_type="S1", day="2026-11-25", week=WEEK, status="ready",
                             body={}, check={}, materials=[], tags=[], order_key=[], rules_version="s1.t"))  # fmt: skip
    assert cards.rewrite_week(WEEK.isoformat(), "S2") == 2
    with db.session() as s:
        assert sorted((c.signal_type, c.status) for c in s.scalars(select(db.InsightCard))) == [
            ("S1", "ready"), ("S2", "superseded"), ("S2", "superseded"),
        ]  # fmt: skip
        assert {r.card_state for r in s.scalars(select(db.InsightSignal))} == {"queued"}
    out = cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2")
    assert out["ready"] == 2 and len(sigs) == 2


def test_redo_writes_again_only_the_named_cards_and_nothing_else(model):
    rows = remember(
        btd(rid="a", vid="va", applicant="甲公司"),
        btd("2026-11-12", "已纳入", rid="b", vid="vb", applicant="乙公司"),
    )
    first, second = (s["object_key"] for s in stored(rows))
    cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2")
    late = remember(btd("2026-11-10", "已纳入", rid="c", vid="vc", applicant="丙公司"))
    stored(
        late
    )  # a signal of the same week that arrived after the cards were written: queued, must stay queued
    out = cards.redo(settings(), WEEK.isoformat(), [first], "S2", now=NOW)
    assert out == {"superseded": 1, "ready": 1, "withheld": 0, "failed": 0}
    with db.session() as s:
        by = {r.object_key: r.card_state for r in s.scalars(select(db.InsightSignal))}
        assert by == {first: "done", second: "done", "regulatory:cde_list:btd:c": "queued"}
        ids = {r.id: r.object_key for r in s.scalars(select(db.InsightSignal))}
        got = sorted((ids[c.signal_id] == first, c.status) for c in s.scalars(select(db.InsightCard)))
        assert got == [(False, "ready"), (True, "ready"), (True, "superseded")]
