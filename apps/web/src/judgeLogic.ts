// 判断栏的规则（纯函数，便于单测）：选完才显示程序初判；理由必选；依据不够要写缺什么；不一致要写说明。
import type { ReasonOpt, SubmitBody } from "./api";

export type Pick = "" | "cn" | "other" | "unsure" | "insufficient";

// 后端 config/review_reasons.json 的 country_basis（取不到理由接口时的备用，代码、短句、side 与后端一致）
export const DEFAULT_BASIS: ReasonOpt[] = [
  { code: "hq_or_main_place_cn", label: "总部或主要营业地在中国", side: "cn" },
  { code: "registered_cn", label: "注册地在中国", side: "cn" },
  { code: "cn_group_subsidiary", label: "是中国集团的子公司", side: "cn" },
  { code: "hospital_university_location", label: "医院、高校，所在地在中国", side: "cn" },
  { code: "hq_or_main_place_foreign", label: "总部或主要营业地不在中国", side: "not_cn" },
  { code: "registered_foreign", label: "注册地不在中国", side: "not_cn" },
  { code: "foreign_group_subsidiary", label: "是外国集团在华的子公司或分支（按母公司算）", side: "not_cn" },
  { code: "hospital_university_abroad", label: "医院、高校，所在地不在中国", side: "not_cn" },
  { code: "other", label: "其他（必写说明）", side: "any" },
];

export const NOTE_MIN = 6;
export const isOtherCode = (c: string) => c === "other";

// “凭哪一条”的可选项：选“是中国企业”给 cn 和 any；选“不是”给 not_cn 和 any；拿不准、依据不够不要理由。
export function basisFor(p: Pick, all: ReasonOpt[]): ReasonOpt[] {
  const side = p === "cn" ? "cn" : p === "other" ? "not_cn" : "";
  return side ? all.filter((b) => b.side === side || b.side === "any" || !b.side) : [];
}

export interface CountryForm {
  pick: Pick;
  country: string; // 选“不是”时的两位国家代码
  reason: string;
  note: string; // 备注（选填）；选“其他”或依据不够时要写
  missing: string; // 依据不够：缺什么
  disagree: string; // 和初判不一致时的说明
  agree: boolean | null; // 程序初判对比结果；null = 没有（还没选、或取不到）
  noEvidence?: boolean;
}

// 选完后拿去问初判的值；还不能问就返回 ""
export function chosenValue(f: Pick, country: string): string {
  if (f === "cn") return "CN";
  if (f === "other" && /^[A-Za-z]{2}$/.test(country.trim())) return country.trim().toUpperCase();
  return "";
}

export function validateCountry(f: CountryForm): string {
  if (!f.pick) return "先选一个判断";
  if (f.pick === "insufficient") return f.missing.trim().length < NOTE_MIN ? "写一下缺什么资料（至少几个字）" : "";
  if (f.pick === "other" && !/^[A-Za-z]{2}$/.test(f.country.trim())) return "“不是”要填两位国家代码，如 US";
  if (f.pick === "unsure") return "";
  if (!f.reason) return "从理由里选一条";
  if (isOtherCode(f.reason) && f.note.trim().length < NOTE_MIN) return "选“其他”要在备注里写清楚";
  if (f.agree === false && f.disagree.trim().length < NOTE_MIN) return "和程序初判不一致，请写一句说明";
  return "";
}

export function buildCountryBody(f: CountryForm, orgId: string, extra: { seconds: number; opened: string[]; labelOf: (code: string) => string }): SubmitBody {
  const base = { kind: "country" as const, org_id: orgId, seconds: extra.seconds, source_opened: extra.opened };
  if (f.pick === "insufficient") return { ...base, choice: "insufficient", note: f.missing.trim() };
  if (f.pick === "unsure") return { ...base, choice: "unsure", note: f.note.trim() || "拿不准" };
  const note = f.note.trim() || extra.labelOf(f.reason);
  const disagree = f.agree === false ? { disagree_note: f.disagree.trim() } : {};
  return {
    ...base,
    country: f.pick === "cn" ? "CN" : f.country.trim().toUpperCase(),
    reason_code: f.reason,
    note,
    pick_shown: f.agree !== null,
    ...disagree,
  };
}

// ---- 同药、认药（学生）----
export type DrugPick = "" | "is_drug" | "same" | "different" | "unsure" | "insufficient" | "none_of_these" | "not_drug" | `cand:${string}`;
export interface DrugForm {
  kind?: "same_drug" | "drug_link" | "not_drug_name";
  pick: DrugPick;
  reason: string;
  note: string;
  missing: string;
  suggested: string;
  otherMin: number;
  reasonOff: boolean; // 选的理由对这个写法/候选不成立（灰的）
  squashedMismatch: boolean; // 选了“只差大小写空格连字符”，但两个写法去掉后并不相同
}
export function validateDrug(f: DrugForm): string {
  if (!f.pick) return "先选一个判断";
  if (f.pick === "insufficient") return f.missing.trim().length < NOTE_MIN ? "写一下缺什么资料（至少几个字）" : "";
  if (f.kind === "not_drug_name" && f.pick === "not_drug") {
    if (!f.reason) return "选“不是药名”要从小类里选一条";
    if (f.reason === "other" && f.note.trim().length < f.otherMin) return "选“其他”要在备注里写清楚";
  }
  if (f.pick === "same" || f.pick.startsWith("cand:")) {
    if (!f.reason) return f.pick === "same" ? "选“是同一个”要从理由里选一条" : "认到某一个候选要从理由里选一条";
    if (f.squashedMismatch) return "这两个写法去掉大小写、空格、连字符后并不相同，不能选这一条";
    if (f.reasonOff) return "这条理由对这个写法和候选不成立，换一条";
    if (f.reason === "other" && f.note.trim().length < f.otherMin) return "选“其他”要在备注里写清楚";
  }
  return "";
}
const CHOICE_NOTE: Record<string, string> = { is_drug: "是药名", unsure: "拿不准", not_drug: "这不是药名", none_of_these: "候选里都不是", different: "不是同一个", same: "是同一个" };
export function buildDrugBody(f: DrugForm, x: { kind: "same_drug" | "drug_link" | "not_drug_name"; a: string; b?: string; seconds: number; opened: string[]; labelOfReason: (c: string) => string }): SubmitBody {
  const base = { seconds: x.seconds, source_opened: x.opened };
  const ids =
    x.kind === "same_drug" ? { kind: "same_drug" as const, drug_a: x.a, drug_b: x.b } : x.kind === "not_drug_name" ? { kind: "not_drug_name" as const, drug: x.a } : { kind: "drug_link" as const, drug: x.a };
  if (f.pick === "insufficient") return { ...base, ...ids, choice: "insufficient", note: f.missing.trim() };
  const note = f.note.trim() || (f.reason ? x.labelOfReason(f.reason) : (CHOICE_NOTE[f.pick] ?? ""));
  const isCand = f.pick.startsWith("cand:");
  return {
    ...base,
    ...ids,
    note,
    verdict: x.kind === "same_drug" && (f.pick === "same" || f.pick === "different") ? f.pick : undefined,
    choice: f.pick === "unsure" || f.pick === "not_drug" || f.pick === "none_of_these" || f.pick === "is_drug" ? f.pick : undefined,
    reason_code: f.pick === "same" || isCand || (x.kind === "not_drug_name" && f.pick === "not_drug") ? f.reason : undefined,
    anchor: isCand ? f.pick.slice(5) : undefined,
    suggested_name: f.pick === "none_of_these" ? f.suggested.trim() || undefined : undefined,
  };
}

// 后果那句：没选之前不写（写了就是暗示答案），选了才告诉；拿不准、依据不够不改对象。
export const CONSEQ_HINT = "选了以后这里告诉你后果。";
export const CONSEQ_NONE = "不改动，留在清单里等别人判。";
export const CONSEQ_TAIL = "老师通过后才生效，能撤。";
export function consequenceText(kind: string, pick: string, country: string, trials: number | undefined, backend?: string, label: (code: string) => string = (c) => c.trim().toUpperCase()): string {
  if (!pick) return CONSEQ_HINT;
  if (pick === "unsure" || pick === "insufficient") return CONSEQ_NONE;
  if (kind !== "country") return backend ?? CONSEQ_TAIL; // 同药、认药、药名：后端给了就用后端的，没有就只写生效条件
  const n = trials == null ? "" : ` ${trials} `;
  if (pick === "cn") return `它的${n || " "}个试验会算中国申办方；${CONSEQ_TAIL}`;
  if (pick === "other") {
    if (!/^[A-Za-z]{2}$/.test(country.trim())) return "填好国家代码后这里告诉你后果。";
    return `它的${n || " "}个试验不算中国申办方，记成 ${label(country)}；${CONSEQ_TAIL}`;
  }
  return CONSEQ_HINT;
}
