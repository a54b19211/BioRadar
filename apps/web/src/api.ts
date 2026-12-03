// All backend calls live here. The types are written by hand to match services/bioradar
// (app.py, research/analyses.py view(), research/pipeline.py result(), research/monitor.py topic_view()).
import { reactive } from "vue";
import { countryZh } from "./countries";

// ---- types ---------------------------------------------------------------------------------

export type Direction = "pipeline" | "science" | "business" | "public_health" | "policy";
export type Method = "planner" | "baseline";
export type State = "queued" | "running" | "completed" | "failed";
export type Level = "low" | "medium" | "high";
export type Alert = "none" | "normal" | "important" | "urgent";

export interface Options {
  sources: string[];
  demo_sources: string[];
  directions: Direction[];
  methods: Method[];
  configured: Record<"model" | "planner" | "biocheck" | "mechevidence" | "weknora", boolean>;
  limits: { max_steps: number; max_reads: number; max_llm_calls: number };
  monitor: { enabled: boolean; auto_analysis: boolean };
}

export interface AskBody {
  question: string;
  direction: Direction;
  method: Method;
  is_demo: boolean;
  cutoff?: string | null; // ISO time with a time zone
}

export interface Judgment {
  question: string;
  conclusion: string;
  confidence: "insufficient" | "possible" | "probable" | "confirmed";
  credibility: Level | "unknown"; // 真实性的依据；评不了时 unknown
  consequence: Level | "unknown"; // 若属实的潜在影响（机会和风险都算）；评不了时 unknown
  priority: Level | "urgent"; // 核实优先级，值得多快去核实
  grounds: string[]; // evidence refs, e.g. "E2"
  unproven: string;
  check?: "supported" | "contradicted" | "unverified"; // BioCheck on the conclusion; absent before T-13
}

export interface Check {
  id: string; // Q1, Q2 ...
  text: string;
  required: boolean;
  importance: number;
  status: "open" | "answered" | "conflict";
  evidence: string[];
}

export interface Computation {
  id: string;
  label: string;
  value: number;
  expression: string;
  unit: string;
  period: string;
  population: string;
  denominator: string;
  operands: { fact: string; value: number; ref: string }[];
}

// MechEvidence's own fields (overall, gaps, conflicts) are passed through as they come.
export interface Mechanism {
  status: "not_run" | "failed" | "completed";
  reason?: string;
  overall?: unknown;
  gaps?: unknown;
  conflicts?: unknown;
}

export interface Stop {
  decision: string;
  reason: string;
}
export interface Note {
  code: string;
  detail: string;
  stage: string;
}

export interface Result {
  report_status: "PASS" | "REVIEW" | "FAIL" | "NOT_RUN";
  // the verification mark: publishable is false for every report that did not pass (shown as 待核, not hidden)
  publishable: boolean;
  hold: string | null;
  hold_reason: string | null;
  draft: string;
  assessment: { alert: Alert; judgments: Judgment[] } | null;
  checks: Check[];
  computations: Computation[];
  mechanism: Mechanism | null;
  stop: Stop | null;
  reads: number;
  notes: Note[];
  usage: { llm_calls: number; requests: number; tokens: number };
  // set when a cited material's source cannot be read now: the texts below are withheld
  withheld?: string;
  // BioCheck's sentence-by-sentence check; the sentence index is what a review refers to
  review?: { claims?: Claim[] | null } | null;
  // added later by the monitor when a cited record is corrected or retracted
  source_updates?: { ref: string; record_id: string; kind: "correction" | "retraction"; by_record: string; at: string }[];
}

export interface Claim {
  index: number;
  text: string;
  citations: string[];
  verdict: string;
  reason?: string;
  quotes?: { ref: string; quote: string; found: boolean }[];
}

export interface Analysis {
  id: string;
  investigation_id: string;
  parent_id: string | null;
  trigger: string;
  method: Method;
  state: State;
  stage: string;
  error_code: string | null;
  question: string;
  direction: Direction;
  is_demo: boolean;
  cutoff: string | null;
  created_at: string;
  completed_at: string | null;
  // null until the run ends; after an unexpected crash it holds only { trace }
  result: (Partial<Result> & { trace?: string }) | null;
}

export interface Action {
  kind: "search" | "fetch" | "next_page" | "read";
  source: string;
  args: { terms?: string[]; page?: number; record_id?: string };
  target_checks: string[];
  gain: number;
  status: "completed" | "failed";
  error?: string;
  ref?: string;
  found?: number;
  new?: number;
}

export interface Fact {
  id: string;
  ref: string;
  text: string;
  quote: string;
  checks: string[];
  stance: "supports" | "refutes" | "limits" | "context";
}

export interface Evidence {
  ref: string;
  source: string;
  record_id: string;
  version_id: string;
  title: string;
  published_at: string | null;
  available_at: string | null;
  material_kind: string | null;
  verified: boolean;
  url: string | null;
  withheld?: string; // the source cannot be read now (revoked, or Fabric's source list unreadable)
}

export interface EvidenceText {
  ref: string;
  source: string;
  record_id: string;
  title: string;
  text: string;
  version_id: string;
  url?: string | null;
  text_level?: string | null;
  withheld?: string;
}

export interface ModelCall {
  stage: string;
  service: string;
  model: string | null;
  tokens: number;
  requests: number;
  finish_reason: string | null;
  seconds: number;
  error: string | null;
}

export interface AnalysisFull extends Analysis {
  progress: {
    checks: Check[] | null;
    queries: { terms: string[]; checks: string[] }[] | null;
    actions: Action[] | null;
    facts: Fact[] | null;
    stop: Stop | null;
    notes: Note[] | null;
  };
  evidence: Evidence[];
  calls: ModelCall[];
  reviews: Review[];
}

export type TopicState = "emerging" | "rising" | "cooling" | "dormant";

export interface Topic {
  id: string;
  title: string;
  direction: Direction;
  is_demo: boolean;
  state: TopicState;
  alert: Alert;
  heat: number;
  awakenings: number;
  closed: boolean;
  first_seen_at: string;
  last_activity_at: string;
  last_analysis_id: string | null;
  // the mark of its level: publishable is false until its latest analysis passed (the level is shown all the same)
  publishable: boolean;
  hold: string | null;
  hold_reason: string | null;
}

// An event is { at, kind } plus the keys of its detail, which depend on the kind.
export interface TopicEvent {
  at: string;
  kind: "created" | "observed" | "state" | "analysis" | "watch" | "series" | "alert";
  record?: string;
  title?: string;
  alert?: Alert;
  closure?: boolean;
  before?: string; // a TopicState, or an Alert for kind "alert"
  after?: string;
  by?: string; // kind "alert": who changed it
  reason?: string;
  analysis_id?: string;
}

export interface Observation {
  title: string;
  source: string;
  record_id: string;
  topic_id?: string | null; // not sent inside a topic
  available_at: string;
  alert: Alert;
  closure: boolean;
  reason: string;
}

export interface TopicFull extends Topic {
  events: TopicEvent[];
  observations: Observation[];
}

export interface TickSummary {
  records: number;
  backlog: boolean; // more new records wait in the feed than one round takes
  paused: string | null; // "daily_auto_tokens" when today's automatic ceiling is reached
  clock: string;
  topics: Record<string, string>; // topic id -> why it needs attention
  analyses: string[]; // ids of the analyses started
}

export interface UsageRow {
  day: string;
  service: string;
  calls: number;
  requests: number;
  tokens: number;
}

// ---- requests ------------------------------------------------------------------------------

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

/** null = not checked yet. The router guard fills it in, login/logout and any 401 update it. */
export type Role = "viewer" | "analyst" | "reviewer" | "admin" | "student" | "teacher";
export const auth = reactive<{ signedIn: boolean | null; name: string; role: Role | null; mustChange: boolean }>({
  signedIn: null,
  name: "",
  role: null,
  mustChange: false,
});
// 公网审核：student labels and submits, teacher approves their group, admin sees everything. The backend refuses the rest.
export const isStudent = () => auth.role === "student";
export const isTeacher = () => auth.role === "teacher" || auth.role === "admin";
export const canSubmit = () => auth.role === "student";
// 页面入口按角色：注册账号（viewer）一个都看不到；后端另有检查，这里只是不摆出来
export const PAGE_ROLES: Record<string, Role[]> = {
  "/judgments": ["student", "teacher", "admin", "reviewer", "analyst"],
  "/label": ["student"],
  "/review": ["teacher", "admin"],
};
// 学生和老师账号：提问与调查、专题、监测不摆出来（后端也拒）
const CLOSED_TO_REVIEW_ROLES = ["/ask", "/topics", "/monitor", "/analyses"];
export const canSee = (path: string) => {
  if ((auth.role === "student" || auth.role === "teacher") && CLOSED_TO_REVIEW_ROLES.some((p) => path === p || path.startsWith(p + "/"))) return false;
  return !(path in PAGE_ROLES) || (auth.role != null && PAGE_ROLES[path].includes(auth.role));
};
// viewer reads; analyst also asks, follows up and reviews; admin also manages users
export const canReview = () => auth.role === "analyst" || auth.role === "reviewer" || auth.role === "admin";
// M60: only a reviewer or an admin judges Atlas objects (a company's country, two drugs or companies being one)
export const canJudge = () => auth.role === "reviewer" || auth.role === "admin";

// The backend answers errors in three shapes: {error_code, message}, {detail: "text"} and {detail: [{msg}]}.
async function errorText(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (body.error_code === "not_found") return `没有找到：${body.message}`;
    if (body.error_code === "invalid_input") return `输入不合法：${body.message}`;
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) return body.detail.map((d: { msg: string }) => d.msg).join("；");
    if (body.message) return String(body.message);
  } catch {
    // not JSON
  }
  return `请求失败（HTTP ${res.status}）`;
}

async function send(method: string, path: string, body?: unknown): Promise<Response> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) {
    auth.signedIn = false;
    if (location.pathname !== "/login") location.assign("/login");
  }
  if (!res.ok) throw new ApiError(await errorText(res), res.status);
  return res;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  return (await send(method, path, body)).json();
}

const demo = (isDemo: boolean) => `is_demo=${isDemo}`;

// ---- session -------------------------------------------------------------------------------

interface SessionState {
  signed_in: boolean;
  name?: string;
  role?: Role;
  must_change_password?: boolean;
}
function setSession(s: SessionState) {
  auth.signedIn = s.signed_in;
  auth.name = s.name ?? "";
  auth.role = s.role ?? null;
  auth.mustChange = !!s.must_change_password;
}
export async function checkSession() {
  setSession(await request<SessionState>("GET", "/api/session"));
}
export async function login(name: string, credential: string) {
  setSession(await request<SessionState>("POST", "/api/session", { name, credential }));
}
export async function register(name: string, credential: string, invite: string) {
  setSession(await request<SessionState>("POST", "/api/register", { name, credential, invite }));
}
export async function changePassword(old_credential: string, new_credential: string) {
  await request("POST", "/api/session/change-password", { old_credential, new_credential });
  auth.mustChange = false;
}
export async function logout() {
  // 公网网关只放行带 JSON 请求体的 POST（空体回 400），所以带一个空对象；无论成败都把页面退回未登录。
  try {
    await request("POST", "/api/session/logout", {});
  } finally {
    setSession({ signed_in: false });
  }
}

// ---- human reviews -------------------------------------------------------------------------

export type ReviewAction = "confirm" | "reject" | "flag_source" | "set_alert";
export interface Review {
  id: number;
  by: string;
  action: ReviewAction;
  analysis_id: string | null;
  sentence: number | null;
  evidence_ref: string | null;
  topic_id: string | null;
  alert: Alert | null;
  note: string;
  created_at: string;
}
export const addReview = (body: {
  action: ReviewAction;
  analysis_id?: string;
  sentence?: number;
  evidence_ref?: string;
  topic_id?: string;
  alert?: Alert;
  note?: string;
}) => request<Review>("POST", "/api/reviews", body);

// ---- analyses ------------------------------------------------------------------------------

export const getOptions = () => request<Options>("GET", "/api/options");
export const ask = (body: AskBody) => request<Analysis>("POST", "/api/analyses", body);
export const followup = (id: string, question: string) =>
  request<Analysis>("POST", `/api/analyses/${id}/followup`, { question });
export const listAnalyses = () => request<Analysis[]>("GET", "/api/analyses");
export const getAnalysis = (id: string) => request<AnalysisFull>("GET", `/api/analyses/${id}`);
export const getEvidence = (id: string, ref: string) =>
  request<EvidenceText>("GET", `/api/analyses/${id}/evidence/${ref}`);
export async function exportAnalysis(id: string): Promise<string> {
  return (await send("GET", `/api/analyses/${id}/export`)).text();
}

// ---- topics and monitoring -----------------------------------------------------------------

export const listTopics = (isDemo: boolean) => request<Topic[]>("GET", `/api/topics?${demo(isDemo)}`);
export const getTopic = (id: string) => request<TopicFull>("GET", `/api/topics/${id}`);
export const tick = (isDemo: boolean) =>
  request<TickSummary>("POST", "/api/monitor/tick", { is_demo: isDemo });
export const listObservations = (isDemo: boolean) =>
  request<Observation[]>("GET", `/api/monitor/observations?${demo(isDemo)}`);
export const getUsage = () => request<UsageRow[]>("GET", "/api/usage");

export interface SourceStatus {
  source: string;
  collection: { state: string | null; last_recorded_success_at?: string | null; last_recorded_failure_at?: string | null; scope?: string | null; coverage?: string | null; error?: string };
  failed_tasks: { watch_id: string | null; scope: string | null; window_ended_at: string | null }[];
  last_new_at: string | null;
  latest_published_at: string | null;
  lag: number | null;
  note: string;
}
export interface SourceReport {
  sources: SourceStatus[];
  auto_tokens_today: number;
  daily_auto_tokens: number;
}
export const getSources = () => request<SourceReport>("GET", "/api/sources");

// ---- weekly brief (services/bioradar/app.py /api/brief, research/cards.py card_view) -------

export type MarkValue = "worth" | "not_worth" | "known" | "none";
export interface BriefLine {
  id: string;
  kind: "fact" | "inference";
  text: string;
  cites: string[];
  uses: string[];
}
export interface BriefCard {
  id: string;
  signal_type: string;
  day: string | null;
  week: string | null;
  status: string;
  tags: string[];
  rules_version: string;
  body: {
    happened: BriefLine[];
    logic: BriefLine[];
    counter: string[];
    gaps: string[];
    direction: string;
    why: string[];
  };
  materials: { id: string; version_id: string; text: string; url?: string | null }[];
  check: Record<string, unknown>;
  model: string | null;
  created_at: string;
  marks: { mark: MarkValue; user: string; at: string; card_id?: string }[]; // oldest first
  nct: string;
  event_date: string | null;
}
// S2 (the CDE lists, M21): a card, a row of the weekly table, a calendar row. A card has no registration number: its
// object is the Atlas regulatory object.
export interface S2Card extends Omit<BriefCard, "nct"> {
  object_key: string;
  list: string;
  jiangsu_words: string[]; // the Jiangsu place names the applicant's name has
  jiangsu_basis?: "name" | "jiangsu" | "city" | null; // FDA cards: judged by "Jiangsu" in the name, or by a city's pinyin only
  city_note?: string | null; // FDA recall: the Taizhou note (it may be Jiangsu's or Zhejiang's)
}
export interface S2Row {
  object_key: string;
  list: string;
  list_zh: string;
  drug_name: string;
  applicant: string;
  event_date: string | null;
  events: string[];
  text: string;
  reason: string;
  tags: string[];
  url: string | null;
  same_content_records: number;
}
export interface S2CalendarRow {
  type: "data_protection_end" | "notice_end";
  due_date: string;
  title: string;
  drug_name: string;
  holder: string;
  accept_no: string | null;
  approval_no: string | null;
  protection_period: string | null;
}
export interface BriefTrialRow {
  nct: string;
  title: string;
  sponsor: string;
  phase: string;
  event_date: string | null;
  events: string[];
  not_passed: string[];
  url: string;
}
export interface BriefLedgerRow {
  nct: string;
  title: string;
  sponsor: string;
  phase: string;
  event_date: string | null;
  weights: string[];
}
export interface BriefWithheldRow {
  nct: string;
  title: string;
  sponsor: string;
  phase: string;
  event_date: string | null;
  events: string[];
  reason: string;
}
export interface BriefDueRow {
  nct: string;
  title: string;
  sponsor: string | null;
  phase: string;
  due_date: string;
  overdue_days: number | null;
  kind: "open_recruiting" | "followup_overdue" | null;
  update_kind: "never_updated" | "updated_still_open" | null;
  last_update_posted: string | null;
  sponsor_country: string | null;
  jiangsu_site: boolean;
}
export interface BriefOverdueStock {
  count: number;
  never_updated: number;
  updated_still_open: number;
  pull_id: number | null;
  pull_finished_at: string | null;
  as_of: string;
}
export interface Brief {
  week: string;
  cards: BriefCard[];
  listed: BriefTrialRow[];
  ledger: Record<string, BriefLedgerRow[]>;
  over_quota: BriefTrialRow[];
  withheld: BriefWithheldRow[];
  coverage: {
    source: string;
    last_first_seen: string | null;
    note: string;
    last_daily_ok: string | null;
    last_weekly_ok: string | null;
  };
  counts: {
    cards: number;
    listed: number;
    ledger: number;
    over_quota: number;
    withheld: number;
    s2_cards: number;
    s2_listed: number;
  };
  s2_cards: S2Card[];
  s2_listed: S2Row[];
  overdue_new: BriefDueRow[];
  overdue_stock: BriefOverdueStock | null;
  calendar: (BriefDueRow | S2CalendarRow)[];
}
// The stored standing list of silent trials (GET /api/overdue, oldest due date first; a trial the registry has moved
// on from is cleared and not in it). The weekly brief's count of the current week is read from the same list.
export interface OverdueStockRow {
  nct: string;
  title: string | null;
  lead_sponsor: string | null;
  phases: string[] | null;
  due_date: string;
  overdue_days: number | null;
  kind: BriefDueRow["kind"];
  update_kind: BriefDueRow["update_kind"];
  last_update_posted: string | null;
  sponsor_country: string | null;
  jiangsu_site: boolean | null;
  lead_class: string | null;
}
export const getOverdue = (limit = 5000) => request<OverdueStockRow[]>("GET", `/api/overdue?limit=${limit}`);
// The one Chinese word table of the site: {phase, status, sponsor_class, value_type}, each {code: Chinese}.
export type Vocab = Record<"source" | "phase" | "status" | "sponsor_class" | "value_type" | "reg_list" | "reg_stage", Record<string, string>>;
export const getVocab = () => request<Vocab>("GET", "/api/vocab");
// One trial as the registry holds it now, and what changed against its earlier version (GET /api/trials/{nct}).
export interface TrialView {
  nct: string;
  title: string;
  url: string;
  first_seen_at: string | null;
  fields: Record<string, string | null>;
  compare: {
    changes: { field: string; old: string | null; new: string | null; old_type?: string | null; new_type?: string | null }[];
  } | null;
}
// The newest ready card of one trial (GET /api/trials/{nct}/card); 404 when there is none.
export interface TrialCard {
  id: string;
  nct: string;
  week: string | null;
  event_date: string | null;
  events: string[];
  tags: string[];
  body: { happened: BriefLine[] | null; why: string[] | null; counter: string[] | null; gaps: string[] | null; direction: string | null };
  materials: { id: string; version_id: string; text: string; url?: string | null }[];
}
export const getTrialCard = (nct: string) => request<TrialCard>("GET", `/api/trials/${encodeURIComponent(nct)}/card`);
export const getTrial = (nct: string) => request<TrialView>("GET", `/api/trials/${encodeURIComponent(nct)}`);
export const getBrief = (week: string) => request<Brief>("GET", `/api/brief?week=${encodeURIComponent(week)}`);
export const markCard = (id: string, mark: MarkValue) =>
  request<{ card_id: string; mark: MarkValue }>("POST", `/api/cards/${id}/mark`, { mark });
// ---- data holdings (M55): read only ---------------------------------------------------------------------------------------

export interface InvStatus {
  kind: string;
  text: string;
}
export interface InvCard {
  id: string;
  name: string;
  what: string;
  status: InvStatus;
  count: string;
  span: string;
  fresh: string;
  collecting: boolean;
  source: string;
  share: number;
  has_data?: boolean;
  unqueued?: number; // columns with no active run and not in the scheduler's list (shown 没排上)
  stuck?: number; // columns of the category with an unfinished read that has stopped (shown 卡住)
}
export interface InvHome {
  read_at: string | null;
  live_ok: boolean;
  reconciled_at: string | null;
  ui: Record<string, string>;
  intro: string;
  plain: string;
  total: string;
  facts: { label: string; value: string }[];
  ticker: { title: string; arrived: string }[];
  categories: InvCard[];
  provenance: {
    title: string;
    hint: string;
    items: { mark: string; name: string; what: string }[];
  };
}
export interface InvColumn {
  id: string;
  name: string;
  note: string;
  url: string | null;
  table: boolean;
  count: string;
  status: InvStatus;
  span: string;
  fresh: string;
  collecting: boolean;
  as_of: string | null;
  site_note: string | null;
}
export interface InvSample {
  title: string;
  column: string;
  dated: string;
  date_label: string | null;
  arrived: string;
  url: string | null;
  url_is_page: boolean;
  body: string;
  attachments: string[];
}
export interface InvCategoryPage {
  read_at: string | null;
  reconciled_at: string | null;
  ui: Record<string, string>;
  id: string;
  name: string;
  what: string;
  status: InvStatus;
  count: string;
  span: string;
  fresh: string;
  source: string;
  collecting: boolean;
  sources: { name: string; url: string }[];
  columns: InvColumn[];
  fields: {
    rows: { name: string; use: string; example: string; where: string }[];
    note: string;
  };
  samples: InvSample[];
  no_samples: string;
}
export interface InvTable {
  unreadable: boolean;
  no_rows: string;
  dates?: boolean;
  note: string;
  date_label: string | null;
  headers: { name: string; use: string; raw: string }[];
  rows: {
    n: number;
    dated: string;
    arrived: string;
    url: string | null;
    url_is_page: boolean;
    version: string | null;
    cells: { text: string; long: boolean; key: string | null }[];
  }[];
  cursor: string | null;
  from: number;
  to: number;
  total: number | null;
  has_more: boolean;
}
export const getInventory = () => request<InvHome>("GET", "/api/inventory");
export const getInventoryCategory = (id: string) =>
  request<InvCategoryPage>("GET", `/api/inventory/${id}`);
export const getInventoryRows = (
  id: string,
  column: string,
  cursor: string | null,
  start: number,
) =>
  request<InvTable>(
    "GET",
    `/api/inventory/${id}/${column}/rows?start=${start}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
  );
export const getInventoryValue = (
  id: string,
  column: string,
  version: string,
  key: string,
) =>
  request<{ text: string }>(
    "GET",
    `/api/inventory/${id}/${column}/value?version=${encodeURIComponent(version)}&key=${encodeURIComponent(key)}`,
  );

// ---- 业务全景 numbers (M58): read only, same sources as the data-holdings page -----------------------------

export interface InvNumbers {
  read_at: string | null;
  reconciled_at?: string | null; // the daily snapshot's time, Beijing "12-02 06:10"
  counts_ok: boolean;
  originals: number;
  originals_by_category: Record<string, number>;
  originals_by_column?: Record<string, number>; // one source alone, "category/column"
  drug_text?: string | null; // the drug line in Atlas's own words (linked drugs, how far checked, names not yet checked)
  status_by_column?: Record<string, string>; // the column's state in the data-holdings page's own words
  objects: Record<string, number>; // Atlas object counts by kind: org, drug, trial, condition, application
  // the graph base when Atlas reports one, else null: name, version, day it went live, node counts by kind
  graph: {
    name?: string;
    version?: string;
    activated_at?: string;
    nodes?: Record<string, number | null>;
  } | null;
  cards_ready: number | null;
}
export const getInventoryNumbers = () => request<InvNumbers>("GET", "/api/inventory/numbers");
export interface InvLedgerColumn {
  title: string;
  big: string;
  unit: string;
  lines: string[];
  red: string[];
}
export interface InvLedger {
  ok: boolean;
  generated_at?: string | null;
  columns?: InvLedgerColumn[];
  red?: string[];
}
export const getInventoryLedger = () => request<InvLedger>("GET", "/api/inventory/ledger");

// ---- M59 object page (read only) ------------------------------------------------------------

export interface ObjSource {
  title: string;
  url: string | null;
  published_at: string | null;
  first_seen_at: string | null;
}
export interface ObjCandidate {
  ref: string;
  kind: string;
  kind_label: string;
  name: string;
  matched_by: string;
  claim_count: number;
}
export interface ObjSearch {
  query: string;
  exact: { ref: string } | null;
  candidates: ObjCandidate[];
}
export interface ObjClaim {
  claim_id: number;
  label: string;
  text: string;
  hint?: string | null; // the original wording when the shown text is a translation
  own: boolean;
  about_name: string | null;
  about_ref: string | null;
  method_label: string;
  model_judged: boolean;
  event_date: string | null;
  source_date: string | null;
  collected_at: string | null;
  source: ObjSource | null;
  source_missing: boolean;
  parse_gate?: { status: string; reason?: string | null; doc_kind?: string | null } | null; // 出处是 PDF 正文时 fabric 解析质量门的状态
  parse_gate_note?: string; // 没过门时的说明：不当事实用，以原件为准
}
export interface ObjConflict {
  label: string;
  items: (Omit<ObjClaim, "own" | "about_name" | "about_ref"> & { latest: boolean })[];
}
export interface ObjBlock {
  count: number;
  groups: { group: string; label: string; count: number }[];
  group: string | null;
  items: ObjClaim[];
  cursor: number | null;
}
export interface ObjPage {
  ref: string;
  kind: string;
  kind_label: string;
  name: string;
  header: {
    aliases: { text: string }[];
    ids: { label: string; value: string }[];
    flags: { text: string; tone: "warn" | "info" }[];
    merged: { name: string }[];
  };
  claims: { own?: ObjBlock; about?: ObjBlock; conflicts: ObjConflict[] };
  timeline: { date: string; kind: string; text: string; claim_id: number; source: ObjSource | null; ref: string | null; sub?: string }[];
  links: { kind: string; label: string; total: number; items: { ref: string; name: string }[] }[];
  graph: { from: string; targets: string[]; diseases: string[] } | null;
  unmatched: { kind: string; text: string; ref: string | null }[];
  related?: {
    cards: { id: string; day: string; week: string | null; kind: string; title: string }[] | null;
    weeks: string[] | null;
    overdue: boolean | null;
  };
  took_ms: number;
  product?: ProductProfile; // 上市产品页：Atlas《09》产品.档案（T1-06）
  roles?: OrgRoles; // 公司页：按角色报数和分组
  products?: IngredientProducts | null; // 药页：Atlas《09》成分.产品列表（T1-06）
}
// ---- 公司页按角色：作为持有人、生产企业的产品，作为申请人的受理号 -------------------------------------------------------
export interface OrgRoles {
  groups: {
    role: string;
    what: string;
    count: number;
    by_name?: boolean; // 按名字汇集（原件那一栏写着这个名字），不是对象引用
    items: { text: string; ref: string | null; source: { url: string | null; title: string } | null; version_label: string }[];
  }[];
  note: string;
}
// ---- 上市产品（T1-06 链一）：Atlas《09》两个函数的五样输出 ---------------------------------------------------------------
export interface FnStatus {
  code: string;
  text: string; // 正常 / 覆盖不全 / 对象没认准 / 撞到多个候选请选
  note: string;
}
export interface ProductSource {
  doc: string;
  title: string;
  url: string | null;
  version: string;
  at: string;
  quote: string;
  published_at: string | null;
  missing: boolean;
  version_id: string | null; // 原件版本号（和对象页同一套 provenance）
  version_label: string; // 前 12 位；没有写“版本未知”
}
export interface ProductRow {
  section: string;
  label: string;
  text: string;
  nature: "事实" | "线索";
  source: ProductSource | null;
  valid?: { from: string; to: string };
  company?: string;
  address?: string;
  site?: string;
  link?: "已连上" | "缺关联";
  origin: string; // 来路五档的中文档名：人核过 / 授权数据 / 官方栏目原样 / 公开库收录 / 模型或规则判定（只是候选）
  skeleton?: string | null; // 骨架内 / 骨架外 / 还没认准，不知在不在底图
  same_name_orgs?: { ref: string; name: string; note: string }[]; // 持有人、生产企业：名字整串相同的公司对象（候选，待人核）
  ref?: string;
  linked_name?: string;
  basis?: string;
  reason?: string;
  candidates?: { ref: string; name: string; found_by?: string; state?: string; origin?: string; skeleton?: string | null }[];
}
export interface ProductProfile {
  function: string;
  version: string;
  status: FnStatus | null;
  statement: string;
  statement_detail: string;
  status_blocks?: Record<string, string>; // 分块的状态：产品 / 成分 / 公司
  total: Record<string, number> | null;
  rows: ProductRow[];
  clues: { text: string; ref: string; nature: "线索"; note: string; origin: string }[];
  slots: { direction: string; slots: { name: string; value: string; source: ProductSource | null; origin: string | null }[] }[];
  approval_no: string;
  country: string;
}
export interface IngredientProducts {
  function: string;
  version: string;
  status: FnStatus | null;
  statement: string;
  total: Record<string, number> | null;
  rows: {
    ref: string;
    name: string;
    approval_no: string;
    dosage_form: string;
    strength: string;
    holders: string[];
    manufacturers: string[];
    combo: boolean;
    nature: "事实";
    source: ProductSource;
    origin: string;
  }[];
  skeleton?: string | null;
  clues: { ref: string; name: string; approval_no: string; written: string; text: string; nature: "线索"; note: string; origin: string }[];
  refused?: string;
}
// ---- 同靶点（链二用的图函数；整块是线索）：Atlas /api/graph/drugs/{id}/peers ---------------------------------------------
export interface PeerStep {
  rel: string;
  tier: string; // 来路五档
  basis: string; // 哪一类出处：底图的线 / 我们采到的原件 / 其他（雷达转发处给的，不带内部编号）
  has_version: boolean; // 有没有原件版本
  source_name?: string;
  source_dbs?: string[];
  source_urls?: string[]; // 公开库给的原文网址
  original_url?: string; // 试验那几步：登记页
  version_label?: string;
}
export interface DrugPeers {
  graph: { built_at: string; skeleton: string; skeleton_license: string } | null;
  drug: { key: string; name: string }[];
  peer_count: number;
  version_unknown: number;
  target_status: string;
  note: string | null;
  own_targets: { gene: string; steps: PeerStep[] }[];
  not_connected: { name: string; waiting_for: string }[];
  peers: {
    nature: string;
    gene: string;
    peer: string;
    max_phase: string | null;
    trial_count: number;
    sponsors: string[];
    target_steps: PeerStep[];
    own_target_steps?: PeerStep[];
    trials: { nct: string; phases: string[]; status: string; sponsor: string; steps: PeerStep[] }[];
  }[];
}
export const getDrugPeers = (ref: string) => request<DrugPeers>("GET", `/api/object-page/peers?ref=${encodeURIComponent(ref)}`);

export const searchObjects = (q: string) =>
  request<ObjSearch>("GET", `/api/object-page/search?q=${encodeURIComponent(q)}`);
export const getObjectPage = (ref: string, block?: "own" | "about", group?: string | null, cursor?: number | null) =>
  request<ObjPage>(
    "GET",
    `/api/object-page/page?ref=${encodeURIComponent(ref)}${block ? `&block=${block}` : ""}${group ? `&group=${encodeURIComponent(group)}` : ""}${cursor ? `&cursor=${cursor}` : ""}`,
  );

// ---- people's judgments on Atlas objects (M60) -----------------------------------------------------------------------------
export interface ObjRef {
  id: string;
  name: string;
}
export interface PendingRow {
  kind: "country" | "same_drug" | "not_drug_name" | "same_company" | "drug_link";
  relation?: "same" | "member_of";
  tier?: number; // 认药：第几档（0 带剂量真药、1 卡里的药…）
  tier_label?: string;
  follow_n?: number; // 认药：确认后同写法另外几个药对象跟着连
  candidates?: DrugCandidate[]; // 认药：学生页带着，最多 5 个
  object: ObjRef;
  other: ObjRef | null;
  reason: string;
  source?: string;
  evidence?: string;
  impact: { trials: number; signals: number; cards: number; applications?: number };
  score: number;
}
// 认药的候选（M69）：从哪来、候选卡；reasons_allowed 里为 false 的理由对这个写法和候选不成立（置灰）
export interface DrugCandidate {
  cid: string;
  anchor: string;
  name: string;
  source: string;
  source_text: string;
  why?: string; // 为什么成了候选（一句话）
  card: {
    name?: string;
    aliases?: string[];
    matched_alias?: string | null; // 写法对上的那个名字（在 aliases 里，标亮）
    type?: string | null; // 药的类型
    ids?: Record<string, string | string[]>;
    targets?: string[];
    originator?: string; // 原研公司；没有这项数据就没有这个字段，不画这一行
    definition?: string;
  };
  reasons_allowed?: Record<string, boolean>;
}
export interface Pending {
  assigned?: number; // 学生：分给他几条
  done?: number; // 学生：其中已判几条
  counts: Record<string, number>;
  rows: PendingRow[];
  next: number | null;
}
export interface FollowState {
  state: "running" | "done" | "failed" | "none";
  signals_rejudged?: number;
  cards_rewritten?: number;
  failed?: number;
}
export interface JudgmentResult {
  ok: boolean;
  judgment_id: number;
  follow?: FollowState;
  drug_count_before?: number;
  drug_count_after?: number;
}
export interface TrailRow {
  judgment_id: number;
  kind: string;
  action: "confirm" | "deny" | "revoke";
  by: string;
  at: string;
  note: string;
  object: { id: string; name: string | null };
  other: { id: string; name: string | null } | null;
  revoked_by: number | null;
  follow: FollowState | null;
  submitted_by?: string | null; // 学生的 public_id；老师看到 *_name
  submitted_at?: string | null;
  submitted_by_name?: string | null;
  decided_by?: string | null;
  decided_by_name?: string | null;
  decided_at?: string | null;
}
export const getPending = (kind: string, offset: number) =>
  request<Pending>("GET", `/api/judgments/pending?offset=${offset}${kind ? `&kind=${encodeURIComponent(kind)}` : ""}`);
export const getTrail = (cursor?: number) =>
  request<{ rows: TrailRow[]; next: number | null }>("GET", `/api/judgments/trail${cursor ? `?cursor=${cursor}` : ""}`);
export const postJudgment = (what: "country" | "same-drug" | "same-company", body: Record<string, unknown>) =>
  request<JudgmentResult>("POST", `/api/judgments/${what}`, body);
export const revokeJudgment = (judgment_id: number, note: string) =>
  request<JudgmentResult>("POST", "/api/judgments/revoke", { judgment_id, note });

// ---- 公网审核：学生提交、老师审核、两人标注 ------------------------------------------------------------------
export type SubmitKind = "country" | "same_drug" | "same_company" | "drug_link" | "not_drug_name";
export type SubmissionStatus = "pending_teacher" | "approved" | "rejected";
export interface SubmitBody {
  choice?: "unsure" | "not_drug" | "none_of_these" | "insufficient" | "is_drug"; // 是药名（只用于药名判断） / 拿不准 / 这不是药名 / 都不是 / 依据不够：只记意见，不写说法
  reason_code?: string; // 选"是同一个"时必选的理由
  source_opened?: string[]; // 点开过的出处链接（审核页改版）
  disagree_note?: string; // 和程序初判不一致时写的说明
  seconds?: number; // 从打开这一屏到提交，前端记
  pick_shown?: boolean; // 人选完后看到了程序初判
  kind: SubmitKind;
  verdict?: string; // same | different | subsidiary
  org_id?: string;
  country?: string;
  drug_a?: string;
  drug_b?: string;
  drug?: string; // 认药：写法的代表药对象
  anchor?: string; // 认药：选的候选
  suggested_name?: string; // 认药：都不是时，学生认为对的药名
  org_a?: string;
  org_b?: string;
  keep?: string;
  parent?: string;
  note: string;
}
export interface MineRow {
  id: number;
  candidate?: DrugCandidate | null; // 认药：学生选的候选（提交时的样子）
  suggested_name?: string | null;
  choice?: "unsure" | "not_drug" | "none_of_these" | "insufficient" | "is_drug" | null;
  reason_code?: string | null;
  seconds?: number | null;
  kind: SubmitKind;
  verdict: string;
  object: ObjRef;
  other: ObjRef | null;
  country?: string | null;
  note: string;
  status: SubmissionStatus;
  submitted_at: string;
  decided_at: string | null;
  reject_reason: string | null;
}
export interface GroupSubmission extends MineRow {
  submitter: string; // public_id；显示用 submitter_name
  submitter_name: string | null;
  object_state?: string; // 雷达目前不给；有就显示
  impact?: { trials: number; cards?: number }; // 同上
  stale?: boolean; // 同上
}
export interface PersonRow {
  median_seconds: number | null; // 每条中位用时（秒）
  known_correct_pct: number | null; // 已知答案题答对几成（百分数）
  known_n: number;
  agree_pct: number | null; // 和另一人一致几成
  agree_n: number;
  id: string; // public_id
  name: string;
  submitted: number;
  approved: number;
  rejected: number;
  labeled: number;
  last_at: string | null;
}
// 雷达要 {kind, payload, note}：内容字段放进 payload（备注由雷达并进去）。
export const submitJudgment = (body: SubmitBody) => {
  const { kind, note, choice, reason_code, seconds, source_opened, disagree_note, pick_shown, ...rest } = body;
  const payload = Object.fromEntries(Object.entries(rest).filter(([, v]) => v !== undefined && v !== ""));
  return request<{ id: number; status: SubmissionStatus }>("POST", "/api/judgments/submit", {
    kind,
    note,
    payload,
    choice,
    reason_code,
    seconds,
    source_opened,
    disagree_note,
    pick_shown,
  });
};
export const getMine = () => request<{ rows: MineRow[] }>("GET", "/api/judgments/mine");
const q = (o: Record<string, string | undefined>) => {
  const p = Object.entries(o).filter(([, v]) => v);
  return p.length ? "?" + p.map(([k, v]) => `${k}=${encodeURIComponent(v!)}`).join("&") : "";
};
export const getGroupSubmissions = (o: { status?: string; by?: string; group?: string }) =>
  request<{ rows: GroupSubmission[] }>("GET", `/api/judgments/group/submissions${q(o)}`);
export const approveSubmission = (sid: number) => request<{ ok: boolean; followed?: number }>("POST", `/api/judgments/group/${sid}/approve`, {});
export const rejectSubmission = (sid: number, reason: string) =>
  request<{ ok: boolean }>("POST", `/api/judgments/group/${sid}/reject`, { reason });
export const getPeople = (group?: string) => request<{ people: PersonRow[] }>("GET", `/api/judgments/group/people${q({ group })}`);

export type LabelAnswer = "same" | "different" | "unsure" | "not_drug";
export interface LabelSide {
  name: string;
  kind?: string | null; // 对象册给的类型，没有就不显示
}
export interface LabelItem {
  item_id: number | null; // null = 没有题了
  a?: LabelSide;
  b?: LabelSide;
  today?: number; // 今天已标几道
  assigned?: number; // 分给他几条
  done?: number; // 其中已标几条
  finished?: boolean;
  evidence?: EvidenceSide[];
}
export interface EvidenceTrial {
  nct: string;
  sponsor: string | null;
  conditions: string[];
  phase: string[];
  quote: string;
}
export interface EvidenceSide {
  origin?: string | null; // 清单那行的来历说明（放在对应的那一边）
  ref: string | null;
  name: string | null;
  trials_n: number;
  trials: EvidenceTrial[];
}
export interface ReasonOpt {
  code: string;
  label: string;
  side?: "cn" | "not_cn" | "any"; // 国别理由用：判中国、判不是中国、两边都行
}
export interface Reasons {
  same_reasons: ReasonOpt[];
  other_note_min: number;
  country_basis?: ReasonOpt[]; // 国别“凭哪一条”：后端只给一串（说中国的理由 + other）
  not_drug_reasons?: ReasonOpt[]; // 药名判断选“不是药名”时的小类
}
export const getTrialEvidence = (ids: string[]) =>
  request<{ evidence: EvidenceSide[] }>("GET", `/api/judgments/evidence?a=${encodeURIComponent(ids[0])}${ids[1] ? `&b=${encodeURIComponent(ids[1])}` : ""}`);
export const getLabelEvidence = (item_id: number) => request<{ evidence: EvidenceSide[] }>("GET", `/api/labels/${item_id}/evidence`);
export const getReasons = () => request<Reasons>("GET", "/api/judgments/reasons");
export interface LabelRow {
  item_id: number;
  a: LabelSide;
  b: LabelSide;
  answers: { labeler: string; labeler_name: string | null; answer: LabelAnswer; note: string; labeled_at: string; seconds?: number | null; correct?: boolean }[];
  agree: boolean | null;
  disputed: boolean;
  decision: { decided_by_name: string | null; answer: LabelAnswer; decided_at: string } | null;
  known_answer?: LabelAnswer; // 只有老师和管理员的接口会带
}
export const getNextLabel = () => request<LabelItem>("GET", "/api/labels/next");
export const postLabel = (item_id: number, answer: LabelAnswer, note: string, seconds?: number) =>
  request<{ ok: boolean; today?: number }>("POST", `/api/labels/${item_id}`, { answer, note, seconds });
export const getGroupLabels = (o: { labeler?: string; group?: string }) =>
  request<{ rows: LabelRow[] }>("GET", `/api/labels/group${q(o)}`);
export const getDisputes = (group?: string) => request<{ rows: LabelRow[] }>("GET", `/api/labels/disputes${q({ group })}`);
export const decideLabel = (item_id: number, answer: LabelAnswer) =>
  request<{ ok: boolean }>("POST", `/api/labels/${item_id}/decide`, { answer });

// ---- 审核页改版：依据栏、初判对比、进度（后端 panel / progress 两个接口） -------------------------------------------------
export interface PanelItem {
  text?: string; // 程序整理的一句话
  quote?: string; // 出处里的原话
  url?: string;
  url_label?: string;
  origin?: string; // 来路：官方栏目、公司披露、公开库、程序上网查的、模型猜的
  missing?: boolean; // 原件里没找到（照实写，不猜）
  goto?: string; // 名字相近的对象：点“看它”跳到清单里那一条
}
export interface PanelSection {
  key: string;
  title: string;
  level?: "strong" | "weak" | "warn" | "info";
  level_label?: string;
  empty?: boolean; // 没有资料：照实写
  unavailable?: boolean; // 取不到（不等于没有）
  empty_text?: string;
  note?: string; // 例如“程序只存了网址，请点开看原件”
  items: PanelItem[];
}
export interface PanelTrial {
  nct: string;
  phase?: string;
  conditions?: string;
}
export interface PanelData {
  kind: string;
  question: string;
  subject: { name: string; sub?: string };
  rule?: string; // 口径
  sections: PanelSection[];
  consequence?: string; // 后果（其他类别后端给的）
  after_text?: string; // after 栏原文（国别的固定后果，不直接显示）
  trials_n?: number;
  trials?: PanelTrial[];
}
export interface PanelCompare {
  program_pick: string | null; // 程序初判（国别：国家代码）；null = 没有初判
  source?: string; // 初判来路（后端的 how）
  agree: boolean | null;
}
// 后端（Atlas /panel、/initial，雷达原样转接）的原样：每栏 {key,title,strength, value|records|countries+trials|links|text…, empty?, unavailable?, note?}。
// 下面的 adaptPanel / getInitial 是唯一的转换处；组件只读上面的 PanelData / PanelCompare。
interface RawRecord {
  source: string;
  country?: string | null;
  state?: string | null;
  city?: string | null;
  address_text?: string | null;
  letter_date?: string | null;
  url?: string | null;
}
interface RawSection {
  key: string;
  title: string;
  strength: string;
  value?: string;
  records?: RawRecord[];
  countries?: { country: string; trials: number }[];
  trials?: number;
  cn_site_trials?: number;
  links?: string[];
  text?: string;
  empty?: boolean;
  unavailable?: boolean;
  note?: string;
  facts?: RawFact[]; // self：注册地、主要营业地、上市地（披露原件原话）
  changes?: RawFact[]; // self：改名、迁址
  objects?: { id: string; name: string; trials: number; in_review: boolean; why: string }[]; // similar
}
interface RawFact {
  label: string;
  value: string;
  missing?: boolean;
  url?: string | null;
  date?: string | null;
  form?: string | null;
}
interface RawPanel {
  kind: string;
  unsupported?: boolean;
  object?: { id: string; name: string };
  question?: string;
  rule?: string;
  sections: RawSection[];
}
const levelOf = (strength: string): PanelSection["level"] =>
  !strength
    ? undefined
    : strength.startsWith("模型") || strength.startsWith("提醒")
      ? "warn"
      : strength.startsWith("弱")
        ? "weak"
        : strength.startsWith("官方") || strength.startsWith("公司披露")
          ? "strong"
          : "info";
const hostOf = (u: string) => u.replace(/^https?:\/\//i, "").split("/")[0];
// 注册地等几栏是原件原话（引号）；改名、迁址是程序把前后两份原件的原话并在一起说（不加引号）
const factItem = (f: RawFact, quoted: boolean): PanelItem =>
  f.missing
    ? { text: `${f.label}：${f.value}`, missing: true }
    : {
        text: quoted ? `${f.label}：` : `${f.label}：${f.value}`,
        quote: quoted ? f.value : undefined,
        url: f.url ?? undefined,
        url_label: `打开原件（${[f.date, f.form].filter(Boolean).join(" ")}）`,
      };
function sectionItems(s: RawSection): PanelItem[] {
  if (s.facts) return [...s.facts.map((f) => factItem(f, true)), ...(s.changes ?? []).map((f) => factItem(f, false))];
  if (s.objects)
    return s.objects.map((o) => ({ text: `${o.name}　·　${o.trials} 个试验${o.in_review ? "　·　也在等人核的清单里" : ""}`, origin: o.why, goto: o.id }));
  if (s.value) return [{ text: s.value }];
  if (s.text && s.key !== "after") return [{ text: s.text }];
  if (s.records)
    return s.records.map((r) =>
      r.address_text !== undefined || r.letter_date !== undefined
        ? { text: `${r.source}：${r.address_text || "地址没写"}${r.letter_date ? `（${r.letter_date}）` : ""}`, url: r.url ?? undefined, url_label: "打开回应函" }
        : { text: `${r.source}：${[r.city, r.state, r.country].filter(Boolean).join("，") || "地址没写"}` },
    );
  if (s.countries?.length)
    return [{ text: `${s.trials ?? ""} 个试验里，各国的点位数：${s.countries.map((c) => `${countryZh(c.country)} ${c.trials}`).join("、")}` }];
  if (s.links) return s.links.map((u) => ({ url: u, url_label: hostOf(u) }));
  return [];
}
function adaptPanel(r: RawPanel): PanelData {
  const after = r.sections.find((s) => s.key === "after");
  return {
    kind: r.kind,
    question: r.question ?? "",
    subject: { name: r.object?.name ?? "" },
    rule: r.rule,
    consequence: undefined, // 后果由判断栏按人的选择现写（见 judgeLogic.consequenceText），不再用 after 栏的固定文字
    after_text: after?.text,
    trials_n: after?.trials,
    sections: r.sections
      .filter((s) => s.key !== "after")
      .map((s) => ({
        key: s.key,
        title: s.title,
        level: levelOf(s.strength),
        level_label: s.strength,
        empty: s.empty || s.unavailable || undefined,
        unavailable: s.unavailable,
        empty_text: s.empty || s.unavailable ? s.note : undefined,
        note: s.empty || s.unavailable ? undefined : s.note,
        items: sectionItems(s),
      })),
  };
}
export type PanelResp = PanelData;
export const getPanel = async (kind: string, a: string, b?: string) => {
  const raw = await request<RawPanel & { other?: ObjRef; ok?: boolean }>("GET", `/api/judgments/panel${q({ kind, a, b })}`);
  // 同药、认药的栏是 compare / sponsor_warning / origin / trials / spelling / candidates（见 面板接口-同药认药.md），原样交给 JudgePanel 按 key 渲染
  if (kind === "same_drug" || kind === "drug_link" || kind === "not_drug_name") return { ...raw, subject: { name: [raw.object?.name, raw.other?.name].filter(Boolean).join(" ／ ") }, sections: raw.sections } as unknown as PanelData;
  return adaptPanel(raw);
};
// 程序初判：人选完才取，answer 是人选的国家代码；学生不带 answer 会被拒
interface RawInitial {
  has_initial: boolean;
  pick?: string;
  how?: string;
  differs?: boolean;
}
export const getInitial = async (kind: string, a: string, answer: string, b?: string): Promise<PanelCompare> => {
  const r = await request<RawInitial>("GET", `/api/judgments/initial${q({ kind, a, b, answer })}`);
  return r.has_initial ? { program_pick: r.pick ?? null, source: r.how, agree: !r.differs } : { program_pick: null, agree: null };
};
export interface Progress {
  todo: number;
  waiting: number;
  approved: number;
  rejected: number;
  total?: number; // 分给这个人的总条数
  by_key?: Record<string, "todo" | SubmissionStatus>; // 每条的状态（目前页面不用）
}
export const getProgress = () => request<Progress>("GET", "/api/judgments/progress");

// ---- 审核页改版 第二块：老师屏、同药并排、认药面板（接口形状以 面板接口-同药认药.md 为准，到位后核对） -------------------------------------
export interface GroupSubmission {
  program_pick?: string | null; // 程序的初判（国别：国家代码）
  program_pick_label?: string | null;
  differs?: boolean; // 学生和初判不一致
  source_opened?: string[]; // 点开过的出处
  disagree_note?: string | null; // 不一致时学生写的说明
  reason_code?: string | null;
}
// 同药并排：compare 栏的一行（state：same 有重合 / differ 两边都有资料但对不上 / missing 至少一边没资料 / only 天然不同不比较）
export interface CompareSide {
  values: string[];
  empty?: boolean;
}
export interface CompareRow {
  key: string;
  label: string;
  a: CompareSide;
  b: CompareSide;
  state: "same" | "differ" | "missing" | "only";
}
// 同药、认药面板里按 key 渲染的栏（国别的栏仍走 PanelSection）；没见过的 key 跳过
export interface DrugSection {
  key: string;
  title?: string;
  strength?: string;
  empty?: boolean;
  note?: string;
  rows?: CompareRow[]; // compare
  differ?: string[];
  trials?: unknown; // compare：{a,b} 试验数；spelling：试验列表
  warning?: boolean; // sponsor_warning
  text?: string;
  origins?: { ref: string; text: string }[]; // origin（同药）
  teacher_only?: boolean; // r7
  reason?: string; // r7：程序为什么拿不准
  verdict?: string; // r7：程序的结论 unsure / is_drug / not_drug
  origin?: string; // spelling
  name?: string;
  trials_n?: number;
  // trials：每边的试验；filings：每边在受理表、监管名单里的出现（items）
  sides?: { ref: string; name?: string; trials_n?: number; trials?: { nct: string; sponsor?: string; conditions?: string[]; phase?: string[]; quote?: string }[]; items?: Filing[] }[];
  candidates?: DrugCandidate[]; // candidates
}
// 受理表、监管名单里的一条（官方原文）：哪张表、受理号、申请人、日期、药名原文
export interface Filing {
  source: string;
  no: string;
  applicant: string;
  date: string;
  date_label?: string;
  quote?: string;
  stage?: string;
}
export interface PanelData {
  object?: ObjRef; // 同药、认药的面板是 object / other，没有 subject
  other?: ObjRef;
  ok?: boolean; // 认药：false = 没有足够依据
  strength?: string;
}
