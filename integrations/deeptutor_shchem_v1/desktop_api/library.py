"""Registry, curriculum lookup, themes and the shared basket."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from ..desktop_library import (
    LibraryImage,
    LibraryThemeDetail,
    answer_image_descriptors,
    build_theme_detail,
    image_descriptors,
)
from ..desktop_library_session import snapshot_reader_graph
from ..desktop_state import utc_now
from ..json_codec import canonical_digest as _canonical_digest
from ..question_search_workbench import VALUE_LABELS_ZH
from ..reader_cancellation import (
    ReadCancelled,
    ReaderThreadPoolExecutor,
    check_read_cancelled,
    read_cancel_scope,
)
from .contracts import (
    DESKTOP_REGISTRY_SCHEMA,
    DESKTOP_SCOPES,
    PERSONAL_HANDOUT_SCOPE,
    CurriculumStatus,
    DesktopFacadeError,
    DesktopRegistry,
    PaperPreview,
    ProductStatus,
    ThemeCard,
    ThemeSearchResult,
    _error_code,
    _safe_int,
)

_SCOPE_LABELS = {
    "master": "主索引题库",
    "wave1": "精细标注题库",
    "supplemental": "补充资料题库",
}


class LibraryOperations:
    """Registry, curriculum lookup, themes and the shared basket."""

    def _load_theme_scope(self, scope: str) -> dict[str, Any]:
        # One catalog operation shares validated dependency snapshots just as
        # a detail view does. Never patch the app readers or cache across calls:
        # a later search must revalidate and observe changed source inputs.
        if scope == "supplemental":
            (reader,) = snapshot_reader_graph((self._supplemental,))
            return self._with_presentation_snapshot(reader.theme_groups())
        if scope in {"master", "wave1"}:
            (reader,) = snapshot_reader_graph((self._themes,))
            return self._with_presentation_snapshot(reader.groups(scope))
        raise DesktopFacadeError("scope_invalid", "题库范围不正确。")

    @staticmethod
    def _product_status(scope: str, value: dict[str, Any]) -> ProductStatus:
        counts = value.get("counts")
        if not isinstance(counts, dict) or value.get("scope") != scope:
            raise DesktopFacadeError(
                "product_projection_invalid", "题库状态格式不正确。"
            )
        return ProductStatus(
            product_id=scope,
            label_zh=_SCOPE_LABELS[scope],
            loaded=True,
            papers=_safe_int(counts.get("papers")),
            themes=_safe_int(counts.get("theme_groups")),
            atomic_parts=_safe_int(counts.get("atomic_parts")),
            pending_parent_review=_safe_int(counts.get("unassigned_atomic_parts")),
            message_zh="已从本地题库读取",
        )

    @staticmethod
    def _failed_product(scope: str, error: BaseException) -> ProductStatus:
        return ProductStatus(
            product_id=scope,
            label_zh=_SCOPE_LABELS[scope],
            loaded=False,
            papers=None,
            themes=None,
            atomic_parts=None,
            pending_parent_review=None,
            message_zh="本地题库暂时无法读取，可稍后重试。",
            error_code=_error_code(error),
        )

    @staticmethod
    def _registry_from_cache(value: Mapping[str, Any]) -> DesktopRegistry | None:
        if value.get("schema_version") != DESKTOP_REGISTRY_SCHEMA:
            return None
        raw_products = value.get("products")
        raw_curriculum = value.get("curriculum")
        loaded_at = value.get("loaded_at")
        if (
            not isinstance(raw_products, list)
            or not isinstance(raw_curriculum, dict)
            or not isinstance(loaded_at, str)
        ):
            return None
        products: list[ProductStatus] = []
        for raw in raw_products:
            if not isinstance(raw, dict) or raw.get("product_id") not in DESKTOP_SCOPES:
                return None
            required = {
                "label_zh",
                "loaded",
                "papers",
                "themes",
                "atomic_parts",
                "pending_parent_review",
                "message_zh",
                "error_code",
            }
            if not required.issubset(raw):
                return None
            if type(raw.get("loaded")) is not bool:
                return None
            products.append(
                ProductStatus(
                    product_id=str(raw["product_id"]),
                    label_zh=str(raw["label_zh"]),
                    loaded=raw["loaded"],
                    papers=_safe_int(raw.get("papers")),
                    themes=_safe_int(raw.get("themes")),
                    atomic_parts=_safe_int(raw.get("atomic_parts")),
                    pending_parent_review=_safe_int(raw.get("pending_parent_review")),
                    message_zh=str(raw["message_zh"]),
                    error_code=(
                        str(raw["error_code"])
                        if isinstance(raw.get("error_code"), str)
                        else None
                    ),
                )
            )
        required_curriculum = {
            "loaded",
            "volumes",
            "chapters",
            "sections",
            "mapped_atomic_parts",
            "message_zh",
            "error_code",
        }
        if (
            not required_curriculum.issubset(raw_curriculum)
            or type(raw_curriculum.get("loaded")) is not bool
        ):
            return None
        curriculum = CurriculumStatus(
            loaded=raw_curriculum["loaded"],
            volumes=_safe_int(raw_curriculum.get("volumes")),
            chapters=_safe_int(raw_curriculum.get("chapters")),
            sections=_safe_int(raw_curriculum.get("sections")),
            mapped_atomic_parts=_safe_int(raw_curriculum.get("mapped_atomic_parts")),
            message_zh=str(raw_curriculum["message_zh"]),
            error_code=(
                str(raw_curriculum["error_code"])
                if isinstance(raw_curriculum.get("error_code"), str)
                else None
            ),
        )
        if len(products) != len(DESKTOP_SCOPES):
            return None
        return DesktopRegistry(
            schema_version=DESKTOP_REGISTRY_SCHEMA,
            loaded_at=loaded_at,
            products=tuple(products),
            curriculum=curriculum,
            cross_scope_sum_allowed=False,
        )

    def load_desktop_registry(self, *, force_refresh: bool = False) -> DesktopRegistry:
        """Read real local products and curriculum without a transport layer."""

        with read_cancel_scope(self._reader_stop_event):
            return self._read_desktop_registry(force_refresh=force_refresh)

    def _read_desktop_registry(self, *, force_refresh: bool) -> DesktopRegistry:
        if not force_refresh:
            cached = self._registry_cache.read()
            if cached is not None:
                projected = self._registry_from_cache(cached)
                if projected is not None:
                    return projected

        with ReaderThreadPoolExecutor(
            max_workers=4, thread_name_prefix="shchem-desktop-read"
        ) as pool:
            product_futures = {
                scope: pool.submit(self._load_theme_scope, scope)
                for scope in DESKTOP_SCOPES
            }
            curriculum_future = pool.submit(self._curriculum.catalog)
            products: list[ProductStatus] = []
            for scope in DESKTOP_SCOPES:
                try:
                    products.append(
                        self._product_status(scope, product_futures[scope].result())
                    )
                except ReadCancelled:
                    raise
                except Exception as exc:  # noqa: BLE001 - isolate product cards
                    products.append(self._failed_product(scope, exc))
            try:
                curriculum = curriculum_future.result()
                counts = curriculum.get("counts")
                if not isinstance(counts, dict):
                    raise DesktopFacadeError(
                        "curriculum_projection_invalid", "教材目录状态格式不正确。"
                    )
                curriculum_status = CurriculumStatus(
                    loaded=True,
                    volumes=_safe_int(counts.get("volumes")),
                    chapters=_safe_int(counts.get("chapters")),
                    sections=_safe_int(counts.get("sections")),
                    mapped_atomic_parts=_safe_int(counts.get("active_atomic_mappings")),
                    message_zh="已从本地教材目录读取",
                )
            except ReadCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - isolate curriculum status
                curriculum_status = CurriculumStatus(
                    loaded=False,
                    volumes=None,
                    chapters=None,
                    sections=None,
                    mapped_atomic_parts=None,
                    message_zh="教材目录暂时无法读取，可稍后重试。",
                    error_code=_error_code(exc),
                )
        check_read_cancelled()
        registry = DesktopRegistry(
            schema_version=DESKTOP_REGISTRY_SCHEMA,
            loaded_at=utc_now(),
            products=tuple(products),
            curriculum=curriculum_status,
        )
        if registry.fully_loaded:
            try:
                self._registry_cache.write(registry.as_dict())
            except OSError:
                # A read-only or unavailable personal state directory must
                # not prevent the teacher from viewing the live projection.
                pass
        return registry

    @staticmethod
    def _source_label(item: dict[str, Any]) -> str:
        metadata = item.get("source_metadata")
        if not isinstance(metadata, dict):
            return "来源待核验"
        values = [metadata.get(key) for key in ("year", "region", "paper_type")]
        safe: list[str] = []
        for value in values:
            if not isinstance(value, (str, int)) or not value:
                continue
            text = str(value).strip()
            # Some legacy projections use the machine sentinel ``unknown``.
            # It is useful in the data contract but should never leak into a
            # teacher-facing source label; keep the whole label in Chinese.
            if text.casefold() in {"unknown", "none", "null", "pending"}:
                continue
            safe.append(VALUE_LABELS_ZH.get(text, text))
        return " · ".join(safe) if safe else "来源待核验"

    @staticmethod
    def _page_label(item: dict[str, Any]) -> str:
        theme = item.get("theme")
        span = theme.get("page_span") if isinstance(theme, dict) else None
        if not isinstance(span, dict):
            return "页码待核验"
        # Native readers expose page_numbers; older fixtures used pages.
        # Do not infer intermediate pages from a start/end range.
        pages = span.get("page_numbers", span.get("pages"))
        if (
            isinstance(pages, list)
            and pages
            and all(type(page) is int and page > 0 for page in pages)
        ):
            return "第 " + "、".join(str(page) for page in pages) + " 页"
        return "页码待核验"

    def search_themes(
        self,
        *,
        scope: str = "master",
        query: str = "",
        limit: int = 30,
        volume_id: str | None = None,
        chapter_id: str | None = None,
        section: str | None = None,
        mapping_status: str | None = None,
        curriculum: Mapping[str, str] | None = None,
        filters: Mapping[str, list[str]] | None = None,
        cursor: str | None = None,
    ) -> ThemeSearchResult:
        """Search complete theme cards, optionally by explicit textbook edges.

        ``volume_id``/``chapter_id``/``section`` are passed verbatim to the
        curriculum reader's public search contract.  In particular, the
        facade never derives a section from a K tag, title, filename, or
        question text.  The optional selector is intentionally unavailable to
        the personal Word-handout lane, whose native text candidates do not
        carry canonical textbook mappings.
        """
        selector: dict[str, str] = {}
        if curriculum is not None:
            if not isinstance(curriculum, Mapping):
                raise DesktopFacadeError(
                    "curriculum_selector_invalid", "教材筛选条件不正确。"
                )
            allowed_keys = {
                "volume_id",
                "chapter_id",
                "section",
                "mapping_status",
            }
            if set(curriculum) - allowed_keys:
                raise DesktopFacadeError(
                    "curriculum_selector_invalid", "教材筛选条件不正确。"
                )
            for key, value in curriculum.items():
                if not isinstance(value, str) or not value.strip():
                    raise DesktopFacadeError(
                        "curriculum_selector_invalid", "教材筛选条件不正确。"
                    )
                selector[key] = value.strip()
        for key, value in (
            ("volume_id", volume_id),
            ("chapter_id", chapter_id),
            ("section", section),
            ("mapping_status", mapping_status),
        ):
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise DesktopFacadeError(
                        "curriculum_selector_invalid", "教材筛选条件不正确。"
                    )
                if key in selector and selector[key] != value.strip():
                    raise DesktopFacadeError(
                        "curriculum_selector_conflict", "教材筛选条件存在冲突。"
                    )
                selector[key] = value.strip()
        if scope == PERSONAL_HANDOUT_SCOPE:
            if filters or cursor:
                raise DesktopFacadeError("personal_filter_route", "请在个人题库入口使用教学标签筛选。")
            if selector:
                raise DesktopFacadeError(
                    "curriculum_not_supported_for_personal_scope",
                    "我的讲义尚未建立教材目录映射，请先清除教材筛选。",
                )
            return self.search_personal_handouts(query=query, limit=limit)
        if scope not in DESKTOP_SCOPES:
            raise DesktopFacadeError("scope_invalid", "题库范围不正确。")
        normalized_query = query.strip()
        payload: dict[str, Any] = {
            "scope": scope,
            "filters": dict(filters or {}),
            "limit": max(1, min(int(limit), 50)),
        }
        if cursor is not None:
            payload["cursor"] = cursor
        if normalized_query:
            payload["q"] = normalized_query
        if selector:
            payload["curriculum"] = selector
        source_snapshots: dict[str, str] = {}

        def load_search_scope(source_scope: str) -> dict[str, Any]:
            catalog = self._load_theme_scope(source_scope)
            source_snapshots[source_scope] = self._paper_catalog_snapshot_id(catalog)
            return catalog

        search_kwargs: dict[str, Any] = {
            "theme_loader": load_search_scope,
            "complete_themes_only": True,
        }
        if selector:
            search_kwargs["curriculum_loader"] = self._curriculum_search
        value = self._search.search(payload, **search_kwargs)
        cards: list[ThemeCard] = []
        snapshot_id = value.get("data_snapshot_id")
        snapshot_id = snapshot_id if isinstance(snapshot_id, str) else ""
        for item in value.get("items", []):
            if not isinstance(item, dict):
                continue
            if item.get("group_kind", "theme") != "theme":
                raise DesktopFacadeError(
                    "theme_search_projection_invalid",
                    "题库搜索视图不兼容，请刷新后重试。",
                )
            paper = item.get("paper") if isinstance(item.get("paper"), dict) else {}
            theme = item.get("theme") if isinstance(item.get("theme"), dict) else {}
            counts = item.get("counts") if isinstance(item.get("counts"), dict) else {}
            shared = (
                item.get("shared_context")
                if isinstance(item.get("shared_context"), dict)
                else {}
            )
            key_source = {
                "scope": scope,
                "paper": paper.get("id"),
                "theme": theme.get("id"),
            }
            identity_digest = _canonical_digest(key_source)
            cards.append(
                ThemeCard(
                    key=identity_digest,
                    scope=scope,
                    title_zh=str(
                        item.get("display_title_zh")
                        or theme.get("title")
                        or "未命名主题"
                    ),
                    paper_title_zh=str(paper.get("title") or "来源卷名称待核验"),
                    source_zh=self._source_label(item),
                    atomic_total=_safe_int(counts.get("atomic_total")) or 0,
                    atomic_matched=_safe_int(counts.get("atomic_matched")) or 0,
                    display_atomic_units=(
                        _safe_int(counts.get("display_atomic_units"))
                        or _safe_int(counts.get("atomic_total"))
                        or 0
                    ),
                    shared_context_zh=str(
                        shared.get("context_summary_zh") or "共同材料摘要待整理"
                    ),
                    page_zh=self._page_label(item),
                    preview_zh=str(shared.get("context_summary_zh") or ""),
                    tags_zh=tuple(dict.fromkeys(
                        label for atomic in item.get("atomic_chain", [])
                        for label in atomic.get("classification_labels_zh", [])
                        if isinstance(label, str)
                    ))[:6],
                    source_identity_sha256=identity_digest,
                    data_snapshot_id=source_snapshots.get(scope)
                    or (
                        str(item.get("data_snapshot_id"))
                        if isinstance(item.get("data_snapshot_id"), str)
                        else snapshot_id
                    ),
                )
            )
        page = value.get("page") if isinstance(value.get("page"), dict) else {}
        counts = value.get("counts") if isinstance(value.get("counts"), dict) else {}
        pending = value.get("pending_parentage")
        pending = pending if isinstance(pending, dict) else {}
        return ThemeSearchResult(
            scope=scope,
            query=normalized_query,
            total_themes=_safe_int(page.get("total_theme_cards")) or len(cards),
            matched_atomic_parts=_safe_int(counts.get("atomic_parts_matched")) or 0,
            cards=tuple(cards),
            has_more=page.get("has_more") is True,
            next_cursor=page.get("next_cursor"),
            facets=deepcopy(value.get("facets", {})),
            pending_atomic_parts=_safe_int(pending.get("atomic_parts_in_scope")) or 0,
            pending_matched_atomic_parts=_safe_int(pending.get("atomic_parts_matched"))
            or 0,
        )

    def curriculum_catalog(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Return the explicit five-volume textbook tree for the desktop UI.

        The returned dictionary is a deep copy so combo-box code cannot mutate
        the reader snapshot.  ``force_refresh`` is useful after a teacher
        changes the active local data snapshot; normal UI navigation uses the
        cheap cached path.
        """

        with read_cancel_scope(self._reader_stop_event):
            return self._read_curriculum_catalog(force_refresh=force_refresh)

    def _read_curriculum_catalog(self, *, force_refresh: bool) -> dict[str, Any]:
        cached = self._curriculum_catalog_cache
        if not force_refresh and cached is not None:
            return json.loads(
                json.dumps(cached, ensure_ascii=False)
            )
        try:
            value = self._curriculum.catalog()
        except ReadCancelled:
            raise
        except Exception as exc:
            raise DesktopFacadeError(
                "curriculum_catalog_unavailable", "教材目录暂时无法读取，请稍后重试。"
            ) from exc
        if not isinstance(value, dict) or not isinstance(value.get("volumes"), list):
            raise DesktopFacadeError(
                "curriculum_catalog_invalid", "教材目录格式不正确，请稍后重试。"
            )
        check_read_cancelled()
        self._curriculum_catalog_cache = json.loads(
            json.dumps(value, ensure_ascii=False)
        )
        return json.loads(json.dumps(value, ensure_ascii=False))

    def _curriculum_search(self, selector: Mapping[str, str]) -> dict[str, Any]:
        """Adapt the mapping reader's keyword API to the search reader port."""

        try:
            value = self._curriculum.search(**dict(selector))
        except Exception as exc:
            code = _error_code(exc)
            message = getattr(exc, "message_zh", None)
            if isinstance(message, str) and message:
                raise DesktopFacadeError(code, message) from exc
            raise DesktopFacadeError(
                code,
                "教材筛选条件无法应用，请重新选择册、章或节。",
            ) from exc
        if not isinstance(value, dict):
            raise DesktopFacadeError(
                "curriculum_mapping_invalid", "教材映射结果格式不正确。"
            )
        return value

    def search_personal_handouts(
        self, *, query: str = "", state: str | None = None, limit: int = 40
    ) -> ThemeSearchResult:
        """Project imported Word candidates as compact, theme-like groups.

        The personal handout lane is deliberately separate from the central
        Shanghai exam scopes.  A group is one source document + detected
        section, so related questions stay together while still retaining the
        atomic candidate count and visual-completion state.
        """

        if not isinstance(limit, int) or not 1 <= limit <= 50:
            raise DesktopFacadeError("limit_invalid", "题库显示数量不正确。")
        inventory = self.personal_handout_inventory(
            query=query,
            state=state,
            limit=500,
            offset=0,
        )
        raw_items = inventory.get("items") if isinstance(inventory, dict) else None
        if not isinstance(raw_items, list):
            raise DesktopFacadeError(
                "personal_inventory_invalid", "我的讲义库存格式不正确。"
            )
        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            package = str(raw.get("package_id") or "来源包待核验")
            document = str(raw.get("source_document_name") or "Word 文档待核验")
            section = str(raw.get("section_title") or "未命名主题")
            groups.setdefault((package, document, section), []).append(raw)

        cards: list[ThemeCard] = []
        for index, ((package, document, section), items) in enumerate(
            sorted(groups.items())
        ):
            quick = sum(item.get("quick_import_eligible") is True for item in items)
            visual = len(items) - quick
            paired = sum(item.get("pairing_status") == "paired" for item in items)
            title = section if section != "未命名主题" else f"{package} · {document}"
            key = _canonical_digest(
                {
                    "scope": PERSONAL_HANDOUT_SCOPE,
                    "package": package,
                    "document": document,
                    "section": section,
                }
            )
            cards.append(
                ThemeCard(
                    key=key,
                    scope=PERSONAL_HANDOUT_SCOPE,
                    title_zh=title,
                    paper_title_zh=f"{package} · {document}",
                    source_zh=(
                        f"一轮复习 Word 讲义 · 可直接入库 {quick} · "
                        f"待视觉补全 {visual} · 已配对解析 {paired}"
                    ),
                    atomic_total=len(items),
                    atomic_matched=len(items),
                    shared_context_zh=(
                        "原生文字候选可直接使用；图片、公式、结构式或装置图 "
                        "需视觉补全。"
                    ),
                    page_zh="页码以原 Word 版面为准，导入记录已保留原文档定位",
                )
            )
        has_more = inventory.get("page", {}).get("has_more") is True
        visible = tuple(cards[:limit])
        return ThemeSearchResult(
            scope=PERSONAL_HANDOUT_SCOPE,
            query=query.strip(),
            total_themes=len(cards) + (1 if has_more else 0),
            matched_atomic_parts=sum(card.atomic_matched for card in visible),
            cards=visible,
            has_more=has_more or len(cards) > limit,
        )

    def basket(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._state.basket())

    def open_basket_session(self):
        """Reopen durable basket history and verify original sources on restore."""
        from ..desktop_mixed_paper_service import MixedPaperService
        from ..desktop_paper_history import sources
        from ..desktop_state import BasketEditSession
        def verify(rows):
            with read_cancel_scope(self._reader_stop_event):
                resolved, _, _, _ = MixedPaperService(self)._resolve(rows)
                return sources(resolved)
        return BasketEditSession(self._state, source_validator=verify)

    def _mixed_paper_call(self, method: str, *args: Any) -> Any:
        from ..desktop_mixed_paper_pagination import MixedPaperPaginationError
        from ..desktop_mixed_paper_service import MixedPaperError, MixedPaperService
        from ..desktop_personal_visual_questions import PersonalVisualQuestionError
        from ..desktop_state import DesktopStateError

        try:
            with read_cancel_scope(self._reader_stop_event):
                return getattr(MixedPaperService(self), method)(*args)
        except (DesktopFacadeError, ReadCancelled):
            raise
        except (MixedPaperError, DesktopStateError, MixedPaperPaginationError, PersonalVisualQuestionError) as exc:
            raise DesktopFacadeError(
                getattr(exc, "code", "mixed_paper_invalid"),
                getattr(exc, "message_zh", str(exc)),
            ) from exc
        except Exception as exc:
            raise DesktopFacadeError(
                "mixed_paper_unavailable", "统一题篮的来源或预览暂时无法读取，请检查选定资料后重试。"
            ) from exc

    def add_word_questions_to_basket(self, selections: list[dict[str, Any]]) -> int:
        """Atomically add source-bound native Word selections to the main basket."""
        return self._mixed_paper_call("add_word_questions", selections)

    def add_personal_visual_questions_to_basket(self, selections: list[dict[str, Any]]) -> int:
        """Keep every selected visual question inside its complete source theme."""
        return self._mixed_paper_call("add_visual_questions", selections)

    def prepare_mixed_paper_pagination(self, preview_id: str, preview_hash: str) -> PaperPreview:
        return self._mixed_paper_call("prepare_pagination", preview_id, preview_hash)

    def paper_basket_projection(self) -> dict[str, Any]:
        return self._mixed_paper_call("projection")

    def open_mixed_paper_draft_session(self):
        return self._mixed_paper_call("open_draft_session")

    def independent_paper_library(self):
        from ..desktop_independent_paper import IndependentPaperLibrary
        return IndependentPaperLibrary(self)

    def paper_preview_image(self, preview_id: str, image_id: str) -> dict[str, Any]:
        return self._mixed_paper_call("image", preview_id, image_id)

    def paper_theme_catalog(self, scope: str = "master") -> dict[str, Any]:
        """Return the read-only complete theme projection for the composer.

        The method is deliberately narrow: it exposes the same candidate-only
        reader used by the library page and never mutates accepted crops or
        reconstructed source papers.  The Qt page invokes it through its task
        bridge because a full aggregate read can be relatively expensive.
        """

        return self._load_theme_scope(scope)

    def _library_scan(
        self, scope: str, node_id: str, readers: tuple[Any, ...] | None = None
    ) -> tuple[str, str, Mapping[str, Any]]:
        """Resolve only explicit direct/exact bindings, retaining image scope."""
        if readers is None:
            readers = (self._themes, self._supplemental, *self._paper_export_readers())
        _, supplemental, wave_visual, _, master_workbench, master_direct = readers
        if scope == "supplemental":
            detail = supplemental.detail(node_id)
            return scope, node_id, detail.get("visual_scan", detail)
        if scope == "wave1":
            return scope, node_id, wave_visual.detail(node_id)
        if scope != "master":
            raise DesktopFacadeError("scope_invalid", "题库范围不正确。")
        try:
            return scope, node_id, master_direct.detail(node_id)
        except Exception as exc:
            if getattr(exc, "status", None) != 404:
                raise
        identity = master_workbench.visual_scan_identity_index()
        exact = identity.get("exact_master_to_wave1")
        wave_id = exact.get(node_id) if isinstance(exact, Mapping) else None
        if isinstance(wave_id, str) and wave_id:
            return "wave1", wave_id, wave_visual.detail(wave_id)
        # Unmapped/split/anchor entries retain their own source-answer boundary
        # and metadata; they never borrow another node's image or answer.
        return scope, node_id, master_workbench.atomic_detail(node_id)

    def library_theme_detail(self, card: ThemeCard) -> LibraryThemeDetail:
        """Read a complete selected theme for the native teacher viewer."""
        if not isinstance(card, ThemeCard) or card.scope not in DESKTOP_SCOPES:
            raise DesktopFacadeError(
                "library_detail_scope_invalid", "该资料范围尚未提供主题题图详情。"
            )
        try:
            readers = snapshot_reader_graph(
                (self._themes, self._supplemental, *self._paper_export_readers())
            )
            themes, supplemental, *_ = readers
            catalog = self._with_presentation_snapshot(
                supplemental.theme_groups()
                if card.scope == "supplemental"
                else themes.groups(card.scope)
            )
            snapshot = self._paper_catalog_snapshot_id(catalog)
            if card.data_snapshot_id and card.data_snapshot_id != snapshot:
                raise DesktopFacadeError(
                    "theme_snapshot_stale", "题库已变化，请重新查找并打开这个主题。"
                )
            matches = []
            for paper_entry in catalog.get("papers", []):
                paper = paper_entry.get("paper", {})
                for group in paper_entry.get("theme_groups", []):
                    identity = _canonical_digest(
                        {
                            "scope": card.scope,
                            "paper": paper.get("id"),
                            "theme": group.get("theme", {}).get("id"),
                        }
                    )
                    if identity == (card.source_identity_sha256 or card.key):
                        matches.append((paper, group))
            if len(matches) != 1:
                raise DesktopFacadeError(
                    "library_theme_not_found",
                    "主题来源缺失或不唯一，请刷新题库后重试。",
                )
            paper, group = matches[0]
            view_id = uuid.uuid4().hex
            detail = build_theme_detail(
                card,
                paper,
                group,
                lambda scope, node: self._library_scan(scope, node, readers),
                view_id=view_id,
            )
            with self._library_view_lock:
                self._library_views[view_id] = readers
                # A current viewer plus one transitioning viewer. Old image
                # requests fail clearly, never silently reopen changed files.
                while len(self._library_views) > 2:
                    del self._library_views[next(iter(self._library_views))]
            return detail
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise DesktopFacadeError(
                "library_detail_unavailable", "本地主题详情暂时无法读取，请稍后重试。"
            ) from exc

    def library_image(self, image: LibraryImage) -> bytes:
        """Return verified local question/shared bytes; no paths or HTTP fetch."""
        if not isinstance(image, LibraryImage) or image.role not in {
            "question",
            "shared_material",
        }:
            raise DesktopFacadeError(
                "library_image_role_denied", "此入口只显示题面与共同材料图片。"
            )
        try:
            with self._library_view_lock:
                readers = self._library_views.get(image.view_id)
            if readers is None:
                raise DesktopFacadeError(
                    "library_view_expired", "题图阅读会话已结束，请重新打开主题。"
                )
            scope, node_id, scan = self._library_scan(
                image.scope, image.node_id, readers
            )
            valid = image_descriptors(scope, node_id, scan)
            if not any(
                row.crop_id == image.crop_id
                and row.sha256 == image.sha256
                and row.role == image.role
                for row in valid
            ):
                raise DesktopFacadeError(
                    "library_image_stale",
                    "这张题图已变化或不属于所选题目，请重新打开主题。",
                )
            if scope == "supplemental":
                payload = readers[1].question_crop(node_id, image.crop_id)
            else:
                _, _, _, wave_crops, _, master_direct = readers
                reader = wave_crops if scope == "wave1" else master_direct
                payload = reader.question_crop(node_id, image.crop_id)
            if (
                not isinstance(payload.data, bytes)
                or payload.content_type != "image/png"
                or payload.sha256 != image.sha256
                or hashlib.sha256(payload.data).hexdigest() != image.sha256
            ):
                raise DesktopFacadeError(
                    "library_image_integrity_failed",
                    "题图校验失败，请重新读取来源资料。",
                )
            return payload.data
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise DesktopFacadeError(
                "library_image_unavailable",
                "这张题图暂时无法读取；未使用其他图片替代。",
            ) from exc

    def library_answer_image(self, image: LibraryImage) -> bytes:
        """Read an explicitly aligned teacher answer, never via the question route."""
        if not isinstance(image, LibraryImage) or image.role != "answer":
            raise DesktopFacadeError("library_answer_image_role_denied", "此入口只显示对应的参考答案原图。")
        try:
            with self._library_view_lock:
                readers = self._library_views.get(image.view_id)
            if readers is None:
                raise DesktopFacadeError("library_view_expired", "阅读会话已结束，请重新打开主题。")
            scope, node_id, scan = self._library_scan(image.scope, image.node_id, readers)
            valid = answer_image_descriptors(scope, node_id, scan)
            if not any(row.crop_id == image.crop_id and row.sha256 == image.sha256 for row in valid):
                raise DesktopFacadeError("library_answer_image_stale", "答案图已变化或不属于本题，请重新打开主题。")
            if scope != "master":
                raise DesktopFacadeError("library_answer_image_unavailable", "此来源尚未接通答案原图。")
            payload = readers[5].teacher_answer_crop(node_id, image.crop_id)
            if (
                not isinstance(payload.data, bytes)
                or payload.content_type != "image/png"
                or payload.sha256 != image.sha256
                or hashlib.sha256(payload.data).hexdigest() != image.sha256
            ):
                raise DesktopFacadeError("library_answer_image_integrity_failed", "答案图校验失败，请重新读取来源资料。")
            return payload.data
        except DesktopFacadeError:
            raise
        except Exception as exc:
            raise DesktopFacadeError("library_answer_image_unavailable", "这张答案图暂时无法读取，未使用其他图片替代。") from exc

    def add_theme_to_basket(self, card: ThemeCard) -> int:
        # Persist only opaque identity material.  Raw paper/theme IDs remain in
        # the read-only catalog and never leak into the teacher-facing basket.
        identity = card.source_identity_sha256
        if not isinstance(identity, str) or not identity:
            identity = _canonical_digest(
                {
                    "scope": card.scope,
                    "paper_title": card.paper_title_zh,
                    "title": card.title_zh,
                    "atomic_total": card.atomic_total,
                }
            )
        return self._state.add_many_to_basket(
            [{
                "item_kind": "core_theme",
                "key": identity,
                "scope": card.scope,
                "title_zh": card.title_zh,
                "paper_title_zh": card.paper_title_zh,
                "source_zh": card.source_zh,
                "shared_context_zh": card.shared_context_zh,
                "page_zh": card.page_zh,
                "atomic_total": card.atomic_total,
                "source_identity_sha256": identity,
                "data_snapshot_id": card.data_snapshot_id,
                "added_at": utc_now(),
            }]
        )

    def clear_basket(self) -> None:
        self._state.clear_basket()

    def remove_basket_item(self, key: str) -> int:
        return self._state.remove_basket_item(key)

    def move_basket_item(self, key: str, delta: int) -> int:
        return self._state.move_basket_item(key, delta)
