"""链二（T1-09）纯函数规则库：日期精度、个人申办方脱敏、作用方向护栏、事实句与动态流序列化。

本模块完全无网络、无数据库副作用，严守全部写卡与穿透铁律：
  1. 日期精度不虚标：任一端仅精确到月（YYYY-MM）绝不计算也不输出天数差；
     仅两版均明确精确到日（YYYY-MM-DD）才计算天数差；
  2. 个人申办方强制脱敏：识别自然人研究者申办方并替换为「个人研究者（已脱敏）」，
     同时调用 strip_contacts 清除邮箱/电话/联系人标签；
  3. 作用方向护栏：仅当双方均明写具体作用方式（排除泛型 TARGET）且确有不同时才输出
     「作用方向不同」；未明写则不输出；
  4. 底图收录的适应症显标「公开库收录」，绝不出现「已获批」；
  5. 事实句紧贴原件相邻字段、一句一个事实，结构上与线索（lead）硬隔离。
"""

import re
from datetime import date

from bioradar.inventory.privacy import strip_contacts
from bioradar.research.ontology_envelope import (
    CARD_DISCLAIMER,
    DEFAULT_SKELETON_DATE,
    DEFAULT_SKELETON_NAME,
    NATURE_FACT,
    NATURE_LEAD,
    PENETRATION_DISCLAIMER,
    SKELETON_SOURCE_TIER,
    STATUS_LABELS,
    TRIAL_COUNT_SCOPE_DISCLOSURE,
    format_skeleton_citation,
)
from bioradar.vocab import phase_zh, zh

PERSONAL_SPONSOR_LABEL = "个人研究者（已脱敏）"
DATE_RE = re.compile(r"^(\d{4})-(\d{2})(?:-(\d{2}))?$")
DEGREE_RE = re.compile(
    r"(?:,\s*(?:M\.?D\.?|Ph\.?D\.?|D\.?O\.?|R\.?N\.?|M\.?S\.?N\.?|M\.?S\.?|"
    r"Pharm\.?D\.?|M\.?B\.?B\.?S\.?|M\.?P\.?H\.?|Dr\.?P\.?H\.?|F\.?A\.?C\.?P\.?)\b|"
    r"^(?:Dr\.?|Prof\.?|Professor|Mr\.?|Ms\.?|Mrs\.?)\s+)",
    re.IGNORECASE,
)
LATIN_PERSON_RE = re.compile(
    r"^[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’-]+"
    r"(?:\s+(?:[A-Z]\.?|[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’-]+|van|von|de|del|la|le|da|di)){1,3}$"
)
CN_PERSON_RE = re.compile(r"^[\u4e00-\u9fff]{2,4}$")

GENERIC_ACTIONS = frozenset({"", "TARGET", "TARGETS", "UNKNOWN", "OTHER", "ASSOCIATED", "RELATED"})
ACTION_ZH = {
    "AGONIST": "激动剂",
    "ANTAGONIST": "拮抗剂",
    "INHIBITOR": "抑制剂",
    "ACTIVATOR": "激活剂",
    "PARTIAL AGONIST": "部分激动剂",
    "INVERSE AGONIST": "反向激动剂",
    "MODULATOR": "调节剂",
    "BLOCKER": "阻滞剂",
    "OPENER": "开放剂",
    "POSITIVE ALLOSTERIC MODULATOR": "正向变构调节剂",
    "NEGATIVE ALLOSTERIC MODULATOR": "负向变构调节剂",
    "DEGRADER": "降解剂",
    "BINDING AGENT": "结合剂",
    "SUBSTRATE": "底物",
    "STABILISER": "稳定剂",
    "HYDROLYTIC ENZYME": "水解酶",
    "RELEASING AGENT": "释放剂",
    "SEQUESTERING AGENT": "螯合剂",
}

INSTITUTION_TOKENS_EN = (
    "pharma", "pharmaceutical", "pharmaceuticals", "biopharma", "biotech", "biotechnology",
    "therapeutics", "biosciences", "medicines", "lifesciences", "laboratories", "laboratory",
    "labs", "lab", "inc", "ltd", "llc", "corp", "corporation", "company", "gmbh", "ag",
    "plc", "pty", "group", "holdings", "ventures", "partners", "cro", "diagnostics",
    "medtech", "sciences", "healthcare", "health", "medical", "biomedical", "clinical",
    "trials", "trial", "oncology", "neuroscience", "immunology", "research", "solutions",
    "systems", "system", "technologies", "technology", "services", "service", "international",
    "global", "university", "universidad", "universität", "universite", "université",
    "college", "school", "hospital", "clinic", "center", "centre", "institute", "institut",
    "institution", "academy", "foundation", "society", "association", "consortium", "network",
    "alliance", "collaborative", "cooperative", "council", "department", "ministry", "national",
    "federal", "nhs", "nih", "niddk", "nci", "niaid", "cdc", "fda", "who", "umc", "vumc",
    "trust", "board", "authority", "agency", "bureau", "commission", "office", "fund",
    "charity", "cancer", "diabetes", "endocrinology", "cardiology", "pediatrics", "children",
    "veterans", "memorial", "general", "royal", "steno", "mayo", "langone", "baylor",
    "hoffmann", "roche", "novartis", "pfizer", "merck", "sanofi", "lilly", "astrazeneca",
    "glaxosmithkline", "gsk", "boehringer", "ingelheim", "janssen", "takeda", "amgen",
    "abbvie", "gilead", "biogen", "bayer", "novo", "nordisk", "eisai", "daiichi", "astellas",
    "otsuka", "chugai", "celgene", "regeneron", "moderna", "vertex", "servier", "ipsen",
    "ucb", "lundbeck", "ferring", "chiesi", "menarini", "grifols", "csl", "teva", "sandoz",
    "viatris", "organon", "zealand", "hanmi", "beigene", "innovent", "hengrui", "sinopharm",
    "fosun", "cspc", "hansoh", "junshi", "akeso", "remegen", "kelun", "qilu", "tianqing",
    "bio", "medic", "med", "care", "va", "kaiser", "cleveland", "hopkins", "stanford",
    "harvard", "oxford", "cambridge", "karolinska", "charite", "charité", "pasteur", "inserm",
)
INSTITUTION_EN_RE = re.compile(
    r"(?<![A-Za-z])(?:" + "|".join(re.escape(w) for w in INSTITUTION_TOKENS_EN) + r")(?![A-Za-z])|"
    r"(?:\bCo\.\s*,?\s*Ltd\b|\bA/S\b|\bS\.A\.?\b|\bB\.V\.?\b|\bN\.V\.?\b|Trials\b|Pharma\b)",
    re.IGNORECASE,
)
INSTITUTION_CN_WORDS = (
    "公司", "集团", "药业", "医药", "制药", "生物", "科技", "股份", "有限", "医院", "大学",
    "学院", "研究院", "研究所", "中心", "实验室", "协会", "学会", "基金会", "委员会",
    "管理局", "药审", "疾控", "卫生", "临床", "诊疗", "门诊", "诊所", "联盟",
)
PRE_MASKED_MARKERS = ("个人申办", "个人研究者", "姓名不显示", "已脱敏")


def parse_registry_date(raw: str | None) -> tuple[int, int, int | None] | None:
    """解析登记日期：YYYY-MM-DD -> (y, m, d)，YYYY-MM -> (y, m, None)，其他返回 None。"""
    if raw is None:
        return None
    m = DATE_RE.fullmatch(str(raw).strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), (int(m.group(3)) if m.group(3) else None)


def format_zh_date(raw: str | None) -> tuple[str, str]:
    """日期转中文与精度（月精度返回 YYYY 年 M 月，日精度返回 YYYY 年 M 月 D 日）。"""
    parsed = parse_registry_date(raw)
    if parsed is None:
        return str(raw or "未知"), "unknown"
    year, month, day = parsed
    if day is None:
        return f"{year} 年 {month} 月", "month"
    return f"{year} 年 {month} 月 {day} 日", "day"


def describe_date_change(
    field_label: str,
    old_val: str | None,
    new_val: str | None,
    old_type: str | None = None,
    new_type: str | None = None,
) -> dict:
    """生成严格遵守日期精度铁律的日期变更描述（任一端仅到月绝不算天数）。"""
    old_zh, old_prec = format_zh_date(old_val)
    new_zh, new_prec = format_zh_date(new_val)
    old_parsed, new_parsed = parse_registry_date(old_val), parse_registry_date(new_val)
    days_diff: int | None = None
    exact_day_shift = False
    if old_prec == "day" and new_prec == "day" and old_parsed and new_parsed:
        days_diff = (date(*new_parsed) - date(*old_parsed)).days
        exact_day_shift = True
        if days_diff > 0:
            suffix = f"（推迟 {days_diff} 天）"
        elif days_diff < 0:
            suffix = f"（提前 {abs(days_diff)} 天）"
        else:
            suffix = ""
    elif old_prec == "month" and new_prec == "day":
        suffix = "（旧版只精确到月）"
    elif old_prec == "day" and new_prec == "month":
        suffix = "（新版只精确到月）"
    elif old_prec == "month" and new_prec == "month":
        suffix = "（两版均只精确到月）"
    else:
        suffix = ""
    text = f"{field_label}从 {old_zh}改为 {new_zh}{suffix}"
    return {
        "field_label": field_label,
        "old_value": old_val,
        "new_value": new_val,
        "old_type": zh("value_type", old_type) if old_type in ("ESTIMATED", "ACTUAL") else None,
        "new_type": zh("value_type", new_type) if new_type in ("ESTIMATED", "ACTUAL") else None,
        "old_precision": old_prec,
        "new_precision": new_prec,
        "days_diff": days_diff,
        "exact_day_shift": exact_day_shift,
        "text": text,
    }


def is_institution_name(name: str) -> bool:
    """判断名称是否具有机构特征（药企、大学、医院、研究院、协会、官方机构等）。"""
    if not name:
        return False
    if any(word in name for word in INSTITUTION_CN_WORDS):
        return True
    return bool(INSTITUTION_EN_RE.search(name))


def sanitize_sponsor_name(name: str | None) -> str:
    """对试验申办方名称做个人姓名脱敏与联系方式清理，绝不露出自然人姓名。"""
    cleaned = strip_contacts(str(name or "")).strip()
    if not cleaned:
        return ""
    if any(marker in cleaned for marker in PRE_MASKED_MARKERS):
        return PERSONAL_SPONSOR_LABEL
    inst = is_institution_name(cleaned)
    if DEGREE_RE.search(cleaned) and not inst:
        return PERSONAL_SPONSOR_LABEL
    if inst:
        return cleaned
    if LATIN_PERSON_RE.fullmatch(cleaned) or CN_PERSON_RE.fullmatch(cleaned):
        return PERSONAL_SPONSOR_LABEL
    return cleaned


def sanitize_sponsor_list(sponsors: list[str] | None) -> list[str]:
    """逐条脱敏申办方列表并保序去重。"""
    out: list[str] = []
    for raw in sponsors or []:
        cleaned = sanitize_sponsor_name(raw)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def extract_explicit_actions(steps: list[dict] | None) -> list[str]:
    """从靶点边列表中提取明写的具体作用方式（严格忽略空值与泛型 TARGET）。"""
    out: list[str] = []
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        raw = step.get("action_type") or step.get("relation") or ""
        norm = " ".join(str(raw).strip().upper().split())
        if norm and norm not in GENERIC_ACTIONS and norm not in out:
            out.append(norm)
    return out


def action_zh(code: str) -> str:
    """作用方式英文代码转中文说明。"""
    return ACTION_ZH.get(code, code)


def compare_action_direction(
    own_steps: list[dict] | None,
    peer_steps: list[dict] | None,
) -> dict:
    """作用方向护栏：仅双方均明写具体作用方式且确有不同时才输出「作用方向不同」。"""
    own_actions = extract_explicit_actions(own_steps)
    peer_actions = extract_explicit_actions(peer_steps)
    differs = bool(own_actions and peer_actions and set(own_actions).isdisjoint(set(peer_actions)))
    note = None
    if differs:
        own_txt = "/".join(f"{a}（{action_zh(a)}）" for a in own_actions)
        peer_txt = "/".join(f"{a}（{action_zh(a)}）" for a in peer_actions)
        note = f"作用方向不同（标的为 {own_txt}，同行为 {peer_txt}）"
    return {
        "own_actions": own_actions,
        "peer_actions": peer_actions,
        "direction_differs": differs,
        "note": note,
    }


def format_skeleton_indications(
    diseases: list[str] | None,
    *,
    skeleton_name: str = DEFAULT_SKELETON_NAME,
    skeleton_date: str = DEFAULT_SKELETON_DATE,
    skeleton_license: str | None = None,
) -> dict:
    """格式化底图收录的适应症：明示来路「公开库收录」与授权声明，绝不写「已获批」。"""
    items = [
        {
            "name": str(d).strip(),
            "source_tier": SKELETON_SOURCE_TIER,
            "approved_status": "未核实（非获批声明）",
        }
        for d in diseases or []
        if str(d).strip()
    ]
    return {
        "source_name": format_skeleton_citation(skeleton_name, skeleton_date, skeleton_license),
        "source_tier": SKELETON_SOURCE_TIER,
        "note": "仅来自公开底图收录，仅供参考，不代表官方获批适应症。",
        "items": items,
    }


def _norm_drug_key(name: str | None) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(name or "").lower())


def format_skeleton_common_name(raw: str | None) -> str:
    """将全大写纯英文药名（如 AVEXITIDE）转为可读首字母大写（Avexitide）；代号/混合写法保持原样。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"[A-Z][A-Z\s-]{3,}", text):
        return " ".join(w.capitalize() if w.isalpha() and len(w) >= 3 else w for w in text.split())
    return text


def format_drug_title_label(original_name: str | None, skeleton_drugs: list[dict] | None) -> str:
    """通用药名标题格式：已认骨架且常用名与原件名不同时显出「常用名（原件名 xxx）」，否则用原件名。"""
    orig = str(original_name or "").strip()
    common_raw = next(
        (
            str(d.get("name") or "").strip()
            for d in (skeleton_drugs or [])
            if isinstance(d, dict) and d.get("name")
        ),
        "",
    )
    common = format_skeleton_common_name(common_raw)
    if common and orig and _norm_drug_key(common) != _norm_drug_key(orig):
        return f"{common}（原件名 {orig}）"
    return orig or common


def _side_val(side):
    return side.get("value") if isinstance(side, dict) and side.get("present") else None


def _typed_date_change(field: str, label: str, diff: dict, facts: dict, prev_facts: dict) -> dict | None:
    changes = diff.get("changes") or []
    entry = next((c for c in changes if c.get("field") == field and c.get("material")), None)
    if entry is None:
        return None
    old_val, new_val = _side_val(entry.get("old_value")), _side_val(entry.get("new_value"))
    if not old_val and not new_val:
        return None
    type_field = f"{field}_type"
    old_type = prev_facts.get(type_field) or facts.get(type_field)
    new_type = facts.get(type_field)
    described = describe_date_change(label, old_val, new_val, old_type, new_type)
    return {"field": field, "json_pointer": entry.get("json_pointer") or "", **described}


def _other_material_changes(diff: dict) -> list[dict]:
    """提取除日期与敏感联系人（locations/_unmapped）外的其他实质变更。"""
    skip = {"primary_completion_date", "completion_date", "locations", "_unmapped"}
    out = []
    for c in diff.get("changes") or []:
        field = c.get("field")
        if not c.get("material") or field in skip:
            continue
        old_val, new_val = _side_val(c.get("old_value")), _side_val(c.get("new_value"))
        pointer = c.get("json_pointer") or ""
        if field == "status" and old_val != new_val:
            text = f"试验状态由“{zh('status', old_val)}”改为“{zh('status', new_val)}”"
            out.append({"field": field, "json_pointer": pointer, "text": text})
        elif field == "phase" and old_val != new_val:
            text = f"试验分期由 {phase_zh(old_val)}改为 {phase_zh(new_val)}"
            out.append({"field": field, "json_pointer": pointer, "text": text})
        elif field == "has_results" and old_val is False and new_val is True:
            out.append({"field": field, "json_pointer": pointer, "text": "首次公布试验结果"})
    return out


def extract_trial_changes(
    trial_record: dict,
    prev_record: dict | None,
    diff: dict | None,
) -> list[dict]:
    """统一提取试验实质变更条目，供材料生成与事实句生成共享同一口径。"""
    diff = diff or {}
    facts = trial_record.get("facts") or {}
    prev_facts = (prev_record or {}).get("facts") or {}
    out: list[dict] = []
    for field, label in (("primary_completion_date", "主完成日期"), ("completion_date", "试验完成日期")):
        item = _typed_date_change(field, label, diff, facts, prev_facts)
        if item:
            out.append(item)
    out.extend(_other_material_changes(diff))
    return out


def _updated_day(record: dict | None) -> str:
    upd = (record or {}).get("source_updated_at")
    if isinstance(upd, dict):
        return str(upd.get("value") or "")[:10]
    return str(upd or "")[:10]


def _trial_sponsor_display(facts: dict, atlas_trial: dict | None) -> str:
    atlas_sp = ((atlas_trial or {}).get("sponsor") or {}).get("name")
    lead = facts.get("lead_sponsor")
    raw = atlas_sp or (lead.get("name") if isinstance(lead, dict) else "")
    return sanitize_sponsor_name(raw) or "未登记"


def _trial_drug_names(facts: dict, atlas_trial: dict | None) -> list[str]:
    names = [d["name"] for d in (atlas_trial or {}).get("test_drugs") or [] if d.get("name")]
    if names:
        return list(dict.fromkeys(names))
    items = facts.get("interventions") or []
    return list(dict.fromkeys(i["name"] for i in items if isinstance(i, dict) and i.get("name")))


def _trial_header_lines(
    nct: str,
    trial_record: dict,
    prev_record: dict | None,
    version_id: str,
    from_vid: str,
    atlas_trial: dict | None,
) -> tuple[str, list[str]]:
    facts = trial_record.get("facts") or {}
    upd_new = _updated_day(trial_record) or "未知"
    upd_old = _updated_day(prev_record) or "未知"
    phase_val = facts.get("phase") or (atlas_trial or {}).get("phase")
    status_val = facts.get("status") or (atlas_trial or {}).get("status")
    drug_list = "、".join(_trial_drug_names(facts, atlas_trial)) or "未登记"
    lines = [
        f"试验登记号：{nct}",
        f"试验标题：{strip_contacts(trial_record.get('title') or '')}",
        f"登记更新公布日：{upd_new}（上一版更新公布日：{upd_old}）",
        f"原件版本：本版 {version_id}；上一版 {from_vid or '无'}",
        f"试验分期：{phase_zh(phase_val)}；试验状态：{zh('status', status_val)}",
        f"主申办方：{_trial_sponsor_display(facts, atlas_trial)}",
        f"登记试验用药：{drug_list}",
    ]
    return upd_new, lines


def build_trial_diff_material(
    trial_record: dict,
    prev_record: dict | None,
    diff: dict | None,
    atlas_trial: dict | None = None,
    material_id: str = "m1",
) -> dict:
    """组装试验两版差异材料（无联系人/邮箱/电话、无英文内部码、月精度绝不写天数）。"""
    nct = trial_record.get("source_record_id") or (atlas_trial or {}).get("nct") or ""
    version_id = trial_record.get("version_id") or ""
    from_vid = (diff or {}).get("from_version_id") or (prev_record or {}).get("version_id") or ""
    upd_new, lines = _trial_header_lines(nct, trial_record, prev_record, version_id, from_vid, atlas_trial)
    for ch in extract_trial_changes(trial_record, prev_record, diff):
        lines.append(f"登记变更：试验 {nct} 在 {upd_new} 的登记更新中，{ch['text']}。")
    return {
        "id": material_id,
        "source_id": "clinicaltrials",
        "source_record_id": nct,
        "version_id": version_id,
        "from_version_id": from_vid,
        "url": trial_record.get("source_url") or f"https://clinicaltrials.gov/study/{nct}",
        "label": "试验两版登记差异（程序按固定版本比对）",
        "text": "\n".join(lines),
    }


def build_trial_fact_sentences(
    trial_record: dict,
    prev_record: dict | None,
    diff: dict | None,
    atlas_trial: dict | None = None,
    material_id: str = "m1",
) -> list[dict]:
    """按「一句一个事实、紧贴材料单行」生成试验变更事实句，绑定 Fabric 版本号。"""
    nct = trial_record.get("source_record_id") or (atlas_trial or {}).get("nct") or ""
    version_id = trial_record.get("version_id") or ""
    from_vid = (diff or {}).get("from_version_id") or (prev_record or {}).get("version_id") or ""
    upd_new = _updated_day(trial_record) or "本次"
    facts: list[dict] = []
    for idx, ch in enumerate(extract_trial_changes(trial_record, prev_record, diff), 1):
        facts.append(
            {
                "id": f"f{idx}",
                "kind": "fact",
                "result_nature": NATURE_FACT,
                "text": f"试验 {nct} 在 {upd_new} 的登记更新中，{ch['text']}。",
                "cites": [material_id],
                "uses": [],
                "source_id": "clinicaltrials",
                "source_record_id": nct,
                "version_id": version_id,
                "from_version_id": from_vid,
                "locator": ch.get("json_pointer") or ch.get("field") or "",
            }
        )
    return facts


def build_regulatory_fact_sentences(
    reg_item: dict,
    material_id: str,
    start_index: int = 1,
) -> list[dict]:
    """为官方监管名单原件生成相邻字段短事实句，防 BioCheck 跨行拼接误伤。"""
    accept_no = str(reg_item.get("accept_no") or "").strip()
    drug_name = str(reg_item.get("drug_name") or "").strip()
    applicant = str(reg_item.get("applicant") or "").strip()
    stage = str(reg_item.get("stage") or "").strip()
    dates = reg_item.get("dates") or {}
    pub_date = str(dates.get("公示日期") or reg_item.get("source_date") or "").strip()
    list_zh = zh("reg_list", reg_item.get("list"))
    base = {
        "kind": "fact",
        "result_nature": NATURE_FACT,
        "cites": [material_id],
        "uses": [],
        "source_id": str(reg_item.get("source_id") or "cde_gs"),
        "source_record_id": str(reg_item.get("source_record_id") or reg_item.get("object_id") or ""),
        "version_id": str(reg_item.get("version_id") or ""),
    }
    out: list[dict] = []
    next_id = start_index
    if accept_no and drug_name and applicant:
        text = f"受理号 {accept_no} 对应的药品名称为 {drug_name}，注册申请人为 {applicant}。"
        out.append({**base, "id": f"f{next_id}", "text": text, "locator": "受理号/药品名称/注册申请人"})
        next_id += 1
    if pub_date and stage:
        subject = (
            f"{drug_name}（受理号 {accept_no}）"
            if (accept_no and drug_name)
            else (drug_name or accept_no)
        )
        text = f"{subject}在{list_zh}名单的公示日期为 {pub_date}，公示阶段为{stage}。"
        out.append({**base, "id": f"f{next_id}", "text": text, "locator": "公示日期/公示阶段"})
    return out


def _feed_ripple_hint(possibly_related: dict) -> str:
    status = possibly_related.get("status")
    total = int(possibly_related.get("total_count") or 0)
    with_trials = int(possibly_related.get("recognized_with_trials_count") or 0)
    genes = [t.get("gene") for t in possibly_related.get("own_targets") or [] if t.get("gene")]
    gene_txt = "/".join(genes)
    if status == "ok" and total > 0:
        return (
            f"可能相关（待核对）：同靶点 {gene_txt} 骨架线索 {total} 项"
            f"（其中本库已认试验同行 {with_trials} 项，仅作线索、非全球全量）"
        )
    if status == "incomplete_coverage" and total > 0:
        return (
            f"可能相关（待核对，覆盖不全）：同靶点 {gene_txt} 骨架线索 {total} 项"
            f"（其中本库已认试验同行 {with_trials} 项，仅作线索、非全球全量；尚有未接入来源）"
        )
    if status == "ok" and total == 0:
        return "可能相关（待核对）：同靶点未发现相关线索（0）。"
    if status == "unresolved_object":
        return "可能相关（待核对）：成分待核、靶点覆盖不全，暂不展开同靶点线索（不作零相关结论）。"
    if status == "ambiguous_candidates":
        return "可能相关（待核对）：药名命中多个候选对象，请先人工确认后再看同靶点线索。"
    label = STATUS_LABELS.get(status, status)
    return f"可能相关（待核对）：{label}，暂无法给出完整同靶点清单（不作零相关结论）。"


def _feed_badges(ripple_card: dict) -> list[str]:
    badges: list[str] = []
    for ch in ripple_card.get("trial_changes") or []:
        if ch.get("field") in ("primary_completion_date", "completion_date") and "试验日期变动" not in badges:
            badges.append("试验日期变动")
        elif ch.get("field") == "status" and "试验状态变动" not in badges:
            badges.append("试验状态变动")
        elif ch.get("field") == "has_results" and "结果公布" not in badges:
            badges.append("结果公布")
    if ripple_card.get("regulatory_evidence"):
        badges.extend(["监管认定", "多源交叉"])
    badges.append("波及穿透")
    return badges


def _preview_lead_row(item: dict) -> dict:
    return {
        "peer": item.get("peer"),
        "gene": item.get("gene"),
        "result_nature": NATURE_LEAD,
        "recognized_trial_count": item.get("recognized_trial_count"),
        "recognized_max_phase_zh": item.get("recognized_max_phase_zh"),
        "action_direction_note": (item.get("action_direction") or {}).get("note"),
        "skeleton_edge_refs": item.get("skeleton_edge_refs"),
    }


def to_feed_item(ripple_card: dict) -> dict:
    """将链二穿透卡序列化为首页「今日动态流」标准条目（无黑盒分、事实与线索硬隔离）。"""
    pr = ripple_card.get("possibly_related") or {}
    facts = [f for f in ripple_card.get("facts") or [] if f.get("result_nature") == NATURE_FACT]
    leads = [item for item in pr.get("items") or [] if item.get("result_nature") == NATURE_LEAD]
    affected = list(ripple_card.get("affected_objects") or [])
    source_versions = [
        {
            "material_id": m.get("id"),
            "source_id": m.get("source_id"),
            "source_record_id": m.get("source_record_id"),
            "version_id": m.get("version_id") or "",
            "version_label": (m.get("version_id") or "")[:12] or "版本未知",
            "url": m.get("url"),
        }
        for m in ripple_card.get("materials") or []
    ]
    fact_rows = [
        {"id": f["id"], "text": f["text"], "version_id": f.get("version_id"), "result_nature": NATURE_FACT}
        for f in facts
    ]
    return {
        "card_kind": "chain2_ripple",
        "disclaimer": CARD_DISCLAIMER,
        "penetration_disclaimer": PENETRATION_DISCLAIMER,
        "day": ripple_card.get("day"),
        "event_date": ripple_card.get("event_date"),
        "title_zh": ripple_card.get("title_zh"),
        "badges": _feed_badges(ripple_card),
        "object_chips": list(ripple_card.get("object_chips") or []),
        "source_versions": source_versions,
        "ripple_hint": _feed_ripple_hint(pr),
        "facts": fact_rows,
        "affected_objects": affected,
        "affected_count": len(affected),
        "possibly_related_summary": {
            "result_nature": NATURE_LEAD,
            "function_id": pr.get("function_id"),
            "function_version": pr.get("function_version"),
            "status": pr.get("status"),
            "status_label": pr.get("status_label"),
            "total_count": pr.get("total_count"),
            "recognized_with_trials_count": pr.get("recognized_with_trials_count"),
            "can_claim_zero": bool(pr.get("can_claim_zero")),
            "missing_sources": list(pr.get("missing_sources") or []),
            "scope_statement": pr.get("scope_statement"),
            "trial_count_scope_note": TRIAL_COUNT_SCOPE_DISCLOSURE,
            "preview_leads": [_preview_lead_row(it) for it in leads[:5]],
        },
        "biocheck_summary": ripple_card.get("biocheck_summary"),
    }
