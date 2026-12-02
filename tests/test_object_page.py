"""M59 object page, radar side: the two read-only routes ask Atlas, add the radar's own cards, take contact
details out, and fail soft. Atlas is stood in for by made-up answers; the real numbers come from the API."""

import itertools
from datetime import date

import pytest
from fastapi.testclient import TestClient

from bioradar import db, object_page_api
from bioradar.adapters.atlas import Atlas, AtlasError
from bioradar.app import app
from bioradar.config import settings

SEQ = itertools.count(1)
PAGE = {
    "ref": "trial:nct:NCT07028268",
    "name": "一项试验",
    "claims": {"own": {"items": [{"text": "入组 240 人\n联系人：张三 13800138000"}], "groups": []}, "about": {"items": [], "groups": []}},
    "links": [{"kind": "trial", "items": [{"ref": "trial:nct:NCT07028268", "name": "一项试验"}]}],
}


@pytest.fixture(autouse=True)
def fresh_cache():
    object_page_api.CACHE.clear()


def client():
    c = TestClient(app)
    assert c.post("/api/session", json={"credential": settings().dev_credential}).status_code == 200
    return c


def add_card(nct, week=date(2026, 11, 30), status="ready", title="A Trial"):
    with db.session() as s:
        sig = db.InsightSignal(
            signal_type="S1", object_key=nct, version_id="v" + nct + str(next(SEQ)), rules_version="r", payload={"title": title},
            tags=[], order_key=[1],
        )
        s.add(sig)
        s.flush()
        card = db.InsightCard(
            signal_id=sig.id, signal_type="S1", day="2026-12-01", status=status, body={}, check={}, materials=[],
            tags=[], order_key=[1], rules_version="r", week=week,
        )
        s.add(card)
        s.commit()
        return card.id


def test_login_is_required():
    c = TestClient(app)
    assert c.get("/api/object-page/search", params={"q": "YL202"}).status_code in (401, 403)
    assert c.get("/api/object-page/page", params={"ref": "drug:dev_code:YL202"}).status_code in (401, 403)


def test_search_passes_through_and_short_query_is_not_asked(monkeypatch):
    asked = []
    monkeypatch.setattr(Atlas, "object_search", lambda self, q: asked.append(q) or {"query": q, "exact": None, "candidates": []})
    c = client()
    assert c.get("/api/object-page/search", params={"q": "a"}).json()["candidates"] == []
    assert asked == []
    assert c.get("/api/object-page/search", params={"q": "YL202"}).json()["query"] == "YL202"
    assert asked == ["YL202"]


def test_page_adds_cards_strips_contacts_and_finds_related(monkeypatch):
    card_id = add_card("NCT07028268")
    add_card("NCT07028268", status="superseded")
    monkeypatch.setattr(Atlas, "object_page", lambda self, ref, block, group, cursor: PAGE)
    got = client().get("/api/object-page/page", params={"ref": "drug:dev_code:SHR2017"}).json()
    text = got["claims"]["own"]["items"][0]["text"]
    assert "张三" not in text and "13800138000" not in text and "入组 240 人" in text
    assert [x["id"] for x in got["related"]["cards"]] == [card_id]
    assert got["related"]["weeks"] == ["2026-11-30"] and got["related"]["overdue"] is False


def test_overdue_flag_comes_from_the_b1_signal(monkeypatch):
    with db.session() as s:
        s.add(db.InsightSignal(signal_type="B1", object_key="NCT07028268", version_id="b1", rules_version="r", payload={}, tags=[], order_key=[1]))
        s.commit()
    monkeypatch.setattr(Atlas, "object_page", lambda self, ref, block, group, cursor: PAGE)
    assert client().get("/api/object-page/page", params={"ref": "drug:dev_code:SHR2017"}).json()["related"]["overdue"] is True


def test_atlas_down_or_unknown_object(monkeypatch):
    def down(self, *a):
        raise AtlasError("unreachable", "http://secret-host:1")

    monkeypatch.setattr(Atlas, "object_page", down)
    monkeypatch.setattr(Atlas, "object_search", down)
    c = client()
    for r in (c.get("/api/object-page/page", params={"ref": "drug:dev_code:A1"}), c.get("/api/object-page/search", params={"q": "abc"})):
        assert r.status_code == 503 and "secret-host" not in r.text
    monkeypatch.setattr(Atlas, "object_page", lambda self, ref, block, group, cursor: None)
    assert c.get("/api/object-page/page", params={"ref": "drug:dev_code:NONE"}).status_code == 404


def test_odd_ref_is_refused(monkeypatch):
    monkeypatch.setattr(Atlas, "object_page", lambda self, ref, block, group, cursor: PAGE)
    c = client()
    assert c.get("/api/object-page/page", params={"ref": "not a ref"}).status_code == 422
    assert c.get("/api/object-page/page", params={"ref": "name-org:苏州宜联生物医药有限公司"}).status_code == 200


def test_cards_block_fails_soft(monkeypatch):
    monkeypatch.setattr(Atlas, "object_page", lambda self, ref, block, group, cursor: PAGE)
    c = client()
    monkeypatch.setattr(object_page_api, "db", None)  # the cards block cannot read its database
    got = c.get("/api/object-page/page", params={"ref": "drug:dev_code:SHR2017"})
    assert got.status_code == 200 and got.json()["related"]["cards"] is None


def test_site_countries_come_in_chinese_with_the_english_as_hint(monkeypatch):
    page = {"ref": "trial:nct:NCT1", "claims": {"own": {"items": [{"label": "试验点所在国家", "text": "Japan、China", "parts": ["Japan", "China"]}], "groups": []}, "about": {"items": [], "groups": []}}, "links": []}
    monkeypatch.setattr(Atlas, "object_page", lambda self, ref, block, group, cursor: page)
    item = client().get("/api/object-page/page", params={"ref": "trial:nct:NCT1"}).json()["claims"]["own"]["items"][0]
    assert item["text"] == "日本、中国" and item["hint"] == "Japan、China" and "parts" not in item


def test_peers_asks_atlas_graph_for_drugs_only_and_fails_soft(monkeypatch):
    asked = []

    def fake_call(self, method, path, **kw):
        asked.append((method, path, kw.get("params")))
        return {"peer_count": 1, "peers": [{"nature": "线索", "peer": "EXENATIDE", "sponsors": ["联系人：张三 13800138000"]}]}

    monkeypatch.setattr(Atlas, "_call", fake_call)
    c = client()
    got = c.get("/api/object-page/peers", params={"ref": "drug:name:exendin 9 39"})
    assert got.status_code == 200 and got.json()["peers"][0]["nature"] == "线索"
    assert asked == [("GET", "/api/graph/drugs/drug%3Aname%3Aexendin%209%2039/peers", {"limit": 200, "trial_limit": 5})]
    assert "13800138000" not in got.text  # 联系方式照样去掉
    assert c.get("/api/object-page/peers", params={"ref": "trial:nct:NCT07028268"}).status_code == 422
    monkeypatch.setattr(Atlas, "_call", lambda self, *a, **k: (_ for _ in ()).throw(AtlasError("unreachable", "x")))
    object_page_api.CACHE.clear()
    assert c.get("/api/object-page/peers", params={"ref": "drug:name:exendin 9 39"}).status_code == 503
