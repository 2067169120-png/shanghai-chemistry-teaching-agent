"""Typed, in-process facade used by the native Windows workbench.

This module intentionally contains no Qt dependency.  It talks to the existing
read-only chemistry readers and personal-state managers directly.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .archived_wechat_crop_revision import presentation_fingerprint
from .curriculum_workbench import CurriculumWorkbenchReader
from .desktop_api.blueprints import BlueprintOperations
from .desktop_api.contracts import _SAFE_ERROR_CODE as _SAFE_ERROR_CODE
from .desktop_api.contracts import _SHA256 as _SHA256
from .desktop_api.contracts import (
    _VISUAL_IMPORT_DRAFT_PREFIX as _VISUAL_IMPORT_DRAFT_PREFIX,
)
from .desktop_api.contracts import (
    _VISUAL_IMPORT_DRAFT_SCHEMA as _VISUAL_IMPORT_DRAFT_SCHEMA,
)
from .desktop_api.contracts import (
    DESKTOP_REGISTRY_SCHEMA,
    DESKTOP_SCOPES,
    IMPORT_STATES,
    PERSONAL_HANDOUT_SCOPE,
    PRIMARY_NAVIGATION,
    CurriculumSectionSummary,
    CurriculumStatus,
    DesktopFacadeError,
    DesktopRegistry,
    DesktopVisualImportReceipt,
    DesktopVisualImportSourceSummary,
    DraftReceipt,
    PaperPreview,
    PreparationAvailability,
    PreparationTaskSummary,
    ProductStatus,
    ProviderProfileInput,
    ProviderProfileSummary,
    ProviderSettingsPort,
    StudentAnalysisConfirmation,
    StudentAnalysisReview,
    StudentFileSummary,
    StudentMatchSummary,
    StudentPageSummary,
    StudentProfileSummary,
    StudentReviewItem,
    StudentSubmissionSummary,
    ThemeCard,
    ThemeSearchResult,
)
from .desktop_api.contracts import DesktopNativeImportFile as DesktopNativeImportFile
from .desktop_api.contracts import _error_code as _error_code
from .desktop_api.contracts import _safe_int as _safe_int
from .desktop_api.imports import ImportOperations
from .desktop_api.imports import (
    _normalize_visual_failure_codes as _normalize_visual_failure_codes,
)
from .desktop_api.imports import (
    _visual_failure_codes_from_blockers as _visual_failure_codes_from_blockers,
)
from .desktop_api.imports import _visual_source_projection as _visual_source_projection
from .desktop_api.library import LibraryOperations
from .desktop_api.papers import PaperOperations
from .desktop_api.preparation import PreparationOperations
from .desktop_api.profiles import ProfileOperations
from .desktop_api.questions import QuestionOperations
from .desktop_api.students import StudentOperations
from .desktop_paths import DesktopPaths
from .desktop_registry_cache import DesktopRegistryCache
from .desktop_state import DesktopStateStore
from .desktop_student_practice import DesktopStudentPractice
from .desktop_visual_import_adapters import (
    LocalPageRendererV2Adapter,
    NativeWordHandoutImporterAdapter,
)
from .json_codec import canonical_digest as _canonical_digest
from .master_direct_visual_scan import MasterDirectVisualScanReader
from .master_wave1_workbench import MasterWave1WorkbenchReader
from .model_provider_settings import ModelProviderSettingsStore
from .paper_export_workbench import PaperExportJobManager
from .question_search_workbench import QuestionSearchWorkbench
from .reference_answer_images import answer_presentation_fingerprint
from .supplemental_visual_scan import SupplementalVisualScanReader
from .theme_workbench import ThemeWorkbenchReader

_PAPER_EXPORT_WAIT_SECONDS = 180.0
_PAPER_EXPORT_CANCEL_WAIT_SECONDS = 2.0
_VISUAL_FAILURE_MANIFEST_MAX_BYTES = 8 * 1024 * 1024
# Full Word batches include native text/inspection records, beyond a failure
# summary. Keep that read bounded without rejecting saved multi-document work.
_VISUAL_BATCH_MANIFEST_MAX_BYTES = 128 * 1024 * 1024


class DesktopWorkbenchFacade(
    LibraryOperations,
    ProfileOperations,
    ImportOperations,
    QuestionOperations,
    StudentOperations,
    BlueprintOperations,
    PaperOperations,
    PreparationOperations,
):
    """Own the injected services, lifecycle and shared resource limits for one window.

    Domain classes expose methods against the same live service instances. They
    never start their own reader pool, profile, transaction or Qt event loop.
    """

    @staticmethod
    def _read_manifest_bytes(path: Path, *, diagnostics: bool = False) -> bytes:
        limit = _VISUAL_FAILURE_MANIFEST_MAX_BYTES if diagnostics else _VISUAL_BATCH_MANIFEST_MAX_BYTES
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("oversized manifest")
        return raw

    @staticmethod
    def _export_timeout(*, cancelling: bool = False) -> float:
        return _PAPER_EXPORT_CANCEL_WAIT_SECONDS if cancelling else _PAPER_EXPORT_WAIT_SECONDS

    def __init__(
        self,
        paths: DesktopPaths,
        *,
        theme_reader: Any | None = None,
        supplemental_reader: Any | None = None,
        curriculum_reader: Any | None = None,
        search_reader: Any | None = None,
        provider_store: ProviderSettingsPort | None = None,
        state_store: DesktopStateStore | None = None,
        registry_cache: DesktopRegistryCache | None = None,
        paper_export_jobs: Any | None = None,
        wave_visual_reader: Any | None = None,
        wave_crop_reader: Any | None = None,
        master_workbench_reader: Any | None = None,
        master_direct_reader: Any | None = None,
        visual_import_transport: Any | None = None,
        visual_import_renderer: Any | None = None,
        visual_import_native_importer: Any | None = None,
        preparation_manager: Any | None = None,
        preparation_renderer: Any | None = None,
        preparation_transport: Any | None = None,
        student_analysis_manager: Any | None = None,
        student_analysis_renderer: Any | None = None,
        student_analysis_transport: Any | None = None,
        connection_test_transport: Any | None = None,
        blueprint_transport: Any | None = None,
        blueprint_review_transport: Any | None = None,
    ) -> None:
        self.paths = paths
        self.paths.validate_read_roots()
        self.paths.ensure_mutable_roots()
        if theme_reader is None:
            native_master = master_workbench_reader or MasterWave1WorkbenchReader(
                paths.shchem_root
            )
            native_direct = master_direct_reader or MasterDirectVisualScanReader(
                paths.shchem_root,
                master_workbench=native_master,
                include_archived_candidates=True,
            )
            theme_reader = ThemeWorkbenchReader(
                paths.shchem_root,
                master_workbench=native_master,
                direct_scans=native_direct,
            )
        self._themes = theme_reader
        self._supplemental = supplemental_reader or SupplementalVisualScanReader(
            paths.shchem_root
        )
        self._curriculum = curriculum_reader or CurriculumWorkbenchReader(
            paths.shchem_root
        )
        self._search = search_reader or QuestionSearchWorkbench()
        self._providers = provider_store or ModelProviderSettingsStore(
            paths.settings_root,
            project_root=paths.workspace_root,
            usage_root=paths.state_root / "model-usage-v1",
        )
        self._state = state_store or DesktopStateStore(paths.state_root)
        self._connection_test_transport = connection_test_transport
        self._connection_test_lock = threading.Lock()
        self._blueprint_transport = blueprint_transport
        self._blueprint_review_transport = blueprint_review_transport
        self._blueprint_generation_lock = threading.Lock()
        self._registry_cache = registry_cache or DesktopRegistryCache(paths.state_root)
        self._paper_export_jobs = paper_export_jobs or PaperExportJobManager(
            paths.state_root
        )
        # The default ThemeWorkbenchReader already owns the same immutable
        # readers needed by export.  Reuse them when available, while keeping
        # narrow injection points for the native facade tests.
        self._wave_visual = wave_visual_reader or getattr(
            self._themes, "wave_scans", None
        )
        self._wave_crops = wave_crop_reader or getattr(
            self._themes, "wave_review", None
        )
        self._master_workbench = master_workbench_reader or getattr(
            self._themes, "master_workbench", None
        )
        self._master_direct = master_direct_reader or getattr(
            self._themes, "direct_scans", None
        )
        self._visual_import_transport = visual_import_transport
        self._visual_import_renderer = (
            visual_import_renderer
            or LocalPageRendererV2Adapter(
                temporary_parent=paths.state_root / "visual-import-v2" / "temporary"
            )
        )
        self._visual_import_native_importer = (
            visual_import_native_importer
            or NativeWordHandoutImporterAdapter(
                paths.state_root / "word-handout-import",
                temporary_parent=paths.state_root / "visual-import-v2" / "temporary",
            )
        )
        self._visual_egress_service = None
        self._visual_egress_lock = threading.RLock()
        self._import_preview_lock = threading.RLock()
        self._preparation_manager = preparation_manager
        self._preparation_renderer = preparation_renderer
        self._preparation_transport = preparation_transport
        self._preparation_lock = threading.RLock()
        self._student_analysis_manager = student_analysis_manager
        self._student_analysis_renderer = student_analysis_renderer
        self._student_analysis_transport = student_analysis_transport
        self._student_analysis_lock = threading.RLock()
        self._student_analysis_closed = False
        self._reader_stop_event = threading.Event()
        # The curriculum tree is immutable for the active local snapshot.  A
        # small in-process cache keeps opening the library filter and changing
        # between scopes instantaneous after the first read, while the
        # underlying CurriculumWorkbenchReader remains the sole authority for
        # explicit mapping edges.
        self._curriculum_catalog_cache: dict[str, Any] | None = None
        self._library_views: dict[str, tuple[Any, ...]] = {}
        self._library_view_lock = threading.RLock()
        self._student_practice = DesktopStudentPractice(self)
        self._cache_maintenance_service()

    @staticmethod
    def _with_presentation_snapshot(catalog: dict[str, Any]) -> dict[str, Any]:
        """Bind native display recipes without altering the source catalog.

        The existing snapshot field is accepted by both the native basket and
        the export workbench. Strip that field before hashing so a catalog that
        already passed this helper is not wrapped in a second snapshot hash.
        """
        source_catalog = dict(catalog)
        source_catalog.pop("data_snapshot_id", None)
        fingerprint = presentation_fingerprint(source_catalog)
        answer_fingerprint = answer_presentation_fingerprint(source_catalog)
        if fingerprint is None and answer_fingerprint is None:
            return catalog
        source_catalog["data_snapshot_id"] = _canonical_digest(
            {
                "catalog": source_catalog,
                "presentation_fingerprint": fingerprint,
                **({"answer_presentation_fingerprint": answer_fingerprint} if answer_fingerprint else {}),
            }
        )
        return source_catalog

    def stop_background_readers(self) -> None:
        """Signal before joining Qt tasks or taking the student manager lock."""

        self._reader_stop_event.set()
        stop_exports = getattr(self._paper_export_jobs, "shutdown", None)
        if callable(stop_exports):
            stop_exports(wait=False)

    def shutdown(self) -> None:
        """Stop the one facade-owned student executor exactly once."""

        self.stop_background_readers()
        self._student_practice.clear()
        with self._student_analysis_lock:
            if self._student_analysis_closed:
                return
            self._student_analysis_closed = True
            manager = self._student_analysis_manager
        if manager is not None:
            operation = getattr(manager, "shutdown", None)
            if callable(operation):
                operation()

    @property
    def state_store(self) -> DesktopStateStore:
        return self._state

    def _cache_maintenance_service(self):
        from .desktop_cache_maintenance import DesktopCacheMaintenance
        service = self.__dict__.get("_desktop_cache_maintenance")
        if service is None:
            service = self.__dict__.setdefault("_desktop_cache_maintenance", DesktopCacheMaintenance(
                self.paths.state_root, busy=self._cache_maintenance_busy,
                invalidate=self._invalidate_published_cache_generation,
            ))
        return service

    def _cache_maintenance_busy(self):
        # Direct facade callers share the same conservative busy rule as the
        # settings UI. Never cancel readers or reset their stop-event here.
        import sys
        current = threading.get_ident()
        modules = {
            "desktop_word_questions", "desktop_word_catalog_index", "desktop_word_preview_cache",
            "desktop_registry_cache", "desktop_mixed_paper_service", "desktop_word_semantic_tags",
            "desktop_word_source_locations", "desktop_word_source_reference",
            "desktop_explorer_index",
        }
        # Refer to the actual readers. Source-file moves must not change the
        # busy check or count similarly named methods on unrelated windows.
        readers = {
            QuestionOperations.imported_word_preview.__code__,
            LibraryOperations._read_desktop_registry.__code__,
            LibraryOperations.load_desktop_registry.__code__,
        }
        for thread_id, frame in sys._current_frames().items():
            if thread_id == current:
                continue
            while frame is not None:
                module = frame.f_globals.get("__name__", "").rsplit(".", 1)[-1]
                if module in modules or frame.f_code in readers:
                    return True
                frame = frame.f_back
        return False

    def _word_cache_identity_lock(self):
        return self.__dict__.setdefault("_word_cache_slot_lock", threading.RLock())

    @staticmethod
    def _clear_detached_word_cache(service):
        # An active reader owns its captured instance until it finishes. Its
        # private projections may be reclaimed with that object; never wait
        # for its Word/state/Office lock or cancel that task to reclaim them.
        if service is not None and service._lock.acquire(blocking=False):
            try:
                service._cache.clear()
                service._locations.clear()
                service._last_index_statistics.clear()
            finally:
                service._lock.release()

    def _invalidate_published_cache_generation(self, categories):
        # Snapshot identity before metadata I/O. Another maintenance/factory
        # can publish a newer object while this notification reads its token.
        captured = self.__dict__.get("_word_question_service")
        self._invalidate_maintained_caches(
            categories, word_epoch=self.desktop_cache_epoch("word"),
            word_service_snapshot=(captured,),
        )

    def _invalidate_maintained_caches(self, categories, *, word_epoch=None, word_service_snapshot=None):
        if categories.intersection({"word_previews", "word_catalog"}):
            with self._word_cache_identity_lock():
                service = self.__dict__.get("_word_question_service")
                # A delayed maintenance notification must not erase a factory
                # instance already bound to the published new generation.
                if word_service_snapshot is not None and service is not word_service_snapshot[0]:
                    service = None
                elif (service is not None and word_epoch is not None
                        and getattr(service, "_desktop_cache_epoch", None) == word_epoch):
                    service = None
                else:
                    service = self.__dict__.pop("_word_question_service", None)
            self._clear_detached_word_cache(service)
        if "registry" in categories:
            self._curriculum_catalog_cache = None
            with self._library_view_lock:
                self._library_views.clear()

    def plan_desktop_cache_cleanup(self):
        return self._cache_maintenance_service().plan()

    def clear_desktop_caches(self, plan_id, revision, categories):
        return self._cache_maintenance_service().execute(plan_id, revision, categories)

    def desktop_cache_epoch(self, scope="word"):
        """Read bounded generation metadata; never invalidate or wait for readers."""
        return self._cache_maintenance_service().epoch(scope)


def build_default_facade(paths: DesktopPaths | None = None) -> DesktopWorkbenchFacade:
    return DesktopWorkbenchFacade(paths or DesktopPaths.discover())


__all__ = [
    "DESKTOP_REGISTRY_SCHEMA",
    "DESKTOP_SCOPES",
    "IMPORT_STATES",
    "PERSONAL_HANDOUT_SCOPE",
    "PRIMARY_NAVIGATION",
    "CurriculumSectionSummary",
    "CurriculumStatus",
    "DesktopFacadeError",
    "DesktopRegistry",
    "DesktopVisualImportReceipt",
    "DesktopVisualImportSourceSummary",
    "DesktopWorkbenchFacade",
    "DraftReceipt",
    "PaperPreview",
    "PreparationAvailability",
    "PreparationTaskSummary",
    "ProductStatus",
    "ProviderProfileInput",
    "ProviderProfileSummary",
    "StudentAnalysisConfirmation",
    "StudentAnalysisReview",
    "StudentFileSummary",
    "StudentMatchSummary",
    "StudentPageSummary",
    "StudentProfileSummary",
    "StudentReviewItem",
    "StudentSubmissionSummary",
    "ThemeCard",
    "ThemeSearchResult",
    "build_default_facade",
]
