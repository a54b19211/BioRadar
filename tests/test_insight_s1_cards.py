"""M2 card face: the program-written material m1, fact sentences, why and fixed gaps, the template-fact check,
--rewrite, --refresh-why and the refresh at the end of a replay. SQLite, fake Fabric / model / BioCheck."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from bioradar import db
from bioradar.config import settings
from bioradar.research import cards, detectors, replay

WEEK = date(2026, 11, 23)
NOW = datetime(2026, 11, 25, 8, tzinfo=UTC)


def ch(field, old, new, **extra):
    return {
        "field": field,
        "material": True,
        "old_value": {"present": old is not None, "value": old},
        "new_value": {"present": new is not None, "value": new},
        **extra,
    }


def ev(kind, field, old, new, detail=None, cls="deviation"):
    return {"kind": kind, "class": cls, "field": field, "old": old, "new": new, "detail": detail}


def sig(events, diff=(), **kw):
    return {
        "signal_type": "S1",
        "rules_version": "s1.t",
        "object_key": "NCT1",
        "version_id": "v2",
        "from_version_id": "v1",
        "title": "标题",
        "events": events,
        "event_class": "deviation",
        "gate": {"pass": True, "weights": []},
        "disposition": "card",
        "tags": [],
        "order_key": [1, 1, 1],
        "event_date": "2026-11-24",
        "week": "2026-11-23",
        "first_seen_at": "2026-11-24T18:30:00Z",  # 02:30 on the 25th in Beijing
        "trial": {
            "sponsor": {"name": "江苏某药", "country": "CN", "country_method": "model", "china": True},
            "phase": ["PHASE3"],
        },
        "diff": list(diff),
        "text": "正文",
        **kw,
    }


def delay_signal(**kw):
    delay = ev("completion_delay", "primary_completion_date", "2028-12-31", "2031-09-30", {"days": 1003})
    return sig([delay], [ch("primary_completion_date", "2028-12-31", "2031-09-30")], **kw)


PREVIOUS = {"source_updated_at": {"value": "2025-08-14"}}


# --- R1 m1 ---


def test_m1_has_every_line():
    s = delay_signal()
    s["diff"] += [ch("enrollment", 1, 2), ch("enrollment", 1, 3), {"field": "foo", "material": False}]
    text = cards.m1_text(s, {}, PREVIOUS)
    assert text.split("\n") == [
        "登记号：NCT1；标题：标题",
        "本版登记更新公布日：2026-11-24；上一版登记更新公布日：2025-08-14；我们看到本版：2026-11-25",
        "版本号：上一版 v1，本版 v2",
        "采集日：上一版 无，本版 2026-11-25；官方网站只显示最新一版，上一版以我们当时存下的原件为准",
        "两版差别（旧 → 新）：",
        "主要完成日期：2028-12-31 → 2031-09-30；推迟 1003 天",
        "入组人数：1 → 2",
        "同一次更新里还改了：无",
    ]


def test_m1_without_previous_version_and_nothing_else_changed():
    s = delay_signal(from_version_id=None)
    lines = cards.m1_text(s, {}, None).split("\n")
    assert lines[1].endswith("上一版登记更新公布日：无；我们看到本版：2026-11-25")
    assert lines[2] == "版本号：上一版 无，本版 v2"
    assert lines[3].startswith("采集日：上一版 无，本版 2026-11-25；")
    assert lines[-1] == "同一次更新里还改了：无"


def test_m1_event_rows_by_kind_and_never_none_to_none():
    month = ev(
        "completion_delay",
        "primary_completion_date",
        "2027-02",
        "2027-12",
        {"days": 303, "precision": "month"},
    )
    events = [
        month,
        ev("status:TERMINATED", "status", None, "TERMINATED"),
        ev("enrollment_cut", "enrollment", 40, 23),
        ev("under_enrolled", "enrollment", 456, 300),
        ev("primary_outcome_swap", "primary_outcomes", None, None, {"added": ["a", "b"], "removed": []}),
        ev("sponsor_change", "lead_sponsor", {"name": "A", "class": "INDUSTRY"}, {"name": "B"}),
        ev("results_posted", "has_results", False, True, cls="normal"),
    ]
    diff = [
        ch("why_stopped", None, "资金不足"),
        ch("has_results", False, True),
        ch("enrollment_type", "A", "B"),
    ]
    text = cards.m1_text(sig(events, diff), {}, None)
    assert text.split("\n")[4:] == [
        "两版差别（旧 → 新）：",
        "主要完成日期：2027-02 → 2027-12；推迟约 10 个月（登记只精确到月）",
        "试验状态：无 → 已终止",
        "登记的停止原因（why_stopped）：资金不足",
        "入组人数：40 → 23，下调 43%",
        "入组人数：456 → 300，比预计少 34%",
        "主要终点：新增 a；b；删去 无",
        "主申办方：A → B",
        "同一次更新里还改了：是否公布结果",
    ]
    assert "None" not in text


def test_materials_put_m1_first_and_cut_m2():
    out = cards.materials(sig([], text="字" * 7000), {}, None)
    assert [m["id"] for m in out] == ["m1", "m2"] and out[0]["version_id"] == "v2"
    assert len(out[1]["text"]) == cards.MATERIAL_CHARS
    assert [m["id"] for m in cards.materials(sig([], text=""), {}, None)] == ["m1"]


# --- R2 fact sentences ---


def facts_of(*events, diff=()):
    return [f["text"] for f in cards.template_facts(sig(list(events), diff))]


def test_template_completion_delay():
    assert cards.template_facts(delay_signal()) == [
        {
            "id": "f1",
            "kind": "fact",
            "text": "登记方在 2026-11-24 公布的更新中，"
            "主要完成日期由 2028-12-31 改为 2031-09-30，推迟 1003 天。",
            "cites": ["m1"],
            "uses": [],
        }
    ]


def test_template_status_with_and_without_a_stop_reason():
    stop = ev("status:TERMINATED", "status", "RECRUITING", "TERMINATED")
    head = "登记方在 2026-11-24 公布的更新中，试验状态由“招募中”改为“已终止”。"
    assert facts_of(stop) == [head]
    assert facts_of(stop, diff=[ch("why_stopped", None, None)]) == [head]
    assert facts_of(stop, diff=[ch("why_stopped", None, "资金不足")]) == [
        head + '登记的停止原因是："资金不足"。'
    ]
    assert facts_of(ev("status:SUSPENDED", "status", "A", "SUSPENDED"))[0].endswith("改为“已暂停”。")


def test_template_enrollment_cut_and_under_enrolled_round_half_up():
    cut = ev("enrollment_cut", "enrollment", 40, 23)  # 42.5 -> 43
    under = ev("under_enrolled", "enrollment", 456, 300)  # 34.2 -> 34
    assert facts_of(cut, under) == [
        "登记方在 2026-11-24 公布的更新中，入组人数由 40 人改为 23 人，下调 43%。",
        "登记方在 2026-11-24 公布的更新中，入组人数由 456 人改为 300 人，比预计少 34%。",
    ]


def test_template_outcome_swap_names_what_pairing_leaves():
    detail = {
        "added": ["Overall survival", {"measure": "PFS at 2y"}],
        "removed": ["overall survival (OS)", {"name": "ORR"}],
    }
    swap = ev("primary_outcome_swap", "primary_outcomes", None, None, detail)
    assert facts_of(swap) == ["登记方在 2026-11-24 公布的更新中，主要终点有增删：新增 PFS at 2y；删去 ORR。"]
    only_added = ev(
        "primary_outcome_swap", "primary_outcomes", None, None, {"added": ["a", "b"], "removed": []}
    )
    assert facts_of(only_added)[0].endswith("新增 a；b；删去 无。")
    assert cards.leftover_outcomes(["a"], ["a", "a"]) == ([], ["a"])  # each removed pairs once


def test_template_sponsor_change_and_numbering_skips_the_rest():
    events = [
        ev("results_posted", "has_results", False, True, cls="normal"),
        ev("sponsor_change", "lead_sponsor", {"name": "A"}, {"name": "B"}),
        ev("primary_outcome_wording", "primary_outcomes", None, None, cls="normal"),
        ev("completion_delay", "primary_completion_date", "a", "b", {"days": 200}),
    ]
    made = cards.template_facts(sig(events))
    assert [f["id"] for f in made] == ["f1", "f2"]
    assert made[0]["text"] == "登记方在 2026-11-24 公布的更新中，主申办方由 A 改为 B。"


# --- model fact sentences ---


class Conf:
    biocheck_url, biocheck_token, service_timeout_seconds = "x", "", 1


def line(i, text="事实", cites=("m1",), kind="fact"):
    return cards.Line(id=i, kind=kind, text=text, cites=list(cites))


def draft_of(happened, logic=()):
    return cards.CardDraft(happened=happened, logic=list(logic), counter=[], gaps=["模型缺口"], direction="d")


@pytest.fixture
def model(monkeypatch):
    """The model answers `drafts[0]`; BioCheck refuses the ids in `refused`."""
    state = {"draft": None, "refused": set(), "payload": None}

    def chat(s, stage, system, payload, cls, **kw):
        state["payload"] = payload
        return state["draft"], {"model": "fake"}

    def post(name, url, token, path, body, timeout):
        assert all(
            "url" not in m for m in body["materials"]
        )  # BioCheck 不收 url 字段（12-01 重写第一张卡时 422）
        return {
            "sentences": [
                {"id": x["id"], "verdict": "unsupported" if x["id"] in state["refused"] else "supported"}
                for x in body["sentences"]
            ]
        }

    monkeypatch.setattr(cards.llm, "chat_json", chat)
    monkeypatch.setattr(cards.services, "_post", post)
    return state


def test_model_facts_follow_the_templates_are_capped_and_cannot_replace_them(model):
    model["draft"] = draft_of(
        [
            line("f1", "模型想改写模板"),
            line("f2", "甲"),
            line("f3", "乙"),
            line("f4", "丙"),
            line("f5", "丁"),
        ],
        [
            line("f5", "丁", kind="fact"),
            cards.Line(id="i1", kind="inference", text="可能", uses=["f1", "f2"]),
        ],
    )
    card = cards.write_card(Conf, delay_signal(), {}, PREVIOUS)
    assert [(x["id"], x["text"]) for x in card["body"]["happened"]][1:] == [
        ("f2", "甲"),
        ("f3", "乙"),
        ("f4", "丙"),
    ]  # the model's f1 is dropped; its first three others stay (their ids as written), the fifth is cut
    assert card["body"]["happened"][0]["text"].startswith("登记方在 2026-11-24")
    assert [x["id"] for x in card["body"]["logic"]] == ["i1"]  # the cut fact is not shown again in logic
    assert card["status"] == "ready" and "template_fact_rejected" not in card["check"]
    sent = model["payload"]
    assert sent["template_facts"][0]["id"] == "f1" and "f2" in sent["note"]


def test_card_gets_program_why_and_gaps_after_the_models(model):
    model["draft"] = draft_of([line("f2")])
    card = cards.write_card(Conf, delay_signal(), {}, PREVIOUS)
    assert card["body"]["gaps"][0] == "模型缺口"
    assert card["body"]["gaps"][1:] == [
        "两版登记更新相隔 467 天，变化具体发生在其间哪一天，登记库接口不提供。",
        "申办方国家是模型判定，未经人工复核。",
        "还没有对照申办方自己的公告和新闻稿（公告还在采集中）。",
    ]
    assert card["body"]["why"][-1] == cards.WHY_LAST
    assert card["materials"][0]["text"].startswith("登记号：NCT1")


def test_template_facts_are_checked_by_the_program_and_not_sent_to_biocheck(model, monkeypatch):
    sent = []
    inner = cards.services._post
    monkeypatch.setattr(
        cards.services, "_post", lambda *a: (sent.append([x["id"] for x in a[4]["sentences"]]), inner(*a))[1]
    )
    model["draft"] = draft_of([line("f2")])
    model["refused"] = {"f1"}  # BioCheck would refuse it, but it is never asked
    card = cards.write_card(Conf, delay_signal(), {}, PREVIOUS)
    assert (
        [i for i in sent[0] if not i.startswith("view-")] == ["f2"]
        and card["status"] == "ready"
        and "template_fact_rejected" not in card["check"]
    )
    own = card["check"]["sentences"][0]
    assert own["id"] == "f1" and own["verdict"] == cards.PROGRAM_OK
    assert "primary_completion_date 2028-12-31 → 2031-09-30" in own["reason"]
    model["refused"] = {"f2"}  # a refused model fact only goes away
    assert cards.write_card(Conf, delay_signal(), {}, PREVIOUS)["status"] == "ready"


def test_gaps_counters_and_direction_go_as_view_sentences_and_the_refused_ones_are_dropped(
    model, monkeypatch
):
    seen = []
    inner = cards.services._post
    monkeypatch.setattr(cards.services, "_post", lambda *a: (seen.append(a[4]["sentences"]), inner(*a))[1])
    model["draft"] = cards.CardDraft(
        happened=[line("f2")],
        logic=[],
        counter=["反一", "反二"],
        gaps=["缺一", "缺二", "缺三"],
        direction="方向",
    )
    model["refused"] = {"view-g2", "view-c1", "view-c2", "view-d"}
    card = cards.write_card(Conf, delay_signal(), {}, PREVIOUS)
    views = {x["id"]: x for x in seen[0] if x["kind"] == "view"}
    assert sorted(views) == ["view-c1", "view-c2", "view-d", "view-f2", "view-g1", "view-g2", "view-g3"]
    assert views["view-g1"]["cites"] == ["m1", "m2"] and views["view-g1"]["text"] == "缺一"
    body = card["body"]
    assert card["status"] == "ready" and [x["id"] for x in body["happened"]][1:] == ["f2"]
    assert body["gaps"][:2] == ["缺一", "缺三"] and body["gaps"][2:] == cards.fixed_gaps(
        delay_signal(), PREVIOUS
    )
    assert body["counter"] == ["未找到反面材料"] and body["direction"] == ""


def test_a_template_sentence_that_differs_from_the_diff_withholds_the_card(model):
    s = delay_signal()
    s["diff"] = [ch("primary_completion_date", "2028-12-31", "2032-01-01")]  # the event says 2031-09-30
    model["draft"] = draft_of([line("f2")])
    card = cards.write_card(Conf, s, {}, PREVIOUS)
    assert card["status"] == "withheld" and card["check"]["template_fact_rejected"] is True
    assert [x["id"] for x in card["body"]["happened"]] == ["f2"]  # the body is still given
    row = next(r for r in card["check"]["sentences"] if r["id"] == "f1")
    assert row["verdict"] == cards.PROGRAM_NO and "2032-01-01" in row["reason"]


def test_status_and_enrollment_sentences_pass_by_the_program(model):
    s = sig(
        [ev("status:TERMINATED", "status", "RECRUITING", "TERMINATED")],
        [
            ch("status", "RECRUITING", "TERMINATED"),
            ch("enrollment", 100, 60),
            ch("enrollment_type", "ESTIMATED", "ACTUAL"),
        ],
    )
    model["draft"] = draft_of([line("f3")])
    model["refused"] = {"f1", "f2"}
    card = cards.write_card(Conf, s, {}, PREVIOUS)
    verdicts = {r["id"]: r["verdict"] for r in card["check"]["sentences"]}
    assert verdicts["f1"] == verdicts["f2"] == cards.PROGRAM_OK and card["status"] == "ready"
    assert "试验状态由“招募中”改为“已终止”" in card["body"]["happened"][0]["text"]
    assert "status 招募中 → 已终止" in card["check"]["sentences"][0]["reason"]


def test_inferences_over_template_sentences_are_judged_by_the_program(model, monkeypatch):
    sent = []
    inner = cards.services._post
    monkeypatch.setattr(cards.services, "_post", lambda *a: (sent.append(a[4]["sentences"]), inner(*a))[1])
    infer = lambda i, uses: cards.Line(id=i, kind="inference", text="可能", uses=uses)  # noqa: E731
    model["draft"] = draft_of([line("f2")], [infer("i1", ["f1"]), infer("i2", ["f1", "f2"])])
    card = cards.write_card(Conf, delay_signal(), {}, PREVIOUS)
    assert [x["id"] for x in card["body"]["logic"]] == ["i1", "i2"]
    assert [(x["id"], x.get("uses")) for x in sent[0] if x["kind"] == "inference"] == [("i2", ["f2"])]
    s = delay_signal()
    s["diff"] = [ch("primary_completion_date", "2028-12-31", "2032-01-01")]
    model["draft"] = draft_of([line("f2")], [infer("i1", ["f1"])])
    card = cards.write_card(Conf, s, {}, PREVIOUS)
    assert card["body"]["logic"] == [] and card["status"] == "withheld"
    assert next(r for r in card["check"]["sentences"] if r["id"] == "i1")["verdict"] == "bad_inference"


def test_the_prompt_tells_actual_below_plan_from_a_cut():
    assert "实际入组低于预计" in cards.SYSTEM and "预计人数下调" in cards.SYSTEM


# --- R3 why ---


def facts_doc(**kw):
    return {
        "facts": {
            "interventions": [{"type": "DRUG"}, {"type": "GENETIC"}, {"type": "DRUG"}, {"type": "DEVICE"}],
            "lead_sponsor": {"name": "江苏某药", "class": "INDUSTRY"},
            "phase": ["PHASE2", "PHASE3"],
            **kw,
        }
    }


def test_why_object_sponsor_events_and_the_fixed_last_line():
    s = sig([ev("completion_delay", "x", 1, 2), ev("status:TERMINATED", "status", "A", "TERMINATED")])
    out = cards.why(s, facts_doc())
    assert out[0] == "进范围：三期；有份量：无；事件：主要完成日期推迟 180 天以上、试验状态变为“已终止”"
    assert out[1] == "对象：药物、基因治疗试验，三期"
    assert out[2] == "申办方：江苏某药（登记库类别 企业）；中国机构（模型判定）"
    assert out[3:] == [cards.WHY_LAST]
    assert (
        cards.WHY_LAST == "目前只按五条判断份量：关键试验、合作方有跨国药企、江苏有试验点、走出去、监管认定；"
        "授权交易、企业属地这两条还没接上。"
    )
    reviewed = sig(
        [],
        trial={
            "sponsor": {"name": "A", "country_method": "reviewed", "china": True},
            "phase": ["PHASE2", "PHASE3"],
        },
    )
    assert cards.why(reviewed, facts_doc(interventions=[{"type": "BIOLOGICAL"}]))[1:3] == [
        "对象：生物制品试验，二/三期",
        "申办方：A（登记库类别 企业）；中国机构（已复核）",
    ]
    other = sig([], trial={"sponsor": {"name": "A", "country_method": "atlas", "china": True}, "phase": []})
    assert cards.why(other, facts_doc())[2].endswith("中国机构（atlas）")


def test_why_weight_lines_carry_their_evidence():
    weights = ["key_trial", "mnc_partner", "jiangsu_site"]
    locations = [{"state": s, "city": c} for s, c in [("Jiangsu", "Nanjing"), ("江苏 Jiangsu", "Suzhou")] * 2]
    locations += [{"state": "Jiangsu", "city": f"C{i}"} for i in range(6)] + [
        {"state": "Hubei", "city": "Wuhan"}
    ]
    collaborators = [
        {"name": "Pfizer Inc", "class": "INDUSTRY"},
        {"name": "Pfizer Inc", "class": "INDUSTRY"},
        {"name": "Pfizer Foundation", "class": "OTHER"},
        {"name": "Local Pharma", "class": "INDUSTRY"},
        {"name": "Hoffmann-La Roche", "class": "INDUSTRY"},
    ]
    s = sig([], gate={"pass": True, "weights": weights})
    out = cards.why(s, facts_doc(collaborators=collaborators, locations=locations))
    assert out[3:6] == [
        "关键试验：三期",
        "合作方有跨国药企：Pfizer Inc、Hoffmann-La Roche",
        "江苏试验点：10 个（Nanjing、Suzhou、C0、C1、C2）",
    ]


def test_why_key_trial_by_randomized_size_uses_the_larger_planned_number_and_unlisted_labels_are_skipped():
    s = sig([], [ch("enrollment", 500, 200)], gate={"pass": True, "weights": ["key_trial", "future_label"]})
    out = cards.why(s, facts_doc(phase=["PHASE2"], enrollment=200))
    assert (
        out[3] == "关键试验：随机对照，入组 500 人" and len(out) == 5
    )  # gates, object, sponsor, label, last
    assert cards.why(sig([], gate={"weights": ["jiangsu_site"]}), facts_doc())[3] == "江苏试验点：0 个"
    assert cards.why(sig([]), None)[1] == "对象：试验，三期"


# --- R4 fixed gaps ---


@pytest.mark.parametrize(("before", "added"), [("2026-08-26", False), ("2026-08-25", True)])
def test_gap_between_versions_is_over_ninety_days(before, added):
    gaps = cards.fixed_gaps(delay_signal(), {"source_updated_at": {"value": before}})
    assert any(g.startswith("两版登记更新相隔") for g in gaps) == added
    if added:
        assert gaps[0].startswith("两版登记更新相隔 91 天，")


def test_gap_sentences_order_and_conditions():
    reviewed = {"sponsor": {"name": "A", "country_method": "reviewed"}}
    only_source = cards.fixed_gaps(delay_signal(trial=reviewed), None)
    assert only_source == ["还没有对照申办方自己的公告和新闻稿（公告还在采集中）。"]
    assert cards.fixed_gaps(delay_signal(), None) == [cards.GAP_MODEL, cards.GAP_SOURCE]
    assert len(cards.fixed_gaps(delay_signal(event_date=None), PREVIOUS)) == 2  # no date: no day count


# --- write_week with the versions ---


@pytest.fixture
def quota_rule(monkeypatch):
    rule = {"version": "s1.t", "order": ["jiangsu", "key_trial", "stopped"], "quota": {"cards_per_week": 5}}
    monkeypatch.setattr(detectors, "rules", lambda name="s1": rule)


def stored(nct, payload_kw=None, state="queued"):
    s = delay_signal(object_key=nct, version_id="v-" + nct, **(payload_kw or {}))
    assert cards.queue([s]) == 1
    with db.session() as sess:
        row = sess.scalar(select(db.InsightSignal).where(db.InsightSignal.object_key == nct))
        row.card_state = state
        return row.id


def add_card(signal_id, status, body=None, week=WEEK):
    with db.session() as sess:
        c = db.InsightCard(
            signal_id=signal_id,
            signal_type="S1",
            day="2026-11-25",
            week=week,
            status=status,
            body=body or {},
            check={},
            materials=[],
            tags=[],
            order_key=[1, 1, 1],
            rules_version="s1.t",
        )
        sess.add(c)
        sess.flush()
        return c.id


def card_states():
    with db.session() as sess:
        return sorted((c.signal_id, c.status) for c in sess.scalars(select(db.InsightCard)))


def test_write_week_passes_the_versions_and_a_missing_version_fails_the_card(quota_rule, monkeypatch):
    stored("NCT1")
    stored("NCT2")
    seen = []

    def versions(s, signal, fabric=None):
        if signal["object_key"] == "NCT2":
            raise RuntimeError("fabric down")
        return {"cur": 1}, {"prev": 1}

    def write(s, payload, current, previous):
        seen.append((payload["object_key"], current, previous))
        return {"status": "ready", "body": {}, "check": {}, "materials": []}

    monkeypatch.setattr(cards, "_versions", versions)
    monkeypatch.setattr(cards, "write_card", write)
    out = cards.write_week(settings(), "2026-11-23", now=NOW)
    assert out == {"ready": 1, "withheld": 0, "failed": 1, "over_quota": 0}
    assert seen == [("NCT1", {"cur": 1}, {"prev": 1})]
    with db.session() as sess:
        failed = sess.scalar(select(db.InsightCard).where(db.InsightCard.status == "failed"))
        assert "fabric down" in failed.check["error"] and failed.body == {}
        assert {r.object_key: r.card_state for r in sess.scalars(select(db.InsightSignal))} == {
            "NCT1": "done",
            "NCT2": "failed",
        }


def test_versions_fetches_the_current_and_the_previous_one_only_when_there_is_one(monkeypatch):
    got = []
    monkeypatch.setattr(
        detectors, "fetch_version", lambda fabric, nct, vid, cutoff: got.append(vid) or {"id": vid}
    )
    assert cards._versions(None, delay_signal(), fabric=object()) == ({"id": "v2"}, {"id": "v1"})
    assert cards._versions(None, delay_signal(from_version_id=None), fabric=object()) == ({"id": "v2"}, None)
    assert got == ["v2", "v1", "v2"]


# --- R7 rewrite ---


def test_rewrite_supersedes_the_weeks_cards_and_writes_them_again(quota_rule, monkeypatch):
    a, b, c = stored("NCTA", state="done"), stored("NCTB", state="done"), stored("NCTC", state="done")
    d = stored("NCTD", state="done")
    add_card(a, "ready")
    add_card(b, "withheld")
    add_card(c, "ready", week=date(2026, 11, 16))  # another week: untouched
    add_card(d, "failed")  # not ready or withheld: untouched
    assert cards.rewrite_week("2026-11-23") == 2
    assert card_states() == sorted([(a, "superseded"), (b, "superseded"), (c, "ready"), (d, "failed")])
    with db.session() as sess:
        assert {r.object_key: r.card_state for r in sess.scalars(select(db.InsightSignal))} == {
            "NCTA": "queued",
            "NCTB": "queued",
            "NCTC": "done",
            "NCTD": "done",
        }
    monkeypatch.setattr(cards, "_versions", lambda s, sig, fabric=None: ({}, None))
    monkeypatch.setattr(
        cards, "write_card", lambda *a, **k: {"status": "ready", "body": {}, "check": {}, "materials": []}
    )
    assert cards.write_week(settings(), "2026-11-23", now=NOW)["ready"] == 2
    assert sorted(s for _, s in card_states()) == [
        "failed",
        "ready",
        "ready",
        "ready",
        "superseded",
        "superseded",
    ]


def test_rewrite_leaves_a_signal_that_is_no_longer_a_card_signal_alone():
    a = stored("NCTA", state="none")
    with db.session() as sess:
        sess.get(db.InsightSignal, a).disposition = "listed"
    add_card(a, "ready")
    assert cards.rewrite_week(WEEK) == 1
    with db.session() as sess:
        assert sess.get(db.InsightSignal, a).card_state == "none"


def test_command_line_checks_its_arguments(capsys):
    for argv in (["--rewrite"], ["--refresh-why", "--week", "2026-11-23"], ["--refresh-why", "--rewrite"]):
        with pytest.raises(SystemExit) as stop:
            cards.main(argv)
        assert stop.value.code == 2
    assert "need --week" in capsys.readouterr().err


def test_command_line_rewrite_then_writes_the_week(quota_rule, monkeypatch, capsys):
    a = stored("NCTA", state="done")
    add_card(a, "ready")
    monkeypatch.setattr(cards, "_versions", lambda s, sig, fabric=None: ({}, None))
    monkeypatch.setattr(
        cards, "write_card", lambda *a, **k: {"status": "ready", "body": {}, "check": {}, "materials": []}
    )
    cards.main(["--week", "2026-11-23", "--rewrite"])
    assert '"superseded": 1' in capsys.readouterr().out
    assert sorted(s for _, s in card_states()) == ["ready", "superseded"]


# --- R8 refresh ---


@pytest.fixture
def no_model(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the model must not be called")

    monkeypatch.setattr(cards.llm, "chat_json", boom)
    monkeypatch.setattr(cards.services, "_post", boom)


def old_body():
    return {
        "happened": [{"id": "f1", "text": "t"}],
        "logic": [{"id": "i1"}],
        "counter": ["c"],
        "direction": "d",
        "why": ["旧"],
        "gaps": [
            "模型缺口",
            "两版登记更新相隔 1 天，旧句",
            "申办方国家是模型判定，旧句",
            "未核对申办方的公告和新闻稿（旧）",
        ],
    }


def test_refresh_rebuilds_only_why_and_the_fixed_gaps_and_is_idempotent(no_model, monkeypatch):
    sid = stored("NCT1", {"gate": {"pass": True, "weights": ["jiangsu_site"]}}, state="done")
    ready = add_card(sid, "ready", old_body())
    gone = add_card(sid, "superseded", old_body())
    monkeypatch.setattr(
        cards,
        "_versions",
        lambda s, sig, fabric=None: (facts_doc(locations=[{"state": "Jiangsu", "city": "X"}]), PREVIOUS),
    )
    assert cards.refresh_why(fabric=object()) == {"refreshed": 1, "unchanged": 0, "skipped": 0}
    with db.session() as sess:
        body = sess.get(db.InsightCard, ready).body
        assert sess.get(db.InsightCard, gone).body == old_body()
    assert body["why"][3] == "江苏试验点：1 个（X）" and body["why"][-1] == cards.WHY_LAST
    assert body["gaps"] == ["模型缺口", *cards.fixed_gaps(delay_signal(), PREVIOUS)]
    assert {k: v for k, v in body.items() if k not in ("why", "gaps")} == {
        k: v for k, v in old_body().items() if k not in ("why", "gaps")
    }
    assert cards.refresh_why(fabric=object()) == {"refreshed": 0, "unchanged": 1, "skipped": 0}


def test_refresh_skips_a_card_whose_versions_cannot_be_read(no_model, monkeypatch):
    sid = stored("NCT1", state="done")
    add_card(sid, "ready", old_body())

    def down(s, signal, fabric=None):
        raise RuntimeError("down")

    monkeypatch.setattr(cards, "_versions", down)
    assert cards.refresh_why(fabric=object()) == {"refreshed": 0, "unchanged": 0, "skipped": 1}
    with db.session() as sess:
        assert sess.scalar(select(db.InsightCard)).body == old_body()


def test_command_line_refresh_prints_the_counts(no_model, monkeypatch, capsys):
    monkeypatch.setattr(cards, "refresh_why", lambda: {"refreshed": 0, "unchanged": 0, "skipped": 0})
    cards.main(["--refresh-why"])
    assert '"refreshed": 0' in capsys.readouterr().out


def test_replay_ends_with_the_refresh_and_survives_its_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cards, "refresh_why", lambda fabric=None, only=None: {"refreshed": 2, "unchanged": 0, "skipped": 1}
    )
    fabric = object()
    assert replay.replay(fabric=fabric, out_dir=str(tmp_path))["refresh"] == {
        "refreshed": 2,
        "unchanged": 0,
        "skipped": 1,
    }

    def broken(fabric=None, only=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(cards, "refresh_why", broken)
    out = replay.replay(fabric=fabric, out_dir=str(tmp_path))
    assert out["errors"] == 0 and out["refresh"] == {"error": "boom"}


def test_m1_last_line_has_no_internal_field_name():
    s = delay_signal()
    names = ["_unmapped", "completion_date", "brief_summary", "made_up_field", "locations"]
    s["diff"] += [ch(n, "a", "b") for n in names]
    last = cards.m1_text(s, {}, PREVIOUS).split(chr(10))[-1]
    assert last == "同一次更新里还改了：登记原件里的其他内容，完成日期，简介，其他字段，试验点"
    assert not any(n in last for n in names)


def test_cli_last_line_is_json(monkeypatch, capsys):
    import json

    monkeypatch.setattr(cards, "refresh_why", lambda: {"refreshed": 0, "unchanged": 1, "skipped": 0})
    cards.main(["--refresh-why"])
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == {
        "refreshed": 0,
        "unchanged": 1,
        "skipped": 0,
    }


# --- M12 upgrade events on the card (R4, G8) ---


def first_event(n=1):
    checks = [
        {
            "drug": f"drug:dev_code:D{i}",
            "drug_name": f"D{i}-1 Regimen",
            "drug_query": f"D{i}-1",
            "mesh": f"D00000{i}",
            "term": f"Term {i}",
            "prior_count": 0,
            "query": "q",
            "checked_at": "t",
        }
        for i in range(1, n + 1)
    ]
    detail = {"first_posted": "2026-11-20", "checks": checks, "lines_total": n}
    return ev("first_phase3", "phase", None, "PHASE3", detail, cls="upgrade")


def test_first_phase3_sentence_m1_row_and_gap_say_the_same_values():
    s = sig([first_event()])
    s["trial"]["phase"] = ["PHASE2", "PHASE3"]
    m1 = cards.m1_text(s, {}, PREVIOUS)
    pairs = cards.template_facts_with_values(s)
    assert [f["text"] for f, _ in pairs] == [
        "江苏某药在 2026-11-20 首次公布了 D1-1 治疗 Term 1 的三期试验登记（NCT1）。"
    ]
    assert (
        "首次登记：主申办方 江苏某药；首次公布日 2026-11-20；试验组药 D1-1；适应症 Term 1（D000001）；"
        "阶段 PHASE2/PHASE3；登记号 NCT1"
    ) in m1.split("\n")
    assert cards.missing_values(pairs, m1) == []
    gaps = cards.fixed_gaps(s, PREVIOUS)
    assert gaps[-2] == (
        '"疑似首个三期"的查法：按药名 D1-1 和疾病编码 D000001 在美国登记库查，此前三期 0 个。'
        "药名别写法、联合用药、只在国内平台登记的三期，这样查不到。"
    )
    assert gaps[-1] == cards.GAP_SOURCE and gaps[-2].startswith(cards.GAP_PREFIXES)


def test_first_phase3_puts_at_most_three_pairs_on_the_card():
    s = sig([first_event(5)])
    assert len(cards.template_facts(s)) == 3
    assert sum(g.startswith('"疑似首个三期"') for g in cards.fixed_gaps(s, PREVIOUS)) == 3


def test_mnc_partner_new_sentence_and_row_and_the_field_is_not_listed_again():
    e = ev(
        "mnc_partner_new", "collaborators", None, ["Pfizer Inc.", "Novartis AG"], {"names": []}, cls="upgrade"
    )
    s = sig([e], [ch("collaborators", [], ["x"]), ch("enrollment", 1, 2)])
    m1 = cards.m1_text(s, {}, PREVIOUS)
    assert [f["text"] for f in cards.template_facts(s)] == [
        "登记方在 2026-11-24 公布的更新中，合作方栏新增 Pfizer Inc.、Novartis AG。",
        "登记方在 2026-11-24 公布的更新中，入组人数由 1 人改为 2 人。",
    ]
    assert "合作方：新增 Pfizer Inc.、Novartis AG" in m1.split("\n")
    assert m1.split("\n")[-1] == "同一次更新里还改了：无"
    assert cards.missing_values(cards.template_facts_with_values(s), m1) == []


def test_upgrade_events_have_chinese_names_and_the_prompt_warns_against_first_in_the_world():
    assert cards.event_text("first_phase3") == "疑似首个三期"
    assert cards.event_text("mnc_partner_new") == "合作方首次出现跨国药企"
    assert "不能写成" in cards.SYSTEM and "全球首个" in cards.SYSTEM


# --- 12-01 night: the model's own fact sentences are checked word for word, and no field names ---


def test_a_model_fact_is_also_asked_as_a_view_and_dropped_when_the_names_are_not_in_the_material(model):
    model["draft"] = draft_of([line("f2", "由苏州盛科生物制药有限公司申办。"), line("f3", "第二条事实")])
    model["refused"] = {"view-f2"}  # BioCheck did not find the (invented) Chinese name in the material
    card = cards.write_card(Conf, delay_signal(), {}, PREVIOUS)
    assert [x["id"] for x in card["body"]["happened"]] == ["f1", "f3"]
    verdicts = {r["id"]: r["verdict"] for r in card["check"]["sentences"]}
    assert verdicts["view-f2"] == "unsupported" and "view-f3" in verdicts


def test_a_sentence_with_a_field_name_or_true_false_is_dropped_by_rule_and_never_sent(model, monkeypatch):
    sent = []
    inner = cards.services._post
    monkeypatch.setattr(
        cards.services, "_post", lambda *a: (sent.append([x["id"] for x in a[4]["sentences"]]), inner(*a))[1]
    )
    model["draft"] = cards.CardDraft(
        happened=[line("f2", "该试验目前无结果公布（has_results: false）。"), line("f3", "第二条事实")],
        logic=[],
        counter=["入组 enrollment: 240 不能说明什么", "名单收录不是批准"],
        gaps=["缺 true 的依据", "缺一"],
        direction="可写",
    )
    card = cards.write_card(Conf, delay_signal(), {}, PREVIOUS)
    body = card["body"]
    assert [x["id"] for x in body["happened"]] == ["f1", "f3"]
    assert body["counter"] == ["名单收录不是批准"] and body["gaps"][0] == "缺一"
    assert not {"f2", "view-f2", "view-c1", "view-g1"} & {i for ids in sent for i in ids}
    leaked = {r["id"] for r in card["check"]["sentences"] if r["verdict"] == "leak"}
    assert leaked == {"f2", "view-f2", "view-c1", "view-g1"}


def test_leaks_names_the_field_name_and_program_value_shapes_only():
    for text in (
        "(has_results: false)",
        "primary_completion_date 推迟",
        "enrollment: 240",
        "值为 True",
        "status：招募中",
    ):
        assert cards.leaks(text), text
    for text in (
        "NCT07028268 的入组人数由预计 210 人改为实际 240 人",
        "药物 SHR-A1811 二期",
        "Suzhou Suncadia Biopharmaceuticals",
        "试验状态为招募中",
    ):
        assert not cards.leaks(text), text


def test_count_phrases_keep_a_number_with_what_it_counts():
    text = "多中心（5 个国家）协调，入组 442 人，推迟 1003 天，占 12.5%，共 1,200 例"
    assert cards.count_phrases(text) == ["5个国", "442人", "1003天", "12.5%", "1200例"]
    assert cards.count_phrases("NCT05410145 在 2026-11-30 更新，一/二期") == []  # ids, dates and bare numbers


def test_a_number_must_be_in_the_cited_material_together_with_what_it_counts(model, monkeypatch):
    sent = []
    inner = cards.services._post
    monkeypatch.setattr(cards.services, "_post", lambda *a: (sent.append(a[4]["materials"]), inner(*a))[1])
    model["draft"] = draft_of(
        [
            cards.Line(id="f2", kind="fact", text="试验在 5 个国家开展", cites=["m2"]),
            cards.Line(id="f3", kind="fact", text="主要完成日期推迟 1003 天", cites=["m1"]),
        ]
    )
    text = "[5] description: Intravenous\n[5].armGroupLabels: A\n5 sites in total"  # a bare 5 is there
    card = cards.write_card(Conf, delay_signal(text=text), {}, PREVIOUS)
    assert [x["id"] for x in card["body"]["happened"]] == ["f1", "f3"]
    verdicts = {r["id"]: r for r in card["check"]["sentences"]}
    assert verdicts["f2"]["verdict"] == "number_not_in_material" and "5个国" in verdicts["f2"]["reason"]
    assert "view-f2" not in verdicts or verdicts["view-f2"]["verdict"] == "number_not_in_material"
    assert all("[5]" not in m["text"] for m in sent[0])  # the list positions of the version text are not sent
    assert any("5 sites in total" in m["text"] for m in sent[0])


def test_english_codes_of_the_word_table_are_a_leak_like_field_names():
    for text in (
        "该试验目前状态为 RECRUITING，分期为 PHASE1; PHASE2，入组人数登记为 442（ESTIMATED）。",
        "申办方类别为 INDUSTRY",
        "分期 PHASE2/PHASE3",
    ):
        assert cards.leaks(text), text
    for text in ("试验状态为招募中，二期", "申办方 Phase Bio 与 RECRUITINGX 公司", "United States 的试验点"):
        assert not cards.leaks(text), text


def test_a_model_fact_with_english_codes_is_dropped_by_rule(model):
    model["draft"] = draft_of(
        [line("f2", "该试验目前状态为 RECRUITING，分期为 PHASE2。"), line("f3", "第二条事实")]
    )
    card = cards.write_card(Conf, delay_signal(), {}, PREVIOUS)
    assert [x["id"] for x in card["body"]["happened"]] == ["f1", "f3"]
    assert {r["id"] for r in card["check"]["sentences"] if r["verdict"] == "leak"} >= {"f2", "view-f2"}
