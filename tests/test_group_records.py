"""老师本组审核记录（/api/judgments/group/records）：本组看得到、跨组被拒、学生被拒、没登录被拒；只出编号不出人名。
SQLite 临时文件 + 假 Atlas（同 test_review.py），不连任何库。"""
from fastapi.testclient import TestClient
from test_review import COUNTRY, SAME_DRUG, world  # noqa: F401  (fixtures)

from bioradar import db
from bioradar.app import app

URL = "/api/judgments/group/records"


def _decided(world):
    atlas, ids, people = world
    assert people["甲同学"].post("/api/judgments/submit", json=COUNTRY).status_code == 200      # 第1组 #1
    assert people["乙同学"].post("/api/judgments/submit", json=SAME_DRUG).status_code == 200    # 第1组 #2
    assert people["丙同学"].post("/api/judgments/submit", json=COUNTRY).status_code == 200      # 第2组 #3
    assert people["甲同学"].post("/api/judgments/submit", json=SAME_DRUG).status_code == 200    # 第1组 #4，还没审
    assert people["张老师"].post("/api/judgments/group/1/approve").status_code == 200
    assert people["张老师"].post("/api/judgments/group/2/reject", json={"reason": "依据不够"}).status_code == 200
    assert people["李老师"].post("/api/judgments/group/3/approve").status_code == 200
    atlas.subs[0]["judgment_revoked"] = True  # 第1组那条通过后被撤销了
    return atlas, ids, people


def test_own_group_sees_its_decided_records_with_numbers_not_names(world):
    atlas, ids, people = _decided(world)
    got = people["张老师"].get(URL)
    assert got.status_code == 200
    body = got.json()
    assert body["total"] == 2 and {r["id"] for r in body["rows"]} == {1, 2}  # 只有本组、只有审过的（#4 待审、#3 别组都不在）
    by = {r["id"]: r for r in body["rows"]}
    assert by[1]["status"] == "approved" and by[1]["revoked"] is True and by[2]["status"] == "rejected" and by[2]["reject_reason"] == "依据不够"
    with db.session() as s:
        names = {u.name for u in s.query(db.User)}
        pids = {u.name: u.public_id for u in s.query(db.User)}
    text = got.text
    assert not any(n in text for n in names)  # 一个人名都不出
    assert by[1]["submitter"] == pids["甲同学"] and by[1]["decided_by"] == pids["张老师"]
    assert set(by[1]) <= {"id", "kind", "object", "other", "verdict", "choice", "country", "reason_code", "status", "submitted_at", "decided_at",
                          "submitter", "decided_by", "reject_reason", "revoked"}
    assert "judgment_id" not in text and "group_id" not in text and "payload" not in text
    only = people["张老师"].get(URL, params={"status": "rejected", "kind": "same_drug"}).json()
    assert [r["id"] for r in only["rows"]] == [2]
    page = people["张老师"].get(URL, params={"limit": 1}).json()
    assert len(page["rows"]) == 1 and page["next_offset"] == 1


def test_other_group_is_refused(world):
    atlas, ids, people = _decided(world)
    with db.session() as s:
        g2 = s.query(db.ReviewGroup).filter(db.ReviewGroup.name == "第2组").one().id
        g1 = s.query(db.ReviewGroup).filter(db.ReviewGroup.name == "第1组").one().id
    assert people["张老师"].get(URL, params={"group": g2}).status_code == 403
    assert people["张老师"].get(URL, params={"group": g1}).status_code == 200
    assert {r["id"] for r in people["李老师"].get(URL).json()["rows"]} == {3}  # 李老师只看到第2组那条


def test_students_are_refused(world):
    atlas, ids, people = _decided(world)
    for who in ("甲同学", "丙同学", "registered", "analyst1", "reviewer1"):
        assert people[who].get(URL).status_code == 403, who


def test_not_signed_in_is_refused(world):
    _decided(world)
    assert TestClient(app).get(URL).status_code == 401
