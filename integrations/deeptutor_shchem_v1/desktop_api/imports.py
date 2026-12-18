"""Source-bound file import, batch resumption and visual confirmation."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from ..desktop_import_identity import serialized_import
from ..desktop_state import utc_now
from ..desktop_visual_import_adapters import StructuredVisualShardProviderAdapter
from ..desktop_visual_import_v2 import (
    DesktopImportBridgeError,
    DesktopImportCoordinatorV2,
    DesktopImportRequest,
    DesktopImportResult,
    DesktopSourceFile,
)
from ..json_codec import canonical_digest as _canonical_digest
from ..json_codec import strict_json_loads as _strict_json_loads
from ..reader_cancellation import check_read_cancelled
from ..word_handout_import import (
    ImportProgress,
    WordHandoutImporter,
    WordHandoutImportError,
    inspect_docx_native_summary,
)
from .contracts import (
    _SHA256,
    _VISUAL_IMPORT_DRAFT_PREFIX,
    _VISUAL_IMPORT_DRAFT_SCHEMA,
    IMPORT_STATES,
    DesktopFacadeError,
    DesktopNativeImportFile,
    DesktopVisualImportReceipt,
    DesktopVisualImportSourceSummary,
    DraftReceipt,
)

_VISUAL_FAILURE_UNKNOWN_CODE = "unknown"
_VISUAL_FAILURE_MAX_CODES = 8
_VISUAL_BATCH_ID = re.compile(r"^DESKTOPBATCH-[0-9a-f]{32}$")
_VISUAL_SOURCE_MANIFEST_FIELDS = (
    "source_file_id",
    "role",
    "order_index",
    "group_id",
    "filename",
    "mime_type",
    "size_bytes",
    "source_sha256",
    "content_addressed",
)
_VISUAL_FAILURE_GUIDANCE = {
    "provider_output_evidence_conflict": (
        "不同页组返回了相同标识但指向不同原页的证据，无法合并候选。",
        "核对原页后，在发送预览的处理进度中选择相关页组重做，再更新预览并确认；原记录保留。",
    ),
    "provider_output_answer_id_duplicate": (
        "不同页组返回了重复的答案标识，无法合并候选。",
        "核对答案页后，在发送预览的处理进度中选择相关页组重做，再更新预览并确认；原记录保留。",
    ),
    "visual_checkpoint_write_failed": (
        "本次图片分片未能安全保存，处理已停止；此前保存的分片保留。",
        "检查本机剩余空间和目录写入权限，再重新预览；未保存分片重新调用时可能再次计费。",
    ),
    "visual_checkpoint_invalid": (
        "已保存的图片分片无法核验，本次没有继续使用该记录。",
        "重新预览，在处理进度中选择无法核验的页组重做；若预览仍无法打开，请检查本地记录。",
    ),
    "visual_checkpoint_selection_invalid": (
        "重做范围已变化或不完整，本次未重新发送。",
        "重新预览，在处理进度中选择页组并更新发送预览，再确认。",
    ),
    "visual_checkpoint_stale": (
        "图片分片进度与确认时不一致，本次处理已停止。",
        "重新打开批次并预览当前发送范围，再明确确认。",
    ),
    "visual_checkpoint_scope_changed": (
        "页面、模型或分片范围与已确认内容不一致。",
        "重新预览页面和模型配置；当前范围不能沿用旧确认。",
    ),
    "provider_rejected": (
        "服务端未接受本次视觉请求；当前信息不足以判断是密钥、模型能力还是权限原因。",
        "核对服务商提供的接口地址、接口格式和模型名称，确认后再手动重试。",
    ),
    "visual_provider_failed": (
        "视觉服务没有返回可用结果，本次未生成候选。",
        "核对服务状态和请求配置后再手动重试。",
    ),
    "invalid_credentials": (
        "服务端返回凭据未被接受（401）；这只说明本次请求未通过服务端校验。",
        "核对设置中的已保存 Key 与账号授权，必要时重新保存后再手动重试。",
    ),
    "permission_denied": (
        "服务端拒绝访问（403）；这只说明当前请求被服务端拒绝。",
        "检查账号和模型访问权限；如仍被拒绝，请联系服务商确认授权。",
    ),
    "rate_limited": (
        "服务端暂时限流（429），本次未生成候选。",
        "等待一段时间并确认额度后再手动重试，不要连续点击重试。",
    ),
    "timeout": (
        "请求超过等待时限，未得到可验证的完整结果；无法确认服务端是否已处理。",
        "先检查网络和服务状态，稍后手动重试；重试可能再次计费。",
    ),
    "provider_unavailable": (
        "服务端暂时不可用，本次未生成候选。",
        "稍后手动重试，不要连续重复发送。",
    ),
    "visual_request_too_large": (
        "本批图片请求超过本机或服务接口的大小上限。",
        "减少单批页面数量或图片尺寸后再手动重试。",
    ),
    "image_size_invalid": (
        "有页面图片未通过大小或格式校验，本次未生成候选。",
        "检查原文件和本机渲染结果后，重新预览并手动重试。",
    ),
    "image_data_invalid": (
        "页面图片数据未通过本机校验，本次未生成候选。",
        "重新打开批次并核对页面；不要把这次结果当作候选。",
    ),
    "page_count_unsupported": (
        "本次视觉请求的页面数量不在受支持范围内。",
        "减少单批页面数量后重新预览并手动重试。",
    ),
    "provider_response_too_large": (
        "服务端返回内容超过本机安全上限，本次未生成候选。",
        "减少单批页面或确认服务端严格结构化输出后再手动重试。",
    ),
    "provider_response_invalid": (
        "服务端响应格式无法核对，本次未生成候选。",
        "核对接口格式和服务状态后再手动重试。",
    ),
    "provider_response_incomplete": (
        "服务端没有返回完整的识别结果格式，本次未生成候选。",
        "减少单批页面或确认模型的 JSON 输出设置后再手动重试。",
    ),
    "max_output_tokens": (
        "模型输出达到上限，识别结果格式不完整，本次未生成候选。",
        "减少单批页面或提高服务端允许的输出上限后再手动重试。",
    ),
    "input_budget_exceeded": (
        "本次请求的本机输入估算超过用户设置；没有发送该超限请求，也没有截断文字或图片。",
        "请在模型设置增大输入预算或分批；若此前提取已调用，可能已计费。这不是 DNS 或网络错误，不会自动重试。",
    ),
    "max_input_tokens_invalid": (
        "模型输入上限设置无效，本次未完成导入。",
        "请在模型设置输入 1 至 1000000 的正整数，或留空采用默认；这不是 DNS 或网络错误。",
    ),
    "max_output_tokens_invalid": (
        "模型输出上限设置无效，本次未完成导入。",
        "请在模型设置输入 1 至 1000000 的正整数，或留空采用默认；这不是 DNS 或网络错误。",
    ),
    "user_input_budget_invalid": (
        "模型输入上限设置无效，本次未完成导入。",
        "请在模型设置输入 1 至 1000000 的正整数，或留空采用默认；这不是 DNS 或网络错误。",
    ),
    "user_output_budget_invalid": (
        "模型输出上限设置无效，本次未完成导入。",
        "请在模型设置输入 1 至 1000000 的正整数，或留空采用默认；这不是 DNS 或网络错误。",
    ),
    "provider_response_refused": (
        "服务端拒绝返回可核对的识别结果，本次未生成候选。",
        "核对模型和接口的结果格式设置后再手动重试。",
    ),
    "provider_response_empty": (
        "服务端完成响应但没有可读取的识别结果，本次未生成候选。",
        "核对模型是否返回 JSON 结果后再手动重试。",
    ),
    "provider_output_invalid": (
        "服务端返回的识别结果无法解析，本次未生成候选。",
        "确认模型服务支持约定的 JSON 结果格式后再手动重试。",
    ),
    "provider_output_schema_invalid": (
        "服务端返回内容不符合视觉识别结果格式，本次未生成候选。",
        "核对模型和接口是否支持约定的 JSON 结果格式后再手动重试。",
    ),
    "provider_output_contract_invalid": (
        "服务端返回内容与页面观察要求不一致，本次未生成候选。",
        "核对接口是否按页面可见内容返回结果后再手动重试。",
    ),
    "provider_output_evidence_invalid": (
        "模型返回的页码或裁剪坐标与原图不一致，结果未通过校验，没有入库。",
        "先核对原图与页面边界；需要修正识别定位后再处理，不要连续重试。",
    ),
    "provider_output_role_invalid": (
        "模型把题目、答案或讲义的内容角色混在了一起，本次没有入库。",
        "核对文件分类并修正识别规则后重新预览；不会把答案内容当成题目。",
    ),
    "candidate_parent_chain_invalid": (
        "本地整理时发现主题、小题或作答单元的顺序或关联不一致，本次没有入库。",
        "保留原文件与已返回结果，核对所选主题范围及整理规则；这不是网络错误，不要连续重试。",
    ),
    "visual_candidate_invalid": (
        "视觉识别结果未通过本机格式校验，本次未生成候选。",
        "保留原文件并核对模型返回格式后再手动重试。",
    ),
    "visual_candidate_schema_invalid": (
        "视觉识别结果不符合本机格式要求，本次未生成候选。",
        "核对模型返回的 JSON 结果格式后再手动重试。",
    ),
    "visual_crop_review_failed": (
        "裁片复核未通过，识别结果未作为完成候选入库。",
        "这不是 DNS 或网络错误的自动重试流程；请回到原页核对并调整输入后再处理，不会自动重试。",
    ),
    "visual_crop_review_invalid": (
        "裁片复核未完成，复核结果无法校验，识别结果未作为完成候选入库。",
        "这不是 DNS 或网络错误的自动重试流程；请回到原页核对并调整输入后再处理，不会自动重试。",
    ),
    "visual_crop_review_limit": (
        "裁片复核未完成，达到本次复核处理上限，识别结果未作为完成候选入库。",
        "这不是 DNS 或网络错误的自动重试流程；请回到原页缩小输入范围后再处理，不会自动重试。",
    ),
    "visual_crop_review_cancelled": (
        "裁片复核未完成，本次复核已取消，识别结果未作为完成候选入库。",
        "这不是 DNS 或网络错误的自动重试流程；请回到原页核对并调整输入后再处理，不会自动重试。",
    ),
    "visual_crop_review_blank_crop": (
        "裁片复核未通过，发现空白裁片，识别结果未作为完成候选入库。",
        "这不是 DNS 或网络错误的自动重试流程；请回到原页调整输入与题目范围后再处理，不会自动重试。",
    ),
    "visual_crop_review_schema_unsupported": (
        "裁片复核未完成，当前模型接口不支持所需复核结果格式，识别结果未作为完成候选入库。",
        "这不是 DNS 或网络错误的自动重试流程；请核对模型结构化输出能力，回到原页调整输入后再处理，不会自动重试。",
    ),
    "page_renderer_required": (
        "文档页面没有可用的本机渲染器，本次未生成候选。",
        "检查本机页面渲染组件后重新预览。",
    ),
    "page_render_failed": (
        "本机未能把资料渲染为可核对页面，本次未生成候选。",
        "检查原文件和本机渲染组件后重新预览。",
    ),
    "page_render_empty": (
        "本机渲染没有产生可核对页面，本次未生成候选。",
        "检查原文件内容后重新预览。",
    ),
    "batch_page_limit_exceeded": (
        "本批渲染页面数量超过安全上限。",
        "减少单批文件或页面数量后重新预览。",
    ),
    "provider_endpoint_invalid": (
        "视觉服务接口地址或接口类型无法核对。",
        "检查服务商给出的接口地址与接口类型后再手动重试。",
    ),
    "visual_provider_output_invalid": (
        "服务端返回的识别结果格式无法核对，本次未生成候选。",
        "核对模型是否返回约定的 JSON 结果后再手动重试。",
    ),
    "visual_schema_unsupported": (
        "当前接口不能无损表达视觉识别所需的结果格式，本次未生成候选。",
        "检查模型接口是否支持约定的 JSON 结果格式后再手动重试。",
    ),
    "visual_provider_invalid": (
        "视觉服务配置没有提供可用的识别入口，本次未生成候选。",
        "检查视觉模型配置后再手动重试。",
    ),
    "visual_request_invalid": (
        "发送给视觉服务的页面请求格式无法核对，本次未生成候选。",
        "重新预览页面并检查视觉模型配置后再手动重试。",
    ),
    "page_mime_invalid": (
        "页面图片格式无法核对，本次未生成候选。",
        "重新预览页面并检查图片格式后再手动重试。",
    ),
    "page_pixels_invalid": (
        "页面图片无法读取，本次未生成候选。",
        "检查原文件并重新预览页面后再手动重试。",
    ),
    "page_dimensions_invalid": (
        "页面图片尺寸超出安全范围，本次未生成候选。",
        "减少图片尺寸后重新预览并手动重试。",
    ),
    "rendered_page_invalid": (
        "本机渲染页面无法核对，本次未生成候选。",
        "检查本机渲染组件后重新预览。",
    ),
    "rendered_page_dimensions_mismatch": (
        "本机渲染页面尺寸与图片内容不一致，本次未生成候选。",
        "检查本机渲染组件后重新预览。",
    ),
    "pixel_archive_required": (
        "视觉页面没有可用的本机归档，本次未生成候选。",
        "检查本机个人归档设置后重新预览。",
    ),
    _VISUAL_FAILURE_UNKNOWN_CODE: (
        "具体失败原因无法安全确认；未显示服务端返回正文。",
        "保留原文件，检查模型设置和网络后再手动重试；不要连续重复发送。",
    ),
}


def _normalize_visual_failure_codes(
    value: Any, *, failed: bool = False
) -> tuple[str, ...] | None:
    """Normalize persisted failure labels without accepting provider text."""

    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        return None
    result: list[str] = []
    for item in value[:_VISUAL_FAILURE_MAX_CODES]:
        code = item if isinstance(item, str) else _VISUAL_FAILURE_UNKNOWN_CODE
        if code not in _VISUAL_FAILURE_GUIDANCE:
            code = _VISUAL_FAILURE_UNKNOWN_CODE
        if code not in result:
            result.append(code)
    if failed and not result:
        result.append(_VISUAL_FAILURE_UNKNOWN_CODE)
    return tuple(result)


def _visual_failure_codes_from_blockers(
    blockers: Any, *, failed: bool
) -> tuple[str, ...]:
    """Project bounded blocker codes into a stable teacher-facing allowlist."""

    if not failed:
        return ()
    result: list[str] = []
    if isinstance(blockers, (list, tuple)):
        for blocker in blockers[:64]:
            candidates: list[Any] = []
            if isinstance(blocker, Mapping):
                candidates.extend((blocker.get("code"), blocker.get("cause_code")))
            else:
                candidates.append(None)
            recognized = False
            for candidate in candidates:
                if not isinstance(candidate, str) or not candidate:
                    continue
                if candidate in _VISUAL_FAILURE_GUIDANCE:
                    recognized = True
                    if candidate not in result:
                        result.append(candidate)
            if not recognized and _VISUAL_FAILURE_UNKNOWN_CODE not in result:
                result.append(_VISUAL_FAILURE_UNKNOWN_CODE)
            if len(result) >= _VISUAL_FAILURE_MAX_CODES:
                break
    if not result:
        result.append(_VISUAL_FAILURE_UNKNOWN_CODE)
    return tuple(result[:_VISUAL_FAILURE_MAX_CODES])


def _visual_source_projection(
    value: Any,
) -> tuple[dict[str, Any], ...] | None:
    """Return only validated source fields used for manifest closure matching."""

    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 100:
        return None
    allowed_mimes = {
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
    projected: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            return None
        if any(field_name not in item for field_name in _VISUAL_SOURCE_MANIFEST_FIELDS):
            return None
        source_file_id = item["source_file_id"]
        role = item["role"]
        group_id = item["group_id"]
        filename = item["filename"]
        mime_type = item["mime_type"]
        order_index = item["order_index"]
        size_bytes = item["size_bytes"]
        source_sha256 = item["source_sha256"]
        if any(
            not isinstance(text, str) or not text.strip()
            for text in (source_file_id, group_id, filename, mime_type)
        ):
            return None
        if role not in {"question", "answer", "handout"}:
            return None
        if mime_type not in allowed_mimes:
            return None
        if type(order_index) is not int or order_index < 1:
            return None
        if type(size_bytes) is not int or not 1 <= size_bytes <= 256 * 1024 * 1024:
            return None
        if not isinstance(source_sha256, str) or _SHA256.fullmatch(source_sha256) is None:
            return None
        if item["content_addressed"] is not True:
            return None
        projected.append(
            {
                field_name: item[field_name]
                for field_name in _VISUAL_SOURCE_MANIFEST_FIELDS
            }
        )
    return tuple(projected)


class ImportOperations:
    """Source-bound file import, batch resumption and visual confirmation."""

    @staticmethod
    def _docx_native_summary(path: Path) -> dict[str, Any]:
        try:
            return inspect_docx_native_summary(path)
        except WordHandoutImportError as exc:
            raise DesktopFacadeError("docx_invalid", exc.message_zh) from exc

    @staticmethod
    def _file_descriptors(paths: list[str | Path]) -> list[dict[str, Any]]:
        allowed = {".jpg", ".jpeg", ".png", ".heic", ".pdf", ".docx", ".pptx"}
        result: list[dict[str, Any]] = []
        for raw_path in paths:
            path = Path(raw_path).resolve()
            if not path.is_file() or path.suffix.casefold() not in allowed:
                raise DesktopFacadeError("source_file_invalid", "所选资料文件不可用。")
            digest = hashlib.sha256()
            try:
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
            except OSError as exc:
                raise DesktopFacadeError(
                    "source_file_unreadable", "所选资料文件无法读取。"
                ) from exc
            descriptor = {
                "path": str(path),
                "name": path.name,
                "bytes": path.stat().st_size,
                "sha256": digest.hexdigest(),
                "import_state": "visual_only_required",
            }
            if path.suffix.casefold() == ".docx":
                descriptor.update(ImportOperations._docx_native_summary(path))
            result.append(descriptor)
        if not result:
            raise DesktopFacadeError(
                "source_file_required", "请先选择至少一个资料文件。"
            )
        return result

    @staticmethod
    def _batch_import_state(descriptors: list[dict[str, Any]]) -> str:
        states = {descriptor.get("import_state") for descriptor in descriptors}
        if states == {"native_text_complete"}:
            return "native_text_complete"
        if states == {"visual_only_required"}:
            return "visual_only_required"
        return "hybrid_visual_required"

    def create_import_draft(
        self, *, files: list[str | Path], source_type: str
    ) -> DraftReceipt:
        descriptors = self._file_descriptors(files)
        saved_at = utc_now()
        draft_id = "import-" + uuid.uuid4().hex
        import_state = self._batch_import_state(descriptors)
        visual_ready = (
            self.has_visual_profile()
            if import_state != "native_text_complete"
            else False
        )
        payload = {
            "kind": "material_import",
            "source_type": source_type.strip() or "未分类资料",
            "files": descriptors,
            "status": import_state,
            "visual_profile_ready": visual_ready,
            "created_at": saved_at,
        }
        self._state.save_draft(draft_id, payload)
        if import_state == "native_text_complete":
            message = "已读取 DOCX 原生可编辑文字；请核对题号、答案关联与页面渲染。"
        elif import_state == "hybrid_visual_required":
            message = (
                "已读取可编辑文字；图片、公式或版面关系仍需视觉补全。"
                if visual_ready
                else "已读取可编辑文字；请配置视觉模型后补全图片、公式或版面关系。"
            )
        else:
            message = (
                "资料仅包含视觉页面；确认原始页面后可创建视觉候选。"
                if visual_ready
                else "资料仅包含视觉页面；请先在设置中配置具备视觉能力的模型。"
            )
        return DraftReceipt(
            draft_id=draft_id,
            kind="material_import",
            saved_at=saved_at,
            state=import_state,
            message_zh=message,
        )

    @property
    def _visual_import_root(self) -> Path:
        return self.paths.state_root / "visual-import-v2"

    @staticmethod
    def _visual_import_draft_id(batch_id: str) -> str:
        return _VISUAL_IMPORT_DRAFT_PREFIX + batch_id

    @staticmethod
    def _visual_import_status(visual_status: str) -> str:
        if visual_status in {"completed", "not_required"}:
            return "candidate_ready_for_review"
        if visual_status == "failed":
            return "failed"
        return "pending"

    @staticmethod
    def _visual_import_message(
        status: str,
        visual_status: str,
        failure_codes: Sequence[str] = (),
    ) -> str:
        if status == "candidate_ready_for_review" and visual_status == "not_required":
            return (
                "原生可编辑文字候选已保存到个人库存，等待教师复核；无需调用视觉模型。"
            )
        if status == "candidate_ready_for_review":
            return "视觉候选已生成，仍需教师逐页复核后才能进入后续整理。"
        if status == "failed":
            codes = _normalize_visual_failure_codes(failure_codes, failed=True)
            safe_codes = codes or (_VISUAL_FAILURE_UNKNOWN_CODE,)
            reasons = "；".join(
                _VISUAL_FAILURE_GUIDANCE[code][0] for code in safe_codes
            )
            next_steps = "；".join(
                _VISUAL_FAILURE_GUIDANCE[code][1] for code in safe_codes
            )
            return (
                "视觉候选生成未完成；原文件仍在个人归档中，当前没有可见候选。\n"
                f"原因：{reasons}\n下一步：{next_steps}"
            )
        return "原文件与原生文字候选已保存；配置视觉模型并明确确认后可继续。"

    @staticmethod
    def _visual_import_receipt_from_result(
        result: DesktopImportResult,
    ) -> DesktopVisualImportReceipt:
        states = {
            str(row.get("source_file_id")): str(row.get("import_state"))
            for row in result.plan.source_import_states
            if isinstance(row, Mapping)
        }
        sources = tuple(
            DesktopVisualImportSourceSummary(
                role=str(source.get("role")),
                order_index=int(source.get("order_index")),
                filename=str(source.get("filename")),
                import_state=states.get(
                    str(source.get("source_file_id")), "visual_only_required"
                ),
            )
            for source in result.plan.sources
        )
        status = ImportOperations._visual_import_status(result.visual_status)
        failure_codes = _visual_failure_codes_from_blockers(
            result.blockers, failed=result.visual_status == "failed"
        )
        receipt = DesktopVisualImportReceipt(
            batch_id=result.batch_id,
            source_type=result.source_type,
            status=status,
            visual_status=result.visual_status,
            source_count=len(sources),
            native_quick_count=result.plan.native_quick_count,
            visual_queue_count=result.plan.visual_queue_count,
            sources=sources,
            message_zh=ImportOperations._visual_import_message(
                status, result.visual_status, failure_codes
            ),
            failure_codes=failure_codes,
        )
        manifest = result.as_dict()
        manifest["manifest_path"] = None
        return ImportOperations._with_native_import_results(
            receipt, result.native_import_receipt, _canonical_digest(manifest)
        )

    @staticmethod
    def _with_native_import_results(
        receipt: DesktopVisualImportReceipt,
        native: Mapping[str, Any] | None,
        revision: str,
    ) -> DesktopVisualImportReceipt:
        from ..desktop_import_recovery import native_failure_count, native_rows

        failed = native_failure_count(native)
        rows = native_rows(native)
        completed = native.get("documents_completed", 0) if native else 0
        if type(completed) is not int or completed < 0:
            raise DesktopImportBridgeError("native_import_receipt_invalid", "文字导入结果无法核验。", 409)
        files = tuple(DesktopNativeImportFile(
            source_id=row["source_file_id"], filename=row["filename"],
            status=row["status"], attempt_count=row["attempt_count"],
            error_code=str(row.get("error_code") or ""),
            attempt_count_known=row.get("attempt_count_known", True),
        ) for row in rows)
        status = "failed" if failed else ImportOperations._visual_import_status(receipt.visual_status)
        message = ImportOperations._visual_import_message(
            ImportOperations._visual_import_status(receipt.visual_status),
            receipt.visual_status, receipt.failure_codes,
        )
        if failed:
            message = f"Word读取成功 {completed} 份，失败 {failed} 份。请在批次详情中选择失败文件重试；成功文件保留。"
            if receipt.visual_queue_count:
                message += " 图片识别进度另行保留。"
        return replace(receipt, status=status, message_zh=message,
                       native_failed_count=failed, native_completed_count=completed,
                       native_files=files, native_revision=revision)

    @staticmethod
    def _visual_import_receipt_from_saved(
        value: Mapping[str, Any],
        *,
        fallback_failure_codes: Sequence[str] | None = None,
    ) -> DesktopVisualImportReceipt:
        receipt = value.get("receipt")
        if not isinstance(receipt, Mapping):
            raise DesktopFacadeError(
                "visual_import_state_invalid", "已保存的视觉导入批次无法读取。"
            )
        raw_sources = receipt.get("sources")
        if not isinstance(raw_sources, list):
            raise DesktopFacadeError(
                "visual_import_state_invalid", "已保存的视觉导入批次无法读取。"
            )
        try:
            status = str(receipt["status"])
            visual_status = str(receipt["visual_status"])
            failed = visual_status == "failed"
            if failed:
                failure_codes = _normalize_visual_failure_codes(
                    receipt.get("failure_codes"), failed=True
                )
                if failure_codes is None or failure_codes == (_VISUAL_FAILURE_UNKNOWN_CODE,):
                    failure_codes = _normalize_visual_failure_codes(
                        fallback_failure_codes, failed=True
                    )
                if failure_codes is None:
                    failure_codes = (_VISUAL_FAILURE_UNKNOWN_CODE,)
            else:
                failure_codes = ()
            message_zh = str(receipt["message_zh"])
            if status == "failed" and visual_status == "failed":
                message_zh = ImportOperations._visual_import_message(
                    status, visual_status, failure_codes
                )
            sources = tuple(
                DesktopVisualImportSourceSummary(
                    role=str(item["role"]),
                    order_index=int(item["order_index"]),
                    filename=str(item["filename"]),
                    import_state=str(item["import_state"]),
                )
                for item in raw_sources
                if isinstance(item, Mapping)
            )
            result = DesktopVisualImportReceipt(
                batch_id=str(receipt["batch_id"]),
                source_type=str(receipt["source_type"]),
                status=status,
                visual_status=visual_status,
                source_count=int(receipt["source_count"]),
                native_quick_count=int(receipt["native_quick_count"]),
                visual_queue_count=int(receipt["visual_queue_count"]),
                sources=sources,
                message_zh=message_zh,
                candidate_only=receipt.get("candidate_only") is True,
                central_question_bank_write=(
                    receipt.get("central_question_bank_write") is True
                ),
                failure_codes=failure_codes,
                native_failed_count=int(receipt.get("native_failed_count", 0)),
                native_completed_count=int(receipt.get("native_completed_count", 0)),
                native_files=tuple(DesktopNativeImportFile(**row) for row in receipt.get("native_files", [])),
                native_revision=str(receipt.get("native_revision", "")),
                created_at=str(value.get("created_at", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DesktopFacadeError(
                "visual_import_state_invalid", "已保存的视觉导入批次无法读取。"
            ) from exc
        if (
            result.status not in {"pending", "failed", "candidate_ready_for_review"}
            or result.visual_status
            not in {
                "not_required",
                "awaiting_visual_provider",
                "awaiting_teacher_confirmation",
                "completed",
                "failed",
            }
            or result.candidate_only is not True
            or result.central_question_bank_write is not False
            or result.source_count != len(result.sources)
            or any(
                item.role not in {"question", "answer", "handout"}
                or item.import_state not in IMPORT_STATES
                for item in result.sources
            )
        ):
            raise DesktopFacadeError(
                "visual_import_state_invalid", "已保存的视觉导入批次无法读取。"
            )
        return result

    def _saved_visual_import_batch(self, batch_id: str) -> dict[str, Any]:
        if not isinstance(batch_id, str) or not batch_id:
            raise DesktopFacadeError(
                "visual_import_batch_invalid", "视觉导入批次标识不正确。"
            )
        drafts = self._state.snapshot().get("drafts")
        value = (
            drafts.get(self._visual_import_draft_id(batch_id))
            if isinstance(drafts, Mapping)
            else None
        )
        if (
            not isinstance(value, Mapping)
            or value.get("schema_version") != _VISUAL_IMPORT_DRAFT_SCHEMA
            or value.get("kind") != "desktop_visual_import_v2"
            or value.get("batch_id") != batch_id
        ):
            raise DesktopFacadeError(
                "visual_import_batch_missing", "未找到可继续的视觉导入批次。"
            )
        return dict(value)

    def _import_batch_manifest(self, descriptor: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
        batch_id = descriptor.get("batch_id")
        sources = descriptor.get("sources")
        if (
            not isinstance(batch_id, str) or _VISUAL_BATCH_ID.fullmatch(batch_id) is None
            or _visual_source_projection(sources) is None
            or descriptor.get("source_closure_sha256") != _canonical_digest(sources)
        ):
            raise DesktopFacadeError("visual_import_state_invalid", "批次来源目录无法核验。")
        batches = self._visual_import_root / "batches"
        path = batches / f"{batch_id}.json"
        try:
            if batches.is_symlink() or path.is_symlink():
                raise ValueError("unsafe path")
            raw = self._read_manifest_bytes(path)
            value = _strict_json_loads(raw)
            if (
                not isinstance(value, dict) or value.get("batch_id") != batch_id
                or value.get("candidate_only") is not True or value.get("central_question_bank_write") is not False
                or not isinstance(value.get("plan"), Mapping)
                or _visual_source_projection(value["plan"].get("sources")) != _visual_source_projection(sources)
                or value.get("source_type") != descriptor.get("source_type")
            ):
                raise ValueError("source mismatch")
        except (OSError, UnicodeError, TypeError, ValueError) as exc:
            raise DesktopFacadeError("visual_import_state_invalid", "批次处理结果不完整或已变化，请重新核对。") from exc
        return value, hashlib.sha256(raw).hexdigest()

    def import_batch_details(self, batch_id: str) -> DesktopVisualImportReceipt:
        descriptor = self._saved_visual_import_batch(batch_id)
        manifest, revision = self._import_batch_manifest(descriptor)
        # The manifest is authoritative if the app closed after its atomic save
        # but before the lightweight desktop descriptor was refreshed.
        value = deepcopy(descriptor)
        visual_status = str(manifest.get("visual_status"))
        value["receipt"]["visual_status"] = visual_status
        value["receipt"]["status"] = self._visual_import_status(visual_status)
        value["receipt"]["failure_codes"] = list(_visual_failure_codes_from_blockers(
            manifest.get("blockers"), failed=visual_status == "failed"
        ))
        try:
            receipt = self._visual_import_receipt_from_saved(value)
            native = manifest.get("native_import_receipt")
            if isinstance(native, Mapping) and native.get("documents_failed") and "documents" not in native:
                describe = getattr(self._visual_import_native_importer, "describe_receipt", None)
                if callable(describe):
                    # Only legacy failed batches need source-backed recovery.
                    sources = self._restore_visual_import_sources(descriptor)
                    plan = DesktopImportCoordinatorV2().plan(DesktopImportRequest(
                        sources=sources, batch_id=batch_id, source_type=str(descriptor["source_type"]),
                    ))
                    native = describe(sources, plan.native_inspections, native)
            return self._with_native_import_results(receipt, native, revision)
        except DesktopImportBridgeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc

    def list_import_batches(self) -> tuple[DesktopVisualImportReceipt, ...]:
        values = [value for key, value in self._state.snapshot().get("drafts", {}).items()
                  if isinstance(key, str) and key.startswith(_VISUAL_IMPORT_DRAFT_PREFIX)
                  and isinstance(value, Mapping) and value.get("schema_version") == _VISUAL_IMPORT_DRAFT_SCHEMA]
        values.sort(key=lambda value: (str(value.get("created_at") or ""), str(value.get("batch_id") or "")))
        return tuple(self.import_batch_details(str(value.get("batch_id"))) for value in values)

    def retry_failed_word_import_files(
        self, batch_id: str, *, expected_revision: str, source_ids: Sequence[str]
    ) -> DesktopVisualImportReceipt:
        from ..desktop_import_recovery import import_batch_lock

        try:
            with import_batch_lock(self._visual_import_root, batch_id):
                descriptor = self._saved_visual_import_batch(batch_id)
                _manifest, current_revision = self._import_batch_manifest(descriptor)
                if current_revision != expected_revision:
                    raise DesktopFacadeError("native_retry_stale", "批次状态已变化，请刷新后重新选择。")
                sources = self._restore_visual_import_sources(descriptor)
                request = DesktopImportRequest(sources=sources, batch_id=batch_id, source_type=str(descriptor["source_type"]))
                result = self._visual_import_coordinator().retry_native(
                    request, expected_revision=expected_revision, source_ids=source_ids,
                )
                return self._save_visual_import_descriptor(
                    sources=sources, result=result, created_at=str(descriptor["created_at"]),
                )
        except DesktopImportBridgeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc

    def _visual_import_failure_codes_from_manifest(
        self, value: Mapping[str, Any]
    ) -> tuple[str, ...]:
        """Read old failure codes only from an exact, bounded source manifest."""

        if not isinstance(value, Mapping) or (
            value.get("status") != "failed"
            and value.get("visual_status") != "failed"
        ):
            return ()
        batch_id = value.get("batch_id")
        if not isinstance(batch_id, str) or _VISUAL_BATCH_ID.fullmatch(batch_id) is None:
            return ()
        raw_sources = value.get("sources")
        descriptor_sources = _visual_source_projection(raw_sources)
        if descriptor_sources is None:
            return ()
        try:
            closure_digest = _canonical_digest(raw_sources)
        except (TypeError, ValueError):
            return ()
        if value.get("source_closure_sha256") != closure_digest:
            return ()
        batches = self._visual_import_root / "batches"
        path = batches / f"{batch_id}.json"
        try:
            if (
                batches.is_symlink()
                or not batches.is_dir()
                or path.is_symlink()
                or not path.is_file()
            ):
                return ()
            raw = self._read_manifest_bytes(path, diagnostics=True)
            manifest = _strict_json_loads(raw)
        except (OSError, UnicodeDecodeError, TypeError, ValueError, json.JSONDecodeError):
            return ()
        if not isinstance(manifest, Mapping):
            return ()
        if (
            manifest.get("batch_id") != batch_id
            or manifest.get("visual_status") != "failed"
            or manifest.get("candidate_only") is not True
            or manifest.get("central_question_bank_write") is not False
            or manifest.get("visual_candidate") is not None
            or manifest.get("visual_candidate_sha256") is not None
        ):
            return ()
        plan = manifest.get("plan")
        if not isinstance(plan, Mapping):
            return ()
        if _visual_source_projection(plan.get("sources")) != descriptor_sources:
            return ()
        return _visual_failure_codes_from_blockers(
            manifest.get("blockers"), failed=True
        )

    @staticmethod
    def _visual_import_private_sources(
        sources: Sequence[DesktopSourceFile],
    ) -> list[dict[str, Any]]:
        extensions = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
            "application/pdf": ".pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        }
        result: list[dict[str, Any]] = []
        for source in sources:
            value = source.as_manifest()
            value["archive_relative_path"] = (
                f"sources/{source.source_sha256}{extensions[source.mime_type]}"
            )
            result.append(value)
        return result

    def _save_visual_import_descriptor(
        self,
        *,
        sources: Sequence[DesktopSourceFile],
        result: DesktopImportResult,
        created_at: str | None = None,
    ) -> DesktopVisualImportReceipt:
        receipt = self._visual_import_receipt_from_result(result)
        private_sources = self._visual_import_private_sources(sources)
        saved_at = utc_now()
        descriptor = {
            "schema_version": _VISUAL_IMPORT_DRAFT_SCHEMA,
            "kind": "desktop_visual_import_v2",
            "batch_id": result.batch_id,
            "source_type": result.source_type,
            "source_closure_sha256": _canonical_digest(private_sources),
            "sources": private_sources,
            "status": receipt.status,
            "visual_status": receipt.visual_status,
            "receipt": receipt.as_dict(),
            "created_at": created_at or saved_at,
            "updated_at": saved_at,
        }
        self._state.save_draft(
            self._visual_import_draft_id(result.batch_id), descriptor
        )
        return receipt

    def _build_visual_import_sources(
        self,
        *,
        question_files: Sequence[str | Path],
        answer_files: Sequence[str | Path],
        handout_files: Sequence[str | Path],
        group_id: str,
    ) -> tuple[DesktopSourceFile, ...]:
        sources: list[DesktopSourceFile] = []
        try:
            for role, paths in (
                ("question", question_files),
                ("answer", answer_files),
                ("handout", handout_files),
            ):
                sources.extend(
                    DesktopSourceFile.from_path(
                        path,
                        role=role,
                        order_index=index,
                        group_id=group_id,
                    )
                    for index, path in enumerate(paths, 1)
                )
        except DesktopImportBridgeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        return tuple(sources)

    def _visual_import_coordinator(
        self,
        *,
        visual_provider: Any | None = None,
        renderer: Any | None = None,
    ) -> DesktopImportCoordinatorV2:
        return DesktopImportCoordinatorV2(
            visual_provider=visual_provider,
            renderer=self._visual_import_renderer if renderer is None else renderer,
            native_importer=self._visual_import_native_importer,
            archive_root=self._visual_import_root,
        )

    def _import_preview_call(self, method, *args, **kwargs):
        from ..desktop_import_preview import ImportPreviewError, ImportPreviewService
        from ..desktop_preparation_sources import PreparationSourceError

        with self._import_preview_lock:
            if not hasattr(self, "_import_preview_service"):
                self._import_preview_service = ImportPreviewService(self)
        try:
            return getattr(self._import_preview_service, method)(*args, **kwargs)
        except (ImportPreviewError, PreparationSourceError) as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise DesktopFacadeError(
                "import_preview_unavailable", "资料预览暂不可用，请检查原文件并重新选择。"
            ) from exc

    def preview_import_files(
        self, *, question_files=(), answer_files=(), handout_files=(), source_type
    ):
        return self._import_preview_call(
            "preview", question_files=question_files, answer_files=answer_files,
            handout_files=handout_files, source_type=source_type,
        )

    def preview_import_source(self, preview_id, expected_revision, source_id):
        return self._import_preview_call("source", preview_id, expected_revision, source_id)

    def preview_import_asset(self, preview_id, expected_revision, source_id, asset_id):
        return self._import_preview_call(
            "asset", preview_id, expected_revision, source_id, asset_id
        )

    def discard_import_preview(self, preview_id):
        return self._import_preview_call("discard", preview_id)

    def commit_import_preview(
        self, preview_id, expected_revision, selected_source_ids, *,
        progress_callback=None, should_cancel=None,
    ):
        return self._import_preview_call(
            "commit", preview_id, expected_revision, selected_source_ids,
            progress_callback=progress_callback, should_cancel=should_cancel,
        )

    def teaching_pack_analysis_files(self) -> tuple[str, ...]:
        from ..desktop_import_preview import (
            ImportPreviewError,
            teaching_pack_analysis_files,
        )

        try:
            return teaching_pack_analysis_files(self.paths.shchem_root)
        except ImportPreviewError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc

    @serialized_import
    def save_visual_import_batch(
        self,
        *,
        question_files: Sequence[str | Path] = (),
        answer_files: Sequence[str | Path] = (),
        handout_files: Sequence[str | Path] = (),
        source_type: str,
        group_id: str = "default",
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        _expected_inputs: list[dict[str, Any]] | None = None,
        _identity_check: Callable[[], None] | None = None,
    ) -> DesktopVisualImportReceipt:
        """Archive and classify a batch without installing or calling a provider."""

        if _expected_inputs is not None and should_cancel is not None and should_cancel():
            raise DesktopFacadeError("cancelled", "导入已取消，未保存任何导入记录。")
        sources = self._build_visual_import_sources(
            question_files=question_files,
            answer_files=answer_files,
            handout_files=handout_files,
            group_id=group_id,
        )
        if _expected_inputs is not None:
            from ..desktop_import_preview import (
                ImportPreviewError,
                validate_loaded_inputs,
            )

            try:
                validate_loaded_inputs(sources, _expected_inputs)
            except ImportPreviewError as exc:
                raise DesktopFacadeError(exc.code, exc.message_zh) from exc
            # Read-only planning must finish before creating an archive store.
            coordinator = DesktopImportCoordinatorV2()
        else:
            coordinator = self._visual_import_coordinator()
        request = DesktopImportRequest(sources=sources, source_type=source_type)
        try:
            plan = coordinator.plan(request)
            if _expected_inputs is not None and should_cancel is not None and should_cancel():
                raise DesktopFacadeError("cancelled", "导入已取消，未保存任何导入记录。")
            if _identity_check is not None:
                _identity_check()
            drafts = self._state.snapshot().get("drafts")
            existing = (
                drafts.get(self._visual_import_draft_id(plan.batch_id))
                if isinstance(drafts, Mapping)
                else None
            )
            if isinstance(existing, Mapping):
                return self.import_batch_details(plan.batch_id)
            if _expected_inputs is not None:
                # Confirmation is the final cancellation gate. Once persistence
                # starts, finish this whole-file batch rather than report a
                # misleading cancellation after sources/candidates were saved.
                coordinator = self._visual_import_coordinator()
            result = coordinator.process(
                request,
                progress_callback=progress_callback,
                should_cancel=None if _expected_inputs is not None else should_cancel,
                visual_confirmation=False,
            )
        except DesktopImportBridgeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        return self._save_visual_import_descriptor(
            sources=sources,
            result=result,
            created_at=(
                str(existing.get("created_at"))
                if isinstance(existing, Mapping)
                and isinstance(existing.get("created_at"), str)
                else None
            ),
        )

    def _restore_visual_import_sources(
        self, descriptor: Mapping[str, Any], *, source_ids: set[str] | None = None,
        progress=None,
    ) -> tuple[DesktopSourceFile, ...]:
        raw_sources = descriptor.get("sources")
        if not isinstance(raw_sources, list) or not raw_sources:
            raise DesktopFacadeError(
                "visual_import_source_archive_invalid",
                "已保存批次的原文件归档不完整。",
            )
        extensions = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/webp": ".webp",
            "application/pdf": ".pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        }
        sources: list[DesktopSourceFile] = []
        try:
            if descriptor.get("source_closure_sha256") != _canonical_digest(
                raw_sources
            ):
                raise ValueError("closure changed")
            if source_ids is not None and (
                not source_ids
                or not source_ids.issubset({str(item.get("source_file_id")) for item in raw_sources if isinstance(item, Mapping)})
            ):
                raise ValueError("selected source missing")
            selected_count = (len(source_ids) if source_ids is not None else len(raw_sources))
            for item in raw_sources:
                check_read_cancelled()
                if not isinstance(item, Mapping):
                    raise TypeError("source descriptor invalid")
                if source_ids is not None and str(item.get("source_file_id")) not in source_ids:
                    continue
                mime_type = str(item["mime_type"])
                digest = str(item["source_sha256"])
                expected_relative = f"sources/{digest}{extensions[mime_type]}"
                if item.get("archive_relative_path") != expected_relative:
                    raise ValueError("source archive path changed")
                path = self._visual_import_root / Path(expected_relative)
                if path.is_symlink() or not path.is_file():
                    raise ValueError("source archive missing")
                content = path.read_bytes()
                check_read_cancelled()
                if hashlib.sha256(content).hexdigest() != digest or len(
                    content
                ) != item.get("size_bytes"):
                    raise ValueError("source archive hash mismatch")
                sources.append(
                    DesktopSourceFile(
                        role=str(item["role"]),
                        order_index=int(item["order_index"]),
                        filename=str(item["filename"]),
                        mime_type=mime_type,
                        content=content,
                        group_id=str(item["group_id"]),
                        source_file_id=str(item["source_file_id"]),
                    )
                )
                if progress and (len(sources) % 5 == 0 or len(sources) == selected_count):
                    progress({"message": f"已核对原文件 {len(sources)}/{selected_count}…"})
                    check_read_cancelled()
        except (KeyError, OSError, TypeError, ValueError) as exc:
            raise DesktopFacadeError(
                "visual_import_source_archive_invalid",
                "已保存批次的原文件归档不完整或已变化。",
            ) from exc
        return tuple(sources)

    def _restore_visual_import_sources_progress(self, descriptor, progress, *, source_ids=None):
        """Optional source port used by catalogues that expose read progress."""
        return self._restore_visual_import_sources(
            descriptor, source_ids=source_ids, progress=progress,
        )

    def _visual_import_profile(
        self, profile_id: str, expected_revision: str
    ) -> Mapping[str, Any]:
        if not isinstance(profile_id, str) or not profile_id:
            raise DesktopFacadeError(
                "visual_profile_missing", "请选择已配置的视觉模型。"
            )
        if not isinstance(expected_revision, str) or not expected_revision:
            raise DesktopFacadeError(
                "visual_profile_revision_invalid", "视觉模型配置版本不正确。"
            )
        try:
            profile = next(
                (
                    item
                    for item in self._providers.list_metadata()
                    if item.get("profile_id") == profile_id
                ),
                None,
            )
        except Exception as exc:
            raise DesktopFacadeError(
                "visual_profile_unavailable", "视觉模型配置暂时无法读取。"
            ) from exc
        if not isinstance(profile, Mapping):
            raise DesktopFacadeError(
                "visual_profile_missing", "尚未配置可用的视觉模型。"
            )
        if profile.get("revision") != expected_revision:
            raise DesktopFacadeError(
                "visual_profile_stale", "视觉模型配置已变化，请刷新后重新确认。"
            )
        capabilities = self._effective_profile_capabilities(profile)
        if (
            profile.get("credential_state") != "configured"
            or not {"vision", "structured_output"}.issubset(capabilities)
        ):
            raise DesktopFacadeError(
                "visual_profile_missing", "该模型尚未配置可用 Key 或视觉结构化能力。"
            )
        return profile

    def _visual_egress_service_instance(self):
        from ..desktop_visual_egress import DesktopVisualEgressService

        with self._visual_egress_lock:
            service = self._visual_egress_service
            if service is None:
                service = DesktopVisualEgressService(self)
                self._visual_egress_service = service
            return service

    def _visual_egress_call(self, method: str, *args, **kwargs):
        from ..desktop_visual_checkpoints import VisualCheckpointError
        from ..desktop_visual_egress import VisualEgressError

        try:
            return getattr(self._visual_egress_service_instance(), method)(
                *args, **kwargs
            )
        except (VisualEgressError, VisualCheckpointError) as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except DesktopFacadeError:
            raise
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
            raise DesktopFacadeError(
                "visual_egress_unavailable",
                "发送前图片预览暂时无法读取，请重新打开批次后重试。",
            ) from exc

    def preview_saved_visual_import_batch(
        self,
        *,
        batch_id: str,
        profile_id: str,
        expected_profile_revision: str,
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Render and freeze saved visual pages before any provider borrow."""

        return self._visual_egress_call(
            "preview",
            batch_id=batch_id,
            profile_id=profile_id,
            expected_profile_revision=expected_profile_revision,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )

    def visual_import_egress_image(
        self, preview_id: str, revision: str, page_id: str
    ) -> bytes:
        """Read one page from the exact in-memory egress snapshot."""

        return self._visual_egress_call("image", preview_id, revision, page_id)

    def revise_visual_import_egress(
        self, preview_id: str, revision: str, reprocess_shard_ids: Sequence[str],
    ) -> dict[str, Any]:
        """Preview selected shard reprocessing without changing files or sending."""
        return self._visual_egress_call("revise", preview_id, revision, reprocess_shard_ids)

    def discard_visual_import_egress(self, preview_id: str) -> bool:
        """Release a page-preview snapshot without deleting source archives."""

        return self._visual_egress_call("discard", preview_id)

    def revise_visual_import_repair(self, preview_id: str, revision: str, option_ids: Sequence[str]) -> dict[str, Any]:
        """Preview explicit old-record choices without writes or provider calls."""
        return self._visual_egress_call("revise_repair", preview_id, revision, option_ids)

    def repair_visual_import_egress(self, *, batch_id: str, preview_id: str, revision: str,
                                   teacher_confirmed: Literal[True], should_cancel=None) -> dict[str, Any]:
        """Repair local indexes under the same lock as import; return a fresh preview."""
        from ..desktop_import_recovery import import_batch_lock

        try:
            with import_batch_lock(self._visual_import_root, batch_id):
                return self._visual_egress_call("repair", preview_id, revision, batch_id=batch_id,
                                              teacher_confirmed=teacher_confirmed, should_cancel=should_cancel)
        except DesktopImportBridgeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc

    def run_saved_visual_import_batch(
        self,
        *,
        batch_id: str,
        profile_id: str,
        expected_profile_revision: str,
        teacher_confirmed: Literal[True],
        egress_preview_id: str | None = None,
        egress_revision: str | None = None,
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> DesktopVisualImportReceipt:
        from ..desktop_import_recovery import import_batch_lock

        if teacher_confirmed is not True:
            raise DesktopFacadeError("teacher_confirmation_required", "发送原始页面前需要教师明确确认。")
        if not (isinstance(egress_preview_id, str) and egress_preview_id.strip()
                and isinstance(egress_revision, str) and egress_revision.strip()):
            raise DesktopFacadeError("visual_egress_preview_invalid", "发送前图片预览不完整，请重新预览后确认。")
        try:
            with import_batch_lock(self._visual_import_root, batch_id):
                return self._run_saved_visual_import_batch_locked(
                    batch_id=batch_id, profile_id=profile_id,
                    expected_profile_revision=expected_profile_revision,
                    teacher_confirmed=teacher_confirmed, egress_preview_id=egress_preview_id,
                    egress_revision=egress_revision, progress_callback=progress_callback,
                    should_cancel=should_cancel,
                )
        except DesktopImportBridgeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc

    def _run_saved_visual_import_batch_locked(
        self,
        *,
        batch_id: str,
        profile_id: str,
        expected_profile_revision: str,
        teacher_confirmed: Literal[True],
        egress_preview_id: str | None = None,
        egress_revision: str | None = None,
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> DesktopVisualImportReceipt:
        """Run a saved batch only after exact teacher and profile confirmation."""

        descriptor = self._saved_visual_import_batch(batch_id)
        if self.import_batch_details(batch_id).visual_status in {"completed", "not_required"}:
            raise DesktopFacadeError(
                "visual_import_already_completed",
                "该视觉导入批次已完成，不能重复覆盖。",
            )
        self._visual_import_profile(profile_id, expected_profile_revision)
        sources = self._restore_visual_import_sources(descriptor)
        if should_cancel is not None and should_cancel():
            raise DesktopFacadeError("cancelled", "视觉导入已取消；已保存结果保留。")
        frozen_renderer = self._visual_egress_call(
            "frozen_renderer",
            batch_id=batch_id,
            profile_id=profile_id,
            expected_profile_revision=expected_profile_revision,
            preview_id=egress_preview_id,
            revision=egress_revision,
            sources=sources,
        )
        source_type = str(descriptor.get("source_type") or "未分类资料")
        request = DesktopImportRequest(
            sources=sources,
            batch_id=batch_id,
            source_type=source_type,
        )
        borrow = getattr(self._providers, "borrow_invocation_context", None)
        if frozen_renderer.pending_shards and not callable(borrow):
            raise DesktopFacadeError(
                "visual_profile_unavailable", "视觉模型调用配置暂时不可用。"
            )
        from ..desktop_visual_checkpoints import ResumableVisualShardProvider

        def process(provider=None):
            resumable = ResumableVisualShardProvider(
                frozen_renderer.checkpoints, provider,
                progress_callback=progress_callback, should_cancel=should_cancel,
            )
            coordinator = self._visual_import_coordinator(
                visual_provider=resumable, renderer=frozen_renderer
            )
            if coordinator.plan(request).batch_id != batch_id:
                raise DesktopImportBridgeError(
                    "visual_import_source_closure_changed",
                    "已保存批次的来源集合无法核验。", 409,
                )
            return coordinator.process(
                request, progress_callback=progress_callback,
                should_cancel=should_cancel, visual_confirmation=True,
            )

        try:
            if not frozen_renderer.pending_shards:
                result = process()  # All reviewed shards: no credentials or transport.
            else:
                with borrow(profile_id, expected_revision=expected_profile_revision) as context:
                    result = process(StructuredVisualShardProviderAdapter(
                        context, transport=self._visual_import_transport,
                        should_cancel=should_cancel,
                    ))
        except DesktopImportBridgeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except DesktopFacadeError:
            raise
        except Exception as exc:
            code = str(getattr(exc, "code", "visual_profile_unavailable"))
            message = (
                "视觉模型配置已变化，请刷新后重新确认。"
                if code in {"stale_revision", "revision_conflict"}
                else "视觉模型调用配置暂时不可用。"
            )
            raise DesktopFacadeError(code, message) from exc
        return self._save_visual_import_descriptor(
            sources=sources,
            result=result,
            created_at=(
                str(descriptor.get("created_at"))
                if isinstance(descriptor.get("created_at"), str)
                else None
            ),
        )

    def list_resumable_visual_import_batches(
        self,
    ) -> tuple[DesktopVisualImportReceipt, ...]:
        return tuple(item for item in self.list_import_batches() if item.status in {"pending", "failed"})

    def run_word_handout_import_batch(
        self,
        *,
        files: Sequence[str | Path],
        progress_callback: Callable[[ImportProgress], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Import native Word candidates into the personal desktop state.

        The returned records remain candidate-only.  Questions with visual or
        uncertain boundaries are placed in the visual-completion queue.
        """

        importer = WordHandoutImporter(self.paths.state_root / "word-handout-import")
        try:
            return importer.run_batch(
                files,
                persist=True,
                progress_callback=progress_callback,
                should_cancel=should_cancel,
            ).as_dict()
        except WordHandoutImportError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc

    def run_one_round_review_corpus_import(
        self,
        *,
        progress_callback: Callable[[ImportProgress], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        expanded_root = (
            self.paths.shchem_root
            / ".intake"
            / "2026-07-30-user-teaching-pack"
            / "expanded"
        )
        importer = WordHandoutImporter(self.paths.state_root / "word-handout-import")
        try:
            return importer.run_expanded_corpus(
                expanded_root,
                persist=True,
                progress_callback=progress_callback,
                should_cancel=should_cancel,
            ).as_dict()
        except WordHandoutImportError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc

    def personal_handout_inventory(
        self,
        *,
        query: str = "",
        state: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        importer = WordHandoutImporter(self.paths.state_root / "word-handout-import")
        try:
            return importer.personal_handout_inventory(
                query=query,
                state=state,
                limit=limit,
                offset=offset,
            )
        except WordHandoutImportError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
