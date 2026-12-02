"""All runtime settings. Environment variables use the BIORADAR_ prefix."""

from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BIORADAR_", env_file=None, extra="ignore")

    environment: str = "development"
    # Read from BIORADAR_DATABASE_URL (ops/compose.yaml sets it; on the server it comes from radar.env); no default, so no credential lives in code.
    database_url: str = ""
    redis_url: str = "redis://127.0.0.1:16379/0"
    queue_name: str = "bioradar"
    dev_credential: str = ""  # the first admin's credential (while there are no users yet)
    session_secret: str = ""  # signs session cookies; random, never a login credential; empty: no sign-in
    workspace_id: str = "default"

    # Data-Fabric API (资料库). Records are read at a fixed version and cutoff.
    fabric_url: str = "http://127.0.0.1:18511"
    fabric_read_token: str = ""
    fabric_admin_token: str = ""
    sources: list[str] = ["pubmed", "clinicaltrials", "who_don", "europe_pmc"]
    demo_sources: list[str] = ["external_archive"]
    # Live monitoring reads only these (default: sources). Bulk backfills such as legacy_documents
    # stay searchable for analyses but must not flood triage with old documents.
    monitor_sources: list[str] | None = None
    # The ids of Fabric's backfill runs. Each run's receipt lists the versions it created: background only,
    # kept out of the activity counts, the activity baseline and "first seen" (research/groups.py).
    backfill_run_ids: list[str] = []

    # Semantic search through Fabric (POST /api/fabric/search): WeKnora recalls candidates, Fabric verifies
    # each one at the analysis cutoff (source permission, the version visible then, the fixed text) and only
    # then reranks; replays can use it too. Off: no semantic search.
    # 12-01 evening: a card's fact sentences the model wrote are not shown (the program's are) until the cards are
    # rewritten under the checked-as-written rule; BIORADAR_HIDE_MODEL_FACTS=false turns the hiding off.
    hide_model_facts: bool = True
    semantic_search: bool = False
    graph_lookup: bool = False  # look question objects up in the human-reviewed graph through Fabric

    # Atlas (对象册): trials, sponsors and their country by strong id (research/detectors.py).
    atlas_url: str = "http://127.0.0.1:8100"
    atlas_token: str = ""

    # Professional services. Empty URL means the step is skipped and reported as not run.
    planner_url: str = ""
    planner_token: str = ""
    biocheck_url: str = ""
    biocheck_token: str = ""
    # The sentence check: v2 verifies by assertion unit (POST /v2/verify, each sentence with its report
    # section); v1 is the earlier sentence-level check, kept as the way back until the switch is done.
    biocheck_verify: Literal["v1", "v2"] = "v2"
    mechevidence_url: str = ""
    mechevidence_token: str = ""
    service_timeout_seconds: float = 900
    # MechEvidence's contract: v1 (compatibility, unbound) or v2 (version-bound, cached, every model request
    # authorized by the radar). The radar's own authorization endpoints answer only a service that presents
    # model_attempt_token (empty: they answer no one).
    mechevidence_contract: Literal["v1", "v2"] = "v1"
    model_attempt_token: str = ""
    mechevidence_authorization_seconds: int = 1200

    # The radar's own model calls (planning, reading, calculation, monitoring triage).
    llm_provider: str = "deepseek"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 180

    # Per-analysis limits.
    max_steps: int = 30
    max_reads: int = 20
    max_llm_calls: int = 60
    read_characters: int = 12000

    # Monitoring and topics.
    monitor_enabled: bool = False
    monitor_seconds: int = 30
    monitor_max_records: int = 100  # per live round (about 10 triage calls); the rest waits in the feed
    auto_analysis: bool = False
    auto_analyses_per_hour: int = 6  # live monitoring only
    # Soft ceiling on today's automatic work (live triage + topic analyses); manual questions are exempt.
    # In-flight work may overshoot by one triage batch and the analyses already running.
    daily_auto_tokens: int = 3_000_000
    quiet_hours: int = 72  # no new record for this long, and no collection status: "待核"
    topic_cool_days: int = 7
    topic_dormant_days: int = 21

    @field_validator("queue_name")
    @classmethod
    def _own_queue(cls, name: str) -> str:
        from bioradar.jobs import valid_queue_name  # the one rule, kept next to the worker that relies on it

        if not valid_queue_name(name):
            raise ValueError(
                "queue_name must be 'bioradar' or start with 'bioradar-' (e.g. bioradar-staging)"
            )
        return name


@lru_cache
def settings() -> Settings:
    return Settings()
