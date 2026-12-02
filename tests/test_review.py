"""Public review: roles as sets, groups, names kept out of Atlas, the sign-in lock, the forced first password change,
and the owner's account import. SQLite, a fake Atlas that remembers; no network."""

import csv
import json
import os
import stat
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from bioradar import accounts_import, db, judgments_api, ops
from bioradar.app import app, hash_credential

PASSWORD = "pw-of-{}-1"
COUNTRY = {
    "kind": "country",
    "payload": {"org_id": "org:registry_name:x", "country": "CN"},
    "note": "官网在苏州",
}
SAME_DRUG = {
    "kind": "same_drug",
    "payload": {"drug_a": "drug:inn:aaaa", "drug_b": "drug:inn:bbbb", "verdict": "same"},
    "note": "同一个活性成分",
}


def atlas_filters(fn):
    """Stands in for Atlas's own filtering (T1-03, core_engine/judgments.for_audience there): asked per kind and for whom, Atlas answers only
    those rows. student: the four kinds a student can judge, the drug list's tiers 0-3, nothing teacher-only; teacher_only: those only."""

    def pending(kind=None, audience=None):
        got = fn(kind)
        rows = [r for r in got["rows"] if kind in (None, r["kind"])]
        if audience == "student":
            rows = [r for r in rows if r["kind"] in ("country", "same_drug", "drug_link", "not_drug_name") and not r.get("teacher_only")
                    and (r["kind"] != "drug_link" or r.get("tier", 0) <= 3)]
        elif audience == "teacher_only":
            rows = [r for r in rows if r.get("teacher_only")]
        return {**got, "rows": rows, "audience": audience}

    return pending


class FakeAtlas:
    """What the review part of Atlas does, in memory: rows are kept as given, ids are account numbers."""

    def __init__(self):
        self.calls, self.subs, self.disputes, self.answers = [], [], [], []
        self.assign = {}  # (task, key) -> [people]; a key goes to two people at most, like Atlas

    def assigned(self, task, assignee):
        return {"keys": sorted(k for (t, k), who in self.assign.items() if t == task and assignee in who)}

    def claim(self, task, assignee, group_id, want, candidates):
        self.calls.append(("claim", {"want": want, "n": len(candidates), "group_id": group_id}, assignee))
        new = 0
        for c in candidates:
            who = self.assign.setdefault((task, c["key"]), [])
            if new < want and assignee not in who and len(who) < 2:
                who.append(assignee)
                new += 1
        return self.assigned(task, assignee)

    def _note(self, what, body, by):
        self.calls.append((what, body, by))

    def submission_create(self, body, by):
        self._note("create", body, by)
        row = {
            **body,
            "id": len(self.subs) + 1,
            "status": "pending_teacher",
            "submitted_at": "2026-12-02T09:00:00Z",
            "decided_by": None,
            "reject_reason": None,
        }
        self.subs.append(row)
        return {"id": row["id"], "status": "pending_teacher"}

    def submissions(self, **p):
        self.calls.append(("list", p, None))
        return [
            dict(r)
            for r in self.subs
            if all(p.get(k) in (None, r.get(k)) for k in ("group_id", "submitter", "status"))
        ]

    def submission_decide(self, sid, verdict, body, by):
        self._note(verdict, body, by)
        row = next(r for r in self.subs if r["id"] == sid)
        row["status"] = "approved" if verdict == "approve" else "rejected"
        row["decided_by"], row["reject_reason"] = body["decided_by"], body.get("reason")
        return {
            "id": sid,
            "status": row["status"],
            "judgment_id": 100 + sid if verdict == "approve" else None,
        }

    def drug_links(self, object_ids):
        self.calls.append(("drug_links", list(object_ids), None))
        return [{"object_id": o, "ok": o != "drug:nocand", "follow_n": 2, "candidates": [{"cid": "c1", "anchor": "skeleton:CHEMBL1", "name": "Aspirin", "source_text": "整名相同", "card": {"name": "Aspirin"}}]}
                for o in object_ids]

    def label_next(self, labeler, group_id):
        self._note("next", {"labeler": labeler, "group_id": group_id}, None)
        return {"item_id": 7, "a": {"name": "阿司匹林"}, "b": {"name": "乙酰水杨酸"}}

    def label_answer(self, item_id, body, by):
        self._note("answer", body, by)
        self.answers.append({"item_id": item_id, **body})
        return {"ok": True}

    def labels(self, **p):
        self.calls.append(("labels", p, None))
        return [r for r in self.answers if p.get("labeler") in (None, r["labeler"])]

    def label_disputes(self, group_id):
        self.calls.append(("disputes", {"group_id": group_id}, None))
        return [r for r in self.disputes if group_id in (None, r["group_id"])]

    def label_decide(self, item_id, body, by):
        self._note("decide", {"item_id": item_id, **body}, by)
        return {"item_id": item_id, "answer": body["answer"], "decided_by": body["decided_by"]}


def make_user(name, role, group=None, **fields):
    with db.session() as s:
        gid = None
        if group:
            g = s.scalar(select(db.ReviewGroup).where(db.ReviewGroup.name == group))
            if g is None:
                g = db.ReviewGroup(name=group)
                s.add(g)
                s.flush()
            gid = g.id
        u = db.User(
            name=name,
            role=role,
            group_id=gid,
            credential_hash=hash_credential(PASSWORD.format(name)),
            **fields,
        )
        s.add(u)
        s.flush()
        return u.public_id, gid


def sign_in(name, password=None):
    client = TestClient(app)
    got = client.post("/api/session", json={"name": name, "credential": password or PASSWORD.format(name)})
    assert got.status_code == 200, got.text
    return client


@pytest.fixture
def world(monkeypatch):
    atlas = FakeAtlas()
    monkeypatch.setattr(judgments_api, "atlas", lambda: atlas)
    monkeypatch.setattr(judgments_api, "PENDING_TTL", 0)
    judgments_api._pending_cache.clear()
    ids = {}
    for name, role, group in (
        ("甲同学", "student", "第1组"),
        ("乙同学", "student", "第1组"),
        ("丙同学", "student", "第2组"),
        ("张老师", "teacher", "第1组"),
        ("李老师", "teacher", "第2组"),
        ("registered", "viewer", None),
        ("analyst1", "analyst", None),
        ("reviewer1", "reviewer", None),
        ("admin", "admin", None),
    ):
        ids[name] = make_user(name, role, group)
    people = {name: sign_in(name) for name in ids}
    return atlas, ids, people


# ---- roles are sets, checked in the back end ---------------------------------------------------


def test_only_students_submit_and_label(world):
    atlas, ids, people = world
    assert TestClient(app).post("/api/judgments/submit", json=COUNTRY).status_code == 401
    assert TestClient(app).get("/api/labels/next").status_code == 401
    for who in ("registered", "analyst1", "reviewer1", "admin", "张老师"):  # no rank is enough; viewer never
        assert people[who].post("/api/judgments/submit", json=COUNTRY).status_code == 403, who
        assert people[who].get("/api/labels/next").status_code == 403, who
        assert people[who].post("/api/labels/7", json={"answer": "same"}).status_code == 403, who
    assert atlas.subs == [] and atlas.answers == []
    assert people["甲同学"].post("/api/judgments/submit", json=COUNTRY).json() == {
        "id": 1,
        "status": "pending_teacher",
    }
    assert people["甲同学"].post("/api/judgments/submit", json=SAME_DRUG).status_code == 200
    assert people["甲同学"].post("/api/labels/7", json={"answer": "unsure"}).status_code == 200
    assert people["甲同学"].post("/api/labels/7", json={"answer": "maybe"}).status_code == 422


def test_students_and_teachers_only_read_elsewhere(world):
    atlas, ids, people = world
    for who in ("甲同学", "张老师"):
        c = people[who]
        assert c.get("/api/users").status_code == 403
        assert (
            c.post(
                "/api/judgments/country", json={"org_id": "org:registry_name:x", "country": "CN", "note": "n"}
            ).status_code
            == 403
        )
        assert c.post("/api/judgments/revoke", json={"judgment_id": 1, "note": "n"}).status_code == 403
        assert c.post("/api/reviews", json={"action": "set_alert"}).status_code == 403
        assert c.post("/api/monitor/tick", json={}).status_code == 403
        assert c.get("/api/options").status_code == 200  # reads like a viewer
    assert people["甲同学"].get("/api/judgments/group/people").status_code == 403
    for who in ("registered", "analyst1", "reviewer1"):
        assert people[who].get("/api/judgments/group/submissions").status_code == 403
        assert people[who].get("/api/labels/disputes").status_code == 403
        assert people[who].post("/api/judgments/group/1/approve").status_code == 403
        assert people[who].post("/api/labels/7/decide", json={"answer": "same"}).status_code == 403


def test_a_student_without_a_group_cannot_submit(world):
    make_user("独行", "student")
    c = sign_in("独行")
    assert c.post("/api/judgments/submit", json=COUNTRY).status_code == 403


def test_submit_checks_the_content_like_a_direct_judgment(world):
    atlas, ids, people = world
    c = people["甲同学"]
    assert (
        c.post(
            "/api/judgments/submit", json={**COUNTRY, "payload": {"org_id": "x", "country": "CN"}}
        ).status_code
        == 422
    )
    assert c.post("/api/judgments/submit", json={**COUNTRY, "note": ""}).status_code == 422
    assert (
        c.post("/api/judgments/submit", json={**COUNTRY, "object_id": "org:registry_name:other"}).status_code
        == 422
    )
    assert c.post("/api/judgments/submit", json={**COUNTRY, "kind": "revoke"}).status_code == 422
    assert atlas.subs == []


# ---- the name never reaches Atlas -----------------------------------------------------------------


def test_atlas_gets_account_numbers_never_names_whatever_the_request_says(world):
    atlas, ids, people = world
    pid, gid = ids["甲同学"]
    c = people["甲同学"]
    c.post(
        "/api/judgments/submit",
        json={**COUNTRY, "submitter": "乙同学", "group_id": 2, "by": "张老师", "decided_by": "张老师"},
    )
    c.post("/api/labels/7", json={"answer": "same", "labeler": "乙同学", "group_id": 2})
    c.get("/api/labels/next?labeler=乙同学&group_id=2")
    c.get("/api/judgments/mine?submitter=乙同学")
    t = people["张老师"]
    t.post("/api/judgments/group/1/approve", json={"decided_by": "李老师"})
    atlas.disputes.append({"item_id": 7, "group_id": ids["张老师"][1]})
    t.post("/api/labels/7/decide", json={"answer": "different", "decided_by": "李老师"})
    t.get("/api/judgments/group/submissions")
    t.get("/api/judgments/group/people")
    t.get("/api/labels/group")
    seen = json.dumps(atlas.calls, ensure_ascii=False)
    for name in ids:
        assert name not in seen, name
    create = next(c for c in atlas.calls if c[0] == "create")
    assert (create[1]["submitter"], create[1]["group_id"], create[2]) == (pid, gid, pid)
    assert next(c for c in atlas.calls if c[0] == "approve")[1] == {"decided_by": ids["张老师"][0]}
    assert next(c for c in atlas.calls if c[0] == "decide")[1]["decided_by"] == ids["张老师"][0]
    assert next(c for c in atlas.calls if c[0] == "answer")[1]["labeler"] == pid
    assert pid.startswith("u") and len(pid) == 7


def test_the_teacher_sees_names_put_back_from_the_account_table(world):
    atlas, ids, people = world
    people["甲同学"].post("/api/judgments/submit", json=COUNTRY)
    rows = people["张老师"].get("/api/judgments/group/submissions").json()["rows"]
    assert [(r["submitter"], r["submitter_name"], r["note"], r["submitted_at"][:10]) for r in rows] == [
        (ids["甲同学"][0], "甲同学", "官网在苏州", "2026-12-02")
    ]
    mine = people["甲同学"].get("/api/judgments/mine").json()["rows"]
    assert [r["id"] for r in mine] == [1]
    assert people["乙同学"].get("/api/judgments/mine").json()["rows"] == []


# ---- teachers only their group, admins all -----------------------------------------------------------


def test_a_teacher_sees_and_decides_only_the_own_group(world):
    atlas, ids, people = world
    people["甲同学"].post("/api/judgments/submit", json=COUNTRY)  # group 1, id 1
    people["丙同学"].post("/api/judgments/submit", json=SAME_DRUG)  # group 2, id 2
    g1, g2 = ids["张老师"][1], ids["李老师"][1]
    assert [r["id"] for r in people["张老师"].get("/api/judgments/group/submissions").json()["rows"]] == [1]
    assert [r["id"] for r in people["李老师"].get("/api/judgments/group/submissions").json()["rows"]] == [2]
    assert people["张老师"].get(f"/api/judgments/group/submissions?group={g2}").status_code == 403
    assert people["张老师"].get(f"/api/judgments/group/people?group={g2}").status_code == 403
    assert people["张老师"].post("/api/judgments/group/2/approve").status_code == 404
    assert people["张老师"].post("/api/judgments/group/2/reject", json={"reason": "不对"}).status_code == 404
    assert people["张老师"].post("/api/labels/9/decide", json={"answer": "same"}).status_code == 404
    assert all(r["status"] == "pending_teacher" for r in atlas.subs)
    allrows = people["admin"].get("/api/judgments/group/submissions").json()["rows"]
    assert sorted(r["id"] for r in allrows) == [1, 2]
    assert [
        r["id"] for r in people["admin"].get(f"/api/judgments/group/submissions?group={g1}").json()["rows"]
    ] == [1]
    assert people["admin"].post("/api/judgments/group/2/approve").status_code == 200
    assert atlas.subs[1]["status"] == "approved"


def test_approve_and_reject_one_by_one_with_a_reason_and_only_once(world):
    atlas, ids, people = world
    for _ in range(2):
        people["甲同学"].post(
            "/api/judgments/submit",
            json=COUNTRY | {"payload": {**COUNTRY["payload"], "org_id": f"org:registry_name:{_}x"}},
        )
    t = people["张老师"]
    assert people["甲同学"].post("/api/judgments/group/1/approve").status_code == 403
    assert t.post("/api/judgments/group/1/reject", json={}).status_code == 422
    assert t.post("/api/judgments/group/1/reject", json={"reason": "理由不足"}).json()["status"] == "rejected"
    assert t.post("/api/judgments/group/1/approve").status_code == 409  # already decided
    done = t.post("/api/judgments/group/2/approve").json()
    assert done["status"] == "approved" and done["follow"]["state"] == "none"
    assert atlas.subs[0]["reject_reason"] == "理由不足"
    assert atlas.subs[1]["decided_by"] == ids["张老师"][0]


def test_people_numbers_per_student(world):
    atlas, ids, people = world
    a = people["甲同学"]
    for i in range(3):
        a.post(
            "/api/judgments/submit",
            json={**COUNTRY, "payload": {**COUNTRY["payload"], "org_id": f"org:registry_name:n{i}"}},
        )
    a.post("/api/labels/7", json={"answer": "same"})
    t = people["张老师"]
    t.post("/api/judgments/group/1/approve")
    t.post("/api/judgments/group/2/reject", json={"reason": "r"})
    got = {p["name"]: p for p in t.get("/api/judgments/group/people").json()["people"]}
    assert set(got) == {"甲同学", "乙同学"}
    assert (
        got["甲同学"]["submitted"],
        got["甲同学"]["approved"],
        got["甲同学"]["rejected"],
        got["甲同学"]["pending"],
    ) == (3, 1, 1, 1)
    assert got["甲同学"]["labeled"] == 1 and got["甲同学"]["last_at"] == "2026-12-02T09:00:00Z"
    assert got["乙同学"]["submitted"] == 0 and got["乙同学"]["last_at"] is None
    assert {p["name"] for p in people["admin"].get("/api/judgments/group/people").json()["people"]} == {
        "甲同学",
        "乙同学",
        "丙同学",
    }


def test_label_disputes_and_decisions_stay_in_the_group(world):
    atlas, ids, people = world
    g1, g2 = ids["张老师"][1], ids["李老师"][1]
    atlas.disputes += [
        {"item_id": 7, "group_id": g1, "labeler": ids["甲同学"][0]},
        {"item_id": 8, "group_id": g2},
    ]
    assert [r["item_id"] for r in people["张老师"].get("/api/labels/disputes").json()["rows"]] == [7]
    assert people["张老师"].get(f"/api/labels/disputes?group={g2}").status_code == 403
    assert len(people["admin"].get("/api/labels/disputes").json()["rows"]) == 2
    assert people["张老师"].post("/api/labels/8/decide", json={"answer": "same"}).status_code == 404
    assert people["张老师"].post("/api/labels/7/decide", json={"answer": "same"}).status_code == 200
    assert people["admin"].post("/api/labels/8/decide", json={"answer": "same"}).status_code == 200
    assert people["甲同学"].post("/api/labels/7/decide", json={"answer": "same"}).status_code == 403
    assert people["甲同学"].get("/api/labels/next").json()["item_id"] == 7


# ---- sign-in lock --------------------------------------------------------------------------------------


def test_five_wrong_credentials_lock_the_account_for_ten_minutes(world):
    name = "甲同学"
    other = TestClient(app)
    for _ in range(4):
        assert other.post("/api/session", json={"name": name, "credential": "wrong-wrong"}).status_code == 401
    assert sign_in(name)  # the right one before the fifth still works and clears the count
    for _ in range(5):
        assert other.post("/api/session", json={"name": name, "credential": "wrong-wrong"}).status_code == 401
    right = {"name": name, "credential": PASSWORD.format(name)}
    assert other.post("/api/session", json=right).status_code == 429  # locked, even for the right one
    assert sign_in("乙同学")  # another account is not touched
    with db.session() as s:
        u = s.scalar(select(db.User).where(db.User.name == name))
        assert (
            timedelta(minutes=9)
            < u.locked_until.replace(tzinfo=UTC) - datetime.now(UTC)
            <= timedelta(minutes=10)
        )
        u.locked_until = datetime.now(UTC) - timedelta(seconds=1)
    assert other.post("/api/session", json=right).status_code == 200
    with db.session() as s:
        u = s.scalar(select(db.User).where(db.User.name == name))
        assert (u.failed_logins, u.locked_until) == (0, None)


# ---- first sign-in: the initial credential must be changed ----------------------------------------------------


def test_the_initial_credential_must_be_changed_before_anything_else(world):
    make_user("新生", "student", "第1组", must_change_password=True)
    c = sign_in("新生")
    me = c.get("/api/session").json()
    assert (me["role"], me["must_change_password"]) == ("student", True)
    assert "public_id" not in me and "id" not in me
    for method, path in (
        ("get", "/api/options"),
        ("get", "/api/judgments/mine"),
        ("get", "/api/labels/next"),
    ):
        assert getattr(c, method)(path).status_code == 403, path
    assert c.post("/api/judgments/submit", json=COUNTRY).status_code == 403
    old = PASSWORD.format("新生")
    assert (
        c.post(
            "/api/session/change-password",
            json={"old_credential": "not-it-at-all", "new_credential": "brand-new-pass-9"},
        ).status_code
        == 403
    )
    assert (
        c.post(
            "/api/session/change-password", json={"old_credential": old, "new_credential": old}
        ).status_code
        == 422
    )
    assert (
        c.post(
            "/api/session/change-password", json={"old_credential": old, "new_credential": "short"}
        ).status_code
        == 422
    )
    assert (
        c.post(
            "/api/session/change-password", json={"old_credential": old, "new_credential": "brand-new-pass-9"}
        ).status_code
        == 200
    )
    assert c.get("/api/session").json()["must_change_password"] is False
    assert c.get("/api/judgments/mine").status_code == 200
    assert TestClient(app).post("/api/session", json={"name": "新生", "credential": old}).status_code == 401
    assert sign_in("新生", "brand-new-pass-9")
    assert (
        TestClient(app)
        .post("/api/session/change-password", json={"old_credential": old, "new_credential": "x" * 9})
        .status_code
        == 401
    )


# ---- the owner's import ------------------------------------------------------------------------------------------


def write_list(tmp_path, rows, header=True):
    path = tmp_path / "名单.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if header:
            w.writerow(["账号名", "角色", "组名"])
        w.writerows(rows)
    return path


ROWS = [
    ("s1", "student", "第一组"),
    ("s2", "student", "第一组"),
    ("t1", "teacher", "第一组"),
    ("adm2", "admin", ""),
]


def test_import_makes_groups_and_accounts_with_one_time_credentials_in_a_private_file(tmp_path, capsys):
    out = tmp_path / "vault"
    ops.import_accounts([str(write_list(tmp_path, ROWS)), "--out-dir", str(out)])
    shown = capsys.readouterr().out
    (file,) = list(out.iterdir())
    assert file.name.startswith("初始口令-") and file.name.endswith(".csv")
    assert stat.S_IMODE(os.stat(file).st_mode) == 0o600 and stat.S_IMODE(os.stat(out).st_mode) == 0o700
    got = {r["账号名"]: r for r in csv.DictReader(open(file, encoding="utf-8"))}
    assert set(got) == {"s1", "s2", "t1", "adm2"} and len({r["初始口令"] for r in got.values()}) == 4
    assert all(len(r["初始口令"]) >= 12 for r in got.values())
    assert not any(r["初始口令"] in shown for r in got.values())  # never on the screen
    assert "新建账号 4 个" in shown
    with db.session() as s:
        users = {u.name: u for u in s.scalars(select(db.User))}
        group = s.scalar(select(db.ReviewGroup))
        assert group.name == "第一组"
        assert (users["s1"].role, users["s1"].group_id, users["t1"].group_id, users["adm2"].group_id) == (
            "student",
            group.id,
            group.id,
            None,
        )
        assert all(users[n].must_change_password and users[n].public_id.startswith("u") for n in got)
        assert len({u.public_id for u in users.values()}) == len(users)
    c = TestClient(app)
    assert (
        c.post("/api/session", json={"name": "s1", "credential": got["s1"]["初始口令"]}).json()[
            "must_change_password"
        ]
        is True
    )
    assert c.get("/api/judgments/mine").status_code == 403  # until the credential is changed


def test_import_run_twice_changes_nothing_and_a_bad_list_makes_nothing(tmp_path, capsys):
    out = tmp_path / "vault"
    listing = str(write_list(tmp_path, ROWS))
    ops.import_accounts([listing, "--out-dir", str(out)])
    (file,) = list(out.iterdir())
    before = file.read_text(encoding="utf-8")
    with db.session() as s:
        hashes = {u.name: u.credential_hash for u in s.scalars(select(db.User))}
    ops.import_accounts([listing, "--out-dir", str(out)])
    assert "新建账号 0 个" in capsys.readouterr().out.splitlines()[-1]
    assert file.read_text(encoding="utf-8") == before and list(out.iterdir()) == [file]
    with db.session() as s:
        assert {u.name: u.credential_hash for u in s.scalars(select(db.User))} == hashes
        assert s.scalar(select(func.count()).select_from(db.ReviewGroup)) == 1
    # one more row: only that one is new, and it is appended to the same file
    more = str(write_list(tmp_path, [*ROWS, ("s3", "student", "第二组")]))
    ops.import_accounts([more, "--out-dir", str(out)])
    assert [r["账号名"] for r in csv.DictReader(open(file, encoding="utf-8"))][-1] == "s3"
    assert len(file.read_text(encoding="utf-8").splitlines()) == 6
    bad = str(
        write_list(
            tmp_path, [("ok1", "student", "第三组"), ("bad", "boss", "第三组"), ("ok1", "teacher", "")]
        )
    )
    with pytest.raises(SystemExit):
        ops.import_accounts([bad, "--out-dir", str(out)])
    with db.session() as s:
        assert s.scalar(select(db.User).where(db.User.name == "ok1")) is None
        assert s.scalar(select(db.ReviewGroup).where(db.ReviewGroup.name == "第三组")) is None


def test_import_accepts_a_list_without_a_header_line(tmp_path):
    done = accounts_import.import_accounts(write_list(tmp_path, ROWS[:2], header=False), tmp_path / "v")
    assert (done["made"], done["kept"], done["groups_made"]) == (2, 0, 1)


# ---- the shapes Atlas really has (a41f0a1): group as text, rows with object ids, label rows with answers -----------


def test_the_adapter_sends_the_group_as_text_and_no_account_header():
    import httpx

    from bioradar.adapters.atlas import Atlas
    from bioradar.config import Settings

    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, dict(request.url.params), request.content, request.headers))
        return httpx.Response(200, json={"count": 0, "rows": []})

    atlas = Atlas(Settings(), client=httpx.Client(base_url="http://atlas", transport=httpx.MockTransport(handler)))
    atlas.submission_create({"kind": "country", "group_id": 3, "submitter": "u7f3a21"}, "u7f3a21")
    atlas.submissions(group_id=3, submitter="u7f3a21", status=None)
    atlas.label_next("u7f3a21", 3)
    atlas.label_answer(7, {"labeler": "u7f3a21", "group_id": 3, "answer": "same", "note": ""}, "u7f3a21")
    atlas.labels(group_id=3, labeler=None)
    atlas.label_disputes(None)
    assert json.loads(seen[0][3])["group_id"] == "g3" and seen[1][2]["group_id"] == "g3"
    assert seen[2][2] == {"labeler": "u7f3a21", "group_id": "g3"}
    assert json.loads(seen[3][3])["group_id"] == "g3" and seen[4][2] == {"group_id": "g3", "limit": "5000", "offset": "0"}
    assert seen[5][2] == {"limit": "5000", "offset": "0"}  # lists are read to the end page by page (T1-03)
    assert all("x-admin-user" not in s[4] for s in seen)


def test_submission_rows_carry_object_names_and_hide_internal_numbers(world, monkeypatch):
    atlas, ids, people = world
    atlas.object_page = lambda ref, *a: {"name": "名称-" + ref[-4:]}
    people["甲同学"].post("/api/judgments/submit", json=SAME_DRUG)
    for who in ("甲同学", "张老师"):
        url = "/api/judgments/mine" if who == "甲同学" else "/api/judgments/group/submissions"
        row = people[who].get(url).json()["rows"][0]
        assert row["object"] == {"id": "drug:inn:aaaa", "name": "名称-aaaa"}
        assert row["other"] == {"id": "drug:inn:bbbb", "name": "名称-bbbb"}
        assert row["verdict"] == "same" and row["submitter"] == ids["甲同学"][0]
        assert not {"group_id", "judgment_id", "expect_claim_id", "payload"} & set(row)


def test_label_next_without_a_question_and_label_rows_without_group_numbers(world):
    atlas, ids, people = world
    atlas.label_next = lambda labeler, group_id: {"item_id": None, "a": None, "b": None, "remaining": 0}
    assert people["甲同学"].get("/api/labels/next").json() == {"item_id": None, "finished": True, "assigned": 0, "done": 0}
    atlas.label_next = lambda labeler, group_id: {
        "item_id": 7, "a": {"name": "x"}, "b": {"name": "y"}, "remaining": 3, "known_answer": "same"
    }
    got = people["甲同学"].get("/api/labels/next").json()
    assert got == {"item_id": 7, "a": {"name": "x"}, "b": {"name": "y"}}  # no total, no known answer
    atlas.labels = lambda **p: [
        {
            "item_id": 7, "agree": False, "known_answer": "same",
            "answers": [{"labeler": ids["甲同学"][0], "group_id": "g1", "answer": "same", "correct": True}],
            "decision": {"decided_by": ids["张老师"][0], "answer": "same"},
        }
    ]
    row = people["张老师"].get("/api/labels/group").json()["rows"][0]
    assert row["answers"][0] == {"labeler": ids["甲同学"][0], "answer": "same", "correct": True, "labeler_name": "甲同学"}
    assert row["decision"]["decided_by_name"] == "张老师"
    assert people["甲同学"].get("/api/labels/group").status_code == 403


def test_a_country_approval_starts_the_follow_up_from_atlas_delta(world, monkeypatch):
    from bioradar import judgments

    atlas, ids, people = world
    started = []
    monkeypatch.setattr(judgments, "start_follow", lambda jid, obj, ncts: started.append((jid, obj, ncts)))
    people["甲同学"].post("/api/judgments/submit", json=COUNTRY)
    atlas.submission_decide = lambda sid, verdict, body, by: {
        "ok": True, "id": sid, "status": "approved", "judgment_id": 55,
        "affected": {"trials": ["NCT1"], "trials_n": 1, "china_orgs_delta": 1},
    }
    got = people["张老师"].post("/api/judgments/group/1/approve").json()
    assert got["follow"] == {"state": "running"} and started == [(55, "org:registry_name:x", ["NCT1"])]


# ---- 12-02 补四 + 补一：依据、理由、四个选项、用时、导航、第一批、药名清单 ------------------------------------------


def test_choice_reason_and_seconds_reach_atlas_and_a_placeholder_verdict_is_not_kept(world):
    atlas, ids, people = world
    a = people["甲同学"]
    same = {**SAME_DRUG, "reason_code": "same_id", "seconds": 31}
    assert a.post("/api/judgments/submit", json=same).status_code == 200
    unsure = {"kind": "same_drug", "payload": {"drug_a": "drug:inn:cccc", "drug_b": "drug:inn:dddd"}, "note": "看不出", "choice": "unsure", "seconds": 5}
    assert a.post("/api/judgments/submit", json=unsure).status_code == 200
    first, second = [c[1] for c in atlas.calls if c[0] == "create"]
    assert (first["reason_code"], first["seconds"], first["choice"]) == ("same_id", 31, None)
    assert (second["choice"], second["seconds"]) == ("unsure", 5)
    assert a.post("/api/judgments/submit", json={**unsure, "choice": "maybe"}).status_code == 422
    row = people["张老师"].get("/api/judgments/group/submissions").json()["rows"]
    assert {r["verdict"] for r in row} == {"same", "unsure"}


def test_four_answers_and_seconds_for_labels(world):
    atlas, ids, people = world
    a = people["甲同学"]
    assert a.post("/api/labels/7", json={"answer": "not_drug", "seconds": 12}).status_code == 200
    assert atlas.answers[-1]["answer"] == "not_drug" and atlas.answers[-1]["seconds"] == 12
    atlas.disputes.append({"item_id": 7, "group_id": ids["张老师"][1]})
    assert people["张老师"].post("/api/labels/7/decide", json={"answer": "not_drug"}).status_code == 200


def test_evidence_and_reasons_are_passed_on_for_any_signed_in_account(world):
    atlas, ids, people = world
    atlas.evidence = lambda refs: {"evidence": [{"ref": r, "name": r, "trials_n": 1, "trials": []} for r in refs]}
    atlas.label_evidence = lambda item: {"item_id": item, "evidence": []}
    atlas.reasons = lambda: {"same_reasons": [{"code": "same_id", "label": "同一编号"}], "other_note_min": 6}
    for who in ("甲同学", "张老师", "registered"):
        got = people[who].get("/api/judgments/evidence?a=drug:inn:aaaa&b=drug:inn:bbbb").json()
        assert [e["ref"] for e in got["evidence"]] == ["drug:inn:aaaa", "drug:inn:bbbb"]
        assert people[who].get("/api/judgments/reasons").json()["same_reasons"][0]["code"] == "same_id"
        assert people[who].get("/api/labels/7/evidence").json()["item_id"] == 7
    assert TestClient(app).get("/api/judgments/reasons").status_code == 401


def test_students_and_teachers_cannot_reach_ask_topics_or_monitor(world):
    atlas, ids, people = world
    for who in ("甲同学", "张老师"):
        for path in ("/api/analyses", "/api/topics", "/api/monitor/observations", "/api/investigations"):
            assert people[who].get(path).status_code == 403, (who, path)
    assert people["registered"].get("/api/topics").status_code == 200  # 注册账号不受这条限制
    assert people["甲同学"].get("/api/vocab").status_code == 200  # 只读的照常


def _pending_rows():
    rows = [
        {"kind": "same_drug", "object": {"id": f"drug:a{i}", "name": f"d{i}"}, "other": {"id": f"drug:b{i}", "name": f"e{i}"}, "reason": "r", "trials": 20 - i, "ncts": ["NCT1"]}
        for i in range(14)
    ]
    rows += [{"kind": "drug_link", "object": {"id": "drug:x", "name": "x"}, "other": None, "reason": "r", "trials": 9, "ncts": ["NCT1"], "tier": 4}]
    rows += [{"kind": "not_drug_name", "object": {"id": "drug:n", "name": "n"}, "other": None, "reason": "r", "trials": 9, "ncts": ["NCT1"]}]
    return {"counts": {"total": 99}, "rows": rows}


def test_a_student_is_handed_at_most_ten_open_ones_and_no_totals(world, monkeypatch):
    atlas, ids, people = world
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: _pending_rows()), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["甲同学"].get("/api/judgments/pending").json()
    names = [r["object"]["name"] for r in got["rows"]]
    assert names == [f"d{i}" for i in range(10)]  # the ten that matter most (same-drug pairs before the R7 row); drug_link tier 4 never
    assert (got["assigned"], got["done"], got["counts"]) == (10, 0, {})
    assert people["甲同学"].get("/api/judgments/pending").json()["assigned"] == 10  # asking again hands out nothing new
    claims = [c for c in atlas.calls if c[0] == "claim"]
    assert [c[1]["want"] for c in claims] == [5, 5] and claims[0][1]["group_id"] == ids["甲同学"][1]  # the drug side had only five asked, the rest made up
    assert len(claims) == 2  # the second ask is not short of anything


def test_the_same_one_goes_to_two_students_at_most_and_a_done_one_makes_room(world, monkeypatch):
    atlas, ids, people = world
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: _pending_rows()), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    seen = {who: {r["object"]["name"] for r in people[who].get("/api/judgments/pending").json()["rows"]} for who in ("甲同学", "乙同学", "丙同学")}
    assert seen["甲同学"] == seen["乙同学"] == {f"d{i}" for i in range(10)}  # two people share the same ten
    assert seen["丙同学"] == {f"d{i}" for i in range(10, 14)} | {"n"}  # the third gets what is left (the R7 row comes last): nobody holds a third copy
    assert max(len(w) for w in atlas.assign.values()) == 2
    # 甲 submits one: that one is done, so one more is handed to 甲 (never one already held by two)
    people["甲同学"].post("/api/judgments/submit", json={"kind": "same_drug", "payload": {"drug_a": "drug:a0", "drug_b": "drug:b0", "verdict": "different"}, "note": "不是"})
    got = people["甲同学"].get("/api/judgments/pending").json()
    assert got["done"] == 1 and got["assigned"] == 11  # one done: one more is handed over, from what only 丙 holds
    assert max(len(w) for w in atlas.assign.values()) == 2


def test_a_teacher_sees_the_whole_list_and_the_totals(world, monkeypatch):
    atlas, ids, people = world
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: _pending_rows()), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["张老师"].get("/api/judgments/pending").json()
    assert got["counts"]["total"] == 99 and len(got["rows"]) == 16 and "assigned" not in got


def test_an_old_record_shows_no_name_to_a_teacher(world, monkeypatch):
    atlas, ids, people = world
    old = {"judgment_id": 1, "kind": "same_drug", "by": "某某", "at": "t", "decided_by": "某某", "decided_at": "t", "submitted_by": None}
    monkeypatch.setattr(atlas, "judgments_trail", lambda **p: {"rows": [dict(old)], "next": None}, raising=False)
    row = people["张老师"].get("/api/judgments/trail").json()["rows"][0]
    assert row["by"] == "内网测试期" and row["decided_by"] == "内网测试期" and row["decided_by_name"] == "内网测试期"
    assert "某某" not in json.dumps(row, ensure_ascii=False)


def test_teacher_numbers_per_student_median_known_and_agreement(world):
    atlas, ids, people = world
    pa, pb = ids["甲同学"][0], ids["乙同学"][0]
    people["甲同学"].post("/api/judgments/submit", json={**SAME_DRUG, "reason_code": "same_id", "seconds": 40})
    atlas.subs[-1]["seconds"] = 40
    atlas.labels = lambda **p: [
        {"item_id": 1, "agree": True, "answers": [{"labeler": pa, "answer": "same", "seconds": 10, "correct": True}, {"labeler": pb, "answer": "same", "seconds": 20}]},
        {"item_id": 2, "agree": False, "answers": [{"labeler": pa, "answer": "same", "seconds": 30, "correct": False}, {"labeler": pb, "answer": "different", "seconds": 5}]},
        {"item_id": 3, "agree": None, "answers": [{"labeler": pa, "answer": "same", "seconds": 50}]},
    ] if p.get("labeler") == pa else []
    got = {p["name"]: p for p in people["张老师"].get("/api/judgments/group/people").json()["people"]}
    a = got["甲同学"]
    assert a["median_seconds"] == 35 and a["known_n"] == 2 and a["known_correct_pct"] == 50 and a["agree_n"] == 2 and a["agree_pct"] == 50
    assert got["乙同学"]["median_seconds"] is None and got["乙同学"]["agree_pct"] is None


def test_the_trail_shows_names_to_a_teacher_only(world, monkeypatch):
    atlas, ids, people = world
    pa, pt = ids["甲同学"][0], ids["张老师"][0]
    row = {"judgment_id": 5, "kind": "same_drug", "by": pt, "at": "t", "submitted_by": pa, "submitted_at": "2026-12-02T01:00:00Z", "decided_by": pt, "decided_at": "2026-12-02T02:00:00Z"}
    monkeypatch.setattr(atlas, "judgments_trail", lambda **p: {"rows": [dict(row)], "next": None}, raising=False)
    got = people["张老师"].get("/api/judgments/trail").json()["rows"][0]
    assert (got["submitted_by_name"], got["decided_by_name"], got["submitted_at"], got["decided_at"]) == ("甲同学", "张老师", row["submitted_at"], row["decided_at"])
    plain = people["reviewer1"].get("/api/judgments/trail").json()["rows"][0]
    assert "submitted_by_name" not in plain and plain["submitted_by"] == pa
    assert people["甲同学"].get("/api/judgments/trail").status_code == 403


def test_export_card_drugs_collects_trial_drugs_and_writes_the_file_whole(world, tmp_path, monkeypatch):
    from bioradar import card_drugs

    class Atlas2:
        def trial(self, nct):
            return {"drugs": [{"object_id": "drug:name:aspirin"}], "test_drugs": [{"object_id": "drug:name:aspirin"}, {"object_id": "drug:name:cisplatin"}]}

        def object_search(self, q):
            return {"exact": {"ref": "drug:name:saifa"}} if q == "塞伐艾替尼片" else {"exact": None}

    monkeypatch.setattr(card_drugs, "signal_keys", lambda: [
        ("S1", "NCT07028268", {}),
        ("S2", "regulatory:cde_list:conditional:x", {"title": "附条件批准上市品种：塞伐艾替尼片（Bayer）"}),
        ("S2", "regulatory:cde_list:conditional:y", {"title": "没有冒号"}),
        ("B1", "drug:name:x", {}),
    ])
    got = card_drugs.collect(Atlas2())
    assert got["drugs"] == ["drug:name:aspirin", "drug:name:cisplatin", "drug:name:saifa", "drug:name:x"] and got["skipped"] == 1
    out = tmp_path / "sub" / "card_drugs.txt"
    card_drugs.write(got["drugs"], out)
    assert out.read_text(encoding="utf-8").splitlines() == got["drugs"] and not list(out.parent.glob("*.tmp"))


def test_atlas_refusal_of_the_case_space_hyphen_reason_reaches_the_student_as_422(world, monkeypatch):
    from bioradar.adapters.atlas import AtlasError

    atlas, ids, people = world

    def refuse(body, by):
        raise AtlasError("http_422", json.dumps({"detail": {"error": "reason_mismatch", "message": "这两个写法去掉大小写、空格、连字符后并不相同，不能选这条"}}))

    monkeypatch.setattr(atlas, "submission_create", refuse)
    got = people["甲同学"].post("/api/judgments/submit", json={**SAME_DRUG, "reason_code": "case_space_hyphen"})
    assert got.status_code == 422 and "并不相同" in got.json()["detail"]


def _mixed_rows(drugs=7, countries=7):
    rows = [
        {"kind": "same_drug", "object": {"id": f"drug:a{i}", "name": f"d{i}"}, "other": {"id": f"drug:b{i}", "name": f"e{i}"}, "reason": "r", "trials": 50 - i, "ncts": ["NCT1"]}
        for i in range(drugs)
    ]
    rows += [{"kind": "country", "object": {"id": f"org:c{i}", "name": f"c{i}"}, "other": None, "reason": "r", "trials": 90 - i, "ncts": ["NCT2"]} for i in range(countries)]
    return {"counts": {}, "rows": rows}


def _names(got):
    return sorted(r["object"]["name"] for r in got["rows"])


def test_a_student_holds_five_drug_and_five_country_taking_turns(world, monkeypatch):
    atlas, ids, people = world
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: _mixed_rows()), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    assert got["assigned"] == 10
    assert [n for n in _names(got) if n.startswith("d")] == [f"d{i}" for i in range(5)]  # five drug, the best ones
    assert [n for n in _names(got) if n.startswith("c")] == [f"c{i}" for i in range(5)]  # five country, the best ones
    assert [(c[0], c[1]["want"]) for c in atlas.calls if c[0] == "claim"] == [("claim", 5), ("claim", 5)]


def test_the_short_side_is_made_up_from_the_other(world, monkeypatch):
    atlas, ids, people = world
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: _mixed_rows(drugs=2, countries=12)), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    names = _names(got)
    assert got["assigned"] == 10 and sum(n.startswith("d") for n in names) == 2 and sum(n.startswith("c") for n in names) == 8
    atlas.assign.clear()
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: _mixed_rows(drugs=12, countries=0)), raising=False)
    assert people["乙同学"].get("/api/judgments/pending?limit=50").json()["assigned"] == 10  # the country side has none: all ten are drug


def test_new_handouts_follow_the_halves_and_what_was_handed_out_stays(world, monkeypatch):
    atlas, ids, people = world
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: _mixed_rows(drugs=20, countries=20)), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    pid = ids["甲同学"][0]
    old = [f"same_drug|drug:a{i}|drug:b{i}" for i in range(8)] + ["country||org:c0", "country||org:c1"]  # handed out the old way: eight drug, two country
    for k in old:
        atlas.assign[("judgment", k)] = [pid]
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    assert got["assigned"] == 10 and not [c for c in atlas.calls if c[0] == "claim"]  # already ten held: nothing more is given, nothing taken back
    assert all(("judgment", k) in atlas.assign for k in old)
    for k in old[:6]:  # six are decided: four open (two drug, two country): the next ones fill the halves, taking turns
        atlas.submissions_done = None
    atlas.subs.extend({"id": 100 + i, "kind": k.split("|")[0], "object_id": k.split("|")[1] or k.split("|")[2], "other_id": (k.split("|")[2] or None) if k.split("|")[1] else None, "submitter": pid, "group_id": ids["甲同学"][1], "status": "pending_teacher"} for i, k in enumerate(old[:6]))
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    names = _names(got)
    assert got["assigned"] == 16 and got["done"] == 6  # open: drug 2, country 2 -> the halves want 3 and 3, six more
    assert sum(n.startswith("d") for n in names) == 8 + 3 and sum(n.startswith("c") for n in names) == 2 + 3


def test_country_same_drug_links_and_r7_are_handed_to_a_student_same_company_is_not(world, monkeypatch):
    atlas, ids, people = world
    rows = _mixed_rows(drugs=3, countries=3)["rows"]
    rows += [{"kind": "same_company", "object": {"id": "org:k1", "name": "k1"}, "other": {"id": "org:k2", "name": "k2"}, "reason": "r", "trials": 99, "ncts": ["NCT3"]}]
    rows += [{"kind": "not_drug_name", "object": {"id": f"drug:n{i}", "name": f"n{i}"}, "other": None, "reason": "r", "trials": 99, "ncts": ["NCT4"]} for i in range(20)]
    rows += [{"kind": "drug_link", "object": {"id": "drug:l1", "name": "l1"}, "other": None, "reason": "r", "trials": 99, "ncts": ["NCT5"], "tier": 0}]
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: {"counts": {}, "rows": rows}), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    assert got["assigned"] == 10 and _names(got)[:7] == ["c0", "c1", "c2", "d0", "d1", "d2", "l1"] and sum(n.startswith("n") for n in _names(got)) == 3  # spellings to link join the drug side (tier 0); R7 rows make up the rest, after them
    assert {r["kind"] for r in people["张老师"].get("/api/judgments/pending?limit=200").json()["rows"]} >= {"same_company", "not_drug_name", "drug_link"}  # teachers see all


def _links(n, tier):
    return [{"kind": "drug_link", "object": {"id": f"drug:t{tier}x{i}", "name": f"t{tier}x{i}"}, "other": None, "reason": "r", "trials": 90 - i, "ncts": ["NCT9"], "tier": tier, "follow_n": 1} for i in range(n)]


def test_m69_links_come_in_tier_order_with_candidates_and_tiers_zero_to_three(world, monkeypatch):
    atlas, ids, people = world
    rows = _links(8, 1) + _links(8, 0) + _links(4, 2) + _links(4, 3) + _links(4, 4)
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: {"counts": {}, "rows": rows}), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    names = sorted(r["object"]["name"] for r in got["rows"])
    assert got["assigned"] == 10 and names == sorted([f"t0x{i}" for i in range(8)] + ["t1x0", "t1x1"])  # all of tier 0 first, then the best of tier 1''
    # the tiers go on one after the other: 1 (rest), then 2, then 3; tier 4 never
    every = set()
    for i in range(6):
        w = people["甲同学"]
        for r in w.get("/api/judgments/pending?limit=50").json()["rows"]:
            w.post("/api/judgments/submit", json={"kind": "drug_link", "payload": {"drug": r["object"]["id"]}, "note": "x", "choice": "unsure"})
            every.add(r["object"]["name"])
    assert {"t2x0", "t3x0"} <= every and not any(n.startswith("t4") for n in every)
    assert all(r["candidates"][0]["anchor"] == "skeleton:CHEMBL1" and r["follow_n"] == 2 for r in got["rows"])
    asked = [c[1] for c in atlas.calls if c[0] == "drug_links"][0]
    assert sorted(asked) == sorted(f"drug:{n}" for n in names)  # one call to Atlas for the page
    second = {r["object"]["name"] for r in people["乙同学"].get("/api/judgments/pending?limit=50").json()["rows"]}
    assert {f"t0x{i}" for i in range(8)} <= second  # each goes to two people


def test_a_link_without_a_usable_candidate_is_left_out_of_the_page(world, monkeypatch):
    atlas, ids, people = world
    rows = _links(1, 0)
    rows[0]["object"] = {"id": "drug:nocand", "name": "nocand"}
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: {"counts": {}, "rows": rows}), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    assert people["甲同学"].get("/api/judgments/pending").json()["rows"] == []


def test_a_student_submits_a_link_and_the_teacher_sees_the_candidate_picked(world):
    atlas, ids, people = world
    link = {"kind": "drug_link", "payload": {"drug": "drug:t0x0", "anchor": "skeleton:CHEMBL1"}, "note": "去掉剂量就是它", "reason_code": "salt_form", "seconds": 9}
    got = people["甲同学"].post("/api/judgments/submit", json=link)
    assert got.status_code == 200
    sent = [c[1] for c in atlas.calls if c[0] == "create"][-1]
    assert (sent["kind"], sent["object_id"], sent["other_id"], sent["submitter"]) == ("drug_link", "drug:t0x0", None, ids["甲同学"][0])
    assert sent["payload"]["anchor"] == "skeleton:CHEMBL1" and "verdict" not in sent["payload"]
    opinion = {"kind": "drug_link", "payload": {"drug": "drug:t0x1", "suggested_name": "另一个药"}, "note": "都不对", "choice": "none_of_these"}
    assert people["甲同学"].post("/api/judgments/submit", json=opinion).status_code == 200
    assert [c[1]["choice"] for c in atlas.calls if c[0] == "create"][-1] == "none_of_these"
    assert people["甲同学"].post("/api/judgments/submit", json={**opinion, "choice": "maybe"}).status_code == 422
    assert people["乙同学"].post("/api/judgments/submit", json={**link, "kind": "same_drug"}).status_code == 422  # the body must fit the kind
    rows = people["张老师"].get("/api/judgments/group/submissions").json()["rows"]
    assert {r["verdict"] for r in rows} >= {"none_of_these"} and all(r["kind"] == "drug_link" for r in rows)


def test_a_list_longer_than_atlas_cuts_still_hands_out_every_kind(world, monkeypatch):
    """Atlas answers 2000 rows when no kind is asked; the long not-yet-a-drug-name list used to fill them and no spelling to link reached a student."""
    atlas, ids, people = world
    rows = [{"kind": "not_drug_name", "object": {"id": f"drug:n{i}", "name": f"n{i}"}, "other": None, "reason": "r", "trials": 5, "ncts": ["NCT1"]} for i in range(2100)]
    rows += [{"kind": "country", "object": {"id": f"org:c{i}", "name": f"c{i}"}, "other": None, "reason": "r", "trials": 90 - i, "ncts": ["NCT2"]} for i in range(12)]
    rows += _links(12, 0)
    asked = []

    def pending(kind=None):  # the way Atlas cuts: everything together stops at 2000 rows; one kind comes whole
        asked.append(kind)
        got = rows if kind is None else [r for r in rows if r["kind"] == kind]
        return {"counts": {"total": len(rows)}, "rows": got[:2000]}

    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(pending), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    kinds = sorted({r["kind"] for r in got["rows"]})
    assert kinds == ["country", "drug_link"] and got["assigned"] == 10  # five of each; the list that is far past 2000 rows does not crowd them out
    assert None not in asked and set(asked) == {"country", "same_drug", "drug_link", "not_drug_name"}


# ---- M69 part two: teacher-only rows, R7 ---------------------------------------------------------------


def _teacher_only(n, tier=2):
    return [{**r, "teacher_only": True} for r in _links(n, tier)]


def test_teacher_only_rows_never_reach_a_student(world, monkeypatch):
    atlas, ids, people = world
    rows = _links(3, 0) + [{**r, "object": {"id": f"drug:code{i}", "name": f"code{i}"}} for i, r in enumerate(_teacher_only(12, 1))]
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: {"counts": {}, "rows": [r for r in rows if kind in (None, r["kind"])]}), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    assert sorted(r["object"]["name"] for r in got["rows"]) == ["t0x0", "t0x1", "t0x2"]
    kinds = {r["object"]["id"] for r in people["张老师"].get("/api/judgments/pending?kind=drug_link&limit=50").json()["rows"]}
    assert kinds == {f"drug:code{i}" for i in range(12)}  # the teacher's list is those only


def test_r7_rows_are_handed_to_students_after_every_link_and_a_student_can_submit_one(world, monkeypatch):
    atlas, ids, people = world
    r7 = [{"kind": "not_drug_name", "object": {"id": f"drug:n{i}", "name": f"n{i}"}, "other": None, "reason": "r", "trials": 99, "ncts": ["NCT4"]} for i in range(30)]
    rows = _links(3, 3) + _links(2, 0) + r7
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: {"counts": {}, "rows": [r for r in rows if kind in (None, r["kind"])]}), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    got = people["甲同学"].get("/api/judgments/pending?limit=50").json()
    names = [r["object"]["name"] for r in got["rows"]]
    assert got["assigned"] == 10 and sum(n.startswith("t") for n in names) == 5 and sum(n.startswith("n") for n in names) == 5  # all five links first, R7 does not jump ahead
    sub = {"kind": "not_drug_name", "payload": {"drug": "drug:n0"}, "note": "是药", "choice": "is_drug"}
    assert people["甲同学"].post("/api/judgments/submit", json=sub).status_code == 200
    sent = [c[1] for c in atlas.calls if c[0] == "create"][-1]
    assert (sent["kind"], sent["object_id"], sent["choice"]) == ("not_drug_name", "drug:n0", "is_drug")
    assert people["甲同学"].post("/api/judgments/submit", json={**sub, "choice": "not_drug", "reason_code": "arm"}).status_code == 200
    assert people["甲同学"].post("/api/judgments/submit", json={**sub, "choice": None}).status_code == 422
    assert people["甲同学"].post("/api/judgments/submit", json={**sub, "choice": "none_of_these"}).status_code == 422
    assert people["甲同学"].post("/api/judgments/submit", json={"kind": "drug_link", "payload": {"drug": "drug:t0x0"}, "note": "x", "choice": "is_drug"}).status_code == 422


def test_a_teacher_submits_a_teacher_only_row_and_cannot_approve_it_herself(world, monkeypatch):
    atlas, ids, people = world
    rows = [{**r, "object": {"id": f"drug:code{i}", "name": f"code{i}"}} for i, r in enumerate(_teacher_only(3, 2))] + _links(1, 0)
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: {"counts": {}, "rows": [r for r in rows if kind in (None, r["kind"])]}), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    t, other = people["张老师"], people["admin"]
    mine = lambda: t.get("/api/judgments/pending?kind=drug_link&limit=50").json()  # noqa: E731
    assert mine()["counts"] == {"teacher_only": 3}
    link = {"kind": "drug_link", "payload": {"drug": "drug:code0", "anchor": "skeleton:CHEMBL1"}, "note": "代号对上", "reason_code": "salt_form"}
    assert t.post("/api/judgments/submit", json=link).status_code == 200
    assert [c[1]["submitter"] for c in atlas.calls if c[0] == "create"][-1] == ids["张老师"][0]
    assert mine()["counts"] == {"teacher_only": 2}  # sent in: off her list
    # a row that is not teacher-only, or another kind, is not for a teacher to send
    assert t.post("/api/judgments/submit", json={**link, "payload": {"drug": "drug:t0x0", "anchor": "skeleton:CHEMBL1"}}).status_code == 403
    assert t.post("/api/judgments/submit", json=COUNTRY).status_code == 403
    sid = atlas.subs[-1]["id"]
    assert t.post(f"/api/judgments/group/{sid}/approve").status_code == 403  # not her own
    assert atlas.subs[-1]["status"] == "pending_teacher"
    assert other.post(f"/api/judgments/group/{sid}/approve").status_code == 200  # an admin (or another teacher of the group) can
    assert atlas.subs[-1]["status"] == "approved" and atlas.subs[-1]["decided_by"] == ids["admin"][0]
    assert mine()["counts"] == {"teacher_only": 2}  # approved: still off her list
    atlas.subs[-1]["judgment_revoked"] = True  # the judgment was revoked afterwards (Atlas says so on the row)
    assert mine()["counts"] == {"teacher_only": 3}  # back on her list, to be judged again


def test_every_r7_row_reaches_the_hand_out_no_first_n_cut(world, monkeypatch):
    """The R7 list was once cut to its first 1000 rows; product 12-02: what is handed on must equal what the database holds."""
    atlas, ids, people = world
    r7 = [{"kind": "not_drug_name", "object": {"id": f"drug:n{i}", "name": f"n{i}"}, "other": None, "reason": "r", "trials": 3, "ncts": ["NCT4"]} for i in range(1500)]
    rows = _links(2, 0) + r7
    monkeypatch.setattr(atlas, "judgments_pending", atlas_filters(lambda kind=None: {"counts": {}, "rows": [r for r in rows if kind in (None, r["kind"])]}), raising=False)
    monkeypatch.setattr("bioradar.judgments.impact_counts", lambda ncts, week: ({}, {}))
    from bioradar import judgments_api as JA

    seen = {}

    def top_up(a, user, ranked, mine, done):
        seen["ranked"] = ranked
        return mine

    monkeypatch.setattr(JA, "_top_up", top_up)
    people["甲同学"].get("/api/judgments/pending?limit=50")
    kinds = [r["kind"] for r in seen["ranked"]]
    assert kinds.count("not_drug_name") == 1500 and kinds.count("drug_link") == 2


def test_drug_links_asks_atlas_in_batches_of_twenty_and_keeps_every_row(monkeypatch):
    """A teacher's page has 36 spellings; Atlas answers 20 a call, and everything after the 20th used to be dropped."""
    from bioradar.adapters.atlas import Atlas

    calls = []

    def fake(self, method, path, params=None, **kw):
        ids = params["objects"].split(",")
        calls.append(len(ids))
        return {"rows": [{"object_id": i, "ok": True, "candidates": []} for i in ids]}

    monkeypatch.setattr(Atlas, "_call", fake)
    a = Atlas.__new__(Atlas)
    got = a.drug_links([f"drug:x{i}" for i in range(36)])
    assert [r["object_id"] for r in got] == [f"drug:x{i}" for i in range(36)] and calls == [20, 16]
