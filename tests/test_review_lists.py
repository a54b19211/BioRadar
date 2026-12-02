"""T1-03: the review lists are filtered in Atlas (for whom, which kind) and read to the end; nothing is cut at its first N rows any more.
12-02 lost rows four times that way (2,000, 500, 5,000, and the candidates asked of only the first 20 / 300). Atlas is faked over HTTP
(httpx.MockTransport) so the adapter's paging is what is tested; no network, no database of Atlas."""

import json

import httpx
import pytest
from fastapi import HTTPException

from bioradar import judgments_api
from bioradar.adapters.atlas import Atlas, AtlasError
from bioradar.config import Settings

STUDENT_KINDS = ("country", "same_drug", "drug_link", "not_drug_name")


def _db():
    """What the database holds, per kind: rows the way Atlas builds them (drug_link with tiers 0-4, some only for teachers)."""
    rows = [{"kind": "country", "object": {"id": f"org:c{i}", "name": f"c{i}"}, "other": None, "trials": 1, "ncts": []} for i in range(263)]
    rows += [{"kind": "same_drug", "object": {"id": f"drug:a{i}", "name": f"a{i}"}, "other": {"id": f"drug:b{i}", "name": f"b{i}"}, "trials": 1, "ncts": []}
             for i in range(3)]
    rows += [{"kind": "not_drug_name", "object": {"id": f"drug:n{i}", "name": f"n{i}"}, "other": None, "trials": 0, "ncts": []} for i in range(8581)]
    rows += [{"kind": "same_company", "object": {"id": f"org:k{i}", "name": f"k{i}"}, "other": {"id": f"org:l{i}", "name": f"l{i}"}, "trials": 0, "ncts": []}
             for i in range(7)]
    for i in range(2400):
        tier = i % 5
        r = {"kind": "drug_link", "object": {"id": f"drug:s{i}", "name": f"s{i}"}, "other": None, "trials": 0, "ncts": [], "tier": tier}
        if i % 60 == 0:
            r["teacher_only"] = True
        rows.append(r)
    return rows


def _for(rows, audience):
    """The same rule as Atlas's core_engine/judgments.for_audience."""
    if audience == "student":
        return [r for r in rows if r["kind"] in STUDENT_KINDS and not r.get("teacher_only") and (r["kind"] != "drug_link" or r["tier"] <= 3)]
    if audience == "teacher_only":
        return [r for r in rows if r.get("teacher_only")]
    return rows


def _atlas(rows, calls):
    """A fake Atlas over HTTP: /api/judgments/pending filters for whom and kind, then pages with limit/offset and says what is left."""

    def handler(request):
        p = dict(request.url.params)
        calls.append((request.url.path, p))
        if request.url.path == "/api/judgments/pending":
            got = [r for r in _for(rows, p.get("audience")) if p.get("kind") in (None, r["kind"])]
            off, lim = int(p.get("offset", 0)), int(p.get("limit", 0)) or None
            page = got[off : off + lim] if lim else got[off:]
            left = len(got) - off - len(page)
            counts = {k: sum(1 for r in rows if r["kind"] == k) for k in (*STUDENT_KINDS, "same_company")}
            return httpx.Response(200, json={"counts": counts, "rows": page, "audience": p.get("audience"), "total": len(got),
                                             "remaining": left, "next_offset": off + len(page) if left else None})
        return httpx.Response(404)

    return Atlas(Settings(), client=httpx.Client(base_url="http://atlas", transport=httpx.MockTransport(handler)))


@pytest.fixture
def fake(monkeypatch):
    rows, calls = _db(), []
    a = _atlas(rows, calls)
    monkeypatch.setattr(a, "PENDING_PAGE", 1000)  # small pages, so a list longer than a page has to be read on
    monkeypatch.setattr(judgments_api, "atlas", lambda: a)
    monkeypatch.setattr(judgments_api, "PENDING_TTL", 0)
    judgments_api._pending_cache.clear()
    return rows, calls


def test_counts_in_the_database_equal_what_is_handed_to_students_and_teachers(fake):
    """对数验收：库里各类条数 = 交给学生、老师的分条条数（学生：四种题、认药前四档、不含只给老师的；老师：只给老师的那些）。"""
    rows, calls = fake
    handed = judgments_api._student_pending()["rows"]
    teacher = judgments_api._teacher_only_rows()
    for kind in STUDENT_KINDS:
        in_db = [r for r in rows if r["kind"] == kind]
        to_students = [r for r in handed if r["kind"] == kind]
        expect = [r for r in in_db if not r.get("teacher_only") and (kind != "drug_link" or r["tier"] <= 3)]
        assert len(to_students) == len(expect), kind
    links = [r for r in rows if r["kind"] == "drug_link"]
    assert len(teacher) == sum(1 for r in links if r.get("teacher_only"))
    # every drug_link row in the database is in exactly one place: students (tiers 0-3), teachers only, or the long tail (tier 4) not handed out yet
    tail = [r for r in links if not r.get("teacher_only") and r["tier"] == 4]
    assert len([r for r in handed if r["kind"] == "drug_link"]) + len(teacher) + len(tail) == len(links)
    assert len([r for r in handed if r["kind"] == "not_drug_name"]) == 8581  # past several pages of 1,000: read to the end
    assert any(int(p.get("offset", 0)) > 0 for _, p in calls)
    assert all(p.get("audience") in ("student", "teacher_only") for _, p in calls)  # the radar asks Atlas to filter; it never filters itself


def test_a_student_is_handed_only_what_atlas_filtered_for_students(fake, monkeypatch):
    """The hand-out itself (no database: the account is a plain object, the impact numbers are faked): ten held, never a teacher-only row,
    never tier 4, the same-drug pairs and the links before R7."""
    from types import SimpleNamespace

    rows, calls = fake
    a = judgments_api.atlas()
    held: dict = {}

    def claim(task, who, group, want, cands):
        mine = held.setdefault(who, set())
        for c in cands:
            if want <= 0:
                break
            if c["key"] not in mine:
                mine.add(c["key"])
                want -= 1
        return {"keys": sorted(mine), "new": 0}

    monkeypatch.setattr(a, "assigned", lambda task, who: {"keys": sorted(held.get(who, set()))})
    monkeypatch.setattr(a, "submissions", lambda **p: [])
    monkeypatch.setattr(a, "claim", claim)
    monkeypatch.setattr(a, "drug_links", lambda ids: [{"object_id": i, "ok": True, "candidates": []} for i in ids])
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    user = SimpleNamespace(public_id="u000001", group_id=1, role="student")
    got = judgments_api._student_page(judgments_api._student_pending(), user, 0, 50)
    shown = got["rows"]
    assert got["assigned"] == 10 and len(shown) == 10
    by_id = {r["object"]["id"]: r for r in rows}
    assert not any(by_id[r["object"]["id"]].get("teacher_only") or by_id[r["object"]["id"]].get("tier") == 4 for r in shown)
    assert sum(r["kind"] == "country" for r in shown) == 5 and {r["kind"] for r in shown} - {"country"} <= {"same_drug", "drug_link"}


def test_a_list_with_rows_left_and_no_next_page_is_an_error_not_a_shorter_list():
    def handler(request):
        return httpx.Response(200, json={"counts": {}, "rows": [{"kind": "country"}], "remaining": 5, "next_offset": None})

    a = Atlas(Settings(), client=httpx.Client(base_url="http://atlas", transport=httpx.MockTransport(handler)))
    with pytest.raises(AtlasError) as exc:
        a.judgments_pending("country", "student")
    assert exc.value.code == "cut"


def test_an_answer_not_filtered_for_students_is_refused(monkeypatch):
    """An Atlas that does not know `audience` yet answers everything: the radar refuses it rather than hand teacher-only rows to a student."""

    class Old:
        def judgments_pending(self, kind=None, audience=None):
            return {"counts": {}, "rows": [{"kind": "drug_link", "teacher_only": True, "tier": 4}]}

    monkeypatch.setattr(judgments_api, "atlas", lambda: Old())
    monkeypatch.setattr(judgments_api, "PENDING_TTL", 0)
    judgments_api._pending_cache.clear()
    with pytest.raises(HTTPException) as exc:
        judgments_api._student_pending()
    assert exc.value.status_code == 503


def test_claim_goes_on_past_the_first_chunk_of_candidates():
    """Every candidate is offered, a chunk at a time, until enough are handed out: the first 300 may all be held by two people already."""
    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append((len(body["candidates"]), body["want"]))
        free = [c for c in body["candidates"] if int(c["key"][1:]) >= 650][: body["want"]]  # the first 650 are full
        return httpx.Response(200, json={"keys": [c["key"] for c in free], "new": len(free)})

    a = Atlas(Settings(), client=httpx.Client(base_url="http://atlas", transport=httpx.MockTransport(handler)))
    got = a.claim("judgment", "u000001", 1, 5, [{"key": f"k{i}", "object_id": f"o{i}", "other_id": None} for i in range(1000)])
    assert got["new"] == 5 and sent == [(300, 5), (300, 5), (300, 5)]  # stops as soon as five are handed out


def test_drug_links_asks_again_for_the_spellings_atlas_did_not_answer():
    asked = []

    def handler(request):
        ids = dict(request.url.params)["objects"].split(",")
        asked.append(len(ids))
        done, rest = ids[:15], ids[15:]  # this Atlas answers 15 a call and names the rest
        return httpx.Response(200, json={"rows": [{"object_id": i, "ok": True} for i in done], "remaining": len(rest), "not_answered": rest})

    a = Atlas(Settings(), client=httpx.Client(base_url="http://atlas", transport=httpx.MockTransport(handler)))
    got = a.drug_links([f"drug:x{i}" for i in range(36)])
    assert sorted(r["object_id"] for r in got) == sorted(f"drug:x{i}" for i in range(36)) and len(got) == 36
