"""Student records, teacher review, analysis and follow-up practice."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..desktop_library import LibraryThemeDetail
from ..desktop_paths import DesktopPathError
from ..desktop_review_evidence import evidence_regions
from ..desktop_state import utc_now
from ..desktop_student_practice import StudentPracticeError, StudentPracticePreview
from ..reader_cancellation import ReadCancelled, read_cancel_scope
from ..student_visual_analysis import (
    StudentVisualAnalysisError,
    StudentVisualAnalysisManager,
)
from .contracts import (
    CurriculumSectionSummary,
    DesktopFacadeError,
    DraftReceipt,
    ProviderProfileSummary,
    StudentAnalysisConfirmation,
    StudentAnalysisReview,
    StudentFileSummary,
    StudentMatchSummary,
    StudentPageSummary,
    StudentProfileSummary,
    StudentReviewItem,
    StudentSubmissionSummary,
    _error_code,
)

_STUDENT_SOURCE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ),
}
_STUDENT_ROLES = (
    "question_pages",
    "reference_answer_pages",
    "student_work_pages",
)
_STUDENT_ROLE_LABELS = {
    "question_pages": "题目页面",
    "reference_answer_pages": "参考答案页面",
    "student_work_pages": "学生作答页面",
}
_STUDENT_ACTIVE_STATUSES = {
    "queued_for_analysis",
    "analyzing",
    "cancel_requested",
}
_STUDENT_RETRYABLE_STATUSES = {"analysis_failed", "awaiting_visual_provider"}
_STUDENT_STATUS_LABELS = {
    "awaiting_upload": "等待本机材料",
    "upload_processing_failed": "页面准备失败",
    "awaiting_privacy_review": "等待页面匹配",
    "awaiting_matching_confirmation": "等待页面匹配",
    "ready_for_analysis": "可以开始分析",
    "queued_for_analysis": "等待模型分析",
    "analyzing": "模型分析中",
    "cancel_requested": "正在停止",
    "cancelled": "已停止",
    "awaiting_visual_provider": "模型配置待处理",
    "analysis_failed": "分析未完成",
    "awaiting_teacher_review": "等待教师复核",
}
_STUDENT_ERROR_MESSAGES = {
    "student_not_found": "找不到这个匿名学生，请刷新后重试。",
    "submission_not_found": "找不到这次分析，请刷新最近任务。",
    "student_scope_denied": "这次分析不属于当前匿名学生。",
    "revision_conflict": "任务内容已经变化，已拒绝旧操作；请刷新后重试。",
    "submission_pages_incomplete": "请先添加题目页面和学生作答页面。",
    "matching_teacher_confirmation_required": "请先核对并确认页面匹配。",
    "privacy_decision_required": "页面或模型配置已经变化，请重新确认隐私与发送范围。",
    "student_page_egress_confirmation_required": "首次向这个模型发送学生页面，需要教师明确确认。",
    "awaiting_visual_provider": "视觉模型暂时不可用，请检查设置后重试。",
    "vision_capability_unconfirmed": "模型的视觉能力尚无目录或明确声明证据。",
    "structured_output_capability_required": "所选模型未确认支持结构化输出。",
    "source_image_data_class_not_allowed": "所选模型配置未允许题目或参考答案图片。",
    "student_image_data_class_not_allowed": "所选模型配置未允许学生作答图片。",
    "student_image_egress_not_allowed": "所选模型配置未允许教师确认后的全部视觉页面发送。",
    "stale_provider_revision": "模型配置已经变化，请重新选择并确认。",
    "analysis_scheduler_unavailable": "学生分析后台任务暂时不可用，请关闭并重新打开工作台后重试。",
    "analysis_already_completed": "这次分析已经返回候选，无需重复调用模型。",
    "submission_cancelled": "已停止的提交不能重新分析，请新建一次分析。",
    "analysis_not_ready": "模型候选尚未准备好。",
    "scoring_decision_required": "请先记录本题教师评分。",
    "scoring_decision_not_latest": "本题评分已经变化，请刷新后再记录诊断。",
    "scoring_decision_store_corrupt": "本机评分记录的证据关联不完整，无法据此推荐练习。",
    "diagnostic_decision_store_corrupt": "本机诊断记录的证据关联不完整，无法据此推荐练习。",
    "student_recommendation_catalog_invalid": "当前教材目录不完整，暂时无法按章节推荐练习。",
    "student_recommendation_catalog_unavailable": "教材目录暂时无法读取，请稍后重试。",
    "student_recommendation_section_not_allowed": "诊断中的教材章节已不在当前目录，请重新确认。",
    "student_recommendation_section_parent_mismatch": "诊断的教材章节关联已变化，请重新确认。",
    "curriculum_section_unknown": "所选教材章节不在当前目录中，请刷新后重选。",
    "teacher_score_invalid": "教师分数超出本题分值范围。",
    "diagnostic_evidence_required": "确认失分诊断时，请选择错误类型和教材章节。",
    "diagnostic_error_not_allowed": "正确、未评分、拒绝或待定状态不能同时记录错误分类。",
    "upload_too_large": "单个文件超过当前学生分析的大小限制。",
    "file_mime_invalid": "文件格式不受支持；请选择 PNG、JPG、WebP、PDF 或 DOCX。",
    "filename_invalid": "文件名或扩展名不符合学生分析要求。",
    "page_store_corrupt": "本机页面校验失败，请新建一次分析并重新导入。",
    "submission_page_duplicate": "检测到内容完全相同的重复页面；请从所选文件中删除重复页后新建一次分析。",
}


class StudentOperations:
    """Student records, teacher review, analysis and follow-up practice."""

    @staticmethod
    def _as_student_error(error: BaseException, fallback_zh: str) -> DesktopFacadeError:
        code = _error_code(error)
        return DesktopFacadeError(
            code,
            _STUDENT_ERROR_MESSAGES.get(code, fallback_zh),
        )

    def _student_manager_instance(self) -> Any:
        """Return the facade-owned, single persistent student manager."""

        with self._student_analysis_lock:
            if self._student_analysis_closed:
                raise DesktopFacadeError(
                    "student_visual_manager_closed",
                    "学生分析已经停止，请重新打开工作台。",
                )
            if self._student_analysis_manager is not None:
                return self._student_analysis_manager
            try:
                try:
                    curriculum = self.curriculum_catalog()
                except DesktopFacadeError:
                    # Page analysis remains available when the local textbook
                    # catalog is temporarily unavailable.  Diagnostic section
                    # writes then fail closed instead of inventing a mapping.
                    curriculum = None
                self._student_analysis_manager = StudentVisualAnalysisManager(
                    self.paths.student_visual_root,
                    project_root=self.paths.workspace_root,
                    provider_store=self._providers,
                    renderer=self._student_analysis_renderer,
                    transport=self._student_analysis_transport,
                    curriculum_catalog=curriculum,
                    require_project_external=True,
                )
                return self._student_analysis_manager
            except DesktopPathError as exc:
                raise DesktopFacadeError(
                    "student_data_root_not_private_external", str(exc)
                ) from exc
            except (StudentVisualAnalysisError, OSError) as exc:
                raise self._as_student_error(
                    exc,
                    "学生分析的本机私有目录暂时不可用。",
                ) from exc

    @staticmethod
    def _student_profile_summary(value: Mapping[str, Any]) -> StudentProfileSummary:
        return StudentProfileSummary(
            student_id=str(value.get("student_id") or ""),
            label_zh=str(value.get("alias") or "匿名学生"),
            grade=str(value.get("grade") or "待核验"),
            retention_days=(
                int(value["retention_days"])
                if type(value.get("retention_days")) is int
                else 180
            ),
            created_at=str(value.get("created_at") or ""),
        )

    @staticmethod
    def _student_status_message(value: Mapping[str, Any]) -> str:
        status = str(value.get("status") or "")
        matching = value.get("matching")
        teacher_confirmed = (
            isinstance(matching, Mapping) and matching.get("teacher_confirmed") is True
        )
        messages = {
            "awaiting_upload": "请添加题目页面和学生作答页面；文件只会先保存到本机。",
            "upload_processing_failed": "有页面未能在本机准备，请检查文件后新建一次分析。",
            "awaiting_matching_confirmation": "请逐项核对题目页、作答页、参考答案页和分值。",
            "ready_for_analysis": "页面与发送范围已经确认，可以开始视觉分析。",
            "queued_for_analysis": "分析已经排队，请稍候。",
            "analyzing": "模型正在读取已确认的页面；结果仍需教师复核。",
            "cancel_requested": "正在请求停止；以随后读取到的持久状态为准。",
            "cancelled": "这次分析已停止，不能原地重启；需要时请新建一次分析。",
            "awaiting_visual_provider": "任务已保留，请检查模型设置后再明确重试。",
            "analysis_failed": "分析没有完成，任务已保留；重试前会再次确认发送范围。",
            "awaiting_teacher_review": "AI 候选已经返回，请逐项记录教师评分与诊断。",
        }
        if status == "awaiting_privacy_review":
            return (
                "页面匹配已确认；请选择模型并确认页面不含直接身份信息。"
                if teacher_confirmed
                else "页面已保存到本机，请先核对逐页匹配。"
            )
        return messages.get(status, "学生分析任务已保存在本机。")

    @staticmethod
    def _student_submission_summary(
        value: Mapping[str, Any],
        *,
        diagnostic_confirmed_count: int = 0,
    ) -> StudentSubmissionSummary:
        raw_files = value.get("files")
        raw_files = raw_files if isinstance(raw_files, list) else []
        files: list[StudentFileSummary] = []
        pages: list[StudentPageSummary] = []
        page_counts = {role: 0 for role in _STUDENT_ROLES}
        for raw_file in raw_files:
            if not isinstance(raw_file, Mapping):
                continue
            role = str(raw_file.get("role") or "")
            if role not in _STUDENT_ROLE_LABELS:
                continue
            file_id = str(raw_file.get("file_id") or "")
            raw_pages = raw_file.get("pages")
            raw_pages = raw_pages if isinstance(raw_pages, list) else []
            files.append(
                StudentFileSummary(
                    file_id=file_id,
                    role=role,
                    role_zh=_STUDENT_ROLE_LABELS[role],
                    state=str(raw_file.get("state") or ""),
                    page_count=len(raw_pages),
                )
            )
            for raw_page in raw_pages:
                if not isinstance(raw_page, Mapping):
                    continue
                page_counts[role] += 1
                ordinal = page_counts[role]
                page_number = (
                    int(raw_page["page"])
                    if type(raw_page.get("page")) is int
                    else ordinal
                )
                pages.append(
                    StudentPageSummary(
                        file_id=file_id,
                        sha256=str(raw_page.get("sha256") or ""),
                        role=role,
                        role_zh=_STUDENT_ROLE_LABELS[role],
                        ordinal=ordinal,
                        page_number=page_number,
                        label_zh=f"{_STUDENT_ROLE_LABELS[role]} · 第 {ordinal} 页",
                        mime_type=str(raw_page.get("mime_type") or ""),
                        width=(
                            int(raw_page["width"])
                            if type(raw_page.get("width")) is int
                            else 0
                        ),
                        height=(
                            int(raw_page["height"])
                            if type(raw_page.get("height")) is int
                            else 0
                        ),
                    )
                )

        raw_matching = value.get("matching")
        raw_matching = raw_matching if isinstance(raw_matching, Mapping) else {}
        raw_matches = raw_matching.get("matches")
        raw_matches = raw_matches if isinstance(raw_matches, list) else []
        matches: list[StudentMatchSummary] = []
        for index, raw in enumerate(raw_matches, 1):
            if not isinstance(raw, Mapping):
                continue
            hint = raw.get("question_number_hint")
            hint = hint.strip() if isinstance(hint, str) else ""
            maximum = raw.get("maximum_score")
            matches.append(
                StudentMatchSummary(
                    match_id=str(raw.get("match_id") or ""),
                    question_page_sha256=str(raw.get("question_page_sha256") or ""),
                    student_work_page_sha256=str(
                        raw.get("student_work_page_sha256") or ""
                    ),
                    reference_answer_page_sha256=(
                        str(raw["reference_answer_page_sha256"])
                        if isinstance(raw.get("reference_answer_page_sha256"), str)
                        else None
                    ),
                    label_zh=hint or f"作答单元 {index}",
                    question_number_hint=hint,
                    maximum_score=(
                        float(maximum)
                        if isinstance(maximum, (int, float))
                        and not isinstance(maximum, bool)
                        else 1.0
                    ),
                )
            )

        status = str(value.get("status") or "unknown")
        analysis = value.get("analysis")
        candidate_available = isinstance(analysis, Mapping)
        teacher_confirmed = raw_matching.get("teacher_confirmed") is True
        editable_statuses = {
            "awaiting_upload",
            "awaiting_privacy_review",
            "awaiting_matching_confirmation",
            "ready_for_analysis",
            "awaiting_visual_provider",
            "analysis_failed",
        }
        review = value.get("review")
        review = review if isinstance(review, Mapping) else {}
        scoring_count = review.get("scoring_decision_count")
        scoring_count = scoring_count if type(scoring_count) is int else 0
        return StudentSubmissionSummary(
            student_id=str(value.get("student_id") or ""),
            submission_id=str(value.get("submission_id") or ""),
            revision=str(value.get("revision") or ""),
            status=status,
            status_zh=_STUDENT_STATUS_LABELS.get(status, "状态待刷新"),
            message_zh=StudentOperations._student_status_message(value),
            created_at=str(value.get("created_at") or ""),
            updated_at=str(value.get("updated_at") or ""),
            files=tuple(files),
            pages=tuple(pages),
            matches=tuple(matches),
            page_counts_by_role=dict(page_counts),
            match_count=len(matches),
            scoring_confirmed_count=scoring_count,
            diagnostic_confirmed_count=max(0, diagnostic_confirmed_count),
            candidate_available=candidate_available,
            can_confirm_matching=(
                bool(matches)
                and status in editable_statuses
                and not candidate_available
            ),
            can_analyze=(
                teacher_confirmed
                and status
                in {
                    "awaiting_privacy_review",
                    "ready_for_analysis",
                    "awaiting_visual_provider",
                    "analysis_failed",
                }
                and not candidate_available
            ),
            can_retry=(
                teacher_confirmed
                and status in _STUDENT_RETRYABLE_STATUSES
                and not candidate_available
            ),
            can_cancel=status in _STUDENT_ACTIVE_STATUSES,
        )

    def _student_diagnostic_count(
        self, manager: Any, student_id: str, submission_id: str
    ) -> int:
        operation = getattr(manager, "get_diagnostic_review", None)
        if not callable(operation):
            return 0
        value = operation(student_id, submission_id)
        review = value.get("review") if isinstance(value, Mapping) else None
        count = review.get("distinct_match_count") if isinstance(review, Mapping) else 0
        return count if type(count) is int and count >= 0 else 0

    def student_roster_store(self):
        """Teacher-only roster, isolated with this copy's private student data."""
        from ..desktop_student_roster import DesktopStudentRosterStore
        manager = self._student_manager_instance()
        return DesktopStudentRosterStore(manager.root, profiles=self.student_profiles,
                                         submission=self.student_submission)

    def student_rosters(self):
        return self.student_roster_store().entries()

    def save_student_roster(self, roster, *, expected_revision=None):
        return self.student_roster_store().save(roster, expected_revision=expected_revision)

    def student_local_identity(self, student_id):
        """Explicit local aliases only; never changes the anonymous profile DTO."""
        return tuple((roster['label'], member['local_alias'], member['id'])
                     for roster in self.student_rosters() for member in roster['members']
                     if member['profile_student_id'] == student_id)

    def student_profiles(self) -> tuple[StudentProfileSummary, ...]:
        manager = self._student_manager_instance()
        try:
            values = manager.list_students()
            return tuple(
                self._student_profile_summary(value)
                for value in values
                if isinstance(value, Mapping)
            )
        except Exception as exc:
            raise self._as_student_error(
                exc, "匿名学生列表暂时无法读取，请稍后重试。"
            ) from exc

    def create_student_profile(
        self,
        *,
        grade: str,
        retention_days: int,
        consent_recorded: bool,
    ) -> StudentProfileSummary:
        manager = self._student_manager_instance()
        try:
            value = manager.create_student(
                {
                    "grade": grade,
                    "retention_days": retention_days,
                    "consent_recorded": consent_recorded is True,
                }
            )
            return self._student_profile_summary(value)
        except Exception as exc:
            raise self._as_student_error(
                exc,
                "匿名学生无法创建；请确认已取得授权且未填写真实身份信息。",
            ) from exc

    def student_analysis_profiles(self) -> tuple[ProviderProfileSummary, ...]:
        """List plausible visual profiles; the manager performs the final gate."""

        try:
            return tuple(
                profile
                for profile in self.list_provider_profiles()
                if profile.key_saved
                and {"vision", "structured_output"}.issubset(profile.capabilities)
            )
        except Exception as exc:
            raise self._as_student_error(exc, "学生分析模型配置暂时无法读取。") from exc

    def create_student_submission(self, student_id: str) -> StudentSubmissionSummary:
        manager = self._student_manager_instance()
        try:
            value = manager.create_submission(
                student_id,
                {"workflow": "quick_single_work", "assignment_id": None},
            )
            return self._student_submission_summary(value)
        except Exception as exc:
            raise self._as_student_error(
                exc, "无法创建这次学生分析，请刷新后重试。"
            ) from exc

    @staticmethod
    def _student_source(path_value: str | Path) -> tuple[Path, str, bytes]:
        try:
            path = Path(path_value).expanduser().resolve(strict=True)
            if not path.is_file():
                raise OSError("not a regular file")
            mime_type = _STUDENT_SOURCE_MIME.get(path.suffix.casefold())
            if mime_type is None:
                raise DesktopFacadeError(
                    "file_mime_invalid",
                    _STUDENT_ERROR_MESSAGES["file_mime_invalid"],
                )
            size = path.stat().st_size
            if not 1 <= size <= 64 * 1024 * 1024:
                raise DesktopFacadeError(
                    "upload_too_large",
                    _STUDENT_ERROR_MESSAGES["upload_too_large"],
                )
            body = path.read_bytes()
            if len(body) != size:
                raise OSError("source changed while being read")
            return path, mime_type, body
        except DesktopFacadeError:
            raise
        except OSError as exc:
            raise DesktopFacadeError(
                "source_file_unreadable", "所选学生分析文件无法读取。"
            ) from exc

    def add_student_submission_files(
        self,
        *,
        student_id: str,
        submission_id: str,
        role: str,
        files: Sequence[str | Path],
        expected_revision: str,
    ) -> StudentSubmissionSummary:
        if role not in _STUDENT_ROLES:
            raise DesktopFacadeError("file_role_invalid", "页面用途不正确。")
        if isinstance(files, (str, bytes, Path)) or not files:
            raise DesktopFacadeError(
                "source_file_required", f"请先选择{_STUDENT_ROLE_LABELS[role]}。"
            )
        manager = self._student_manager_instance()
        revision = expected_revision
        latest: Mapping[str, Any] | None = None
        seen: set[Path] = set()
        try:
            for source in files:
                path, mime_type, body = self._student_source(source)
                if path in seen:
                    raise DesktopFacadeError(
                        "source_file_duplicate", "同一组页面中不能重复添加同一个文件。"
                    )
                seen.add(path)
                digest = hashlib.sha256(body).hexdigest()
                registered = manager.register_file(
                    student_id,
                    submission_id,
                    {
                        "role": role,
                        "filename": path.name,
                        "mime_type": mime_type,
                        "expected_size_bytes": len(body),
                        "expected_sha256": digest,
                        "expected_revision": revision,
                    },
                )
                revision = str(registered.get("revision") or "")
                file_record = registered.get("file")
                file_id = (
                    str(file_record.get("file_id") or "")
                    if isinstance(file_record, Mapping)
                    else ""
                )
                latest = manager.upload_file_content(
                    student_id,
                    submission_id,
                    file_id,
                    body,
                    content_type=mime_type,
                )
                revision = str(latest.get("revision") or "")
            assert latest is not None
            return self._student_submission_summary(latest)
        except (DesktopFacadeError, ReadCancelled):
            raise
        except Exception as exc:
            raise self._as_student_error(
                exc,
                f"{_STUDENT_ROLE_LABELS[role]}未能在本机准备；已保存的页面不会外发。",
            ) from exc

    def student_submission(
        self, *, student_id: str, submission_id: str
    ) -> StudentSubmissionSummary:
        manager = self._student_manager_instance()
        try:
            value = manager.get_submission(student_id, submission_id)
            diagnostic_count = self._student_diagnostic_count(
                manager, student_id, submission_id
            )
            return self._student_submission_summary(
                value, diagnostic_confirmed_count=diagnostic_count
            )
        except Exception as exc:
            raise self._as_student_error(exc, "这次学生分析暂时无法读取。") from exc

    def student_submissions(
        self, *, student_id: str, limit: int = 10
    ) -> tuple[StudentSubmissionSummary, ...]:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise DesktopFacadeError("limit_invalid", "最近任务数量不正确。")
        manager = self._student_manager_instance()
        try:
            values = manager.list_submissions(student_id)
            summaries: list[StudentSubmissionSummary] = []
            for value in values[:limit]:
                if not isinstance(value, Mapping):
                    continue
                submission_id = str(value.get("submission_id") or "")
                count = self._student_diagnostic_count(
                    manager, student_id, submission_id
                )
                summaries.append(
                    self._student_submission_summary(
                        value, diagnostic_confirmed_count=count
                    )
                )
            return tuple(summaries)
        except Exception as exc:
            raise self._as_student_error(exc, "最近学生分析暂时无法读取。") from exc

    def student_submission_page(
        self,
        *,
        student_id: str,
        submission_id: str,
        file_id: str,
        page_sha256: str,
    ) -> tuple[bytes, str]:
        manager = self._student_manager_instance()
        try:
            body, mime_type = manager.read_submission_page(
                student_id,
                submission_id,
                file_id=file_id,
                page_sha256=page_sha256,
            )
            return bytes(body), str(mime_type)
        except Exception as exc:
            raise self._as_student_error(exc, "这个本机页面暂时无法预览。") from exc

    def confirm_student_matching(
        self,
        *,
        student_id: str,
        submission_id: str,
        expected_revision: str,
        edits: Sequence[Mapping[str, Any]],
    ) -> StudentSubmissionSummary:
        manager = self._student_manager_instance()
        try:
            current = manager.get_matching(student_id, submission_id)
            matching = current.get("matching")
            raw_matches = (
                matching.get("matches") if isinstance(matching, Mapping) else None
            )
            if not isinstance(raw_matches, list) or not raw_matches:
                raise DesktopFacadeError(
                    "matching_not_ready", "页面尚未准备完成，不能确认匹配。"
                )
            originals = {
                str(item.get("match_id")): item
                for item in raw_matches
                if isinstance(item, Mapping)
            }
            if not isinstance(edits, Sequence) or isinstance(edits, (str, bytes)):
                raise DesktopFacadeError("matching_invalid", "页面匹配内容不正确。")
            normalized: list[dict[str, Any]] = []
            seen: set[str] = set()
            allowed_edit_fields = {
                "match_id",
                "question_number_hint",
                "maximum_score",
                "question_page_sha256",
                "student_work_page_sha256",
                "reference_answer_page_sha256",
            }
            for edit in edits:
                if not isinstance(edit, Mapping) or set(edit) != allowed_edit_fields:
                    raise DesktopFacadeError("matching_invalid", "页面匹配内容不完整。")
                match_id = str(edit.get("match_id") or "")
                original = originals.get(match_id)
                if original is None or match_id in seen:
                    raise DesktopFacadeError(
                        "matching_invalid", "页面匹配已经变化，请刷新后重试。"
                    )
                seen.add(match_id)
                hint = edit.get("question_number_hint")
                hint = hint.strip() if isinstance(hint, str) else None
                normalized.append(
                    {
                        "match_id": match_id,
                        "atomic_part_id": original.get("atomic_part_id"),
                        "printed_question_id": original.get("printed_question_id"),
                        "question_number_hint": hint or None,
                        "question_page_sha256": edit.get("question_page_sha256"),
                        "student_work_page_sha256": edit.get(
                            "student_work_page_sha256"
                        ),
                        "reference_answer_page_sha256": edit.get(
                            "reference_answer_page_sha256"
                        ),
                        "maximum_score": edit.get("maximum_score"),
                        "allowed_scoring_point_ids": list(
                            original.get("allowed_scoring_point_ids") or []
                        ),
                        "provisional": original.get("provisional") is True,
                    }
                )
            if seen != set(originals):
                raise DesktopFacadeError(
                    "matching_invalid", "请核对并保留每一个作答单元。"
                )
            manager.update_matching(
                student_id,
                submission_id,
                {"expected_revision": expected_revision, "matches": normalized},
            )
            return self.student_submission(
                student_id=student_id, submission_id=submission_id
            )
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_student_error(
                exc, "页面匹配未能确认，请检查页码和分值。"
            ) from exc

    def prepare_student_analysis_confirmation(
        self,
        *,
        student_id: str,
        submission_id: str,
        profile_id: str,
    ) -> StudentAnalysisConfirmation:
        manager = self._student_manager_instance()
        try:
            submission = manager.get_submission(student_id, submission_id)
            matching = submission.get("matching")
            if (
                not isinstance(matching, Mapping)
                or matching.get("teacher_confirmed") is not True
                or not matching.get("matches")
            ):
                raise DesktopFacadeError(
                    "matching_teacher_confirmation_required",
                    _STUDENT_ERROR_MESSAGES["matching_teacher_confirmation_required"],
                )
            profiles = {
                item.profile_id: item for item in self.student_analysis_profiles()
            }
            profile = profiles.get(profile_id)
            if profile is None:
                raise DesktopFacadeError(
                    "awaiting_visual_provider",
                    "请选择已保存 Key、视觉能力和结构化输出能力的模型。",
                )
            page_hashes: list[str] = []
            page_counts = {role: 0 for role in _STUDENT_ROLES}
            for file_record in submission.get("files", []):
                if (
                    not isinstance(file_record, Mapping)
                    or file_record.get("state") != "stored"
                ):
                    continue
                role = str(file_record.get("role") or "")
                if role not in page_counts:
                    continue
                for page in file_record.get("pages", []):
                    if isinstance(page, Mapping) and isinstance(
                        page.get("sha256"), str
                    ):
                        page_hashes.append(str(page["sha256"]))
                        page_counts[role] += 1
            if (
                page_counts["question_pages"] < 1
                or page_counts["student_work_pages"] < 1
                or not page_hashes
            ):
                raise DesktopFacadeError(
                    "submission_pages_incomplete",
                    _STUDENT_ERROR_MESSAGES["submission_pages_incomplete"],
                )
            if len(page_hashes) != len(set(page_hashes)):
                raise DesktopFacadeError(
                    "submission_page_duplicate",
                    _STUDENT_ERROR_MESSAGES["submission_page_duplicate"],
                )
            profile_summary = next(
                (
                    item
                    for item in self.student_profiles()
                    if item.student_id == student_id
                ),
                None,
            )
            if profile_summary is None:
                raise DesktopFacadeError(
                    "student_not_found", _STUDENT_ERROR_MESSAGES["student_not_found"]
                )
            provider_label = f"{profile.provider_name} / {profile.model_id}"
            # Build the pixel gallery from this exact revision, not a UI's
            # earlier summary. Non-stored files are not part of this egress.
            frozen_pages = self._student_submission_summary({
                **submission,
                "files": [record for record in submission.get("files", [])
                          if isinstance(record, Mapping) and record.get("state") == "stored"],
            }).pages
            if tuple(page.sha256 for page in frozen_pages) != tuple(page_hashes):
                raise DesktopFacadeError("submission_pages_incomplete", "发送页面清单不完整，请重新预览。")
            return StudentAnalysisConfirmation(
                student_id=student_id,
                submission_id=submission_id,
                expected_revision=str(submission.get("revision") or ""),
                provider_profile_id=profile.profile_id,
                provider_revision=profile.revision,
                page_sha256=tuple(page_hashes),
                provider_label_zh=provider_label,
                total_page_count=len(page_hashes),
                page_counts_by_role=dict(page_counts),
                student_label_zh=profile_summary.label_zh,
                retention_days=profile_summary.retention_days,
                pages=frozen_pages,
                message_zh=(
                    f"将 {len(page_hashes)} 页已确认图片发送给 {provider_label}；"
                    "可能产生模型费用，返回结果仅作为教师复核候选。"
                ),
            )
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_student_error(
                exc, "当前页面或模型尚未达到分析条件。"
            ) from exc

    def start_student_analysis(
        self,
        *,
        student_id: str,
        confirmation: StudentAnalysisConfirmation,
        identifiers_clear: bool,
        student_page_egress_confirmed: bool,
    ) -> StudentSubmissionSummary:
        if not isinstance(confirmation, StudentAnalysisConfirmation):
            raise DesktopFacadeError(
                "analysis_confirmation_invalid", "分析确认已经失效，请重新确认。"
            )
        if identifiers_clear is not True:
            raise DesktopFacadeError(
                "privacy_review_not_approved",
                "请先确认页面不含姓名、学号等直接身份信息，或已完成脱敏。",
            )
        if student_page_egress_confirmed is not True:
            raise DesktopFacadeError(
                "student_page_egress_confirmation_required",
                "请明确确认将这些页面发送给所选模型并可能产生费用。",
            )
        if confirmation.student_id != student_id:
            raise DesktopFacadeError(
                "student_scope_denied", _STUDENT_ERROR_MESSAGES["student_scope_denied"]
            )
        manager = self._student_manager_instance()
        try:
            current = manager.get_submission(student_id, confirmation.submission_id)
            current_hashes = tuple(
                str(page["sha256"])
                for file_record in current.get("files", [])
                if isinstance(file_record, Mapping)
                and file_record.get("state") == "stored"
                for page in file_record.get("pages", [])
                if isinstance(page, Mapping) and isinstance(page.get("sha256"), str)
            )
            if (
                current.get("revision") != confirmation.expected_revision
                or current_hashes != confirmation.page_sha256
            ):
                raise DesktopFacadeError(
                    "revision_conflict",
                    "页面或匹配已经变化，请刷新并重新确认发送范围。",
                )
            profile = next(
                (
                    item
                    for item in self.student_analysis_profiles()
                    if item.profile_id == confirmation.provider_profile_id
                ),
                None,
            )
            if profile is None or profile.revision != confirmation.provider_revision:
                raise DesktopFacadeError(
                    "stale_provider_revision",
                    _STUDENT_ERROR_MESSAGES["stale_provider_revision"],
                )
            approved = manager.record_privacy_decision(
                student_id,
                confirmation.submission_id,
                {
                    "expected_revision": confirmation.expected_revision,
                    "decision": "approved",
                    "contains_direct_identifiers": False,
                    "confirmed_page_sha256": list(confirmation.page_sha256),
                    "provider_profile_id": confirmation.provider_profile_id,
                    "provider_revision": confirmation.provider_revision,
                    "teacher_confirmed_student_page_egress": True,
                },
            )
            queued = manager.analyze(
                student_id,
                confirmation.submission_id,
                {
                    "expected_revision": approved.get("revision"),
                    "provider_profile_id": confirmation.provider_profile_id,
                    "provider_revision": confirmation.provider_revision,
                },
            )
            return self._student_submission_summary(queued)
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_student_error(
                exc, "学生视觉分析未能启动；任务仍保存在本机。"
            ) from exc

    def cancel_student_analysis(
        self,
        *,
        student_id: str,
        submission_id: str,
        expected_revision: str,
    ) -> StudentSubmissionSummary:
        manager = self._student_manager_instance()
        try:
            manager.cancel(
                student_id,
                submission_id,
                {"expected_revision": expected_revision},
            )
            # Completion may win the cancellation race.  Always project the
            # durable state instead of assuming the requested outcome.
            return self.student_submission(
                student_id=student_id, submission_id=submission_id
            )
        except Exception as exc:
            raise self._as_student_error(
                exc, "停止请求未能完成，请刷新任务状态。"
            ) from exc

    @staticmethod
    def _student_string_list(value: Any) -> tuple[str, ...]:
        if not isinstance(value, list):
            return ()
        return tuple(
            item.strip() for item in value if isinstance(item, str) and item.strip()
        )

    @classmethod
    def _student_review_projection(
        cls,
        submission: Mapping[str, Any],
        review: Mapping[str, Any],
        diagnostic: Mapping[str, Any],
    ) -> StudentAnalysisReview:
        analysis = review.get("analysis")
        candidate = analysis.get("candidate") if isinstance(analysis, Mapping) else None
        raw_items = candidate.get("matches") if isinstance(candidate, Mapping) else None
        raw_items = raw_items if isinstance(raw_items, list) else []
        matching = submission.get("matching")
        source_matches = (
            matching.get("matches") if isinstance(matching, Mapping) else []
        )
        source_by_id = {
            str(item.get("match_id")): item
            for item in source_matches
            if isinstance(item, Mapping)
        }
        scoring_records = review.get("scoring_decisions")
        scoring_records = scoring_records if isinstance(scoring_records, list) else []
        latest_scoring: dict[str, Mapping[str, Any]] = {}
        for record in scoring_records:
            if isinstance(record, Mapping) and isinstance(record.get("match_id"), str):
                latest_scoring[str(record["match_id"])] = record
        diagnostic_records = diagnostic.get("latest_diagnostic_decisions")
        diagnostic_records = (
            diagnostic_records if isinstance(diagnostic_records, list) else []
        )
        latest_diagnostic = {
            str(record.get("match_id")): record
            for record in diagnostic_records
            if isinstance(record, Mapping) and isinstance(record.get("match_id"), str)
        }
        quality_rows = (
            candidate.get("page_quality") if isinstance(candidate, Mapping) else []
        )
        quality_by_hash = {
            str(item.get("page_sha256")): item
            for item in quality_rows
            if isinstance(item, Mapping) and isinstance(item.get("page_sha256"), str)
        }
        global_blockers = cls._student_string_list(
            candidate.get("blockers") if isinstance(candidate, Mapping) else None
        )
        result: list[StudentReviewItem] = []
        diagnostic_labels = {
            "accept": "接受候选诊断",
            "edit": "教师已修改诊断",
            "reject": "拒绝候选诊断",
            "pending": "诊断待定",
        }
        chemistry_labels = {
            "formulas": "化学式",
            "charges": "电荷",
            "conditions": "条件",
            "units": "单位",
            "other_visible_details": "其他可见细节",
        }
        for index, raw in enumerate(raw_items, 1):
            if not isinstance(raw, Mapping):
                continue
            match_id = str(raw.get("match_id") or "")
            source = source_by_id.get(match_id, {})
            question_number = raw.get("question_number")
            if not isinstance(question_number, str) or not question_number.strip():
                question_number = source.get("question_number_hint")
            question_number = (
                question_number.strip()
                if isinstance(question_number, str) and question_number.strip()
                else ""
            )
            maximum = raw.get("maximum_score")
            maximum_score = (
                float(maximum)
                if isinstance(maximum, (int, float)) and not isinstance(maximum, bool)
                else 0.0
            )
            blockers = list(cls._student_string_list(raw.get("blockers")))
            answer_anchor = raw.get("student_answer_anchor")
            answer_hash = (
                answer_anchor.get("page_sha256")
                if isinstance(answer_anchor, Mapping)
                else None
            )
            quality = quality_by_hash.get(str(answer_hash), {})
            quality_state = quality.get("quality")
            quality_issues = cls._student_string_list(quality.get("issues"))
            if quality_state in {"blurred", "cropped", "blocked"}:
                blockers.append(
                    {
                        "blurred": "学生作答页面模糊，暂不显示模型建议分。",
                        "cropped": "学生作答页面可能裁切，暂不显示模型建议分。",
                        "blocked": "学生作答页面不可用，暂不显示模型建议分。",
                    }[str(quality_state)]
                )
            blockers.extend(quality_issues)
            blockers.extend(global_blockers)
            blockers = list(dict.fromkeys(item for item in blockers if item))
            suggested = raw.get("suggested_score")
            suggested_score = (
                float(suggested)
                if not blockers
                and isinstance(suggested, (int, float))
                and not isinstance(suggested, bool)
                else None
            )
            confidence = raw.get("confidence")
            confidence_value = (
                float(confidence)
                if isinstance(confidence, (int, float))
                and not isinstance(confidence, bool)
                else None
            )
            chemistry: list[str] = []
            observations = raw.get("chemistry_observations")
            if isinstance(observations, Mapping):
                for key, label in chemistry_labels.items():
                    values = cls._student_string_list(observations.get(key))
                    if values:
                        chemistry.append(f"{label}：{'、'.join(values)}")
            scoring_points: list[str] = []
            raw_points = raw.get("scoring_points")
            if isinstance(raw_points, list):
                for point_index, point in enumerate(raw_points, 1):
                    if not isinstance(point, Mapping):
                        continue
                    point_blockers = cls._student_string_list(point.get("blockers"))
                    if point_blockers:
                        scoring_points.append(
                            f"候选评分点 {point_index}：证据待核对（{'；'.join(point_blockers)}）"
                        )
                        continue
                    point_score = point.get("suggested_score")
                    point_maximum = point.get("maximum_score")
                    scoring_points.append(
                        f"候选评分点 {point_index}：模型建议 {point_score}/{point_maximum} 分，须教师核对。"
                    )
            hypotheses: list[str] = []
            raw_hypotheses = raw.get("error_hypotheses")
            if isinstance(raw_hypotheses, list):
                for item in raw_hypotheses:
                    if not isinstance(item, Mapping):
                        continue
                    hypothesis = item.get("hypothesis")
                    if isinstance(hypothesis, str) and hypothesis.strip():
                        counter = cls._student_string_list(item.get("counterevidence"))
                        hypotheses.append(
                            hypothesis.strip()
                            + (
                                f"；反证/不确定性：{'；'.join(counter)}"
                                if counter
                                else ""
                            )
                        )
            scoring = latest_scoring.get(match_id)
            diagnostic_item = latest_diagnostic.get(match_id)
            teacher_score = scoring.get("teacher_score") if scoring else None
            decision_id = scoring.get("decision_id") if scoring else None
            diagnostic_stale = bool(diagnostic_item) and (
                not decision_id
                or diagnostic_item.get("scoring_decision_id") != decision_id
            )
            if diagnostic_stale:
                diagnostic_item = None
            decision = diagnostic_item.get("decision") if diagnostic_item else None
            result.append(
                StudentReviewItem(
                    match_id=match_id,
                    latest_scoring_decision_id=(
                        str(decision_id) if isinstance(decision_id, str) else None
                    ),
                    label_zh=question_number or f"作答单元 {index}",
                    question_number=question_number,
                    maximum_score=maximum_score,
                    suggested_score=suggested_score,
                    suggested_score_withheld=bool(blockers),
                    confidence=confidence_value,
                    observation_zh=str(raw.get("visual_response_observation") or ""),
                    chemistry_observations_zh=tuple(chemistry),
                    scoring_points_zh=tuple(scoring_points),
                    error_hypotheses_zh=tuple(hypotheses),
                    blockers_zh=tuple(blockers),
                    latest_teacher_score=(
                        float(teacher_score)
                        if isinstance(teacher_score, (int, float))
                        and not isinstance(teacher_score, bool)
                        else None
                    ),
                    latest_diagnostic_decision=(
                        diagnostic_labels.get(str(decision), str(decision))
                        if isinstance(decision, str)
                        else None
                    ),
                    diagnostic_requires_reconfirmation=diagnostic_stale,
                    latest_score_reason_zh=str(scoring.get("reason") or "") if scoring else "",
                    latest_diagnostic_note_zh=str(diagnostic_item.get("teacher_note") or "") if diagnostic_item else "",
                    evidence_regions=evidence_regions(raw, source),
                )
            )
        diagnostic_complete = bool(result) and all(
            item.match_id in latest_diagnostic
            and latest_diagnostic[item.match_id].get("decision") != "pending"
            and not item.diagnostic_requires_reconfirmation
            for item in result
        )
        scoring_complete = bool(result) and all(
            item.match_id in latest_scoring for item in result
        )
        status = str(submission.get("status") or review.get("status") or "unknown")
        return StudentAnalysisReview(
            student_id=str(submission.get("student_id") or ""),
            submission_id=str(submission.get("submission_id") or ""),
            revision=str(submission.get("revision") or review.get("revision") or ""),
            status=status,
            status_zh=_STUDENT_STATUS_LABELS.get(status, "状态待刷新"),
            message_zh=(
                "本次候选的教师评分和诊断已逐项记录；仍不会自动写入长期学情。"
                if scoring_complete and diagnostic_complete
                else "评分已修订，请重新确认对应诊断；旧诊断不再用于推荐。"
                if any(item.diagnostic_requires_reconfirmation for item in result)
                else "AI 候选必须由教师逐项核对；教师分数默认留空。"
            ),
            items=tuple(result),
            candidate_blockers_zh=global_blockers,
            scoring_confirmed_count=len(latest_scoring),
            diagnostic_confirmed_count=sum(
                item.match_id in latest_diagnostic and not item.diagnostic_requires_reconfirmation
                for item in result
            ),
            review_complete=scoring_complete and diagnostic_complete,
        )

    def student_analysis_review(
        self, *, student_id: str, submission_id: str
    ) -> StudentAnalysisReview:
        manager = self._student_manager_instance()
        try:
            submission = manager.get_submission(student_id, submission_id)
            review = manager.get_review(student_id, submission_id)
            diagnostic = manager.get_diagnostic_review(student_id, submission_id)
            return self._student_review_projection(submission, review, diagnostic)
        except Exception as exc:
            raise self._as_student_error(exc, "学生分析候选暂时无法读取。") from exc

    def record_student_score(
        self,
        *,
        student_id: str,
        submission_id: str,
        expected_revision: str,
        match_id: str,
        teacher_score: float,
        reason: str,
    ) -> StudentAnalysisReview:
        manager = self._student_manager_instance()
        try:
            manager.append_scoring_decision(
                student_id,
                submission_id,
                {
                    "expected_revision": expected_revision,
                    "match_id": match_id,
                    "teacher_score": teacher_score,
                    "reason": reason,
                },
            )
            return self.student_analysis_review(
                student_id=student_id, submission_id=submission_id
            )
        except Exception as exc:
            raise self._as_student_error(
                exc, "教师评分未能记录，请检查分数和理由。"
            ) from exc

    def student_curriculum_sections(self) -> tuple[CurriculumSectionSummary, ...]:
        catalog = self.curriculum_catalog()
        result: list[CurriculumSectionSummary] = []
        for volume in catalog.get("volumes", []):
            if not isinstance(volume, Mapping):
                continue
            for chapter in volume.get("chapters", []):
                if not isinstance(chapter, Mapping):
                    continue
                for section in chapter.get("sections", []):
                    if not isinstance(section, Mapping):
                        continue
                    key = section.get("section_key")
                    label = section.get("display_label_zh")
                    if isinstance(key, str) and isinstance(label, str):
                        result.append(
                            CurriculumSectionSummary(
                                section_key=key,
                                display_label_zh=label,
                            )
                        )
        if not result:
            raise DesktopFacadeError(
                "curriculum_catalog_invalid", "当前教材目录没有可选章节。"
            )
        return tuple(result)

    def record_student_diagnosis(
        self,
        *,
        student_id: str,
        submission_id: str,
        expected_revision: str,
        match_id: str,
        scoring_decision_id: str,
        decision: str,
        result: str,
        primary_error_type: str | None,
        secondary_error_types: Sequence[str],
        curriculum_section_keys: Sequence[str],
        teacher_note: str,
    ) -> StudentAnalysisReview:
        manager = self._student_manager_instance()
        try:
            manager.append_diagnostic_decision(
                student_id,
                submission_id,
                {
                    "expected_revision": expected_revision,
                    "match_id": match_id,
                    "scoring_decision_id": scoring_decision_id,
                    "decision": decision,
                    "result": result,
                    "primary_error_type": primary_error_type,
                    "secondary_error_types": list(secondary_error_types),
                    "curriculum_section_keys": list(curriculum_section_keys),
                    "teacher_note": teacher_note,
                },
            )
            return self.student_analysis_review(
                student_id=student_id, submission_id=submission_id
            )
        except Exception as exc:
            raise self._as_student_error(
                exc, "教师诊断未能记录，请检查结果、错误类型和教材章节。"
            ) from exc

    def student_practice_preview(
        self, *, student_id: str, submission_id: str
    ) -> StudentPracticePreview:
        """Recommend complete themes from current teacher-reviewed evidence."""
        try:
            with read_cancel_scope(self._reader_stop_event):
                return self._student_practice.preview(
                    student_id=student_id, submission_id=submission_id
                )
        except (DesktopFacadeError, ReadCancelled):
            raise
        except StudentPracticeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except Exception as exc:
            raise self._as_student_error(
                exc, "本次练习推荐暂时无法读取，请确认评分和教材章节后重试。"
            ) from exc

    def student_practice_theme_detail(
        self, preview: StudentPracticePreview, candidate_key: str
    ) -> LibraryThemeDetail:
        """Open the complete, snapshot-bound theme before teacher selection."""
        try:
            with read_cancel_scope(self._reader_stop_event):
                return self._student_practice.theme_detail(preview, candidate_key)
        except (DesktopFacadeError, ReadCancelled):
            raise
        except StudentPracticeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except Exception as exc:
            raise self._as_student_error(
                exc, "推荐题目暂时无法预览，请刷新推荐后重试。"
            ) from exc

    def add_student_practice_to_basket(
        self, preview: StudentPracticePreview, candidate_key: str
    ) -> int:
        """Add only a previously opened, still-current complete theme."""
        try:
            with read_cancel_scope(self._reader_stop_event):
                return self._student_practice.add_to_basket(preview, candidate_key)
        except (DesktopFacadeError, ReadCancelled):
            raise
        except StudentPracticeError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except Exception as exc:
            raise self._as_student_error(
                exc, "推荐题目尚未加入题篮，请刷新并重新预览后重试。"
            ) from exc

    def create_student_analysis_draft(
        self, *, student_alias: str, files: list[str | Path]
    ) -> DraftReceipt:
        """Legacy local descriptor kept for old callers.

        The native 0.1.6 page uses the managed methods above; this descriptor
        is never treated as consent, a submission, or a visual candidate.
        """
        alias = student_alias.strip()
        if not alias:
            raise DesktopFacadeError("student_alias_required", "请填写匿名学生编号。")
        descriptors = self._file_descriptors(files)
        saved_at = utc_now()
        draft_id = "student-" + uuid.uuid4().hex
        ready = self.has_visual_profile()
        payload = {
            "kind": "student_visual_analysis",
            "student_alias": alias,
            "files": descriptors,
            "status": "awaiting_teacher_confirmation"
            if ready
            else "awaiting_visual_profile",
            "created_at": saved_at,
        }
        self._state.save_draft(draft_id, payload)
        return DraftReceipt(
            draft_id=draft_id,
            kind="student_visual_analysis",
            saved_at=saved_at,
            state=payload["status"],
            message_zh=(
                "分析草稿已保存；确认页面与学生对应关系后再创建视觉候选。"
                if ready
                else "分析草稿已保存；请先配置视觉模型，当前不会判定学生错误。"
            ),
        )
