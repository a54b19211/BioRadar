"""留痕补两类：认药（link_drug）、是不是药名（name_check）能按类查，类别原样转给 Atlas；不认识的类 422；学生照旧 403。
SQLite 临时文件 + 假 Atlas，不连库。"""
from test_review import world  # noqa: F401  (fixtures)


def test_trail_takes_the_two_drug_kinds(world, monkeypatch):
    atlas, ids, people = world
    asked = []

    def trail(**p):
        asked.append(p.get("kind"))
        return {"rows": [{"judgment_id": 7, "kind": p.get("kind"), "action": "confirm", "by": ids["张老师"][0], "at": "t",
                          "decided_by": ids["张老师"][0], "decided_at": "t"}], "next": None}

    monkeypatch.setattr(atlas, "judgments_trail", trail, raising=False)
    for kind in ("link_drug", "name_check"):
        got = people["reviewer1"].get("/api/judgments/trail", params={"kind": kind})
        assert got.status_code == 200 and got.json()["rows"][0]["kind"] == kind
    assert asked == ["link_drug", "name_check"]
    assert people["reviewer1"].get("/api/judgments/trail", params={"kind": "drug_link"}).status_code == 422  # 留痕里的类名是 link_drug
    assert people["甲同学"].get("/api/judgments/trail", params={"kind": "link_drug"}).status_code == 403
