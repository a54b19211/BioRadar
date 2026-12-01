"""The people's routes for judgments (M60). Reads: any signed-in person. Writes: reviewer or admin; the person's name is
the one that signed in (never from the body). Atlas does the writing and keeps the record; the radar then follows up
(judgments.py). Nothing here is on the public gateway's allow-list, so the public port cannot reach any of it."""

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from bioradar import judgments
from bioradar.adapters.atlas import Atlas, AtlasError
from bioradar.config import settings

read_router = APIRouter(prefix="/api/judgments")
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


@read_router.get("/pending")
def get_pending(
    kind: str | None = Query(None, pattern="^(country|same_drug|not_drug_name|same_company)$"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
):
    return judgments.ranked(_call(atlas().judgments_pending, kind), offset=offset, limit=limit)


@read_router.get("/trail")
def get_trail(
    kind: str | None = Query(None, pattern="^(country|same_drug|same_company)$"),
    by: str | None = Query(None, max_length=100),
    since: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    cursor: int | None = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=100),
):
    out = _call(atlas().judgments_trail, kind=kind, by=by, since=since, cursor=cursor, limit=limit)
    follow = judgments.follow_of([r["judgment_id"] for r in out["rows"]])
    for r in out["rows"]:
        r["follow"] = follow.get(r["judgment_id"])
    return out


@read_router.get("/object/{object_id:path}")
def get_object(object_id: str):
    return _call(atlas().judgments_object, object_id)
