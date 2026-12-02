// 判断栏的规则（纯函数，便于单测）：选完才显示程序初判；理由必选；依据不够要写缺什么；不一致要写说明。
import type { ReasonOpt, SubmitBody } from "./api";

export type Pick = "" | "cn" | "other" | "unsure" | "insufficient";

export const DEFAULT_BASIS: Record<"cn" | "other" | "unsure", ReasonOpt[]> = {
  cn: [
    { code: "cn_hq", label: "总部或主要营业地在中国" },
    { code: "cn_reg", label: "注册地在中国" },
    { code: "cn_group", label: "是中国集团的子公司" },
    { code: "cn_other", label: "其他" },
  ],
  other: [
    { code: "non_hq", label: "总部或主要营业地不在中国" },
    { code: "non_reg", label: "注册在国外，没有中国总部" },
    { code: "non_group", label: "是外国集团的子公司" },
    { code: "non_other", label: "其他" },
  ],
  unsure: [
    { code: "unsure_nosrc", label: "找不到可靠的出处" },
    { code: "unsure_conflict", label: "出处互相矛盾" },
    { code: "unsure_other", label: "其他" },
  ],
};

export const NOTE_MIN = 6;
export const isOtherCode = (c: string) => c.endsWith("_other") || c === "other";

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
  if (!f.reason) return "从理由里选一条";
  if (isOtherCode(f.reason) && f.note.trim().length < NOTE_MIN) return "选“其他”要在备注里写清楚";
  if (f.agree === false && f.disagree.trim().length < NOTE_MIN) return "和程序初判不一致，请写一句说明";
  return "";
}

export function buildCountryBody(f: CountryForm, orgId: string, extra: { seconds: number; opened: string[]; labelOf: (code: string) => string }): SubmitBody {
  const base = { kind: "country" as const, org_id: orgId, seconds: extra.seconds, source_opened: extra.opened };
  if (f.pick === "insufficient") return { ...base, choice: "insufficient", note: f.missing.trim() };
  const note = f.note.trim() || extra.labelOf(f.reason);
  const disagree = f.agree === false ? { disagree_note: f.disagree.trim() } : {};
  if (f.pick === "unsure") return { ...base, choice: "unsure", reason_code: f.reason, note, ...disagree };
  return { ...base, country: f.pick === "cn" ? "CN" : f.country.trim().toUpperCase(), reason_code: f.reason, note, ...disagree };
}
