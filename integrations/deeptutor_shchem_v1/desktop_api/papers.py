"""Paper selection, preview approval, export and cancellation."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..candidate_review import Wave1CandidateReviewReader
from ..desktop_library_session import snapshot_reader_graph
from ..desktop_state import utc_now
from ..json_codec import canonical_digest as _canonical_digest
from ..master_direct_visual_scan import MasterDirectVisualScanReader
from ..master_wave1_workbench import MasterWave1WorkbenchReader
from ..paper_export_renderer import ARTIFACT_FILENAMES
from ..paper_export_workbench import PaperExportWorkbenchError
from ..question_visual_scan import QuestionVisualScanReader
from ..reader_cancellation import ReadCancelled, check_read_cancelled
from .contracts import (
    _SAFE_ERROR_CODE,
    _SHA256,
    DESKTOP_SCOPES,
    DesktopFacadeError,
    PaperPreview,
    _error_code,
)

_PAPER_PREVIEW_ACTIVE_DRAFT = "paper-preview-active"


class PaperOperations:
    """Paper selection, preview approval, export and cancellation."""

    @staticmethod
    def _paper_preview_record_id(preview_hash: str) -> str:
        return f"paper-preview-{preview_hash}"

    @staticmethod
    def _paper_selection_basis(
        state_snapshot: Mapping[str, Any], basket: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any]:
        """Freeze opaque source bindings without copying editable display text."""

        drafts = state_snapshot.get("drafts")
        current = drafts.get("paper-current") if isinstance(drafts, Mapping) else None
        composer = current.get("payload") if isinstance(current, Mapping) else None
        raw_themes = composer.get("themes") if isinstance(composer, Mapping) else None
        themes: list[dict[str, Any]] = []
        if isinstance(raw_themes, list):
            for raw in raw_themes:
                if not isinstance(raw, Mapping):
                    continue
                source_ref = raw.get("source_ref")
                themes.append(
                    {
                        "source_identity_sha256": raw.get("source_identity_sha256"),
                        "source_ref": (
                            dict(source_ref) if isinstance(source_ref, Mapping) else {}
                        ),
                    }
                )
        frozen_basket = json.loads(json.dumps(list(basket), ensure_ascii=False))
        return {
            "basket": frozen_basket,
            "basket_sha256": _canonical_digest(frozen_basket),
            "themes": themes,
        }

    @staticmethod
    def _paper_catalog_snapshot_id(catalog: Mapping[str, Any]) -> str:
        supplied = catalog.get("data_snapshot_id")
        if isinstance(supplied, str) and _SHA256.fullmatch(supplied):
            return supplied
        return _canonical_digest(catalog)

    @staticmethod
    def _paper_export_error(
        error: BaseException, message_zh: str
    ) -> PaperExportWorkbenchError:
        if isinstance(error, PaperExportWorkbenchError):
            return error
        status = getattr(error, "status", 409)
        return PaperExportWorkbenchError(
            _error_code(error),
            message_zh,
            status if isinstance(status, int) else 409,
        )

    def _paper_export_selections(
        self,
        frozen: Mapping[str, Any],
        *,
        theme_loader: Callable[[str], dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        basis = frozen.get("selection_basis")
        basket = basis.get("basket") if isinstance(basis, Mapping) else None
        if not isinstance(basket, list) or not basket:
            raise DesktopFacadeError(
                "paper_export_basket_missing", "已确认预览缺少题篮来源，请重新预览。"
            )
        scopes = {
            item.get("scope")
            for item in basket
            if isinstance(item, Mapping) and isinstance(item.get("scope"), str)
        }
        if len(scopes) != 1 or next(iter(scopes), None) not in DESKTOP_SCOPES:
            raise DesktopFacadeError(
                "multiple_scopes_require_dedup_review",
                "一次导出只能使用同一个题库范围，请分开组卷。",
            )
        scope = str(next(iter(scopes)))
        try:
            catalog = (theme_loader or self._load_theme_scope)(scope)
        except Exception as exc:
            raise DesktopFacadeError(
                _error_code(exc), "当前题库范围暂时无法读取，请稍后重试。"
            ) from exc
        snapshot_id = self._paper_catalog_snapshot_id(catalog)

        by_identity: dict[str, tuple[str, str]] = {}
        by_pair: set[tuple[str, str]] = set()
        for paper_entry in catalog.get("papers", []):
            if not isinstance(paper_entry, Mapping):
                continue
            paper = paper_entry.get("paper")
            paper = paper if isinstance(paper, Mapping) else {}
            paper_id = paper.get("id")
            for group in paper_entry.get("theme_groups", []):
                if not isinstance(group, Mapping):
                    continue
                theme = group.get("theme")
                theme = theme if isinstance(theme, Mapping) else {}
                theme_id = theme.get("id")
                if not isinstance(paper_id, str) or not isinstance(theme_id, str):
                    continue
                identity = _canonical_digest(
                    {"scope": scope, "paper": paper_id, "theme": theme_id}
                )
                if identity in by_identity:
                    raise DesktopFacadeError(
                        "paper_export_source_ambiguous",
                        "当前题库存在重复主题身份，请刷新题库后重试。",
                    )
                by_identity[identity] = (paper_id, theme_id)
                by_pair.add((paper_id, theme_id))

        basket_identities: list[str] = []
        for item in basket:
            if not isinstance(item, Mapping) or item.get("scope") != scope:
                raise DesktopFacadeError(
                    "paper_export_basket_invalid",
                    "已确认预览的题篮来源不完整，请重新预览。",
                )
            expected_snapshot = item.get("data_snapshot_id")
            if (
                isinstance(expected_snapshot, str)
                and expected_snapshot
                and (
                    not _SHA256.fullmatch(expected_snapshot)
                    or expected_snapshot != snapshot_id
                )
            ):
                raise DesktopFacadeError(
                    "theme_snapshot_stale", "题篮来自旧题库版本，请刷新后重新预览。"
                )
            identity = item.get("source_identity_sha256") or item.get("key")
            if not isinstance(identity, str) or identity not in by_identity:
                raise DesktopFacadeError(
                    "paper_export_source_missing",
                    "已确认主题已不在当前题库中，请刷新后重新预览。",
                )
            basket_identities.append(identity)

        frozen_themes = basis.get("themes") if isinstance(basis, Mapping) else None
        theme_rows = (
            [item for item in frozen_themes if isinstance(item, Mapping)]
            if isinstance(frozen_themes, list) and frozen_themes
            else [
                {"source_identity_sha256": identity, "source_ref": {}}
                for identity in basket_identities
            ]
        )
        selections: list[dict[str, Any]] = []
        seen: set[str] = set()
        basket_identity_set = set(basket_identities)
        for row in theme_rows:
            identity = row.get("source_identity_sha256")
            source_ref = row.get("source_ref")
            source_ref = source_ref if isinstance(source_ref, Mapping) else {}
            ref_scope = source_ref.get("scope")
            paper_id = source_ref.get("paper_id")
            theme_id = source_ref.get("theme_id")
            ref_snapshot = source_ref.get("data_snapshot_id")
            if (
                isinstance(ref_snapshot, str)
                and ref_snapshot
                and (not _SHA256.fullmatch(ref_snapshot) or ref_snapshot != snapshot_id)
            ):
                raise DesktopFacadeError(
                    "theme_snapshot_stale", "已确认预览来自旧题库版本，请重新预览。"
                )
            if (
                ref_scope == scope
                and isinstance(paper_id, str)
                and isinstance(theme_id, str)
                and (paper_id, theme_id) in by_pair
            ):
                resolved_identity = _canonical_digest(
                    {"scope": scope, "paper": paper_id, "theme": theme_id}
                )
                if isinstance(identity, str) and identity != resolved_identity:
                    raise DesktopFacadeError(
                        "paper_export_source_mismatch",
                        "已确认预览的主题身份与题库不一致，请重新预览。",
                    )
                identity = resolved_identity
            elif isinstance(identity, str) and identity in by_identity:
                paper_id, theme_id = by_identity[identity]
            else:
                raise DesktopFacadeError(
                    "paper_export_source_missing",
                    "已确认预览缺少可核对的主题来源，请重新预览。",
                )
            if identity not in basket_identity_set:
                raise DesktopFacadeError(
                    "paper_export_source_mismatch",
                    "已确认预览与题篮来源不一致，请重新预览。",
                )
            if identity in seen:
                continue
            seen.add(str(identity))
            selections.append(
                {
                    "scope": scope,
                    "selection_unit": "theme",
                    "theme_id": theme_id,
                    "target_atomic_id": None,
                    "expected_data_snapshot_id": snapshot_id,
                }
            )
        if not selections:
            raise DesktopFacadeError(
                "paper_export_basket_missing", "已确认预览没有可导出的完整主题。"
            )
        return catalog, selections

    @staticmethod
    def _paper_export_request(
        frozen: Mapping[str, Any], selections: list[dict[str, Any]]
    ) -> dict[str, Any]:
        model = frozen.get("preview_model")
        payload = frozen.get("payload")
        if not isinstance(model, Mapping) or not isinstance(payload, Mapping):
            raise DesktopFacadeError(
                "paper_export_not_ready", "当前预览缺少可导出的整卷内容。"
            )
        model_has_score_visibility = "show_question_scores" in model
        payload_has_score_visibility = "show_question_scores" in payload
        model_score_visibility = model.get("show_question_scores", False)
        payload_score_visibility = payload.get("show_question_scores", False)
        if model_has_score_visibility and type(model_score_visibility) is not bool:
            raise DesktopFacadeError(
                "paper_show_question_scores_invalid",
                "预览中的题面显示分数设置必须是布尔值，请重新预览。",
            )
        if payload_has_score_visibility and type(payload_score_visibility) is not bool:
            raise DesktopFacadeError(
                "paper_show_question_scores_invalid",
                "草稿中的题面显示分数设置必须是布尔值，请重新预览。",
            )
        if (
            model_has_score_visibility
            and payload_has_score_visibility
            and model_score_visibility != payload_score_visibility
        ):
            raise DesktopFacadeError(
                "paper_show_question_scores_mismatch",
                "预览与草稿的题面显示分数设置不一致，请重新预览。",
            )
        show_question_scores = (
            model_score_visibility
            if model_has_score_visibility
            else payload_score_visibility
        )
        score_values: set[int] = set()
        answer_lines: list[int] = []
        atomic_settings: dict[str, dict[str, int]] = {}
        question_count = 0
        for theme in model.get("themes", []):
            if not isinstance(theme, Mapping):
                continue
            for question in theme.get("questions", []):
                if not isinstance(question, Mapping):
                    continue
                question_count += 1
                score = question.get("score")
                if type(score) is not int or not 1 <= score <= 30:
                    raise DesktopFacadeError(
                        "paper_export_score_unrepresentable",
                        "预览中的小问分值不能交给四文件导出器，请调整后重新预览。",
                    )
                score_values.add(score)
                lines = question.get("answer_space")
                if type(lines) is not int or not 0 <= lines <= 20:
                    raise DesktopFacadeError(
                        "paper_export_answer_space_invalid",
                        "请为每个作答单元设置 0—20 行答题空间，再重新确认预览。",
                    )
                answer_lines.append(lines)
                source = question.get("source_ref")
                source_id = (
                    source.get("atomic_part_id")
                    if isinstance(source, Mapping)
                    else None
                )
                key = question.get("key")
                if source_id and key and source_id != key:
                    raise DesktopFacadeError(
                        "paper_export_atomic_binding_invalid",
                        "预览作答单元的来源身份不一致，请刷新题篮并重新预览。",
                    )
                atomic_id = source_id or key
                if atomic_id is not None:
                    if (
                        not isinstance(atomic_id, str)
                        or not atomic_id.strip()
                        or len(atomic_id) > 240
                        or atomic_id in atomic_settings
                    ):
                        raise DesktopFacadeError(
                            "paper_export_atomic_binding_invalid",
                            "预览作答单元的来源身份缺失或重复，请重新预览。",
                        )
                    atomic_settings[atomic_id] = {
                        "score": score,
                        "answer_space_lines": lines,
                    }
        if atomic_settings and len(atomic_settings) != question_count:
            raise DesktopFacadeError(
                "paper_export_atomic_binding_invalid",
                "部分作答单元缺少来源身份，请刷新题库并重新确认预览。",
            )
        if not atomic_settings and (
            len(score_values) > 1
            or len(set(answer_lines)) > 1
            or any(score > 20 for score in score_values)
        ):
            raise DesktopFacadeError(
                "paper_export_atomic_binding_required",
                "旧预览缺少逐题来源身份，无法精确导出不同设置，请刷新后重新预览。",
            )
        duration = model.get("duration_minutes", payload.get("duration_minutes", 60))
        if type(duration) is not int or not 1 <= duration <= 300:
            raise DesktopFacadeError(
                "paper_export_duration_unrepresentable",
                "预览中的时长不正确，请调整后重新预览。",
            )
        subtitle = model.get("subtitle")
        request = {
            "title_zh": str(model.get("title") or "组卷预览"),
            "subtitle_zh": subtitle.strip()
            if isinstance(subtitle, str) and subtitle.strip()
            else None,
            "duration_minutes": duration,
            "numbering_mode": "continuous_across_paper",
            "show_question_scores": show_question_scores,
            "score_per_atomic": 1 if atomic_settings else next(iter(score_values), 1),
            "answer_space_lines": max(answer_lines, default=3),
            "selections": selections,
        }
        if atomic_settings:
            request["atomic_settings"] = atomic_settings
        return request

    def _paper_export_readers(self) -> tuple[Any, Any, Any, Any]:
        if self._wave_visual is None:
            self._wave_visual = QuestionVisualScanReader(self.paths.shchem_root)
        if self._wave_crops is None:
            self._wave_crops = Wave1CandidateReviewReader(self.paths.shchem_root)
        if self._master_workbench is None:
            self._master_workbench = MasterWave1WorkbenchReader(self.paths.shchem_root)
        if self._master_direct is None:
            self._master_direct = MasterDirectVisualScanReader(
                self.paths.shchem_root,
                master_workbench=self._master_workbench,
                include_archived_candidates=True,
            )
        return (
            self._wave_visual,
            self._wave_crops,
            self._master_workbench,
            self._master_direct,
        )

    def create_paper_preview(self, payload: Mapping[str, Any]) -> PaperPreview:
        from ..desktop_mixed_paper_service import REQUEST_SCHEMA

        if payload.get("schema_version") == REQUEST_SCHEMA:
            return self._mixed_paper_call("create_preview", payload)
        mode = payload.get("mode")
        if mode not in {"mock_exam", "daily_practice"}:
            raise DesktopFacadeError("paper_mode_invalid", "请选择组卷模式。")
        title = str(payload.get("title") or "").strip()
        if not title:
            raise DesktopFacadeError("paper_title_required", "请填写试卷或练习名称。")
        payload_has_score_visibility = "show_question_scores" in payload
        show_question_scores = payload.get("show_question_scores", False)
        if payload_has_score_visibility and type(show_question_scores) is not bool:
            raise DesktopFacadeError(
                "paper_show_question_scores_invalid",
                "题面显示分数设置必须是布尔值。",
            )
        state_snapshot = self._state.snapshot()
        basket = [
            json.loads(json.dumps(item, ensure_ascii=False))
            for item in state_snapshot.get("basket", [])
            if isinstance(item, Mapping)
        ]
        selection_basis = self._paper_selection_basis(state_snapshot, basket)
        blockers: list[str] = []
        if not basket:
            blockers.append("题篮为空，请先从题库加入完整主题。")
        # The native page owns the confirmation gate.  A preview is useful
        # even when an answer or crop is still pending; those gaps are shown
        # as teacher-readable notes instead of a permanent migration blocker.
        assembly = payload.get("assembly")
        if isinstance(assembly, Mapping) and (
            isinstance(assembly.get("themes"), list)
            or isinstance(assembly.get("theme_groups"), list)
        ):
            assembly_has_score_visibility = "show_question_scores" in assembly
            assembly_score_visibility = assembly.get("show_question_scores", False)
            if assembly_has_score_visibility and type(assembly_score_visibility) is not bool:
                raise DesktopFacadeError(
                    "paper_show_question_scores_invalid",
                    "预览中的题面显示分数设置必须是布尔值。",
                )
            if not payload_has_score_visibility and assembly_has_score_visibility:
                show_question_scores = assembly_score_visibility
            elif (
                assembly_has_score_visibility
                and assembly_score_visibility != show_question_scores
            ):
                raise DesktopFacadeError(
                    "paper_show_question_scores_mismatch",
                    "预览与组卷设置的题面显示分数不一致，请重新预览。",
                )
            preview_model = json.loads(json.dumps(assembly, ensure_ascii=False))
        else:
            try:
                from ..desktop_workbench.paper_composer import PaperComposerModel

                composer = PaperComposerModel.from_basket(
                    basket,
                    mode=str(mode),
                    title=title,
                    keywords=str(payload.get("keywords") or ""),
                    hot_topic=payload.get("hot_topic") is True,
                    show_question_scores=show_question_scores,
                )
                preview_model = composer.make_preview()
            except ImportError:
                # Keep the facade's original bounded behavior if an optional
                # projection import is unavailable in a minimal install.
                preview_model = {
                    "schema_version": "shchem.desktop-paper-preview.v1",
                    "mode": mode,
                    "mode_label": "模拟考试" if mode == "mock_exam" else "平时练习",
                    "title": title,
                    "show_question_scores": show_question_scores,
                    "themes": [],
                    "stats": {"theme_count": len(basket)},
                }
            except Exception as exc:
                raise DesktopFacadeError(
                    "paper_preview_projection_failed",
                    "整卷预览数据暂时无法整理，请检查题篮中的主题详情。",
                ) from exc
        preview_model["title"] = title
        preview_model["mode"] = mode
        preview_model["show_question_scores"] = show_question_scores
        if isinstance(payload.get("subtitle"), str):
            preview_model["subtitle"] = payload["subtitle"].strip()
        if isinstance(payload.get("duration_minutes"), int):
            preview_model["duration_minutes"] = payload["duration_minutes"]
        preview_model.setdefault(
            "mode_label", "模拟考试" if mode == "mock_exam" else "平时练习"
        )
        if (
            not (
                isinstance(preview_model.get("themes"), list)
                and preview_model.get("themes")
            )
            and not (
                isinstance(preview_model.get("theme_groups"), list)
                and preview_model.get("theme_groups")
            )
            and basket
        ):
            blockers.append("部分主题题面仍待展开；预览会保留当前题篮顺序。")
        blockers.append("确认本次整卷预览后才可导出。")
        basis = {
            "mode": mode,
            "title": title,
            "keywords": str(payload.get("keywords") or "").strip(),
            "hot_topic": payload.get("hot_topic") is True,
            "show_question_scores": show_question_scores,
            "basket": basket,
            "assembly": preview_model,
        }
        preview_id = "preview-" + _canonical_digest(basis)
        preview_hash = str(
            preview_model.get("preview_snapshot_sha256")
            or _canonical_digest(preview_model)
        )
        saved_at = utc_now()
        frozen = {
            "kind": "paper",
            "payload": basis,
            "preview_id": preview_id,
            "preview_hash": preview_hash,
            "preview_model": preview_model,
            "selection_basis": selection_basis,
            "approval": None,
            "created_at": saved_at,
        }
        self._state.save_draft("paper-current", frozen)
        self._state.save_draft(self._paper_preview_record_id(preview_hash), frozen)
        self._state.save_draft(
            _PAPER_PREVIEW_ACTIVE_DRAFT,
            {
                "kind": "paper_preview_pointer",
                "preview_id": preview_id,
                "preview_hash": preview_hash,
                "basket_sha256": selection_basis["basket_sha256"],
                "created_at": saved_at,
            },
        )
        return PaperPreview(
            preview_id=preview_id,
            title_zh=title,
            mode_zh="模拟考试" if mode == "mock_exam" else "平时练习",
            theme_count=len(basket),
            theme_titles=tuple(
                str(item.get("title_zh") or "未命名主题") for item in basket
            ),
            export_ready=False,
            blockers=tuple(blockers),
            preview_model=preview_model,
            preview_hash=preview_hash,
            approved=False,
        )

    def approve_paper_preview(
        self, preview_id: str, preview_hash: str
    ) -> dict[str, Any]:
        """Persist the native confirmation for the exact current preview."""

        from ..desktop_mixed_paper_service import is_mixed_preview_id

        if is_mixed_preview_id(preview_id):
            return self._mixed_paper_call("approve", preview_id, preview_hash)

        if not isinstance(preview_id, str) or not preview_id:
            raise DesktopFacadeError("paper_preview_invalid", "整卷预览标识不正确。")
        if not isinstance(preview_hash, str) or not _SHA256.fullmatch(preview_hash):
            raise DesktopFacadeError("paper_preview_invalid", "整卷预览快照不完整。")
        snapshot = self._state.snapshot()
        drafts = snapshot.get("drafts")
        drafts = drafts if isinstance(drafts, Mapping) else {}
        active = drafts.get(_PAPER_PREVIEW_ACTIVE_DRAFT)
        draft = drafts.get(self._paper_preview_record_id(preview_hash))
        if (
            not isinstance(active, Mapping)
            or active.get("preview_id") != preview_id
            or active.get("preview_hash") != preview_hash
            or not isinstance(draft, Mapping)
            or draft.get("preview_id") != preview_id
        ):
            raise DesktopFacadeError(
                "paper_preview_stale", "当前预览已变化，请重新打开整卷预览。"
            )
        if draft.get("preview_hash") != preview_hash:
            raise DesktopFacadeError(
                "paper_preview_stale", "预览快照已变化，请重新打开整卷预览。"
            )
        approval = {
            "status": "approved",
            "preview_hash": preview_hash,
            "approved_at": utc_now(),
        }
        saved = dict(draft)
        saved["approval"] = approval
        self._state.save_draft(self._paper_preview_record_id(preview_hash), saved)
        current = drafts.get("paper-current")
        if (
            isinstance(current, Mapping)
            and current.get("preview_id") == preview_id
            and current.get("preview_hash") == preview_hash
        ):
            self._state.save_draft("paper-current", saved)
        return {
            "status": "approved",
            "message_zh": "本次整卷预览已确认，可以导出。",
        }

    def export_paper_preview(
        self,
        preview_id: str,
        preview_hash: str,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run the existing four-file export chain for an approved preview.

        ``PaperPage`` invokes this method through ``DesktopTaskBridge``.  It is
        therefore intentional that this method waits for the local background
        export job and returns only when all four teacher/student artifacts are
        ready (or a bounded Chinese error is available).
        """

        del payload  # An approved export consumes only the frozen facade draft.
        from ..desktop_mixed_paper_service import is_mixed_preview_id

        if is_mixed_preview_id(preview_id):
            return self._mixed_paper_call("export", preview_id, preview_hash)
        if (
            not isinstance(preview_id, str)
            or not preview_id
            or not isinstance(preview_hash, str)
            or not _SHA256.fullmatch(preview_hash)
        ):
            raise DesktopFacadeError("paper_export_not_ready", "请先确认整卷预览。")
        snapshot = self._state.snapshot()
        drafts = snapshot.get("drafts")
        drafts = drafts if isinstance(drafts, Mapping) else {}
        active = drafts.get(_PAPER_PREVIEW_ACTIVE_DRAFT)
        draft = drafts.get(self._paper_preview_record_id(preview_hash))
        if (
            not isinstance(active, Mapping)
            or active.get("preview_id") != preview_id
            or active.get("preview_hash") != preview_hash
            or not isinstance(draft, Mapping)
            or draft.get("preview_id") != preview_id
            or draft.get("preview_hash") != preview_hash
        ):
            raise DesktopFacadeError(
                "paper_preview_stale", "当前预览已变化，请重新打开并确认整卷预览。"
            )
        if (
            not isinstance(draft.get("approval"), Mapping)
            or draft["approval"].get("status") != "approved"
            or draft["approval"].get("preview_hash") != preview_hash
        ):
            raise DesktopFacadeError(
                "paper_export_not_ready", "请先打开并确认与当前编排一致的整卷预览。"
            )
        basis = draft.get("selection_basis")
        current_basket = self._state.basket()
        if (
            not isinstance(basis, Mapping)
            or basis.get("basket_sha256") != _canonical_digest(current_basket)
            or active.get("basket_sha256") != basis.get("basket_sha256")
        ):
            raise DesktopFacadeError(
                "paper_preview_stale", "题篮已变化，请重新打开并确认整卷预览。"
            )

        # Keep one private validated reader graph for this export, including
        # catalog selection, source details and crop bytes. It is not shared
        # with library views and cannot be evicted by opening another theme.
        (
            themes,
            supplemental,
            wave_visual,
            wave_crops,
            master_workbench,
            master_direct,
        ) = snapshot_reader_graph(
            (self._themes, self._supplemental, *self._paper_export_readers())
        )

        def theme_loader(scope: str) -> dict[str, Any]:
            return self._with_presentation_snapshot(
                supplemental.theme_groups()
                if scope == "supplemental"
                else themes.groups(scope)
            )

        catalog, selections = self._paper_export_selections(
            draft, theme_loader=theme_loader
        )
        request = self._paper_export_request(draft, selections)
        master_crop_bindings: dict[str, str] = {}

        def detail_loader(source_scope: str, node_id: str) -> Mapping[str, Any]:
            try:
                if source_scope == "supplemental":
                    return supplemental.detail(node_id)
                if source_scope == "wave1":
                    return wave_visual.detail(node_id)
                if source_scope != "master":
                    raise PaperExportWorkbenchError(
                        "paper_export_scope_invalid", "当前题库范围不支持四文件导出。"
                    )
                try:
                    return master_direct.detail(node_id)
                except Exception as exc:
                    if getattr(exc, "status", None) != 404:
                        raise self._paper_export_error(
                            exc, "主索引题目的逐图详情暂时无法读取。"
                        ) from exc
                master_detail = master_workbench.atomic_detail(node_id)
                node = master_detail.get("node")
                summary = (
                    node.get("crosswalk_summary") if isinstance(node, Mapping) else None
                )
                wave_ids = (
                    summary.get("wave1_node_ids")
                    if isinstance(summary, Mapping)
                    else None
                )
                if (
                    not isinstance(summary, Mapping)
                    or summary.get("state") != "exact"
                    or not isinstance(wave_ids, list)
                    or len(wave_ids) != 1
                    or not isinstance(wave_ids[0], str)
                ):
                    raise PaperExportWorkbenchError(
                        "paper_export_visual_scan_unavailable",
                        "这道题尚无可导出的精确题面扫描，请先选择已逐图整理的题目。",
                        409,
                    )
                wave_id = wave_ids[0]
                master_crop_bindings[node_id] = wave_id
                return wave_visual.detail(wave_id)
            except PaperExportWorkbenchError:
                raise
            except Exception as exc:
                raise self._paper_export_error(
                    exc, "题目的逐图详情暂时无法读取，导出已停止。"
                ) from exc

        def crop_loader(source_scope: str, node_id: str, crop_id: str) -> Any:
            try:
                if source_scope == "supplemental":
                    return supplemental.question_crop(node_id, crop_id)
                if source_scope == "wave1":
                    return wave_crops.question_crop(node_id, crop_id)
                if source_scope != "master":
                    raise PaperExportWorkbenchError(
                        "paper_export_scope_invalid", "当前题库范围不支持四文件导出。"
                    )
                wave_id = master_crop_bindings.get(node_id)
                if wave_id is not None:
                    return wave_crops.question_crop(wave_id, crop_id)
                return master_direct.question_crop(node_id, crop_id)
            except PaperExportWorkbenchError:
                raise
            except Exception as exc:
                raise self._paper_export_error(
                    exc, "题面裁片暂时无法读取，导出已停止。"
                ) from exc

        def answer_crop_loader(source_scope: str, node_id: str, crop_id: str) -> Any:
            try:
                if source_scope != "master" or node_id in master_crop_bindings:
                    raise PaperExportWorkbenchError(
                        "paper_export_answer_image_unavailable", "此来源尚无独立的教师答案图通路。"
                    )
                return master_direct.teacher_answer_crop(node_id, crop_id)
            except PaperExportWorkbenchError:
                raise
            except Exception as exc:
                raise self._paper_export_error(
                    exc, "必需的答案结构图无法读取，导出已停止。"
                ) from exc

        try:
            job = self._paper_export_jobs.start(
                request,
                theme_catalog_loader=lambda source_scope: catalog,
                detail_loader=detail_loader,
                crop_loader=crop_loader,
                answer_crop_loader=answer_crop_loader,
            )
        except PaperExportWorkbenchError as exc:
            raise DesktopFacadeError(exc.code, str(exc)) from exc
        except Exception as exc:
            raise DesktopFacadeError(
                _error_code(exc), "四文件导出任务无法启动，请稍后重试。"
            ) from exc
        job_id = job.get("job_id") if isinstance(job, Mapping) else None
        if not isinstance(job_id, str):
            raise DesktopFacadeError(
                "paper_export_job_invalid", "四文件导出任务未返回有效标识。"
            )

        deadline = time.monotonic() + self._export_timeout()
        def cancelled_job_error():
            self._paper_export_jobs.cancel(job_id)
            # Wait without publication locks or cancellation checkpoints: the
            # child must be allowed to persist the real cleanup disposition.
            until = time.monotonic() + self._export_timeout(cancelling=True)
            last = None
            while time.monotonic() < until:
                try:
                    last = self._paper_export_jobs.get(job_id)
                except Exception:
                    break
                if last.get("status") in {"cancelled", "failed", "completed"}:
                    details = (last.get("error") or {}).get("details") or {}
                    error = ReadCancelled((last.get("error") or {}).get("message_zh"))
                    for name in ("cleanup_complete", "office_session"):
                        if name in details:setattr(error, name, details[name])
                    if last.get("status") == "completed":error.completed_job = last
                    return error
                time.sleep(0.05)
            error = ReadCancelled("已停止等待，未发布本次结果；后台转换清理尚未确认，未强制关闭 Word。")
            error.cleanup_complete = False
            error.export_job_id = job_id
            return error

        while job.get("status") not in {"completed", "failed", "cancelled"}:
            try:
                check_read_cancelled()
            except ReadCancelled:
                stopped = cancelled_job_error()
                if hasattr(stopped, "completed_job"):
                    job = stopped.completed_job
                    break
                raise stopped from None
            if time.monotonic() >= deadline:
                stopped = cancelled_job_error()
                if hasattr(stopped, "completed_job"):
                    job = stopped.completed_job
                    break
                error = DesktopFacadeError("paper_export_timeout", "四文件导出等待超时。" + stopped.message_zh)
                for name in ("cleanup_complete", "office_session"):
                    if hasattr(stopped, name):setattr(error, name, getattr(stopped, name))
                raise error
            time.sleep(0.05)
            try:
                job = self._paper_export_jobs.get(job_id)
            except PaperExportWorkbenchError as exc:
                raise DesktopFacadeError(exc.code, str(exc)) from exc
            except Exception as exc:
                raise DesktopFacadeError(
                    _error_code(exc), "四文件导出任务状态暂时无法读取。"
                ) from exc
        if job.get("status") == "cancelled":
            raise cancelled_job_error()
        # The child's durable completed record is authoritative even for old
        # callers using an ordinary Event without a shared publication lock.
        # Returning its verified artifacts must not be labelled unpublished.
        if job.get("status") != "completed":
            check_read_cancelled()
        if job.get("status") == "failed":
            error = job.get("error")
            code = error.get("code") if isinstance(error, Mapping) else None
            message = error.get("message_zh") if isinstance(error, Mapping) else None
            if not isinstance(code, str) or not _SAFE_ERROR_CODE.fullmatch(code):
                code = "paper_export_failed"
            if not isinstance(message, str) or not re.search(
                r"[\u4e00-\u9fff]", message
            ):
                message = "四文件导出失败，请检查题篮中的题面、答案和裁片后重试。"
            raise DesktopFacadeError(code, message)

        records = {
            row.get("artifact_id"): row
            for row in job.get("artifacts", [])
            if isinstance(row, Mapping) and isinstance(row.get("artifact_id"), str)
        }
        if set(records) != set(ARTIFACT_FILENAMES):
            raise DesktopFacadeError(
                "paper_export_artifact_incomplete",
                "导出未生成完整的学生版与教师版四个文件。",
            )
        artifacts: list[dict[str, Any]] = []
        for artifact_id in ARTIFACT_FILENAMES:
            record = records[artifact_id]
            try:
                artifact_path, _content_type = self._paper_export_jobs.artifact_path(
                    job_id, artifact_id
                )
            except PaperExportWorkbenchError as exc:
                raise DesktopFacadeError(exc.code, str(exc)) from exc
            except Exception as exc:
                raise DesktopFacadeError(
                    _error_code(exc), "导出文件暂时无法读取，请重新导出。"
                ) from exc
            absolute_path = Path(artifact_path).resolve()
            artifacts.append(
                {
                    "artifact_id": artifact_id,
                    "path": str(absolute_path),
                    "filename": str(record.get("filename") or absolute_path.name),
                    "sha256": record.get("sha256"),
                }
            )
        return {
            "status": "completed",
            "job_id": job_id,
            "artifacts": artifacts,
            "message_zh": "学生版与教师版 DOCX/PDF 四个文件已生成，可直接打开使用。",
        }
