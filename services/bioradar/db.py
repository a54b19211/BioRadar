"""PostgreSQL tables. Evidence text is stored once in `evidence`; model calls once in `llm_calls`."""

import secrets
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime
from functools import lru_cache

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from bioradar import guard
from bioradar.dsn_safe import safe_create_engine
from bioradar.config import settings

Json = JSON().with_variant(JSONB(), "postgresql")


def new_id() -> str:
    return str(uuid.uuid4())


def artifact_key(processor_version, text_sha256) -> str:
    """One cleaned artifact of a fixed version: its processor and text hash ("" when not one)."""
    return f"{processor_version}:{text_sha256}" if processor_version and text_sha256 else ""


def now() -> datetime:
    return datetime.now(UTC)


def new_public_id() -> str:
    """The account number Atlas keeps instead of a person's name: u + 6 hex digits, set when the account is made."""
    return "u" + secrets.token_hex(3)


class Base(DeclarativeBase):
    pass


class Investigation(Base):
    __tablename__ = "investigations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(String(100))
    question: Mapped[str] = mapped_column(Text)
    direction: Mapped[str] = mapped_column(String(30))  # one of analyses.DIRECTIONS
    is_demo: Mapped[bool] = mapped_column(Boolean)
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Analysis(Base):
    __tablename__ = "analyses"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    investigation_id: Mapped[str] = mapped_column(ForeignKey("investigations.id"), index=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("analyses.id"))
    trigger: Mapped[str] = mapped_column(String(30))  # manual | followup | topic | material_update | replay
    method: Mapped[str] = mapped_column(String(30))  # planner | baseline
    state: Mapped[str] = mapped_column(String(20), default="queued")  # queued | running | completed | failed
    stage: Mapped[str] = mapped_column(String(30), default="plan")
    input: Mapped[dict] = mapped_column(Json)
    input_hash: Mapped[str] = mapped_column(String(64))
    progress: Mapped[dict] = mapped_column(Json, default=dict)
    result: Mapped[dict | None] = mapped_column(Json)
    error_code: Mapped[str | None] = mapped_column(String(100))
    lease_token: Mapped[str | None] = mapped_column(String(64))  # the worker that holds the lease (fencing)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("investigation_id", "input_hash"),)


class Evidence(Base):
    __tablename__ = "evidence"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.id"), index=True)
    ref: Mapped[str] = mapped_column(String(10))  # E1, E2 ... assigned by the radar
    source: Mapped[str] = mapped_column(String(80))
    record_id: Mapped[str] = mapped_column(String(400))
    version_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(Text)
    published_at: Mapped[str | None] = mapped_column(String(40))
    available_at: Mapped[str | None] = mapped_column(String(40))
    material_kind: Mapped[str | None] = mapped_column(String(40))
    verified: Mapped[bool] = mapped_column(Boolean, default=True)
    text: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(Json, default=dict)  # url, relations, origin_group, events, text_level
    __table_args__ = (UniqueConstraint("analysis_id", "ref"),)


class LlmCall(Base):
    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    analysis_id: Mapped[str | None] = mapped_column(ForeignKey("analyses.id"), index=True)
    stage: Mapped[str] = mapped_column(String(60))
    service: Mapped[str] = mapped_column(String(30))  # radar | biocheck | mechevidence
    model: Mapped[str | None] = mapped_column(String(100))
    finish_reason: Mapped[str | None] = mapped_column(String(30))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    seconds: Mapped[float] = mapped_column(Float, default=0)
    error: Mapped[str | None] = mapped_column(String(100))
    requests: Mapped[int] = mapped_column(Integer, default=1)  # HTTP requests behind it (format retry = 2)
    # each of those requests' outcome - the HTTP status, or the error that left it
    # without an answer; the tokens are the answered ones' only
    http: Mapped[list | None] = mapped_column(Json)
    # the execution of the analysis that made the call (analyses.lease_token then); NULL: before this column
    lease_token: Mapped[str | None] = mapped_column(String(64))
    # False: the tokens above are not the provider's usage but zeros for "not known" (a service reported none,
    # or its answer could not be read); the requests were made all the same
    usage_known: Mapped[bool] = mapped_column(Boolean, default=True)
    # the authorization a professional service's model requests were made under (model_attempt_authorizations)
    authorization_ref: Mapped[str | None] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LlmOutput(Base):
    """One answer of a model call as given (measure.v10): its content and sha256, and the mechanical
    mappings applied before validation ({item, measure, from, to}); one row per attempt, append-only."""

    __tablename__ = "llm_outputs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    llm_call_id: Mapped[int] = mapped_column(ForeignKey("llm_calls.id"), index=True)
    attempt: Mapped[int] = mapped_column(Integer)
    # NULL for a request that got no answer (a professional service's receipt says so: delivered no/unknown)
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    content: Mapped[str | None] = mapped_column(Text)
    mappings: Mapped[list] = mapped_column(Json, default=list)
    # a professional service's request as its receipt archives it: the ledger row it belongs to
    # (model_attempts.attempt_id), the delivery outcome and whether the archived text is the whole answer
    attempt_id: Mapped[str | None] = mapped_column(String(64), index=True)
    delivered: Mapped[str | None] = mapped_column(String(10))
    http_status: Mapped[int | None] = mapped_column(Integer)
    truncated: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def request_count(call) -> int:
    """The HTTP requests behind a call record: as recorded, 0 included (a service that was not configured, a
    call stopped before its first request); 1 only when the record does not say (records from before the
    count, stand-ins)."""
    n = call.get("requests")
    return 1 if n is None else int(n)


def total_tokens(usage) -> int:
    """A call's total tokens as recorded, 0 included; the sum of its parts only when no total was given."""
    total = usage.get("total_tokens")
    return (
        int(total) if total is not None else usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
    )


def keep_outputs(session, llm_row, call):
    """The LlmOutput rows of one call record, for an LlmCall already flushed: llm.chat_json's "outputs",
    or those of a professional service's receipt, which also say which ledger attempt a request was,
    whether it was answered, with what status, and whether the text kept is the whole answer."""
    for o in call.get("outputs") or []:
        session.add(
            LlmOutput(
                llm_call_id=llm_row.id,
                attempt=o["attempt"],
                content_sha256=o.get("sha256"),
                content=o.get("content"),
                mappings=o.get("mappings") or [],
                attempt_id=o.get("attempt_id"),
                delivered=o.get("delivered"),
                http_status=o.get("status"),
                truncated=o.get("truncated"),
            )
        )


def usage_present(usage) -> bool:
    """Whether a usage record carries the provider's counts (a total, or prompt and completion tokens).
    {} or anything else says nothing: the cost is not known, which is not the same as zero."""

    def count(key):
        value = usage.get(key) if isinstance(usage, dict) else None
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    return count("total_tokens") or (count("prompt_tokens") and count("completion_tokens"))


def keep_call(session, call, stage: str, service: str = "radar") -> "LlmCall":
    """The LlmCall (and its outputs) of one llm.chat_json call record."""
    usage = call["usage"]
    row = LlmCall(
        stage=stage,
        service=service,
        model=call["model"],
        error=call["error"],
        finish_reason=call["finish_reason"],
        prompt_tokens=usage.get("prompt_tokens", 0),
        completion_tokens=usage.get("completion_tokens", 0),
        total_tokens=usage.get("total_tokens", 0),
        seconds=call["seconds"],
        requests=request_count(call),
        http=call.get("http"),
    )
    session.add(row)
    session.flush()
    keep_outputs(session, row, call)
    return row


def settle_call(call, read_ids, *, stage: str, status: str = "sent") -> int | None:
    """Settle the outbound records of one model call and keep the call itself (llm_calls, llm_outputs). A call
    that sent at least one request is kept as it happened - answer, usage, error - and its records take
    `status`; one stopped before its first request sent nothing and its records are not_sent. This is audit of
    an attempt that already went out: it runs even when the caller's work was revoked meanwhile (guard.audit),
    and callers check the guard again before they use the answer. Returns the llm_calls id, or None."""
    with guard.audit(), session() as s:
        reads = list(s.scalars(select(MaterialRead).where(MaterialRead.id.in_(read_ids))))
        if not request_count(call):
            for r in reads:
                r.status = "not_sent"
            return None
        row = keep_call(s, call, stage)
        for r in reads:
            r.llm_call_id, r.status = row.id, status
        return row.id


class MaterialRead(Base):
    """One record's text as sent to a model or a service (v3 6.1): stage, receiver, the material's sha256 and
    its binding — every segment's part (fixed version, raw hash, processor or parser version, renderer),
    range, hash and Fabric locators, or the literal radar text (bioradar.material). Append-only: each attempt
    is its own row (attempt 1, 2 ... per analysis, stage and ref), never replaced, with its status: prepared
    (recorded before the call), sent (the model call was made or the service answered), not_sent (no call:
    budget), withheld (stopped before the call: a source of the run's own evidence is no longer readable, or
    that cannot be confirmed) or failed (the call raised). A prepared row left behind by a worker that died
    says the material may have gone out. The text itself is not stored again: reread() rebuilds it from the
    parts."""

    __tablename__ = "material_reads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    analysis_id: Mapped[str | None] = mapped_column(ForeignKey("analyses.id"), index=True)
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_calls.id"), index=True)  # triage batches
    stage: Mapped[str] = mapped_column(String(30))  # triage | read | report | mechanism
    service: Mapped[str] = mapped_column(String(30))  # radar | biocheck | mechevidence
    ref: Mapped[str] = mapped_column(String(20))  # E1 ... in an analysis, R1 ... in a triage batch
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    # prepared | sent | not_sent | withheld | failed
    status: Mapped[str] = mapped_column(String(20), default="prepared")
    source: Mapped[str] = mapped_column(String(80))
    record_id: Mapped[str] = mapped_column(String(400))
    version_id: Mapped[str] = mapped_column(String(128))
    sha256: Mapped[str] = mapped_column(String(64))
    chars: Mapped[int] = mapped_column(Integer)
    binding: Mapped[dict] = mapped_column(Json)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    # one row per attempt (migration 0006 creates the same constraint on PostgreSQL)
    __table_args__ = (UniqueConstraint("analysis_id", "llm_call_id", "stage", "ref", "attempt"),)


def material_read(material, *, stage, service, ref, source, record_id, version_id, **links) -> MaterialRead:
    """The row for one outbound material (a bioradar.material.Material); links: analysis_id or llm_call_id."""
    binding = material.binding()
    return MaterialRead(
        stage=stage,
        service=service,
        ref=ref,
        source=source,
        record_id=record_id,
        version_id=version_id,
        sha256=binding["sha256"],
        chars=binding["chars"],
        binding=binding,
        **links,
    )


class ModelAttemptAuthorization(Base):
    """What one professional-service evaluation (MechEvidence v2) may send to a model: created by the radar
    before it calls the service, checked by the service before every model HTTP request
    (model_attempt_authorization.v1). It binds the service, the analysis and the execution (lease token) that
    asked, the evaluation key and evaluator, the fixed material versions with every source they came from,
    the mode and cutoff, an expiry and the number of requests allowed. It stores no secret and no text."""

    __tablename__ = "model_attempt_authorizations"
    ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    service: Mapped[str] = mapped_column(String(30))
    workspace_id: Mapped[str] = mapped_column(String(100))
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.id"), index=True)
    lease_token: Mapped[str | None] = mapped_column(String(64))
    evaluation_key: Mapped[str] = mapped_column(String(64))
    evaluator_id: Mapped[str] = mapped_column(String(64))
    evaluator: Mapped[dict] = mapped_column(Json)  # the model and endpoint the attempts must name
    materials: Mapped[list] = mapped_column(
        Json
    )  # [{ref, binding_sha256, parts: [{source, record_id, ...}]}]
    sources: Mapped[list] = mapped_column(
        Json
    )  # every source the materials and their earlier rounds came from
    is_demo: Mapped[bool] = mapped_column(Boolean)
    mode: Mapped[str] = mapped_column(String(40))
    cutoff: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    max_attempts: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ModelAttempt(Base):
    """One model HTTP request of an authorized evaluation, as the radar's ledger has it: prepared when the
    radar allowed it (it may have been sent from then on, whether or not an outcome ever arrives), settled
    when the service handed over what happened, refused when the radar said no (nothing was sent). Append-only
    but for the one settlement of a prepared row; a late outcome of an old execution is recorded on its own
    row and never changes what the new execution has."""

    __tablename__ = "model_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    authorization_ref: Mapped[str] = mapped_column(ForeignKey("model_attempt_authorizations.ref"), index=True)
    attempt_id: Mapped[str] = mapped_column(String(64), unique=True)
    decision_id: Mapped[str | None] = mapped_column(String(64), unique=True)  # NULL when refused
    idx: Mapped[int] = mapped_column(Integer)  # the request's number in the whole evaluation
    stage: Mapped[str] = mapped_column(String(30))
    request_body_sha256: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(100))
    endpoint_id: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20))  # prepared | settled | refused
    reason_code: Mapped[str | None] = mapped_column(String(60))  # why it was refused
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # the outcome (settled)
    delivered: Mapped[str | None] = mapped_column(String(10))  # yes | no | unknown
    http_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(200))
    response_sha256: Mapped[str | None] = mapped_column(String(64))
    truncated: Mapped[bool | None] = mapped_column(Boolean)
    response_text: Mapped[str | None] = mapped_column(Text)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("authorization_ref", "idx"),)


class MechEvaluation(Base):
    """A complete MechEvidence evaluation that may be reused: keyed by the reuse key, which covers the
    proposition, the scope, the ordered materials with their bindings and every field the evaluator uses, and
    the evaluator. The first complete result stays; later ones only add a use. No material text is kept (it
    is re-read from Fabric by its binding); the response is the receipt without its raw model answers."""

    __tablename__ = "mech_evaluations"
    reuse_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    contract_version: Mapped[str] = mapped_column(String(60))
    evaluator_id: Mapped[str] = mapped_column(String(64), index=True)
    evaluator: Mapped[dict] = mapped_column(Json)
    proposition: Mapped[dict] = mapped_column(Json)
    scope: Mapped[dict] = mapped_column(Json)
    materials: Mapped[list] = mapped_column(Json)  # [{binding_sha256, binding, ...}] in request order
    sources: Mapped[list] = mapped_column(Json)  # the sources the materials came from (permission to reuse)
    response: Mapped[dict] = mapped_column(Json)
    first_analysis_id: Mapped[str | None] = mapped_column(ForeignKey("analyses.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MechEvaluationUse(Base):
    __tablename__ = "mech_evaluation_uses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.id"), index=True)
    reuse_key: Mapped[str] = mapped_column(ForeignKey("mech_evaluations.reuse_key"), index=True)
    how: Mapped[str] = mapped_column(String(10))  # computed | reused
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MechReceiptRejected(Base):
    """A 200 receipt that was not adopted (not this request's, malformed, incomplete audit, or an attempt
    set that the radar's ledger does not agree with), kept whole as failure audit. It feeds nothing."""

    __tablename__ = "mech_receipts_rejected"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("analyses.id"), index=True)
    authorization_ref: Mapped[str | None] = mapped_column(String(64), index=True)
    reason: Mapped[str] = mapped_column(
        String(40)
    )  # receipt_mismatch | receipt_invalid | audit_incomplete | ...
    response: Mapped[dict] = mapped_column(Json)
    detail: Mapped[dict] = mapped_column(Json)  # mismatch / invalid / reconciliation findings
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Topic(Base):
    __tablename__ = "topics"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(Text)
    direction: Mapped[str] = mapped_column(String(30))
    is_demo: Mapped[bool] = mapped_column(Boolean)
    state: Mapped[str] = mapped_column(
        String(20), default="emerging"
    )  # emerging | rising | cooling | dormant
    alert: Mapped[str] = mapped_column(String(20), default="normal")  # normal | important | urgent
    heat: Mapped[float] = mapped_column(Float, default=0)
    awakenings: Mapped[int] = mapped_column(Integer, default=0)
    closed: Mapped[bool] = mapped_column(Boolean, default=False)  # a closure notice was seen
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_analysis_id: Mapped[str | None] = mapped_column(String(36))
    summary: Mapped[str] = mapped_column(Text, default="")
    # An automatic analysis that is owed but not created yet (hourly cap, or the round died first).
    pending_reason: Mapped[str | None] = mapped_column(String(200))
    pending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The number the next proposition of this topic's analyses takes (research/propositions.py): read and
    # raised under the row's lock in the transaction that writes an analysis result.
    next_prop_seq: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class Observation(Base):
    """One new record seen by the monitor, with the triage result."""

    __tablename__ = "observations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(80))
    record_id: Mapped[str] = mapped_column(String(400))
    version_id: Mapped[str] = mapped_column(String(128), unique=True)
    is_demo: Mapped[bool] = mapped_column(Boolean)
    title: Mapped[str] = mapped_column(Text)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id"), index=True)
    alert: Mapped[str] = mapped_column(String(20))  # none | normal | important | urgent
    closure: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(Text, default="")
    # what daily activity counts once: a repost's original, else the same-origin group, else itself
    activity_key: Mapped[str | None] = mapped_column(String(700))
    # the triage model's view of the record (research/triage.py): whether it is medical or public-health
    # intelligence at all - related | unrelated | uncertain - and in which direction; null: no model judged it
    relevance: Mapped[str | None] = mapped_column(String(12))
    direction: Mapped[str | None] = mapped_column(String(20))


class RecordCorrection(Base):
    """A correction or retraction Fabric states for a record: recorded when the correcting
    record is seen, apart from whether any replacement value passes checking. From visible_at on, the target
    record's points (of the named version, when Fabric names one) are withdrawn from comparison; a reader
    with an earlier cutoff does not see it."""

    __tablename__ = "record_corrections"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "is_demo",
            "target_source",
            "target_record_id",
            "target_version_id",
            "by_version_id",
        ),
        Index("ix_record_corrections_target", "workspace_id", "is_demo", "target_source", "target_record_id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(100))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    target_source: Mapped[str] = mapped_column(String(80))
    target_record_id: Mapped[str] = mapped_column(String(400))
    target_version_id: Mapped[str] = mapped_column(String(128), default="")  # "" = every version
    relation: Mapped[str] = mapped_column(String(20))  # corrects | retracts
    by_source: Mapped[str] = mapped_column(String(80))
    by_record_id: Mapped[str] = mapped_column(String(400))
    by_version_id: Mapped[str] = mapped_column(String(128))
    visible_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Measurement(Base):
    """One quoted value of one metric of one object for one period, from one fixed record version.
    Series are read with available_at <= the clock, so a replay never sees a later value."""

    __tablename__ = "measurements"
    __table_args__ = (
        UniqueConstraint(
            "version_id",
            "object",
            "metric",
            "unit",
            "kind",
            "scope",
            "scope_mode",
            "period",
            "period_type",
            "period_precision",
            "family",
            "dims_key",
            "value_text",
            "artifact_key",
            name="measurements_version_series_period_domain_value_artifact_key",
        ),
        Index("ix_measurements_domain", "workspace_id", "is_demo", "domain_basis", "domain_id"),
        Index(
            "ix_measurements_series",
            "workspace_id",
            "is_demo",
            "object",
            "metric",
            "unit",
            "kind",
            "scope",
            "scope_mode",
            "period_type",
            "period_precision",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(100))
    is_demo: Mapped[bool] = mapped_column(Boolean)
    object: Mapped[str] = mapped_column(String(200), index=True)
    metric: Mapped[str] = mapped_column(String(200))
    unit: Mapped[str] = mapped_column(String(50), default="")
    # stock (level at a date) | flow (added in the period) | cumulative | rate | other: never compared across
    kind: Mapped[str] = mapped_column(String(20), default="other")
    scope: Mapped[str] = mapped_column(String(200), default="")  # coverage / population, e.g. 5个哨点
    # the domain the point belongs to: only points of one known domain are one series. basis "topic":
    # domain_id is the topic the record was placed in; "unknown": nothing is computed from the point
    domain_basis: Mapped[str] = mapped_column(String(20), default="unknown")
    domain_id: Mapped[str | None] = mapped_column(String(64))
    # the complete domain: the metric family, each required dimension with its state and proof, the
    # group key they make, and the gaps that keep the point out of automatic comparison (empty = comparable)
    family: Mapped[str] = mapped_column(String(30), default="")
    dims: Mapped[list] = mapped_column(Json, default=list)
    dims_key: Mapped[str] = mapped_column(String(400), default="")
    dims_reasons: Mapped[list] = mapped_column(Json, default=lambda: ["family_not_determined"])
    value: Mapped[float] = mapped_column(Float)
    numerator: Mapped[float | None] = mapped_column(Float)  # a rate's parts, when the quote states them
    denominator: Mapped[float | None] = mapped_column(Float)
    period: Mapped[str] = mapped_column(String(40), default="")  # as written; "" = as of the record
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(30), default="other")
    source: Mapped[str] = mapped_column(String(80))
    record_id: Mapped[str] = mapped_column(String(400))
    version_id: Mapped[str] = mapped_column(String(128))
    quote: Mapped[str] = mapped_column(Text)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # when it could be known
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now
    )  # when the radar got it
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id"), index=True)
    # set when a correction of this record gives the same object/metric/period again
    superseded_by: Mapped[int | None] = mapped_column(Integer)
    # the candidate and the check it was adopted from (NULL: a point from before checking, never in
    # the effective view); the exact checked numbers as decimal text (value/denominator floats are only
    # written when they read back equal); the period's type and precision and the scope mode, all series keys
    candidate_id: Mapped[int | None] = mapped_column(Integer, index=True)
    check_id: Mapped[int | None] = mapped_column(Integer, index=True)
    value_text: Mapped[str | None] = mapped_column(String(40))
    denominator_text: Mapped[str | None] = mapped_column(String(40))
    period_type: Mapped[str] = mapped_column(String(10), default="")
    period_precision: Mapped[str] = mapped_column(String(10), default="")
    scope_mode: Mapped[str] = mapped_column(String(30), default="")
    # the cleaned artifact the point was read from (its candidate's processor and text hash); a point
    # read again from the artifact an upgrade put in its place retires this one (retired_by: that point;
    # artifact_upgrade). A retired point is never effective. One the upgraded artifact's reading did not give
    # again is not retired: the upgrade run keeps it owed (upgrade_unconfirmed).
    artifact_key: Mapped[str] = mapped_column(String(200), default="")
    retired_by: Mapped[int | None] = mapped_column(Integer)
    retired_reason: Mapped[str | None] = mapped_column(String(40))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MeasurementCandidate(Base):
    """One measure as triage gave it: the literal texts that locate it, the final values to check,
    the
    fixed artifact it was read from (from the material binding, re-read from Fabric before any check). Only a
    consistent check whose stored values read back equal makes it a series point; otherwise it stays here as a
    lead (not_built: it could not be sent as stated, with the reason)."""

    __tablename__ = "measurement_candidates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(100))
    is_demo: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(80))
    record_id: Mapped[str] = mapped_column(String(400))
    version_id: Mapped[str] = mapped_column(String(128), index=True)
    raw_sha256: Mapped[str | None] = mapped_column(String(64))
    processor_version: Mapped[str | None] = mapped_column(String(120))
    text_sha256: Mapped[str | None] = mapped_column(String(64))
    quote_start: Mapped[int | None] = mapped_column(Integer)
    quote_end: Mapped[int | None] = mapped_column(Integer)
    measure: Mapped[dict] = mapped_column(Json)  # the triage output as given (literal texts + final forms)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | not_built | checked
    reason: Mapped[str | None] = mapped_column(String(120))
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id"), index=True)
    direction: Mapped[str | None] = mapped_column(
        String(30)
    )  # triage's direction, for a topic a series opens
    # the material_read of the window this candidate was read from (and so its model call and attempt): the
    # sources a measure cites are looked up in that send only, never in another send of the same text
    material_read_id: Mapped[int | None] = mapped_column(ForeignKey("material_reads.id"), index=True)
    corrects: Mapped[list | None] = mapped_column(
        Json
    )  # [(source, record_id, version_id)] the record corrects
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # the record's availability
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    # a known fact of an older artifact of the version located again in this artifact by its quote (that
    # candidate's id): no model read it here - its measure is the old reading, checked against this text
    relocated_from: Mapped[int | None] = mapped_column(Integer, index=True)


class MeasurementCheckTask(Base):
    """The check owed to a candidate by one checker version (an upgrade owes a new one), leased."""

    __tablename__ = "measurement_check_tasks"
    candidate_id: Mapped[int] = mapped_column(ForeignKey("measurement_candidates.id"), primary_key=True)
    checker_version: Mapped[str] = mapped_column(String(80), primary_key=True)
    state: Mapped[str] = mapped_column(String(20), default="queued")  # queued | waiting | done | blocked
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_check_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[dict | None] = mapped_column(Json)


class RecordRead(Base):
    """The reading plan of one fixed version's cleaned artifact: its windows, how far it was read
    and why it stopped. state: reading | complete | capped | paused_unreadable | failed | not_planned
    (reason says why: a composite material or not a cleaned artifact - then only the triage window was
    read)."""

    __tablename__ = "record_reads"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "is_demo", "version_id", "artifact_key", name="record_reads_version_artifact_key"
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(100))
    is_demo: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(80))
    record_id: Mapped[str] = mapped_column(String(400))
    version_id: Mapped[str] = mapped_column(String(128), index=True)
    title: Mapped[str] = mapped_column(Text, default="")
    part: Mapped[dict] = mapped_column(Json)  # the artifact's identity (bioradar.material part, no text hash)
    processor_version: Mapped[str | None] = mapped_column(String(120))
    text_sha256: Mapped[str | None] = mapped_column(String(64))
    total_chars: Mapped[int] = mapped_column(Integer)
    window_chars: Mapped[int] = mapped_column(Integer)
    overlap_chars: Mapped[int] = mapped_column(Integer)
    windows_total: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[str] = mapped_column(String(30), default="reading")
    reason: Mapped[str | None] = mapped_column(String(120))
    read_until: Mapped[int] = mapped_column(Integer, default=0)
    topic_id: Mapped[str | None] = mapped_column(String(36))
    direction: Mapped[str] = mapped_column(String(30), default="public_health")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    relations: Mapped[list] = mapped_column(Json, default=list)
    # one plan per cleaned artifact of a version; an upgrade's plan names the plan it replaces, which is
    # kept as it was (windows, attempts, material reads) and no longer read on
    artifact_key: Mapped[str] = mapped_column(String(200), default="")
    supersedes_id: Mapped[int | None] = mapped_column(Integer)
    superseded_by_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RecordReadWindow(Base):
    """One window of a plan, leased. state: sent | pending | failed | failed_final | budget_spent |
    source_unreadable | skipped_no_digit | capped."""

    __tablename__ = "record_read_windows"
    read_id: Mapped[int] = mapped_column(ForeignKey("record_reads.id"), primary_key=True)
    window_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    start_char: Mapped[int] = mapped_column(Integer)
    end_char: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(30))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecordReadAttempt(Base):
    """Append-only: what happened to a window each time it was handled (its material_read and model call)."""

    __tablename__ = "record_read_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    read_id: Mapped[int] = mapped_column(ForeignKey("record_reads.id"), index=True)
    window_index: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(60))
    material_read_id: Mapped[int | None] = mapped_column(Integer)
    llm_call_id: Mapped[int | None] = mapped_column(Integer)
    measures_found: Mapped[int | None] = mapped_column(Integer)
    measures_enqueued: Mapped[int | None] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class UpkeepRun(Base):
    """One operator-run, bounded upkeep of existing state (upgrade_reads, backfill_corrections): its
    parameters, how far its cursor went, its state and outcome counts. Continued by id after a restart."""

    __tablename__ = "upkeep_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(100))
    is_demo: Mapped[bool] = mapped_column(Boolean)
    kind: Mapped[str] = mapped_column(String(40))
    params: Mapped[dict] = mapped_column(Json, default=dict)
    cursor: Mapped[int] = mapped_column(Integer, default=0)
    state: Mapped[str] = mapped_column(String(20), default="running")  # running | done
    counts: Mapped[dict] = mapped_column(Json, default=dict)  # outcome -> times recorded (retries included)
    # where each pass over items already met resumes: {retry|settle|recheck: the last item handled}
    positions: Mapped[dict] = mapped_column(Json, default=dict)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UpkeepItem(Base):
    """Append-only: what one upkeep run did with one item (a reading plan, an observation) each time."""

    __tablename__ = "upkeep_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("upkeep_runs.id"), index=True)
    key: Mapped[str] = mapped_column(String(400))
    outcome: Mapped[str] = mapped_column(String(60))
    detail: Mapped[dict] = mapped_column(Json, default=dict)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MeasurementCheck(Base):
    """One check of one candidate, append-only: the full request and response, the checker, the outcome and
    the gate's decision and reason (series only when consistent and the stored values read back equal)."""

    __tablename__ = "measurement_checks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    candidate_id: Mapped[int] = mapped_column(ForeignKey("measurement_candidates.id"), index=True)
    checker_version: Mapped[str] = mapped_column(String(80))
    contract_version: Mapped[str] = mapped_column(String(40))
    request_sha256: Mapped[str | None] = mapped_column(String(64))
    request: Mapped[dict | None] = mapped_column(Json)
    response: Mapped[dict | None] = mapped_column(Json)
    status: Mapped[str] = mapped_column(String(20))  # consistent | inconsistent | unchecked
    error_code: Mapped[str | None] = mapped_column(String(60))
    gate: Mapped[str] = mapped_column(String(20))  # series | candidate
    gate_reason: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class TopicEvent(Base):
    __tablename__ = "topic_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # source clock, not wall clock
    kind: Mapped[str] = mapped_column(String(30))  # created | observed | state | analysis
    detail: Mapped[dict] = mapped_column(Json, default=dict)


class Cursor(Base):
    __tablename__ = "monitor_cursors"
    source: Mapped[str] = mapped_column(String(80), primary_key=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, primary_key=True)
    after_seq: Mapped[int] = mapped_column(Integer, default=0)
    # when a live round last found new records in this feed (source status page)
    last_new_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReviewGroup(Base):
    """A group of students under a teacher (public review). The name is a label such as "第 1 组", never a person."""

    __tablename__ = "groups"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class User(Base):
    """Who may sign in: viewer reads; analyst asks and reviews; admin also manages users. student and teacher
    (public review) are not steps on that ladder: each is allowed exactly the routes that name it."""

    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    role: Mapped[str] = mapped_column(String(20))  # viewer | analyst | reviewer | admin | student | teacher
    credential_hash: Mapped[str] = mapped_column(String(200))  # scrypt$salt$hash
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # in every session token; a new credential or deactivation bumps it, so older sessions stop working
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id"))  # a student's or a teacher's group
    public_id: Mapped[str] = mapped_column(String(12), unique=True, default=new_public_id)  # what Atlas stores
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Review(Base):
    """A person's decision on a machine result; the table is itself the audit record of human actions."""

    __tablename__ = "reviews"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(20))  # confirm | reject | flag_source | set_alert
    analysis_id: Mapped[str | None] = mapped_column(ForeignKey("analyses.id"), index=True)
    sentence: Mapped[int | None] = mapped_column(Integer)  # BioCheck's sentence number
    evidence_ref: Mapped[str | None] = mapped_column(String(10))
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id"), index=True)
    alert: Mapped[str | None] = mapped_column(String(20))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# The radar's own measurement chain from before Fabric took it over (README 决策 0010): kept as it is,
# read only. PostgreSQL refuses any write to these tables (migration 0023); a session refuses one before it is
# sent.
FROZEN_HISTORY = frozenset(
    {
        "measurements",
        "measurement_candidates",
        "measurement_check_tasks",
        "measurement_checks",
        "record_reads",
        "record_read_windows",
        "record_read_attempts",
        "record_corrections",
    }
)


class FrozenHistory(RuntimeError):
    """A write to one of the frozen measurement tables."""


@event.listens_for(Session, "before_flush")
def _no_frozen_rows(session, _context, _instances):
    for obj in (*session.new, *session.dirty, *session.deleted):
        if obj.__table__.name in FROZEN_HISTORY:
            raise FrozenHistory(f"{obj.__table__.name} is frozen read-only history")


@event.listens_for(Session, "do_orm_execute")
def _no_frozen_statements(state):
    table = getattr(state.statement, "table", None) if not state.is_select else None
    if getattr(table, "name", None) in FROZEN_HISTORY:
        raise FrozenHistory(f"{table.name} is frozen read-only history")


@lru_cache
def engine():
    return safe_create_engine(settings().database_url, pool_pre_ping=True)


@lru_cache
def _sessions():
    return sessionmaker(engine(), expire_on_commit=False)


class InsightSignal(Base):
    """A detector hit (research/detectors.py): one per signal type and fixed version.
    card_state: queued | done | failed | none | over_quota. disposition: card | listed | ledger."""

    __tablename__ = "insight_signals"
    __table_args__ = (UniqueConstraint("signal_type", "version_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    signal_type: Mapped[str] = mapped_column(String(10))
    object_key: Mapped[str] = mapped_column(String(100))
    version_id: Mapped[str] = mapped_column(String(64))
    from_version_id: Mapped[str | None] = mapped_column(String(64))
    rules_version: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(Json)
    tags: Mapped[list] = mapped_column(Json)
    order_key: Mapped[list] = mapped_column(Json)
    card_state: Mapped[str] = mapped_column(String(10), default="queued")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    event_class: Mapped[str | None] = mapped_column(String(20))
    disposition: Mapped[str | None] = mapped_column(String(20))
    gate: Mapped[dict | None] = mapped_column(Json)
    event_date: Mapped[date | None] = mapped_column(Date)
    week: Mapped[date | None] = mapped_column(Date)


class InsightSignalHistory(Base):
    """One evaluation of a signal under one rules version (first detection or replay)."""

    __tablename__ = "insight_signal_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    signal_id: Mapped[str] = mapped_column(ForeignKey("insight_signals.id"))
    rules_version: Mapped[str] = mapped_column(String(40))
    event_class: Mapped[str | None] = mapped_column(String(20))
    disposition: Mapped[str | None] = mapped_column(String(20))
    events: Mapped[list] = mapped_column(Json)
    gate: Mapped[dict | None] = mapped_column(Json)
    card_status: Mapped[str | None] = mapped_column(String(10))
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    # why this evaluation was made besides a new rules version (M60): "" for first detection and rules replays,
    # "country_judgment:<id>" when a person changed a company's country
    reason: Mapped[str] = mapped_column(String(80), default="", server_default="")


class JudgmentFollow(Base):
    """What followed one person's judgment on an Atlas object (M60): the signals of the week judged again and the
    cards written again. One row per judgment (Atlas's judgment id). state: running | done | failed | none."""

    __tablename__ = "judgment_follow"
    judgment_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    kind: Mapped[str] = mapped_column(String(20))
    object_id: Mapped[str] = mapped_column(String(300))
    state: Mapped[str] = mapped_column(String(10))
    week: Mapped[date | None] = mapped_column(Date)
    signals_rejudged: Mapped[int] = mapped_column(Integer, default=0)
    cards_rewritten: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    detail: Mapped[dict | None] = mapped_column(Json)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InsightRun(Base):
    """One scheduled run of the insight job (research.schedule): daily | weekly; ok is null while running."""

    __tablename__ = "insight_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(10))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool | None] = mapped_column(Boolean)
    counts: Mapped[dict | None] = mapped_column(Json)
    error: Mapped[str | None] = mapped_column(Text)


class InsightCard(Base):
    """An insight card (research/cards.py). status: ready | withheld (no checked fact left) | failed |
    superseded (replaced by a replay under newer rules)."""

    __tablename__ = "insight_cards"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    signal_id: Mapped[str] = mapped_column(ForeignKey("insight_signals.id"))
    signal_type: Mapped[str] = mapped_column(String(10))
    day: Mapped[str] = mapped_column(String(10), index=True)
    status: Mapped[str] = mapped_column(String(10))
    body: Mapped[dict] = mapped_column(Json)
    check: Mapped[dict] = mapped_column(Json)
    materials: Mapped[list] = mapped_column(Json)
    tags: Mapped[list] = mapped_column(Json)
    order_key: Mapped[list] = mapped_column(Json)
    rules_version: Mapped[str] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    week: Mapped[date | None] = mapped_column(Date)


class CardMark(Base):
    """An expert's mark on a card: worth | not_worth | known | none (undo), with who and when. It follows the
    card's signal (signal_id), so it stays when the card is written again."""

    __tablename__ = "card_marks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    card_id: Mapped[str] = mapped_column(ForeignKey("insight_cards.id"), index=True)
    signal_id: Mapped[str] = mapped_column(ForeignKey("insight_signals.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(36))
    user_name: Mapped[str] = mapped_column(String(80))
    mark: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class InsightCursor(Base):
    """How far a detector has read Fabric's change feed."""

    __tablename__ = "insight_cursors"
    name: Mapped[str] = mapped_column(String(20), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)


class EvalRun(Base):
    """One run of the replay evaluation (research/evaluate.py). mode: all | prospective. official: the first
    run of this bank on these rules; practice: the rules differ from those of the very first run."""

    __tablename__ = "eval_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    mode: Mapped[str] = mapped_column(String(12))
    bank_sha256: Mapped[str] = mapped_column(String(64))
    rules: Mapped[dict] = mapped_column(Json)
    rules_key: Mapped[str] = mapped_column(String(64))
    commit: Mapped[str] = mapped_column(String(40))
    dirty: Mapped[bool] = mapped_column(Boolean, default=False)
    official: Mapped[bool] = mapped_column(Boolean, default=False)
    practice: Mapped[bool] = mapped_column(Boolean, default=False)
    case_prints: Mapped[dict] = mapped_column(Json)
    result: Mapped[dict] = mapped_column(Json)


class InsightGroupState(Base):
    """The slow state of a track in one quarter, as research/slow.py judged it from one Atlas snapshot (M15).
    state: steady | rising_suspected | rising | high | falling_suspected | falling. as_of: the day it was
    judged by."""

    __tablename__ = "insight_group_states"
    track_id: Mapped[str] = mapped_column(String(60), primary_key=True)
    period: Mapped[str] = mapped_column(String(6), primary_key=True)
    pull_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    value: Mapped[int] = mapped_column(Integer)
    baseline_max: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(20))
    changed: Mapped[bool] = mapped_column(Boolean)
    immature_drop: Mapped[bool] = mapped_column(Boolean)
    provisional: Mapped[bool] = mapped_column(Boolean)
    rules_version: Mapped[str] = mapped_column(String(40))
    track_version: Mapped[str] = mapped_column(String(40))
    as_of: Mapped[date] = mapped_column(Date)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)



class MonitorWatchlist(Base):
    """Personal or team watchlist for focused monitoring (Stage 2 T2-03 A1)."""

    __tablename__ = "monitor_watchlists"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(120))
    owner_type: Mapped[str] = mapped_column(String(16), default="team")
    owner_id: Mapped[str] = mapped_column(String(80), default="default")
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MonitorWatchlistItem(Base):
    """One dynamically managed company/object entry with aliases, tier, scope switch, and verification."""

    __tablename__ = "monitor_watchlist_items"
    __table_args__ = (UniqueConstraint("watchlist_id", "entity_name_nfkc", name="uq_monitor_wl_item"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    watchlist_id: Mapped[str] = mapped_column(ForeignKey("monitor_watchlists.id"), index=True)
    seq_no: Mapped[int | None] = mapped_column(Integer)
    entity_name: Mapped[str] = mapped_column(String(200))
    entity_name_nfkc: Mapped[str] = mapped_column(String(200), index=True)
    short_names: Mapped[list] = mapped_column(Json, default=list)
    former_names: Mapped[list] = mapped_column(Json, default=list)
    english_names: Mapped[list] = mapped_column(Json, default=list)
    stock_or_credit_code: Mapped[str | None] = mapped_column(String(64))
    key_subsidiaries: Mapped[list] = mapped_column(Json, default=list)
    tier: Mapped[str] = mapped_column(String(24), default="重点企业")
    object_layer: Mapped[str] = mapped_column(String(24), default="org")
    object_id: Mapped[str | None] = mapped_column(String(160), index=True)
    scope_mode: Mapped[str] = mapped_column(String(32), default="legal_entity_only")
    verification_status: Mapped[str] = mapped_column(String(24), default="pending_review")
    review_hints: Mapped[dict] = mapped_column(Json, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MonitorEvent(Base):
    """Interface b unified monitoring event table (3 source tiers, 6 categories + override, idempotent)."""

    __tablename__ = "monitor_events"
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(40), index=True)
    object_id: Mapped[str] = mapped_column(String(160), index=True)
    object_layer: Mapped[str] = mapped_column(String(24))
    object_name: Mapped[str] = mapped_column(String(240))
    drug_name: Mapped[str | None] = mapped_column(String(200), index=True)
    actor_role: Mapped[str] = mapped_column(String(40))
    event_kind: Mapped[str] = mapped_column(String(48))
    source_tier: Mapped[str] = mapped_column(String(32), index=True, default="official_structured")
    primary_category: Mapped[str] = mapped_column(String(32), index=True, default="研发进展")
    category_override: Mapped[str | None] = mapped_column(String(32))
    category_override_by: Mapped[str | None] = mapped_column(String(80))
    category_override_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    topic_code: Mapped[str | None] = mapped_column(String(40), index=True)
    category_tags: Mapped[list] = mapped_column(Json, default=list)
    source: Mapped[str] = mapped_column(String(64), index=True)
    source_record_id: Mapped[str] = mapped_column(String(400))
    version_id: Mapped[str] = mapped_column(String(128), index=True)
    original_url: Mapped[str | None] = mapped_column(String(500))
    original_path: Mapped[str | None] = mapped_column(String(240))
    provenance: Mapped[dict] = mapped_column(Json, default=dict)
    disclosed_date_cst: Mapped[str] = mapped_column(String(10), index=True)
    disclosed_at_raw: Mapped[str | None] = mapped_column(String(64))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    late_arrival_note: Mapped[str | None] = mapped_column(String(64))
    summary_zh: Mapped[str] = mapped_column(Text)
    ai_condensed_title: Mapped[str | None] = mapped_column(String(300))
    ai_condensed_points: Mapped[list] = mapped_column(Json, default=list)
    ai_condensed_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    group_id: Mapped[str | None] = mapped_column(String(64), index=True)
    parse_gate_held: Mapped[bool] = mapped_column(Boolean, default=False)
    result_nature: Mapped[str] = mapped_column(String(12), default="fact")
    related_clues: Mapped[list] = mapped_column(Json, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MonitorEventRead(Base):
    """Per-user independent 4-state record for a single monitor_event (unread/read/handled/blocked)."""

    __tablename__ = "monitor_event_reads"
    __table_args__ = (UniqueConstraint("event_id", "user_id", name="uq_monitor_event_user"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(ForeignKey("monitor_events.event_id"), index=True)
    user_id: Mapped[str] = mapped_column(String(80), index=True)
    state: Mapped[str] = mapped_column(String(16), default="unread")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class MonitorWeeklyExclusion(Base):
    """Weekly brief exclusion record (preserved in excluded_appendix for 05-写 handoff b)."""

    __tablename__ = "monitor_weekly_exclusions"
    __table_args__ = (
        UniqueConstraint("watchlist_id", "week_start", "event_id", name="uq_monitor_weekly_excl"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    watchlist_id: Mapped[str] = mapped_column(ForeignKey("monitor_watchlists.id"), index=True)
    week_start: Mapped[str] = mapped_column(String(10), index=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("monitor_events.event_id"), index=True)
    reason: Mapped[str] = mapped_column(String(200), default="")
    excluded_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

@contextmanager
def session():
    guard.check()
    with _sessions()() as s, s.begin():
        yield s
        guard.check()  # right before the commit: a revoked piece of work commits nothing
