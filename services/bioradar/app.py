"""HTTP API used by the Vue app and by scripts. Interactive docs at /docs."""

import copy
import hashlib
import hmac
import logging
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from bioradar import db, inventory_api, object_page_api, service_api
from bioradar.adapters.capabilities import CapabilityError, SourceCapabilities
from bioradar.adapters.fabric import Fabric, FabricError, time_value
from bioradar.config import settings
from bioradar.research import analyses, lineage, measure_history, monitor, parse_gate
from bioradar.research.clock import parse_time
from bioradar.research.topics import level_gates, observation_view, topic_view
from bioradar.research.views import KEEP, blank, is_reason_code
from bioradar.text import squash

app = FastAPI(title="BioRadar", version="1.0.0")
app.include_router(service_api.router)  # what the professional services call, not the people's API
COOKIE = "bioradar_session"
SESSION_SECONDS = 12 * 3600
ROLES = {"viewer": 0, "analyst": 1, "reviewer": 2, "admin": 3, "student": 0, "teacher": 0}
LOCK_AFTER, LOCK_MINUTES = 5, 10  # this many wrong credentials in a row lock the account for this long
# student and teacher (public review) read like a viewer (rank 0) and nothing more on the ladder; what they may
# write is a set of roles named on the route (require_any), not a rank: viewer and self-registered accounts
# are never in such a set
# viewer reads; analyst asks and reviews; reviewer (M60) also judges Atlas objects (a company's country, two drugs
# being one); admin also manages users


@app.exception_handler(analyses.NotFound)
def not_found(_, exc):
    return JSONResponse({"error_code": "not_found", "message": str(exc)}, status_code=404)


@app.exception_handler(analyses.SourceNotSelectable)
def source_not_selectable(_, exc):
    return JSONResponse(
        {"error_code": "source_not_selectable", "message": str(exc), "sources": exc.sources}, status_code=422
    )


@app.exception_handler(analyses.CapabilitiesUnavailable)
def capabilities_unavailable(_, exc):
    return JSONResponse(
        {"error_code": "source_capabilities_unavailable", "message": "Fabric 的来源能力暂时读不到"},
        status_code=503,
    )


@app.exception_handler(analyses.InvalidInput)
def bad_input(_, exc):
    return JSONResponse({"error_code": "invalid_input", "message": str(exc)}, status_code=422)


def hash_credential(credential: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(credential.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def credential_ok(credential: str, stored: str) -> bool:
    _, salt, digest = stored.split("$")
    given = hashlib.scrypt(credential.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(given.hex(), digest)


def _sign(body: str) -> str:
    """Signed with BIORADAR_SESSION_SECRET only, never with a login credential (those change hands)."""
    key = settings().session_secret
    return hmac.new(key.encode(), body.encode(), "sha256").hexdigest() if key else ""


def session_token(user: db.User) -> str:
    body = f"{user.id}.{user.session_version}.{int(time.time()) + SESSION_SECONDS}"
    return f"{body}.{_sign(body)}"


def current_user(request: Request) -> db.User | None:
    """The signed-in person, read again from the table on every request: a role change takes effect at
    once, a new credential or deactivation ends every older session (session_version).
    The token is the cookie, or the same value as a Bearer header."""
    value = request.cookies.get(COOKIE) or request.headers.get("Authorization", "").removeprefix("Bearer ")
    try:
        user_id, version, expires, signature = value.split(".")
        expired = int(expires) < time.time()
    except ValueError:
        return None
    body = f"{user_id}.{version}.{expires}"
    if expired or not signature or not hmac.compare_digest(signature, _sign(body) or "-"):
        return None
    with db.session() as s:
        user = s.get(db.User, user_id)
    if user is None or not user.active or str(user.session_version) != version:
        return None
    return user


# students and teachers work on the judgment, labelling and review pages and read the rest; these are not theirs
CLOSED_TO_REVIEW_ROLES = ("/api/analyses", "/api/topics", "/api/monitor", "/api/investigations", "/api/reviews", "/api/users")


def _signed_in(request: Request) -> db.User:
    user = current_user(request)
    if user is None:
        raise HTTPException(401, "请先登录")
    if user.must_change_password:
        raise HTTPException(403, "请先修改初始口令")
    if user.role in ("student", "teacher") and request.url.path.startswith(CLOSED_TO_REVIEW_ROLES):
        raise HTTPException(403, "当前账号没有这项权限")
    return user


def require(role: str):
    def check(request: Request) -> db.User:
        user = _signed_in(request)
        if ROLES[user.role] < ROLES[role]:
            raise HTTPException(403, "当前账号没有这项权限")
        return user

    return check


def require_any(*roles: str):
    """Allowed only for the roles listed (a set, not a rank). The check is made here, in the back end."""

    def check(request: Request) -> db.User:
        user = _signed_in(request)
        if user.role not in roles:
            raise HTTPException(403, "当前账号没有这项权限")
        return user

    return check


@app.get("/health")
def health():
    with db.session() as s:
        s.execute(text("select 1"))
    return {"status": "ok"}


class Login(BaseModel):
    name: str = "admin"
    credential: str


@app.post("/api/session")
def login(body: Login, response: Response):
    """The first sign-in with BIORADAR_DEV_CREDENTIAL as "admin", while there are no users yet, creates
    that admin. From then on only the users table counts."""
    if not settings().session_secret:
        raise HTTPException(503, "BIORADAR_SESSION_SECRET 未配置，不能登录")
    failure = None
    with db.session() as s:
        user = s.scalar(select(db.User).where(db.User.name == body.name))
        dev = settings().dev_credential
        if (
            user is None
            and body.name == "admin"
            and dev
            and hmac.compare_digest(body.credential, dev)
            and not s.scalar(select(func.count()).select_from(db.User))
        ):
            user = db.User(name="admin", role="admin", credential_hash=hash_credential(dev))
            s.add(user)
            s.flush()
        locked = user is not None and user.active and _aware(user.locked_until)
        if locked and locked > datetime.now(UTC):
            failure = (429, f"登录失败次数过多，账号已锁定，请 {LOCK_MINUTES} 分钟后再试")
        elif user is None or not user.active or not credential_ok(body.credential, user.credential_hash):
            failure = (401, "用户名或登录凭据不正确")
            if user is not None and user.active:
                user.failed_logins = (user.failed_logins or 0) + 1
                if user.failed_logins >= LOCK_AFTER:
                    user.failed_logins = 0
                    user.locked_until = datetime.now(UTC) + timedelta(minutes=LOCK_MINUTES)
        else:
            user.failed_logins, user.locked_until = 0, None
    if failure:  # raised outside the transaction, so the failed count is kept
        raise HTTPException(*failure)
    response.set_cookie(COOKIE, session_token(user), httponly=True, samesite="lax", max_age=SESSION_SECONDS)
    return {"signed_in": True, "name": user.name, "role": user.role, "must_change_password": user.must_change_password}


def _aware(moment):
    return moment if moment is None or moment.tzinfo else moment.replace(tzinfo=UTC)


@app.delete("/api/session")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"signed_in": False}


@app.get("/api/session")
def session_state(request: Request):
    user = current_user(request)
    if not user:
        return {"signed_in": False}
    return {"signed_in": True, "name": user.name, "role": user.role, "must_change_password": user.must_change_password}


class ChangePassword(BaseModel):
    old_credential: str = Field(max_length=200)
    new_credential: str = Field(min_length=8, max_length=200)


@app.post("/api/session/change-password")
def change_password(request: Request, body: ChangePassword, response: Response):
    """The person's own new credential (the one-time initial one must be replaced before anything else works).
    Older sessions end; this one is signed in again with the new version."""
    user = current_user(request)
    if user is None:
        raise HTTPException(401, "请先登录")
    if body.new_credential == body.old_credential:
        raise HTTPException(422, "新口令不能和旧口令相同")
    with db.session() as s:
        row = s.get(db.User, user.id)
        if not credential_ok(body.old_credential, row.credential_hash):
            raise HTTPException(403, "旧口令不对")
        row.credential_hash = hash_credential(body.new_credential)
        row.must_change_password = False
        row.session_version += 1
        s.flush()
        token = session_token(row)
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=SESSION_SECONDS)
    return {"signed_in": True, "name": user.name, "role": user.role, "must_change_password": False}


class Register(BaseModel):
    name: str = Field(min_length=1, max_length=80, pattern=r"^[\w.-]+$")
    credential: str = Field(min_length=8, max_length=200)
    invite: str = Field(max_length=200)


def invite_ok(invite: str) -> bool:
    """The owner's rule: the first three characters are CPU or cpu, anything may follow. Nothing else is checked."""
    return invite[:3] in ("CPU", "cpu")


@app.post("/api/register")
def register(body: Register, response: Response):
    """Self sign-up (M58): a user name, a password of at least 8 characters and the invite. The account is a
    viewer, always: it reads and nothing more. Only the scrypt hash is stored. Signs the new account in."""
    if not settings().session_secret:
        raise HTTPException(503, "BIORADAR_SESSION_SECRET 未配置，不能注册")
    if not invite_ok(body.invite):
        raise HTTPException(403, "邀请码不对")
    if body.name.lower() == "admin":
        raise HTTPException(409, "用户名已存在")
    with db.session() as s:
        if s.scalar(select(db.User).where(db.User.name == body.name)):
            raise HTTPException(409, "用户名已存在")
        user = db.User(name=body.name, role="viewer", credential_hash=hash_credential(body.credential))
        s.add(user)
        s.flush()
        token = session_token(user)
        result = {"signed_in": True, "name": user.name, "role": user.role}
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", max_age=SESSION_SECONDS)
    return result


@app.post("/api/session/logout")
def logout_post(response: Response):
    """The same as DELETE /api/session, for a gateway that lets only GET and POST through."""
    response.delete_cookie(COOKIE)
    return {"signed_in": False}


api = [Depends(require("viewer"))]
app.include_router(inventory_api.router, dependencies=api)  # M55 data-holdings page, read-only
app.include_router(object_page_api.router, dependencies=api)  # M59 object page, read-only
analyst = [Depends(require("analyst"))]
admin = [Depends(require("admin"))]
from bioradar import judgments_api  # noqa: E402  M60: people's judgments on Atlas objects, reviewer and up

app.include_router(judgments_api.read_router, dependencies=api)
app.include_router(judgments_api.write_router)  # each write route asks for the reviewer role itself (it needs the person)
from bioradar import review_api  # noqa: E402  public review: students submit, teachers decide, names from the session

app.include_router(review_api.router)  # each route names the roles it allows


class NewUser(BaseModel):
    name: str = Field(min_length=1, max_length=80, pattern=r"^[\w.-]+$")
    role: Literal["viewer", "analyst", "reviewer", "admin", "student", "teacher"]
    credential: str = Field(min_length=8, max_length=200)


class UserChange(BaseModel):
    role: Literal["viewer", "analyst", "reviewer", "admin", "student", "teacher"] | None = None
    credential: str | None = Field(default=None, min_length=8, max_length=200)
    active: bool | None = Field(default=None, description="false 停用：立即结束他所有的会话")


def user_view(u: db.User) -> dict:
    return {"name": u.name, "role": u.role, "active": u.active, "created_at": u.created_at.isoformat()}


@app.get("/api/users", dependencies=admin)
def users():
    with db.session() as s:
        return [user_view(u) for u in s.scalars(select(db.User).order_by(db.User.created_at))]


@app.post("/api/users", dependencies=admin)
def add_user(body: NewUser):
    with db.session() as s:
        if s.scalar(select(db.User).where(db.User.name == body.name)):
            raise HTTPException(409, "用户名已存在")
        user = db.User(name=body.name, role=body.role, credential_hash=hash_credential(body.credential))
        s.add(user)
        s.flush()
        return user_view(user)


@app.patch("/api/users/{name}", dependencies=admin)
def change_user(name: str, body: UserChange):
    """Change a role, replace a credential (also how the first admin stops using the dev credential) or
    deactivate someone. A new credential or deactivation ends all of that person's sessions."""
    with db.session() as s:
        user = s.scalar(select(db.User).where(db.User.name == name))
        if user is None:
            raise analyses.NotFound(name)
        losing_admin = (
            user.role == "admin"
            and user.active
            and ((body.role and body.role != "admin") or body.active is False)
        )
        if losing_admin:
            admins = s.scalar(
                select(func.count()).select_from(db.User).where(db.User.role == "admin", db.User.active)
            )
            if admins <= 1:
                raise HTTPException(409, "至少保留一个启用的管理员")
        if body.role:
            user.role = body.role
        if body.credential:
            user.credential_hash = hash_credential(body.credential)
            user.session_version += 1
        if body.active is not None and body.active != user.active:
            user.active = body.active
            user.session_version += 1
        return user_view(user)


# ---- source access: Fabric's source list is the authority ----------------------------------------

READABLE_SECONDS = 300
PARSE_GATE_SECONDS = 300
PDF_GATE_REASON = "含未过 PDF 解析门材料（暂缓，不当事实用）"
_CITE_REF_RE = re.compile(r"\[(E\d+)\]")
_readable: dict = {"at": None, "sources": None, "caps": None}
_parse_gate_cache: dict[str, tuple[float, dict | None]] = {}


def readable_sources() -> set[str] | None:
    """Sources Fabric lets the radar read now. A revoked source drops out of Fabric's list (it is not
    listed as false). Cached five minutes; when the list cannot be read the answer is None, and nothing
    is shown as text until it can be read again."""
    now = time.monotonic()
    if _readable["at"] is None or now - _readable["at"] >= READABLE_SECONDS:
        try:
            caps = SourceCapabilities.parse(Fabric(settings()).sources())
            _readable.update(at=now, sources=set(caps.readable), caps=caps)
        except (FabricError, httpx.HTTPError, CapabilityError):
            _readable.update(at=None, sources=None, caps=None)
    return _readable["sources"]


def _attachment_source(source: str) -> bool:
    caps = _readable.get("caps")
    return bool(caps is not None and source and caps.attachment_text(source))


def _pdf_gate_lookup(version_ids: list[str]) -> dict[str, dict | None]:
    """Batch-query Fabric /api/fabric/parse-gate with 5-minute TTL cache (fail-closed, errors redacted)."""
    ids = list(dict.fromkeys(str(v) for v in version_ids if v))
    if not ids:
        return {}
    now = time.monotonic()
    out: dict[str, dict | None] = {}
    missing: list[str] = []
    for vid in ids:
        cached = _parse_gate_cache.get(vid)
        if cached is not None and now - cached[0] < PARSE_GATE_SECONDS:
            out[vid] = cached[1]
        else:
            missing.append(vid)
    if not missing:
        return out
    client = None
    try:
        client = Fabric(settings())
        if not hasattr(client, "parse_gate"):
            raise FabricError("parse_gate_unavailable", "unavailable")
        resp = client.parse_gate(missing, use_cache=False)
        versions = (resp or {}).get("versions")
        if not isinstance(versions, dict):
            raise FabricError("parse_gate_invalid_response", "invalid_response")
        for vid in missing:
            gate = versions.get(vid)
            _parse_gate_cache[vid] = (now, gate)
            out[vid] = gate
    except Exception as exc:  # 异常脱敏：只记错误码或类型，不缓存失败状态
        code = getattr(exc, "code", type(exc).__name__)
        logging.getLogger("bioradar").warning("parse-gate check failed: %s", code)
        err_gate = {"status": "暂缓", "reason": f"parse_gate_error:{type(exc).__name__}"}
        for vid in missing:
            out[vid] = err_gate
    finally:
        http_client = getattr(client, "client", None)
        if http_client is not None and hasattr(http_client, "close"):
            http_client.close()
    return out


def _pdf_held_items(rows: list[dict]) -> dict[str, dict]:
    """Return {ref: info} for evidence rows blocked by Fabric's PDF parse quality gate."""
    controlled = [
        r
        for r in rows
        if parse_gate.is_pdf_controlled_source(
            r.get("source"),
            role=r.get("role"),
            file_ext=r.get("file_ext"),
            record_id=r.get("record_id"),
            attachment_source=_attachment_source(str(r.get("source") or "")),
        )
    ]
    if not controlled:
        return {}
    states = _pdf_gate_lookup([str(r.get("version_id") or "") for r in controlled if r.get("version_id")])
    held: dict[str, dict] = {}
    for r in controlled:
        vid = str(r.get("version_id") or "")
        strict = parse_gate.strict_pdf_required(
            r.get("source"), role=r.get("role"), file_ext=r.get("file_ext"), record_id=r.get("record_id")
        )
        gate = states.get(vid) if vid else {"status": "暂缓", "reason": "missing_version_id"}
        if not parse_gate.is_gate_passed(gate, strict_pdf_source=strict):
            ref = r["ref"]
            held[ref] = {
                "ref": ref,
                "source": r.get("source") or "",
                "record_id": r.get("record_id") or "",
                "version_id": vid,
                "original_path": parse_gate.original_path(vid) if vid else None,
                "url": r.get("url"),
                "reason": PDF_GATE_REASON,
            }
    return held


def _claim_refs(claims) -> set[str]:
    refs: set[str] = set()
    for claim in claims or []:
        if not isinstance(claim, dict):
            continue
        for r in claim.get("citations") or []:
            if isinstance(r, str):
                refs.add(r)
        for q in claim.get("quotes") or []:
            if isinstance(q, dict) and q.get("ref"):
                refs.add(q["ref"])
    return refs


def _structured_refs(result: dict) -> set[str]:
    refs: set[str] = set()
    for judgment in (result.get("assessment") or {}).get("judgments") or []:
        if isinstance(judgment, dict):
            refs.update(r for r in (judgment.get("grounds") or []) if isinstance(r, str))
    for comp in result.get("computations") or []:
        if isinstance(comp, dict):
            for op in comp.get("operands") or []:
                if isinstance(op, dict) and op.get("ref"):
                    refs.add(op["ref"])
    return refs


def _cited_refs_of(result: dict | None) -> set[str]:
    """Evidence refs cited in draft, BioCheck claims, judgments, or computations of an analysis result."""
    if not isinstance(result, dict):
        return set()
    draft_refs = set(_CITE_REF_RE.findall(str(result.get("draft") or "")))
    claim_refs = _claim_refs((result.get("review") or {}).get("claims"))
    return draft_refs | claim_refs | _structured_refs(result)


def _pdf_item_notice(info: dict) -> str:
    """Per-item Chinese notice for an unpassed PDF evidence row (includes original path for Vue UI)."""
    orig, own = info.get("original_path"), info.get("url")
    if orig and own:
        return f"{PDF_GATE_REASON}；原件回看：{orig}（{own}）"
    return f"{PDF_GATE_REASON}；原件回看：{orig}" if orig else PDF_GATE_REASON


def _pdf_report_notice(pdf_cited: dict[str, dict], inherited_refs: list[str] | None = None) -> str:
    """Report-level Chinese notice for an analysis citing unpassed PDF versions."""
    refs = sorted(pdf_cited) + sorted(inherited_refs or ())
    listed = "、".join(refs)
    paths = list(
        dict.fromkeys(
            info["original_path"] for _, info in sorted(pdf_cited.items()) if info.get("original_path")
        )
    )
    orig_part = f"；原件回看：{'、'.join(paths[:5])}" if paths else ""
    if len(paths) > 5:
        orig_part += f" 等 {len(paths)} 份原件"
    return (
        f"{PDF_GATE_REASON}：引用材料 {listed}，"
        f"报告正文、逐句核验、判断与机制评价暂不显示，禁止导出{orig_part}"
    )


def withheld(source: str, readable: set[str] | None) -> str | None:
    if readable is None:
        return "来源授权状态暂时无法确认"
    return None if source in readable else "来源已撤权"


# What the program itself writes: identifiers, sources, codes and times. Under an earlier round's revoked
# report every other string is withheld, in whatever field it sits.
PROGRAM = KEEP | {"source", "record_id", "version_id", "origin", "code", "stage", "browse", "decision"}
PROGRAM_STRING = re.compile(r"[A-Z]{1,3}\d{1,4}|\d{4}-\d{2}-\d{2}([T ][0-9:.+\-Z]*)?")  # E3, Q1, F12; a time


def withhold(value):
    """Model-written text removed everywhere, the structure, numbers, states and program numbers kept."""
    if isinstance(value, dict):
        return {
            k: (v if isinstance(v, str) and (k in PROGRAM or is_reason_code(k, v)) else withhold(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [withhold(v) for v in value]
    if isinstance(value, str):
        return value if PROGRAM_STRING.fullmatch(value) else ""
    return value


def hidden_refs(rows, readable) -> dict:
    """{ref: reason} for the materials whose source cannot be read now."""
    reasons = {r["ref"]: withheld(r["source"], readable) for r in rows}
    return {ref: reason for ref, reason in reasons.items() if reason}


def notice(hidden: dict) -> str:
    listed = "、".join(f"{ref}（{reason}）" for ref, reason in sorted(hidden.items()))
    return f"引用的材料 {listed} 现在不可读：报告正文、逐句核验、判断与机制评价的文字暂不显示，编号和状态保留"


def _apply_pdf_material_redaction(evidence: list[dict], facts: list[dict], src_hidden: dict, pdf_held: dict):
    """Redact unpassed PDF evidence items and their extracted facts while keeping original links."""
    for e in evidence:
        ref = e["ref"]
        if ref not in src_hidden and ref in pdf_held:
            info = pdf_held[ref]
            e.update(
                title="",
                withheld=_pdf_item_notice(info),
                original_path=info["original_path"],
                parse_gate_held=True,
            )
    for f in facts:
        ref = f.get("ref")
        if ref not in src_hidden and ref in pdf_held:
            f.update(text="", quote="", object="", withheld=PDF_GATE_REASON)


def _combined_notice(src_hidden: dict, src_inherited: dict, pdf_cited: dict, pdf_inherited: dict) -> str:
    """Preserve exact source-revocation notice when only source access triggers; emit PDF gate notice."""
    src_all = {**src_hidden, **src_inherited}
    if not pdf_cited and not pdf_inherited:
        return notice(src_all)
    pdf_msg = _pdf_report_notice(pdf_cited, list(pdf_inherited))
    return f"{notice(src_all)}；{pdf_msg}" if src_all else pdf_msg


def _clear_notes_and_reviews(value: dict, progress: dict) -> None:
    for n in (progress.get("notes") or []) + ((value.get("result") or {}).get("notes") or []):
        n["detail"] = ""
    for r in value.get("reviews") or []:  # a reviewer's note may quote the sentence it is about
        r["note"] = ""


def _attach_parse_gate_meta(result: dict, pdf_cited: dict, pdf_inherited: dict) -> None:
    if not result or (not pdf_cited and not pdf_inherited):
        return
    originals = [pdf_cited[r] for r in sorted(pdf_cited)] + [
        pdf_inherited[r] for r in sorted(pdf_inherited)
    ]
    result["parse_gate_held"] = True
    result["parse_gate_originals"] = originals


def _withhold_analysis_body(
    value: dict,
    src_hidden: dict,
    src_inherited: dict,
    pdf_cited: dict,
    pdf_inherited: dict,
) -> None:
    """Apply full report redaction (draft, checks, judgments, reviews) for revoked or PDF-cited analyses."""
    progress = value.get("progress") or {}
    hidden = {**{r: PDF_GATE_REASON for r in pdf_cited}, **src_hidden}
    inherited = {**{r: PDF_GATE_REASON for r in pdf_inherited}, **src_inherited}
    reason = _combined_notice(src_hidden, src_inherited, pdf_cited, pdf_inherited)
    safe = SafeTerms(value, hidden, inherited)
    withhold_terms(progress, safe)
    if inherited:
        withhold_check_texts(progress, value.get("result") or {}, safe)
    _clear_notes_and_reviews(value, progress)
    result = value.get("result") or {}
    if result:
        withhold_result(result, hidden, reason)
    if inherited:
        withhold_round(value, progress, result, hidden, reason)
        result = value.get("result") or {}
    _attach_parse_gate_meta(result, pdf_cited, pdf_inherited)


def redact(value: dict) -> dict:
    """The one output check behind the analysis exits (original text, detail, list, export). It works on
    the external view (analyses.view), which carries only the fields RunState marks shown, so a field added
    later is not exposed until someone decides it may be. Source revocation withholds the whole report; an
    unpassed PDF version always redacts its evidence/facts, and withholds the report when cited in the
    report (or inherited from an earlier round that cited one). Nothing stored is changed."""
    readable = readable_sources()
    src_hidden = hidden_refs(value["evidence"], readable)
    src_inherited = (
        hidden_by_analysis([value["id"]], own=False).get(value["id"], {}) if value.get("parent_id") else {}
    )
    pdf_held = _pdf_held_items(value["evidence"])
    cited_refs = _cited_refs_of(value.get("result")) if pdf_held else set()
    pdf_cited = {ref: info for ref, info in pdf_held.items() if ref in cited_refs}
    pdf_inherited = (
        _pdf_held_by_analysis([value["id"]], own=False).get(value["id"], {}) if value.get("parent_id") else {}
    )
    if not src_hidden and not src_inherited and not pdf_held and not pdf_inherited:
        return value
    value = copy.deepcopy(value)
    progress = value.get("progress") or {}
    withhold_material(value["evidence"], progress.get("facts") or [], src_hidden)
    if pdf_held:
        _apply_pdf_material_redaction(value["evidence"], progress.get("facts") or [], src_hidden, pdf_held)
    if src_hidden or src_inherited or pdf_cited or pdf_inherited:
        _withhold_analysis_body(value, src_hidden, src_inherited, pdf_cited, pdf_inherited)
    return value


def withhold_material(evidence, facts, hidden):
    """A withheld record keeps its number, source and record id; the facts read from it lose their words."""
    for e in evidence:
        if e["ref"] in hidden:
            e.update(title="", url=None, withheld=hidden[e["ref"]])
    for f in facts:
        if f.get("ref") in hidden:
            f.update(text="", quote="", object="", withheld=hidden[f["ref"]])


class SafeTerms:
    """Which search terms and check texts may stay. Terms taken from a withheld record (names found in it,
    the reader's new terms) go, with the search actions that used them; terms from the plan or a still
    readable record stay. Without a known origin (older runs, retired queries), and under an earlier
    round's revoked report, only words of the user's own question stay."""

    def __init__(self, value, hidden, inherited):
        self.origins = {f"read:{ref}" for ref in hidden} | {f"object:{ref}" for ref in hidden}
        self.question = squash(str(value.get("question", "")))
        self.inherited = inherited

    def __call__(self, terms, origin):
        if origin and not self.inherited:  # under an earlier round's revoked report nothing else is checkable
            return origin not in self.origins
        return all(squash(t) in self.question for t in terms)


def withhold_terms(progress, safe):
    for q in progress.get("queries") or []:
        if not safe(q["terms"], q.get("origin", "")):
            q["terms"] = []
    for a in progress.get("actions") or []:
        terms = a.get("args", {}).get("terms")
        if terms and not safe(terms, a.get("origin", "")):
            a["args"] = dict(a["args"], terms=[])


def withhold_check_texts(progress, result, safe):
    """The plan's checks were written with the earlier round's report in view, and the plan's names are
    plan_basis's keys."""
    for c in (progress.get("checks") or []) + (result.get("checks") or []):
        if not safe([c.get("text", "")], ""):
            c["text"] = ""
        c["exploratory"] = [n for n in c.get("exploratory", []) if safe([n], "")]
    if isinstance(result.get("plan_basis"), dict):
        result["plan_basis"] = {k: v for k, v in result["plan_basis"].items() if safe([k], "")}


def withhold_result(result, hidden, reason):
    """The draft, sentence checks, judgments, hypotheses, sections and mechanism text; a calculation keeps
    its numbers, not the quotes of withheld records."""
    result["withheld"] = reason
    result["draft"] = ""
    for key in ("review", "assessment", "mechanism", "sections"):
        if result.get(key):
            result[key] = blank(result[key])
    for c in result.get("computations") or []:
        for o in c.get("operands") or []:
            if o.get("ref") in hidden:
                o["quote"] = ""


def withhold_round(value, progress, result, hidden, reason):
    """The round's own model text grew out of the earlier report too, so all of it goes, not field by field
    (a fact's text named the earlier project while its quote came from a record still readable). What stays
    as decided above: quotes whose own record is readable, the terms and check texts found safe, the plan
    basis left, the stop reason and the user's question."""
    kept = kept_in_round(progress, result, hidden)
    progress, result = withhold(progress), withhold(result)
    for f, quote in zip(progress.get("facts") or [], kept["quotes"]):
        f["quote"] = quote
    for q, terms in zip(progress.get("queries") or [], kept["queries"]):
        q["terms"] = terms
    for a, terms in zip(progress.get("actions") or [], kept["actions"]):
        if terms is not None:
            a["args"]["terms"] = terms
    for key, where in (("progress", progress.get("checks") or []), ("result", result.get("checks") or [])):
        for c, (check_text, exploratory) in zip(where, kept["checks"][key]):
            c.update(text=check_text, exploratory=exploratory)
    for c, quoted in zip(result.get("computations") or [], kept["operands"]):
        for o, quote in zip(c.get("operands") or [], quoted):
            o["quote"] = quote
    if progress:
        progress["stop"] = kept["stops"][0]
        value["progress"] = progress
    if result:
        result.update(plan_basis=kept["basis"], stop=kept["stops"][1], withheld=reason)
        value["result"] = result


def kept_in_round(progress, result, hidden):
    """What withhold_round puts back after withholding the round's text."""
    facts = progress.get("facts") or []
    return {
        "quotes": [f.get("quote", "") if f.get("ref") not in hidden else "" for f in facts],
        "queries": [q.get("terms", []) for q in progress.get("queries") or []],
        "actions": [a.get("args", {}).get("terms") for a in progress.get("actions") or []],
        "checks": {
            key: [(c.get("text", ""), c.get("exploratory", [])) for c in where]
            for key, where in (
                ("progress", progress.get("checks") or []),
                ("result", result.get("checks") or []),
            )
        },
        "operands": [
            [o.get("quote", "") if o.get("ref") not in hidden else "" for o in c.get("operands") or []]
            for c in result.get("computations") or []
        ],
        "basis": result.get("plan_basis"),
        "stops": (progress.get("stop"), result.get("stop")),
    }


def hidden_by_analysis(ids, *, own=True) -> dict:
    """{analysis_id: {ref: reason}} for the given analyses that cite a source not readable now, through
    their earlier rounds too (a follow-up's text grew out of its parent's report). An earlier round's
    material is named "上一轮<id>:E3". own=False checks only the earlier rounds."""
    ids = list(ids)
    if not ids:
        return {}
    broken = set()
    with db.session() as s:
        chains = {}
        for a in ids:
            try:
                chains[a] = ([a] if own else []) + lineage.lineage(s, a)
            except lineage.UnknownLineage:  # a chain not followed to its start is not known to be readable
                chains[a], _ = ([a] if own else []), broken.add(a)
        wanted = {x for chain in chains.values() for x in chain}
        rows = (
            s.execute(
                select(db.Evidence.analysis_id, db.Evidence.ref, db.Evidence.source).where(
                    db.Evidence.analysis_id.in_(list(wanted))
                )
            ).all()
            if wanted
            else []
        )
    readable = readable_sources()
    by_analysis = {}
    for analysis_id, ref, source in rows:
        by_analysis.setdefault(analysis_id, []).append({"ref": ref, "source": source})
    found = {}
    for a, chain in chains.items():
        hidden = {"上游轮次": "上游链无法追溯完整，授权状态无法确认"} if a in broken else {}
        for x in chain:
            for ref, reason in hidden_refs(by_analysis.get(x, []), readable).items():
                hidden[ref if x == a else f"上一轮{x[:8]}:{ref}"] = reason
        if hidden:
            found[a] = hidden
    return found


def _load_pdf_chains(ids: list[str], *, own: bool) -> tuple[dict[str, list[str]], list, dict]:
    with db.session() as s:
        chains: dict[str, list[str]] = {}
        for a in ids:
            try:
                chains[a] = ([a] if own else []) + lineage.lineage(s, a)
            except lineage.UnknownLineage:
                chains[a] = [a] if own else []
        wanted = {x for chain in chains.values() for x in chain}
        if not wanted:
            return chains, [], {}
        ev_rows = s.execute(
            select(
                db.Evidence.analysis_id,
                db.Evidence.ref,
                db.Evidence.source,
                db.Evidence.record_id,
                db.Evidence.version_id,
                db.Evidence.meta,
            ).where(db.Evidence.analysis_id.in_(list(wanted)))
        ).all()
        res_rows = dict(
            s.execute(
                select(db.Analysis.id, db.Analysis.result).where(db.Analysis.id.in_(list(wanted)))
            ).all()
        )
    return chains, ev_rows, res_rows


def _pdf_held_by_analysis(ids, *, own: bool = True) -> dict[str, dict[str, dict]]:
    """Batch-find {analysis_id: {ref_key: info}} for analyses citing unpassed PDF versions (no N+1)."""
    unique_ids = list(dict.fromkeys(ids))
    if not unique_ids:
        return {}
    chains, ev_rows, res_rows = _load_pdf_chains(unique_ids, own=own)
    if not ev_rows:
        return {}
    by_analysis: dict[str, list[dict]] = {}
    all_rows: list[dict] = []
    for aid, ref, source, record_id, version_id, meta in ev_rows:
        item = {
            "ref": f"{aid}:{ref}",
            "orig_ref": ref,
            "source": source,
            "record_id": record_id,
            "version_id": version_id,
            "url": (meta or {}).get("url"),
        }
        by_analysis.setdefault(aid, []).append(item)
        all_rows.append(item)
    held_all = _pdf_held_items(all_rows)
    if not held_all:
        return {}
    cited_held: dict[str, dict[str, dict]] = {}
    for aid, items in by_analysis.items():
        cited = _cited_refs_of(res_rows.get(aid))
        matched = {
            it["orig_ref"]: {**held_all[it["ref"]], "ref": it["orig_ref"]}
            for it in items
            if it["ref"] in held_all and it["orig_ref"] in cited
        }
        if matched:
            cited_held[aid] = matched
    return _collect_chain_pdf_held(chains, cited_held)


def _collect_chain_pdf_held(
    chains: dict[str, list[str]], cited_held: dict[str, dict[str, dict]]
) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for a, chain in chains.items():
        found: dict[str, dict] = {}
        for x in chain:
            for ref, info in cited_held.get(x, {}).items():
                found[ref if x == a else f"上一轮{x[:8]}:{ref}"] = info
        if found:
            out[a] = found
    return out


def redact_summaries(values: list[dict]) -> list[dict]:
    """The analysis list carries each analysis's assessment: same rule as the detail."""
    target_ids = [v["id"] for v in values if (v.get("result") or {}).get("assessment")]
    hidden_in = hidden_by_analysis(target_ids)
    pdf_in = _pdf_held_by_analysis([v["id"] for v in values if v.get("result")])
    for v in values:
        hidden, pdf_cited = hidden_in.get(v["id"]), pdf_in.get(v["id"])
        if not hidden and not pdf_cited:
            continue
        res = v["result"]
        assessment = blank(res["assessment"]) if res.get("assessment") else res.get("assessment")
        msg = _combined_notice(hidden or {}, {}, pdf_cited or {}, {})
        updated = dict(res, assessment=assessment, withheld=msg)
        if pdf_cited:
            updated["parse_gate_held"] = True
            updated["parse_gate_originals"] = [pdf_cited[r] for r in sorted(pdf_cited)]
        v["result"] = updated
    return values


def redact_observation(row: dict, readable) -> dict:
    reason = withheld(row["source"], readable)
    return dict(row, title="", lead="", reason="", withheld=reason) if reason else row


def redact_topics(values: list[dict]) -> list[dict]:
    """Topics and their observations copy record titles and triage text: a topic created from a record
    whose source cannot be read now shows no title; such records' titles, reasons, event details
    (titles, object names) are withheld; a reading keeps only its ids, check and the reason. Record ids and
    states stay."""
    readable = readable_sources()
    with db.session() as s:
        created = dict(
            s.execute(
                select(db.Observation.topic_id, db.Observation.source)
                .join(
                    db.TopicEvent,
                    (db.TopicEvent.topic_id == db.Observation.topic_id) & (db.TopicEvent.kind == "created"),
                )
                .where(db.Observation.topic_id.in_([v["id"] for v in values]))
                .where(db.Observation.record_id == db.TopicEvent.detail["record"].as_string())
            ).all()
        )
    out = []
    for v in values:
        v = copy.deepcopy(v)
        reason = withheld(created[v["id"]], readable) if v["id"] in created else None
        if reason or (readable is None):
            v.update(title="（专题标题暂不显示）", summary="", withheld=reason or withheld("", None))
        if "observations" in v:
            sources = {o["record_id"]: o["source"] for o in v["observations"]}
            v["observations"] = [redact_observation(o, readable) for o in v["observations"]]
            for e in v.get("events", []):
                record = e.get("record")
                if record and withheld(sources.get(record, ""), readable):
                    for key in ("title", "objects", "object", "metric", "scope", "unit", "quote"):
                        if key in e:
                            e[key] = [] if isinstance(e[key], list) else ""
                    e["withheld"] = withheld(sources.get(record, ""), readable)
        out.append(v)
    return _apply_topic_pdf_redaction(out)


def _apply_topic_pdf_redaction(values: list[dict]) -> list[dict]:
    """Withhold topic summaries whose latest analysis cites unpassed PDF versions."""
    aids = [v["last_analysis_id"] for v in values if v.get("last_analysis_id")]
    pdf_in = _pdf_held_by_analysis(aids)
    if not pdf_in:
        return values
    for v in values:
        pdf_cited = pdf_in.get(v.get("last_analysis_id") or "")
        if pdf_cited:
            v["summary"] = ""
            v["parse_gate_held"] = True
            if not v.get("withheld"):
                v["withheld"] = _pdf_report_notice(pdf_cited)
    return values


@app.get("/api/options", dependencies=api)
def options():
    s = settings()
    return {
        "sources": s.sources,
        "demo_sources": s.demo_sources,
        "directions": sorted(analyses.DIRECTIONS),
        "methods": ["planner", "baseline"],
        "configured": {
            "model": bool(s.llm_base_url and s.llm_model),
            "planner": bool(s.planner_url),
            "biocheck": bool(s.biocheck_url),
            "mechevidence": bool(s.mechevidence_url),
            "weknora": s.semantic_search,
        },
        "limits": {"max_steps": s.max_steps, "max_reads": s.max_reads, "max_llm_calls": s.max_llm_calls},
        "monitor": {"enabled": s.monitor_enabled, "auto_analysis": s.auto_analysis},
    }


class SeedRecord(BaseModel):
    source: str = Field(max_length=80)
    record_id: str = Field(max_length=400)
    version_id: str | None = Field(default=None, max_length=128)


class Ask(BaseModel):
    question: str = Field(min_length=4, max_length=2000)
    direction: Literal["pipeline", "science", "business", "public_health", "policy"]
    method: Literal["planner", "baseline"] = "planner"
    is_demo: bool = False
    sources: list[str] | None = None
    cutoff: datetime | None = Field(default=None, description="历史回放的截止时间，必须带时区")
    replay_mode: Literal["current", "operational_replay", "public_history_reconstruction"] | None = Field(
        default=None,
        description="哪些资料可见。不给：有 cutoff 按公开历史重建，没有按当前；current 不带 cutoff；"
        "另两种必须带 cutoff",
    )
    scope_record_ids: list[str] = Field(default=[], description="只在这些记录里检索和阅读（固定材料集）")
    topic_id: str | None = Field(
        default=None,
        max_length=36,
        description="任务挂在这个专题名下（t1 选样的 submit.topic_id）；专题必须存在，is_demo 与本任务一致",
    )
    seed_records: list[SeedRecord] = Field(
        default=[],
        max_length=8,
        description="先读这些固定版本的记录（t1 选样的 submit.seed_records）；只是阅读线索，不赋予确认状态",
    )


def fabric_capabilities() -> SourceCapabilities:
    """Fabric's source capabilities as of this request (what may be chosen for a new analysis)."""
    try:
        return SourceCapabilities.parse(Fabric(settings()).sources())
    except (FabricError, httpx.HTTPError, CapabilityError):
        raise analyses.CapabilitiesUnavailable from None


@app.post("/api/analyses", dependencies=analyst)
def ask(body: Ask):
    if body.topic_id:
        with db.session() as s:
            topic = s.get(db.Topic, body.topic_id)
        if topic is None or topic.is_demo != body.is_demo:
            raise analyses.InvalidInput("topic_not_found")
    row = analyses.create(
        capabilities=fabric_capabilities,
        question=body.question,
        direction=body.direction,
        method=body.method,
        is_demo=body.is_demo,
        sources=body.sources,
        cutoff=body.cutoff.isoformat() if body.cutoff else None,
        replay_mode=body.replay_mode,
        scope_record_ids=body.scope_record_ids,
        topic_id=body.topic_id,
        seed_records=[seed.model_dump(exclude_none=True) for seed in body.seed_records],
    )
    return analyses.view(row)


class Followup(BaseModel):
    question: str = Field(min_length=4, max_length=2000)
    about: str | None = Field(
        default=None,
        max_length=100,
        description="一条命题的编号（prop_id），必须是这份分析或它之前几轮的命题；追问只重新判断这一条",
    )


@app.post("/api/analyses/{analysis_id}/followup", dependencies=analyst)
def followup(analysis_id: str, body: Followup):
    parent = analyses.get(analysis_id)
    # a report whose sources (through its earlier rounds) cannot be read now is not handed on; the run
    # checks again when it uses it
    previous = (
        parent.id not in hidden_by_analysis([parent.id])
        and parent.id not in _pdf_held_by_analysis([parent.id])
    )
    reassess = []
    if body.about:
        if not previous:  # nothing of it is handed on while its sources cannot be read
            raise analyses.InvalidInput("about_analysis_not_readable")
        reassess = analyses.reassessing(parent, body.about)
    row = analyses.create(
        previous=previous,
        reassess=reassess,
        question=body.question,
        direction=parent.input["direction"],
        method=parent.method,
        is_demo=parent.input["is_demo"],
        sources=parent.input["sources"],
        cutoff=parent.input.get("cutoff"),
        replay_mode=parent.input.get("replay_mode"),
        scope_record_ids=parent.input.get("scope_record_ids", ()),
        investigation_id=parent.investigation_id,
        parent_id=parent.id,
        trigger="followup",
    )
    return analyses.view(row)


@app.get("/api/analyses", dependencies=api)
def list_analyses(investigation_id: str | None = None, limit: int = 30):
    with db.session() as s:
        query = select(db.Analysis).order_by(db.Analysis.created_at.desc()).limit(min(limit, 100))
        if investigation_id:
            query = query.where(db.Analysis.investigation_id == investigation_id)
        rows = list(s.scalars(query))
    return redact_summaries([analyses.view(r) for r in rows])


@app.get("/api/analyses/{analysis_id}", dependencies=api)
def get_analysis(analysis_id: str):
    return redact(analyses.view(analyses.get(analysis_id), full=True))


@app.get("/api/analyses/{analysis_id}/evidence/{ref}", dependencies=api)
def evidence(analysis_id: str, ref: str):
    item = analyses.evidence_text(analysis_id, ref)
    reason = withheld(item["source"], readable_sources())
    if reason:
        keep = ("ref", "source", "record_id", "version_id")
        return {**{k: item[k] for k in keep}, "title": "", "text": "", "url": None, "withheld": reason}
    pdf_held = _pdf_held_items([item])
    if item["ref"] in pdf_held:
        info = pdf_held[item["ref"]]
        keep = ("ref", "source", "record_id", "version_id")
        return {
            **{k: item[k] for k in keep},
            "title": "",
            "text": "",
            "url": item.get("url"),
            "original_path": info["original_path"],
            "parse_gate_held": True,
            "withheld": _pdf_item_notice(info),
        }
    return item


def held_notice(result) -> str:
    """The export's line above the draft of a report that is marked 待核 (views.publication): the draft goes
    out with it, never as a finished report."""
    if result.get("publishable") is not False:
        return ""
    status, reason = result.get("report_status", "NOT_RUN"), result.get("hold_reason") or "未通过核验"
    return (
        f"（报告待核：核验状态 {status}，{reason}。"
        "以下稿件没有通过 BioCheck 核验，不是定稿；核验意见附在文末）"
    )


def _check_export_allowed(result: dict) -> None:
    """Hard-block export for reports citing unpassed PDF versions (HTTP 403)."""
    if result.get("parse_gate_held"):
        raise HTTPException(403, detail=result.get("withheld") or PDF_GATE_REASON)


@app.get("/api/analyses/{analysis_id}/export", dependencies=api, response_class=PlainTextResponse)
def export(analysis_id: str):
    value = redact(analyses.view(analyses.get(analysis_id), full=True))
    result = value["result"] or {}
    _check_export_allowed(result)
    held = held_notice(result)
    lines = [
        f"# {value['question']}",
        "",
        f"- 方法：{value['method']}　状态：{value['state']}　核验：{result.get('report_status', 'NOT_RUN')}",
        f"- 截止时间：{value['cutoff'] or '当前'}　模型调用：{result.get('usage', {}).get('llm_calls', 0)}",
        "",
        *([held, ""] if held else []),
        result.get("withheld") or result.get("draft") or "（没有生成报告）",
        "",
        "## 材料",
        "",
    ]
    for e in value["evidence"]:
        if e.get("withheld"):
            lines.append(f"- [{e['ref']}] {e['withheld']}（{e['source']} {e['record_id']}）")
            continue
        lines.append(
            f"- [{e['ref']}] {e['title']}（{e['source']} {e['record_id']}，版本 {e['version_id'][:12]}，"
            f"{e['published_at'] or '日期未知'}{'，未核实' if not e['verified'] else ''}）"
        )
    assessment = result.get("assessment") or {}
    if assessment.get("judgments"):
        lines += ["", "## 判断", ""]
        checked = {"supported": "核验通过", "contradicted": "与原文矛盾", "unverified": "未核验通过"}
        level = {"low": "低", "medium": "中", "high": "高", "unknown": "未知"}
        for j in assessment["judgments"]:
            lines.append(
                f"- {j['question']}：{j['conclusion']}（{checked.get(j.get('check'), '未核验')}，"
                f"置信 {j['confidence']}，真实性 {level.get(j['credibility'], j['credibility'])}，"
                f"潜在影响 {level.get(j['consequence'], j['consequence'])}，优先级 {j['priority']}）"
                f"待证实：{j['unproven']}"
            )
    # BioCheck's opinion on the sentences it did not support, so a draft marked 待核 says where it is weak
    claims = [c for c in (result.get("review") or {}).get("claims") or [] if c.get("verdict") != "supported"]
    if claims:
        lines += ["", "## 逐句核验意见（未通过的句子）", ""]
        for c in claims:
            says = f"{c.get('text', '')} {c.get('reason') or ''}".strip()
            lines.append(f"- 第 {c.get('index')} 句（{c.get('verdict')}）{says}")
    return "\n".join(lines)


class ReviewIn(BaseModel):
    action: Literal["confirm", "reject", "flag_source", "set_alert"]
    analysis_id: str | None = None
    sentence: int | None = Field(default=None, description="confirm / reject：BioCheck 的句子序号")
    evidence_ref: str | None = Field(default=None, description="flag_source：材料编号，如 E3")
    topic_id: str | None = Field(default=None, description="set_alert：专题")
    alert: Literal["normal", "important", "urgent"] | None = None
    note: str = Field(default="", max_length=2000)


@app.post("/api/reviews")
def add_review(body: ReviewIn, user: db.User = Depends(require("analyst"))):
    """A person's decision on a sentence, a material or a topic's alert. Rejecting a sentence or flagging
    a material owes the analysis's topic a new analysis ("analyst_review")."""
    return analyses.review(user, **body.model_dump())


@app.get("/api/reviews", dependencies=api)
def list_reviews(analysis_id: str | None = None, topic_id: str | None = None, limit: int = 50):
    rows = analyses.reviews(analysis_id=analysis_id, topic_id=topic_id, limit=min(limit, 200))
    aids = {r["analysis_id"] for r in rows if r["analysis_id"]}
    hidden_in = hidden_by_analysis(aids)
    pdf_in = _pdf_held_by_analysis(aids)
    out = []
    for r in rows:
        aid = r["analysis_id"]
        if aid in hidden_in or aid in pdf_in:
            msg = _combined_notice(hidden_in.get(aid, {}), {}, pdf_in.get(aid, {}), {})
            out.append(dict(r, note="", withheld=msg))
        else:
            out.append(r)
    return out


@app.get("/api/investigations", dependencies=api)
def investigations(limit: int = 30):
    with db.session() as s:
        rows = list(
            s.scalars(select(db.Investigation).order_by(db.Investigation.created_at.desc()).limit(limit))
        )
        counts = dict(
            s.execute(
                select(db.Analysis.investigation_id, func.count()).group_by(db.Analysis.investigation_id)
            ).all()
        )
    return [
        {
            "id": r.id,
            "question": r.question,
            "direction": r.direction,
            "is_demo": r.is_demo,
            "topic_id": r.topic_id,
            "created_at": r.created_at.isoformat(),
            "analyses": counts.get(r.id, 0),
        }
        for r in rows
    ]


@app.get("/api/measure-coverage", dependencies=api)
def measure_coverage(
    is_demo: bool = False, version_id: str | None = None, state: str | None = None, limit: int = 100
):
    """Read-only history: the reading plans of the radar's own measurement chain from before Fabric took it
    over (frozen, README 决策 0010) - per fixed version, what of its cleaned text a model read, what was
    left unread and why, the checker versions its recorded checks stand under (as stored), and the plans by
    state. Fabric's coverage of its own reading is /api/fabric/measure-coverage there."""
    s = settings()
    where = (db.RecordRead.workspace_id == s.workspace_id, db.RecordRead.is_demo == is_demo)
    with db.session() as session:
        q = select(db.RecordRead).where(*where)
        if version_id:
            q = q.where(db.RecordRead.version_id == version_id)
        if state:
            q = q.where(db.RecordRead.state == state)
        rows = list(session.scalars(q.order_by(db.RecordRead.id.desc()).limit(max(1, min(limit, 500)))))
        items = [
            {
                **measure_history.coverage(session, r),
                "source": r.source,
                "record_id": r.record_id,
                "processor_version": r.processor_version,
                "text_sha256": r.text_sha256,
                "artifact_key": r.artifact_key,
                "current": r.superseded_by_id is None,  # a replaced plan is kept, not read on
                "supersedes_id": r.supersedes_id,
                "superseded_by_id": r.superseded_by_id,
            }
            for r in rows
        ]
        by_state = dict(
            session.execute(
                select(db.RecordRead.state, func.count()).where(*where).group_by(db.RecordRead.state)
            ).all()
        )
    return {"is_demo": is_demo, "plans_by_state": by_state, "items": items}


@app.get("/api/topics", dependencies=api)
def topics(is_demo: bool = False):
    with db.session() as s:
        rows = list(
            s.scalars(
                select(db.Topic).where(db.Topic.is_demo == is_demo).order_by(db.Topic.last_activity_at.desc())
            )
        )
        gates = level_gates(s, rows)
    return redact_topics([topic_view(t, gates[t.id]) for t in rows])


@app.get("/api/topics/{topic_id}", dependencies=api)
def topic(topic_id: str):
    with db.session() as s:
        row = s.get(db.Topic, topic_id)
        gate = level_gates(s, [row])[row.id] if row else None
    if row is None:
        raise analyses.NotFound(topic_id)
    return redact_topics([topic_view(row, gate, events=True)])[0]


class Tick(BaseModel):
    is_demo: bool = False
    cutoff: datetime | None = None
    clock: datetime | None = None


@app.post("/api/monitor/tick", dependencies=analyst)
def tick(body: Tick):
    """Run one monitoring round now. Simulations and replays pass a source clock or cutoff."""
    return monitor.tick(is_demo=body.is_demo, cutoff=body.cutoff, clock=body.clock)


@app.get("/api/monitor/observations", dependencies=api)
def observations(is_demo: bool = False, limit: int = 50):
    with db.session() as s:
        rows = list(
            s.scalars(
                select(db.Observation)
                .where(db.Observation.is_demo == is_demo)
                .order_by(db.Observation.available_at.desc())
                .limit(min(limit, 200))
            )
        )
    readable = readable_sources()
    return [redact_observation({**observation_view(o), "topic_id": o.topic_id}, readable) for o in rows]


def source_row(fabric: Fabric, source: str, cursor, now: datetime, quiet_hours: int) -> dict:
    """Three things kept apart: Fabric's crawl-task status, the radar's last new record, and the
    newest material's publication time. No combined freshness score."""
    last_new = cursor.last_new_at.isoformat() if cursor and cursor.last_new_at else None
    row = {"source": source, "last_new_at": last_new}
    try:
        health = fabric.source_health(source)
        collection = health.get("collection") or {}
        row["collection"] = {
            k: collection.get(k)
            for k in ("state", "last_recorded_success_at", "last_recorded_failure_at", "scope", "coverage")
        }
        row["failed_tasks"] = [
            {k: w.get(k) for k in ("watch_id", "scope", "window_ended_at")}
            for w in health.get("watches") or []
            if w.get("state") == "failed"
        ]
        latest = fabric.latest(source, is_demo=False)
        head = fabric.head(source, is_demo=False)
        row["latest_published_at"] = time_value((latest or {}).get("published_at"))
        row["lag"] = head - cursor.after_seq if cursor else None
    except (FabricError, httpx.HTTPError) as exc:
        row["collection"] = {"state": "unavailable", "error": getattr(exc, "code", type(exc).__name__)}
        row["failed_tasks"], row["latest_published_at"], row["lag"] = [], None, None
    last = parse_time(cursor.last_new_at) if cursor and cursor.last_new_at else None
    quiet = last is None or now - last > timedelta(hours=quiet_hours)
    if row["failed_tasks"]:
        row["note"] = "采集任务失败：" + "、".join(t["watch_id"] or "?" for t in row["failed_tasks"])
    elif quiet and row["collection"].get("state") in {None, "unknown", "unavailable"}:
        row["note"] = "长时间无新增，采集状态待核"
    else:
        row["note"] = ""
    return row


@app.get("/api/sources", dependencies=api)
def source_status():
    """Monitored sources: collection status, last new record, newest publication time; and today's
    automatic token use against the daily ceiling."""
    s = settings()
    fabric = Fabric(s)
    with db.session() as session:
        live = select(db.Cursor).where(db.Cursor.is_demo.is_(False))
        cursors = {c.source: c for c in session.scalars(live)}
    now = db.now()
    return {
        "sources": [
            source_row(fabric, source, cursors.get(source), now, s.quiet_hours)
            for source in (s.monitor_sources or s.sources)
        ],
        "auto_tokens_today": analyses.auto_tokens_today(),
        "daily_auto_tokens": s.daily_auto_tokens,
    }


@app.get("/api/usage", dependencies=api)
def usage():
    with db.session() as s:
        rows = s.execute(
            select(
                func.date(db.LlmCall.created_at),
                db.LlmCall.service,
                func.count(),
                func.sum(db.LlmCall.requests),
                func.sum(db.LlmCall.total_tokens),
            )
            .group_by(func.date(db.LlmCall.created_at), db.LlmCall.service)
            .order_by(func.date(db.LlmCall.created_at).desc())
            .limit(90)
        ).all()
    return [
        {
            "day": str(day),
            "service": service,
            "calls": calls,
            "requests": int(requests or 0),
            "tokens": int(tokens or 0),
        }
        for day, service, calls, requests, tokens in rows
    ]


class MarkIn(BaseModel):
    mark: Literal["worth", "not_worth", "known", "none"]


@app.get("/api/cards", dependencies=api)
def cards_list(day: str | None = None, status: str = "ready", limit: int = 50, week: str | None = None):
    from bioradar.research import cards

    try:
        monday = datetime.strptime(week, "%Y-%m-%d").date() if week else None
    except ValueError:
        raise HTTPException(422, "week must be a date, YYYY-MM-DD") from None
    with db.session() as s:
        q = select(db.InsightCard).where(db.InsightCard.status == status)
        if day:
            q = q.where(db.InsightCard.day == day)
        if monday:
            q = q.where(db.InsightCard.week == monday)
        rows = list(s.scalars(q.order_by(db.InsightCard.created_at.desc()).limit(min(limit, 200))))
        rows.sort(key=lambda r: (r.day, r.order_key), reverse=False)
        marks = cards.marks_of(s, [r.signal_id for r in rows])
        return [cards.card_view(r, marks.get(r.signal_id, [])) for r in rows]


@app.get("/api/brief", dependencies=api)
def week_brief(week: str):
    from bioradar.research import brief

    try:
        monday = datetime.strptime(week, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "week must be a date, YYYY-MM-DD") from None
    if monday.weekday() != 0:
        raise HTTPException(400, "week must be a Monday")
    return brief.week_brief(monday)


@app.get("/api/trials/{nct}", dependencies=api)
def trial_one(nct: str):
    """M58: one trial as the registry has it now (and what changed against its earlier version, if Fabric holds
    one). Read only; asks Fabric, writes nothing."""
    from bioradar.research import trial_view

    nct = nct.upper()
    if not trial_view.NCT.match(nct):
        raise HTTPException(400, "nct must look like NCT01234567")
    try:
        got = trial_view.trial_view(nct)
    except Exception as exc:  # Fabric down or slow: the page leaves this block out
        logging.getLogger("bioradar").warning("trial view %s: %s", nct, exc)
        raise HTTPException(503, "registry store not reachable") from None
    if got is None:
        raise HTTPException(404, "no such trial")
    return got


@app.get("/api/vocab", dependencies=api)
def vocab_tables():
    """The site's one Chinese word table for the registry codes: {phase, status, sponsor_class, value_type}, each
    {code: Chinese} (bioradar/vocab.py)."""
    from bioradar import vocab

    return vocab.tables()


@app.get("/api/trials/{nct}/card", dependencies=api)
def trial_card(nct: str):
    """M58: the newest ready card of one trial, the page's own cut of it (no model, no rules version). 404 when
    the trial has none. Read only."""
    from bioradar.research import trial_view

    nct = nct.upper()
    if not trial_view.NCT.match(nct):
        raise HTTPException(400, "nct must look like NCT01234567")
    got = trial_view.ready_card(nct)
    if got is None:
        raise HTTPException(404, "no ready card")
    return got


@app.get("/api/overdue", dependencies=api)
def overdue_list(
    update_kind: str | None = None, stock: bool | None = None, limit: int = 2000, cleared: bool = False
):
    from bioradar.research import overdue

    if update_kind is not None and update_kind not in overdue.UPDATE_KINDS:
        raise HTTPException(422, f"update_kind must be one of {', '.join(overdue.UPDATE_KINDS)}")
    return overdue.listing(update_kind, stock, max(1, min(limit, overdue.LIST_MAX)), cleared)


@app.get("/api/cards/{card_id}", dependencies=api)
def card_get(card_id: str):
    from bioradar.research import cards

    with db.session() as s:
        row = s.get(db.InsightCard, card_id)
        if row is None:
            raise analyses.NotFound(card_id)
        return cards.card_view(row, cards.marks_of(s, [row.signal_id]).get(row.signal_id, []))


@app.post("/api/cards/{card_id}/mark")
def card_mark(card_id: str, body: MarkIn, user: db.User = Depends(require("analyst"))):
    with db.session() as s:
        card = s.get(db.InsightCard, card_id)
        if card is None:
            raise analyses.NotFound(card_id)
        s.add(
            db.CardMark(
                card_id=card_id,
                signal_id=card.signal_id,
                user_id=user.id,
                user_name=user.name,
                mark=body.mark,
            )
        )
    return {"card_id": card_id, "mark": body.mark}


@app.get("/api/eval/latest", dependencies=api)
def eval_latest():
    """The latest replay evaluation of the whole bank (M33-R5). Internal: no page shows it (08)."""
    from bioradar.research import evaluate

    return evaluate.latest() or {"run": None}
