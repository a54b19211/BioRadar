"""老师撤销本组误审（POST /api/judgments/group/{sid}/revoke）：本组已通过的能撤、撤后审核记录里 revoked 变真、不能撤两次；
别组的 404、待审和被驳回的 409、学生 403、没登录 401；Atlas 只拿到账号编号。SQLite 临时文件 + 假 Atlas，不连库。"""
from fastapi.testclient import TestClient
from test_review import COUNTRY, SAME_DRUG, world  # noqa: F401  (fixtures)

from bioradar import db
from bioradar.app import app


def _setup(world):
    atlas, ids, people = world
    judged = []

    def judge(kind, body, by):
        judged.append((kind, body, by))
        sub = next(r for r in atlas.subs if r.get("judgment_id") == body["judgment_id"])
        sub["judgment_revoked"] = True
        return {"judgment_id": 900 + len(judged), "affected": {"scope": "org", "object_id": sub["object_id"], "trials": []}, "china_changed": False}

    atlas.judge = judge
    for who, body in (("甲同学", COUNTRY), ("乙同学", SAME_DRUG), ("丙同学", COUNTRY), ("甲同学", SAME_DRUG)):
        assert people[who].post("/api/judgments/submit", json=body).status_code == 200
    assert people["张老师"].post("/api/judgments/group/1/approve").status_code == 200
    assert people["张老师"].post("/api/judgments/group/2/reject", json={"reason": "依据不够"}).status_code == 200
    assert people["李老师"].post("/api/judgments/group/3/approve").status_code == 200
    for r in atlas.subs:  # 假 Atlas 的提交行补上通过时写的判断编号（真 Atlas 的行里有）
        if r["status"] == "approved":
            r["judgment_id"] = 100 + r["id"]
    return atlas, ids, people, judged


def test_own_group_revokes_an_approved_one_once(world):
    atlas, ids, people, judged = _setup(world)
    got = people["张老师"].post("/api/judgments/group/1/revoke", json={"note": "看错了注册地"})
    assert got.status_code == 200 and got.json()["revoked"] is True and got.json()["id"] == 1
    with db.session() as s:
        pid = s.query(db.User).filter(db.User.name == "张老师").one().public_id
    assert judged == [("revoke", {"judgment_id": 101, "note": "看错了注册地"}, pid)]  # Atlas 只拿到编号
    rec = {r["id"]: r for r in people["张老师"].get("/api/judgments/group/records").json()["rows"]}
    assert rec[1]["revoked"] is True
    assert people["张老师"].post("/api/judgments/group/1/revoke", json={"note": "再撤"}).status_code == 409
    assert len(judged) == 1


def test_only_approved_ones_and_only_own_group(world):
    atlas, ids, people, judged = _setup(world)
    assert people["张老师"].post("/api/judgments/group/2/revoke", json={"note": "x"}).status_code == 409  # 被驳回的
    assert people["张老师"].post("/api/judgments/group/4/revoke", json={"note": "x"}).status_code == 409  # 待审的
    assert people["张老师"].post("/api/judgments/group/3/revoke", json={"note": "x"}).status_code == 404  # 别组的和没有一样
    assert people["张老师"].post("/api/judgments/group/1/revoke", json={"note": ""}).status_code == 422  # 备注必填
    assert judged == []


def test_students_and_strangers_cannot_revoke(world):
    atlas, ids, people, judged = _setup(world)
    for who in ("甲同学", "registered", "analyst1", "reviewer1"):
        assert people[who].post("/api/judgments/group/1/revoke", json={"note": "x"}).status_code == 403, who
    assert TestClient(app).post("/api/judgments/group/1/revoke", json={"note": "x"}).status_code == 401
    assert judged == []
