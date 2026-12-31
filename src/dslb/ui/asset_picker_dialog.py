"""多文件作品的子文件窗口：图标/列表/详细三种浏览方式（单按钮循环切换）+ 外部打开 + 内部资料编辑。"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QGuiApplication, QIcon, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..core import shell as shell_ops
from ..core.catalog import Catalog
from .app_icons import AppIcons
from .builtin import builtin_mode_for_asset, open_builtin
from .frameless_dialog import FramelessDialog
from .icons import KindIconFactory
from .models import format_size
from .open_with_menu import build_open_with_menu, choose_other_application

KIND_LABELS = {
    "video": "视频", "audio": "音频", "image": "图片", "comic": "漫画归档",
    "epub": "EPUB", "ebook": "电子书", "pdf": "PDF", "text": "文本",
    "document": "文档", "subtitle": "字幕", "other": "其他",
}
_ASSET_THUMB_KINDS = {"image", "video", "comic", "epub", "ebook", "audio"}
_VIEW_ORDER = ("icon", "list", "detail")
_VIEW_LABELS = {"icon": "图标", "list": "列表", "detail": "详细"}
_VIEW_ICONS = {"icon": "grid", "list": "list", "detail": "detail"}


def parse_asset_meta(asset: dict) -> dict:
    try:
        meta = json.loads(asset.get("meta_json") or "{}")
    except (TypeError, ValueError):
        meta = {}
    return meta if isinstance(meta, dict) else {}


def asset_display(asset: dict) -> dict:
    meta = parse_asset_meta(asset)
    embedded = meta.get("embedded") if isinstance(meta.get("embedded"), dict) else {}
    original = str(asset.get("original_name") or Path(str(asset.get("rel_path") or "")).name)
    # 优先用户手填的 display_title，其次导入时读取的内嵌标题（ID3/MP4/FFmpeg 等），最后原文件名
    title = (
        str(meta.get("display_title") or meta.get("title") or embedded.get("title") or "").strip()
        or original
    )
    tags = meta.get("tags")
    if not isinstance(tags, list):
        tags = []
    author = str(
        meta.get("author") or meta.get("creator") or meta.get("artist")
        or embedded.get("creator") or embedded.get("artist") or ""
    ).strip()
    description = str(
        meta.get("description") or meta.get("comment")
        or embedded.get("description") or embedded.get("comment") or ""
    ).strip()
    return {
        "title": title,
        "original_name": original,
        "author": author,
        "description": description,
        "tags": [str(t) for t in tags if str(t).strip()],
        "kind_label": KIND_LABELS.get(str(asset.get("kind") or "other"), str(asset.get("kind") or "other")),
        "format": str(asset.get("format") or "").upper(),
        "size": format_size(int(asset.get("size") or 0)),
    }


def _scaled_icon(path: Path, max_size: QSize = QSize(240, 180)) -> QIcon | None:
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and (size.width() > max_size.width() or size.height() > max_size.height()):
        reader.setScaledSize(size.scaled(max_size, Qt.AspectRatioMode.KeepAspectRatio))
    img = reader.read()
    if img.isNull():
        return None
    return QIcon(QPixmap.fromImage(img))


class _WheelScrollList(QListWidget):
    """图标/列表视图：显式处理滚轮，避免 IconMode 网格间隙/留白处滚轮不滚。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

    def wheelEvent(self, event) -> None:  # noqa: N802
        bar = self.verticalScrollBar()
        if bar is not None and bar.maximum() > bar.minimum():
            pixel = event.pixelDelta().y()
            angle = event.angleDelta().y()
            if pixel:
                delta = -int(pixel)
            elif angle:
                if self.viewMode() == QListWidget.ViewMode.IconMode:
                    step = max(96, self.gridSize().height() or 180)
                else:
                    step = 54
                delta = -int(angle / 120.0 * step)
            else:
                delta = 0
            if delta:
                bar.setValue(max(bar.minimum(), min(bar.maximum(), bar.value() + delta)))
                event.accept()
                return
        super().wheelEvent(event)


class _AssetThumbWorker(QThread):
    """后台为内部文件渲染缩略图：.vault/asset_thumbs/<asset_id>.jpg（不影响主缩略图缓存）。"""

    ready = Signal(int, str)

    def __init__(self, vault_root: Path, assets: list[dict], parent=None):
        super().__init__(parent)
        self._root = Path(vault_root)
        self._assets = [dict(a) for a in assets]
        self._out_dir = self._root / ".vault" / "asset_thumbs"

    def stop(self) -> None:
        self.requestInterruption()

    def run(self) -> None:  # noqa: D401
        from ..core.thumbnails import ThumbnailService

        try:
            self._out_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        service = ThumbnailService(None, self._root)  # 只借用 _render_cover 的渲染函数，不访问 catalog
        for asset in self._assets:
            if self.isInterruptionRequested():
                break
            if str(asset.get("kind") or "") not in _ASSET_THUMB_KINDS:
                continue
            aid = int(asset.get("id") or 0)
            target = self._out_dir / f"{aid}.jpg"
            if target.exists():
                self.ready.emit(aid, str(target))
                continue
            try:
                img = service._render_cover({}, [asset])
                if img is None:
                    continue
                tmp = target.with_name(target.name + f".part-{uuid.uuid4().hex[:6]}")
                img.save(tmp, format="JPEG", quality=84, optimize=True)
                os.replace(tmp, target)
                self.ready.emit(aid, str(target))
            except Exception:
                continue


class AssetEditDialog(FramelessDialog):
    """编辑单个内部文件（资产）的资料：显示标题 / 作者 / 标签 / 简介，存 assets.meta_json。"""

    def __init__(self, asset: dict, parent=None):
        super().__init__(parent)
        self._asset = asset
        self._values: dict = {}
        disp = asset_display(asset)
        self.setObjectName("assetEditDialog")
        self.setWindowTitle("编辑内部资料")
        self.setModal(True)
        self.resize(560, 430)
        root = self.body_layout
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)

        eyebrow = QLabel("// FILE META 内部文件资料", self)
        eyebrow.setObjectName("eyebrowLabel")
        eyebrow.setAlignment(Qt.AlignmentFlag.AlignLeft)
        root.addWidget(eyebrow)
        head = QLabel(str(disp["title"]), self)
        head.setObjectName("progressHeading")
        head.setWordWrap(True)
        root.addWidget(head)
        orig = QLabel(f"原文件名：{disp['original_name']} · {disp['kind_label']} · {disp['size']}", self)
        orig.setObjectName("hintLabel")
        orig.setWordWrap(True)
        root.addWidget(orig)

        form = QFormLayout()
        form.setSpacing(8)
        self.title_edit = QLineEdit(
            str(parse_asset_meta(asset).get("display_title") or parse_asset_meta(asset).get("title") or ""), self
        )
        self.title_edit.setPlaceholderText(f"留空则显示原文件名：{disp['original_name']}")
        form.addRow("显示标题", self.title_edit)
        self.author_edit = QLineEdit(str(disp["author"] or ""), self)
        self.author_edit.setPlaceholderText("作者 / 创作者 / 配音等（可选）")
        form.addRow("作者", self.author_edit)
        self.tags_edit = QLineEdit("，".join(disp["tags"]), self)
        self.tags_edit.setPlaceholderText("多个标签用逗号分隔（可选）")
        form.addRow("标签", self.tags_edit)
        self.desc_edit = QPlainTextEdit(str(disp["description"] or ""), self)
        self.desc_edit.setPlaceholderText("简介 / 备注（可选）")
        self.desc_edit.setFixedHeight(110)
        form.addRow("简介", self.desc_edit)
        root.addLayout(form)

        root.addStretch(1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_save = QPushButton("保存资料", self)
        self.btn_save.setObjectName("primaryButton")
        self.btn_save.clicked.connect(self._on_save)
        btns.addWidget(self.btn_save)
        root.addLayout(btns)

    def _on_save(self) -> None:
        raw_tags = self.tags_edit.text().replace("，", ",").replace("；", ",").replace(";", ",")
        tags: list[str] = []
        for part in raw_tags.split(","):
            t = part.strip()
            if t and t not in tags:
                tags.append(t)
        self._values = {
            "display_title": self.title_edit.text().strip(),
            "author": self.author_edit.text().strip(),
            "tags": tags,
            "description": self.desc_edit.toPlainText().strip(),
        }
        self.accept()

    def values(self) -> dict:
        return dict(self._values)


class AssetPickerDialog(FramelessDialog):
    """多文件条目「打开」落地窗口：图标/列表/详细三视图；外部打开；右键编辑内部资料。"""

    def __init__(self, catalog: Catalog, vault_root: str | Path, item_id: str, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.root = Path(vault_root).expanduser().resolve()
        self.item_id = item_id
        self.item = catalog.get_item(item_id) or {}
        self.assets: list[dict] = []
        self._asset_by_id: dict[int, dict] = {}
        self._asset_icons: dict[int, QIcon] = {}
        self._list_items: dict[int, QListWidgetItem] = {}
        self._thumb_worker: _AssetThumbWorker | None = None
        self._view_mode = "list"

        self.setObjectName("assetPickerDialog")
        self.setWindowTitle("打开作品 · 选择文件")
        self.resize(900, 620)
        self.setMinimumSize(700, 460)
        self._build_ui()
        self._load_assets()
        self._start_thumb_worker()

    # ------------------------------------------------------------------ build
    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)

        eyebrow = QLabel("// FILES 库内文件", self)
        eyebrow.setObjectName("eyebrowLabel")
        eyebrow.setAlignment(Qt.AlignmentFlag.AlignLeft)
        root.addWidget(eyebrow)

        head_row = QHBoxLayout()
        head_row.setSpacing(10)
        self.heading = QLabel(str(self.item.get("title") or "未命名作品"), self)
        self.heading.setObjectName("progressHeading")
        self.heading.setWordWrap(True)
        head_row.addWidget(self.heading, 1)
        self.btn_view_mode = QPushButton(self)
        self.btn_view_mode.setObjectName("viewModeButton")
        self.btn_view_mode.setAutoDefault(False)
        self.btn_view_mode.setFixedSize(34, 32)
        self.btn_view_mode.setIconSize(QSize(14, 14))
        self.btn_view_mode.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_mode.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_view_mode.clicked.connect(self._cycle_view_mode)
        head_row.addWidget(self.btn_view_mode)
        root.addLayout(head_row)

        self.summary = QLabel("", self)
        self.summary.setObjectName("hintLabel")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

        self.view_stack = QStackedWidget(self)
        self.file_list = _WheelScrollList(self)
        self.file_list.setObjectName("assetList")
        self.file_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.file_list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.file_list.setIconSize(QSize(176, 132))
        self.file_list.setSpacing(8)
        self.file_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.file_list.setMovement(QListWidget.Movement.Static)
        self.file_list.setUniformItemSizes(False)
        self.file_list.itemDoubleClicked.connect(self._on_item_activated)
        self.file_list.itemSelectionChanged.connect(self._update_buttons)
        self.file_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.file_list.customContextMenuRequested.connect(self._on_list_context_menu)
        self.view_stack.addWidget(self.file_list)

        self.file_table = QTableWidget(self)
        self.file_table.setObjectName("libraryTable")
        self.file_table.setColumnCount(8)
        self.file_table.setHorizontalHeaderLabels(["标题", "原文件名", "作者", "类型", "格式", "大小", "标签", "简介"])
        self.file_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.file_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.file_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.file_table.setShowGrid(False)
        self.file_table.setAlternatingRowColors(False)
        self.file_table.verticalHeader().setVisible(False)
        self.file_table.verticalHeader().setDefaultSectionSize(32)
        self.file_table.setIconSize(QSize(28, 24))
        hh = self.file_table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            hh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(6, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.file_table.setColumnWidth(5, 86)
        self.file_table.setColumnWidth(6, 120)
        self.file_table.cellDoubleClicked.connect(self._on_table_double_clicked)
        self.file_table.itemSelectionChanged.connect(self._update_buttons)
        self.file_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.file_table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.view_stack.addWidget(self.file_table)
        root.addWidget(self.view_stack, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_builtin = QPushButton("内置播放 / 阅读", self)
        self.btn_builtin.setObjectName("primaryButton")
        self.btn_builtin.setToolTip("内置播放 / 阅读")
        self.btn_builtin.clicked.connect(self._builtin_selected)
        actions.addWidget(self.btn_builtin)
        self.btn_open = QPushButton("用系统程序打开", self)
        self.btn_open.setToolTip("用系统默认程序打开")
        self.btn_open.clicked.connect(self._open_selected)
        actions.addWidget(self.btn_open)
        self.btn_reveal = QPushButton("在资源管理器中显示", self)
        self.btn_reveal.clicked.connect(self._reveal_selected)
        actions.addWidget(self.btn_reveal)
        self.btn_edit = QPushButton("编辑资料…", self)
        self.btn_edit.setToolTip("编辑显示标题、作者、标签、简介")
        self.btn_edit.clicked.connect(self._edit_selected)
        actions.addWidget(self.btn_edit)
        actions.addStretch(1)
        self.btn_close = QPushButton("关闭", self)
        self.btn_close.clicked.connect(self.reject)
        actions.addWidget(self.btn_close)
        root.addLayout(actions)

        self.hint = QLabel("", self)
        self.hint.setObjectName("hintLabel")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        self._configure_list_mode()
        self._refresh_view_button()

    # ------------------------------------------------------------------ data
    def _load_assets(self, select_id: int | None = None) -> None:
        if select_id is None:
            select_id = self._selected_asset_id()
        self.assets = self.catalog.list_assets(self.item_id)
        self._asset_by_id = {int(a["id"]): a for a in self.assets}
        total_size = sum(int(a.get("size") or 0) for a in self.assets)
        self.summary.setText(f"共 {len(self.assets)} 个文件 · {format_size(total_size)}")
        if select_id not in self._asset_by_id:
            select_id = int(self.assets[0]["id"]) if self.assets else None

        self.file_list.blockSignals(True)
        self.file_list.clear()
        self._list_items.clear()
        self.file_table.blockSignals(True)
        self.file_table.setRowCount(0)
        self.file_table.setRowCount(len(self.assets))
        fallback_icon = KindIconFactory.icon(str(self.item.get("kind") or "docs"))
        for row, asset in enumerate(self.assets):
            aid = int(asset["id"])
            disp = asset_display(asset)
            tip = f"库内路径：{asset.get('rel_path')}\n原文件名：{disp['original_name']}"
            if disp["author"]:
                tip += f"\n作者：{disp['author']}"
            if disp["tags"]:
                tip += f"\n标签：{'，'.join(disp['tags'])}"
            if disp["description"]:
                tip += f"\n简介：{disp['description']}"
            li = QListWidgetItem()
            li.setData(Qt.ItemDataRole.UserRole, aid)
            li.setToolTip(tip)
            li.setIcon(self._asset_icons.get(aid, fallback_icon))
            self.file_list.addItem(li)
            self._list_items[aid] = li
            values = [disp["title"], disp["original_name"], disp["author"], disp["kind_label"], disp["format"], disp["size"],
                      "，".join(disp["tags"]), disp["description"]]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setToolTip(tip if col in (0, 1, 2, 6, 7) else str(value))
                if col == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, aid)
                self.file_table.setItem(row, col, cell)
        self.file_list.blockSignals(False)
        self.file_table.blockSignals(False)
        self._apply_item_texts()
        if select_id is not None:
            self._select_asset(select_id)
        self._update_buttons()

    def _apply_item_texts(self) -> None:
        for asset in self.assets:
            aid = int(asset["id"])
            li = self._list_items.get(aid)
            if li is None:
                continue
            disp = asset_display(asset)
            if self._view_mode == "icon":
                text = disp["title"]
            else:
                line = disp["title"]
                if disp["title"] != disp["original_name"]:
                    line += f" · {disp['original_name']}"
                if disp["author"]:
                    line += f" · {disp['author']}"
                line += f" · {disp['kind_label']}"
                if disp["format"]:
                    line += f" · {disp['format']}"
                line += f" · {disp['size']}"
                if disp["tags"]:
                    line += f" · {'，'.join(disp['tags'])}"
                text = line
            li.setText(text)

    def _configure_list_mode(self) -> None:
        if self._view_mode == "icon":
            self.file_list.setViewMode(QListWidget.ViewMode.IconMode)
            self.file_list.setFlow(QListWidget.Flow.LeftToRight)
            self.file_list.setWrapping(True)
            self.file_list.setUniformItemSizes(False)
            self.file_list.setIconSize(QSize(168, 118))
            self.file_list.setGridSize(QSize(200, 180))
            self.file_list.setSpacing(8)
            self.file_list.setWordWrap(True)
            self.file_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        else:
            self.file_list.setViewMode(QListWidget.ViewMode.ListMode)
            self.file_list.setFlow(QListWidget.Flow.TopToBottom)
            self.file_list.setWrapping(False)
            self.file_list.setUniformItemSizes(True)
            self.file_list.setIconSize(QSize(28, 24))
            self.file_list.setGridSize(QSize())
            self.file_list.setSpacing(3)
            self.file_list.setWordWrap(False)
            self.file_list.setTextElideMode(Qt.TextElideMode.ElideRight)

    def _set_view_mode(self, mode: str) -> None:
        if mode not in ("icon", "list", "detail"):
            return
        keep = self._selected_asset_id()
        self._view_mode = mode
        self._refresh_view_button()
        if mode == "detail":
            self.view_stack.setCurrentWidget(self.file_table)
        else:
            self._configure_list_mode()
            self._apply_item_texts()
            self.view_stack.setCurrentWidget(self.file_list)
        if keep is not None:
            self._select_asset(keep)
        self._update_buttons()

    def _cycle_view_mode(self) -> None:
        index = _VIEW_ORDER.index(self._view_mode) if self._view_mode in _VIEW_ORDER else 0
        self._set_view_mode(_VIEW_ORDER[(index + 1) % len(_VIEW_ORDER)])

    def _refresh_view_button(self) -> None:
        index = _VIEW_ORDER.index(self._view_mode) if self._view_mode in _VIEW_ORDER else 0
        nxt = _VIEW_ORDER[(index + 1) % len(_VIEW_ORDER)]
        self.btn_view_mode.setToolTip(
            f"当前：{_VIEW_LABELS.get(self._view_mode, '')}视图\n"
            f"点击切换到：{_VIEW_LABELS[nxt]}视图"
        )
        self.btn_view_mode.setIcon(AppIcons.get(_VIEW_ICONS.get(self._view_mode, "list"), self._title_icon_color()))

    def _select_asset(self, asset_id: int) -> None:
        li = self._list_items.get(int(asset_id))
        if li is not None:
            self.file_list.blockSignals(True)
            self.file_list.setCurrentItem(li)
            for it in self.file_list.selectedItems():
                it.setSelected(False)
            li.setSelected(True)
            self.file_list.blockSignals(False)
        for row, asset in enumerate(self.assets):
            if int(asset["id"]) == int(asset_id):
                self.file_table.blockSignals(True)
                self.file_table.selectRow(row)
                self.file_table.setCurrentCell(row, 0)
                self.file_table.blockSignals(False)
                break
        self._update_buttons()

    def _selected_asset_id(self) -> int | None:
        if self._view_mode == "detail":
            row = self.file_table.currentRow()
            if row < 0:
                rows = sorted({i.row() for i in self.file_table.selectedIndexes()})
                row = rows[0] if rows else -1
            if 0 <= row < len(self.assets):
                return int(self.assets[row]["id"])
            return None
        it = self.file_list.currentItem()
        if it is None:
            selected = self.file_list.selectedItems()
            it = selected[0] if selected else None
        if it is None:
            return None
        try:
            return int(it.data(Qt.ItemDataRole.UserRole))
        except (TypeError, ValueError):
            return None

    def _selected_asset(self) -> dict | None:
        aid = self._selected_asset_id()
        return self._asset_by_id.get(aid) if aid is not None else None

    def _asset_path(self, asset: dict) -> Path:
        return shell_ops.asset_path(self.root, asset)

    def _update_buttons(self) -> None:
        aid = self._selected_asset_id()
        has = aid is not None
        asset = self._asset_by_id.get(aid) if aid is not None else None
        builtin_ok = bool(asset is not None and builtin_mode_for_asset(asset, self.item.get("kind")) is not None)
        for btn in (
            getattr(self, "btn_open", None),
            getattr(self, "btn_reveal", None),
            getattr(self, "btn_edit", None),
        ):
            if btn is not None:
                btn.setEnabled(has)
        if getattr(self, "btn_builtin", None) is not None:
            self.btn_builtin.setEnabled(builtin_ok)

    # ---------------------------------------------------------- thumbnails
    def _start_thumb_worker(self) -> None:
        if self._thumb_worker is not None and self._thumb_worker.isRunning():
            return
        jobs = []
        out_dir = self.root / ".vault" / "asset_thumbs"
        for asset in self.assets:
            if str(asset.get("kind") or "") not in _ASSET_THUMB_KINDS:
                continue
            aid = int(asset["id"])
            target = out_dir / f"{aid}.jpg"
            if aid in self._asset_icons:
                continue
            if target.exists():
                icon = _scaled_icon(target)
                if icon is not None:
                    self._asset_icons[aid] = icon
                    self._apply_icon(aid, icon)
                    continue
            jobs.append(asset)
        if not jobs:
            return
        worker = _AssetThumbWorker(self.root, jobs, self)
        worker.ready.connect(self._on_asset_thumb_ready)
        self._thumb_worker = worker
        worker.start()

    def _apply_icon(self, aid: int, icon: QIcon) -> None:
        self._asset_icons[aid] = icon
        li = self._list_items.get(aid)
        if li is not None:
            li.setIcon(icon)

    def _on_asset_thumb_ready(self, aid: int, path: str) -> None:
        if aid in self._asset_icons:
            return
        icon = _scaled_icon(Path(path))
        if icon is not None:
            self._apply_icon(int(aid), icon)

    def _stop_thumb_worker(self) -> None:
        worker = self._thumb_worker
        self._thumb_worker = None
        if worker is not None and worker.isRunning():
            worker.stop()
            # 子文件窗口关闭会被 WA_DeleteOnClose 销毁；固定等 3 秒后放弃会让运行中的
            # QThread 随父对象一起销毁并 abort，因此一直等到当前解码任务真正结束。
            while worker.isRunning():
                worker.wait(200)

    def done(self, result: int) -> None:
        self._stop_thumb_worker()
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop_thumb_worker()
        super().closeEvent(event)

    # ------------------------------------------------------------- open/reveal
    def _open_selected(self) -> None:
        asset = self._selected_asset()
        if asset is not None:
            self._open_asset(int(asset["id"]))

    def _open_asset_builtin(self, asset_id: int) -> bool:
        asset = self._asset_by_id.get(int(asset_id))
        if asset is None or builtin_mode_for_asset(asset, self.item.get("kind")) is None:
            return False
        # 播放器/阅读器挂到主窗口（而不是本选择窗口）：本窗口关闭时播放不中断，也不互相删除
        owner = self.parentWidget()
        handled = open_builtin(
            self.catalog, self.root, self.item_id, int(asset_id), parent=owner, assets=self.assets
        )
        if handled:
            self.hint.setText(f"已用内置播放/阅读打开：{asset.get('original_name') or ''}")
        return handled

    def _builtin_selected(self) -> None:
        aid = self._selected_asset_id()
        if aid is not None:
            self._open_asset_builtin(aid)

    def _reveal_selected(self) -> None:
        asset = self._selected_asset()
        if asset is not None:
            self._reveal_asset(int(asset["id"]))

    def _edit_selected(self) -> None:
        asset = self._selected_asset()
        if asset is not None:
            self._edit_asset(int(asset["id"]))

    def _open_asset(self, asset_id: int) -> bool:
        asset = self._asset_by_id.get(int(asset_id))
        if asset is None:
            return False
        path = self._asset_path(asset)
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"库内文件不存在：\n{path}\n\n可能已被移除，请刷新条目。")
            return False
        try:
            shell_ops.open_default(path)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"用系统默认程序打开失败：\n{exc}\n\n路径：{path}")
            return False
        self.accept()
        return True

    def _open_asset_with_app(self, asset_id: int, app) -> None:
        asset = self._asset_by_id.get(int(asset_id))
        if asset is None:
            return
        path = self._asset_path(asset)
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"库内文件不存在：\n{path}")
            return
        try:
            shell_ops.open_with_application(path, app)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"无法用所选程序打开该文件：\n{exc}\n\n路径：{path}")
            return
        self.accept()

    def _open_asset_with_other(self, asset_id: int) -> None:
        asset = self._asset_by_id.get(int(asset_id))
        if asset is None:
            return
        path = self._asset_path(asset)
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"库内文件不存在：\n{path}")
            return
        exe = choose_other_application(self)
        if exe is None:
            return
        try:
            shell_ops.open_with_executable(path, exe)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"无法用所选程序打开该文件：\n{exc}\n\n路径：{path}")
            return
        self.accept()

    def _reveal_asset(self, asset_id: int) -> None:
        asset = self._asset_by_id.get(int(asset_id))
        if asset is None:
            return
        path = self._asset_path(asset)
        folder = self.root / "library" / str(self.item.get("kind") or "") / self.item_id
        try:
            shell_ops.reveal_in_explorer(path if path.exists() else None, fallback_dir=folder)
        except Exception as exc:
            QMessageBox.warning(self, "无法在资源管理器中显示", f"未找到文件或文件夹：\n{exc}")

    def _copy_asset_path(self, asset_id: int) -> None:
        asset = self._asset_by_id.get(int(asset_id))
        if asset is None:
            return
        path = self._asset_path(asset)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(str(path))
            self.hint.setText(f"已复制文件地址：{path}")

    def _edit_asset(self, asset_id: int) -> None:
        asset = self.catalog.get_asset(int(asset_id)) or self._asset_by_id.get(int(asset_id))
        if asset is None:
            return
        dlg = AssetEditDialog(asset, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.catalog.update_asset_meta(int(asset_id), dlg.values())
        self._load_assets(select_id=int(asset_id))
        self.hint.setText(f"已保存内部资料：{asset_display(self.catalog.get_asset(int(asset_id)) or asset)['title']}")

    # ------------------------------------------------------------- context menu
    def _build_context_menu(self, asset_id: int) -> QMenu:
        menu = QMenu(self)
        asset = self._asset_by_id.get(int(asset_id))
        path = self._asset_path(asset) if asset is not None else None
        asset = self._asset_by_id.get(int(asset_id))
        path = self._asset_path(asset) if asset is not None else None
        act_open: QAction | None = None
        if builtin_mode_for_asset(asset, self.item.get("kind")) is not None:
            act_builtin = menu.addAction("内置播放 / 阅读")
            bf = act_builtin.font()
            bf.setBold(True)
            act_builtin.setFont(bf)
            menu.setDefaultAction(act_builtin)
            act_builtin.triggered.connect(lambda _checked=False, aid=asset_id: self._open_asset_builtin(aid))
            act_open = menu.addAction("用系统程序打开")
            act_open.triggered.connect(lambda _checked=False, aid=asset_id: self._open_asset(aid))
        else:
            act_open = menu.addAction("打开")
            font = act_open.font()
            font.setBold(True)
            act_open.setFont(font)
            menu.setDefaultAction(act_open)
            act_open.triggered.connect(lambda _checked=False, aid=asset_id: self._open_asset(aid))
        with_menu = menu.addMenu("打开方式")
        if path is not None and path.exists():
            build_open_with_menu(
                with_menu,
                path,
                lambda app, aid=asset_id: self._open_asset_with_app(aid, app),
                lambda aid=asset_id: self._open_asset_with_other(aid),
            )
        else:
            info = with_menu.addAction("文件不存在")
            info.setEnabled(False)
        menu.addSeparator()
        act_reveal = menu.addAction("在资源管理器中显示")
        act_reveal.triggered.connect(lambda _checked=False, aid=asset_id: self._reveal_asset(aid))
        act_copy = menu.addAction("复制文件地址")
        act_copy.triggered.connect(lambda _checked=False, aid=asset_id: self._copy_asset_path(aid))
        act_export = menu.addAction("导出到移动设备…")
        act_export.setEnabled(path is not None and path.is_file())
        act_export.triggered.connect(
            lambda _checked=False, p=path: self._export_asset_to_mobile(p)
        )
        menu.addSeparator()
        act_edit = menu.addAction("编辑资料…")
        act_edit.triggered.connect(lambda _checked=False, aid=asset_id: self._edit_asset(aid))
        return menu

    def _export_asset_to_mobile(self, path) -> None:
        if path is None or not Path(path).is_file():
            return
        from .device_transfer_dialog import DeviceTransferDialog

        DeviceTransferDialog(self, mode="export", files=[Path(path)]).exec()

    def _on_list_context_menu(self, pos) -> None:
        item = self.file_list.itemAt(pos)
        if item is None:
            return
        self.file_list.setCurrentItem(item)
        aid = self._selected_asset_id()
        if aid is not None:
            self._build_context_menu(aid).exec(self.file_list.viewport().mapToGlobal(pos))

    def _on_table_context_menu(self, pos) -> None:
        if not self.assets:
            return
        row = self.file_table.rowAt(pos.y())
        if row < 0 or row >= len(self.assets):
            return
        self.file_table.selectRow(row)
        self.file_table.setCurrentCell(row, 0)
        aid = self._selected_asset_id()
        if aid is not None:
            self._build_context_menu(aid).exec(self.file_table.viewport().mapToGlobal(pos))

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        try:
            aid = int(item.data(Qt.ItemDataRole.UserRole))
        except (TypeError, ValueError):
            return
        self.file_list.setCurrentItem(item)
        if self._open_asset_builtin(aid):
            return
        self._open_asset(aid)

    def _on_table_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self.assets):
            self.file_table.selectRow(row)
            self._open_asset(int(self.assets[row]["id"]))
