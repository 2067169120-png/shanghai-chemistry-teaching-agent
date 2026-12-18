"""Prompt blueprints, evidence, draft generation and teacher review."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from typing import Any, Literal

from ..desktop_state import utc_now
from .contracts import (
    CurriculumSectionSummary,
    DesktopFacadeError,
    _error_code,
)


class BlueprintOperations:
    """Prompt blueprints, evidence, draft generation and teacher review."""

    def prompt_handout_references(self) -> list[dict[str, Any]]:
        from ..desktop_handout_prompt_reference import reference_options

        return reference_options(self._state)

    def compile_prompt_blueprint(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Compile local textbook evidence into a prompt without provider access."""
        from ..desktop_handout_prompt_reference import compile_handout_reference
        from ..desktop_prompt_blueprint import compile_preview

        sections = self.prompt_curriculum_sections()
        preview = compile_preview(
            self.paths.workspace_root,
            payload,
            {section.section_key: section.display_label_zh for section in sections},
            handout_loader=lambda selection: compile_handout_reference(
                self._handout_candidates(), selection
            ),
        )
        preview["preview_id"] = "BLUEPRINT-" + uuid.uuid4().hex
        self._state.save_draft(
            preview["preview_id"],
            {
                "kind": "textbook_prompt_blueprint",
                "preview": preview,
                "status": "previewed",
                "created_at": utc_now(),
                "input": dict(payload),
            },
        )
        return preview

    def prompt_blueprint_history(self) -> tuple[dict[str, Any], ...]:
        records = [
            item
            for item in self._state.snapshot()["drafts"].values()
            if isinstance(item, dict)
            and item.get("kind") == "textbook_prompt_blueprint"
            and item.get("status") == "completed"
        ]
        return tuple(
            sorted(
                records, key=lambda item: str(item.get("created_at", "")), reverse=True
            )[:20]
        )

    def generate_prompt_blueprint(
        self,
        preview_id: str,
        profile_id: str,
        expected_profile_revision: str,
        *,
        teacher_confirmed: Literal[True],
        should_cancel: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Run once against the saved preview; no arbitrary prompt from the UI."""
        from ..desktop_blueprint_generation import (
            BlueprintGenerationError,
            generate_blueprint,
        )

        if teacher_confirmed is not True:
            raise DesktopFacadeError(
                "teacher_confirmation_required", "生成蓝图前需要确认文字出站。"
            )
        cancelled = should_cancel or (lambda: False)
        if cancelled():
            raise DesktopFacadeError("blueprint_cancelled", "已停止生成蓝图。")
        if not self._blueprint_generation_lock.acquire(blocking=False):
            raise DesktopFacadeError(
                "blueprint_busy", "已有一个蓝图正在生成，请等待完成或先停止。"
            )
        record = None
        try:
            record = self._state.snapshot()["drafts"].get(preview_id)
            if (
                not isinstance(record, dict)
                or record.get("kind") != "textbook_prompt_blueprint"
            ):
                raise DesktopFacadeError(
                    "blueprint_preview_missing", "找不到已编译的提示，请重新编译。"
                )
            if record.get("status") == "completed":
                if "error_code" in record or "response_summary" in record:
                    record.pop("error_code", None)
                    record.pop("response_summary", None)
                    self._state.save_draft(preview_id, record)
                return record["result"]
            if record.get("status") == "running":
                raise DesktopFacadeError(
                    "blueprint_interrupted",
                    "上次生成未正常结束，请重新编译并确认后再试。",
                )
            profile = self._preparation_profile(profile_id, expected_profile_revision)
            if cancelled():
                raise DesktopFacadeError("blueprint_cancelled", "已停止生成蓝图。")
            record.update(
                status="running",
                profile_id=profile_id,
                profile_revision=expected_profile_revision,
            )
            self._state.save_draft(preview_id, record)
            try:
                with self._providers.borrow_invocation_context(
                    profile_id, expected_revision=expected_profile_revision
                ) as context:
                    generated = generate_blueprint(
                        context,
                        record["preview"],
                        transport=self._blueprint_transport,
                        should_cancel=cancelled,
                    )
                generated.update(
                    preview_id=preview_id,
                    title=record["preview"]["title"],
                    profile_id=profile_id,
                    profile_revision=expected_profile_revision,
                    model_id=profile.model_id,
                    created_at=utc_now(),
                )
                record.update(status="completed", result=generated)
                record.pop("error_code", None)
                record.pop("response_summary", None)
                self._state.save_draft(preview_id, record)
                return generated
            except Exception as exc:
                stopped = (
                    cancelled() or getattr(exc, "code", "") == "blueprint_cancelled"
                )
                record["status"] = "cancelled" if stopped else "failed"
                record["error_code"] = _error_code(exc)
                if isinstance(exc, BlueprintGenerationError):
                    record["response_summary"] = exc.response_summary
                self._state.save_draft(preview_id, record)
                if isinstance(exc, BlueprintGenerationError):
                    raise DesktopFacadeError(exc.code, exc.message_zh) from exc
                raise DesktopFacadeError(
                    "blueprint_generation_failed",
                    "蓝图未完成或未能保存，请检查设置后重试。",
                ) from exc
        finally:
            self._blueprint_generation_lock.release()

    def prompt_blueprint_draft_sources(self, preview_id: str) -> list[dict[str, Any]]:
        from ..desktop_blueprint_drafts import BlueprintDraftService

        return BlueprintDraftService(self._state).sources(preview_id)

    def _blueprint_handout_evidence(self, preview_id: str, evidence_id: str):
        from ..desktop_blueprint_drafts import BlueprintDraftService

        binding = BlueprintDraftService(self._state).handout_binding(
            preview_id, evidence_id
        )
        service = self._handout_candidates()
        item = service.detail(binding["key"])
        if (
            item["revision"] != binding["revision"]
            or item["source_document"] != binding["source_document"]
            or item["editable_source"] != binding["editable_source"]
        ):
            raise DesktopFacadeError(
                "blueprint_evidence_source_changed",
                "讲义来源已更新，不能用新原页替代这份蓝图的旧依据。已保存的资料文字仍可查看；请重新选择讲义并编译新蓝图。",
            )
        return service, item, binding

    def prompt_blueprint_evidence_pages(
        self, preview_id: str, evidence_id: str
    ) -> list[dict[str, Any]]:
        _service, item, binding = self._blueprint_handout_evidence(
            preview_id, evidence_id
        )
        roles = ("question", "answer") if binding["include_answers"] else ("question",)
        return [
            {
                "role": role,
                "index": index,
                "caption": f"{evidence_id} · 原第 {item['printed_number']} 题 · {'题面' if role == 'question' else '非官方答案'}第 {page['page']} 页",
            }
            for role in roles
            for index, page in enumerate(item.get(role + "_pages", []))
        ]

    def prompt_blueprint_evidence_page(
        self, preview_id: str, evidence_id: str, role: str, index: int
    ) -> bytes:
        service, item, binding = self._blueprint_handout_evidence(
            preview_id, evidence_id
        )
        if role not in ("question", "answer") or (
            role == "answer" and not binding["include_answers"]
        ):
            raise DesktopFacadeError(
                "blueprint_evidence_role_unavailable", "这份蓝图未引用所选类型的原页。"
            )
        return service.page_bytes(item["key"], binding["revision"], role, index)

    def save_prompt_blueprint_draft(
        self,
        preview_id: str,
        source_id: str,
        expected_revision: str,
        candidate: Mapping[str, Any],
        *,
        note: str = "",
    ) -> dict[str, Any]:
        from ..desktop_blueprint_drafts import BlueprintDraftService

        return BlueprintDraftService(self._state).save(
            preview_id,
            source_id,
            expected_revision,
            candidate,
            note,
        )

    def prompt_blueprint_reviews(
        self,
        preview_id: str,
        source_revision: str,
        *,
        source_draft_id: str | None = None,
    ) -> list[dict[str, Any]]:
        from ..desktop_blueprint_review import REVIEW_KIND

        return sorted(
            (
                record
                for record in self._state.snapshot()["drafts"].values()
                if isinstance(record, dict)
                and record.get("kind") == REVIEW_KIND
                and record.get("preview_id") == preview_id
                and record.get("source_candidate_revision") == source_revision
                and record.get("source_draft_id") == source_draft_id
                and (
                    record.get("status") == "completed"
                    or record.get("diagnosis_result")
                )
            ),
            key=lambda record: record.get("created_at", ""),
            reverse=True,
        )[:20]

    def review_prompt_blueprint(
        self,
        preview_id: str,
        source_revision: str,
        profile_id: str,
        expected_profile_revision: str,
        *,
        teacher_confirmed: Literal[True],
        focus: str = "",
        should_cancel: Callable[[], bool] | None = None,
        resume_review_id: str | None = None,
        on_progress: Callable[[Any], None] | None = None,
        source_draft_id: str | None = None,
    ) -> dict[str, Any]:
        """Append a separately confirmed review; never overwrite the original."""
        from ..desktop_blueprint_drafts import (
            DRAFT_KIND,
            BlueprintDraftError,
            BlueprintDraftService,
        )
        from ..desktop_blueprint_generation import BlueprintGenerationError
        from ..desktop_blueprint_review import (
            REVIEW_KIND,
            candidate_revision,
            review_blueprint,
            review_prompt,
            validate_diagnosis,
        )

        if teacher_confirmed is not True:
            raise DesktopFacadeError(
                "teacher_confirmation_required", "审校前需要确认文字出站与模型费用。"
            )
        cancelled = should_cancel or (lambda: False)
        if cancelled():
            raise DesktopFacadeError("blueprint_cancelled", "已停止审校。")
        if not self._blueprint_generation_lock.acquire(blocking=False):
            raise DesktopFacadeError(
                "blueprint_busy", "已有蓝图生成或审校正在进行，请等待或先停止。"
            )
        record = None
        try:
            source = self._state.snapshot()["drafts"].get(preview_id)
            if (
                not isinstance(source, dict)
                or source.get("kind") != "textbook_prompt_blueprint"
                or source.get("status") != "completed"
            ):
                raise DesktopFacadeError(
                    "blueprint_review_source_missing",
                    "请先生成蓝图或打开已保存的原始蓝图。",
                )
            original = source["result"]["candidate"]
            root_revision = candidate_revision(original)
            if source_draft_id is not None:
                try:
                    selected = BlueprintDraftService(self._state).load_source(
                        preview_id,
                        source_draft_id,
                        source_revision,
                    )
                except BlueprintDraftError as exc:
                    raise DesktopFacadeError(exc.code, exc.message_zh) from exc
                if (
                    selected["source_kind"] != DRAFT_KIND
                    or selected["root_revision"] != root_revision
                ):
                    raise DesktopFacadeError(
                        "blueprint_review_source_invalid",
                        "请选择当前蓝图下已保存的教师草稿。",
                    )
                original = selected["candidate"]
            if candidate_revision(original) != source_revision:
                raise DesktopFacadeError(
                    "blueprint_review_source_changed",
                    "待审稿已变化，请重新打开后审校。",
                )
            # Validate source and focus before borrowing a credential or writing a run.
            review_prompt(
                source["preview"],
                original,
                focus,
                teacher_request=source.get("input", {}),
            )
            checkpoint = None
            if resume_review_id is not None:
                checkpoint = self._state.snapshot()["drafts"].get(resume_review_id)
                if (
                    not isinstance(checkpoint, dict)
                    or checkpoint.get("kind") != REVIEW_KIND
                    or checkpoint.get("preview_id") != preview_id
                    or checkpoint.get("source_candidate_revision") != source_revision
                    or checkpoint.get("source_draft_id") != source_draft_id
                    or (
                        source_draft_id is not None
                        and checkpoint.get("root_candidate_revision") != root_revision
                    )
                    or checkpoint.get("focus") != focus
                ):
                    raise DesktopFacadeError(
                        "blueprint_review_checkpoint_invalid",
                        "续接记录与原稿或关注点不一致，请重新选择记录。",
                    )
                if checkpoint.get("status") == "completed":
                    return checkpoint["result"]
                diagnosis = checkpoint.get("diagnosis_result")
                if (
                    not isinstance(diagnosis, dict)
                    or diagnosis.get("result_kind") != "blueprint_diagnosis"
                    or diagnosis.get("source_candidate_revision") != source_revision
                    or diagnosis.get("focus") != focus
                ):
                    raise DesktopFacadeError(
                        "blueprint_review_checkpoint_invalid",
                        "没有可续接的完整诊断，请重新审校。",
                    )
                validate_diagnosis(
                    diagnosis.get("candidate"), source["preview"], original
                )
            profile = self._preparation_profile(profile_id, expected_profile_revision)
            if cancelled():
                raise DesktopFacadeError("blueprint_cancelled", "已停止审校。")
            review_id = resume_review_id or "BLUEPRINT-REVIEW-" + uuid.uuid4().hex
            record = checkpoint or {
                "kind": REVIEW_KIND,
                "review_id": review_id,
                "preview_id": preview_id,
                "source_candidate_revision": source_revision,
                "focus": focus,
                "source_draft_id": source_draft_id,
                "root_candidate_revision": root_revision,
                "profile_id": profile_id,
                "profile_revision": expected_profile_revision,
                "status": "running",
                "created_at": utc_now(),
            }
            record.update(
                status="running", stage="revision" if checkpoint else "diagnosis"
            )
            record.pop("error_code", None)
            record.pop("response_summary", None)
            record.setdefault("attempts", []).append(
                {
                    "started_at": utc_now(),
                    "stage": record["stage"],
                    "profile_id": profile_id,
                    "profile_revision": expected_profile_revision,
                }
            )
            self._state.save_draft(review_id, record)

            def save_diagnosis(diagnosis_result):
                diagnosis_result.update(
                    profile_id=profile_id,
                    profile_revision=expected_profile_revision,
                    model_id=profile.model_id,
                )
                record.update(diagnosis_result=diagnosis_result, stage="revision")
                self._state.save_draft(review_id, record)
                if on_progress is not None:
                    on_progress(
                        {
                            "stage": "revision",
                            "review_id": review_id,
                            "diagnosis_report": diagnosis_result["candidate"],
                        }
                    )

            if on_progress is not None:
                on_progress(
                    {
                        "stage": record["stage"],
                        "review_id": review_id,
                        "diagnosis_report": (record.get("diagnosis_result") or {}).get(
                            "candidate"
                        ),
                    }
                )
            with self._providers.borrow_invocation_context(
                profile_id, expected_revision=expected_profile_revision
            ) as context:
                result = review_blueprint(
                    context,
                    source["preview"],
                    original,
                    focus=focus,
                    teacher_request=source.get("input", {}),
                    diagnosis_result=record.get("diagnosis_result"),
                    on_diagnosis=save_diagnosis,
                    transport=self._blueprint_review_transport,
                    should_cancel=cancelled,
                )
            if cancelled():
                raise DesktopFacadeError("blueprint_cancelled", "已停止审校。")
            result.update(
                review_id=review_id,
                preview_id=preview_id,
                model_id=profile.model_id,
                source_draft_id=source_draft_id,
                root_candidate_revision=root_revision,
                created_at=utc_now(),
                title=source["preview"]["title"],
            )
            record["attempts"][-1].update(status="completed", finished_at=utc_now())
            record.update(status="completed", stage="completed", result=result)
            self._state.save_draft(review_id, record)
            return result
        except Exception as exc:
            if record is not None:
                record.pop("result", None)
                record.update(
                    status="cancelled"
                    if cancelled() or getattr(exc, "code", "") == "blueprint_cancelled"
                    else "failed",
                    error_code=_error_code(exc),
                )
                if isinstance(exc, BlueprintGenerationError):
                    record["response_summary"] = exc.response_summary
                if record.get("attempts"):
                    record["attempts"][-1].update(
                        status=record["status"],
                        finished_at=utc_now(),
                        failed_stage=record["stage"],
                        error_code=_error_code(exc),
                        response_summary=record.get("response_summary", {}),
                    )
                self._state.save_draft(record["review_id"], record)
            if isinstance(exc, DesktopFacadeError):
                raise
            if isinstance(exc, BlueprintGenerationError):
                raise DesktopFacadeError(exc.code, exc.message_zh) from exc
            raise DesktopFacadeError(
                "blueprint_review_failed", "审校未完成或未能保存，原蓝图未修改。"
            ) from exc
        finally:
            self._blueprint_generation_lock.release()

    def prompt_curriculum_sections(self) -> tuple[CurriculumSectionSummary, ...]:
        """Show the full textbook hierarchy so repeated section numbers are unambiguous."""
        catalog = self.curriculum_catalog()
        result: list[CurriculumSectionSummary] = []
        for volume in catalog.get("volumes", []):
            for chapter in volume.get("chapters", []):
                for section in chapter.get("sections", []):
                    key = section.get("section_key")
                    label = section.get("display_label_zh")
                    if isinstance(key, str) and isinstance(label, str):
                        result.append(
                            CurriculumSectionSummary(
                                section_key=key,
                                display_label_zh=" / ".join(
                                    filter(
                                        None,
                                        (
                                            volume.get("volume_title"),
                                            chapter.get("chapter_title"),
                                            label,
                                        ),
                                    )
                                ),
                            )
                        )
        if not result:
            raise DesktopFacadeError(
                "curriculum_catalog_invalid", "当前教材目录没有可选章节。"
            )
        return tuple(result)
