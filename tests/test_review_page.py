"""Review page redesign, first step (the country judgment): the list card says nothing of the program's first guess, the evidence
panel and the first guess are separate calls, the first guess is given only after a choice, the new submit fields reach Atlas,
the progress numbers, and the public allow-list. Fake Atlas, SQLite; no network."""

import json
from pathlib import Path

from test_review import COUNTRY, atlas_filters, world  # noqa: F401  (fixtures)

ORG = "org:registry_name:alpha pharma"
OPS = Path(__file__).resolve().parents[1] / "ops" / "public9997"


def _country_pending():
    row = {"kind": "country", "object": {"id": ORG, "name": "Alpha Pharma"}, "other": None, "trials": 7, "ncts": ["NCT1"],
           "reason": "网上查的、待人核：中国（出处：https://www.sec.gov/Archives/x.htm）"}
    return {"counts": {"total": 1}, "rows": [row]}


def _rig(atlas, monkeypatch):
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: _country_pending()), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    monkeypatch.setattr(atlas, "panel", lambda kind, a, b=None: {"kind": kind, "object": {"id": a}, "sections": [{"key": "class", "empty": True}]}, raising=False)
    monkeypatch.setattr(atlas, "initial", lambda kind, a, b=None, answer=None: {"has_initial": True, "pick": "CN", "how": "上网查的，没人核过", "differs": answer == "US"}, raising=False)


def test_the_student_card_shows_no_first_guess_only_short_source_labels(world, monkeypatch):
    atlas, ids, people = world
    _rig(atlas, monkeypatch)
    row = people["甲同学"].get("/api/judgments/pending").json()["rows"][0]
    assert row["reason"] == "程序在网上查到出处，等你核" and row["sources"] == [{"host": "sec.gov", "url": "https://www.sec.gov/Archives/x.htm"}]
    assert "中国" not in json.dumps(row, ensure_ascii=False) and "source" not in row


def test_the_teacher_list_keeps_the_first_guess_reason(world, monkeypatch):
    atlas, ids, people = world
    _rig(atlas, monkeypatch)
    row = people["reviewer1"].get("/api/judgments/pending").json()["rows"][0]
    assert "中国" in row["reason"]


def test_panel_and_initial_are_for_the_one_handed_out_and_initial_waits_for_a_choice(world, monkeypatch):
    atlas, ids, people = world
    _rig(atlas, monkeypatch)
    a = people["甲同学"]
    q = {"kind": "country", "a": ORG}
    assert a.get("/api/judgments/panel", params=q).status_code == 403  # not handed out yet
    a.get("/api/judgments/pending")
    got = a.get("/api/judgments/panel", params=q).json()
    assert got["sections"][0]["key"] == "class" and "pick" not in json.dumps(got)
    assert a.get("/api/judgments/initial", params=q).status_code == 422  # a student asks before choosing: refused
    out = a.get("/api/judgments/initial", params={**q, "answer": "us"}).json()
    assert (out["pick"], out["differs"], out["shown"]) == ("CN", True, True)
    assert people["丙同学"].get("/api/judgments/panel", params=q).status_code == 403  # another student, not handed this one
    assert people["张老师"].get("/api/judgments/panel", params=q).status_code == 200  # a teacher may read any
    assert people["张老师"].get("/api/judgments/initial", params=q).status_code == 200


def test_new_submit_fields_reach_atlas_and_a_bare_choice_gets_a_placeholder_country(world):
    atlas, ids, people = world
    a = people["甲同学"]
    body = {**COUNTRY, "reason_code": "registered_cn", "source_opened": ["https://a.example/x"], "pick_shown": True, "disagree_note": "年报首页写在美国", "seconds": 40}
    assert a.post("/api/judgments/submit", json=body).status_code == 200
    gap = {"kind": "country", "payload": {"org_id": ORG}, "note": "缺年报首页", "choice": "insufficient", "pick_shown": True}
    assert a.post("/api/judgments/submit", json=gap).status_code == 200
    first, second = [c[1] for c in atlas.calls if c[0] == "create"]
    assert (first["source_opened"], first["pick_shown"], first["disagree_note"], first["reason_code"]) == (["https://a.example/x"], True, "年报首页写在美国", "registered_cn")
    assert (second["choice"], second["payload"]["country"], second["source_opened"]) == ("insufficient", "ZZ", [])
    rows = people["张老师"].get("/api/judgments/group/submissions").json()["rows"]
    by = {r["note"]: r for r in rows}
    assert by["缺年报首页"]["country"] is None and by["缺年报首页"]["verdict"] == "insufficient" and by["缺年报首页"]["differs"] is False
    assert by[COUNTRY["note"]]["differs"] is True  # marked for the teacher


def test_progress_counts_the_four_states_per_key(world, monkeypatch):
    atlas, ids, people = world
    _rig(atlas, monkeypatch)
    a = people["甲同学"]
    a.get("/api/judgments/pending")
    assert a.get("/api/judgments/progress").json()["todo"] == 1
    a.post("/api/judgments/submit", json={**COUNTRY, "payload": {"org_id": ORG, "country": "CN"}, "reason_code": "registered_cn"})
    got = a.get("/api/judgments/progress").json()
    assert (got["todo"], got["waiting"], got["approved"], got["rejected"], got["total"]) == (0, 1, 0, 0, 1)
    people["张老师"].post("/api/judgments/group/1/reject", json={"reason": "再核"})
    got = a.get("/api/judgments/progress").json()
    assert (got["waiting"], got["rejected"]) == (0, 1)
    assert people["张老师"].get("/api/judgments/progress").status_code == 403


def test_the_public_allow_list_has_the_three_new_routes_with_their_queries():
    allow = {e["path"]: e for e in json.loads((OPS / "allowlist.json").read_text(encoding="utf-8"))["allow"]}
    assert allow["/api/judgments/panel"]["query"] == ["kind", "a", "b"]
    assert allow["/api/judgments/initial"]["query"] == ["kind", "a", "b", "answer"]
    assert "/api/judgments/progress" in allow and "methods" not in allow["/api/judgments/progress"]


def test_teacher_only_sections_are_cut_for_a_student_and_same_drug_answers_pass_as_given(world, monkeypatch):
    atlas, ids, people = world
    _rig(atlas, monkeypatch)
    secs = [{"key": "spelling", "trials_n": 3}, {"key": "r7", "teacher_only": True, "reason": "复方或多个药写在一起"}]
    monkeypatch.setattr(atlas, "panel", lambda kind, a, b=None: {"kind": kind, "object": {"id": a}, "sections": secs}, raising=False)
    seen = []
    monkeypatch.setattr(atlas, "initial", lambda kind, a, b=None, answer=None: seen.append(answer) or {"has_initial": True, "pick": "same", "differs": answer != "same"}, raising=False)
    a = people["甲同学"]
    a.get("/api/judgments/pending")
    q = {"kind": "country", "a": ORG}
    assert [x["key"] for x in a.get("/api/judgments/panel", params=q).json()["sections"]] == ["spelling"]
    assert [x["key"] for x in people["张老师"].get("/api/judgments/panel", params=q).json()["sections"]] == ["spelling", "r7"]
    people["张老师"].get("/api/judgments/initial", params={"kind": "same_drug", "a": ORG, "b": "drug:x", "answer": "different"})
    a.get("/api/judgments/initial", params={**q, "answer": "us"})
    assert seen == ["different", "US"]


def test_a_student_drug_card_says_why_plainly_and_carries_no_internal_labels():
    from bioradar.judgments_api import _student_row

    row = {"kind": "drug_link", "tier": 0, "object": {"id": "drug:name:x 60 mg"}, "reason": "带剂量的写法，被当成复方撤过头了；不自动连，出候选",
           "tier_label": "撤过头的带剂量真药", "candidate_name": "X", "over_revoked": True, "subclass": None}
    out = _student_row(row)
    assert out["reason"] == "这个写法带了剂量，请判断它是哪个药"
    assert not {"tier_label", "candidate_name", "over_revoked", "subclass"} & set(out)
    pair = _student_row({"kind": "same_drug", "object": {"id": "a"}, "other": {"id": "b"}, "reason": "名单写 A（M20 12-01 记录）"})
    assert "M20" not in pair["reason"] and pair["reason"]


def test_a_teacher_gets_teacher_only_rows_of_any_tier_and_they_are_handed_to_that_teacher(monkeypatch):
    from types import SimpleNamespace

    from bioradar import judgments_api as J

    rows = [{"kind": "drug_link", "tier": t, "teacher_only": True, "object": {"id": f"drug:dev_code:t{t}", "name": f"T{t}"}, "other": None} for t in (2, 4)]
    claimed = []
    fake = SimpleNamespace(submissions=lambda **kw: [], claim=lambda *a: claimed.append(a) or {"keys": []},
                           drug_links=lambda ids: [{"object_id": i, "ok": True, "candidates": []} for i in ids])
    monkeypatch.setattr(J, "_pending_of", lambda kind, audience=None: {"rows": rows})
    monkeypatch.setattr(J, "atlas", lambda: fake)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    out = J._teacher_page(SimpleNamespace(role="teacher", public_id="u1", group_id=1), 0, 50)
    assert {r["object"]["id"] for r in out["rows"]} == {"drug:dev_code:t2", "drug:dev_code:t4"}
    assert claimed and claimed[0][1] == "u1" and len(claimed[0][4]) == 2
