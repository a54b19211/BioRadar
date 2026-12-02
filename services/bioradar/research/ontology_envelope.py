"""《09-本体函数》标准只读函数公共包壳与时间口径守卫（1 号线规则层）。

阶段 1 严守规则：
  - 六固定入参：business_date、known_as_of、window、org_scope、verified_only（默认 True）、
    include_judgments（默认 False）；
  - 凡传入非空且不等于今日的历史 business_date 或 known_as_of，显式拒绝并返回
    「该历史口径尚未开放」，绝不悄悄返回今日结果；
  - 五固定输出 + 函数版本号：function_id、function_version、items、total_count、
    scope_statement、status（四态：ok / incomplete_coverage / unresolved_object /
    ambiguous_candidates；仅 ok 时的空清单才允许声明零），每行 items 显式标 result_nature。
"""

from datetime import UTC, date, datetime, timedelta, timezone

BEIJING = timezone(timedelta(hours=8))

STATUS_OK = "ok"
STATUS_INCOMPLETE_COVERAGE = "incomplete_coverage"
STATUS_UNRESOLVED_OBJECT = "unresolved_object"
STATUS_AMBIGUOUS_CANDIDATES = "ambiguous_candidates"
STATUS_HISTORY_CLOSED = "history_closed"

VALID_FOUR_STATES = (
    STATUS_OK,
    STATUS_INCOMPLETE_COVERAGE,
    STATUS_UNRESOLVED_OBJECT,
    STATUS_AMBIGUOUS_CANDIDATES,
)

STATUS_LABELS = {
    STATUS_OK: "正常",
    STATUS_INCOMPLETE_COVERAGE: "覆盖不全",
    STATUS_UNRESOLVED_OBJECT: "对象未认准",
    STATUS_AMBIGUOUS_CANDIDATES: "命中多个候选",
    STATUS_HISTORY_CLOSED: "历史口径尚未开放",
}

NATURE_FACT = "fact"
NATURE_LEAD = "lead"

HISTORY_CLOSED_MESSAGE = "该历史口径尚未开放"
DRUG_IDENTITY_DISCLOSURE = "认药依据为对上公开库编号、AI 抽检通过、待老师复看（当前 0）"
UNRESOLVED_DRUG_IDENTITY_DISCLOSURE = (
    "本库已认药口径为：对上公开库编号、AI 抽检通过、待老师复看（当前 0）；本例标的尚未过认药门"
)
TRIAL_COUNT_SCOPE_DISCLOSURE = "试验数与最高分期仅计本库已认上试验，非全球全量数"
SKELETON_SOURCE_TIER = "公开库收录"
DEFAULT_SKELETON_NAME = "OptimusKG 3.2"
DEFAULT_SKELETON_DATE = "2026-09-09"
DEFAULT_SKELETON_LICENSE_ZH = "CC BY-NC-SA 非商用"
CARD_DISCLAIMER = "初步观点，结论由研究员下"


def format_skeleton_citation(
    name: str = DEFAULT_SKELETON_NAME,
    skel_date: str = DEFAULT_SKELETON_DATE,
    license_raw: str | None = None,
) -> str:
    """格式化底图出处含版本日期与授权声明，如 OptimusKG 3.2（2026-09-09，CC BY-NC-SA 非商用）。"""
    lic = str(license_raw or "").strip()
    if not lic or "CC BY-NC-SA" in lic.upper():
        lic_label = DEFAULT_SKELETON_LICENSE_ZH
    else:
        lic_label = lic
    return f"{name or DEFAULT_SKELETON_NAME}（{skel_date or DEFAULT_SKELETON_DATE}，{lic_label}）"
PENETRATION_DISCLAIMER = (
    "试验变更（推迟/终止/调整）不等于机制失败，不推导至同靶点其他药物；"
    "同靶点/同成分/同厂对象仅作「可能相关、值得接着看」线索，不计入受影响对象数；"
    "在审申请延期须有指向该申请的独立证据。"
)


def today_beijing(now: datetime | None = None) -> date:
    """当前北京时间日期。"""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(BEIJING).date()


def parse_iso_day(raw: str | date | None) -> date | None:
    """解析 YYYY-MM-DD 为 date；为空返回 None，非法格式抛 ValueError。"""
    if raw is None:
        return None
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    return date.fromisoformat(text[:10])


def validate_temporal_params(
    business_date: str | date | None = None,
    known_as_of: str | date | None = None,
    *,
    today: date | None = None,
) -> tuple[bool, str | None]:
    """校验阶段 1 双日期参数：非空且不等于今日一律显式拒绝，绝不静默返回今日答案。"""
    ref_day = today or today_beijing()
    for label, raw in (("business_date", business_date), ("known_as_of", known_as_of)):
        if raw is None or str(raw).strip() == "":
            continue
        try:
            parsed = parse_iso_day(raw)
        except ValueError:
            return (
                False,
                f"{HISTORY_CLOSED_MESSAGE}：参数 {label} 格式须为 YYYY-MM-DD，"
                f"且阶段 1 仅开放按今日（{ref_day.isoformat()}）查询。",
            )
        if parsed != ref_day:
            return (
                False,
                f"{HISTORY_CLOSED_MESSAGE}：收到 {label}={parsed.isoformat()}，"
                f"阶段 1 仅支持按今日（{ref_day.isoformat()}）归属与所知查询，暂不回退返回今日结果。",
            )
    return True, None


def normalize_params(
    *,
    business_date: str | date | None = None,
    known_as_of: str | date | None = None,
    window: str | None = None,
    org_scope: str = "entity",
    verified_only: bool = True,
    include_judgments: bool = False,
) -> dict:
    """规范化《09》六固定入参用于响应回显。"""
    return {
        "business_date": business_date.isoformat() if isinstance(business_date, date) else business_date,
        "known_as_of": known_as_of.isoformat() if isinstance(known_as_of, date) else known_as_of,
        "window": window,
        "org_scope": org_scope or "entity",
        "verified_only": bool(verified_only),
        "include_judgments": bool(include_judgments),
    }


def build_envelope(
    *,
    function_id: str,
    function_version: str,
    status: str,
    items: list[dict],
    total_count: int,
    scope_statement: str,
    params: dict,
    extra: dict | None = None,
) -> dict:
    """组装《09》标准只读函数统一输出包壳。"""
    out = {
        "function_id": function_id,
        "function_version": function_version,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "items": items,
        "total_count": total_count,
        "can_claim_zero": status == STATUS_OK and total_count == 0,
        "scope_statement": scope_statement,
        "params": params,
    }
    if extra:
        out.update(extra)
    return out
