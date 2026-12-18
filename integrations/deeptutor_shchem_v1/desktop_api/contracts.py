"""Shared desktop value objects and errors. No window or application state."""

from __future__ import annotations

import re
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from ..desktop_provider_probe import ProviderConnectionResult
from ..desktop_review_evidence import ReviewRegion

PRIMARY_NAVIGATION = ("首页", "题库", "组卷", "学生分析", "备课")
DESKTOP_SCOPES = ("master", "wave1", "supplemental")
PERSONAL_HANDOUT_SCOPE = "personal_handouts"
DESKTOP_REGISTRY_SCHEMA = "shchem.desktop-product-status.v1"
_SAFE_ERROR_CODE = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_VISUAL_IMPORT_DRAFT_PREFIX = "visual-import-v2:"
_VISUAL_IMPORT_DRAFT_SCHEMA = "shchem.desktop-visual-import-draft.v1"
IMPORT_STATES = (
    "native_text_complete",
    "hybrid_visual_required",
    "visual_only_required",
)


class DesktopFacadeError(RuntimeError):
    def __init__(self, code: str, message_zh: str) -> None:
        super().__init__(message_zh)
        self.code = code
        self.message_zh = message_zh


class ProviderSettingsPort(Protocol):
    def list_metadata(self) -> list[dict[str, Any]]: ...

    def upsert_metadata(
        self, value: Mapping[str, Any], *, expected_revision: str | None
    ) -> dict[str, Any]: ...

    def put_credential(
        self, profile_id: str, secret: str, *, expected_revision: str
    ) -> dict[str, Any]: ...

    def delete_credential(
        self, profile_id: str, *, expected_revision: str
    ) -> dict[str, Any]: ...

    def borrow_invocation_context(
        self, profile_id: str, *, expected_revision: str
    ) -> AbstractContextManager[Any]: ...


@dataclass(frozen=True)
class ProductStatus:
    product_id: str
    label_zh: str
    loaded: bool
    papers: int | None
    themes: int | None
    atomic_parts: int | None
    pending_parent_review: int | None
    message_zh: str
    error_code: str | None = None


@dataclass(frozen=True)
class CurriculumStatus:
    loaded: bool
    volumes: int | None
    chapters: int | None
    sections: int | None
    mapped_atomic_parts: int | None
    message_zh: str
    error_code: str | None = None


@dataclass(frozen=True)
class DesktopRegistry:
    schema_version: str
    loaded_at: str
    products: tuple[ProductStatus, ...]
    curriculum: CurriculumStatus
    cross_scope_sum_allowed: bool = False

    @property
    def fully_loaded(self) -> bool:
        return self.curriculum.loaded and all(item.loaded for item in self.products)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "loaded_at": self.loaded_at,
            "products": [asdict(item) for item in self.products],
            "curriculum": asdict(self.curriculum),
            "combined_atomic_total": None,
            "cross_scope_sum_allowed": self.cross_scope_sum_allowed,
        }


@dataclass(frozen=True)
class ThemeCard:
    key: str
    scope: str
    title_zh: str
    paper_title_zh: str
    source_zh: str
    atomic_total: int
    atomic_matched: int
    shared_context_zh: str
    page_zh: str
    # Opaque identity/snapshot values are for reopening a basket and are never
    # rendered in the native teacher UI.  Defaults keep older injected cards
    # source-compatible.
    source_identity_sha256: str = ""
    data_snapshot_id: str = ""
    # Canonical inventory remains atomic_total; grouped direct/Wave aliases
    # may expose more independently answerable units in the native viewer.
    display_atomic_units: int = 0
    preview_zh: str = ""
    tags_zh: tuple[str, ...] = ()


@dataclass(frozen=True)
class ThemeSearchResult:
    scope: str
    query: str
    total_themes: int
    matched_atomic_parts: int
    cards: tuple[ThemeCard, ...]
    has_more: bool
    pending_atomic_parts: int = 0
    pending_matched_atomic_parts: int = 0
    next_cursor: str | None = None
    facets: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderProfileInput:
    provider_name: str
    base_url: str
    model_id: str
    api_style: str = "responses"
    profile_id: str = "desktop-default"
    vision_enabled: bool = True
    key_value: str = field(default="", repr=False, compare=False)
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None


@dataclass(frozen=True)
class ProviderProfileSummary:
    profile_id: str
    provider_name: str
    base_url: str
    model_id: str
    api_style: str
    capabilities: tuple[str, ...]
    key_saved: bool
    revision: str
    last_connection_test: ProviderConnectionResult | None = None
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None


@dataclass(frozen=True)
class DraftReceipt:
    draft_id: str
    kind: str
    saved_at: str
    state: str
    message_zh: str


@dataclass(frozen=True)
class PaperPreview:
    preview_id: str
    title_zh: str
    mode_zh: str
    theme_count: int
    theme_titles: tuple[str, ...]
    export_ready: bool
    blockers: tuple[str, ...]
    # Rich native projection fields were added after the first desktop shell.
    # Defaults keep existing facade callers source-compatible while allowing
    # the Qt composer to render the complete theme/question hierarchy.
    preview_model: Mapping[str, Any] = field(default_factory=dict)
    preview_hash: str = ""
    approved: bool = False


@dataclass(frozen=True)
class PreparationAvailability:
    provider_ready: bool
    renderer_ready: bool
    message_zh: str


@dataclass(frozen=True)
class PreparationTaskSummary:
    task_id: str
    status: str
    title_zh: str
    output_kind: str
    created_at: str
    updated_at: str
    progress_percent: int
    message_zh: str
    artifact_ids: tuple[str, ...] = ()
    slide_count: int = 0
    retryable: bool = False
    source_kind: str | None = None
    candidate_only: bool = True
    teacher_review_required: bool = True
    publication_allowed: bool = False
    returned_candidate_available: bool = False


@dataclass(frozen=True)
class StudentProfileSummary:
    """Teacher-facing anonymous profile; the identifier is an action token only."""

    student_id: str = field(repr=False)
    label_zh: str
    grade: str
    retention_days: int
    created_at: str


@dataclass(frozen=True)
class StudentFileSummary:
    """One locally archived source file without its former local path or name."""

    file_id: str = field(repr=False)
    role: str
    role_zh: str
    state: str
    page_count: int


@dataclass(frozen=True)
class StudentPageSummary:
    """A safe UI page descriptor.

    ``sha256`` is an opaque exact-pixel action binding.  It is intentionally
    excluded from ``repr`` and must never be rendered in the teacher UI.
    """

    file_id: str = field(repr=False)
    sha256: str = field(repr=False)
    role: str
    role_zh: str
    ordinal: int
    page_number: int
    label_zh: str
    mime_type: str
    width: int
    height: int


@dataclass(frozen=True)
class StudentMatchSummary:
    """Editable page pairing with domain-owned identifiers kept opaque."""

    match_id: str = field(repr=False)
    question_page_sha256: str = field(repr=False)
    student_work_page_sha256: str = field(repr=False)
    reference_answer_page_sha256: str | None = field(repr=False)
    label_zh: str
    question_number_hint: str
    maximum_score: float


@dataclass(frozen=True)
class StudentSubmissionSummary:
    """Closed desktop projection of a private student submission."""

    student_id: str = field(repr=False)
    submission_id: str = field(repr=False)
    revision: str = field(repr=False)
    status: str
    status_zh: str
    message_zh: str
    created_at: str
    updated_at: str
    files: tuple[StudentFileSummary, ...]
    pages: tuple[StudentPageSummary, ...]
    matches: tuple[StudentMatchSummary, ...]
    page_counts_by_role: Mapping[str, int]
    match_count: int
    scoring_confirmed_count: int
    diagnostic_confirmed_count: int
    candidate_available: bool
    can_confirm_matching: bool
    can_analyze: bool
    can_retry: bool
    can_cancel: bool


@dataclass(frozen=True)
class StudentAnalysisConfirmation:
    """Frozen, exact-page/provider confirmation prepared before any egress."""

    student_id: str = field(repr=False)
    submission_id: str = field(repr=False)
    expected_revision: str = field(repr=False)
    provider_profile_id: str = field(repr=False)
    provider_revision: str = field(repr=False)
    page_sha256: tuple[str, ...] = field(repr=False)
    provider_label_zh: str
    total_page_count: int
    page_counts_by_role: Mapping[str, int]
    student_label_zh: str
    retention_days: int
    message_zh: str
    pages: tuple[StudentPageSummary, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class StudentReviewItem:
    """Teacher-visible projection of one model candidate and append-only review."""

    match_id: str = field(repr=False)
    latest_scoring_decision_id: str | None = field(default=None, repr=False)
    label_zh: str = ""
    question_number: str = ""
    maximum_score: float = 0.0
    suggested_score: float | None = None
    suggested_score_withheld: bool = False
    confidence: float | None = None
    observation_zh: str = ""
    chemistry_observations_zh: tuple[str, ...] = ()
    scoring_points_zh: tuple[str, ...] = ()
    error_hypotheses_zh: tuple[str, ...] = ()
    blockers_zh: tuple[str, ...] = ()
    latest_teacher_score: float | None = None
    latest_diagnostic_decision: str | None = None
    diagnostic_requires_reconfirmation: bool = False
    latest_score_reason_zh: str = ""
    latest_diagnostic_note_zh: str = ""
    evidence_regions: tuple[ReviewRegion, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class StudentAnalysisReview:
    student_id: str = field(repr=False)
    submission_id: str = field(repr=False)
    revision: str = field(repr=False)
    status: str
    status_zh: str
    message_zh: str
    items: tuple[StudentReviewItem, ...]
    candidate_blockers_zh: tuple[str, ...]
    scoring_confirmed_count: int
    diagnostic_confirmed_count: int
    review_complete: bool
    candidate_only: bool = True
    long_term_update_allowed: bool = False


@dataclass(frozen=True)
class CurriculumSectionSummary:
    section_key: str = field(repr=False)
    display_label_zh: str


@dataclass(frozen=True)
class DesktopVisualImportSourceSummary:
    role: str
    order_index: int
    filename: str
    import_state: str


@dataclass(frozen=True)
class DesktopNativeImportFile:
    source_id: str = field(repr=False)
    filename: str
    status: str
    attempt_count: int
    error_code: str = field(default="", repr=False)
    attempt_count_known: bool = True


@dataclass(frozen=True)
class DesktopVisualImportReceipt:
    """Display summary with opaque retry tokens, without source paths or bytes."""

    batch_id: str
    source_type: str
    status: str
    visual_status: str
    source_count: int
    native_quick_count: int
    visual_queue_count: int
    sources: tuple[DesktopVisualImportSourceSummary, ...]
    message_zh: str
    candidate_only: bool = True
    central_question_bank_write: bool = False
    failure_codes: tuple[str, ...] = ()
    native_failed_count: int = 0
    native_completed_count: int = 0
    native_files: tuple[DesktopNativeImportFile, ...] = ()
    native_revision: str = field(default="", repr=False)
    created_at: str = ""
    # Ephemeral explanation of this confirmation, never persisted as a receipt
    # or used as authority for source/range/teacher-label identity.
    import_review: dict[str, Any] | None = field(default=None, repr=False, compare=False)

    def as_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "source_type": self.source_type,
            "status": self.status,
            "visual_status": self.visual_status,
            "source_count": self.source_count,
            "native_quick_count": self.native_quick_count,
            "visual_queue_count": self.visual_queue_count,
            "sources": [asdict(item) for item in self.sources],
            "message_zh": self.message_zh,
            "candidate_only": self.candidate_only,
            "central_question_bank_write": self.central_question_bank_write,
            "failure_codes": list(self.failure_codes),
            "native_failed_count": self.native_failed_count,
            "native_completed_count": self.native_completed_count,
            "native_files": [asdict(item) for item in self.native_files],
            "native_revision": self.native_revision,
            "created_at": self.created_at,
        }


def _error_code(error: BaseException) -> str:
    value = getattr(error, "code", None)
    if isinstance(value, str) and _SAFE_ERROR_CODE.fullmatch(value):
        return value
    return type(error).__name__


def _safe_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None
