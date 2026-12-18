"""Lesson preparation, teaching resources and classroom outputs."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal

from ..desktop_library import LibraryImage
from ..desktop_preparation import DesktopPreparationError, DesktopPreparationManager
from ..desktop_preparation_provider import StructuredPreparationProvider
from ..desktop_state import utc_now
from ..reader_cancellation import ReadCancelled
from .contracts import (
    _SAFE_ERROR_CODE,
    DesktopFacadeError,
    DraftReceipt,
    PreparationAvailability,
    PreparationTaskSummary,
    ProviderProfileSummary,
)


class PreparationOperations:
    """Lesson preparation, teaching resources and classroom outputs."""

    def _preparation_manager_instance(self) -> Any:
        """Return the single synchronous preparation manager for this facade."""

        with self._preparation_lock:
            if self._preparation_manager is not None:
                return self._preparation_manager
            try:
                from ..desktop_preparation_renderer import NativePreparationRenderer

                renderer = self._preparation_renderer or NativePreparationRenderer()
                self._preparation_manager = DesktopPreparationManager(
                    self.paths.task_root / "preparation-v1",
                    renderer,
                )
            except Exception as exc:
                raise DesktopFacadeError(
                    "preparation_renderer_unavailable",
                    "本机备课文件生成环境暂时不可用；仍可离线保存草稿。",
                ) from exc
            return self._preparation_manager

    @staticmethod
    def _preparation_summary(value: Mapping[str, Any]) -> PreparationTaskSummary:
        if not isinstance(value, Mapping):
            raise DesktopFacadeError(
                "preparation_task_invalid", "备课任务状态格式不正确。"
            )
        task_id = value.get("task_id")
        status = value.get("status")
        topic = value.get("topic")
        artifact_mode = value.get("artifact_mode")
        created_at = value.get("created_at")
        updated_at = value.get("updated_at")
        if (
            not isinstance(task_id, str)
            or not task_id
            or not isinstance(status, str)
            or status
            not in {
                "prepared",
                "running",
                "cancel_requested",
                "completed",
                "failed",
                "cancelled",
            }
            or not isinstance(topic, str)
            or not topic
            or artifact_mode not in {"ppt", "lesson_plan", "linked_bundle", "joint"}
            or not isinstance(created_at, str)
            or not isinstance(updated_at, str)
            or value.get("candidate_only") is not True
            or value.get("teacher_review_required") is not True
            or value.get("publication_allowed") is not False
        ):
            raise DesktopFacadeError(
                "preparation_task_invalid", "备课任务状态格式不正确。"
            )
        progress = value.get("progress")
        raw_percent = progress.get("percent") if isinstance(progress, Mapping) else 0
        percent = max(0, min(100, raw_percent if type(raw_percent) is int else 0))
        message = progress.get("message_zh") if isinstance(progress, Mapping) else None
        if not isinstance(message, str) or not message.strip():
            message = {
                "prepared": "备课请求已准备，可开始生成个人备课候选。",
                "running": "正在生成个人备课候选。",
                "cancel_requested": "正在安全停止备课任务。",
                "completed": "个人备课候选已生成，使用前仍需教师复核。",
                "failed": "备课候选未能生成，可检查设置后重试。",
                "cancelled": "备课任务已停止。",
            }.get(status, "备课任务状态已更新。")
        artifacts = value.get("artifacts")
        artifact_ids: list[str] = []
        if isinstance(artifacts, Sequence) and not isinstance(
            artifacts, (str, bytes, bytearray)
        ):
            for row in artifacts:
                artifact_id = (
                    row.get("artifact_id") if isinstance(row, Mapping) else None
                )
                if isinstance(artifact_id, str) and artifact_id not in artifact_ids:
                    artifact_ids.append(artifact_id)
        error = value.get("error")
        retryable = bool(
            status == "cancelled"
            or (
                isinstance(error, Mapping)
                and error.get("retryable") is True
                and status == "failed"
            )
        )
        slide_count = value.get("slide_count")
        source_kind = (
            value.get("source_kind")
            if value.get("source_kind") in {"teacher_revision"}
            else None
        )
        return PreparationTaskSummary(
            task_id=task_id,
            status=status,
            title_zh=topic,
            output_kind=(
                "joint" if artifact_mode == "linked_bundle" else artifact_mode
            ),
            created_at=created_at,
            updated_at=updated_at,
            progress_percent=(
                100 if status in {"completed", "failed", "cancelled"} else percent
            ),
            message_zh=message.strip(),
            artifact_ids=tuple(artifact_ids),
            slide_count=(
                slide_count if type(slide_count) is int and slide_count >= 0 else 0
            ),
            retryable=retryable,
            source_kind=source_kind,
            returned_candidate_available=(
                value.get("returned_candidate_available") is True
            ),
        )

    @staticmethod
    def _as_preparation_error(
        error: BaseException, fallback_message: str
    ) -> DesktopFacadeError:
        code = getattr(error, "code", None)
        if not isinstance(code, str) or _SAFE_ERROR_CODE.fullmatch(code) is None:
            code = "preparation_failed"
        message = getattr(error, "message_zh", None)
        if not isinstance(message, str) or not message.strip():
            message = fallback_message
        return DesktopFacadeError(code, message.strip())

    def preparation_profiles(self) -> tuple[ProviderProfileSummary, ...]:
        """Profiles capable of the text + strict-JSON preparation call."""

        profiles: list[ProviderProfileSummary] = []
        if not callable(getattr(self._providers, "borrow_invocation_context", None)):
            return ()
        for value in self._providers.list_metadata():
            if not isinstance(value, Mapping):
                continue
            profile = self._profile_summary(value)
            allowed_data_classes = value.get("allowed_data_classes")
            if (
                profile.key_saved
                and {"text", "structured_output"}.issubset(profile.capabilities)
                and isinstance(allowed_data_classes, list)
                and "question_text_redacted" in allowed_data_classes
            ):
                profiles.append(profile)
        return tuple(profiles)

    def _preparation_profile(
        self, profile_id: str, expected_revision: str
    ) -> ProviderProfileSummary:
        if not isinstance(profile_id, str) or not profile_id:
            raise DesktopFacadeError(
                "preparation_profile_missing", "请选择已配置的备课生成模型。"
            )
        if not isinstance(expected_revision, str) or not expected_revision:
            raise DesktopFacadeError(
                "preparation_profile_revision_invalid", "模型配置版本不正确。"
            )
        try:
            value = next(
                (
                    item
                    for item in self._providers.list_metadata()
                    if item.get("profile_id") == profile_id
                ),
                None,
            )
        except Exception as exc:
            raise DesktopFacadeError(
                "preparation_profile_unavailable", "备课生成模型暂时无法读取。"
            ) from exc
        if not isinstance(value, Mapping):
            raise DesktopFacadeError(
                "preparation_profile_missing", "尚未配置可用的备课生成模型。"
            )
        profile = self._profile_summary(value)
        allowed_data_classes = value.get("allowed_data_classes")
        if profile.revision != expected_revision:
            raise DesktopFacadeError(
                "preparation_profile_stale", "模型配置已变化，请刷新后重新确认。"
            )
        if not profile.key_saved or not {
            "text",
            "structured_output",
        }.issubset(profile.capabilities):
            raise DesktopFacadeError(
                "preparation_profile_missing",
                "该模型尚未配置可用 Key 或结构化文字输出能力。",
            )
        if not (
            isinstance(allowed_data_classes, list)
            and "question_text_redacted" in allowed_data_classes
        ):
            raise DesktopFacadeError(
                "preparation_data_policy_not_allowed",
                "该模型配置尚未允许发送本页教师备课文字。",
            )
        if not callable(getattr(self._providers, "borrow_invocation_context", None)):
            raise DesktopFacadeError(
                "preparation_profile_unavailable", "备课生成模型暂时无法调用。"
            )
        return profile

    def preparation_word_preview(self, path: str) -> dict[str, Any]:
        from ..desktop_preparation_sources import PreparationSourcesService

        return PreparationSourcesService(self.paths.workspace_root).word_preview(path)

    def preparation_concept_options(self, query: str = "") -> list[dict[str, Any]]:
        from ..desktop_preparation_sources import PreparationSourcesService

        return PreparationSourcesService(self.paths.workspace_root).concept_options(
            query
        )

    def preparation_textbook_source(
        self, concept_id: str, revision: str
    ) -> dict[str, Any]:
        from ..desktop_preparation_sources import PreparationSourcesService

        return PreparationSourcesService(self.paths.workspace_root).textbook_source(
            concept_id, revision
        )

    def preparation_textbook_section_source(
        self, concept_id: str, revision: str
    ) -> dict[str, Any]:
        from ..desktop_preparation_sources import PreparationSourcesService

        return PreparationSourcesService(self.paths.workspace_root).textbook_section_source(
            concept_id, revision
        )

    def textbook_bookshelf(self) -> dict[str, Any]:
        from ..desktop_preparation_sources import PreparationSourceError
        from ..desktop_textbook_bookshelf import (
            TextbookBookshelfError,
            TextbookBookshelfService,
        )

        try:
            snapshot = TextbookBookshelfService(self.paths.workspace_root).snapshot()
        except TextbookBookshelfError as exc:
            snapshot = {"volumes": [], "sections": [], "concepts": [], "assets": [],
                        "unmapped_concept_count": 0, "notices": [exc.message_zh]}
        try:
            snapshot["local_books"] = self.personal_textbook_study().books() if getattr(self, '_state', None) is not None else []
        except PreparationSourceError as exc:
            snapshot["local_books"] = []
            snapshot["notices"].append(exc.message_zh)
        return snapshot

    def textbook_reference_index(self):
        from ..desktop_textbook_index import TextbookIndex

        return TextbookIndex(self.paths.workspace_root)

    def textbook_index_source(self, identity, revision, *, selected_file=None):
        # Re-load the small catalogue so a dialog cannot authorize an original
        # against a reference which changed after the selection.
        return self.textbook_reference_index().read(
            identity, revision, selected_file=selected_file, personal=self.textbook_workspace(),
        )

    def textbook_workspace(self):
        from ..desktop_textbook_workspace import TextbookWorkspaceService
        return TextbookWorkspaceService(self.paths, self._state)

    def textbook_reading_positions(self):
        from ..desktop_textbook_reading_positions import TextbookReadingPositions
        state = getattr(self, '_state', None)
        return TextbookReadingPositions(state) if state is not None else None

    def personal_textbook_study(self):
        from ..desktop_textbook_personal_study import PersonalTextbookStudyService
        return PersonalTextbookStudyService(self.textbook_workspace())

    def personal_textbook_source(self, selection, *, section_id=None, study_revision=None):
        return self.personal_textbook_study().read(
            selection, section_id=section_id, study_revision=study_revision)

    def personal_textbook_search(self, selection, query, **options):
        from ..desktop_personal_textbook_search import PersonalTextbookSearchService
        return PersonalTextbookSearchService(self).search(selection, query, **options)

    def textbook_question_context(self, request):
        from ..desktop_textbook_question_context import TextbookQuestionContextService
        personal = self.personal_textbook_study() if isinstance(request, dict) and request.get('mode') == 'personal' else None
        return TextbookQuestionContextService(self.paths.workspace_root, personal).resolve(request)

    def validate_textbook_question_context(self, context):
        from ..desktop_textbook_question_context import TextbookQuestionContextService
        personal = self.personal_textbook_study() if isinstance(context, dict) and context.get('entry_origin') == 'personal_textbook' else None
        return TextbookQuestionContextService(self.paths.workspace_root, personal).validate(context)

    def personal_textbook_reference(self, selection, study_revision, notes):
        return self.personal_textbook_study().reference(selection, study_revision, notes)

    def personal_textbook_knowledge(self):
        from ..desktop_personal_textbook_knowledge import (
            PersonalTextbookKnowledgeService,
        )
        return PersonalTextbookKnowledgeService(self.textbook_workspace())

    def personal_textbook_knowledge_generate(self, selection, study_revision, section_id,
            pdf_start, pdf_end, *, profile_id, profile_revision, send_confirmed=False):
        from ..desktop_preparation_sources import PreparationSourceError
        from ..desktop_textbook_knowledge_provider import generate_knowledge
        if send_confirmed is not True:
            raise PreparationSourceError('请先确认将所选教材原页发送给指定模型。')
        profile = self._preparation_profile(profile_id, profile_revision)
        metadata = next((row for row in self._providers.list_metadata() if row.get('profile_id') == profile_id), None)
        if metadata is None:
            raise PreparationSourceError('模型配置已变化，请重新选择并确认。')
        if ('vision' not in profile.capabilities
                or 'source_page_image' not in metadata.get('allowed_data_classes', [])):
            raise PreparationSourceError('该模型未启用视觉能力或未允许发送资料原页，请到模型设置核对。')
        service = self.personal_textbook_knowledge()
        prepared = service.prepare(selection, study_revision, section_id, pdf_start, pdf_end)
        with self._providers.borrow_invocation_context(profile_id, expected_revision=profile_revision) as context:
            decoded = generate_knowledge(context, prepared, transport=getattr(self, '_preparation_transport', None))
        return service.create(prepared, decoded, 'model_visual')

    def export_textbook_bundle(self, destination):
        from ..desktop_preparation_sources import PreparationSourceError
        try:
            return self.textbook_workspace().export_bundle(destination)
        except FileExistsError as exc:
            raise PreparationSourceError("目标文件已存在，请选择新文件名；未覆盖旧备份。") from exc
        except OSError as exc:
            raise PreparationSourceError("个人教材备份无法保存，请检查所选位置；原件保留。") from exc

    def textbook_bookshelf_section_source(
        self, section_key: str, revision: str
    ) -> dict[str, Any]:
        from ..desktop_textbook_bookshelf import TextbookBookshelfService

        return TextbookBookshelfService(self.paths.workspace_root).section_source(
            section_key, revision
        )

    def textbook_bookshelf_supplement_source(self, supplement_node_key: str, revision: str) -> dict[str, Any]:
        from ..desktop_textbook_bookshelf import TextbookBookshelfService

        return TextbookBookshelfService(self.paths.workspace_root).supplement_source(supplement_node_key, revision)

    def textbook_reading_reference(self, notes, *, concepts=None, textbook_excerpts=None):
        from ..desktop_textbook_bookshelf import TextbookBookshelfService

        return TextbookBookshelfService(self.paths.workspace_root).reading_reference(
            notes, concepts=concepts, textbook_excerpts=textbook_excerpts)

    def preparation_textbook_asset_options(self, query: str = "") -> dict[str, Any]:
        from ..desktop_textbook_asset_catalog import TextbookAssetCatalogService

        return TextbookAssetCatalogService(self.paths.workspace_root).options(query)

    def preparation_textbook_asset_source(
        self, visual_asset_id: str, revision: str
    ) -> dict[str, Any]:
        from ..desktop_textbook_asset_catalog import TextbookAssetCatalogService

        return TextbookAssetCatalogService(self.paths.workspace_root).source(
            visual_asset_id, revision
        )

    def preparation_source_reference(
        self,
        word_path: str | None,
        word_sha256: str | None,
        block_start: int,
        block_end: int,
        concepts: list[dict[str, str]],
        *,
        textbook_excerpts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        from ..desktop_preparation_sources import PreparationSourcesService

        return PreparationSourcesService(self.paths.workspace_root).reference(
            word_path,
            word_sha256,
            block_start,
            block_end,
            concepts,
            textbook_excerpts=textbook_excerpts,
        )

    def preparation_blueprint_options(self) -> list[dict[str, Any]]:
        from ..desktop_blueprint_preparation import BlueprintPreparationService

        return BlueprintPreparationService(self._state).options()

    def preparation_draft_options(self) -> list[dict[str, Any]]:
        from ..desktop_preparation_drafts import PreparationDraftService

        return PreparationDraftService(self._state).options()

    def preparation_draft_option(self, draft_id: str) -> dict[str, Any]:
        from ..desktop_preparation_drafts import PreparationDraftService
        return PreparationDraftService(self._state).option(draft_id)

    def search_preparation_drafts(self, *, query: str = "", offset: int = 0, limit: int | None = 50, include_hidden: bool = False) -> dict[str, Any]:
        from ..desktop_preparation_drafts import PreparationDraftService
        return PreparationDraftService(self._state).search(query=query, offset=offset, limit=limit, include_hidden=include_hidden)

    def search_preparation_work(self, *, query: str = "", kind: str = "all", order: str = "newest",
                                offset: int = 0, limit: int = 25, shelf: str = "current") -> dict[str, Any]:
        from ..desktop_work_search import search_preparation_work
        return search_preparation_work(self, query=query, kind=kind, order=order, offset=offset, limit=limit, shelf=shelf)

    def organize_preparation_work(self, kind: str, identity: str, action: str, *,
                                  expected_source: str, expected_organization: str,
                                  title: str | None = None) -> dict[str, Any]:
        from ..desktop_work_organization import change_work
        kwargs = dict(expected_source=expected_source, expected_organization=expected_organization, title=title)
        if kind == "task":
            manager = self._preparation_manager_instance()
            # Same lock/order as task transitions; no task can start midway through this change.
            with manager._lock:
                return change_work(self._state, kind, identity, action, task_reader=lambda key:
                    self._preparation_summary(manager.get_task(key)), **kwargs)
        return change_work(self._state, kind, identity, action, **kwargs)

    def resolve_preparation_work(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Recheck the displayed identity just before opening; never change its shelf."""
        from ..desktop_preparation_drafts import PreparationDraftService
        from ..desktop_work_organization import (
            WorkOrganizationError,
            presentation,
            revision,
        )
        kind, identity = record["kind"], record["id"]
        if kind == "draft":
            option = PreparationDraftService(self._state).option(identity)
            view = option
            value = option
        else:
            manager = self._preparation_manager_instance()
            with manager._lock:
                value = self._preparation_summary(manager.get_task(identity))
                view = presentation(self._state.snapshot(), kind, identity, value.title_zh, revision(value), value.status)
        if view["shelf"] == "trash":
            raise WorkOrganizationError("作品在回收站中，请先还原后打开。")
        if any(view[field] != record.get(field) for field in ("source_revision", "organization_revision")):
            raise WorkOrganizationError("作品已变化，请刷新后重选；当前编辑未改变。")
        return {**record, **view, "value": value}

    def search_preparation_tasks(self, *, query: str = "") -> dict[str, Any]:
        result = self._preparation_manager_instance().search_tasks(query=query, limit=None)
        return {**result, "items": tuple(self._preparation_summary(value) for value in result["items"])}

    def load_preparation_draft(
        self, draft_id: str, expected_revision: str
    ) -> dict[str, Any]:
        from ..desktop_preparation_drafts import PreparationDraftService

        return PreparationDraftService(self._state).load(draft_id, expected_revision)

    def preparation_blueprint_reference(
        self, preview_id: str, source_id: str, expected_revision: str
    ) -> dict[str, Any]:
        from ..desktop_blueprint_preparation import BlueprintPreparationService

        return BlueprintPreparationService(self._state).reference(
            preview_id, source_id, expected_revision
        )

    def create_preparation_draft(self, payload: Mapping[str, Any]) -> DraftReceipt:
        from ..desktop_preparation import normalize_preparation_payload

        try:
            normalized = normalize_preparation_payload(payload)
        except DesktopPreparationError as exc:
            raise self._as_preparation_error(exc, "备课草稿字段不正确。") from exc
        output_kind = payload.get("output_kind")
        if output_kind not in {"ppt", "lesson_plan", "joint"}:
            raise DesktopFacadeError("preparation_kind_invalid", "请选择备课输出类型。")
        required = (
            "topic",
            "audience",
            "lesson_route",
            "lesson_timing",
            "objective",
            "materials",
        )
        if any(not str(payload.get(key) or "").strip() for key in required):
            raise DesktopFacadeError(
                "preparation_fields_required", "请填写六个常用备课字段。"
            )
        saved_at = utc_now()
        draft_id = "prep-" + uuid.uuid4().hex
        value = {
            "kind": "preparation",
            "contract_version": "lesson-blueprint/2.0.0",
            "output_kind": output_kind,
            "core_fields": {key: str(payload[key]).strip() for key in required},
            "advanced": dict(payload.get("advanced") or {}),
            "status": "draft",
            "created_at": saved_at,
        }
        if normalized.get("image_assets"):
            value["image_assets"] = normalized["image_assets"]
        if normalized.get("image_input_mode") == "vision":
            value["image_input_mode"] = "vision"
        if "lesson_design" in payload:
            from ..desktop_lesson_design import validate_design
            value["lesson_design"] = validate_design(payload["lesson_design"])
        self._state.save_draft(draft_id, value)
        return DraftReceipt(
            draft_id=draft_id,
            kind="preparation",
            saved_at=saved_at,
            state="draft",
            message_zh="备课草稿已保存；PPT 与教案将共享同一 Lesson Blueprint 和 O/A/E 编号。",
        )

    def _textbook_crop_call(self, method: str, *args, **kwargs):
        from ..desktop_textbook_preparation_crops import TextbookPreparationCropService
        try:
            selection = args[0] if args else kwargs.get('selection')
            personal = (isinstance(selection, dict)
                        and str(selection.get('visual_asset_id', '')).startswith('BOOKPAGE-'))
            if isinstance(selection, list):
                personal = any(isinstance(r, dict) and isinstance(r.get('selection'), dict)
                    and str(r['selection'].get('visual_asset_id', '')).startswith('BOOKPAGE-') for r in selection)
            service = TextbookPreparationCropService(self.paths.workspace_root, self.paths.task_root,
                personal_books=self.textbook_workspace() if personal else None)
            return getattr(service, method)(*args, **kwargs)
        except ReadCancelled:
            raise
        except Exception as exc:
            raise DesktopFacadeError("textbook_preparation_crop_invalid",
                getattr(exc, "message_zh", "教材裁图无法读取或保存，请核对原页和本地状态后重试。")) from exc

    def preparation_textbook_crop_page(self, selection):
        return self._textbook_crop_call("page", selection)

    def preparation_textbook_crop_original(self, item, image_assets, *, expected_binding=None):
        """Read a composition crop's verified original PDF without saving state."""
        from ..desktop_textbook_crop_reading import textbook_crop_reader
        return textbook_crop_reader(self, item, image_assets, expected_binding=expected_binding)

    def preparation_textbook_crop_preview(self, selection, page_revision, bounds, caption, purpose):
        return self._textbook_crop_call("preview", selection, page_revision, bounds, caption, purpose)

    def import_textbook_preparation_crop(self, request):
        fields = {"selection", "page_revision", "bounds", "caption", "purpose",
                  "expected_preview_revision", "expected_image_sha256", "selection_confirmed"}
        if not isinstance(request, dict) or set(request) != fields:
            raise DesktopFacadeError("textbook_preparation_crop_invalid", "教材裁图确认内容不完整，请重新预览。")
        return self._textbook_crop_call("confirm", **request)

    def import_textbook_preparation_crops(self, requests, existing_assets=None):
        return self._textbook_crop_call("confirm_batch", requests, existing_assets)

    def import_preparation_image(
        self, file_path: str, caption: str, source: str, purpose: str
    ) -> dict[str, Any]:
        from ..desktop_preparation import _reject_sensitive
        from ..desktop_preparation_images import (
            PreparationImageError,
            PreparationImageStore,
        )

        try:
            _reject_sensitive(
                {"caption": caption, "source": source, "purpose": purpose}
            )
            store = PreparationImageStore(
                self.paths.task_root / "preparation-v1" / "images"
            )
            return store.import_image(file_path, caption, source, purpose)
        except (PreparationImageError, DesktopPreparationError) as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except OSError as exc:
            raise DesktopFacadeError(
                "preparation_image_unavailable", "本地图片无法读取或保存。"
            ) from exc

    def import_library_preparation_image(
        self, image: LibraryImage, caption: str, source: str, purpose: str
    ) -> dict[str, Any]:
        """Copy a teacher-selected verified library crop into local lesson assets."""
        from ..desktop_preparation import _reject_sensitive
        from ..desktop_preparation_images import (
            PreparationImageError,
            PreparationImageStore,
        )

        try:
            _reject_sensitive(
                {"caption": caption, "source": source, "purpose": purpose}
            )
            data = self.library_image(image)
            store = PreparationImageStore(
                self.paths.task_root / "preparation-v1" / "images"
            )
            return store.import_bytes(data, caption, source, purpose)
        except (PreparationImageError, DesktopPreparationError) as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except OSError as exc:
            raise DesktopFacadeError(
                "preparation_image_unavailable", "题库图片无法保存到本地备课素材库。"
            ) from exc

    def preparation_image_bytes(self, asset) -> bytes:
        """Read the exact locally stored picture after metadata and hash checks."""
        from ..desktop_preparation_images import (
            PreparationImageError,
            PreparationImageStore,
            normalize_image_assets,
        )

        try:
            normalized = normalize_image_assets([asset])[0]
            return PreparationImageStore(
                self.paths.task_root / "preparation-v1" / "images"
            ).load(normalized)
        except (PreparationImageError, OSError) as exc:
            raise DesktopFacadeError(
                "preparation_image_unavailable",
                getattr(exc, "message_zh", "本地图片无法读取，请重新选择图片。"),
            ) from exc

    def preparation_availability(self) -> PreparationAvailability:
        try:
            provider_ready = bool(self.preparation_profiles())
        except Exception:  # noqa: BLE001 - readiness probe must stay non-fatal
            provider_ready = False
        try:
            # Import the three libraries exercised by the native renderer so
            # the page does not offer generation when the packaged runtime is
            # incomplete.  The manager itself remains synchronous and lazy.
            __import__("PIL.Image")
            __import__("docx")
            __import__("pptx")
            self._preparation_manager_instance()
            renderer_ready = True
        except Exception:  # noqa: BLE001 - optional renderer readiness check
            renderer_ready = False
        if not provider_ready:
            message = "尚未配置可用文本模型；可先保存备课草稿。"
        elif not renderer_ready:
            message = "演示文稿运行环境未完整配置；草稿可用，生成与导出暂不可用。"
        else:
            message = "模型与演示文稿运行环境已就绪。"
        return PreparationAvailability(provider_ready, renderer_ready, message)

    def _preparation_image_policy(
        self, payload: Mapping[str, Any], profile_id: str, revision: str
    ) -> None:
        from ..desktop_preparation_image_input import (
            image_input_mode,
            require_preparation_vision_policy,
            validate_preparation_image_dimensions,
        )

        if image_input_mode(payload) != "vision" or not payload.get("image_assets"):
            return
        policy_reader = getattr(self._providers, "invocation_policy", None)
        if not callable(policy_reader):
            raise DesktopFacadeError(
                "vision_capability_unconfirmed", "无法核对所选模型的视觉能力与图片发送设置。"
            )
        policy = policy_reader(profile_id, expected_revision=revision)
        require_preparation_vision_policy(policy)
        validate_preparation_image_dimensions(policy, payload["image_assets"])

    @staticmethod
    def _preparation_egress_disclosure(
        payload: Mapping[str, Any], model_label: str, *, local_only_operation: bool = False
    ) -> dict[str, Any]:
        from ..desktop_preparation_image_input import image_input_mode

        mode = image_input_mode(payload)
        assets = payload.get("image_assets", [])
        sending = mode == "vision" and not local_only_operation
        images = [
            {key: asset[key] for key in ("asset_id", "sha256", "caption")}
            for asset in assets
        ] if sending else []
        if local_only_operation:
            text = "已有冻结候选，本次只在本机继续导出；不调用模型，不发送文字或图片。"
        else:
            text = (
                f"接收模型：{model_label}。\n"
                "发送内容：本任务备课文字，以及已选图片的图注、来源和用途。\n"
            )
            if images:
                text += (
                    f"同时发送 {len(images)} 张所选原图（含图内全部可见内容及文件自带元数据）。\n"
                    + "\n".join(f"{index}. {asset['caption']}" for index, asset in enumerate(images, 1))
                    + "\n请勿选入未经授权的个人信息。视觉能力来自模型目录或您的声明，"
                    "连接测试并未核验识图质量。"
                )
            else:
                text += "发送图片像素：0 张；不发送图片像素，原图仅用于本地课件排版。"
            text += "\n本次调用可能产生费用；重试可能再次计费。"
        return {
            "image_input_mode": mode,
            "image_count": len(images),
            "images": images,
            # A metadata-only snapshot for the consent gallery. Its loader checks
            # these hashes against the same local bytes the request will use.
            "image_assets": [dict(asset) for asset in assets] if sending else [],
            "model_label": model_label,
            "confirmation_text": text,
            "local_only_operation": local_only_operation,
        }

    def _preparation_preflight_manager(self) -> Any:
        # Availability/history loading owns startup recovery. A preview itself
        # must not instantiate a manager and rewrite interrupted task records.
        with self._preparation_lock:
            if self._preparation_manager is None:
                raise DesktopFacadeError(
                    "preparation_not_initialized",
                    "备课工作区尚未就绪，请打开备课页面并等待环境检查完成。",
                )
            return self._preparation_manager

    def _preparation_preflight_image_bytes(self, payload: Mapping[str, Any]) -> None:
        from ..desktop_preparation_image_input import image_input_mode
        from ..visual_provider_runtime import (
            VisualProviderRuntimeError,
            inline_image_payload_size,
        )

        try:
            sizes = []
            for asset in payload.get("image_assets", []):
                data = self._preparation_preflight_manager().image_store.load(asset)
                if image_input_mode(payload) == "vision":
                    sizes.append(len(data))
                    inline_image_payload_size(sizes)
        except VisualProviderRuntimeError as exc:
            if exc.code == "visual_request_too_large":
                raise DesktopFacadeError(
                    exc.code,
                    "所选图片编码后已超过48MiB请求上限；本次未创建任务或发送，请调整图片后重新预览。",
                ) from exc
            raise self._as_preparation_error(exc, "无法核对图片发送大小。") from exc

    def preparation_egress_preview(
        self, payload: Mapping[str, Any], profile_id: str, expected_profile_revision: str
    ) -> dict[str, Any]:
        """Preflight is local and read-only, before any confirmation or secret borrow."""
        from ..desktop_preparation import normalize_preparation_payload

        try:
            normalized = normalize_preparation_payload(payload)
            profile = self._preparation_profile(profile_id, expected_profile_revision)
            self._preparation_image_policy(normalized, profile_id, expected_profile_revision)
            self._preparation_preflight_image_bytes(normalized)
            return self._preparation_egress_disclosure(
                normalized, f"{profile.provider_name} / {profile.model_id}（{profile.base_url}）"
            )
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "无法核对本次发送内容，请检查图片与模型设置。") from exc

    def preparation_task_egress_preview(self, task_id: str) -> dict[str, Any]:
        """History uses the original task's pixels and model, not the open form."""
        try:
            snapshot = self._preparation_preflight_manager().egress_snapshot(task_id)
            local = snapshot["local_only_operation"]
            label = "不调用模型"
            if not local:
                profile = self._preparation_profile(snapshot["profile_id"], snapshot["profile_revision"])
                self._preparation_image_policy(snapshot, profile.profile_id, profile.revision)
                self._preparation_preflight_image_bytes(snapshot)
                label = f"{profile.provider_name} / {profile.model_id}（{profile.base_url}）"
            return {
                **self._preparation_egress_disclosure(snapshot, label, local_only_operation=local),
                "task_id": task_id,
                "request_sha256": snapshot["request_sha256"],
            }
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "无法核对历史任务的发送范围。") from exc

    def prepare_preparation(
        self,
        payload: Mapping[str, Any],
        profile_id: str,
        expected_profile_revision: str,
    ) -> PreparationTaskSummary:
        self._preparation_manager_instance()
        self.preparation_egress_preview(payload, profile_id, expected_profile_revision)
        try:
            value = self._preparation_manager_instance().prepare(
                payload,
                profile_id,
                expected_profile_revision,
            )
            return self._preparation_summary(value)
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(
                exc, "备课任务无法准备，请检查填写内容后重试。"
            ) from exc

    def generate_preparation(
        self,
        task_id: str,
        *,
        teacher_confirmed: Literal[True],
        progress_callback: Callable[[Mapping[str, Any]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> PreparationTaskSummary:
        if teacher_confirmed is not True:
            raise DesktopFacadeError(
                "teacher_confirmation_required", "调用模型前需要教师明确确认。"
            )
        manager = self._preparation_manager_instance()
        try:
            task = manager.get_task(task_id)
            manager.record_egress_confirmation(task_id)
        except Exception as exc:
            raise self._as_preparation_error(exc, "找不到这个备课任务。") from exc
        profile_id = task.get("profile_id") if isinstance(task, Mapping) else None
        revision = task.get("profile_revision") if isinstance(task, Mapping) else None
        if isinstance(task, Mapping) and task.get("source_kind") == "teacher_revision":
            # A teacher revision already carries a validated frozen seed.  Keep
            # this branch before provider/profile lookup so retries remain
            # strictly local even when the original model profile is gone or
            # its policy has changed.
            try:
                value = manager.run(
                    task_id,
                    None,
                    report_progress=progress_callback,
                    is_cancelled=should_cancel,
                )
                return self._preparation_summary(value)
            except DesktopFacadeError:
                raise
            except Exception as exc:
                raise self._as_preparation_error(
                    exc, "本地修订导出未能完成，请检查候选文件后重试。"
                ) from exc
        if not isinstance(profile_id, str) or not isinstance(revision, str):
            raise DesktopFacadeError(
                "preparation_task_invalid", "备课任务的模型绑定不完整。"
            )
        borrow = getattr(self._providers, "borrow_invocation_context", None)
        if not callable(borrow):
            raise DesktopFacadeError(
                "preparation_profile_unavailable", "备课生成模型暂时无法调用。"
            )

        def lazy_provider(*args: Any, **kwargs: Any) -> Any:
            """Borrow a credential only if the manager has no frozen seed."""

            try:
                self._preparation_profile(profile_id, revision)
                self._preparation_image_policy(args[0], profile_id, revision)
                with borrow(profile_id, expected_revision=revision) as context:
                    return StructuredPreparationProvider(
                        context,
                        transport=self._preparation_transport,
                    )(*args, **kwargs)
            except DesktopPreparationError:
                raise
            except Exception as exc:
                code = str(getattr(exc, "code", "preparation_provider_failed"))
                externally_cancelled = bool(should_cancel and should_cancel())
                if (
                    code in {"cancelled", "preparation_cancelled"}
                    or externally_cancelled
                ):
                    raise DesktopPreparationError(
                        "preparation_cancelled", "备课任务已取消。", True
                    ) from exc
                if code in {
                    "stale_revision",
                    "revision_conflict",
                    "preparation_profile_stale",
                }:
                    raise DesktopPreparationError(
                        "preparation_profile_stale",
                        "模型配置已变化，请重新创建备课任务。",
                        False,
                    ) from exc
                safe_code = (
                    code
                    if _SAFE_ERROR_CODE.fullmatch(code)
                    else "preparation_provider_failed"
                )
                message = getattr(exc, "message_zh", None)
                if not isinstance(message, str) or not message.strip():
                    message = "模型服务暂时没有返回可用的备课内容，请稍后重试。"
                raise DesktopPreparationError(
                    safe_code,
                    message.strip(),
                    bool(getattr(exc, "retryable", True)),
                ) from exc

        try:
            value = manager.run(
                task_id,
                lazy_provider,
                report_progress=progress_callback,
                is_cancelled=should_cancel,
            )
            return self._preparation_summary(value)
        except DesktopFacadeError:
            raise
        except Exception as exc:
            code = str(getattr(exc, "code", ""))
            fallback = (
                "模型配置已变化，请刷新后重新确认。"
                if code in {"stale_revision", "revision_conflict"}
                else "备课生成未能完成，请检查模型设置后重试。"
            )
            raise self._as_preparation_error(exc, fallback) from exc

    def preparation_revision_source(self, task_id: str) -> dict[str, Any]:
        """Return one completed candidate for an offline teacher edit.

        The response intentionally contains only the task id, the byte-level
        candidate revision, and the validated canonical candidate.  No provider
        profile, credential or arbitrary local path is exposed to the UI.
        """

        try:
            value = self._preparation_manager_instance().revision_source(task_id)
            return {
                "task_id": value["task_id"],
                "source_revision": value["source_revision"],
                "candidate": deepcopy(value["candidate"]),
            }
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "备课候选暂时无法打开修订。") from exc

    def preparation_returned_source(self, task_id: str) -> dict[str, Any]:
        """Return a failed task's persisted, non-canonical model response.

        This is a read-only recovery source.  It exposes no provider binding,
        credential, payload, or filesystem path; the returned candidate must
        go through the explicit comparison-table repair endpoint below before
        it can become a local rendering seed.
        """

        try:
            value = self._preparation_manager_instance().returned_source(task_id)
            return {
                "task_id": value["task_id"],
                "source_revision": value["source_revision"],
                "candidate": deepcopy(value["candidate"]),
                "error_message": value["error_message"],
            }
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(
                exc, "模型返回稿暂时无法打开修订。"
            ) from exc

    def revise_preparation(
        self,
        task_id: str,
        source_revision: str,
        edits: list[dict[str, Any]],
        *,
        note: str = "",
        structure_edits: list[dict[str, Any]] | None = None,
    ) -> PreparationTaskSummary:
        """Apply explicit teacher text/structure edits and render a local child.

        The edit module owns the field whitelist and canonical re-validation.
        This facade method never borrows a provider: the child task is seeded
        locally and rendered through the existing native renderer only.
        """

        from ..desktop_preparation_structure import apply_preparation_revision

        manager = self._preparation_manager_instance()
        try:
            source = manager.revision_source(task_id)
            candidate = apply_preparation_revision(
                source["candidate"], edits, structure_edits, source["payload"]
            )
            child = manager.create_revision(
                task_id,
                source_revision,
                candidate,
                note=note,
            )
            rendered = manager.run(
                child["task_id"],
                None,
                report_progress=None,
                is_cancelled=None,
            )
            return self._preparation_summary(rendered)
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(
                exc, "本地修订导出未能完成，请检查修订内容后重试。"
            ) from exc

    def repair_returned_preparation(
        self,
        task_id: str,
        source_revision: str,
        edits: list[dict[str, Any]],
        *,
        note: str = "",
    ) -> PreparationTaskSummary:
        """Repair a failed response through the narrow local table editor.

        The endpoint accepts only complete comparison-table replacements keyed
        by one-based slide number.  It normalizes the repaired response using
        the ordinary candidate validator, creates a separate teacher-revision
        child, and renders that child with ``provider=None``.
        """

        from ..desktop_preparation import normalize_preparation_candidate
        from ..desktop_preparation_recovery import apply_returned_comparison_edits

        manager = self._preparation_manager_instance()
        try:
            source = manager.returned_source(task_id)
            repaired = apply_returned_comparison_edits(
                source["candidate"], edits
            )
            candidate = normalize_preparation_candidate(
                repaired, source["payload"]
            )
            child = manager.create_returned_revision(
                task_id,
                source_revision,
                candidate,
                note=note,
            )
            rendered = manager.run(
                child["task_id"],
                None,
                report_progress=None,
                is_cancelled=None,
            )
            return self._preparation_summary(rendered)
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(
                exc, "模型返回稿本地修订未能完成，请检查比较表后重试。"
            ) from exc

    def get_preparation(self, task_id: str) -> PreparationTaskSummary:
        try:
            return self._preparation_summary(
                self._preparation_manager_instance().get_task(task_id)
            )
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "找不到这个备课任务。") from exc

    def list_preparations(
        self, *, limit: int = 3
    ) -> tuple[PreparationTaskSummary, ...]:
        try:
            values = self._preparation_manager_instance().list_tasks(limit=limit)
            return tuple(self._preparation_summary(value) for value in values)
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "最近备课任务暂时无法读取。") from exc

    def cancel_preparation(self, task_id: str) -> PreparationTaskSummary:
        try:
            value = self._preparation_manager_instance().cancel(task_id)
            return self._preparation_summary(value)
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "备课任务暂时无法停止。") from exc

    def retry_preparation(self, task_id: str) -> PreparationTaskSummary:
        try:
            value = self._preparation_manager_instance().retry(task_id)
            return self._preparation_summary(value)
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "备课任务暂时无法重试。") from exc

    def preparation_classroom_review(self, task_id: str) -> dict[str, Any]:
        """Read the registered, hash-checked candidate; never invoke a provider."""
        from ..desktop_preparation_review import classroom_review

        try:
            source = self._preparation_manager_instance().revision_source(task_id)
            report = classroom_review(source["candidate"])
            # Use the task's original selected reference, never the current
            # form or a model-written source summary. No provider data escapes.
            report["source_reference"] = {
                "topic": source["payload"]["topic"],
                "materials": source["payload"]["materials"],
            }
            return report
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "课堂结构暂时无法读取。") from exc

    def preparation_paper_source_snapshot(
        self, snapshot: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Enrich the current paper-composer draft with exact source text only."""
        from ..desktop_paper_preparation_sources import (
            enrich_paper_preparation_sources,
        )

        return enrich_paper_preparation_sources(
            snapshot,
            detail_loader=self.library_theme_detail,
        )

    def preparation_artifact_path(self, task_id: str, artifact_id: str) -> Path:
        try:
            path, _content_type = self._preparation_manager_instance().artifact_path(
                task_id, artifact_id
            )
            return Path(path).resolve()
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise self._as_preparation_error(exc, "备课候选文件暂时无法读取。") from exc
