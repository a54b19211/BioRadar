// 审核页上药的几栏写中文：期别、药类型、编号的名目。对照表外的原文照写（公开库原文），不猜。
const PHASE: Record<string, string> = {
  EARLY_PHASE1: "早期一期",
  PHASE1: "一期",
  PHASE2: "二期",
  PHASE3: "三期",
  PHASE4: "四期",
  "PHASE1/PHASE2": "一/二期",
  "PHASE2/PHASE3": "二/三期",
  NA: "不适用",
};
export const phaseZh = (p?: string | null) => (p ? (PHASE[p.toUpperCase()] ?? p) : "");
export const phasesZh = (ps?: string[] | null) => (ps ?? []).map(phaseZh).filter(Boolean).join("、");

// 底图、ChEMBL 的药类型，NCI 叙词表的语义类型（候选卡的“类型”可能是两个，用“、”连着）
const TYPE: Record<string, string> = {
  "small molecule": "小分子",
  antibody: "抗体",
  "antibody drug conjugate": "抗体偶联药物",
  protein: "蛋白",
  oligonucleotide: "寡核苷酸",
  oligosaccharide: "寡糖",
  gene: "基因",
  enzyme: "酶",
  cell: "细胞",
  ingredient: "成分",
  unknown: "不明",
  "pharmacologic substance": "药理物质",
  "amino acid, peptide, or protein": "氨基酸、多肽或蛋白",
  "organic chemical": "有机化合物",
  "inorganic chemical": "无机化合物",
  "immunologic factor": "免疫因子",
  "biologically active substance": "生物活性物质",
  "clinical drug": "临床药品",
  "hormone": "激素",
  "antibiotic": "抗生素",
  "vitamin": "维生素",
  "nucleic acid, nucleoside, or nucleotide": "核酸、核苷或核苷酸",
  "gene or genome": "基因",
  "therapeutic or preventive procedure": "治疗或预防手段",
  "intellectual product": "概念条目",
};
export const typeZh = (t?: string | null) =>
  t
    ? t
        .split("、")
        .map((x) => TYPE[x.trim().toLowerCase()] ?? x.trim())
        .join("、")
    : "";

// 候选卡的编号：不露 node、source_ids 这类字段名
export function idsZh(ids?: Record<string, unknown> | null): string {
  const out: string[] = [];
  for (const [k, v] of Object.entries(ids ?? {})) {
    const vals = (Array.isArray(v) ? v : [v]).map(String).filter(Boolean);
    if (!vals.length || k === "object") continue; // 对象册内部编号不上页面
    const label =
      k === "chembl" || (k === "node" && /^chembl/i.test(vals[0]))
        ? "ChEMBL 编号"
        : k === "ncit"
          ? "NCI 叙词表编号"
          : k === "chemical_abstracts_service_number"
            ? "CAS 号"
            : k === "node"
              ? "底图编号"
              : "来源库编号";
    out.push(`${label} ${vals.join("、")}`);
  }
  return out.join("　");
}

// 公开库的定义只存了前 200 字：截断处加省略号
export const DEF_CAP = 200;
export const defText = (d?: string | null) => (!d ? "" : d.length >= DEF_CAP && !/[。.!！?？]$/.test(d) ? `${d}…` : d);
