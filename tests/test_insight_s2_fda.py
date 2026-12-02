"""S2 (M23): the FDA complete response letters and drug recalls - what is new (first seen after the first whole load),
who is in scope (company country, the FDA's own country field), the Jiangsu label, the signals and their
dispositions, the card face (the reason is the letter's own words only), the weekly table, the order key refit.
SQLite, fake Fabric / Atlas / model / BioCheck."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select
from test_insight_s2 import DOCS, Conf, FakeFabric, model, remember  # noqa: F401 - the fixture `model`

from bioradar import db, vocab
from bioradar.config import settings
from bioradar.research import cards, s2, s2_fda, s2_fda_cards

RULE = s2.rules()
NOW = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)  # 17:30 Beijing, a Wednesday
WEEK = date(2026, 11, 30)
NEW = "2026-12-02T01:00:00Z"  # 09:00 Beijing on 12-02: after the first whole load, the week of 11-30
FIRST_LOAD = "2026-11-27T14:16:09.830490Z"  # the first whole load of the letters
LETTER_TEXT = (
    "U.S. FOOD & DRUG ADMINISTRATION\n\nBLA 761308\nCOMPLETE RESPONSE\n\nJiangsu Hengrui Pharmaceuticals Co., Ltd.\n"
    "c/o Hengrui U.S.A., Inc.\n\nWe have completed our review of this application. We cannot approve it in its\n"
    "present form.\n\nThe inspection of the drug substance manufacturing facility found significant objectionable\n"
    "conditions.\n\nPlease resubmit the application after the deficiencies are addressed."
)
REASON_1 = (
    "The inspection of the drug substance manufacturing facility found significant objectionable conditions."
)
REASON_2 = "We cannot approve it in its present form."


def sponsor(name, country, method="model", reason="", state=None):
    """One answer of Atlas's company-countries."""
    return {
        "name": name,
        "name_norm": s2_fda.norm_org(name),
        "country": country,
        "method": method,
        "reason": reason,
        "review_state": state,
    }


BOOK = s2_fda.CountryBook(
    [
        sponsor("Jiangsu Hengrui Pharmaceuticals Co., Ltd.", "CN", "model", state="confirmed"),
        sponsor("Zhejiang Novus Pharma Co., Ltd.", "CN", "reviewed"),
        sponsor("Suzhou Zelgen Biopharma", "CN", "sponsor_table"),
        sponsor("Pfizer Inc.", "US"),
        sponsor("Taiwan Liposome Co., Ltd.", "TW"),
        sponsor("Mystery Bio Ltd", "unknown"),
        sponsor("Reviewed Bio Inc.", "CN", "reviewed"),
        sponsor("Hong Kong Bio Ltd", "HK", "sponsor_table"),
        sponsor("Model Only Bio Ltd", "CN", "model", state="pending"),
        sponsor("Model Unreviewed Bio Ltd", "CN"),
        sponsor("Rejected Bio Ltd", "CN", "model", state="rejected"),
    ]
)


def crl(company="Jiangsu Hengrui Pharmaceuticals Co., Ltd.", letter="2026-07-09", *, rid="CRL_BLA761308_20260709_Redacted.pdf#800430a3",
        vid="vc1", seen=NEW, kind="COMPLETE RESPONSE", nums=("BLA 761308",), text=LETTER_TEXT, seq=1):  # fmt: skip
    y, m, d = letter.split("-")
    return {
        "source_id": "fda_crl", "source_record_id": rid, "version_id": vid, "published_seq": seq,
        "title": f"{company} - {kind}", "source_url": None, "first_seen_at": seen,
        "source_published_at": {"value": letter, "meaning": "fda_letter_date_not_release_date"},
        "facts": {"text": text, "file_name": rid.split("#")[0], "letter_date": f"{m}/{d}/{y}", "letter_type": kind,
                  "company_name": company, "approval_status": "Unapproved", "application_numbers": list(nums)},
    }  # fmt: skip


def recall(firm="Shenzhen Techdow Pharmaceutical Co., Ltd.", *, country="China", city="Shenzhen", cls="Class II",
           rid="ff491598-9589-5a99-a24b-4db53d47e61d", vid="vr1", seen=NEW, event="100049", number="D-0050-2027",
           reason="Lack of Assurance of Sterility", product="Heparin Sodium Injection, USP, 5,000 USP Units/mL", seq=1):  # fmt: skip
    return {
        "source_id": "fda_api_enforcement", "source_record_id": rid, "version_id": vid, "published_seq": seq,
        "title": product, "source_url": "https://api.fda.gov/drug/enforcement.json", "first_seen_at": seen,
        "source_published_at": {"value": "2026-10-28", "meaning": "site_publish_date"},
        "facts": {"extra": {"city": city, "state": "", "status": "Ongoing", "country": country, "event_id": event,
                            "product_type": "Drugs", "recall_class": cls, "recall_number": number, "recalling_firm": firm,
                            "reason_for_recall": reason, "product_description": product,
                            "recall_initiation_date": "20261001"},
                  "structured": {"title": product, "manufacturer": firm, "publish_date": "2026-10-28"}},
    }  # fmt: skip


def crl_signal(v, info=None, book=BOOK):
    return s2_fda.detect(v, info or {}, RULE, book)


def kinds(sig):
    return [e["kind"] for e in sig["events"]]


# ---- what is new ---------------------------------------------------------------------------------------------


def test_what_came_in_with_the_first_load_is_history_and_a_later_record_is_new():
    assert crl_signal(crl(seen=FIRST_LOAD)) is None
    assert (
        recall(seen="2026-11-28T00:30:00Z") is not None
        and s2_fda.detect(recall(seen="2026-11-27T23:53:25Z"), {}, RULE, None) is None
    )
    assert kinds(crl_signal(crl())) == ["fda_crl"]
    assert kinds(s2_fda.detect(recall(cls="Class I"), {}, RULE, None)) == ["fda_recall"]


def test_a_record_with_a_previous_version_is_not_new_again():
    assert crl_signal(crl(), {"from_version_id": "v0"}) is None
    assert s2_fda.detect(recall(cls="Class I"), {"from_version_id": "v0"}, RULE, None) is None


# ---- letters -------------------------------------------------------------------------------------------------


def test_the_hengrui_letter_of_2026_07_09_is_a_card_with_the_jiangsu_label():
    sig = crl_signal(crl())
    assert sig["disposition"] == "card" and sig["event_class"] == "upgrade" and kinds(sig) == ["fda_crl"]
    assert sig["tags"] == ["jiangsu_applicant", "fda_crl"] and sig["order_key"] == [0, 0, 1, 1, 1, 1]
    assert sig["object_key"] == "regulatory:fda:crl:CRL_BLA761308_20260709_Redacted.pdf#800430a3"
    assert sig["event_date"] == "2026-07-09" and sig["week"] == "2026-11-30" and sig["list"] == "fda_crl"
    assert sig["crl"]["country"] == "CN" and sig["jiangsu"] == {
        "basis": "jiangsu",
        "words": ["Jiangsu"],
        "note": None,
    }
    assert sig["row_text"] == (
        "美国药监局（FDA）完整回应函：信函日期 2026-07-09，我们首次采到 2026-12-02，"
        "公司 Jiangsu Hengrui Pharmaceuticals Co., Ltd.，申请号 BLA 761308。"
    )
    assert sig["rules_version"] == RULE["version"] and sig["signal_type"] == "S2"


def test_only_complete_response_letters_of_chinese_companies_are_signals():
    assert crl_signal(crl(kind="TENTATIVE APPROVAL")) is None  # the other 12 kinds of letter: no signal
    assert crl_signal(crl("Pfizer Inc.")) is None  # another country: nothing
    assert crl_signal(
        crl(
            "Zhejiang Novus Pharma Co., Ltd.",
            rid="n1",
            vid="n1",
            text=LETTER_TEXT.replace("Jiangsu Hengrui", "Zhejiang Novus"),
        )
    )["tags"] == ["fda_crl"]  # no Jiangsu label


def test_country_unknown_or_waiting_review_goes_to_the_weekly_table_as_pending():
    for name in ("Mystery Bio Ltd", "A Company Atlas Never Judged"):
        sig = crl_signal(crl(name, rid=name, vid=name))
        assert (
            kinds(sig) == ["fda_crl_unverified"]
            and sig["disposition"] == "listed"
            and sig["tags"] == ["fda_crl"]
        )
    assert (
        crl_signal(crl("Reviewed Bio Inc.", rid="r", vid="r"))["disposition"] == "card"
    )  # the review beats the model


def test_taiwan_does_not_trigger_and_has_a_row_of_its_own():
    sig = crl_signal(crl("Taiwan Liposome Co., Ltd.", rid="t", vid="t"))
    assert (
        kinds(sig) == ["fda_crl_taiwan"]
        and sig["disposition"] == "listed"
        and sig["row_text"].startswith("【台湾】")
    )
    rec = s2_fda.detect(recall(country="Taiwan", city="Taipei", cls="Class I"), {}, RULE, None)
    assert (
        kinds(rec) == ["fda_recall_taiwan"]
        and rec["disposition"] == "listed"
        and rec["row_text"].startswith("【台湾】")
    )


def test_a_letter_two_years_older_than_the_day_we_first_saw_it_only_goes_to_the_weekly_table():
    assert kinds(crl_signal(crl(letter="2024-12-01"))) == [
        "fda_crl_old"
    ]  # first seen 2026-12-02: one day over
    assert crl_signal(crl(letter="2024-12-01"))["disposition"] == "listed"
    assert kinds(crl_signal(crl(letter="2024-12-02"))) == ["fda_crl"]  # exactly two years: still new
    assert kinds(crl_signal(crl(letter="2012-03-01")))[0] == "fda_crl_old"


def test_jiangsu_label_by_name_by_city_pinyin_and_not_for_taizhou():
    assert s2_fda.jiangsu_of(["Jiangsu Hengrui"], None, RULE)["basis"] == "jiangsu"
    got = s2_fda.jiangsu_of(["Suzhou Zelgen Biopharma"], None, RULE)
    assert got == {"basis": "city", "words": ["Suzhou"], "note": "按城市名判，同名城市可能不在江苏"}
    assert s2_fda.jiangsu_of(["Taizhou Kangping Pharma"], "Taizhou", RULE) is None
    assert s2_fda.taizhou(["Taizhou Kangping Pharma"], "Taizhou") and not s2_fda.taizhou(
        ["Hainan Poly"], "Haikou"
    )
    assert s2_fda.jiangsu_of(["Some Co"], "Wuxi", RULE)["words"] == ["Wuxi"]
    assert s2_fda.jiangsu_of(["Wuxi Biologics"], None, RULE)["basis"] == "city"
    assert s2_fda.jiangsu_of(["Xiamen GFA"], "Xiamen", RULE) is None
    assert s2_fda.jiangsu_of(["Some Co"], None, RULE) is None
    head = LETTER_TEXT.replace("c/o Hengrui U.S.A., Inc.", "Lianyungang, Jiangsu, China")
    passed_v = {
        **crl("Zhejiang Novus Pharma Co., Ltd.", text=head, rid="h", vid="h"),
        "parse_gate": {"status": "过门"},
    }
    sig = crl_signal(passed_v)
    assert sig["jiangsu"]["basis"] == "jiangsu" and sig["tags"] == [
        "jiangsu_applicant",
        "fda_crl",
    ]  # the address in the letter head


# ---- recalls -------------------------------------------------------------------------------------------------


def test_recall_class_i_or_a_jiangsu_firm_is_a_card_else_the_weekly_table():
    plain = s2_fda.detect(recall(), {}, RULE, None)
    assert (
        plain["disposition"] == "listed"
        and kinds(plain) == ["fda_recall"]
        and plain["tags"] == ["fda_recall"]
    )
    one = s2_fda.detect(recall(cls="Class I", rid="a", vid="a"), {}, RULE, None)
    assert (
        one["disposition"] == "card"
        and one["tags"] == ["class_i", "fda_recall"]
        and one["order_key"] == [1, 1, 1, 1, 1, 0]
    )
    wuxi = s2_fda.detect(recall("Wuxi Pharma Co", city="Wuxi", rid="b", vid="b"), {}, RULE, None)
    assert wuxi["disposition"] == "card" and wuxi["tags"] == ["jiangsu_city", "fda_recall"]
    assert wuxi["jiangsu"]["note"] == "按城市名判，同名城市可能不在江苏"
    assert wuxi["order_key"] == [1, 1, 1, 1, 1, 0]  # a recall is last, even with the Jiangsu label
    tz = s2_fda.detect(recall("Taizhou Kangping", city="Taizhou", rid="c", vid="c"), {}, RULE, None)
    assert (
        tz["disposition"] == "listed" and tz["city_note"] == "Taizhou 可能是江苏泰州，也可能是浙江台州，没判"
    )
    assert s2_fda.detect(recall(country="United States", city="Boston"), {}, RULE, None) is None
    assert s2_fda.detect(recall(country="India", city="Mumbai", cls="Class I"), {}, RULE, None) is None


def test_the_rows_of_one_recall_event_are_one_signal_and_the_rest_stay_in_also():
    rows = [
        recall(rid=f"id{i}", vid=f"v{i}", number=f"D-{i:04d}-2027", product=f"Product {i}") for i in range(13)
    ]
    sigs = [s2_fda.detect(v, {}, RULE, None) for v in rows]
    kept, late = s2.merge_duplicates(sigs)
    assert len(kept) == 1 and len(kept[0]["also"]) == 12 and late == {}
    assert kept[0]["also"][0] == {"object_key": "regulatory:fda:recall:id1", "version_id": "v1",
                                  "recall_number": "D-0001-2027", "product": "Product 1"}  # fmt: skip
    other = s2_fda.detect(recall(rid="x", vid="x", event="200"), {}, RULE, None)
    assert len(s2.merge_duplicates([*sigs, other])[0]) == 2


def test_object_key_cursor_name_and_rules():
    longest = "CRL_" + "A" * 61 + "_20260709.pdf#" + "b" * 1
    sig = crl_signal(crl(rid=(longest + "c" * (81 - len(longest)))[:81], vid="long"))
    assert len(sig["record_id"]) == 81 and len(sig["object_key"]) == 100
    assert (
        s2.cursor_name("fda_api_enforcement") == "s2_fda_recall"
        and len(s2.cursor_name("fda_api_enforcement")) <= 20
    )
    assert s2.cursor_name("fda_crl") == "s2_fda_crl" and s2.cursor_name("cde_gs") == "s2_cde_gs"
    assert RULE["order"] == ["fda_crl", "jiangsu_applicant", "btd", "conditional", "priority", "fda_recall"]
    assert RULE["quota"]["cards_per_week"] == 3 and RULE["fda"]["crl_old_years"] == 2
    assert "api.fda.gov" not in str(RULE)


def test_word_tables_have_the_new_lists_and_the_recall_classes():
    assert (
        vocab.zh("reg_list", "fda_crl") == "美国药监局完整回应函"
        and vocab.zh("reg_list", "fda_recall") == "美国药监局药品召回"
    )
    assert [vocab.zh("recall_class", c) for c in ("Class I", "Class II", "Class III")] == [
        "一级召回",
        "二级召回",
        "三级召回",
    ]
    assert "recall_class" in vocab.tables()
    assert (
        cards.event_text("fda_recall") == "新公布的召回"
        and cards.event_text("fda_crl_unverified") == "完整回应函（国别待核）"
    )


# ---- the round -----------------------------------------------------------------------------------------------


def test_round_reads_the_fda_sources_by_cursor_and_ignores_history_and_other_countries():
    feed = [
        crl(vid="a", seq=1, rid="a#1"),
        crl(seen=FIRST_LOAD, vid="b", seq=2, rid="b#1"),  # history
        crl("Pfizer Inc.", vid="c", seq=3, rid="c#1"),  # another country
        crl(kind="TENTATIVE APPROVAL", vid="d", seq=4, rid="d#1"),
        recall(cls="Class I", vid="e", seq=1, rid="e"),
        recall(country="United States", city="Boston", vid="f", seq=2, rid="f"),
        recall(seen="2026-11-27T20:00:00Z", cls="Class I", vid="g", seq=3, rid="g"),  # history
    ]
    fabric = FakeFabric(feed)
    signals, cursors, counts = s2.s2_round(fabric, after={}, now=NOW, book=BOOK)
    assert sorted(s["version_id"] for s in signals) == ["a", "e"]
    assert cursors["fda_crl"] == 4 and cursors["fda_api_enforcement"] == 3 and counts["versions"] == 7
    again, _, _ = s2.s2_round(FakeFabric(feed), after=cursors, now=NOW, book=BOOK)
    assert again == []


def test_the_sponsor_table_is_read_from_atlas_only_when_a_letter_needs_it():
    class Atlas:
        def __init__(self):
            self.asked = 0

        def company_countries(self, names):
            self.asked += 1
            self.names = list(names)
            return [sponsor("Jiangsu Hengrui Pharmaceuticals Co., Ltd.", "CN", "model", state="confirmed")]

    atlas = Atlas()
    s2.s2_round(FakeFabric([recall(cls="Class I")]), after={}, now=NOW, atlas=atlas)
    assert atlas.asked == 0
    signals, _, _ = s2.s2_round(FakeFabric([crl()]), after={}, now=NOW, atlas=atlas)
    assert atlas.asked == 1 and len(signals) == 1
    assert atlas.names == ["Jiangsu Hengrui Pharmaceuticals Co., Ltd."]  # only the batch's own company names


# ---- the cards -----------------------------------------------------------------------------------------------


def with_reasons(monkeypatch, reasons):
    def chat(s, stage, system, payload, cls, **kw):
        extra = {"reasons": reasons} if cls is s2_fda_cards.CrlDraft else {}
        draft = cls(happened=[cards.Line(id="f9", kind="fact", text="模型事实", cites=["m1"])], logic=[],
                    counter=["信函可能后来被补正"], gaps=["信里没有写补正的期限"], direction="可写信函公开", **extra)  # fmt: skip
        return draft, {"model": "fake"}

    monkeypatch.setattr(cards.llm, "chat_json", chat)


def stored_fda(*versions):
    sigs = [
        crl_signal(v) if v["source_id"] == "fda_crl" else s2_fda.detect(v, {}, RULE, None) for v in versions
    ]
    s2.queue_s2(sigs)
    return sigs


def test_letter_card_quotes_only_the_letters_own_words(model, monkeypatch):  # noqa: F811
    (v,) = remember(crl())
    (sig,) = stored_fda(v)
    too_long = "The inspection " + "x" * 200
    with_reasons(monkeypatch, [
        "The inspection of the drug substance manufacturing\nfacility found significant objectionable conditions.",  # line breaks of the scan
        "The application was rejected because of poor manufacturing quality.",  # not in the letter: dropped whole
        too_long,  # too long
        f"“{REASON_2}”",  # a quote mark around it is not part of it
        "Please resubmit the application after the deficiencies are addressed.",  # the third that fits
        "We have completed our review of this application.",  # a fourth: over the limit
    ])  # fmt: skip
    card = s2_fda_cards.write_card(Conf, sig, v, parse_gate_passed=True)
    assert card["status"] == "ready"
    texts = [x["text"] for x in card["body"]["happened"]]
    assert texts[0] == (
        "美国药监局（FDA）公开的完整回应函：信函日期 2026-07-09，我们首次采到 2026-12-02，"
        "公司 Jiangsu Hengrui Pharmaceuticals Co., Ltd.，申请号 BLA 761308。"
    )
    assert texts[1:] == [
        f"信中写道：“{REASON_1}”",
        f"信中写道：“{REASON_2}”",
        "信中写道：“Please resubmit the application after the deficiencies are addressed.”",
    ]
    assert all(t.count("模型事实") == 0 for t in texts)  # the model's own facts are not on the card
    assert card["body"]["gaps"][-1] == "申请人打不打算重新提交、什么时候提交，信里没有。"
    m1, m2 = card["materials"]
    assert (
        "approval_status" not in m1["text"] and "Unapproved" not in m1["text"]
    )  # the status column is not used
    assert "信函日期：2026-07-09（原件写作 07/09/2026）" in m1["text"].split("\n")
    assert "库里没有这封信的网址，只有信件全文和文件名" in m1["text"] and "api.fda.gov" not in m1["text"]
    assert m2["text"] == LETTER_TEXT
    why = card["body"]["why"][0]
    assert why.startswith(
        "进范围：美国药监局完整回应函；有份量：收信公司判为中国企业（人复核）、公司名或地址在江苏（按名称判，不是注册地核实）；"
        "事件：新公开的完整回应函（我们 2026-12-02 首次采到，信函日期 2026-07-09）"
    )
    assert "申办方" not in why and "CN" not in why
    assert all(
        not any(i in ids for i in ("f1", "f2", "f3", "f4")) for ids in model["sent"]
    )  # program's own: not sent
    quote = next(r for r in card["check"]["sentences"] if r["id"] == "f2")
    assert quote["verdict"] == cards.PROGRAM_OK and quote["quote"] == REASON_1


def test_letter_card_without_a_verbatim_reason_says_nothing_of_the_reason(model, monkeypatch):  # noqa: F811
    (v,) = remember(crl())
    (sig,) = stored_fda(v)
    with_reasons(monkeypatch, ["Rejected for manufacturing problems.", ""])
    card = s2_fda_cards.write_card(Conf, sig, v)
    assert card["status"] == "ready" and len(card["body"]["happened"]) == 1
    assert card["body"]["gaps"][-1] == s2_fda_cards.GAP_CRL


def test_letter_card_uses_the_letter_address_when_the_original_has_one(model, monkeypatch):  # noqa: F811
    v = crl()
    v["source_url"] = "https://www.accessdata.fda.gov/letters/CRL_BLA761308.pdf"
    remember(v)
    (sig,) = stored_fda(v)
    with_reasons(monkeypatch, [])
    m1 = s2_fda_cards.write_card(Conf, sig, v)["materials"][0]["text"]
    assert "原文网址：https://www.accessdata.fda.gov/letters/CRL_BLA761308.pdf" in m1.split("\n")
    assert "库里没有这封信的网址" not in m1


def test_a_letter_that_changed_since_the_signal_holds_the_card(model, monkeypatch):  # noqa: F811
    (v,) = remember(crl())
    (sig,) = stored_fda(v)
    with_reasons(monkeypatch, [])
    changed = crl("Other Pharma Co., Ltd.")
    assert s2_fda_cards.write_card(Conf, sig, changed)["status"] == "withheld"


def test_recall_card_face(model, monkeypatch):  # noqa: F811
    rows = [
        recall(cls="Class I", rid=f"id{i}", vid=f"v{i}", number=f"D-{i:04d}-2027", product=f"Product {i}")
        for i in range(3)
    ]
    remember(*rows)
    sig = stored_fda(*rows)[0]
    sig["also"] = [{"object_key": "k", "version_id": "v1", "recall_number": "D-0001-2027", "product": "Product 1"},
                   {"object_key": "k2", "version_id": "v2", "recall_number": "D-0002-2027", "product": "Product 2"}]  # fmt: skip
    with_reasons(monkeypatch, [])
    card = s2_fda_cards.write_card(Conf, sig, rows[0])
    assert card["status"] == "ready"
    f = [x["text"] for x in card["body"]["happened"]]
    assert f[0] == (
        "美国药监局（FDA）在 2026-10-28 公布召回：召回企业 Shenzhen Techdow Pharmaceutical Co., Ltd.（Shenzhen，China）"
        "的产品 Product 0 被列为一级召回；召回原因原文：“Lack of Assurance of Sterility”。"
    )
    assert f[1] == "同一召回事件（事件号 100049）共 3 个产品条目。"
    assert card["body"]["gaps"][-1] == s2_fda_cards.GAP_RECALL
    m1 = card["materials"][0]["text"].split("\n")
    assert (
        "召回分类：一级召回（原件写作 Class I）" in m1
        and "召回编号：D-0000-2027、D-0001-2027、D-0002-2027" in m1
    )
    assert any(line == "原文在美国药监局公开的召回数据库里，可按召回编号查。" for line in m1)
    assert card["body"]["why"][0].startswith(
        "进范围：美国药监局药品召回，召回企业所在国家为 China；有份量：一级召回；"
        "事件：新公布的召回（我们 2026-12-02 首次采到，公布日 2026-10-28）"
    )
    assert card["body"]["gaps"][-1] == "召回涉及的产品有没有在中国上市、企业有没有回应，这条记录里没有。"
    assert "Class I" not in f[0] and "二级" not in f[0]


def test_recall_card_for_a_taizhou_firm_in_class_i_carries_the_note(model, monkeypatch):  # noqa: F811
    (v,) = remember(recall("Taizhou Kangping", city="Taizhou", cls="Class I"))
    (sig,) = stored_fda(v)
    with_reasons(monkeypatch, [])
    card = s2_fda_cards.write_card(Conf, sig, v)
    assert "Taizhou 可能是江苏泰州，也可能是浙江台州，没判" in card["body"]["why"]
    assert "jiangsu_city" not in sig["tags"]


# ---- the week and the refit ----------------------------------------------------------------------------------


def test_week_has_fda_cards_in_the_order_of_the_rules_and_the_rest_in_the_weekly_table(model, monkeypatch):  # noqa: F811
    rows = remember(
        crl(rid="L1#1", vid="L1"),
        recall(cls="Class I", rid="R1", vid="R1", event="1"),
        recall("Wuxi Pharma Co", city="Wuxi", rid="R2", vid="R2", event="2"),
        crl("Zhejiang Novus Pharma Co., Ltd.", letter="2012-03-01", rid="L2#1", vid="L2"),
        crl("Mystery Bio Ltd", rid="L3#1", vid="L3"),
        crl("Taiwan Liposome Co., Ltd.", rid="L4#1", vid="L4"),
        recall(rid="R3", vid="R3", event="3"),
        recall("Taizhou Kangping", city="Taizhou", rid="R4", vid="R4", event="4"),
        recall(country="Taiwan", city="Taipei", rid="R5", vid="R5", event="5"),
    )
    stored_fda(*rows)
    with_reasons(monkeypatch, [REASON_2])
    out = cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2")
    assert out == {"ready": 3, "withheld": 0, "failed": 0, "over_quota": 0}
    made, listed = s2.week_sections(WEEK)
    assert [c["list"] for c in made] == [
        "fda_crl",
        "fda_recall",
        "fda_recall",
    ]  # the letter first, the recalls last
    assert made[0]["jiangsu_words"] == ["Jiangsu"] and made[0]["jiangsu_basis"] == "jiangsu"
    assert made[2]["jiangsu_words"] == ["Wuxi"] and made[2]["jiangsu_basis"] == "city"
    reasons = sorted(r["reason"] for r in listed)
    assert reasons == sorted([
        "信函日期比我们首次采到早两年以上，只进周表",
        "国别待核（国家判不出）",
        "台湾单列，不触发出卡",
        "台湾地区的企业单列，不出卡",
        "不是一级召回，企业也没判出在江苏，只进周表",
        "不是一级召回，企业也没判出在江苏，只进周表；Taizhou 可能是江苏泰州，也可能是浙江台州，没判",
    ])  # fmt: skip
    assert {r["list_zh"] for r in listed} == {"美国药监局完整回应函", "美国药监局药品召回"}
    assert sum(r["text"].startswith("【台湾】") for r in listed) == 2


def test_fda_cards_share_the_three_a_week_with_the_cde_lists(model, monkeypatch):  # noqa: F811
    from test_insight_s2 import btd
    from test_insight_s2 import remember as keep

    rows = [*keep(*[btd(rid=f"b{i}", vid=f"b{i}", day=f"2026-11-{20 + i}", stage="已纳入", applicant=f"公司{i}", seen="2026-12-02T01:00:00Z") for i in range(3)]),
            *remember(crl(rid="L1#1", vid="L1"))]  # fmt: skip
    s2.queue_s2([*[s2_fda_signal(v) for v in rows[3:]], *[_cde(v) for v in rows[:3]]])
    with_reasons(monkeypatch, [])
    out = cards.write_week(settings(), WEEK.isoformat(), now=NOW, signal_type="S2")
    assert out["ready"] == 3 and out["over_quota"] == 1
    made, _ = s2.week_sections(WEEK)
    assert made[0]["list"] == "fda_crl"  # the letter is first, so it keeps its card


def s2_fda_signal(v):
    return crl_signal(v)


def _cde(v):
    rec = s2.parse(v)
    return s2.signal_of(
        v, rec, s2.events_of(rec, s2.beijing_day(v["first_seen_at"]), None), v["first_seen_at"], None, RULE
    )


def test_refit_writes_the_old_sort_keys_again_and_keeps_the_rest(model):  # noqa: F811
    from test_insight_s2 import btd

    v = btd(seen=NEW)
    sig = _cde(v)
    s2.queue_s2([sig])
    with (
        db.session() as s
    ):  # what a signal looked like under the earlier rules: four places, the earlier version
        row = s.scalars(select(db.InsightSignal)).one()
        row.order_key, row.rules_version = [0, 0, 1, 1], "s2.2026-12-01.1"
        row.payload = {**row.payload, "order_key": [0, 0, 1, 1], "rules_version": "s2.2026-12-01.1"}
    assert s2.refit_order_keys(dry_run=True) == {
        "refit_order": True,
        "dry_run": True,
        "signals": 1,
        "cards": 0,
    }
    with db.session() as s:
        assert s.scalars(select(db.InsightSignal)).one().order_key == [0, 0, 1, 1]  # a dry run writes nothing
    assert s2.refit_order_keys()["signals"] == 1
    with db.session() as s:
        row = s.scalars(select(db.InsightSignal)).one()
        assert row.order_key == [1, 0, 0, 1, 1, 1] and row.rules_version == RULE["version"]
        assert (
            row.disposition == "card"
            and row.card_state == "queued"
            and row.payload["order_key"] == row.order_key
        )
        assert (
            len(list(s.scalars(select(db.InsightSignalHistory)))) == 2
        )  # the first evaluation and the refit
    assert s2.refit_order_keys()["signals"] == 0  # again: nothing to do


@pytest.mark.parametrize("name", ["s2_fda_crl", "s2_fda_recall"])
def test_cursor_names_fit_the_column(name):
    assert len(name) <= db.InsightCursor.name.type.length


def test_atlas_company_countries_goes_in_batches_of_100_and_joins_the_answers():
    from bioradar.adapters.atlas import Atlas

    calls = []

    class Reply:
        status_code = 200

        def __init__(self, names):
            self.names = names

        def json(self):
            return {
                "countries": [
                    {"name": n, "name_norm": n.lower(), "country": "CN", "method": "model", "reason": ""}
                    for n in self.names[::2]
                ]
            }

    class Client:
        def request(self, method, path, headers=None, params=None):
            calls.append((method, path, params))
            return Reply(params["name"])

    names = [f"Company {i}" for i in range(230)] + [
        "Company 1",
        "",
    ]  # a repeat and an empty one are not asked twice
    got = Atlas(settings(), client=Client()).company_countries(names)
    assert [len(c[2]["name"]) for c in calls] == [100, 100, 30] and {c[1] for c in calls} == {
        "/api/census/company-countries"
    }
    assert len(got) == 50 + 50 + 15 and got[0]["name"] == "Company 0"


def test_the_book_follows_atlas_china_taiwan_other_and_pending_without_a_review_hold():
    book = s2_fda.CountryBook([
        sponsor("A Bio", "MO", "sponsor_table"), sponsor("B Bio", "TW"), sponsor("C Bio", "DE"), sponsor("D Bio", "unknown", "sponsor_table"),
        sponsor("E Bio", "CN", "reviewed"),
    ])  # fmt: skip
    assert [book.judge(n)["verdict"] for n in ("A Bio", "B Bio", "C Bio", "D Bio", "E Bio", "Never Asked")] == [
        "china", "taiwan", "other", "pending", "china", "pending"
    ]  # fmt: skip
    assert [book.judge(n)["method"] for n in ("A Bio", "D Bio", "E Bio")] == [
        "申办方表",
        "申办方表",
        "人复核",
    ]
    assert book.judge("Never Asked")["why"] == "Atlas 没有判过这家公司的国别"


def test_the_card_says_china_company_with_how_it_was_judged(model, monkeypatch):  # noqa: F811
    for company, word in (
        ("Jiangsu Hengrui Pharmaceuticals Co., Ltd.", "中国企业（人复核）"),
        ("Suzhou Zelgen Biopharma", "中国企业（申办方表）"),
        ("Reviewed Bio Inc.", "中国企业（人复核）"),
    ):
        v = crl(company, rid=company, vid=company)
        sig = crl_signal(v)
        with_reasons(monkeypatch, [])
        assert word in s2_fda_cards.gate_sentence(sig)


def test_a_model_answer_of_china_waits_for_a_person_before_it_gets_a_card():
    for name in ("Model Only Bio Ltd", "Model Unreviewed Bio Ltd"):  # pending, or no review_state at all
        sig = crl_signal(crl(name, rid=name, vid=name))
        assert kinds(sig) == ["fda_crl_unverified"] and sig["disposition"] == "listed"
        assert sig["events"][0]["why"] == "模型判为中国" and sig["crl"]["country"] == "CN"
        assert sig["tags"] == ["fda_crl"]
    # a person confirmed it (Hengrui in BOOK): a card, the method on the card is the person's
    sig = crl_signal(crl())
    assert kinds(sig) == ["fda_crl"] and sig["crl"]["country_method"] == "人复核"
    assert crl_signal(crl("Rejected Bio Ltd", rid="rj", vid="rj")) is None  # a person said no: not China
    # the sponsor table and a review as the method stand without review_state
    assert kinds(crl_signal(crl("Hong Kong Bio Ltd", rid="hk", vid="hk"))) == ["fda_crl"]
    assert kinds(crl_signal(crl("Zhejiang Novus Pharma Co., Ltd.", rid="zn", vid="zn"))) == ["fda_crl"]


def test_the_weekly_row_of_a_model_china_answer_says_what_is_waiting(model, monkeypatch):  # noqa: F811
    rows = remember(crl("Model Only Bio Ltd", rid="m#1", vid="m1"))
    stored_fda(*rows)
    made, listed = s2.week_sections(WEEK)
    assert made == [] and [r["reason"] for r in listed] == ["国别待核（模型判为中国）"]
