"""Public review routes: students submit judgments and label pairs, teachers decide for their own group, admins see
everything. Nothing here trusts a name or a group from the request: both come from the signed-in account, and
Atlas is only ever given the account number (public_id). Atlas keeps the submissions and labels; this module
checks the role and the group, passes the call on, and puts names back (from the users table) on the way out."""

from typing import Literal

from statistics import median

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from bioradar import db, judgments, judgments_api
from bioradar.app import require, require_any

router = APIRouter(prefix="/api")

STUDENT = Depends(require_any("student"))
STUDENT_OR_TEACHER = Depends(require_any("student", "teacher"))  # only for submit: a teacher sends in the teacher-only spellings (see submit)
TEACHER = Depends(require_any("teacher", "admin"))  # a teacher sees only the own group; an admin sees all
ID_KEYS = ("submitter", "decided_by", "labeler")
STATUS = "^(pending_teacher|approved|rejected)$"
PUBLIC_ID = r"^u[0-9a-f]{6}$"


def _atlas():
    return judgments_api.atlas()


def _call(fn, *args, **kwargs):
    return judgments_api._call(fn, *args, **kwargs)


def _own_group(user: db.User) -> int:
    if user.group_id is None:
        raise HTTPException(403, "账号还没有分组，请联系管理员")
    return user.group_id


def _scope(user: db.User, group: int | None) -> int | None:
    """The group a teacher or admin looks at: a teacher has the own one (asking for another is refused); an
    admin has the one asked for, or None for all."""
    if user.role == "admin":
        return group
    own = _own_group(user)
    if group is not None and group != own:
        raise HTTPException(403, "只能看本组")
    return own


def _names() -> dict[str, str]:
    with db.session() as s:
        return {pid: name for pid, name in s.execute(select(db.User.public_id, db.User.name))}


def _named(value, names):
    """The same value with a <key>_name beside each account number (submitter, decided_by, labeler)."""
    if isinstance(value, list):
        return [_named(v, names) for v in value]
    if isinstance(value, dict):
        out = {k: _named(v, names) for k, v in value.items()}
        for key in ID_KEYS:
            if isinstance(value.get(key), str):
                out[f"{key}_name"] = names.get(value[key])
        return out
    return value


HIDDEN = ("group_id", "judgment_id", "expect_claim_id", "payload")  # nothing a reader needs; the rest stay


def _object_name(ref: str) -> str:
    """The object's name from its page (cached by the object page); the number itself when Atlas cannot say."""
    from bioradar import object_page_api

    try:
        got = object_page_api._cached(("p", ref, None, None, None), lambda: _atlas().object_page(ref, None, None, None))
        return (got or {}).get("name") or ref
    except Exception:  # noqa: BLE001 -- a name that cannot be fetched must not stop the list
        return ref


def _shaped(rows: list) -> list:
    """Submission rows as the page reads them: object / other with names, and the verdict (country: the answer)."""
    names: dict[str, str] = {}
    out = []
    for row in rows:
        row = dict(row)
        payload = row.get("payload") or {}
        for key, ref in (("object", row.get("object_id")), ("other", row.get("other_id"))):
            row[key] = None if not ref else {"id": ref, "name": names.setdefault(ref, _object_name(ref))}
        row["verdict"] = row.get("choice") or payload.get("verdict") or ("country" if row.get("kind") == "country" else None)
        row["country"] = None if row.get("choice") else payload.get("country")
        row["differs"] = bool(row.get("disagree_note"))  # the answer differs from the program's first guess: marked for the teacher
        cand = payload.get("cand")  # a spelling linked to a candidate: what the student picked, as it was shown
        if row.get("kind") == "drug_link":
            row["candidate"] = cand
            row["suggested_name"] = payload.get("suggested_name")
            row["verdict"] = row.get("choice") or ((cand or {}).get("name") or "link")
        for key in HIDDEN:
            row.pop(key, None)
        out.append(row)
    return out


def _label_rows(rows: list) -> list:
    """Label rows for the teacher: the answers without the group number; the known answer stays (teachers only)."""
    out = []
    for row in rows:
        row = dict(row)
        row["answers"] = [{k: v for k, v in a.items() if k != "group_id"} for a in row.get("answers") or []]
        out.append(row)
    return out


def _found(got):
    if got is None:
        raise HTTPException(404, "没有这一条")
    return got


# ---- students ------------------------------------------------------------------------------------


class Submit(BaseModel):
    kind: Literal["country", "same_drug", "same_company", "drug_link", "not_drug_name"]
    payload: dict
    note: str = Field(min_length=1, max_length=500)
    expect_claim_id: int | None = None
    object_id: str | None = None  # optional: derived from the payload; a different one is refused
    other_id: str | None = None
    choice: Literal["unsure", "not_drug", "none_of_these", "insufficient", "is_drug"] | None = None  # no yes/no: only the opinion is kept (none_of_these: a spelling that fits none of the candidates)
    reason_code: str | None = Field(None, max_length=40)  # required with "same", one of the configured reasons
    seconds: int | None = Field(None, ge=0, le=86400)  # from opening the screen to sending
    source_opened: list[str] = Field(default_factory=list, max_length=30)  # the source links the person clicked
    pick_shown: bool = False  # the person saw the program's first guess after choosing
    disagree_note: str | None = Field(None, max_length=500)  # required (by Atlas) when the answer differs from the first guess


def _checked(body: Submit) -> tuple[dict, str, str | None]:
    payload = {**body.payload, "note": body.note}
    if body.choice and body.kind == "country":
        payload.setdefault("country", "ZZ")  # a stand-in only; no country is kept for an opinion
    if body.choice and body.kind != "country":
        payload["verdict"] = "different"  # a stand-in only for the check below; no verdict is kept
    if body.expect_claim_id is not None:
        payload["expect_claim_id"] = body.expect_claim_id
    model, a, b = {
        "country": (judgments_api.CountryBody, "org_id", None),
        "same_drug": (judgments_api.SameDrugBody, "drug_a", "drug_b"),
        "same_company": (judgments_api.SameCompanyBody, "org_a", "org_b"),
        "drug_link": (judgments_api.DrugLinkBody, "drug", None),
        "not_drug_name": (judgments_api.NotDrugNameBody, "drug", None),
    }[body.kind]
    if body.kind == "not_drug_name" and body.choice not in ("is_drug", "not_drug", "unsure", "insufficient"):
        raise HTTPException(422, "这类要选：是药名、不是药名、拿不准或依据不够")
    if body.choice == "is_drug" and body.kind != "not_drug_name":
        raise HTTPException(422, "“是药名”只用于药名判断")
    try:
        parsed = model(**payload).model_dump()
    except ValueError as exc:
        raise HTTPException(422, f"提交内容不合规则：{str(exc)[:200]}") from None
    object_id, other_id = parsed[a], parsed[b] if b else None
    if (body.object_id not in (None, object_id)) or (body.other_id not in (None, other_id)):
        raise HTTPException(422, "对象与内容不一致")
    return parsed, object_id, other_id


@router.post("/judgments/submit")
def submit(body: Submit, user: db.User = STUDENT_OR_TEACHER):
    payload, object_id, other_id = _checked(body)
    if user.role == "teacher":  # no new write route: a teacher sends in only what Atlas marks teacher-only, and another account approves it
        if body.kind != "drug_link" or judgments_api.judgment_key("drug_link", object_id, None) not in judgments_api.teacher_only_keys():
            raise HTTPException(403, "老师只提交标为“只给老师”的研发代号")
    group = _own_group(user)
    return _call(
        _atlas().submission_create,
        {
            "kind": body.kind,
            "payload": payload,
            "object_id": object_id,
            "other_id": other_id,
            "submitter": user.public_id,
            "group_id": group,
            "note": body.note,
            "expect_claim_id": body.expect_claim_id,
            "choice": body.choice,
            "reason_code": body.reason_code,
            "seconds": body.seconds,
            "source_opened": body.source_opened,
            "pick_shown": body.pick_shown,
            "disagree_note": body.disagree_note,
        },
        user.public_id,
    )


@router.get("/judgments/mine")
def mine(status: str | None = Query(None, pattern=STATUS), user: db.User = STUDENT):
    rows = _call(_atlas().submissions, group_id=_own_group(user), submitter=user.public_id, status=status)
    return {"rows": _shaped(rows)}  # a student's own list: account numbers only, no names


@router.get("/labels/next")
def label_next(user: db.User = STUDENT):
    got = _call(_atlas().label_next, user.public_id, _own_group(user))
    if not got or got.get("item_id") is None:
        return {"item_id": None, "finished": True, "assigned": (got or {}).get("assigned", 0), "done": (got or {}).get("done", 0)}
    return {k: got[k] for k in ("item_id", "a", "b", "assigned", "done", "evidence") if k in got}  # never a known answer, another's, or a total


class Answer(BaseModel):
    answer: Literal["same", "different", "unsure", "not_drug"]
    note: str = Field("", max_length=500)
    seconds: int | None = Field(None, ge=0, le=86400)


@router.post("/labels/{item_id}")
def label_answer(item_id: int, body: Answer, user: db.User = STUDENT):
    return _found(
        _call(
            _atlas().label_answer,
            item_id,
            {
                "labeler": user.public_id,
                "group_id": _own_group(user),
                "answer": body.answer,
                "note": body.note,
                "seconds": body.seconds,
            },
            user.public_id,
        )
    )


# ---- teachers (own group) and admins (all) ------------------------------------------------------


def _submission_in(sid: int, scope: int | None) -> dict:
    rows = _call(_atlas().submissions, group_id=scope)
    for row in rows:
        if row.get("id") == sid:
            return row
    raise HTTPException(404, "没有这一条")  # a submission of another group looks the same as none


@router.get("/judgments/group/submissions")
def group_submissions(
    status: str | None = Query(None, pattern=STATUS),
    by: str | None = Query(None, pattern=PUBLIC_ID),
    group: int | None = Query(None, ge=1),
    user: db.User = TEACHER,
):
    rows = _call(_atlas().submissions, group_id=_scope(user, group), submitter=by, status=status)
    return {"rows": _named(_shaped(rows), _names())}


class Reject(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


def _after_approve(row: dict, out):
    judgments_api._clear_numbers()
    out = out if isinstance(out, dict) else {}
    affected, before, after = out.get("affected") or {}, out.get("before") or {}, out.get("after") or {}
    kind = row.get("kind", "")
    changed = bool(affected.get("china_orgs_delta")) or before.get("china") != after.get("china")  # Atlas gives the delta
    if out.get("judgment_id") and kind == "country" and changed and affected.get("trials_n"):
        judgments.start_follow(out["judgment_id"], row["object_id"], affected["trials"])
        return {**out, "follow": {"state": "running"}}
    if out.get("judgment_id"):
        return {**out, "follow": judgments.note_no_follow(out["judgment_id"], kind, row["object_id"])}
    return out


def _pending_row(sid: int, user: db.User) -> dict:
    row = _submission_in(sid, _scope(user, None))
    if row.get("status") != "pending_teacher":
        raise HTTPException(409, "这一条已经处理过")
    return row


@router.post("/judgments/group/{sid}/approve")
def group_approve(sid: int, user: db.User = TEACHER):
    row = _pending_row(sid, user)
    if row.get("submitter") == user.public_id:
        raise HTTPException(403, "不能通过自己提交的这一条，请本组另一位老师或管理员来通过")
    out = _found(
        _call(_atlas().submission_decide, sid, "approve", {"decided_by": user.public_id}, user.public_id)
    )
    return _named(_after_approve(row, out), _names())


@router.post("/judgments/group/{sid}/reject")
def group_reject(sid: int, body: Reject, user: db.User = TEACHER):
    _pending_row(sid, user)
    out = _call(
        _atlas().submission_decide,
        sid,
        "reject",
        {"decided_by": user.public_id, "reason": body.reason},
        user.public_id,
    )
    return _named(_found(out), _names())


class Revoke(BaseModel):
    note: str = Field(min_length=1, max_length=500)


@router.post("/judgments/group/{sid}/revoke")
def group_revoke(sid: int, body: Revoke, user: db.User = TEACHER):
    """老师撤销本组一条已通过的判断（误审）：只认本组的、已通过的、还没撤销过的。撤销走 Atlas 已有的留痕撤销（追加一条撤销说法，
    对象恢复到这条判断之前），撤销人只给 Atlas 账号编号。别组的一条和没有一样（404）。"""
    row = _submission_in(sid, _scope(user, None))
    if row.get("status") != "approved" or not row.get("judgment_id"):
        raise HTTPException(409, "只有已通过的才能撤销")
    if row.get("judgment_revoked"):
        raise HTTPException(409, "这一条已经撤销过了")
    out = _call(_atlas().judge, "revoke", {"judgment_id": row["judgment_id"], "note": body.note}, user.public_id) or {}
    judgments_api._clear_numbers()
    affected = out.get("affected") or {}
    if out.get("judgment_id") and affected.get("scope") == "org" and out.get("china_changed") and affected.get("trials"):
        judgments.start_follow(out["judgment_id"], affected["object_id"], affected["trials"])
        follow = {"state": "running"}
    elif out.get("judgment_id"):
        follow = judgments.note_no_follow(out["judgment_id"], "revoke", affected.get("object_id") or row.get("object_id"))
    else:
        follow = None
    return {"id": sid, "revoked": True, "follow": follow}


RECORD_KEYS = ("id", "kind", "object", "other", "verdict", "choice", "country", "reason_code", "status", "submitted_at", "decided_at",
               "submitter", "decided_by", "reject_reason", "revoked")  # 页面要的就这些；账号只出编号，不出人名


@router.get("/judgments/group/records")
def group_records(
    status: str | None = Query(None, pattern="^(approved|rejected)$"),
    kind: str | None = Query(None, pattern="^(country|same_drug|same_company|drug_link|not_drug_name)$"),
    group: int | None = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: db.User = TEACHER,
):
    """老师本组的审核记录（已通过、被驳回），新的在前。组由登录账号定：老师只看本组，问别的组拒绝；管理员可看全部或指定组。
    学生、没登录在 TEACHER 那一步就拒了。和内网的留痕（/api/judgments/trail）不同：不给别组的、不给人名、不给判断编号。"""
    scope = _scope(user, group)
    rows = [r for r in _call(_atlas().submissions, group_id=scope, status=status) if r.get("status") in ("approved", "rejected")]
    if scope is not None:  # Atlas 已按组筛；这里再核一遍，别组的一条也不出去
        rows = [r for r in rows if r.get("group_id") in (None, scope)]
    if kind:
        rows = [r for r in rows if r.get("kind") == kind]
    rows.sort(key=lambda r: (r.get("decided_at") or "", r.get("id") or 0), reverse=True)
    page = rows[offset : offset + limit]
    for r in page:
        r["revoked"] = bool(r.get("judgment_revoked"))
    shaped = _shaped(page)
    return {
        "rows": [{k: r.get(k) for k in RECORD_KEYS} for r in shaped],
        "total": len(rows),
        "offset": offset,
        "next_offset": offset + len(page) if offset + len(page) < len(rows) else None,
    }


@router.get("/judgments/group/people")
def group_people(group: int | None = Query(None, ge=1), user: db.User = TEACHER):
    scope = _scope(user, group)
    with db.session() as s:
        query = select(db.User).where(db.User.role == "student", db.User.active).order_by(db.User.name)
        if scope is not None:
            query = query.where(db.User.group_id == scope)
        members = [(u.public_id, u.name, u.group_id) for u in s.scalars(query)]
    rows = _call(_atlas().submissions, group_id=scope)
    people = []
    for pid, name, gid in members:
        mine_ = [r for r in rows if r.get("submitter") == pid]
        count = lambda st: sum(1 for r in mine_ if r.get("status") == st)  # noqa: E731
        stamps = [r.get("submitted_at") for r in mine_ if r.get("submitted_at")]
        labels = _call(_atlas().labels, group_id=gid, labeler=pid)
        stamps += [r.get(k) for r in labels for k in ("answered_at", "labeled_at") if r.get(k)]
        own = [a for r in labels for a in r.get("answers", []) if a.get("labeler") == pid]
        seconds = [x["seconds"] for x in own if x.get("seconds") is not None]
        seconds += [r["seconds"] for r in mine_ if r.get("seconds") is not None]
        known = [a["correct"] for a in own if "correct" in a]
        both = [r["agree"] for r in labels if r.get("agree") is not None]
        people.append(
            {
                "id": pid,
                "name": name,
                "submitted": len(mine_),
                "approved": count("approved"),
                "rejected": count("rejected"),
                "pending": count("pending_teacher"),
                "labeled": len(labels),
                "last_at": max(stamps) if stamps else None,
                "median_seconds": round(median(seconds)) if seconds else None,
                "known_n": len(known),
                "known_correct_pct": round(100 * sum(known) / len(known)) if known else None,
                "agree_n": len(both),
                "agree_pct": round(100 * sum(both) / len(both)) if both else None,
            }
        )
    return {"people": people}


@router.get("/labels/group")
def labels_group(
    group: int | None = Query(None, ge=1),
    labeler: str | None = Query(None, pattern=PUBLIC_ID),
    user: db.User = TEACHER,
):
    rows = _call(_atlas().labels, group_id=_scope(user, group), labeler=labeler)
    return {"rows": _named(_label_rows(rows), _names())}


@router.get("/labels/disputes")
def labels_disputes(group: int | None = Query(None, ge=1), user: db.User = TEACHER):
    return {"rows": _named(_label_rows(_call(_atlas().label_disputes, _scope(user, group))), _names())}


class Decide(BaseModel):
    answer: Literal["same", "different", "unsure", "not_drug"]


@router.post("/labels/{item_id}/decide")
def labels_decide(item_id: int, body: Decide, user: db.User = TEACHER):
    if user.role != "admin":
        mine_ = _call(_atlas().label_disputes, _scope(user, None))
        if item_id not in {r.get("item_id", r.get("id")) for r in mine_}:
            raise HTTPException(404, "没有这一题")
    out = _call(
        _atlas().label_decide, item_id, {"decided_by": user.public_id, "answer": body.answer}, user.public_id
    )
    return _named(_found(out), _names())


# ---- evidence and reasons: read-only, for every signed-in account ----------------------------------------


@router.get("/judgments/evidence")
def evidence(a: str = Query(..., max_length=300), b: str | None = Query(None, max_length=300), user: db.User = Depends(require("viewer"))):
    """Where each writing appears: the trial total and the first three trials (number, sponsor, disease, phase, the
    registry's own words). Taken from Atlas."""
    ids = [x for x in (a, b) if x]
    if any(len(i) < 3 for i in ids):
        raise HTTPException(422, "对象写法不对")
    return _found(_call(_atlas().evidence, ids))


@router.get("/labels/{item_id}/evidence")
def label_evidence(item_id: int, user: db.User = Depends(require("viewer"))):
    return _found(_call(_atlas().label_evidence, item_id))


@router.get("/judgments/reasons")
def reasons(user: db.User = Depends(require("viewer"))):
    return _found(_call(_atlas().reasons))
