"""Imported material, question selection, annotations and replacement."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..json_codec import canonical_digest as _canonical_digest
from ..reader_cancellation import ReadCancelled, read_cancel_scope
from .contracts import (
    _VISUAL_IMPORT_DRAFT_PREFIX,
    _VISUAL_IMPORT_DRAFT_SCHEMA,
    DesktopFacadeError,
    DesktopVisualImportReceipt,
)


class QuestionOperations:
    """Imported material, question selection, annotations and replacement."""

    def _imported_word_source(self, batch_id: str, source_id: str):
        descriptor = self._saved_visual_import_batch(batch_id)
        if not any(isinstance(item, Mapping) and item.get("source_file_id") == source_id for item in descriptor.get("sources", [])):
            raise DesktopFacadeError("imported_word_missing", "未找到这份已导入的Word资料，请重新选择。")
        sources = self._restore_visual_import_sources(descriptor, source_ids={source_id})
        source = next((item for item in sources if item.effective_source_file_id == source_id), None)
        if source is None or not source.filename.casefold().endswith(".docx"):
            raise DesktopFacadeError("imported_word_missing", "未找到这份已导入的Word资料，请重新选择。")
        return source

    def imported_word_sources(self, batch_id: str) -> list[dict[str, Any]]:
        """List saved metadata; opening a document revalidates that source's bytes."""
        descriptor = self._saved_visual_import_batch(batch_id)
        raw_sources = descriptor.get("sources")
        if not isinstance(raw_sources, list) or descriptor.get("source_closure_sha256") != _canonical_digest(raw_sources):
            raise DesktopFacadeError("visual_import_source_archive_invalid", "已保存的Word来源目录已变化，请重新核对。")
        receipt = self._visual_import_receipt_from_saved(descriptor)
        states = {(row.role, row.order_index, row.filename): row.import_state for row in receipt.sources}
        return [
            {
                "source_id": str(source["source_file_id"]),
                "source_name": str(source["filename"]),
                "source_sha256": str(source["source_sha256"]),
                "role": str(source["role"]),
                "import_state": states.get((str(source["role"]), int(source["order_index"]), str(source["filename"])), "pending"),
            }
            for source in raw_sources
            if isinstance(source, Mapping) and str(source.get("filename", "")).casefold().endswith(".docx")
        ]

    def list_imported_word_batches(self) -> tuple[DesktopVisualImportReceipt, ...]:
        """Completed native-only imports remain reachable after a restart."""
        values = []
        for key, value in self._state.snapshot().get("drafts", {}).items():
            if (
                isinstance(key, str) and key.startswith(_VISUAL_IMPORT_DRAFT_PREFIX)
                and isinstance(value, Mapping)
                and value.get("schema_version") == _VISUAL_IMPORT_DRAFT_SCHEMA
                and any(
                    isinstance(source, Mapping)
                    and str(source.get("filename", "")).casefold().endswith(".docx")
                    for source in value.get("sources", [])
                )
            ):
                values.append(value)
        values.sort(key=lambda value: str(value.get("created_at") or ""))
        return tuple(
            self.import_batch_details(str(value["batch_id"]))
            for value in values
        )

    def imported_word_preview(self, batch_id: str, source_id: str, *, read_only=False) -> dict[str, Any]:
        from ..desktop_preparation_sources import PreparationSourcesService
        from ..desktop_word_preview_cache import WordPreviewCache

        source = self._imported_word_source(batch_id, source_id)
        cache = WordPreviewCache(self.paths.state_root / "word-question-previews")
        preview = cache.load(source.content, source.filename)
        if preview is None:
            preview = PreparationSourcesService(self.paths.workspace_root).word_preview_bytes(source.content, source.filename)
            if not read_only:
                cache.save(source.content, source.filename, preview)
        return preview

    def imported_word_source_locations(
        self, batch_id, source_id, source_sha256, expected_revision, block_indices=None
    ):
        from ..desktop_word_source_locations import WordSourceLocationService

        return WordSourceLocationService(self).preview(
            batch_id, source_id, source_sha256, expected_revision, block_indices
        )

    def imported_word_location_image(
        self, batch_id, source_id, source_sha256, expected_revision, location_id, asset_id
    ):
        from ..desktop_word_source_locations import WordSourceLocationService

        return WordSourceLocationService(self).image(
            batch_id, source_id, source_sha256, expected_revision, location_id, asset_id
        )

    def imported_word_select_native(
        self, batch_id, source_id, source_sha256, expected_revision, location_id,
        *, block_indices=None, cancelled=None, revalidate=None,
    ):
        from ..desktop_word_source_locations import WordSourceLocationService

        return WordSourceLocationService(self).select_native(
            batch_id, source_id, source_sha256, expected_revision, location_id,
            block_indices=block_indices, cancelled=cancelled, revalidate=revalidate,
        )

    def imported_word_asset(self, batch_id: str, source_id: str, asset_id: str) -> dict[str, Any]:
        from ..desktop_preparation_sources import (
            PreparationSourceError,
            PreparationSourcesService,
        )

        source = self._imported_word_source(batch_id, source_id)
        try:
            return PreparationSourcesService(self.paths.workspace_root).word_asset_bytes(
                source.content, asset_id, render_metafiles=True
            )
        except PreparationSourceError:
            raise
        except (OSError, ValueError) as exc:
            raise DesktopFacadeError("imported_word_image_invalid", "原图无法预览，请在Word原文件中查看；文字内容仍可使用。") from exc

    def imported_word_table_previews(
        self, batch_id, source_id, source_sha256, expected_revision
    ):
        from ..desktop_word_table_preview import WordTablePreviewService

        return WordTablePreviewService(self).preview(
            batch_id, source_id, source_sha256, expected_revision
        )

    def imported_word_path(self, batch_id: str, source_id: str) -> str:
        """Return the verified local original; opening it requires an explicit UI click."""
        source = self._imported_word_source(batch_id, source_id)
        return str(self._visual_import_root / "sources" / f"{source.source_sha256}.docx")

    def imported_word_reference(
        self, batch_id: str, source_id: str, source_sha256: str,
        block_start: int, block_end: int, expected_revision: str,
    ) -> dict[str, Any]:
        from ..desktop_preparation_sources import PreparationSourcesService

        source = self._imported_word_source(batch_id, source_id)
        service = PreparationSourcesService(self.paths.workspace_root)
        preview = service.word_preview_bytes(source.content, source.filename)
        if source_sha256 != source.source_sha256 or expected_revision != preview["revision"]:
            raise DesktopFacadeError("imported_word_changed", "Word原文或提取结果已变化，请重新预览后再确认。")
        # Reuse the same reference compiler as the existing preparation dialog;
        # it reads the archive again and validates hash/range/length without
        # truncating. The original teacher-visible filename stays intact.
        return service.reference(
            self._visual_import_root / "sources" / f"{source.source_sha256}.docx",
            source_sha256, block_start, block_end, [], word_source_name=source.filename,
        )

    def imported_word_image_reference(
        self, batch_id: str, source_id: str, source_sha256: str,
        block_start: int, block_end: int, expected_revision: str,
        *, include_images: bool = True, include_guidance: bool = False,
    ) -> dict[str, Any]:
        """Read the selected original blocks and pixels without saving or a model."""
        from ..desktop_word_source_reference import WordSourceReferenceService

        return WordSourceReferenceService(self).reference(
            {
                "batch_id": batch_id, "source_id": source_id,
                "source_sha256": source_sha256, "revision": expected_revision,
                "block_start": block_start, "block_end": block_end,
            },
            include_images=include_images,
            include_guidance=include_guidance,
        )

    def imported_word_study_reference(
        self, batch_id: str, source_id: str, source_sha256: str,
        block_start: int, block_end: int, expected_revision: str,
        *, include_images: bool = True, include_guidance: bool = True,
    ) -> dict[str, Any]:
        """Preview original content with optional source-bound teaching guidance."""
        return self.imported_word_image_reference(
            batch_id, source_id, source_sha256, block_start, block_end,
            expected_revision, include_images=include_images,
            include_guidance=include_guidance,
        )

    def imported_word_multirange_reference(
        self, batch_id: str, source_id: str, source_sha256: str,
        block_ranges: list[dict[str, int]], expected_revision: str,
        *, include_images: bool = True, include_guidance: bool = True,
    ) -> dict[str, Any]:
        """Read exactly the selected disjoint original segments and their images."""
        from ..desktop_word_source_reference import WordSourceReferenceService

        return WordSourceReferenceService(self).reference(
            {
                "batch_id": batch_id, "source_id": source_id,
                "source_sha256": source_sha256, "revision": expected_revision,
                "block_ranges": block_ranges,
            },
            include_images=include_images,
            include_guidance=include_guidance,
        )

    def import_word_source_reference(self, reference, existing_assets):
        """Revalidate all selected original content, then commit its local images."""
        from ..desktop_word_source_reference import WordSourceReferenceService

        return WordSourceReferenceService(self).prepare_reference(reference, existing_assets)

    def _word_questions(self):
        from ..desktop_word_questions import WordQuestionService

        while True:
            epoch = self.desktop_cache_epoch("word")
            service = self.__dict__.get("_word_question_service")
            if service is not None and getattr(service, "_desktop_cache_epoch", epoch) == epoch:
                # A captured reader may finish after a detach. Never re-fetch
                # its attribute here: callers guard its result with their epoch.
                service._desktop_cache_epoch = epoch
                return service
            candidate = WordQuestionService(self)
            candidate._desktop_cache_epoch = self.desktop_cache_epoch("word")
            # Only slot publication/detachment uses this lock. Construction,
            # metadata I/O and old-reader disposal stay outside it.
            with self._word_cache_identity_lock():
                if self.__dict__.get("_word_question_service") is not service:
                    # A later factory already published its own captured
                    # generation. Never replace that object with this candidate.
                    continue
                if (service is not None
                        and getattr(service, "_desktop_cache_epoch", None) == candidate._desktop_cache_epoch):
                    # The first token may predate capturing this newer object;
                    # the second token confirms it already has the right epoch.
                    return service
                detached = self.__dict__.pop("_word_question_service", None)
                self._word_question_service = candidate
            self._clear_detached_word_cache(detached)
            return candidate

    def word_question_catalog(self):
        return self._word_questions().catalog()

    def word_question_catalog_progress(self, progress, cancelled):
        """Read the complete source-bound catalogue with cooperative progress."""
        with read_cancel_scope(cancelled):
            return self._word_questions().catalog(progress=progress)

    def word_question_listing(self):
        """Search catalogue metadata without expanding every source body."""
        return self._word_questions().catalog_listing()

    def word_question_listing_progress(self, progress, cancelled):
        """Build the lightweight listing with the normal cancellation scope."""
        with read_cancel_scope(cancelled):
            return self._word_questions().catalog_listing(progress=progress)

    def word_question_detail(self, key, revision):
        """Read one current source-bound question after a search selection."""
        return self._word_questions().question(key, revision)

    def _unified_question_search(self):
        from ..desktop_unified_question_search import UnifiedQuestionSearch

        service = self.__dict__.get("_unified_question_search_service")
        if service is None:
            service = self.__dict__.setdefault(
                "_unified_question_search_service", UnifiedQuestionSearch(self),
            )
        return service

    def search_unified_questions(
        self, *, lanes=None, query="", filters=None, lane_filters=None,
        curriculum=None, cursor=None, limit=8, progress=None, cancelled=None,
    ):
        """Search source-bound metadata, keeping each source's reading route."""
        with read_cancel_scope(cancelled):
            return self._unified_question_search().search(
                lanes=lanes, query=query, filters=filters, lane_filters=lane_filters,
                curriculum=curriculum, cursor=cursor, limit=limit,
                progress=progress, cancelled=cancelled,
            )

    def invalidate_unified_question_search(self, lanes=None):
        service = self.__dict__.get("_unified_question_search_service")
        if service is not None:
            service.invalidate(lanes=lanes)

    def unified_question_search_is_current(self, version_vector):
        """Cheap GUI gate; source byte verification belongs to the search worker."""
        service = self.__dict__.get("_unified_question_search_service")
        return service is not None and service.is_current(version_vector)

    def _question_replacements(self):
        from ..desktop_question_replacements import QuestionReplacementService

        service = self.__dict__.get("_question_replacement_service")
        if service is None:
            service = self.__dict__.setdefault(
                "_question_replacement_service", QuestionReplacementService(self),
            )
        return service

    def _question_replacement_call(self, method, *args, **kwargs):
        from ..desktop_question_replacements import QuestionReplacementError
        from ..desktop_state import DesktopStateError

        try:
            # commit/restore validate cancellation at their publication guard.
            # Once their durable write wins, a shutdown cannot relabel it.
            mutating = method in {"commit", "restore"}
            with read_cancel_scope(self._reader_stop_event, check_boundaries=not mutating):
                return getattr(self._question_replacements(), method)(*args, **kwargs)
        except (DesktopFacadeError, ReadCancelled):
            raise
        except QuestionReplacementError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except DesktopStateError as exc:
            raise DesktopFacadeError("question_replacement_blocked", str(exc)) from exc

    def prepare_question_replacement(self, paper_id, target_key, *, goal, candidate_entry):
        return self._question_replacement_call(
            "prepare", paper_id, target_key, goal=goal, candidate_entry=candidate_entry,
        )

    def commit_question_replacement(self, plan_id, plan_sha256):
        return self._question_replacement_call("commit", plan_id, plan_sha256)

    def question_replacement_image(self, plan_id, plan_sha256, asset_id, *, side="after"):
        return self._question_replacement_call(
            "image", plan_id, plan_sha256, asset_id, side=side,
        )

    def list_question_replacement_versions(self, paper_id):
        return self._question_replacement_call("versions", paper_id)

    def restore_question_replacement_version(self, paper_id, version_id, expected_revision):
        return self._question_replacement_call("restore", paper_id, version_id, expected_revision)

    def _word_semantic_tags(self):
        from ..desktop_word_semantic_tags import WordSemanticTagService
        if not hasattr(self, "_word_semantic_tag_service"):
            self._word_semantic_tag_service = WordSemanticTagService(self)
        return self._word_semantic_tag_service

    def word_semantic_tag_preview(self, selections, profile_id, profile_revision, *, mode="missing_only"):
        return self._word_semantic_tags().preview(selections, profile_id, profile_revision, mode=mode)

    def word_semantic_tag_run(self, plan_id, revision, *, confirmed, progress=None, cancelled=None):
        return self._word_semantic_tags().run(plan_id, revision, confirmed=confirmed, progress=progress, cancelled=cancelled)

    def word_semantic_tag_result(self, plan_id):
        return self._word_semantic_tags().result(plan_id)

    def word_semantic_tag_image(self, plan_id, sha256):
        return self._word_semantic_tags().image(plan_id, sha256)

    def word_semantic_tag_discard(self, plan_id):
        return self._word_semantic_tags().discard(plan_id)

    def word_semantic_tag_apply(self, plan_id, keys):
        return self._word_semantic_tags().apply(plan_id, keys)

    def annotate_imported_word_batch(self, batch_id):
        """Save local, source-bound label suggestions for one explicit import."""
        return self._word_questions().annotate_imported_batch(batch_id)

    def word_question_source(self, key, revision):
        return self._word_questions().source(key, revision)

    def word_question_reading_layout(self, key, revision, *, scope="question"):
        from ..desktop_word_question_reading import question_reading_layout
        return question_reading_layout(self._word_questions(), key, revision, scope=scope)

    def word_question_source_locations(self, key, revision, *, scope="question"):
        return self._word_questions().source_locations(key, revision, scope=scope)

    def word_question_location_image(self, key, revision, location_id, asset_id, *, scope="question"):
        return self._word_questions().location_image(
            key, revision, location_id, asset_id, scope=scope
        )

    def word_question_select_native(self, key, revision, location_id, *, scope="question", cancelled=None):
        return self._word_questions().select_native(
            key, revision, location_id, scope=scope, cancelled=cancelled,
        )

    def word_question_image(self, key, revision, asset_id):
        return self._word_questions().image(key, revision, asset_id)

    def word_question_attribute_options(self, key, revision):
        return self._word_questions().attribute_options(key, revision)

    def word_question_preview_automatic_scope_labels(self, key, revision):
        return self._word_questions().preview_automatic_scope_labels(key, revision)

    def word_question_save_automatic_scope_labels(self, key, revision, *, expected_plan_sha256):
        return self._word_questions().save_automatic_scope_labels(
            key, revision, expected_plan_sha256=expected_plan_sha256,
        )

    def word_question_save_attributes(
        self, key, revision, updates, *, expected_attribute_revision,
        expected_stored_revision=None,
        reconfirm_range=False,
    ):
        return self._word_questions().save_attributes(
            key, revision, updates,
            expected_attribute_revision=expected_attribute_revision,
            expected_stored_revision=expected_stored_revision,
            reconfirm_range=reconfirm_range,
        )

    def word_question_update_range(self, key, revision, **boundaries):
        return self._word_questions().update_range(key, revision, **boundaries)

    def word_question_reference(self, selections, *, include_images=True):
        return self._word_questions().reference(selections, include_images=include_images)

    def import_word_question_reference(self, reference, existing_assets):
        """Validate the confirmed selection and save its images locally, as one batch."""
        return self._word_questions().prepare_reference(reference, existing_assets)

    def word_question_save_selection(self, selections):
        return self._word_questions().save_selection(selections)

    def word_question_saved_selection(self):
        return self._word_questions().saved_selection()

    def word_question_export(self, title, selections, *, show_student_scores=False):
        return self._word_questions().export(title, selections, show_student_scores=show_student_scores)

    def _personal_visual_question_call(self, method, *args, **kwargs):
        from ..desktop_personal_visual_questions import (
            PersonalVisualQuestionError,
            PersonalVisualQuestionService,
        )

        try:
            return getattr(PersonalVisualQuestionService(self), method)(*args, **kwargs)
        except PersonalVisualQuestionError as exc:
            raise DesktopFacadeError(exc.code, exc.message_zh) from exc
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            raise DesktopFacadeError(
                "personal_visual_questions_unavailable",
                "图片题暂时无法读取，请重新打开原页核对；没有调用模型。",
            ) from exc

    def personal_visual_questions(self, batch_id=None):
        return self._personal_visual_question_call("catalog", batch_id)

    def personal_visual_question_detail(self, batch_id, key, revision):
        return self._personal_visual_question_call("detail", batch_id, key, revision)

    def personal_visual_question_attribute_options(self, batch_id, key, revision):
        return self._personal_visual_question_call("attribute_options", batch_id, key, revision)

    def personal_visual_question_save_attributes(
        self, batch_id, key, revision, updates, *, expected_attribute_revision,
        teacher_confirmed=False, edit_origin="teacher",
    ):
        return self._personal_visual_question_call(
            "save_attributes", batch_id, key, revision, updates,
            expected_attribute_revision=expected_attribute_revision,
            teacher_confirmed=teacher_confirmed,
            edit_origin=edit_origin,
        )

    def personal_visual_question_image(self, batch_id, key, revision, image_id, original=False):
        return self._personal_visual_question_call(
            "image", batch_id, key, revision, image_id, original=original
        )

    def personal_visual_question_crop_options(self, batch_id, key, revision, image_id):
        return self._personal_visual_question_call(
            "crop_options", batch_id, key, revision, image_id
        )

    def personal_visual_question_preview_crop(
        self, batch_id, key, revision, image_id, bbox, *, expected_crop_revision,
    ):
        return self._personal_visual_question_call(
            "preview_crop", batch_id, key, revision, image_id, bbox,
            expected_crop_revision=expected_crop_revision,
        )

    def personal_visual_question_save_crop(
        self, preview_id, preview_revision, *, confirmed=False, edit_origin="teacher",
    ):
        return self._personal_visual_question_call(
            "save_crop", preview_id, preview_revision,
            confirmed=confirmed, edit_origin=edit_origin,
        )

    def personal_visual_question_discard_crop(self, preview_id):
        return self._personal_visual_question_call("discard_crop", preview_id)

    def save_personal_visual_selection(self, selections):
        return self._personal_visual_question_call("save_selection", selections)

    def personal_visual_question_reference(self, selections):
        return self._personal_visual_question_call("reference", selections)

    def import_personal_visual_question_reference(self, reference, existing_assets):
        return self._personal_visual_question_call("import_reference", reference, existing_assets)

    def _handout_candidates(self):
        from ..desktop_handout_candidates import HandoutCandidateService

        return HandoutCandidateService(self.paths.workspace_root, self._state)

    def handout_candidate_catalog(self) -> dict[str, Any]:
        return self._handout_candidates().catalog()

    def handout_candidate_detail(self, key: str) -> dict[str, Any]:
        return self._handout_candidates().detail(key)

    def record_handout_candidate_review(
        self, key: str, revision: str, **review: Any
    ) -> dict[str, Any]:
        return self._handout_candidates().record_review(key, revision, **review)

    def handout_candidate_page(
        self, key: str, revision: str, role: str, index: int
    ) -> bytes:
        return self._handout_candidates().page_bytes(key, revision, role, index)

    def handout_candidate_copy_text(self, key: str, revision: str) -> str:
        return self._handout_candidates().copy_text(key, revision)

    def _handout_practice(self):
        from ..desktop_handout_practice import HandoutPracticeService

        return HandoutPracticeService(self._handout_candidates())

    def handout_practice_state(self) -> dict[str, Any]:
        service = self._handout_practice()
        return {"draft": service.draft(), "history": service.history()}

    def save_handout_practice(
        self, title: str, selections: list[dict[str, str]], answer_lines: int
    ) -> dict[str, Any]:
        return self._handout_practice().save_draft(title, selections, answer_lines)

    def export_handout_practice(
        self, title: str, selections: list[dict[str, str]], answer_lines: int
    ) -> dict[str, Any]:
        return self._handout_practice().export(title, selections, answer_lines)

    def handout_practice_artifact_path(self, export_id: str, role: str) -> Path:
        return self._handout_practice().artifact_path(export_id, role)
