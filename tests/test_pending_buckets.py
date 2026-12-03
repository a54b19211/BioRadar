"""待判列表按档、按认药档、按 43 家标筛；整池计数（两条等式）原样透出、筛选和翻页不改它，老师筛到研发代号时也不归零；学生不给总数。
SQLite 临时文件 + 假 Atlas，不连库。"""
from test_review import world  # noqa: F401  (fixtures)

TALLY = {"total": 6, "actionable": 4, "held": 2,
         "by_bucket": {"student_ready": 3, "teacher_only": 1, "teacher_ready": 0, "held_tier4": 2},
         "equations": {"total": {"text": "总数 6 ＝ 可判 4 ＋ 不发给学生的 2", "ok": True}, "kinds": {"text": "各类可判 2 ＋ 0 ＋ 0 ＋ 0 ＋ 2 ＝ 可判 4", "ok": True}}}


def r(kind, i, bucket, tier=None, tag=None, **kw):
    out = {"kind": kind, "object": {"id": f"drug:dev_code:{kind}{i}" if kind == "drug_link" else f"org:registry_name:c{i}", "name": f"N{i}"},
           "other": None, "reason": "x", "trials": 1, "ncts": [], "bucket": bucket, "priority_tags": [tag] if tag else [], **kw}
    if tier is not None:
        out["tier"] = tier
    return out


ROWS = [r("country", 1, "student_ready"), r("country", 2, "student_ready", tag={"tag": "key43", "level": "事实", "company": "某公司"}),
        r("drug_link", 3, "student_ready", 0), r("drug_link", 4, "teacher_only", 2, teacher_only=True),
        r("drug_link", 5, "held_tier4", 4), r("drug_link", 6, "held_tier4", 4, tag={"tag": "key43", "level": "候选", "company": "某公司"})]


def pending(kind=None, audience=None):
    rows = [x for x in ROWS if kind in (None, x["kind"])]
    if audience == "teacher_only":
        rows = [x for x in rows if x.get("teacher_only")]
    if audience == "student":
        rows = [x for x in rows if x["bucket"] == "student_ready"]
    return {"counts": {"country": 2, "drug_link": 4}, "rows": rows, "audience": audience, "tally": TALLY}


def test_teacher_filters_by_bucket_tier_and_key43_and_keeps_the_whole_tally(world):
    atlas, ids, people = world
    atlas.judgments_pending = pending
    t = people["张老师"]
    got = t.get("/api/judgments/pending", params={"bucket": "held_tier4"}).json()
    assert {x["object"]["name"] for x in got["rows"]} == {"N5", "N6"} and got["tally"] == TALLY
    assert {x["object"]["name"] for x in t.get("/api/judgments/pending", params={"bucket": "key43"}).json()["rows"]} == {"N2", "N6"}
    assert [x["object"]["name"] for x in t.get("/api/judgments/pending", params={"kind": "drug_link", "tier": 4}).json()["rows"]] == ["N5", "N6"]
    page = t.get("/api/judgments/pending", params={"limit": 1}).json()
    assert len(page["rows"]) == 1 and page["tally"]["equations"]["total"]["ok"] is True and page["tally"]["total"] == 6
    assert t.get("/api/judgments/pending", params={"bucket": "nope"}).status_code == 422
    assert t.get("/api/judgments/pending", params={"tier": 5}).status_code == 422


def test_teacher_code_list_does_not_zero_the_totals(world):
    atlas, ids, people = world
    atlas.judgments_pending = pending
    got = people["张老师"].get("/api/judgments/pending", params={"kind": "drug_link"}).json()
    assert [x["object"]["name"] for x in got["rows"]] == ["N4"]
    assert got["tally"]["total"] == 6 and got["counts"]["teacher_only"] == 1 and got["counts"]["held_tier4"] == 2


def test_students_get_no_totals(world):
    atlas, ids, people = world
    atlas.judgments_pending = pending
    got = people["甲同学"].get("/api/judgments/pending", params={"bucket": "held_tier4"})
    assert got.status_code == 200 and "tally" not in got.json()
    assert all(x["object"]["name"] not in ("N5", "N6") for x in got.json()["rows"])  # 不发给学生的，学生拿不到
