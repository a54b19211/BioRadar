"""M55 data-holdings page: the page opens on an empty database and when Fabric or Atlas cannot be read (A7,
R9), no banned words (A2),
the status words (R3, rulings 7 and 9), the light numbers (nightly + arrived since, with their time),
nothing hard-coded (A9).
The databases are stood in for by made-up snapshot dicts: this tests the logic, the numbers on the real page
come only from the API."""

import re
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from bioradar import app as api_module
from bioradar.app import app
from bioradar.config import settings
from bioradar.inventory import build, check, data, source
from bioradar.inventory import status as st

NOW = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)
SNAP_AT = "2026-11-30T21:00:00+00:00"


def row(plan, stored, verdict="ok", scheduled=True, gap=0, **more):
    return {
        "watch_id": plan,
        "tier": "must",
        "scheduled": scheduled,
        "state": "idle",
        "verdict": verdict,
        "stored": stored,
        "site_total": stored + (gap or 0),
        "gap": gap,
        "earliest_date": "2016-01-01",
        "latest_date": "2026-11-27",
        "last_success_at": SNAP_AT,
        "bottom_reached_at": SNAP_AT,
        "record_keys": ["facts.trial_id", "source_url", "first_seen_at"],
        "source_seq": 100,
        "snapshot_at": SNAP_AT,
        **more,
    }


def snapshot(*rows, samples=()):
    return {"snapshot_at": SNAP_AT, "watches": list(rows), "samples": list(samples)}


def live_for(plan, added, **more):
    return {
        "asked_at": "2026-12-01T03:59:30+00:00",
        "sources": {
            "s": {
                "added": {plan: added},
                "added_as_of": "2026-12-01T03:59:30+00:00",
                "newest_at": "2026-12-01T03:59:00+00:00",
                "newest_as_of": "2026-12-01T03:59:30+00:00",
                "collecting_plan": plan,
                "samples": [],
                "samples_as_of": None,
                **more,
            }
        },
    }


def client(monkeypatch, snap=None, live=None, counts=None):
    monkeypatch.setattr(source, "snapshot", lambda: snap or dict(build.EMPTY_SNAPSHOT))
    monkeypatch.setattr(source, "live", lambda: live)
    monkeypatch.setattr(source, "counts", lambda: counts)
    c = TestClient(app)
    assert c.post("/api/session", json={"credential": settings().dev_credential}).status_code == 200
    return c


def test_the_page_opens_on_an_empty_database_and_says_nothing_is_collected(monkeypatch):
    c = client(monkeypatch)
    home = c.get("/api/inventory")
    assert home.status_code == 200
    view = home.json()
    assert len(view["categories"]) == 8 and view["total"] == "还没开始采" and view["read_at"] is None
    assert {x["count"] for x in view["categories"] if x["id"] != "made"} == {"还没开始采"}
    for category in view["categories"]:
        page = c.get(f"/api/inventory/{category['id']}")
        assert page.status_code == 200
        body = page.json()
        assert body["samples"] == [] and body["no_samples"] == "暂时没有" and body["columns"]
        assert all(col["count"] == "还没开始采" for col in body["columns"] if col["id"] != "_unfiled")
    assert c.get("/api/inventory/trials").json()["fields"]["rows"], (
        "the field text comes from the hand-written file, not the database"
    )


def test_unreadable_sources_never_become_errors(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(source.Fabric, "inventory", broken)
    monkeypatch.setattr(source.Fabric, "inventory_live", broken)
    monkeypatch.setattr(source.Atlas, "inventory", broken)
    source.CACHE.clear()
    assert (
        source.read_snapshot() is None
        and source.read_live() is None
        and source.read_counts() is None
    )


def test_no_login_no_page_and_an_unknown_category_is_a_404(monkeypatch):
    client(monkeypatch)
    assert TestClient(app).get("/api/inventory").status_code == 401
    assert client(monkeypatch).get("/api/inventory/nope").status_code == 404


def test_banned_words_and_zero_counts_are_not_on_the_page(monkeypatch):
    snap = snapshot(
        row("ct-drug-trials", 1448),
        row("fda-crl", 462, verdict="short", gap=4),
        row("nmpa-ggtg", 0, verdict="not_read", scheduled=False),
        samples=[
            {
                "watch_id": "ct-drug-trials",
                "rank": 1,
                "version_id": "a" * 64,
                "title": "payload verdict",
                "dated": "2026-11-20",
                "url": "https://x",
                "body_head": "正文",
                "attachments": [],
            }
        ],
    )
    counts = {
        "kinds": {"org": 10, "drug": 0, "trial": 5, "condition": 2, "application": 0},
        "predicates": {},
        "china_orgs": 3,
    }
    texts = [
        t
        for page in [build.overview(snap, None, counts, NOW)]
        + [build.category_page(c["id"], snap, None, counts, NOW) for c in data.load_catalog()["categories"]]
        for t in check.strings(build.public(page))
    ]
    report = check.banned_report(
        texts + check.file_texts(data.DIR / "catalog.json", data.DIR / "fields.json")
    )
    assert not any(report["banned"].values()), report
    assert report["zero_counts"] == []


def test_status_words_follow_the_rulings():
    ok, short, none = ("ok", None), ("short", 3), ("none", None)
    assert st.plan_state(row("p", 5), None) == ok
    assert st.plan_state(row("p", 5, verdict="short", gap=7), None) == ("short", 7)
    assert st.plan_state(row("p", 5, verdict="short", gap=None), None) == (
        "short",
        None,
    )  # gap unknown: no number
    assert st.plan_state(row("p", 5, scheduled=False), None) == (
        "paused",
        None,
    )  # paused with data: real count, 已暂停
    # paused with no data: still not started
    assert st.plan_state(row("p", 0, scheduled=False), None) == none
    assert st.plan_state(row("p", 5, scheduled=False), "只看最新") == ("latest", None)
    # latest-only shows only when the database has data
    assert st.plan_state(row("p", 0), "只看最新") == none
    assert st.combine([ok, ok], False) == ok and st.combine([short, short], False) == ("short", 6)
    # inside one column: the gap of what is still short
    assert st.combine([ok, short], True) == ("short", 3)
    assert st.combine([ok, short], False) == ("short", None) and st.combine([ok, none], False) == (
        "short",
        None,
    )  # a category mix: only 还在补
    assert (
        st.status("short", 1200)["text"] == "还在补，差 1,200 条"
        and st.status("short", None)["text"] == "还在补"
    )


def test_the_count_is_the_nightly_count_plus_what_arrived_and_is_marked_collecting():
    snap = snapshot(row("ct-drug-trials", 100, verdict="short", gap=30))
    rows = build.plan_rows(snap, live_for("ct-drug-trials", 12))
    assert (
        rows["ct-drug-trials"]["stored"] == 112
        and rows["ct-drug-trials"]["gap"] == 18
        and rows["ct-drug-trials"]["collecting"]
    )
    page = build.category_page("trials", snap, live_for("ct-drug-trials", 12), None, NOW)
    first = page["columns"][0]
    assert (
        first["count"] == "112 项"
        and first["status"]["text"].startswith("在跑，最后读取")  # being written comes first
        and first["collecting"]
        and page["collecting"]
    )
    assert page["read_at"] == "11:59:30" and first["as_of"] is None  # a fresh read carries no "as of" mark


def test_a_light_number_that_could_not_be_read_is_the_last_one_with_its_time():
    snap = snapshot(row("ct-drug-trials", 100))
    stale = live_for("ct-drug-trials", 12)
    stale["asked_at"] = "2026-12-01T04:00:00+00:00"
    stale["sources"]["s"]["added_as_of"] = "2026-12-01T03:50:00+00:00"  # ten minutes older than this round
    first = build.category_page("trials", snap, stale, None, NOW)["columns"][0]
    assert first["count"] == "112 项" and first["as_of"] == "12-01 11:50"  # Beijing time
    never = live_for("ct-drug-trials", None)
    first = build.category_page("trials", snap, never, None, NOW)["columns"][0]
    assert (
        first["count"] == "100 项" and first["as_of"] == "12-01 05:00"
    )  # only the nightly count, with the reconciliation's time


def test_samples_are_the_newest_stored_and_fall_back_to_the_nightly_list():
    nightly = [
        {
            "watch_id": "ct-drug-trials",
            "rank": 1,
            "version_id": "a" * 64,
            "title": "夜里的",
            "dated": "2026-11-01",
            "url": "u",
            "body_head": "",
            "attachments": [],
        }
    ]
    snap = snapshot(row("ct-drug-trials", 100), samples=nightly)
    assert [s["title"] for s in build.category_page("trials", snap, None, None, NOW)["samples"]] == ["夜里的"]
    fresh = live_for(
        "ct-drug-trials",
        1,
        samples=[
            {
                "watch_id": "ct-drug-trials",
                "version_id": "b" * 64,
                "title": "刚入库的",
                "dated": "2026-12-01",
                "url": "https://x/b",
                "body_head": "正文",
                "attachments": ["附件"],
                "received_at": "2026-12-01T03:59:00+00:00",
            }
        ],
    )
    page = build.category_page("trials", snap, fresh, None, NOW)
    assert [s["title"] for s in page["samples"]] == ["刚入库的"] and page["samples"][0][
        "url"
    ] == "https://x/b"
    assert [t["title"] for t in build.overview(snap, fresh, None, NOW)["ticker"]] == ["刚入库的"]


def test_the_lists_are_consistent_and_hold_no_hard_coded_counts():
    catalog, fields = data.load_catalog(), data.load_fields()
    assert data.check_catalog(catalog) == []
    assert data.check_fields(catalog, fields) == []  # every field has name, use, example and where
    columns = [c for _, c in data.all_columns(catalog) if c.get("kind") != "atlas" and c.get("enabled", True)]
    assert (
        sum(len(c["plans"]) for c in columns) + len(catalog["hidden_plans"]) == 67
    )  # 64 plans shown, 3 hidden; 12-02 挂上 cninfo、drugsfda 两个、orangebook 两个
    assert len(columns) == 40  # the count on the page is worked out from the list
    shown = build.overview(None, None, None, NOW, catalog)["facts"][1]["value"]
    assert shown == f"{len(columns)} 个"
    urls = {c["id"]: c.get("official_url") for c in columns}
    assert (
        urls["biorxiv"] == "https://www.biorxiv.org"
        and urls["medrxiv"] == "https://www.medrxiv.org"
        and urls["arxiv"] == "https://arxiv.org"
    )
    assert urls["articles"] == "https://www.cde.org.cn"
    raw = (data.DIR / "catalog.json").read_text(encoding="utf-8") + (data.DIR / "fields.json").read_text(
        encoding="utf-8"
    )
    assert not re.search(r"\d{1,3}(,\d{3})+", raw), "a count written into the list"


def test_a9_no_count_is_written_into_the_lists_or_the_page_code(tmp_path):
    files = [data.DIR / "catalog.json", data.DIR / "fields.json"]
    page = data.DIR.parents[2] / "apps" / "web" / "src" / "pages" / "InventoryPage.vue"
    assert check.hardcoded_report(files + ([page] if page.exists() else [])) == []
    bad = tmp_path / "x.json"
    bad.write_text('{"note": "官方网站上共 228,268 项", "n": "1448 项"}', encoding="utf-8")
    assert {f["text"] for f in check.hardcoded_report([bad])} == {"228,268 项", "228,268", "1448 项"}


def test_the_field_check_passes_when_any_listed_key_is_in_the_record_and_waits_when_there_is_no_record():
    catalog, fields = data.load_catalog(), data.load_fields()
    keys = [
        "facts.structured.fields.申请人",
        "facts.structured.fields.受理号",
        "facts.structured.fields.药品名称",
        "source_url",
        "first_seen_at",
    ]
    snap = snapshot(row("cde-xxgk-2", 5, record_keys=keys))
    report = check.fields_report(catalog, fields, snap, None)
    assert (
        "cde/企业@implied" not in report["missing"] and "cde/企业@accept" in report["unchecked"]
    )  # 申请人 is one of its four keys; no record: wait
    assert report["provenance_missing"] == [] and "cde/受理号@implied" not in report["missing"]
    bare = snapshot(row("cde-xxgk-2", 5, record_keys=["source_url", "first_seen_at"]))
    assert "cde/受理号@implied" in check.fields_report(catalog, fields, bare, None)["missing"]


def test_the_cache_shares_one_read_and_keeps_the_last_good_one(monkeypatch):
    source.CACHE.clear()
    calls = {"n": 0}

    def read():
        calls["n"] += 1
        return {"sources": {"a": 1}} if calls["n"] == 1 else None

    assert source.cached("live", read, None) == {"sources": {"a": 1}}
    assert (
        source.cached("live", read, None) == {"sources": {"a": 1}} and calls["n"] == 1
    )  # inside the TTL: no new read
    source.CACHE["live"] = (source.CACHE["live"][0], 0.0)  # expired
    assert (
        source.cached("live", read, None) == {"sources": {"a": 1}} and calls["n"] == 2
    )  # the read failed: the last good one
    source.CACHE.clear()


@pytest.fixture(autouse=True)
def _clean():
    source.CACHE.clear()
    yield
    source.CACHE.clear()
    assert api_module.app is app


# ——小窗看表（M55-R11）——

from bioradar.inventory import table  # noqa: E402


def cell(text, long=False):
    return {"text": text, "long": long, "length": len(text)}


def fake_rows(n, cursor="c1"):
    return lambda plans, paths, cur: {
        "rows": [
            {
                "version_id": "a" * 64,
                "seq": 100 - i,
                "received_at": "2026-12-01T03:00:00+00:00",
                "dated": "2026-11-30",
                "url": f"https://x/{i}",
                "cells": {
                    "facts.trial_id": cell(f"NCT{i}"),
                    "facts.phase": cell('["PHASE3"]'),
                    "facts.official_title": cell("长" * 300, True),
                },
            }
            for i in range(n)
        ],
        "cursor": cursor,
    }


def trial_table(read, start=0, stored=500):
    catalog, fields = data.load_catalog(), data.load_fields()
    category, column = table.find(catalog, "trials", "ct")
    snap = snapshot(row("ct-drug-trials", stored))
    return table.fabric_table(
        category,
        column,
        table.column_fields(category, column, fields),
        None,
        start,
        snap,
        None,
        catalog,
        read=read,
    )


def test_the_table_window_has_chinese_headers_hover_text_raw_keys_and_row_numbers():
    page = trial_table(fake_rows(50), start=50)
    names = [h["name"] for h in page["headers"]]
    assert names[:3] == ["登记号", "试验名称", "申办方"] and all(h["use"] for h in page["headers"])
    assert (
        page["headers"][0]["raw"] == "facts.trial_id"
    )  # shown under the header when the person asks for the database's own names
    assert (
        [r["n"] for r in page["rows"]][:2] == [51, 52]
        and page["from"] == 51
        and page["to"] == 100
        and page["total"] == 500
        and page["has_more"]
    )
    assert page["rows"][0]["url"] == "https://x/0" and page["rows"][0]["dated"] == "2026-11-30"


def test_table_cells_use_chinese_for_fixed_words_cut_long_values_and_take_any_listed_key():
    page = trial_table(fake_rows(1))
    by_header = dict(zip([h["name"] for h in page["headers"]], page["rows"][0]["cells"]))
    assert by_header["分期"]["text"] == "三期"  # PHASE3 shown in Chinese
    assert by_header["试验名称"]["long"] is True and by_header["登记号"]["text"] == "NCT0"
    cde = table.find(data.load_catalog(), "cde", "accept")
    field = next(f for f in table.column_fields(*cde, data.load_fields()) if f["name"] == "企业")
    assert (
        table.fabric_cells(
            field, {"facts.structured.fields.企业名称": cell("某某制药")}, data.load_catalog()
        )["text"]
        == "某某制药"
    )


def test_the_last_page_has_no_next_and_an_unreadable_source_gives_an_unreadable_empty_table():
    assert trial_table(fake_rows(10, cursor=None), start=490, stored=500)["has_more"] is False
    page = trial_table(lambda *a: None)
    assert page["unreadable"] is True and page["rows"] == [] and page["total"] == 500


def test_atlas_tables_show_names_ids_and_claims_in_words():
    catalog = data.load_catalog()
    _, column = table.find(catalog, "made", "trials")
    got = {
        "rows": [
            {
                "id_scheme": "nct",
                "id_value": "NCT1",
                "name": "",
                "claims": {
                    "trial.phase": ["PHASE3"],
                    "trial.status": "RECRUITING",
                    "trial.sponsor": {"name": "某公司"},
                },
            }
        ],
        "cursor": None,
    }
    page = table.atlas_table(
        column, None, 0, {"kinds": {"trial": 1}}, catalog, data.load_fields(), read=lambda *a: got
    )
    cells = dict(zip([h["name"] for h in page["headers"]], page["rows"][0]["cells"]))
    assert (
        cells["官方编号"]["text"] == "NCT1"
        and cells["申办方"]["text"] == "某公司"
        and cells["分期和状态"]["text"] == "三期，招募中"
    )
    assert page["total"] == 1 and page["headers"][0]["use"]
    assert (
        table.atlas_table(column, None, 0, None, catalog, data.load_fields(), read=lambda *a: None)[
            "unreadable"
        ]
        is True
    )


def test_the_window_is_read_only_every_route_is_a_get_and_the_full_text_route_only_serves_listed_keys(
    monkeypatch,
):
    paths = {p: set(ms) for p, ms in app.openapi()["paths"].items() if p.startswith("/api/inventory")}
    assert len(paths) == 6 and all(
        ms == {"get"} for ms in paths.values()
    )  # overview, numbers (M58), ledger card (12-02), category, table rows, full text: reads only
    c = client(monkeypatch)
    monkeypatch.setattr(source, "read_value", lambda version, key: "全文")
    assert c.get(
        "/api/inventory/trials/ct/value", params={"version": "a" * 64, "key": "facts.official_title"}
    ).json() == {"text": "全文"}
    assert (
        c.get(
            "/api/inventory/trials/ct/value", params={"version": "a" * 64, "key": "raw_content"}
        ).status_code
        == 404
    )  # not a listed field
    monkeypatch.setattr(source, "read_rows", lambda *a: None)
    got = c.get("/api/inventory/trials/ct/rows")
    assert got.status_code == 200 and got.json()["unreadable"] is True
    assert c.get("/api/inventory/trials/nope/rows").status_code == 404


def test_a_win_over_the_object_tables_says_it_is_in_id_order_and_a_column_without_a_site_has_no_link():
    catalog = data.load_catalog()
    _, column = table.find(catalog, "made", "companies")
    got = table.atlas_table(
        column,
        None,
        0,
        {"kinds": {"org": 1}},
        catalog,
        data.load_fields(),
        read=lambda *a: {"rows": [], "cursor": None},
    )
    assert got["note"] == catalog["ui"]["table_note_id"] and "按编号排列" in got["note"]
    page = trial_table(fake_rows(1))
    assert page["note"] == catalog["ui"]["table_note"] and "最新入库" in page["note"]
    urls = {c["id"]: c.get("official_url") for _, c in data.all_columns(catalog)}
    assert (
        urls["ashare"] == "https://www.cninfo.com.cn" and urls["pharma_releases"] is None
    )  # nothing invented
    fields = data.load_fields()["categories"]["made"]["fields"]
    assert next(f for f in fields if f["name"] == "试验所在国家")["example"] == "China"


def test_both_times_of_a_sample_are_kept_when_the_light_layer_has_it():
    fresh = live_for(
        "ct-drug-trials",
        1,
        samples=[
            {
                "watch_id": "ct-drug-trials",
                "version_id": "b" * 64,
                "title": "补采来的老记录",
                "dated": "2019-03-01",
                "url": "u",
                "body_head": "",
                "attachments": [],
                "received_at": "2026-12-01T03:59:00+00:00",
            }
        ],
    )
    sample = build.category_page("trials", snapshot(row("ct-drug-trials", 5)), fresh, None, NOW)["samples"][0]
    assert (
        sample["dated"] == "2019-03-01" and sample["arrived"] == "12-01 11:59"
    )  # official date and the time it was collected


# ---- M55 second round (12-01 evening) ----


def test_an_empty_plan_the_reconciliation_calls_complete_does_not_make_the_column_still_filling():
    """优先审评: one plan holds 1,938, its twin holds none and the site has none: the column is 已采齐."""
    catalog = data.load_catalog()
    column = {"id": "yx", "name": "优先审评", "plans": ["a", "a-ni"]}
    rows = build.plan_rows(snapshot(row("a", 1938), row("a-ni", 0)), None)
    got = build.fabric_column(column, rows, NOW, catalog["ui"])
    assert got["status"]["text"].startswith("采完")
    # a twin that is really short (nothing held, the site has more) still makes it 还在补
    rows = build.plan_rows(snapshot(row("a", 1938), row("a-ni", 0, verdict="short", gap=4)), None)
    assert build.fabric_column(column, rows, NOW, catalog["ui"])["status"]["text"].startswith("还在补")
    # nothing held at all stays 还没开始采 (a count of 0 is never shown)
    rows = build.plan_rows(snapshot(row("a", 0), row("a-ni", 0)), None)
    assert build.fabric_column(column, rows, NOW, catalog["ui"])["status"]["text"] == "还没开始采"


def test_every_column_says_what_the_reconciliation_says():
    """Over every plan the list knows: a column with data and only verdict ok plans says 已采齐, one with a
    short plan says 还在补, whatever the gap is."""
    catalog = data.load_catalog()
    for kind, expect in (("ok", "采完"), ("short", "还在补")):
        for category in catalog["categories"]:
            for column in build.fabric_columns(category):
                plans = column.get("plans") or []
                if not plans or column.get("fixed_status"):
                    continue
                rows = build.plan_rows(
                    snapshot(
                        row(plans[0], 10, verdict=kind, gap=0),
                        *[row(p, 0, verdict="ok") for p in plans[1:]],
                    ),
                    None,
                )
                text = build.fabric_column(column, rows, NOW, catalog["ui"])["status"]["text"]
                assert text.startswith(expect), (column["id"], kind, text)


def test_the_plan_being_written_is_recognised_from_the_light_layer_alone():
    rows = build.plan_rows(
        snapshot(row("p1", 5), row("p2", 5)),
        {
            "asked_at": "2026-12-01T03:59:30+00:00",
            "sources": {"s": {"added": {}, "collecting_plan": "p2", "newest_at": None}},
        },
    )
    assert rows["p2"]["collecting"] is True and rows["p1"]["collecting"] is False


def test_a_record_without_an_address_of_its_own_gets_the_official_page_and_says_so():
    page = trial_table(fake_rows(1))
    assert page["rows"][0]["url_is_page"] is False
    reader = fake_rows(2)
    no_url = lambda plans, paths, cur: {  # noqa: E731
        "rows": [dict(r, url=None) for r in reader(plans, paths, cur)["rows"]],
        "cursor": None,
    }
    catalog, fields = data.load_catalog(), data.load_fields()
    category, column = table.find(catalog, "fda", "crl")
    got = table.fabric_table(
        category,
        column,
        table.column_fields(category, column, fields),
        None,
        0,
        snapshot(row("fda-crl", 466)),
        None,
        catalog,
        read=no_url,
    )
    assert all(r["url"] == column["official_url"] and r["url_is_page"] for r in got["rows"])
    assert catalog["ui"]["table_no_item_url"] == "这类资料没有单篇网址，这是官方来源页"


def test_application_numbers_are_written_as_words_and_a_missing_letter_type_says_so():
    catalog, fields = data.load_catalog(), data.load_fields()
    cat = table.find(catalog, "fda", "crl")
    by_name = {f["name"]: f for f in table.column_fields(*cat, fields)}
    numbers = by_name["申请号"]
    one = table.fabric_cells(numbers, {"facts.application_numbers": cell('["NDA 021164"]')}, catalog)
    two = table.fabric_cells(
        numbers, {"facts.application_numbers": cell('["NDA 021164", "BLA 125842"]')}, catalog
    )
    assert one["text"] == "NDA 021164" and two["text"] == "NDA 021164、BLA 125842"
    cut = table.fabric_cells(numbers, {"facts.application_numbers": cell('["NDA 02116')}, catalog)
    assert cut["text"] == '["NDA 02116'  # a cut-short value is shown as it is
    kind = by_name["信函类型"]
    assert table.fabric_cells(kind, {}, catalog)["text"] == "官方没标类型"
    assert (
        table.fabric_cells(kind, {"facts.letter_type": cell("REFUSAL TO FILE")}, catalog)["text"]
        == "拒绝受理函"
    )
    for word in ("COMPLETE RESPONSE", "TENTATIVE APPROVAL", "PROVISIONAL DETERMINATION"):
        assert catalog["vocab"]["letter_type"][word]


def test_the_trial_column_dates_its_samples_like_its_window_and_names_the_date():
    catalog = data.load_catalog()
    category = next(c for c in catalog["categories"] if c["id"] == "trials")
    assert build.date_plans(category) == ["ct-drug-trials"]
    sample = {
        "watch_id": "ct-drug-trials",
        "version_id": "v1",
        "title": "试验甲",
        "dated": "2014-12-17",
        "url": "https://clinicaltrials.gov/study/NCT1",
        "body_head": "",
        "attachments": [],
        "received_at": "2026-12-01T03:00:00+00:00",
        "rank": 1,
    }
    live = {
        "asked_at": "2026-12-01T03:59:30+00:00",
        "sources": {"s": {"added": {}, "samples": [sample], "collecting_plan": None}},
    }
    page = build.category_page(
        "trials", snapshot(row("ct-drug-trials", 5)), live, None, NOW, dates={"v1": "2020-11-02"}
    )
    first = page["samples"][0]
    assert first["dated"] == "2020-11-02" and first["date_label"] == "最近更新日期"
    assert first["url_is_page"] is False
    # no dates readable: the sample keeps the date it came with
    page = build.category_page("trials", snapshot(row("ct-drug-trials", 5)), live, None, NOW)
    assert page["samples"][0]["dated"] == "2014-12-17"
    ct = table.find(catalog, "trials", "ct")[1]
    assert ct["date_label"] == "最近更新日期"


def test_a_latest_only_column_says_only_the_newest_segment_once_read():
    """12-01 17:00: PubMed-like entries (no site total, the read stops at the segment limit): read once is
    只采最近一段, not 已采齐 and not 还在补, even when one of its plans is not read yet; unread stays 还没开始采."""
    catalog = data.load_catalog()
    column = {"id": "z", "name": "z", "plans": ["a", "b"], "fixed_status": "只看最新"}
    rows = build.plan_rows(snapshot(row("a", 5), row("b", 0, verdict="short", gap=3)), None)
    assert build.fabric_column(column, rows, NOW, catalog["ui"])["status"]["text"].startswith("只采最近一段")
    rows = build.plan_rows(snapshot(row("a", 0), row("b", 0)), None)
    assert build.fabric_column(column, rows, NOW, catalog["ui"])["status"]["text"] == "还没开始采"


def test_a_category_of_only_latest_segment_entries_is_not_held_back_by_one_not_started():
    """12-01 evening: read once and nobody reading: 只采最近一段 although one entry is not started; nothing read:
    还没开始采; any other mix of a category stays 还在补."""
    catalog = data.load_catalog()
    cols = [
        {"id": "a", "name": "a", "plans": ["pa"], "fixed_status": "只看最新"},
        {"id": "b", "name": "b", "plans": ["pb"], "fixed_status": "只看最新"},
    ]
    category = {"id": "x", "name": "x", "what": "w", "columns": cols, "span_text": "只留最近的"}

    def text(*rows, cat=category):
        r = build.plan_rows(snapshot(*rows), None)
        columns = build.category_columns(cat, r, {}, NOW, catalog["ui"])
        return build.category_summary(cat, columns, {}, NOW)["status"]["text"]

    assert text(row("pa", 5), row("pb", 0)) == "只采最近一段"
    # the span is the list's words, not "2026 年至今" worked out from the dates
    r = build.plan_rows(snapshot(row("pa", 5, earliest_date="2026-11-20", latest_date="2026-12-01")), None)
    columns = build.category_columns(category, r, {}, NOW, catalog["ui"])
    assert build.category_summary(category, columns, {}, NOW)["span"] == "只留最近的"
    assert text(row("pa", 0), row("pb", 0)) == "还没开始采"
    other = {**category, "columns": [cols[0], {"id": "c", "name": "c", "plans": ["pc"]}]}
    assert text(row("pa", 5), row("pc", 0), cat=other) == "还在补"


def test_a_plan_being_written_makes_its_column_and_its_category_collecting_before_any_other_state():
    """12-01 evening: Fabric names a collecting plan: the column and the category card say 正在采 (kind live),
    whatever the plan would otherwise be (still short, complete, ...); with no plan in collecting_plan they do not."""
    catalog = data.load_catalog()
    cat = {
        "id": "x",
        "name": "x",
        "what": "w",
        "columns": [
            {"id": "a", "name": "a", "plans": ["pa"]},
            {"id": "b", "name": "b", "plans": ["pb"]},
        ],
    }

    def view(live):
        rows = build.plan_rows(snapshot(row("pa", 5), row("pb", 7, verdict="short", gap=3)), live)
        columns = build.category_columns(cat, rows, {}, NOW, catalog["ui"])
        return columns, build.category_summary(cat, columns, {}, NOW)

    columns, card = view(live_for("pb", 1))
    assert card["status"] == {"kind": "live", "text": "在跑"} and card["collecting"] is True
    assert [c["status"]["text"].split("，")[0] for c in columns[:2]] == ["采完", "在跑"] and columns[1]["collecting"] is True
    columns, card = view(live_for("pa", 1))  # the plan that is complete, read again: the daily update (12-02 ruling)
    assert columns[0]["status"]["text"].startswith("采完，每天更新，最后读取") and columns[0]["collecting"] is True
    assert card["status"]["text"] == "还在补" and card["collecting"] is True
    columns, card = view(None)
    assert card["status"]["text"] == "还在补" and columns[1]["status"]["text"].startswith("还在补")


def test_an_added_count_from_before_this_snapshot_is_not_added_again():
    """12-01 17:06: the snapshot was rerun; a count of arrivals made from the old snapshot's start (older than
    the new snapshot) already sits inside the new stored and must not be added; one made after it is."""
    snap = snapshot(row("p", 100))
    older = live_for("p", 40, added_as_of="2026-11-30T20:59:00+00:00")  # before SNAP_AT (21:00)
    got = build.plan_rows(snap, older)["p"]
    assert got["stored"] == 100 and got["stale"] is True and got["as_of"] == SNAP_AT
    newer = live_for("p", 40, added_as_of="2026-11-30T21:00:30+00:00")
    got = build.plan_rows(snap, newer)["p"]
    assert got["stored"] == 140 and got["as_of"] == "2026-11-30T21:00:30+00:00"


def test_category_says_complete_when_entries_are_complete_or_latest_only_and_made_says_ongoing():
    """12-01 evening: complete + latest-only entries (nobody reading): 已采齐; a not-started one or a short one
    keeps 还在补; the made-by-us category says 持续整理中."""
    catalog = data.load_catalog()

    def card(columns_spec, *rows, cat_extra=None):
        cat = {"id": "x", "name": "x", "what": "w", "columns": columns_spec, **(cat_extra or {})}
        r = build.plan_rows(snapshot(*rows), None)
        cols = build.category_columns(cat, r, {}, NOW, catalog["ui"])
        return build.category_summary(cat, cols, {}, NOW)["status"]["text"]

    done = {"id": "a", "name": "a", "plans": ["pa"]}
    latest = {"id": "b", "name": "b", "plans": ["pb"], "fixed_status": "只看最新"}
    other = {"id": "c", "name": "c", "plans": ["pc"]}
    assert card([done, latest], row("pa", 5), row("pb", 5)) == "已采齐"
    assert card([done, latest, other], row("pa", 5), row("pb", 5), row("pc", 0)) == "还在补"
    assert card([done, latest], row("pa", 5, verdict="short", gap=2), row("pb", 5)) == "还在补"
    assert card([done, latest], row("pa", 5), row("pb", 0)) == "还在补"
    real = next(c for c in catalog["categories"] if c["id"] == "made")
    assert card(real["columns"]) == "持续整理中"


def test_the_made_by_us_columns_say_ongoing_when_they_hold_a_number_and_not_started_when_not():
    """12-01 evening: no site total to reconcile against, so 还在补 does not apply to these rows."""
    catalog = data.load_catalog()
    real = next(c for c in catalog["categories"] if c["id"] == "made")
    numbers = {"org": 227, "drug": 5846, "trial": 474, "condition": 370}
    columns = build.category_columns(real, {}, numbers, NOW, catalog["ui"])
    assert columns and all(c["status"]["text"] == "持续整理中" for c in columns if c["stored"])
    assert any(c["stored"] for c in columns)
    empty = build.category_columns(real, {}, {}, NOW, catalog["ui"])
    assert all(c["status"]["text"] == "还没开始采" for c in empty)


def test_the_overview_cards_say_whether_the_category_holds_anything():
    """12-01 evening: the 业务全景 first screen lists the categories that hold something and those that do not."""
    got = build.overview(snapshot(row("ct-drug-trials", 5)), None, None, NOW)["categories"]
    held = {c["id"]: c["has_data"] for c in got}
    assert held["trials"] is True and held["cde"] is False


CONTACT_BODY = (
    "# 某某试验题目\n\n## 基本信息\n\n**登记号**: CTR20260001\n**试验状态**: 进行中\n"
    "**申请人联系人**: 张三丰\n**首次公示信息日期**: 2026-07-07\n**申请人名称**: 某某医药有限公司\n"
)


def test_contact_details_are_taken_out_of_shown_text_and_the_rest_is_kept():
    from bioradar.inventory.privacy import strip_contacts

    out = strip_contacts(CONTACT_BODY)
    assert "张三丰" not in out and "联系人" not in out
    assert "**登记号**: CTR20260001" in out and "**申请人名称**: 某某医药有限公司" in out
    assert "**试验状态**: 进行中\n**首次公示信息日期**" in out  # only the contact line left
    note = "您的反馈意见请发到以下联系人的邮箱：\n联系人：李四\n联系方式：lisi@example.org\n附件 1 ："
    assert strip_contacts(note) == "附件 1 ："
    assert "@" not in strip_contacts("如有意见，请反馈至联系人电子邮箱：a.b@example.org。谢谢")
    assert strip_contacts("咨询电话：010-12345678 或 13812345678 。") == ""
    assert strip_contacts("办理请拨 13812345678。") == "办理请拨 。"
    assert strip_contacts("**联系人座机**:\n**申请人名称**: 某") == "**申请人名称**: 某"
    english = "Contact: Jane Doe\nPhone: +86 13812345678\nE-mail: j@x.com\nTitle ok"
    assert strip_contacts(english) == "Title ok"
    plain = "电话会议纪要：药品审评的原则。联系药监部门办理。"
    assert strip_contacts(plain) == plain and strip_contacts("") == "" and strip_contacts(None) == ""


def test_samples_cells_and_values_of_the_page_show_no_contact_details(monkeypatch):
    snap = snapshot(
        row("cde-ctr", 10),
        samples=[
            {
                "watch_id": "cde-ctr",
                "rank": 1,
                "version_id": "c" * 64,
                "title": "登记平台的",
                "dated": "2026-11-01",
                "url": "u",
                "body_head": CONTACT_BODY,
                "attachments": [],
            }
        ],
    )
    page = build.category_page("trials", snap, None, None, NOW)
    assert page["samples"] and all("张三丰" not in s["body"] for s in page["samples"])
    assert "登记号" in page["samples"][0]["body"]
    cde = table.find(data.load_catalog(), "cde", "accept")
    field = next(f for f in table.column_fields(*cde, data.load_fields()) if f["name"] == "企业")
    cell = {"text": "某某制药，联系电话：13812345678", "long": False}
    shown = table.fabric_cells(field, {"facts.structured.fields.企业名称": cell}, data.load_catalog())
    assert "1381" not in shown["text"]
    monkeypatch.setattr(source, "read_value", lambda v, k: "全文\n联系人：王五\n结尾")
    c = client(monkeypatch)
    got = c.get("/api/inventory/trials/ct/value", params={"version": "v", "key": "facts.official_title"})
    assert got.status_code == 200 and "王五" not in got.json()["text"] and "结尾" in got.json()["text"]


def test_the_overview_says_in_one_plain_sentence_how_many_categories_are_complete_collecting_or_latest_only():
    """12-01 night ruling 23: "8 类里 X 类已采齐，Y 类正在采，Z 类只采最近一段", counted from the cards now."""
    empty = build.overview(None, None, None, NOW)["plain"]
    assert empty == "8 类里 0 类已采齐，0 类正在采，0 类只采最近一段，7 类还没开始采，1 类是我们自己整理的"
    rows = [
        row("ct-drug-trials", 5, verdict="short", gap=3),  # being written: 正在采
        row("fda-crl", 4),
        row("fda-enforcement", 4),
        row("fda-press", 4),
        row("fda-drug-safety", 4),
        *[row(p, 4) for p in NEW_FDA],
        row("ema-news", 4),  # the whole category complete: 已采齐
        row("pubmed-drug-trials", 4),  # a category of only latest-segment entries: 只采最近一段
        row("cde-ctr", 4, verdict="short", gap=2),  # the trial category is being written, so it counts as 正在采
    ]
    got = build.overview(snapshot(*rows), live_for("ct-drug-trials", 1), None, NOW)
    assert got["plain"].startswith("8 类里 1 类已采齐，1 类正在采，1 类只采最近一段")
    assert "，4 类还没开始采" in got["plain"] and got["plain"].endswith("，1 类是我们自己整理的")
    # the numbers add up to the categories shown
    nums = [int(n) for n in re.findall(r"(\d+) 类", got["plain"])]
    assert nums[0] == len(got["categories"]) and sum(nums[1:]) == nums[0]
    # nothing in it is a record count with a zero, and the public view keeps the sentence but not the helper key
    assert "_kind" not in str(build.public(got))


def test_a_contact_label_left_alone_at_the_cut_of_the_opening_text_is_taken_out_too():
    """The sample's opening text is cut at 500 characters before the page sees it: a cut right after the label
    ("申请人联系人姓名", no value) must not leave the bare label."""
    from bioradar.inventory.privacy import strip_contacts

    kept = "**试验状态**: 进行中\n**申请人名称**: 某某医药有限公司"
    for tail in ("\n**申请人联系人姓名", "\n**申请人联系人姓名**", "\n**申请人联系人姓名**:", "\n申请人联系人姓名：", "\n## 申请人联系人"):
        assert strip_contacts(kept + tail).rstrip() == kept, tail
    # a label in the middle of a record, a sentence that merely ends in such a word, and a plain end are left alone
    assert strip_contacts("请咨询：电话会议纪要。") == "请咨询：电话会议纪要。"
    assert strip_contacts(kept) == kept
    assert strip_contacts("一项研究，详见联系人") == "一项研究，详见联系人"


def test_the_four_new_columns_have_content_columns_and_no_category_says_it_has_not_started():
    catalog, fields = data.load_catalog(), data.load_fields()
    for category_id, column_id in (("trials", "ctr"), ("cde", "hymlj"), ("nmpa", "ggtg"), ("filings", "hkex")):
        category, column = table.find(catalog, category_id, column_id)
        assert table.column_fields(category, column, fields), (category_id, column_id)
    # every other column that holds data in the lists has one as well (the two not yet read have none)
    for category_id, given in fields["categories"].items():
        for field in given["fields"]:
            assert all(k.startswith("facts.") for k in field.get("keys", []))
        assert "还没开始采" not in given.get("note", "") or category_id == "made"
    assert data.check_fields(catalog, fields) == []
    # the table window turns a Hong Kong announcement into its content cells
    category, column = table.find(catalog, "filings", "hkex")
    cells = {
        "facts.extra.stock_code": {"text": "01672", "long": False},
        "facts.structured.title": {"text": "翌日披露報表", "long": False},
    }
    shown = {f["name"]: table.fabric_cells(f, cells, catalog)["text"] for f in table.column_fields(category, column, fields)}
    assert shown["股份代号"] == "01672" and shown["公告标题"] == "翌日披露報表" and shown["发布日期"] == ""


def test_a_plan_off_the_daily_timer_that_holds_data_is_paused_unless_it_is_being_written_now():
    """港股年报、中期报告: the reconciliation keeps state "running" from a run that was cut off; the page says
    what is true now: not on the timer, no new read for hours -> 卡住 (12-02: never 已暂停 and never 在跑), being written -> 正在采."""
    ui = data.load_catalog()["ui"]
    column = {"id": "hkex_reports", "name": "港股年报、中期报告", "plans": ["hkex-reports"]}
    held = row(
        "hkex-reports", 25, verdict="unknown", scheduled=False, state="running", gap=None, bottom_reached_at=None
    )
    got = build.fabric_column(column, build.plan_rows(snapshot(held), None), NOW, ui)
    assert got["status"]["text"].startswith("卡住，最后读取") and got["collecting"] is False
    writing = build.plan_rows(snapshot(held), live_for("hkex-reports", 3))
    assert build.fabric_column(column, writing, NOW, ui)["status"]["text"].startswith("在跑，最后读取")


def test_the_trial_table_of_made_by_us_shows_drugs_and_conditions_in_words_and_no_internal_codes():
    """12-02 check: 试验用药 and 适应症 showed raw JSON (object ids, flags, aliases); the date columns have no source."""
    catalog = data.load_catalog()
    _, column = table.find(catalog, "made", "trials")
    drug = {"name": "Doxycycline", "object_id": "drug:dev_code:x", "possible_aliases": ["DOX-1"]}
    got = {
        "rows": [
            {
                "id_scheme": "nct",
                "id_value": "NCT1",
                "name": "",
                "claims": {
                    "trial.test_drugs": {"drugs": [drug, {"name": "B药", "object_id": "drug:name:b"}], "arm_unknown": True},
                    "trial.conditions": [
                        {"term": "Stroke", "object_id": "condition:mesh:D1"},
                        {"term": "Sunburn", "object_id": "condition:mesh:D2"},
                    ],
                },
            },
            {"id_scheme": "nct", "id_value": "NCT2", "name": "", "claims": {"trial.test_drugs": {"drugs": [], "arm_unknown": True}}},
        ],
        "cursor": None,
    }
    page = table.atlas_table(column, None, 0, {"kinds": {"trial": 2}}, catalog, data.load_fields(), read=lambda *a: got)
    names = [h["name"] for h in page["headers"]]
    first, second = ({n: c["text"] for n, c in zip(names, r["cells"])} for r in page["rows"])
    assert first["试验用药"] == "Doxycycline、B药" and first["适应症"] == "Stroke、Sunburn"
    assert second["试验用药"] == "未识别" and second["适应症"] == ""
    shown = str([c["text"] for r in page["rows"] for c in r["cells"]])
    for code in ("object_id", "arm_unknown", "possible_aliases", "dev_code", "drug:", "condition:", "{"):
        assert code not in shown, code
    assert page["dates"] is False  # the page leaves the stored-at and official-date columns out for these
    assert trial_table(fake_rows(1))["dates"] is True


def test_an_empty_stretch_of_a_shared_source_is_read_on_instead_of_saying_there_is_nothing():
    """默示许可 shares its source with 受理品种: the first stretch can hold none of its records."""
    calls = []

    def read(plans, paths, cursor):
        calls.append(cursor)
        if len(calls) < 3:
            return {"rows": [], "cursor": f"c{len(calls)}"}
        return fake_rows(2, "c9")(plans, paths, cursor)

    page = trial_table(read)
    assert len(page["rows"]) == 2 and calls == [None, "c1", "c2"] and page["cursor"] == "c9"
    # a column that stays empty for every stretch asks for the next page instead of claiming nothing
    page = trial_table(lambda p, k, c: {"rows": [], "cursor": "more"})
    assert page["rows"] == [] and page["has_more"] and page["no_rows"] == data.load_catalog()["ui"]["empty_more"]
    assert trial_table(lambda p, k, c: {"rows": [], "cursor": None})["no_rows"] == data.load_catalog()["ui"]["empty"]


def test_a_complete_column_read_again_every_day_stays_complete_and_only_a_first_read_says_collecting():
    """12-02 ruling: 正在采 only while a first full read or back-fill has not reached the bottom; the daily update of
    a column that is level with the site keeps 已采齐 (and says 每天更新), so the top sentence does not flip."""
    ui = data.load_catalog()["ui"]
    column = {"id": "c", "name": "c", "plans": ["p"]}

    def state(**more):
        rows = build.plan_rows(snapshot(row("p", 9, **more)), live_for("p", 2))
        return build.fabric_column(column, rows, NOW, ui)["status"]

    assert state()["kind"] == "ok" and state()["text"].startswith("采完，每天更新，最后读取")
    assert state(bottom_reached_at=None, verdict="short", gap=4)["kind"] == "live"  # first read, not at the bottom yet
    assert state(verdict="short", gap=4)["kind"] == "live"  # at the bottom once but still behind the site
    assert state(verdict="unknown", gap=None)["kind"] != "live"  # read to the bottom, the site gives no total: not "collecting"
    # the overview: a category complete and being updated is counted as complete, not collecting
    rows = [row(p, 4) for p in ("fda-crl", "fda-enforcement", "fda-press", "fda-drug-safety", "ema-news", *NEW_FDA)]
    got = build.overview(snapshot(*rows), live_for("fda-crl", 1), None, NOW)
    fda = next(c for c in got["categories"] if c["id"] == "fda")
    assert fda["status"]["text"] == "已采齐，每天更新" and got["plain"].startswith("8 类里 1 类已采齐，0 类正在采")


def test_a_column_of_overlapping_topic_searches_counts_the_shared_source_once():
    """六个专题检索: Fabric gives each of the six plan rows the whole source's count (they overlap), so the column is
    that count and not six times it."""
    catalog = data.load_catalog()
    _, column = table.find(catalog, "papers", "epmc")
    plans = column["plans"]
    snap = snapshot(*[row(p, 10150, verdict="unknown", gap=None) for p in plans])
    rows = build.plan_rows(snap, None)
    got = build.fabric_column(column, rows, NOW, catalog["ui"])
    assert got["stored"] == 10150 and got["count"] == "10,150 篇"
    assert table.totals(column, snap, None) == 10150

# ---- 12-02: fabric unreadable: no cached empty snapshot, no row of zeros ----


def test_an_unreadable_fabric_is_not_cached_as_an_empty_snapshot_and_the_page_says_so(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(source.Fabric, "inventory", broken)
    assert source.read_snapshot() is None
    assert source.snapshot().get("unreadable") is True and "snapshot" not in source.CACHE
    monkeypatch.setattr(source, "live", lambda: None)
    monkeypatch.setattr(source, "counts", lambda: None)
    c = TestClient(app)
    assert c.post("/api/session", json={"credential": settings().dev_credential}).status_code == 200
    for path in ("/api/inventory", "/api/inventory/trials"):
        got = c.get(path)
        assert got.status_code == 503 and got.json()["detail"] == "暂时读不到，稍后刷新"


def test_an_empty_answer_is_not_kept_and_the_last_good_snapshot_is_served_when_the_next_read_fails():
    good = snapshot(row("ct-drug-trials", 5))
    answers = iter([dict(snapshot()), good, None])
    assert source.cached("snapshot", lambda: next(answers), None)["watches"] == []
    assert "snapshot" not in source.CACHE  # an empty answer is not cached
    assert source.cached("snapshot", lambda: next(answers), None) is good
    source.CACHE["snapshot"] = (good, 0.0)  # expired; the read now fails
    assert source.cached("snapshot", lambda: next(answers), None) is good


NEW_FDA = ("fda-drugsfda", "fda-drugsfda-files", "fda-orangebook", "fda-orangebook-files", "ema-medicines")  # 12-02: hung under 美欧监管


def test_stuck_entry_says_stuck_with_its_last_read_and_never_running():
    """12-02: an unfinished entry Fabric calls running, with no new read for 6 hours, is 卡住 + the last read; one read
    a moment ago, or a complete one, is not."""
    now = datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc)
    snap = {
        "snapshot_at": "2026-12-01T22:10:00+00:00",
        "samples": [],
        "watches": [
            {"watch_id": p, "tier": "may", "scheduled": False, "state": "running", "verdict": "unknown", "stored": 25,
             "site_total": None, "gap": None, "earliest_date": None, "latest_date": None, "last_success_at": None,
             "bottom_reached_at": None, "snapshot_at": "2026-12-01T22:10:00+00:00"}
            for p in ("hkex-reports", "cninfo")
        ],
    }
    live = {"asked_at": "2026-12-02T01:00:00+00:00", "sources": {
        "hkex_reports": {"added": {"hkex-reports": 0}, "added_as_of": "2026-12-02T01:00:00+00:00",
                         "newest_at": "2026-12-01T08:05:00+00:00", "collecting_plan": None, "samples": []},
        "cninfo": {"added": {"cninfo": 0}, "added_as_of": "2026-12-02T01:00:00+00:00",
                   "newest_at": "2026-12-02T00:00:00+00:00", "collecting_plan": None, "samples": []}}}
    page = build.category_page("filings", snap, live, None, now)
    cols = {c["id"]: c for c in page["columns"]}
    assert cols["hkex_reports"]["status"] == {"kind": "stuck", "text": "卡住，最后读取 12-01 16:05"}
    assert cols["ashare"]["status"]["kind"] != "stuck" and "卡住" not in cols["ashare"]["status"]["text"]
    assert page["stuck"] == 1 and page["unqueued"] == 0
    live["plan_runs"] = {"hkex-reports": {"active_run": False, "in_schedule": None}}  # no active run, list unknown
    page = build.category_page("filings", snap, live, None, now)
    assert {c["id"]: c for c in page["columns"]}["hkex_reports"]["status"] == {"kind": "unqueued", "text": "没排上，最后读取 12-01 16:05"}
    assert page["unqueued"] == 1 and page["stuck"] == 0
    live["plan_runs"]["hkex-reports"]["in_schedule"] = True  # in the list and between runs: the usual words
    assert {c["id"]: c for c in build.category_page("filings", snap, live, None, now)["columns"]}["hkex_reports"]["status"]["kind"] not in ("stuck", "unqueued")
    live["plan_runs"] = None
    snap["watches"][0]["verdict"] = "ok"  # complete: nothing to be stuck on
    cols = {c["id"]: c for c in build.category_page("filings", snap, live, None, now)["columns"]}
    assert cols["hkex_reports"]["status"]["kind"] != "stuck"


def test_every_category_ends_with_an_unfiled_row_that_makes_the_total_equal_the_source_totals():
    """12-02: originals that hang on no entry (a source with several plans holds more than its plans add up to) are a row of
    their own, so the category total and the page total are what the database holds."""
    plans = ("nmpa-fgwj", "nmpa-zhcjd")
    snap = snapshot(row("nmpa-fgwj", 341), row("nmpa-zhcjd", 161))
    live = {"asked_at": "2026-12-02T01:00:00+00:00", "sources": {"nmpa": {
        "added": {p: 0 for p in plans}, "added_as_of": "2026-12-02T01:00:00+00:00", "total": 504,
        "newest_at": None, "collecting_plan": None, "samples": []}}}
    page = build.category_page("nmpa", snap, live, None, NOW)
    last = page["columns"][-1]
    assert last["name"] == "未归栏" and last["count"] == "2 条" and last["status"]["text"] == "待归栏"
    assert page["columns"][0]["name"] != "未归栏" and all(c["name"] != "未归栏" for c in page["columns"][:-1])
    got = build.numbers(snap, live, None, NOW)
    assert got["originals_by_category"]["nmpa"] == 341 + 161 + 2 == 504 and got["originals_by_column"]["nmpa/_unfiled"] == 2
    none = build.category_page("trials", snapshot(row("ct-drug-trials", 5)), live, None, NOW)["columns"][-1]
    assert none["name"] == "未归栏" and none["count"] == "没有"
    unknown = build.category_page("nmpa", snap, {**live, "sources": {"nmpa": {**live["sources"]["nmpa"], "total": None}}}, None, NOW)
    assert unknown["columns"][-1]["count"] == "还没统计"  # not readable: said so, nothing made up


def test_a_stopped_read_that_holds_the_whole_file_says_so_in_the_columns_own_words():
    snap = snapshot(*[row(p, 9, scheduled=False, verdict="unknown", state=None, gap=None, bottom_reached_at=None) for p in NEW_FDA])
    cols = {c["id"]: c for c in build.category_page("fda", snap, None, None, NOW)["columns"]}
    assert cols["drugsfda_files"]["status"]["text"] == "整份已取"
    assert cols["orangebook_files"]["status"]["kind"] == "ok"


def test_a_source_that_belongs_whole_to_its_plan_counts_what_the_database_holds_now():
    """12-02: batches in flight when the nightly count was taken are not lost: the count is the source's current total."""
    snap = snapshot(row("pubmed-drug-trials", 708, verdict="unknown", gap=None))
    live = {"asked_at": "2026-12-02T01:00:00+00:00", "sources": {"pubmed": {
        "added": {"pubmed-drug-trials": 10}, "added_as_of": "2026-12-02T01:00:00+00:00", "total": 8126, "whole": True,
        "newest_at": None, "collecting_plan": None, "samples": []}}}
    assert build.plan_rows(snap, live)["pubmed-drug-trials"]["stored"] == 8126
    assert build.numbers(snap, live, None, NOW)["originals_by_column"]["papers/pubmed"] == 8126
    live["sources"]["pubmed"]["total"] = None  # not readable: the nightly count plus what arrived
    assert build.plan_rows(snap, live)["pubmed-drug-trials"]["stored"] == 718


def test_the_ticker_takes_turns_across_categories_and_papers_only_count_after_the_cut():
    def sample(plan, title, at):
        return {"watch_id": plan, "version_id": title.ljust(64, "x"), "title": title, "dated": "2026-12-01", "url": "u",
                "body_head": "", "attachments": [], "received_at": at}

    plans = {"ct-drug-trials": "trials", "cde-xxgk-2": "cde", "nmpa-ggtg": "nmpa", "pubmed-drug-trials": "papers"}
    papers = [sample("pubmed-drug-trials", f"文献{i}", f"2026-12-04T0{i}:00:00+00:00") for i in range(3)]
    old_papers = [sample("pubmed-drug-trials", "旧文献", "2026-12-02T02:00:00+00:00")]
    live = {"asked_at": "2026-12-04T09:00:00+00:00", "sources": {}}
    for k, (plan, items) in enumerate([
            ("ct-drug-trials", [sample("ct-drug-trials", "试验甲", "2026-12-04T01:00:00+00:00")]),
            ("cde-xxgk-2", [sample("cde-xxgk-2", "审评甲", "2026-12-03T01:00:00+00:00")]),
            ("nmpa-ggtg", [sample("nmpa-ggtg", "公告甲", "2026-12-02T05:00:00+00:00")]),
            ("pubmed-drug-trials", papers + old_papers)]):
        live["sources"][f"s{k}"] = {"added": {plan: 1}, "added_as_of": None, "newest_at": None, "newest_as_of": None,
                                    "collecting_plan": None, "samples": items, "samples_as_of": None}
    snap = snapshot(*[row(p, 10) for p in plans])
    now = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
    titles = [t["title"] for t in build.overview(snap, live, None, now)["ticker"]]
    # one of each category first (trials, review, notices, papers), then the papers' further new ones; the old paper is never shown
    assert titles[:4] == ["试验甲", "审评甲", "公告甲", "文献2"] and "旧文献" not in titles
    assert set(titles[4:]) == {"文献1", "文献0"}
    papers_only = build.overview(snap, {"asked_at": live["asked_at"], "sources": {"s": live["sources"]["s3"]}}, None, now)
    assert [t["title"] for t in papers_only["ticker"]] == ["文献2", "文献1", "文献0"]
    before_cut = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)
    old_only = {"asked_at": live["asked_at"], "sources": {"s": {**live["sources"]["s3"], "samples": old_papers}}}
    assert build.overview(snap, old_only, None, before_cut)["ticker"] == []


def test_the_drug_line_says_linked_drugs_and_how_far_checked_and_never_counts_the_names_as_drugs():
    """12-02 ruling: 认上的药 = linked + 规则并, the checking state beside it, the unchecked names rounded; names_unsure not shown."""
    counts = {"kinds": {"drug": 95974}, "drugs_detail": {"merged": 40},
              "drug_linking": {"linked": 4566, "linked_ai_pass_pending_teacher": 4566, "linked_teacher_passed": 0,
                               "names_unchecked": 59235, "names_unsure": 8581}}
    text = build.atlas_numbers(counts)["drug_text"]
    assert text == "认上的药 4,606 个（其中 4,566 个 AI 抽检通过、待老师复看，40 个规则并），另有药名约 5.9 万个还没核"
    assert "8,581" not in text and "95,974" not in text
    plain = build.drug_phrases({"drug_linking": counts["drug_linking"]})["drug_text"]
    assert plain == "认上的药 4,566 个（AI 抽检通过、待老师复看），另有药名约 5.9 万个还没核"
    both = build.drug_phrases({"drug_linking": {**counts["drug_linking"], "linked_ai_pass_pending_teacher": 4000, "linked_teacher_passed": 566}})
    assert "566 个老师复看通过" in both["drug_text"]
    assert build.drug_phrases({"kinds": {"drug": 95974}}) == {}  # not given: nothing made up
    assert "95,974" not in build.numbers(None, None, counts, NOW)["drug_text"]


def test_admin_notices_stay_out_of_the_ticker_but_stay_in_the_samples():
    """12-02: Fabric tags the review centre's hiring, Party and budget notices (admin_notice);
    they never roll in 刚刚入库."""

    def sample(title, at, admin=False):
        return {"watch_id": "cde-work", "version_id": title.ljust(64, "x"), "title": title,
                "dated": "2026-12-01", "url": "u", "body_head": "", "attachments": [],
                "received_at": at, "admin_notice": admin}

    items = [sample("药审中心2026年度聘用制人员公开招聘面试公告", "2026-12-01T03:58:00+00:00", True),
             sample("关于发布某指导原则的通告", "2026-12-01T03:57:00+00:00")]
    fresh = live_for("cde-work", 2, samples=items)
    snap = snapshot(row("cde-work", 10))
    assert [t["title"] for t in build.overview(snap, fresh, None, NOW)["ticker"]] == ["关于发布某指导原则的通告"]
    page = build.category_page("cde", snap, fresh, None, NOW)
    titles = {s["title"] for s in page["samples"]}
    assert titles >= {"药审中心2026年度聘用制人员公开招聘面试公告", "关于发布某指导原则的通告"}


def test_the_ledger_card_passes_fabrics_five_columns_through_the_contact_filter(monkeypatch):
    card = {"generated_at": "12-03 06:30", "red": ["正文清洗失败 190 份"],
            "columns": [{"title": "净主文档", "big": "60.5 万", "unit": "份",
                         "lines": ["总版本 736,880", "联系人：张三 电话 13800138000"]},
                        {"title": "运行中的长任务", "big": "4/5", "unit": "在跑", "lines": [],
                         "red": ["巨潮：回填没在跑"]}]}
    got = build.ledger_card({"ok": True, "card": card})
    assert got["ok"] and [c["title"] for c in got["columns"]] == ["净主文档", "运行中的长任务"]
    assert "13800138000" not in str(got) and got["columns"][1]["red"] == ["巨潮：回填没在跑"]
    assert got["red"] == ["正文清洗失败 190 份"]
    assert build.ledger_card(None) == {"ok": False}
    assert build.ledger_card({"ok": True, "card": {}}) == {"ok": False}
    monkeypatch.setattr(source, "ledger", lambda: {"ok": True, "card": card})
    c = client(monkeypatch)
    answer = c.get("/api/inventory/ledger")
    assert answer.status_code == 200 and answer.json()["columns"][0]["big"] == "60.5 万"
    monkeypatch.setattr(source, "ledger", lambda: None)
    assert c.get("/api/inventory/ledger").json() == {"ok": False}
