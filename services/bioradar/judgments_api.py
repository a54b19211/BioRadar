"""The people's routes for judgments (M60). Reads: any signed-in person. Writes: reviewer or admin; the person's name is
the one that signed in (never from the body). Atlas does the writing and keeps the record; the radar then follows up
(judgments.py). Nothing here is on the public gateway's allow-list, so the public port cannot reach any of it."""

import json
import re
import time
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from bioradar import judgments
from bioradar.adapters.atlas import Atlas, AtlasError
from bioradar.config import settings

read_router = APIRouter(prefix="/api/judgments")
PUBLIC_ID = re.compile(r"^u[0-9a-f]{6}$")
TEST_PERIOD = "内网测试期"  # shown to a teacher in place of the name on a record made before accounts existed
write_router = APIRouter(prefix="/api/judgments")


def _require(role: str):
    from bioradar import app as app_module  # late: app imports this module

    return app_module.require(role)


class CountryBody(BaseModel):
    org_id: str = Field(min_length=5, max_length=300)
    country: str = Field(min_length=2, max_length=2)
    province: str = Field("", max_length=40)
    city: str = Field("", max_length=40)
    note: str = Field(min_length=1, max_length=500)
    expect_claim_id: int | None = None


class SameDrugBody(BaseModel):
    drug_a: str = Field(min_length=5, max_length=300)
    drug_b: str = Field(min_length=5, max_length=300)
    verdict: str = Field(pattern="^(same|different)$")
    keep: str | None = Field(None, max_length=300)
    note: str = Field(min_length=1, max_length=500)
    expect_claim_id: int | None = None


class SameCompanyBody(BaseModel):
    org_a: str = Field(min_length=5, max_length=300)
    org_b: str = Field(min_length=5, max_length=300)
    verdict: str = Field(pattern="^(same|different|subsidiary)$")
    keep: str | None = Field(None, max_length=300)
    parent: str | None = Field(None, max_length=300)
    note: str = Field(min_length=1, max_length=500)
    expect_claim_id: int | None = None


class DrugLinkBody(BaseModel):
    """M69: a student's answer on one spelling: pick a candidate (anchor), or none of them / not a drug name / unsure (no anchor, only an opinion)."""

    drug: str = Field(min_length=5, max_length=300)
    anchor: str | None = Field(None, max_length=300)
    suggested_name: str | None = Field(None, max_length=120)
    note: str = Field(min_length=1, max_length=500)
    expect_claim_id: int | None = None


class NotDrugNameBody(BaseModel):
    """M69 R7: is this spelling a drug name at all. The answer is the choice (is_drug / not_drug / unsure / insufficient), not a field here."""

    drug: str = Field(min_length=5, max_length=300)
    note: str = Field(min_length=1, max_length=500)
    expect_claim_id: int | None = None


class RevokeBody(BaseModel):
    judgment_id: int = Field(ge=1)
    note: str = Field(min_length=1, max_length=500)


def atlas() -> Atlas:
    return Atlas(settings())


def _atlas_error(exc: AtlasError):
    """Atlas's own refusal (a 4xx with a plain message) goes through; anything else is "unavailable"."""
    code = str(exc.code)
    if code.startswith("http_4"):
        text = str(exc).split(": ", 1)[-1]
        try:
            detail = json.loads(text).get("detail", {})
            message = detail.get("message") if isinstance(detail, dict) else str(detail)
        except ValueError:
            message = None
        raise HTTPException(int(code[5:]), message or "没有改动") from None
    raise HTTPException(503, "对象册暂时不可用，没有改动") from None


def _clear_numbers():
    """The data-holdings numbers are shared for a minute; a judgment changes them, so the next page reads fresh."""
    try:
        from bioradar.inventory import source

        source.CACHE.clear()
    except Exception:  # noqa: BLE001
        pass


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except AtlasError as exc:
        _atlas_error(exc)


@write_router.post("/country")
def post_country(body: CountryBody, user=Depends(_require("reviewer"))):
    out = _call(atlas().judge, "country", body.model_dump(), user.name)
    _clear_numbers()
    jid, affected = out["judgment_id"], out["affected"]
    if out["before"]["china"] != out["after"]["china"] and affected["trials_n"]:
        judgments.start_follow(jid, body.org_id, affected["trials"])
        follow = {"state": "running"}
    else:
        follow = judgments.note_no_follow(jid, "country", body.org_id)
    return {**out, "follow": follow}


@write_router.post("/same-drug")
def post_same_drug(body: SameDrugBody, user=Depends(_require("reviewer"))):
    out = _call(atlas().judge, "same-drug", body.model_dump(), user.name)
    _clear_numbers()
    return {
        **out,
        "follow": judgments.note_no_follow(out["judgment_id"], "same_drug", out["affected"]["object_id"]),
    }


@write_router.post("/same-company")
def post_same_company(body: SameCompanyBody, user=Depends(_require("reviewer"))):
    out = _call(atlas().judge, "same-company", body.model_dump(), user.name)
    _clear_numbers()
    return {
        **out,
        "follow": judgments.note_no_follow(out["judgment_id"], "same_company", out["affected"]["object_id"]),
    }


@write_router.post("/revoke")
def post_revoke(body: RevokeBody, user=Depends(_require("reviewer"))):
    out = _call(atlas().judge, "revoke", body.model_dump(), user.name)
    _clear_numbers()
    if out["affected"]["scope"] == "org" and out.get("china_changed") and out["affected"]["trials"]:
        judgments.start_follow(out["judgment_id"], out["affected"]["object_id"], out["affected"]["trials"])
        follow = {"state": "running"}
    else:
        follow = judgments.note_no_follow(out["judgment_id"], "revoke", out["affected"]["object_id"])
    return {**out, "follow": follow}


# Atlas decides what may go to a student (audience=student: tiers 0-3 of the drug list, nothing teacher-only); the radar no longer filters.
# What goes into a student's handout: a company's country, the same-drug pair, a spelling to link to a drug (drug_link) and "is it a drug name" (not_drug_name, R7).
# Same-company has no judgment a student can make and send here yet, so it is not handed out.
STUDENT_KINDS = ("country", "same_drug", "drug_link", "not_drug_name")
OPEN_TARGET = 10  # a student has this many undecided ones at hand; the next are handed out as these are done


def judgment_key(kind: str, a: str, b: str | None) -> str:
    """The same key Atlas builds (kind, then the two objects in order): one pair is one thing, whichever way round."""
    x, y = sorted((a, b or ""))
    return f"{kind}|{x}|{y}"


def _row_key(r: dict) -> str:
    return judgment_key(r["kind"], r["object"]["id"], (r.get("other") or {}).get("id"))


HALF = OPEN_TARGET // 2


def _side(kind: str) -> str:
    """Two sides share what a student holds: the drug side (same-drug pairs and spellings to link) and the country side."""
    return "drug" if kind in ("same_drug", "drug_link", "not_drug_name") else "country"


def _order(r: dict) -> int:
    """Where a row of the drug side stands in the hand-out: the same-drug pair first, then the spellings to link tier 0 to 3, then R7 (it has no tier,
    and a default of 0 would put all of it ahead of everything). A country row counts as 0 (it is on the other side, never compared with these)."""
    if r["kind"] == "same_drug":
        return -1
    if r["kind"] == "not_drug_name":
        return 9
    return r.get("tier", 0) if r["kind"] == "drug_link" else 0


def _top_up(a, user, ranked: list, mine: set, done: set) -> set:
    """Hand out more so the student holds OPEN_TARGET undecided: half from each side, the sides taking turns (drug, then
    country); inside the drug side the tiers go first-to-last. A side that has not enough is made up from the other.
    Only what is handed out from now on changes; what was handed out stays."""
    side_of = {_row_key(r): _side(r["kind"]) for r in ranked}
    held = {"drug": 0, "country": 0}
    for k in mine - done:
        held[side_of.get(k, _side(k.split("|", 1)[0]))] += 1

    def pool(side: str | None) -> list:
        rows = [r for r in ranked if _row_key(r) not in mine and (side is None or _side(r["kind"]) == side)]
        if side in ("drug", None):  # stable: the importance order holds inside a tier; a country row has no tier and counts as 0
            rows.sort(key=lambda r: _order(r) if _side(r["kind"]) == "drug" else 0)
        # the whole pool: the adapter sends it to Atlas a few hundred at a time until enough are handed out (once only the first 300 were asked)
        return [{"key": _row_key(r), "object_id": r["object"]["id"], "other_id": (r.get("other") or {}).get("id")} for r in rows]

    for side in ("drug", "country"):
        want = min(HALF - held[side], OPEN_TARGET - len(mine - done))  # never more than ten held, whatever the halves say
        cands = pool(side)
        if want > 0 and cands:
            mine = set(_call(a.claim, "judgment", user.public_id, user.group_id, want, cands)["keys"])
    short = OPEN_TARGET - len(mine - done)
    if short > 0 and (cands := pool(None)):
        mine = set(_call(a.claim, "judgment", user.public_id, user.group_id, short, cands)["keys"])
    return mine


def _with_candidates(a, rows: list) -> list:
    """A spelling to link goes to the student with its candidates (each says where it comes from and carries a card), the same-spelling count
    and which reasons cannot hold. One call to Atlas for the page; a spelling Atlas has no usable candidate for is left out (it should not have been handed out)."""
    ids = [r["object"]["id"] for r in rows if r["kind"] == "drug_link"]
    if not ids:
        return rows
    got = {x["object_id"]: x for x in _call(a.drug_links, ids)}
    out = []
    for r in rows:
        if r["kind"] != "drug_link":
            out.append(r)
        elif (x := got.get(r["object"]["id"])) and x.get("ok"):
            out.append({**r, "candidates": x["candidates"], "follow_n": x.get("follow_n", 0)})
    return out


PENDING_TTL = 30  # seconds the per-kind lists Atlas gave are kept (each takes a second or two to build)
_pending_cache: dict = {}


def _pending_of(kind: str, audience: str | None = None) -> dict:
    """One kind's whole list for whom (audience) as Atlas filtered it, kept for PENDING_TTL seconds (shared by the student hand-out and the
    teacher's list). Atlas does the filtering (T1-03): the radar asks for "what may go to a student" or "what only a teacher judges" and is
    given exactly that, read to the end; an answer not filtered for the audience asked is refused rather than handed out."""
    hit = _pending_cache.get((kind, audience))
    if hit and PENDING_TTL and time.monotonic() - hit[0] < PENDING_TTL:
        return hit[1]
    got = _call(atlas().judgments_pending, kind, audience)
    if audience and got.get("audience") != audience:
        raise HTTPException(503, "对象册还没按给谁筛清单，没有分条")
    _pending_cache[(kind, audience)] = (time.monotonic(), got)
    return got


def _student_pending() -> dict:
    """What a student is handed from: per kind a student can act on, the whole list Atlas filtered for students (the first four tiers of the
    drug list, nothing only a teacher judges). The R7 rows are ranked without their trials, see _student_page."""
    rows, counts = [], {}
    for kind in STUDENT_KINDS:
        got = _pending_of(kind, "student")
        counts = counts or got.get("counts", {})
        rows += [r for r in got["rows"] if r["kind"] == kind]
    return {"counts": counts, "rows": rows}


def _teacher_only_rows() -> list:
    return [r for r in _pending_of("drug_link", "teacher_only")["rows"] if r["kind"] == "drug_link"]  # all of them, whatever the tier


def teacher_only_keys() -> set[str]:
    """The spelling keys Atlas marks teacher_only (any tier): what a teacher may submit."""
    return {_row_key(r) for r in _teacher_only_rows()}


def _teacher_page(user, offset: int, limit: int) -> dict:
    """A teacher's own list of the teacher-only spellings (development codes): the ones in tiers 0-3 that nobody of the group has sent in yet (waiting or approved),
    ranked like the students', with the candidates. A teacher gets them through the same submit and approve as a student's, and another account approves."""
    rows = _teacher_only_rows()
    taken = {
        judgment_key(r["kind"], r["object_id"], r.get("other_id"))
        for r in _call(atlas().submissions, group_id=user.group_id if user.role == "teacher" else None)
        if r.get("status") == "pending_teacher" or (r.get("status") == "approved" and not r.get("judgment_revoked"))  # approved, then revoked: open again
    }
    rows = [r for r in rows if _row_key(r) not in taken]
    ranked = judgments.ranked({"counts": {}, "rows": rows}, offset=0, limit=max(len(rows), 1))["rows"]
    ranked.sort(key=_order)  # stable: the importance order holds inside a tier
    page = ranked[offset : offset + limit]
    if page and user.role == "teacher":  # what a teacher sees is handed to that teacher, so the submit is accepted (a student's hand-out works the same way)
        cands = [{"key": _row_key(r), "object_id": r["object"]["id"], "other_id": None} for r in page]
        _call(atlas().claim, "judgment", user.public_id, user.group_id, len(cands), cands)
    shown = _with_candidates(atlas(), page)
    whole = _whole_tally()
    return {"counts": {**(whole or {}).get("by_bucket", {}), "teacher_only": len(rows)}, "rows": shown,
            "next": offset + limit if offset + limit < len(ranked) else None, **({"tally": whole} if whole else {})}


def _whole_tally() -> dict | None:
    """整池的计数（Atlas 算好的，带两条等式）：老师筛到研发代号时顶部总数不归零。取不到就不给，不拦清单。"""
    try:
        return _pending_of(None).get("tally")
    except HTTPException:
        return None


BUCKETS = "^(student_ready|teacher_only|teacher_ready|held_tier4|key43)$"


def _bucketed(got: dict, bucket: str | None, tier: int | None) -> dict:
    """按档（Atlas 给每行标的 bucket；key43＝带 43 家重点企业标的）和认药档筛，计数照整池给。"""
    rows = got["rows"]
    if bucket == "key43":
        rows = [r for r in rows if any(t.get("tag") == "key43" for t in r.get("priority_tags") or [])]
    elif bucket:
        rows = [r for r in rows if r.get("bucket") == bucket]
    if tier is not None:
        rows = [r for r in rows if r["kind"] == "drug_link" and r.get("tier", 0) == tier]
    return {**got, "rows": rows}


URL = re.compile(r"https?://[^\s)）]+")
# What a student's list card says for the kinds other than country: why it needs a person, in a student's words; never the program's
# reasons, internal record names or its pick (product 12-02).
STUDENT_WHY = {
    ("drug_link", 0): "这个写法带了剂量，请判断它是哪个药",
    ("drug_link", 1): "卡片里用到这个写法，请判断它是哪个药",
    ("drug_link", 2): "中国申办方的三期试验用到这个写法，请判断它是哪个药",
    ("drug_link", 3): "监管名单里有这个写法，请判断它是哪个药",
    ("drug_link", None): "请判断这个写法是哪个药",
    ("same_drug", None): "这两个名字可能是同一个药，请对照两边判断",
    ("not_drug_name", None): "请判断这个写法是不是一个药名",
}


def _host(url: str) -> str:
    return re.sub(r"^www\.", "", re.sub(r"^https?://", "", url).split("/")[0])


def _student_row(r: dict) -> dict:
    """What the list card of a student says: the type, the object, one line on why it needs a person, short source labels, the effect count.
    The program's first guess (the country it found, the web hit's name) is not in it: it is shown only after the person has chosen."""
    if r["kind"] != "country":
        out = {k: v for k, v in r.items() if k not in ("reason", "source", "tier_label", "candidate_name", "over_revoked", "subclass")}
        out["reason"] = STUDENT_WHY.get((r["kind"], r.get("tier")), STUDENT_WHY.get((r["kind"], None), ""))
        return out
    urls = URL.findall(r.get("reason") or "")
    out = {k: v for k, v in r.items() if k not in ("reason", "source")}
    out["reason"] = "程序在网上查到出处，等你核" if urls else "程序拿不准这家的国别，等你核"
    out["sources"] = [{"host": _host(u), "url": u} for u in urls]
    return out


def _student_page(pending: dict, user, offset: int, limit: int) -> dict:
    """What a student is given: only the ones handed to this student (each goes to two people at most), of the kinds a
    student can act on, and of the drug list the first four tiers only. No totals. Atlas decides who gets which one and
    skips those with no visible origin on either side."""
    cands = pending["rows"]  # Atlas filtered them for students (kinds, the first four tiers, nothing teacher-only); the whole list, no cut
    main = [r for r in cands if r["kind"] != "not_drug_name"]
    # R7 goes after every link anyway: its rows are ranked by their trial count only, so thousands of them do not make the ranking
    # read the signals of their trials (that cost is why the list was once cut to its first 1000 rows)
    r7 = [{**r, "ncts": []} for r in cands if r["kind"] == "not_drug_name"]
    ranked = judgments.ranked({**pending, "rows": main}, offset=0, limit=max(len(main), 1))["rows"]
    ranked += judgments.ranked({"counts": {}, "rows": r7}, offset=0, limit=len(r7))["rows"] if r7 else []
    a = atlas()
    mine = set(_call(a.assigned, "judgment", user.public_id)["keys"])
    done = {judgment_key(r["kind"], r["object_id"], r.get("other_id")) for r in _call(a.submissions, submitter=user.public_id)}
    mine = _top_up(a, user, ranked, mine, done)
    shown = [_student_row(r) for r in _with_candidates(a, [r for r in ranked if _row_key(r) in mine])]
    more = offset + limit < len(shown)
    return {"counts": {}, "rows": shown[offset : offset + limit], "next": offset + limit if more else None, "assigned": len(mine), "done": len(mine & done)}


@read_router.get("/pending")
def get_pending(
    request: Request,
    kind: str | None = Query(None, pattern="^(country|same_drug|not_drug_name|same_company|drug_link)$"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    bucket: str | None = Query(None, pattern=BUCKETS),
    tier: int | None = Query(None, ge=0, le=4),
):
    from bioradar.app import current_user

    user = current_user(request)
    if user is not None and user.role == "student":
        return _student_page(_student_pending(), user, offset, limit)
    if kind == "drug_link" and user is not None and user.role in ("teacher", "admin") and bucket in (None, "teacher_only") and tier is None:
        return _teacher_page(user, offset, limit)
    got = _pending_of(kind)  # the whole list (all kinds: some 42,000 rows on 12-02), kept PENDING_TTL seconds so the next pages do not read it again
    return judgments.ranked(_bucketed(got, bucket, tier), offset=offset, limit=limit)


def _may_see(request: Request, kind: str, a: str, b: str | None):
    """A student only opens what was handed to this student; any other signed-in account may read."""
    from bioradar.app import current_user

    user = current_user(request)
    if user is None:
        raise HTTPException(401, "请先登录")
    if user.role == "student" and judgment_key(kind, a, b) not in set(_call(atlas().assigned, "judgment", user.public_id)["keys"]):
        raise HTTPException(403, "这一条没有分给你")
    return user


@read_router.get("/panel")
def get_panel(request: Request, kind: str = Query(pattern="^(country|same_drug|same_company|drug_link|not_drug_name)$"), a: str = Query(max_length=300),
              b: str | None = Query(None, max_length=300)):
    """The evidence a person sees before judging one item; no first guess in it."""
    user = _may_see(request, kind, a, b)
    got = _call(atlas().panel, kind, a, b)
    if user.role == "student":  # the program's own reason (R7) is for the teacher; a student judges without it
        got = {**got, "sections": [x for x in got.get("sections", []) if not x.get("teacher_only")]}
    return got


@read_router.get("/initial")
def get_initial(request: Request, kind: str = Query(pattern="^(country|same_drug|same_company|drug_link|not_drug_name)$"), a: str = Query(max_length=300),
                b: str | None = Query(None, max_length=300), answer: str | None = Query(None, min_length=2, max_length=20)):
    """The program's first guess; a student gets it only with an answer (after choosing), and says so back as `shown`."""
    user = _may_see(request, kind, a, b)
    if user.role == "student" and not answer:
        raise HTTPException(422, "先选完再看程序的初判")
    if answer and kind == "country":
        answer = answer.upper()
    return {**_call(atlas().initial, kind, a, b, answer), "shown": True}


@read_router.get("/progress")
def get_progress(request: Request):
    """The four numbers over the list: to judge, waiting for the teacher, approved, rejected; and the state of each handed-out key."""
    from bioradar.app import current_user

    user = current_user(request)
    if user is None or user.role != "student":
        raise HTTPException(403, "只有学生有这个进度")
    a = atlas()
    keys = set(_call(a.assigned, "judgment", user.public_id)["keys"])
    latest: dict[str, str] = {}
    for r in sorted(_call(a.submissions, group_id=user.group_id, submitter=user.public_id), key=lambda x: x["id"]):
        latest[judgment_key(r["kind"], r["object_id"], r.get("other_id"))] = r["status"]
    by_key = {k: latest.get(k, "todo") for k in keys}
    n = Counter(by_key.values())
    return {"todo": n["todo"], "waiting": n["pending_teacher"], "approved": n["approved"], "rejected": n["rejected"], "total": len(keys), "by_key": by_key}


@read_router.get("/trail")
def get_trail(
    request: Request,
    kind: str | None = Query(None, pattern="^(country|same_drug|same_company|link_drug|name_check)$"),  # 认药、是不是药名两类（12-03 补）
    by: str | None = Query(None, max_length=100),
    since: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    cursor: int | None = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=100),
):
    from bioradar.app import current_user as _who

    if getattr(_who(request), "role", None) == "student":
        raise HTTPException(403, "当前账号没有这项权限")
    out = _call(atlas().judgments_trail, kind=kind, by=by, since=since, cursor=cursor, limit=limit)
    follow = judgments.follow_of([r["judgment_id"] for r in out["rows"]])
    from bioradar import db
    from bioradar.app import current_user
    from sqlalchemy import select

    user = current_user(request)
    names = {}
    if user is not None and user.role in ("teacher", "admin"):  # the account numbers become names for the teacher
        with db.session() as s:
            names = {pid: name for pid, name in s.execute(select(db.User.public_id, db.User.name))}
    for r in out["rows"]:
        r["follow"] = follow.get(r["judgment_id"])
        if names:
            r["submitted_by_name"] = names.get(r.get("submitted_by"))
            r["decided_by_name"] = names.get(r.get("decided_by"), TEST_PERIOD)
            if not PUBLIC_ID.match(str(r.get("decided_by", ""))):  # an old record from before accounts: no name shown
                r["decided_by"] = TEST_PERIOD
            if not PUBLIC_ID.match(str(r.get("by", ""))):
                r["by"] = TEST_PERIOD
    return out


@read_router.get("/object/{object_id:path}")
def get_object(object_id: str):
    return _call(atlas().judgments_object, object_id)
