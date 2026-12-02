"""Atlas (对象册) as the radar reads it: trials, their sponsor and its country, by strong id (NCT)."""

import httpx

from bioradar import guard
from bioradar.config import Settings


class AtlasError(Exception):
    def __init__(self, code, message=""):
        super().__init__(f"{code}: {message}")
        self.code = code


class AtlasAmbiguousError(AtlasError):
    """Atlas matched more than one candidate object (HTTP 409)."""

    def __init__(self, candidates: list[dict]):
        super().__init__("http_409", "ambiguous_candidates")
        self.candidates = list(candidates or [])


class Atlas:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.client = client or httpx.Client(base_url=settings.atlas_url, timeout=600)
        self.headers = {"Authorization": f"Bearer {settings.atlas_token}"} if settings.atlas_token else {}

    def _call(self, method, path, **kwargs):
        guard.check()
        try:
            response = self.client.request(method, path, headers={**self.headers, **kwargs.pop("headers", {})}, **kwargs)
        except httpx.HTTPError as exc:
            raise AtlasError("unreachable", str(exc)[:200]) from exc
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise AtlasError(f"http_{response.status_code}", response.text[:300])
        return response.json()

    def sync_trials(self, version_ids):
        """Atlas reads these ClinicalTrials versions from Fabric; records trial, sponsor, drug claims."""
        return self._call("POST", "/api/objects/sync-trials", json={"version_ids": list(version_ids)})

    def due(self, window, as_of, *, limit=20000):
        """GET /api/due (M8): {as_of, pull_id, pull_finished_at, count, truncated, items}."""
        got = self._call("GET", "/api/due", params={"window": window, "as_of": as_of, "limit": limit})
        if got is None:
            raise AtlasError("not_found", "atlas has no /api/due yet")
        return got

    def trial(self, nct):
        """{nct, phase, status, sponsor {object_id, name, country, country_method}, drugs} or None."""
        return self._call("GET", f"/api/objects/trials/{nct}")

    def regulatory(self, list_code, since=None):
        """M20: GET /api/objects/regulatory?list=&since=: {regulatory: [the CDE list entries]} or None."""
        params = {"list": list_code, **({"since": since} if since else {})}
        return self._call("GET", "/api/objects/regulatory", params=params)

    def application_regulatory(self, accept_no):
        """M20: every CDE list entry of one acceptance number: {regulatory: [...]} or None."""
        return self._call("GET", f"/api/objects/applications/{accept_no}/regulatory")

    def drug_regulatory(self, object_id):
        """M22: GET /api/objects/drugs/{object_id}/regulatory: {regulatory: [the CDE list entries naming
        this drug]}, or None when Atlas does not know the drug."""
        return self._call("GET", f"/api/objects/drugs/{object_id}/regulatory")

    def sponsors(self):
        """M23: GET /api/census/sponsors: the sponsor table (name_norm, country, country_method, needs_review,
        reviewed_country ...), the radar's only source of a company's country for the FDA letters."""
        return (self._call("GET", "/api/census/sponsors") or {}).get("sponsors") or []

    def company_countries(self, names):
        """M23: GET /api/census/company-countries?name=..: the country of each company name, up to 100 names a
        call (more are sent in batches and joined). One answer per name Atlas has judged: {name, name_norm,
        country, method (reviewed | model | sponsor_table), reason}; a name it has not judged is not returned."""
        names = list(dict.fromkeys(n for n in names if n))
        out = []
        for i in range(0, len(names), 100):
            got = self._call("GET", "/api/census/company-countries", params={"name": names[i : i + 100]})
            out += (got or {}).get("countries") or []
        return out

    def first_phase3(self, nct):
        """M11: the suspected first phase 3 of the trial's drug x indication pairs (Atlas asks the official
        registry and keeps the answer 30 days); None when Atlas does not know the trial."""
        return self._call("GET", f"/api/objects/trials/{nct}/first-phase3")

    def inventory(self):
        """Counts of what the object store holds (M55): objects per kind, claims per predicate, China orgs."""
        return self._call("GET", "/api/inventory/counts")

    def inventory_rows(self, kind, after, predicates):
        """One page of one kind of object with its claims, for the read-only table window (M55)."""
        params = {"kind": kind, "predicates": list(predicates)}
        if after:
            params["after"] = after
        return self._call("GET", "/api/inventory/rows", params=params)

    def judge(self, kind, body, by):
        """M60: a person's judgment on an Atlas object (kind: country | same-drug | revoke). `by` is the signed-in
        person's name, passed percent-encoded because an HTTP header holds ASCII only."""
        from urllib.parse import quote

        return self._call("POST", f"/api/judgments/{kind}", json=body, headers={"X-Admin-User": quote(by, safe="")})

    def _whole(self, path, params, page, timeout=120):
        """A list Atlas gives page by page, read to the end (T1-03: no list is cut at its first N rows any more). Atlas says with each page how
        many rows are left (remaining) and where the next page starts (next_offset); a list that still has rows left but no next page is an
        error, never a shorter list. The counts and the other fields are those of the last page; rows are all of them."""
        params = {k: v for k, v in params.items() if v is not None}
        rows, offset = [], 0
        while True:
            got = self._call("GET", path, params={**params, "limit": page, "offset": offset}, timeout=timeout)
            if not isinstance(got, dict):
                return {"rows": got or [], "remaining": 0}
            rows += got.get("rows") or []
            left, nxt = got.get("remaining", 0), got.get("next_offset")
            if not left:
                return {**got, "rows": rows}
            if nxt is None or nxt <= offset:
                raise AtlasError("cut", f"{path}: {left} rows left and no next page")
            offset = nxt

    def judgments_pending(self, kind=None, audience=None):
        """GET /api/judgments/pending: the whole list of one kind (or of all kinds), for whom (audience: student, teacher_only; none is
        everything) as Atlas filtered it, read to the end in pages of up to 100,000 rows. The answer says the audience it was filtered for."""
        return self._whole("/api/judgments/pending", {"kind": kind, "audience": audience}, page=self.PENDING_PAGE)

    PENDING_PAGE = 100000  # Atlas's own cap for one page of the pending list

    def judgments_trail(self, **params):
        return self._call("GET", "/api/judgments/trail", params={k: v for k, v in params.items() if v is not None})

    def judgments_impact(self, kind, object_id):
        return self._call("GET", f"/api/judgments/impact/{kind}/{object_id}")

    def judgments_object(self, object_id):
        return self._call("GET", f"/api/judgments/object/{object_id}")

    def tracks(self):
        """{tracks: [{id, name, why, version, role, pull_id, last_period}]} (M14): every track and which
        snapshot it was measured from."""
        return self._call("GET", "/api/tracks")

    def series(self, track_id, measure, start="2020Q1"):
        """{track_id, track_version, pull_id, measure, points: [{period, value}]} of the latest snapshot,
        or None (M14)."""
        return self._call("GET", f"/api/tracks/{track_id}/series", params={"measure": measure, "from": start})

    def object_search(self, q):
        """M59: GET /api/object-page/search?q=: {query, exact, candidates} (read only; 5 second limit)."""
        return self._call("GET", "/api/object-page/search", params={"q": q}, timeout=5)

    def object_page(self, ref, block=None, group=None, cursor=None):
        """M59: GET /api/object-page/object?ref=: one object's page, or None when Atlas does not know it."""
        params = {"ref": ref, **({"block": block} if block else {}), **({"group": group} if group else {}), **({"cursor": cursor} if cursor else {})}
        return self._call("GET", "/api/object-page/object", params=params, timeout=8)

    # ---- public review (Atlas keeps submissions and labels; people are only ever account numbers, public_id) ----

    @staticmethod
    def _g(group_id):
        """Atlas wants the group as text of 2-40 letters/digits: the radar's number 3 goes over as g3."""
        return None if group_id is None else f"g{int(group_id)}"

    def submission_create(self, body, by):
        body = {**body, "group_id": self._g(body["group_id"])}
        return self._call("POST", "/api/judgments/submissions", json=body)

    def submissions(self, **params):
        """GET /api/judgments/submissions?group_id=&submitter=&status=: every row (Atlas pages at 2,000; read to the end)."""
        params = {**params, "group_id": self._g(params.get("group_id"))}
        return self._whole("/api/judgments/submissions", params, page=2000)["rows"]

    def submission_decide(self, sid, verdict, body, by):
        return self._call("POST", f"/api/judgments/submissions/{int(sid)}/{verdict}", json=body)

    def label_next(self, labeler, group_id):
        return self._call("GET", "/api/labels/next", params={"labeler": labeler, "group_id": self._g(group_id)})

    def label_answer(self, item_id, body, by):
        body = {**body, "group_id": self._g(body["group_id"])}
        return self._call("POST", f"/api/labels/{int(item_id)}", json=body)

    def labels(self, **params):
        params = {**params, "group_id": self._g(params.get("group_id"))}
        return self._whole("/api/labels", params, page=5000)["rows"]

    def label_disputes(self, group_id):
        return self._whole("/api/labels/disputes", {"group_id": self._g(group_id)}, page=5000)["rows"]

    CLAIM_CHUNK = 300  # Atlas takes 500 candidates a call at most

    def claim(self, task, assignee, group_id, want, candidates):
        """POST /api/assignments/claim: hand this person up to `want` more of the candidates (each goes to two people at most). The candidates
        go over CLAIM_CHUNK at a time until `want` are handed out or every one was looked at (T1-03: once only the first 300 were ever asked)."""
        got, new, i = {}, 0, 0
        while True:
            part = candidates[i : i + self.CLAIM_CHUNK]
            body = {"task": task, "assignee": assignee, "group_id": self._g(group_id), "want": max(want - new, 0), "candidates": part}
            got = self._call("POST", "/api/assignments/claim", json=body, timeout=120)
            new, i = new + got.get("new", 0), i + len(part)
            if new >= want or i >= len(candidates):
                return {**got, "new": new}

    def assigned(self, task, assignee):
        return self._call("GET", "/api/assignments", params={"task": task, "assignee": assignee})

    def evidence(self, ids):
        """GET /api/judgments/evidence?a=&b=: for each object the trial total and the first three trials."""
        params = dict(zip("ab", ids[:2], strict=False))
        return self._call("GET", "/api/judgments/evidence", params=params, timeout=60)

    def panel(self, kind, a, b=None):
        """GET /api/judgments/panel: what a person is shown before judging (no program first guess in it). Only the country kind has one so far."""
        params = {"kind": kind, "a": a, **({"b": b} if b else {})}
        return self._call("GET", "/api/judgments/panel", params=params, timeout=60)

    def initial(self, kind, a, b=None, answer=None):
        """GET /api/judgments/initial: the program's first guess and whether the person's answer differs; asked only after the person has chosen."""
        params = {"kind": kind, "a": a, **({"b": b} if b else {}), **({"answer": answer} if answer else {})}
        return self._call("GET", "/api/judgments/initial", params=params, timeout=60)

    def label_evidence(self, item_id):
        return self._call("GET", f"/api/labels/{int(item_id)}/evidence", timeout=60)

    def reasons(self):
        return self._call("GET", "/api/judgments/reasons")

    def drug_links(self, object_ids):
        """M69: GET /api/judgments/drug-link?objects=a,b: for each spelling (representative drug object) its candidates (at most five, each with where it
        comes from and a card), the evidence on the spelling side, how many same-spelling objects follow, and which reasons cannot hold. Internal only."""
        out, queue = [], list(object_ids)
        while queue:  # Atlas answers 20 at a time and names the ones it did not answer; those are asked again (a teacher's page has 36)
            part, queue = queue[:20], queue[20:]
            got = self._call("GET", "/api/judgments/drug-link", params={"objects": ",".join(part)}, timeout=120)
            out += got.get("rows", []) if isinstance(got, dict) else (got or [])
            left = (got.get("not_answered") or []) if isinstance(got, dict) else []
            if left and len(left) >= len(part):
                raise AtlasError("cut", "drug-link answered none of the spellings asked")
            queue = left + queue
        return out

    def label_decide(self, item_id, body, by):
        return self._call("POST", f"/api/labels/{int(item_id)}/decide", json=body)

    # ---- chain-2 read-only graph & ontology endpoints (1 号线只读增量，严格脱敏) ----

    def _safe_read_json(
        self,
        path: str,
        params: dict | None = None,
        *,
        timeout: float = 30,
        allow_ambiguous: bool = False,
    ):
        """Read-only GET with strict error redaction: only error type or HTTP status code is surfaced."""
        guard.check()
        try:
            response = self.client.request(
                "GET", path, params=params, headers=dict(self.headers), timeout=timeout
            )
        except httpx.HTTPError as exc:
            raise AtlasError("unreachable", type(exc).__name__) from None
        if response.status_code == 404:
            return None
        if response.status_code == 409 and allow_ambiguous:
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = {}
            cands = detail.get("candidates") if isinstance(detail, dict) else []
            raise AtlasAmbiguousError(cands or [])
        if response.status_code >= 400:
            raise AtlasError(f"http_{response.status_code}", f"HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError:
            raise AtlasError("invalid_json", "ValueError") from None

    def drug_peers(self, ref: str, *, limit: int = 200, trial_limit: int = 20):
        """GET /api/graph/drugs/{ref}/peers (read-only): same-target peer drugs with skeleton edges."""
        from urllib.parse import quote

        encoded = quote(str(ref).strip(), safe=":")
        return self._safe_read_json(
            f"/api/graph/drugs/{encoded}/peers",
            params={"limit": limit, "trial_limit": trial_limit},
            timeout=30,
            allow_ambiguous=True,
        )

    def drug_timeline(self, ref: str, *, limit: int = 500):
        """GET /api/graph/drugs/{ref}/timeline (read-only): ordered drug trials/events from the graph."""
        from urllib.parse import quote

        encoded = quote(str(ref).strip(), safe=":")
        return self._safe_read_json(
            f"/api/graph/drugs/{encoded}/timeline",
            params={"limit": limit},
            timeout=30,
            allow_ambiguous=True,
        )

    def org_activity(self, ref: str, *, limit: int = 200):
        """GET /api/graph/orgs/{ref}/activity (read-only): sponsor/group activity from the graph."""
        from urllib.parse import quote

        encoded = quote(str(ref).strip(), safe=":")
        return self._safe_read_json(
            f"/api/graph/orgs/{encoded}/activity",
            params={"limit": limit},
            timeout=30,
        )

    def search_objects(
        self,
        q: str,
        *,
        limit: int = 20,
        business_date: str | None = None,
        known_date: str | None = None,
    ):
        """GET /api/object-page/search (read-only, redacted errors, optional stage-1 date params)."""
        params = {"q": q, "limit": limit}
        if business_date:
            params["business_date"] = business_date
        if known_date:
            params["known_date"] = known_date
        return self._safe_read_json("/api/object-page/search", params=params, timeout=10)

    def object_detail(
        self,
        ref: str,
        *,
        block: str | None = None,
        group: str | None = None,
        cursor: int | None = None,
        limit: int = 20,
    ):
        """GET /api/object-page/object (read-only, redacted errors)."""
        params = {"ref": ref, "limit": limit}
        if block:
            params["block"] = block
        if group:
            params["group"] = group
        if cursor is not None:
            params["cursor"] = cursor
        return self._safe_read_json("/api/object-page/object", params=params, timeout=15)

    def sponsor_region(self, name: str):
        """GET /api/regions/sponsor?name= (read-only, redacted errors)."""
        return self._safe_read_json("/api/regions/sponsor", params={"name": name}, timeout=10)
