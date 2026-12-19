"""Native teacher-selected image assets for the preparation workflow.

The preparation payload contains metadata only. Local, size-bounded pixel
previews let the teacher check each selected picture without adding bytes or
paths to that payload. Only the current selection is decoded.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QBoxLayout,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..desktop_preparation_images import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_IMAGES,
    PreparationImageError,
    image_info,
    normalize_image_assets,
    verify_image_bytes,
)
from .components import set_status

_ASSET_KEYS = (
    "asset_id",
    "sha256",
    "caption",
    "source",
    "purpose",
    "width",
    "height",
    "content_type",
)
_IMAGE_CONTENT_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
    }
)


class _LocalImagePreview(QWidget):
    """One bounded thumbnail and the existing scrollable, zoomable viewer."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source = QPixmap()
        self._caption = "教学图片"
        self._zoom_dialog = None
        self.setMinimumWidth(0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.image = QLabel("选择一张图片查看预览。")
        self.image.setObjectName("PreparationImagePreview")
        self.image.setAccessibleName("教学图片像素预览")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setWordWrap(True)
        self.image.setMinimumWidth(0)
        self.image.setFixedHeight(140)
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.image)
        self.zoom_button = QPushButton("放大查看")
        self.zoom_button.setObjectName("QuietButton")
        self.zoom_button.setAccessibleName("放大查看当前教学图片")
        self.zoom_button.clicked.connect(self._open_zoom)
        layout.addWidget(self.zoom_button, 0, Qt.AlignmentFlag.AlignRight)
        self.clear("选择一张图片查看预览。")

    @property
    def has_image(self) -> bool:
        return not self._source.isNull()

    def clear(self, message: str) -> None:
        self.close_zoom()
        self._source = QPixmap()
        self.image.clear()
        self.image.setText(message)
        self.zoom_button.setEnabled(False)

    def set_bytes(self, data: bytes, caption: str) -> None:
        # Callers check byte, pixel, static-image and metadata limits first.
        self.clear("")
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            raise PreparationImageError("图片无法完整显示，请重新选择图片。")
        self._source = pixmap
        self._caption = caption or "教学图片"
        self.image.setAccessibleDescription(self._caption)
        self.zoom_button.setEnabled(True)
        self._fit()

    def _fit(self) -> None:
        if self.has_image:
            self.image.setPixmap(self._source.scaled(
                max(1, self.image.contentsRect().width()),
                self.image.height(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def _open_zoom(self) -> None:
        if not self.has_image:
            return
        from .library_detail import ImageZoomDialog

        self.close_zoom()
        self._zoom_dialog = ImageZoomDialog(self._source, self._caption, self.window())
        dialog = self._zoom_dialog
        # Keep zoomed rasters within the same pixel budget as source images.
        max_percent = int(math.sqrt(
            MAX_IMAGE_PIXELS / (self._source.width() * self._source.height())
        ) * 100)
        dialog.zoom.setMaximum(min(250, max_percent))
        dialog.destroyed.connect(lambda: self._forget_zoom(dialog))
        dialog.show()

    def _forget_zoom(self, dialog: object) -> None:
        if self._zoom_dialog is dialog:
            self._zoom_dialog = None

    def close_zoom(self) -> None:
        dialog, self._zoom_dialog = self._zoom_dialog, None
        if dialog is not None:
            dialog.close()


def _preview_file_bytes(file_path: str) -> bytes:
    if not file_path or file_path.startswith(("\\\\", "//")):
        raise PreparationImageError("请选择本机的PNG、JPEG或WebP图片。")
    path = Path(file_path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
        raise PreparationImageError("请选择不超过10MB的本机图片。")
    with path.open("rb") as stream:
        return stream.read(MAX_IMAGE_BYTES + 1)


class _WrappingSourceInput(QPlainTextEdit):
    """Keep the field's small text/setText API while wrapping long sources."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(58)
        self.setTabChangesFocus(True)
        self.setMinimumWidth(0)

    def text(self) -> str:
        return self.toPlainText().replace("\n", " ")

    def setText(self, text: str) -> None:
        self.setPlainText(text)

    def setCursorPosition(self, position: int) -> None:
        cursor = self.textCursor()
        cursor.setPosition(position)
        self.setTextCursor(cursor)


def _normalise_asset(value: object) -> dict[str, Any] | None:
    """Keep only the public metadata contract used by the preparation payload.

    In particular, a facade implementation or an old draft may contain an
    internal path, a temporary file handle, or other private values.  Those
    are intentionally discarded before the object reaches ``_payload``.
    """

    if not isinstance(value, Mapping):
        return None
    asset_id = str(value.get("asset_id", "")).strip()
    sha256 = str(value.get("sha256", "")).strip()
    caption = str(value.get("caption", "")).strip()
    source = str(value.get("source", "")).strip()
    purpose = str(value.get("purpose", "")).strip()
    content_type = str(value.get("content_type", "")).strip().lower()
    if (
        not asset_id.startswith("IMG-")
        or not sha256
        or not caption
        or not source
        or not purpose
        or content_type not in _IMAGE_CONTENT_TYPES
    ):
        return None
    try:
        width = int(value.get("width", 0))
        height = int(value.get("height", 0))
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return {
        "asset_id": asset_id,
        "sha256": sha256,
        "caption": caption,
        "source": source,
        "purpose": purpose,
        "width": width,
        "height": height,
        "content_type": content_type,
    }


class PreparationImageMetadataDialog(QDialog):
    """Collect the three teacher-authored fields required for one image."""

    def __init__(
        self,
        file_path: str,
        parent: QWidget | None = None,
        *,
        caption: str = "",
        source: str = "",
        purpose: str = "",
        display_name: str = "",
        preview_bytes: bytes | None = None,
        classroom_only: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加教学图片说明")
        self.setModal(True)
        self.resize(500, 560)
        self.setMinimumWidth(320)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        file_name = display_name or Path(file_path).name or "已选择图片"
        selected = QLabel(f"已选择：{file_name}")
        selected.setObjectName("CardTitle")
        selected.setWordWrap(True)
        selected.setAccessibleName(f"已选择图片：{file_name}")
        root.addWidget(selected)

        hint = QLabel('填写图题与课堂用途，来源保存在素材记录中。' if classroom_only else (
            "请填写给模型和课堂使用的文字说明。图片先导入本机素材库；"
            "是否发送图片像素，由备课页面的“图片用法”决定。"
            "图注、来源和用途会随确认后的备课文字发送。"
        ))
        hint.setObjectName("MutedLabel")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.preview = _LocalImagePreview(self)
        root.addWidget(self.preview)
        self.preview_error = ""
        try:
            data = preview_bytes if preview_bytes is not None else _preview_file_bytes(file_path)
            image_info(data)
            self.preview.set_bytes(data, file_name)
        except Exception:  # noqa: BLE001 - hide local paths and decoder diagnostics
            self.preview_error = "图片无法预览；请选择不超过10MB的PNG、JPEG或WebP静态图片。"
            self.preview.clear(self.preview_error)

        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setVerticalSpacing(9)
        self.caption_input = QLineEdit()
        self.caption_input.setPlaceholderText("例如：教材图 2.14 氯化钠电离过程示意图")
        self.caption_input.setAccessibleName("图片图注")
        self.source_input = _WrappingSourceInput()
        self.source_input.setPlaceholderText("例如：沪科技化学必修第一册，第 57 页")
        self.source_input.setAccessibleName("图片来源")
        self.purpose_input = QLineEdit()
        self.purpose_input.setPlaceholderText("例如：解释溶于水与熔融时的自由移动离子")
        self.purpose_input.setAccessibleName("图片教学用途")
        self.caption_input.setText(caption)
        self.source_input.setText(source)
        self.purpose_input.setText(purpose)
        for editor in (self.caption_input, self.source_input, self.purpose_input):
            editor.setCursorPosition(0)
            editor.setToolTip(editor.text())
        form.addRow("图注", self.caption_input)
        form.addRow("来源", self.source_input)
        form.addRow("教学用途", self.purpose_input)
        root.addLayout(form)

        self.status = QLabel("")
        self.status.setObjectName("MutedLabel")
        self.status.setWordWrap(True)
        self.status.setAccessibleName("图片说明填写状态")
        root.addWidget(self.status)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.confirm_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.confirm_button.setText("使用这张图片" if classroom_only else "导入图片")
        self.confirm_button.setAccessibleName("确认导入教学图片")
        cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel_button.setText("取消")
        cancel_button.setAccessibleName("取消导入教学图片")
        buttons.accepted.connect(self._accept_if_complete)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @property
    def caption(self) -> str:
        return self.caption_input.text().strip()

    @property
    def source(self) -> str:
        return self.source_input.text().strip()

    @property
    def purpose(self) -> str:
        return self.purpose_input.text().strip()

    def _accept_if_complete(self) -> None:
        if len(self.caption) > 160 or len(self.source) > 500 or len(self.purpose) > 500:
            set_status(
                self.status,
                "attention",
                "图注最多160字，来源和教学用途各最多500字。请精简后确认，原文未被截断。",
            )
            return
        missing: list[str] = []
        if not self.caption:
            missing.append("图注")
        if not self.source:
            missing.append("来源")
        if not self.purpose:
            missing.append("教学用途")
        if missing:
            set_status(
                self.status,
                "attention",
                "请补充：" + "、".join(missing) + "。图片尚未导入。",
            )
            for editor in (
                self.caption_input,
                self.source_input,
                self.purpose_input,
            ):
                if not editor.text().strip():
                    editor.setFocus()
                    break
            return
        if not self.preview.has_image:
            set_status(self.status, "attention", self.preview_error + "图片尚未导入。")
            return
        self.accept()

    def done(self, result: int) -> None:
        self.preview.close_zoom()
        super().done(result)


class PreparationImagesWidget(QWidget):
    """Teacher-controlled list of local image metadata for one preparation."""

    MAX_ASSETS = MAX_IMAGES
    privacy_notice_text = (
        "本次不发送图片像素：图片像素只保留在本机素材库；"
        "模型仅收到你填写的图注、来源和用途，不会直接看到图片。"
    )
    assets_changed = Signal(object)
    mode_changed = Signal(str)

    def __init__(self, facade: object, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.facade = facade
        self._assets: list[dict[str, Any]] = []
        self._editing_enabled = True
        self._preview_generation = 0
        self.setObjectName("PreparationImagesWidget")
        self.setAccessibleName("备课教学图片")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 4)
        root.setSpacing(8)

        title = QLabel(f"7　本次课使用的教学图片（可选，最多 {self.MAX_ASSETS} 张）")
        title.setObjectName("CardTitle")
        title.setWordWrap(True)
        title.setAccessibleName("本次课使用的教学图片")
        root.addWidget(title)

        mode_form = QFormLayout()
        mode_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.image_mode_combo = QComboBox()
        self.image_mode_combo.setObjectName("PreparationImageInputMode")
        self.image_mode_combo.setAccessibleName("图片用法")
        self.image_mode_combo.addItem("仅用于课件排版", "local_only")
        self.image_mode_combo.addItem("同时交给 AI 读图", "vision")
        self.image_mode_combo.setMinimumWidth(0)
        self.image_mode_combo.setMinimumContentsLength(10)
        self.image_mode_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.image_mode_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.image_mode_combo.setToolTip(
            "仅用于课件排版：不发送图片像素。\n"
            "同时交给 AI 读图：确认备课请求后，将所选图片交给模型读取。"
        )
        mode_form.addRow("图片用法", self.image_mode_combo)
        root.addLayout(mode_form)

        self.privacy_label = QLabel(self.privacy_notice_text)
        self.privacy_label.setObjectName("MutedLabel")
        self.privacy_label.setWordWrap(True)
        self.privacy_label.setAccessibleName("图片本地保存与模型发送说明")
        root.addWidget(self.privacy_label)
        self.image_mode_combo.currentIndexChanged.connect(self._image_mode_changed)

        self.image_actions = QHBoxLayout()
        self.image_actions.setSpacing(8)
        self.add_button = QPushButton("选择图片…")
        self.add_button.setObjectName("QuietButton")
        self.add_button.setAccessibleName("选择本地教学图片")
        self.add_button.clicked.connect(self._choose_image)
        self.add_image_button = self.add_button
        self.remove_button = QPushButton("移除选中图片")
        self.remove_button.setObjectName("QuietButton")
        self.remove_button.setAccessibleName("移除选中的教学图片")
        self.remove_button.clicked.connect(self._remove_selected)
        self.remove_image_button = self.remove_button
        self.image_actions.addWidget(self.add_button)
        self.image_actions.addWidget(self.remove_button)
        self.image_actions.addStretch(1)
        root.addLayout(self.image_actions)

        self.asset_list = QListWidget()
        self.assets_list = self.asset_list
        self.asset_list.setAccessibleName("已添加教学图片列表")
        self.asset_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.asset_list.setMinimumHeight(72)
        self.asset_list.setMaximumHeight(190)
        self.asset_list.setWordWrap(True)
        self.asset_list.setMinimumWidth(0)
        self.asset_list.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.asset_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.asset_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.asset_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.asset_list.itemSelectionChanged.connect(self._selection_changed)
        self.asset_list.hide()
        root.addWidget(self.asset_list)

        self.preview = _LocalImagePreview(self)
        self.preview.setVisible(False)
        root.addWidget(self.preview)

        self.status = QLabel("尚未添加教学图片。")
        self.status.setObjectName("MutedLabel")
        self.status.setWordWrap(True)
        self.status.setAccessibleName("教学图片列表状态")
        root.addWidget(self.status)
        self._update_controls()

    def resizeEvent(self, event: QResizeEvent) -> None:
        required = (self.add_button.sizeHint().width() + self.image_actions.spacing()
                    + self.remove_button.sizeHint().width())
        self.image_actions.setDirection(
            QBoxLayout.Direction.TopToBottom if event.size().width() < required
            else QBoxLayout.Direction.LeftToRight
        )
        super().resizeEvent(event)

    def assets(self) -> list[dict[str, Any]]:
        """Return a payload-safe copy with no local path or image bytes."""

        return [dict(asset) for asset in self._assets]

    def image_input_mode(self) -> str:
        return str(self.image_mode_combo.currentData())

    def set_image_input_mode(self, value: str | None) -> None:
        """Old drafts default to local-only; unknown modes never downgrade."""
        mode = "local_only" if value is None else value
        if not isinstance(mode, str) or mode not in {"local_only", "vision"}:
            raise ValueError("图片用法必须为 local_only 或 vision。")
        self.image_mode_combo.setCurrentIndex(self.image_mode_combo.findData(mode))

    def _image_mode_changed(self, _index: int) -> None:
        self.privacy_label.setText(self.confirmation_text())
        self.mode_changed.emit(self.image_input_mode())

    def set_assets(self, values: Iterable[object] | None) -> None:
        """Replace the list when loading a draft, including clearing stale data."""

        incoming = [] if values is None else values
        cleaned: list[dict[str, Any]] = []
        seen: set[str] = set()
        for value in incoming:
            asset = _normalise_asset(value)
            if asset is None or asset["asset_id"] in seen:
                continue
            seen.add(asset["asset_id"])
            cleaned.append(asset)
            if len(cleaned) > self.MAX_ASSETS:
                raise ValueError(
                    f"图片超过{self.MAX_ASSETS}张，未截断列表，也未覆盖当前图片。"
                )
        self._assets = cleaned
        self._render_assets()
        self.assets_changed.emit(self.assets())

    def clear_assets(self) -> None:
        self.set_assets(())

    def set_assets_strict(self, values: object) -> None:
        """Validate a complete batch before replacing anything; never drop rows."""
        cleaned = normalize_image_assets(values)
        previous = self._assets
        self._assets = cleaned
        try:
            self._render_assets()
        except (RuntimeError, TypeError, ValueError):
            # Rendering can fail after the in-memory list changed. A failed
            # Word handoff must not leave new assets paired with the old text.
            self._assets = previous
            try:
                self._render_assets()
            except (RuntimeError, TypeError, ValueError):
                # Even if the view itself needs reopening, the authoritative
                # form data stays old and no successful change is emitted.
                pass
            raise
        self.assets_changed.emit(self.assets())

    def append_asset(self, value: object) -> bool:
        """Add one confirmed asset without replacing the teacher's existing list."""
        asset = _normalise_asset(value)
        if asset is None:
            set_status(self.status, "error", "图片导入结果不完整，原有图片保留。")
            return False
        if any(a["sha256"] == asset["sha256"] for a in self._assets):
            set_status(self.status, "attention", "这张图片已经添加，无需重复导入。")
            return False
        if len(self._assets) >= self.MAX_ASSETS:
            set_status(
                self.status,
                "attention",
                f"最多添加{self.MAX_ASSETS}张教学图片，请先移除一张。",
            )
            return False
        self._assets.append(asset)
        self._render_assets(selected_row=len(self._assets) - 1)
        self.assets_changed.emit(self.assets())
        set_status(
            self.status,
            "success",
            f"已添加“{asset['caption']}”；图片像素仍保留在本机。",
        )
        return True

    def set_editing_enabled(self, enabled: bool) -> None:
        self._editing_enabled = bool(enabled)
        self.asset_list.setEnabled(self._editing_enabled)
        self._update_controls()

    def is_editing_enabled(self) -> bool:
        return self._editing_enabled

    def confirmation_text(self) -> str:
        if self.image_input_mode() == "local_only":
            return "图片用法：仅用于课件排版。本次发送 0 张图片。" + self.privacy_notice_text
        count = len(self._assets)
        if count == 0:
            return (
                "图片用法：同时交给 AI 读图。本次发送 0 张图片；当前没有教学图片，"
                "不发送图片像素。备课文字及已填写的图注、来源和用途会随确认后的请求发送。"
            )
        return (
            f"图片用法：同时交给 AI 读图。确认后将发送 {count} 张图片像素给模型读取；"
            "你填写的图注、来源和用途也会随备课文字发送。"
            "本机素材库仍保留原图片。"
        )

    def _choose_image(self) -> None:
        if not self._editing_enabled:
            return
        if len(self._assets) >= self.MAX_ASSETS:
            set_status(
                self.status,
                "attention",
                f"最多添加 {self.MAX_ASSETS} 张教学图片，请先移除一张。",
            )
            return
        file_path, _filter = QFileDialog.getOpenFileName(
            self,
            "选择本地教学图片",
            "",
            "图像文件 (*.png *.jpg *.jpeg *.webp);;PNG (*.png);;JPEG (*.jpg *.jpeg);;WebP (*.webp)",
        )
        if not file_path:
            return
        dialog = PreparationImageMetadataDialog(file_path, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            imported = self.facade.import_preparation_image(
                file_path,
                dialog.caption,
                dialog.source,
                dialog.purpose,
            )
            asset = _normalise_asset(imported)
        except Exception:  # noqa: BLE001 - do not leak local/provider diagnostics
            set_status(
                self.status,
                "error",
                "图片导入失败，原有图片仍保留。请检查文件后重试。",
            )
            return
        if asset is None:
            set_status(
                self.status,
                "error",
                "图片导入结果不完整，原有图片仍保留。请稍后重试。",
            )
            return
        if any(
            asset["asset_id"] == existing["asset_id"]
            or asset["sha256"] == existing["sha256"]
            for existing in self._assets
        ):
            set_status(self.status, "attention", "这张图片已经添加，无需重复导入。")
            return
        self._assets.append(asset)
        self._render_assets(selected_row=len(self._assets) - 1)
        self.assets_changed.emit(self.assets())
        set_status(
            self.status,
            "success",
            f"已添加“{asset['caption']}”；图片像素仍保留在本机。",
        )

    def _remove_selected(self) -> None:
        if not self._editing_enabled:
            return
        row = self._selected_row()
        if row is None:
            return
        removed = self._assets.pop(row)
        self._render_assets(selected_row=row)
        self.assets_changed.emit(self.assets())
        set_status(
            self.status, "success", f"已移除“{removed['caption']}”；可重新选择图片。"
        )

    def _render_assets(self, *, selected_row: int = 0) -> None:
        self._preview_generation += 1
        self.preview.clear("选择一张图片查看预览。")
        self.asset_list.blockSignals(True)
        try:
            self.asset_list.clear()
            for asset in self._assets:
                item = QListWidgetItem(
                    f"{asset['caption']}\n"
                    f"来源：{asset['source']}\n用途：{asset['purpose']}"
                )
                item.setData(Qt.ItemDataRole.UserRole, asset["asset_id"])
                item.setToolTip(
                    f"{asset['asset_id']}\n"
                    f"{asset['caption']}\n"
                    f"来源：{asset['source']}\n"
                    f"用途：{asset['purpose']}"
                )
                self.asset_list.addItem(item)
            if self._assets:
                # Preview the picture just added, or the closest remaining neighbour.
                self.asset_list.setCurrentRow(min(selected_row, len(self._assets) - 1))
                self.asset_list.scrollToItem(
                    self.asset_list.currentItem(), QListWidget.ScrollHint.PositionAtTop
                )
        finally:
            self.asset_list.blockSignals(False)
        self.asset_list.setVisible(bool(self._assets))
        if self._assets:
            self.status.setText(f"已添加 {len(self._assets)} 张教学图片。")
        else:
            self.status.setText("尚未添加教学图片。")
        self._selection_changed()

    def _selected_row(self) -> int | None:
        # Qt retains currentRow() after Ctrl-click clears a selection.
        item = self.asset_list.currentItem()
        if item is None or not item.isSelected():
            return None
        row = self.asset_list.row(item)
        return row if 0 <= row < len(self._assets) else None

    def _selection_changed(self) -> None:
        self._preview_generation += 1
        generation = self._preview_generation
        self._update_controls()
        self.preview.clear("正在读取当前图片…")
        row = self._selected_row()
        self.preview.setVisible(row is not None)
        if row is None:
            self.preview.clear("尚未选择教学图片。")
            return
        asset = dict(self._assets[row])
        try:
            loader = getattr(self.facade, "preparation_image_bytes", None)
            if not callable(loader):
                raise PreparationImageError("本地图片读取暂不可用。")
            data = loader(dict(asset))
            verify_image_bytes(asset, data)
            if generation != self._preview_generation:
                return
            self.preview.set_bytes(data, asset["caption"])
        except Exception:  # noqa: BLE001 - never attach old pixels or leak diagnostics
            if generation == self._preview_generation:
                self.preview.clear("这张图片暂时无法显示，文件可能缺失或已变化；请重新选择图片。")

    def closeEvent(self, event: QCloseEvent) -> None:
        self._preview_generation += 1
        self.preview.clear("图片预览已关闭。")
        super().closeEvent(event)

    def _update_controls(self) -> None:
        can_edit = self._editing_enabled
        self.image_mode_combo.setEnabled(can_edit)
        self.privacy_label.setText(self.confirmation_text())
        self.add_button.setEnabled(can_edit and len(self._assets) < self.MAX_ASSETS)
        self.remove_button.setEnabled(can_edit and self._selected_row() is not None)


__all__ = [
    "PreparationImageMetadataDialog",
    "PreparationImagesWidget",
]
