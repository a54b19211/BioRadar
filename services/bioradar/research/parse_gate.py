"""PDF 解析质量门（1 号线入口闸，对接 Fabric `GET /api/fabric/parse-gate`）。

设计约束：
  - 受 PDF 解析门管控的来源（不维护静态多源清单，遵守单源真值原则）：
    1) `PDF_TEXT_SOURCES`（`fda_crl`：openFDA 从 PDF 识别的正文）；
    2) 附件/PDF 版本（`role == "attachment"`、`record_id` 含 `#attachment=` 或 `.pdf`，
       或由 Fabric capabilities 声明支持 `attachment_text` 的来源）。
  - Fail-closed 原则：受 PDF 门管控的版本在状态未知、服务不可用、或状态不为「过门」时，
    一律按未过门拦截正文，严禁放行未过门正文或回退投影正文。
  - 非 PDF 源（如 `clinicaltrials`、`cde_gs`、`europe_pmc`、`fda_api_enforcement` 等）
    不受此门阻断，保持零额外请求与零行为影响。
  - 异常脱敏：捕获任何调用异常时仅记录错误类型（`type(exc).__name__`），绝不泄露凭据或连接串。
"""

from collections.abc import Sequence

HELD_STATE = "held_by_parse_gate"
PASSED_STATUS = "过门"

# 与 Fabric clean/parse_gate.py 对齐：正文由 PDF 识别而来的非附件受控源（仅此一源）
PDF_TEXT_SOURCES = frozenset({"fda_crl"})

HELD_NOTICE = "【PDF 解析未过质量门（暂缓）：正文已隔离，请回看原件】"
CRL_HELD_NOTE = "PDF 解析未过门，暂不抽取完整回应函正文原因，请回看原件"


def is_pdf_text_source(source_id: str | None) -> bool:
    """是否属于正文由 PDF 识别而来的非附件受控源（当前为 fda_crl）。"""
    return str(source_id or "") in PDF_TEXT_SOURCES


def _looks_like_pdf_record(record_id: str | None, file_ext: str | None = None) -> bool:
    ext = str(file_ext or "").lower()
    if ext == ".pdf":
        return True
    rid = str(record_id or "").lower()
    if "#attachment=" in rid:
        after = rid.split("#attachment=", 1)[1]
        return "." not in after or after.endswith(".pdf")
    return rid.endswith(".pdf")


def is_pdf_controlled_source(
    source_id: str | None,
    *,
    role: str | None = None,
    file_ext: str | None = None,
    record_id: str | None = None,
    attachment_source: bool = False,
) -> bool:
    """该版本所属来源/角色/记录是否需要经过 PDF 解析质量门校验。"""
    if is_pdf_text_source(source_id):
        return True
    if attachment_source:
        return True
    if role == "attachment":
        ext = str(file_ext or "").lower()
        return not ext or ext == ".pdf"
    return _looks_like_pdf_record(record_id, file_ext)


def strict_pdf_required(
    source_id: str | None,
    *,
    role: str | None = None,
    file_ext: str | None = None,
    record_id: str | None = None,
) -> bool:
    """该来源/角色是否必须具备明确的「过门」条目（缺条目时 fail-closed 拦截）。"""
    if is_pdf_text_source(source_id):
        return True
    if role == "attachment" and str(file_ext or "").lower() in ("", ".pdf"):
        return True
    return _looks_like_pdf_record(record_id, file_ext)


def is_entry_held(entry: dict | None) -> bool:
    """判断 /clean-text 或 /derived-text 单版本响应是否处于 PDF 解析门隔离态。"""
    if not isinstance(entry, dict):
        return False
    if entry.get("state") == HELD_STATE:
        return True
    quality = entry.get("quality")
    if isinstance(quality, dict) and quality.get("basis") == "parse_gate":
        return True
    gate = entry.get("parse_gate")
    return isinstance(gate, dict) and gate.get("status") != PASSED_STATUS


def is_gate_passed(gate: dict | None, *, strict_pdf_source: bool) -> bool:
    """按 /api/fabric/parse-gate 单版本结果判是否过门（受控 PDF 文本/附件源缺条目时 fail-closed）。"""
    if isinstance(gate, dict):
        return gate.get("status") == PASSED_STATUS
    return not strict_pdf_source


def original_path(version_id: str) -> str:
    """Fabric 原件只读回看相对路径。"""
    return f"/api/fabric/versions/{version_id}/original"


def version_has_passed_mark(version: dict | None) -> bool | None:
    """若版本字典本身已携带 parse_gate 判定标记则返回 True/False，否则返回 None。"""
    if not isinstance(version, dict):
        return None
    if version.get("parse_gate_held") is True:
        return False
    gate = version.get("parse_gate")
    if isinstance(gate, dict) and "status" in gate:
        return gate.get("status") == PASSED_STATUS
    return None


def check_version_passed(
    fabric,
    version_id: str,
    source_id: str | None = None,
    *,
    role: str | None = None,
    file_ext: str | None = None,
    record_id: str | None = None,
    attachment_source: bool = False,
) -> tuple[bool, dict | None]:
    """查询单个版本是否通过 PDF 解析门：(passed, gate_info)。受控源出错时 fail-closed 返回 False。"""
    if not is_pdf_controlled_source(
        source_id, role=role, file_ext=file_ext, record_id=record_id, attachment_source=attachment_source
    ):
        return True, None
    strict = strict_pdf_required(source_id, role=role, file_ext=file_ext, record_id=record_id)
    if not version_id:
        return False, {"status": "暂缓", "reason": "missing_version_id"}
    if fabric is None or not hasattr(fabric, "parse_gate"):
        return False, {"status": "暂缓", "reason": "parse_gate_unavailable"}
    try:
        resp = fabric.parse_gate([version_id])
    except Exception as exc:  # 异常脱敏：只记错误类型，绝不暴露凭据或连接串
        return False, {"status": "暂缓", "reason": f"parse_gate_error:{type(exc).__name__}"}
    versions = (resp or {}).get("versions")
    if not isinstance(versions, dict):
        return False, {"status": "暂缓", "reason": "parse_gate_invalid_response"}
    gate = versions.get(version_id)
    passed = is_gate_passed(gate, strict_pdf_source=strict)
    if not passed and gate is None:
        gate = {"status": "暂缓", "reason": "parse_gate_missing_entry"}
    return passed, gate


def check_versions_passed(
    fabric,
    version_ids: Sequence[str],
    source_id: str | None = None,
    *,
    role: str | None = None,
    file_ext: str | None = None,
    record_id: str | None = None,
    attachment_source: bool = False,
) -> dict[str, tuple[bool, dict | None]]:
    """批量校验多个版本的 PDF 解析门状态，自动复用 Fabric 切批（<=100）与缓存。"""
    ids = list(dict.fromkeys(v for v in version_ids if v))
    if not ids:
        return {}
    if not is_pdf_controlled_source(
        source_id, role=role, file_ext=file_ext, record_id=record_id, attachment_source=attachment_source
    ):
        return {vid: (True, None) for vid in ids}
    strict = strict_pdf_required(source_id, role=role, file_ext=file_ext, record_id=record_id)
    if fabric is None or not hasattr(fabric, "parse_gate"):
        reason = {"status": "暂缓", "reason": "parse_gate_unavailable"}
        return {vid: (False, reason) for vid in ids}
    try:
        resp = fabric.parse_gate(ids)
    except Exception as exc:
        reason = {"status": "暂缓", "reason": f"parse_gate_error:{type(exc).__name__}"}
        return {vid: (False, reason) for vid in ids}
    versions = (resp or {}).get("versions")
    if not isinstance(versions, dict):
        reason = {"status": "暂缓", "reason": "parse_gate_invalid_response"}
        return {vid: (False, reason) for vid in ids}
    out: dict[str, tuple[bool, dict | None]] = {}
    for vid in ids:
        gate = versions.get(vid)
        passed = is_gate_passed(gate, strict_pdf_source=strict)
        if not passed and gate is None:
            gate = {"status": "暂缓", "reason": "parse_gate_missing_entry"}
        out[vid] = (passed, gate)
    return out
