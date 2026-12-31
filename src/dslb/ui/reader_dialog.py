"""内置阅读窗口：小说/书籍阅读器（Apple Books 风格）+ 原有漫画/PDF 页视图。"""
from __future__ import annotations

import bisect
from dataclasses import replace
import math
from pathlib import Path
import time

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, QSizeF, QTimer, Qt, QUrl
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QIcon, QImage, QKeyEvent, QPainter, QPixmap,
    QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument,
)
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QProgressBar, QPushButton,
    QScrollArea, QSlider, QStackedWidget, QTextBrowser, QTextEdit, QVBoxLayout, QWidget,
)

from ..core import readers as readers_core
from ..core.catalog import Catalog
from ..core.reader_export import default_export_filename, write_annotations_export
from ..core.reader_prefs import (
    FONT_SIZE_MAX, FONT_SIZE_MIN, LINE_HEIGHT_MAX, LINE_HEIGHT_MIN,
    MARGIN_MAX, MARGIN_MIN, ReaderPrefs, load_reader_prefs, save_reader_prefs,
)
from .frameless_dialog import FramelessDialog
from .app_icons import AppIcons
from .endfield import tokens as app_tokens
from .reader_theme import (
    HIGHLIGHT_COLORS, READER_THEMES, available_font_families, import_custom_font,
    load_custom_fonts, reader_html_css, reader_menu_qss, reader_qss,
)

_BADGES = {
    readers_core.MODE_TEXT: "TXT · 文本阅读",
    readers_core.MODE_EPUB: "EPUB · 富文本阅读",
    readers_core.MODE_MANGA: "COMIC · 漫画阅读",
    readers_core.MODE_PDF: "PDF · 文档阅读",
}

_TEXT_MODES = (readers_core.MODE_TEXT, readers_core.MODE_EPUB)
_TEXT_FILE_DIALOG = "TXT"


def _norm_quote(text: str) -> str:
    return (text or "").replace("\u2029", "\n")


def _compact_text(text: str, limit: int = 48) -> str:
    s = " ".join(_norm_quote(text).split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


class ReaderTextPane(QTextBrowser):
    """阅读面：无边框透明画布 + 点击左右翻页区 + 翻页滚轮。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("readerPane")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.turn_callback = None
        self.wheel_turn_callback = None
        self._wheel_accum = 0
        self.page_mask_top = 0
        self.page_mask_bottom = 0
        self.page_mask_color = QColor("transparent")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def set_page_mask(self, top: int, clip_bottom: int, color: QColor) -> None:
        """分页模式在视口上下画同背景遮罩，遮住页边留白里溢出的上下行。"""
        top = max(0, int(top))
        clip_bottom = max(0, int(clip_bottom))
        changed = (top != self.page_mask_top or clip_bottom != self.page_mask_bottom
                   or color != self.page_mask_color)
        self.page_mask_top = top
        self.page_mask_bottom = clip_bottom
        self.page_mask_color = QColor(color)
        if changed:
            self.viewport().update()

    def clear_page_mask(self) -> None:
        if self.page_mask_top or self.page_mask_bottom:
            self.page_mask_top = 0
            self.page_mask_bottom = 0
            self.viewport().update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self.page_mask_top and not self.page_mask_bottom:
            return
        vp = self.viewport()
        h = vp.height()
        w = vp.width()
        painter = QPainter(vp)
        try:
            if self.page_mask_top > 0:
                painter.fillRect(0, 0, w, min(h, self.page_mask_top), self.page_mask_color)
            top_clip = min(h, max(0, self.page_mask_bottom))
            if top_clip < h:
                painter.fillRect(0, top_clip, w, h - top_clip, self.page_mask_color)
        finally:
            painter.end()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        if event.button() != Qt.MouseButton.LeftButton or self.turn_callback is None:
            return
        if self.textCursor().hasSelection():
            return
        pos = event.position().toPoint()
        if self.anchorAt(pos):
            return
        width = max(1, self.viewport().width())
        if pos.x() < width * 0.24:
            self.turn_callback(-1)
        elif pos.x() > width * 0.76:
            self.turn_callback(1)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self.wheel_turn_callback is not None and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            delta = event.angleDelta().y()
            if delta == 0:
                return super().wheelEvent(event)
            self._wheel_accum += delta
            steps = int(self._wheel_accum / 120)
            if steps:
                self._wheel_accum -= steps * 120
                direction = 1 if steps < 0 else -1
                for _ in range(min(abs(steps), 3)):
                    self.wheel_turn_callback(direction)
                event.accept()
                return
        super().wheelEvent(event)


class ComicPageScroll(QScrollArea):
    """漫画页画布：拖拽平移、左右点击翻页区、滚轮翻页（长页先滚到底再翻）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.zone_callback = None
        self.wheel_callback = None
        self._press_pos: QPoint | None = None
        self._scroll_start = (0, 0)
        self._drag_moved = False
        self.setWidgetResizable(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
            self._scroll_start = (
                self.horizontalScrollBar().value(),
                self.verticalScrollBar().value(),
            )
            self._drag_moved = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            pos = event.position().toPoint()
            dx = pos.x() - self._press_pos.x()
            dy = pos.y() - self._press_pos.y()
            if abs(dx) > 4 or abs(dy) > 4:
                self._drag_moved = True
            if self._drag_moved:
                self.horizontalScrollBar().setValue(self._scroll_start[0] - dx)
                self.verticalScrollBar().setValue(self._scroll_start[1] - dy)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            pos = event.position().toPoint()
            moved = self._drag_moved
            self._press_pos = None
            self._drag_moved = False
            if not moved and self.zone_callback is not None:
                w = max(1, self.viewport().width())
                if pos.x() < w * 0.22:
                    self.zone_callback(-1)
                elif pos.x() > w * 0.78:
                    self.zone_callback(1)
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self.wheel_callback is not None and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            dy = event.angleDelta().y()
            bar = self.verticalScrollBar()
            if dy < 0:
                if bar.value() < bar.maximum():
                    super().wheelEvent(event)
                    return
                self.wheel_callback(1)
                event.accept()
                return
            if dy > 0:
                if bar.value() > 0:
                    super().wheelEvent(event)
                    return
                self.wheel_callback(-1)
                event.accept()
                return
        super().wheelEvent(event)


class ReaderDialog(FramelessDialog):
    """内置阅读器：文字阅读（TXT/EPUB）与原有漫画/PDF 页视图。"""

    def __init__(
        self,
        catalog: Catalog,
        vault_root: str | Path,
        item_id: str,
        asset_id: int | None = None,
        *,
        parent=None,
        assets: list[dict] | None = None,
    ):
        super().__init__(parent)
        # 0.54 极简：阅读器自身有书名栏，外框不再重复显示窗口标题；保留拖动区域与窗口按钮。
        if getattr(self, "title_label", None) is not None:
            self.title_label.hide()
        self._reader_icon_buttons: list[tuple[QPushButton, str]] = []
        self.catalog = catalog
        self.root = Path(vault_root)
        self.item_id = item_id
        self.item = catalog.get_item(item_id) or {}
        all_assets = list(assets) if assets is not None else catalog.list_assets(item_id)
        self._all_assets = all_assets
        self.asset = next((a for a in all_assets if int(a["id"]) == int(asset_id)), None) if asset_id is not None else None
        if self.asset is None:
            self.asset = next((a for a in all_assets if readers_core.can_open_builtin_asset(a, self.item.get("kind"))), None)
        if self.asset is None and all_assets:
            self.asset = all_assets[0]
        self.asset_id = int(self.asset["id"]) if self.asset else None
        self.mode = readers_core.builtin_kind_for_asset(self.asset, self.item.get("kind"))
        if self.mode is None and str(self.item.get("kind") or "") in ("manga", "comic"):
            self.mode = readers_core.MODE_MANGA
        if self.mode is None:
            raise ValueError("该文件没有可用的内置阅读器")
        self.asset_path = readers_core.shell_ops.asset_path(self.root, self.asset) if self.asset else None
        if self.asset_path is not None and not self.asset_path.exists():
            raise FileNotFoundError(f"库内文件不存在：{self.asset_path}")
        # 固定版式漫画/画册 EPUB：不走重排文字阅读，复用页视图按需解码图片页
        self._epub_comic_mode = False
        if self.mode == readers_core.MODE_EPUB and self.asset_path is not None:
            try:
                if readers_core.epub_is_fixed_layout(self.asset_path):
                    self._epub_comic_mode = True
                    self.mode = readers_core.MODE_MANGA
            except Exception:
                self._epub_comic_mode = False

        self._is_text = self.mode in _TEXT_MODES
        self._prefs: ReaderPrefs = load_reader_prefs()
        self._font_size = self._prefs.font_size
        self._font_family = self._prefs.font_family
        self._chapter_index = 0
        self._page_index = 0
        self._double_page = False
        self._rtl = False
        self._loading = True
        self._closing = False
        self._comic: readers_core.ComicBook | readers_core.EpubComicBook | None = None
        self._pdf: readers_core.PdfBook | None = None
        self._text_book: readers_core.TextBook | None = None
        self._epub_book: readers_core.EpubBook | None = None
        self._progress_saved_ts = 0
        self._annotations: list[dict] = []
        self._history: list[dict] = []
        self._search_results: list[dict] = []
        self._search_query = ""
        self._epub_pages_sig: tuple | None = None
        self._epub_pages_cache: list[int] = []
        self._paged_starts_cache: tuple | None = None
        self._drawer_tab = 0
        self._fullscreen = False
        self._suppress_scroll = False
        self._comic_ui = self.mode == readers_core.MODE_MANGA
        self._fit_mode = "page"
        self._pdf_zoom = 1.0

        self.setObjectName("readerDialog")
        self.setWindowTitle(f"内置阅读 · {self.item.get('title') or '未命名'}")
        self.resize(1120, 800)
        self.setMinimumSize(820, 560)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._progress_timer = QTimer(self)
        self._progress_timer.setSingleShot(True)
        self._progress_timer.setInterval(500)
        self._progress_timer.timeout.connect(self._save_progress)
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(80)
        self._resize_timer.timeout.connect(self._rerender_page)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(240)
        self._search_timer.timeout.connect(self._run_search)

        if self._is_text:
            load_custom_fonts()
            self._build_text_ui()
        elif self._comic_ui:
            self._build_comic_ui()
        else:
            self._build_page_ui()
        self._refresh_reader_icons()

        self._load_content()
        self._loading = False
        self._load_annotations()
        if self._is_text:
            self._refresh_drawer_panels()
            self._restore_progress()
            QTimer.singleShot(0, self._after_text_shown)
        else:
            self._restore_progress()
            self._refresh_drawer_panels()
            self._update_bookmark_button()
            QTimer.singleShot(0, self._rerender_page)

    # ============================================================ TEXT UI
    def _build_text_ui(self) -> None:
        self.reader_root = QWidget(self.body)
        self.reader_root.setObjectName("readerRoot")
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)
        self.body_layout.addWidget(self.reader_root)

        root = QVBoxLayout(self.reader_root)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- top bar (Apple Books-like quiet chrome)
        top = QFrame(self.reader_root)
        top.setObjectName("readerTopBar")
        top.setFixedHeight(46)
        top_l = QHBoxLayout(top)
        top_l.setContentsMargins(10, 4, 10, 4)
        top_l.setSpacing(4)
        self.btn_reader_close = self._icon_btn("back", "关闭阅读器")
        self.btn_reader_close.clicked.connect(self.reject)
        top_l.addWidget(self.btn_reader_close)
        top_l.addStretch(1)
        title_box = QWidget(top)
        title_box.setObjectName("readerTitleBox")
        tb_l = QVBoxLayout(title_box)
        tb_l.setContentsMargins(0, 0, 0, 0)
        tb_l.setSpacing(1)
        self.heading = QLabel(str(self.item.get("title") or "未命名"), title_box)
        self.heading.setObjectName("readerTopTitle")
        self.heading.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        tb_l.addWidget(self.heading)
        self.subtitle = QLabel("", title_box)
        self.subtitle.setObjectName("readerTopSub")
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        tb_l.addWidget(self.subtitle)
        self.subtitle.hide()
        top_l.addWidget(title_box, 2)
        top_l.addStretch(1)
        self.btn_history_back = self._icon_btn("back", "返回上一个阅读位置（Alt+← / Backspace）")
        self.btn_history_back.setEnabled(False)
        self.btn_history_back.clicked.connect(self._go_back)
        top_l.addWidget(self.btn_history_back)
        self.btn_bookmark = self._icon_btn("bookmark", "在当前位置添加/移除书签（Ctrl+D）", kind="bookmark")
        self.btn_bookmark.setCheckable(True)
        self.btn_bookmark.clicked.connect(self._toggle_bookmark)
        top_l.addWidget(self.btn_bookmark)
        root.addWidget(top)
        self.top_bar = top

        # ---- main area: centered reading page + right drawer
        main_row = QHBoxLayout()
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(0)
        self.stage = QFrame(self.reader_root)
        self.stage.setObjectName("readerStage")
        stage_l = QHBoxLayout(self.stage)
        stage_l.setContentsMargins(0, 0, 0, 0)
        stage_l.setSpacing(0)
        stage_l.addStretch(1)
        self.stack = QStackedWidget(self.stage)
        self.stack.setObjectName("readerStack")
        self.stack.setMaximumWidth(980)
        self.stack.setMinimumWidth(320)
        self.text_view = ReaderTextPane(self.stack)
        self.epub_view = ReaderTextPane(self.stack)
        for pane in (self.text_view, self.epub_view):
            pane.turn_callback = self._turn_from_click
            pane.wheel_turn_callback = self._turn_from_wheel
            pane.verticalScrollBar().valueChanged.connect(self._on_text_scroll)
            pane.verticalScrollBar().rangeChanged.connect(self._on_text_range_changed)
            pane.anchorClicked.connect(self._on_epub_link)
            pane.customContextMenuRequested.connect(lambda pos, p=pane: self._show_text_context_menu(p, pos))
            pane.installEventFilter(self)
        self.stack.addWidget(self.text_view)
        self.stack.addWidget(self.epub_view)
        stage_l.addWidget(self.stack, 100)
        stage_l.addStretch(1)

        self.drawer = QFrame(self.reader_root)
        self.drawer.setObjectName("readerDrawer")
        self.drawer.setFixedWidth(336)
        self.drawer.hide()
        self._build_drawer(self.drawer)
        # 目录/书签/标注/搜索从左侧展开，与左下角入口同侧
        main_row.addWidget(self.drawer)
        main_row.addWidget(self.stage, 1)
        root.addLayout(main_row, 1)

        # hidden legacy compatibility widgets (old tests/ external callers may access)
        self.chapter_combo = QComboBox(self.reader_root)
        self.chapter_combo.setObjectName("readerChapter")
        self.chapter_combo.hide()
        self.chapter_combo.currentIndexChanged.connect(self._on_chapter_combo_changed)

        # ---- bottom bar
        bottom = QFrame(self.reader_root)
        bottom.setObjectName("readerBottomBar")
        bottom.setFixedHeight(46)
        bot_l = QHBoxLayout(bottom)
        bot_l.setContentsMargins(10, 4, 10, 4)
        bot_l.setSpacing(2)
        self.btn_contents = self._icon_btn("list", "目录（Ctrl+T）")
        self.btn_contents.clicked.connect(lambda: self._open_drawer_tab(0))
        bot_l.addWidget(self.btn_contents)
        self.btn_bookmarks = self._icon_btn("bookmark", "书签列表")
        self.btn_bookmarks.clicked.connect(lambda: self._open_drawer_tab(1))
        bot_l.addWidget(self.btn_bookmarks)
        self.btn_annotations = self._icon_btn("edit", "高亮与批注")
        self.btn_annotations.clicked.connect(lambda: self._open_drawer_tab(2))
        bot_l.addWidget(self.btn_annotations)
        bot_l.addStretch(1)

        nav_box = QWidget(bottom)
        nav_l = QHBoxLayout(nav_box)
        nav_l.setContentsMargins(0, 0, 0, 0)
        nav_l.setSpacing(6)
        self.btn_prev_page = self._rbtn("‹", "nav")
        self.btn_prev_page.setFixedSize(30, 30)
        self.btn_prev_page.setToolTip("上一页（← / PageUp）")
        self.btn_prev_page.clicked.connect(lambda: self._turn_page(-1))
        nav_l.addWidget(self.btn_prev_page)
        self.progress_label = QLabel("", bottom)
        self.progress_label.setObjectName("readerProgressLabel")
        self.progress_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.progress_label.setMinimumWidth(160)
        nav_l.addWidget(self.progress_label)
        self.btn_next_page = self._rbtn("›", "nav")
        self.btn_next_page.setFixedSize(30, 30)
        self.btn_next_page.setToolTip("下一页（→ / PageDown / 空格）")
        self.btn_next_page.clicked.connect(lambda: self._turn_page(1))
        nav_l.addWidget(self.btn_next_page)
        bot_l.addWidget(nav_box)
        bot_l.addStretch(1)

        self.btn_search = self._icon_btn("search", "搜索全书（Ctrl+F）")
        self.btn_search.clicked.connect(lambda: self._open_drawer_tab(3))
        bot_l.addWidget(self.btn_search)
        self.btn_fullscreen = self._icon_btn("fullscreen", "全屏阅读（F11）")
        self.btn_fullscreen.clicked.connect(self._toggle_fullscreen)
        bot_l.addWidget(self.btn_fullscreen)
        self.btn_appearance = self._rbtn("Aa", "primary")
        self.btn_appearance.setFixedSize(34, 30)
        self.btn_appearance.setToolTip("外观设置")
        self.btn_appearance.clicked.connect(self._toggle_appearance)
        bot_l.addWidget(self.btn_appearance)
        root.addWidget(bottom)
        self.bottom_bar = bottom

        # hidden legacy hint for external code compatibility
        self.hint = QLabel("", self.reader_root)
        self.hint.hide()
        self._build_appearance_panel()
        self._apply_reader_theme()

    # ============================================================ COMIC UI
    def _build_comic_ui(self) -> None:
        self._comic_ui = True
        self._fit_mode = "page"
        self.reader_root = QWidget(self.body)
        self.reader_root.setObjectName("readerRoot")
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)
        self.body_layout.addWidget(self.reader_root)
        root = QVBoxLayout(self.reader_root)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        top = QFrame(self.reader_root)
        top.setObjectName("readerTopBar")
        top.setFixedHeight(46)
        top_l = QHBoxLayout(top)
        top_l.setContentsMargins(10, 4, 10, 4)
        top_l.setSpacing(4)
        self.btn_reader_close = self._icon_btn("back", "关闭阅读器")
        self.btn_reader_close.clicked.connect(self.reject)
        top_l.addWidget(self.btn_reader_close)
        top_l.addStretch(1)
        title_box = QWidget(top)
        title_box.setObjectName("readerTitleBox")
        tb_l = QVBoxLayout(title_box)
        tb_l.setContentsMargins(0, 0, 0, 0)
        tb_l.setSpacing(1)
        self.heading = QLabel(str(self.item.get("title") or "未命名"), title_box)
        self.heading.setObjectName("readerTopTitle")
        self.heading.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        tb_l.addWidget(self.heading)
        self.subtitle = QLabel("", title_box)
        self.subtitle.setObjectName("readerTopSub")
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        tb_l.addWidget(self.subtitle)
        self.subtitle.hide()
        top_l.addWidget(title_box, 2)
        top_l.addStretch(1)
        self.btn_bookmark = self._icon_btn("bookmark", "在当前页添加/移除书签（Ctrl+D）", kind="bookmark")
        self.btn_bookmark.setCheckable(True)
        self.btn_bookmark.clicked.connect(self._toggle_bookmark)
        top_l.addWidget(self.btn_bookmark)
        self.btn_page_note = self._icon_btn("edit", "给当前页添加/编辑文字批注")
        self.btn_page_note.clicked.connect(self._edit_or_add_page_note)
        top_l.addWidget(self.btn_page_note)
        self.btn_page_mark = self._icon_btn("flag", "给当前页添加/更改彩色标记")
        self.btn_page_mark.clicked.connect(self._show_page_marker_menu)
        top_l.addWidget(self.btn_page_mark)
        self.btn_fullscreen = self._icon_btn("fullscreen", "全屏阅读（F11；Esc 退出）")
        self.btn_fullscreen.clicked.connect(self._toggle_fullscreen)
        top_l.addWidget(self.btn_fullscreen)
        root.addWidget(top)
        self.top_bar = top

        stage = QFrame(self.reader_root)
        stage.setObjectName("readerStage")
        stage_l = QHBoxLayout(stage)
        stage_l.setContentsMargins(0, 0, 0, 0)
        stage_l.setSpacing(0)
        self.stack = QStackedWidget(stage)
        self.stack.setObjectName("readerStack")
        self.page_scroll = ComicPageScroll(self.stack)
        self.page_scroll.setObjectName("readerScroll")
        self.page_scroll.setStyleSheet(
            "QScrollArea { background-color: #0B0D11; border: none; }"
            "QLabel#readerPage { background: transparent; color: #E6E9EF; font-size: 16px; }"
        )
        self.page_scroll.viewport().setStyleSheet("background-color: #0B0D11;")
        self.page_label = QLabel(self.page_scroll)
        self.page_label.setObjectName("readerPage")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_label.setStyleSheet("background: transparent;")
        self.page_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.page_scroll.setWidget(self.page_label)
        self.page_scroll.zone_callback = self._on_comic_zone
        self.page_scroll.wheel_callback = self._on_comic_wheel
        self.page_scroll.installEventFilter(self)
        self.stack.addWidget(self.page_scroll)
        stage_l.addWidget(self.stack)
        self.stage = stage
        self.drawer = QFrame(self.reader_root)
        self.drawer.setObjectName("readerDrawer")
        self.drawer.setFixedWidth(336)
        self.drawer.hide()
        self._build_drawer(self.drawer)
        self._prepare_page_drawer()
        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(0)
        body_row.addWidget(self.drawer)
        body_row.addWidget(stage, 1)
        root.addLayout(body_row, 1)

        bottom = QFrame(self.reader_root)
        bottom.setObjectName("readerBottomBar")
        bottom.setFixedHeight(46)
        bot_l = QHBoxLayout(bottom)
        bot_l.setContentsMargins(10, 4, 10, 4)
        bot_l.setSpacing(2)
        self.comic_mode_label = QLabel("", bottom)
        self.comic_mode_label.setObjectName("readerBottomLabel")
        bot_l.addWidget(self.comic_mode_label)
        self.btn_bookmarks = self._icon_btn("bookmark", "书签列表")
        self.btn_bookmarks.clicked.connect(lambda: self._open_drawer_tab(1))
        bot_l.addWidget(self.btn_bookmarks)
        self.btn_annotations = self._icon_btn("edit", "页面标记与批注")
        self.btn_annotations.clicked.connect(lambda: self._open_drawer_tab(2))
        bot_l.addWidget(self.btn_annotations)
        bot_l.addStretch(1)
        self.btn_prev_comic = self._rbtn("‹", "nav")
        self.btn_prev_comic.setFixedSize(30, 30)
        self.btn_prev_comic.setToolTip("上一页（← / PageUp）")
        self.btn_prev_comic.clicked.connect(lambda: self._step_page(-1))
        bot_l.addWidget(self.btn_prev_comic)
        self.progress_label = QLabel("", bottom)
        self.progress_label.setObjectName("readerProgressLabel")
        self.progress_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress_label.setMinimumWidth(190)
        bot_l.addWidget(self.progress_label)
        self.btn_next_comic = self._rbtn("›", "nav")
        self.btn_next_comic.setFixedSize(30, 30)
        self.btn_next_comic.setToolTip("下一页（→ / PageDown / 空格）")
        self.btn_next_comic.clicked.connect(lambda: self._step_page(1))
        bot_l.addWidget(self.btn_next_comic)
        bot_l.addStretch(1)
        self.btn_comic_options = self._icon_btn("detail", "阅读方向、单双页与页面适应")
        self.btn_comic_options.clicked.connect(self._toggle_comic_options)
        bot_l.addWidget(self.btn_comic_options)
        root.addWidget(bottom)
        self.bottom_bar = bottom

        # hidden compatibility widgets for old callers/tests
        self.page_label_top = QLabel("", self.reader_root)
        self.page_label_top.hide()
        self.progress_bar = QProgressBar(self.reader_root)
        self.progress_bar.hide()
        self.hint = QLabel("", self.reader_root)
        self.hint.hide()

        self._build_comic_options_panel()
        self.setStyleSheet(reader_qss("night"))
        self._refresh_reader_icons()
        self._sync_comic_options()
        self._set_comic_fit("page")

    def _build_comic_options_panel(self) -> None:
        panel = QFrame(self.reader_root)
        panel.setObjectName("readerAppearancePanel")
        panel.setFixedWidth(338)
        panel.hide()
        self.comic_options_panel = panel
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        head = QHBoxLayout()
        title = QLabel("阅读显示", panel)
        title.setObjectName("readerPanelTitle")
        head.addWidget(title)
        head.addStretch(1)
        close_b = self._rbtn("×", "small")
        close_b.setFixedWidth(26)
        close_b.setToolTip("关闭显示设置")
        close_b.clicked.connect(panel.hide)
        head.addWidget(close_b)
        lay.addLayout(head)

        self._comic_direction_group = QButtonGroup(self)
        self._comic_direction_group.setExclusive(True)
        self._comic_layout_group = QButtonGroup(self)
        self._comic_layout_group.setExclusive(True)
        self._comic_fit_group = QButtonGroup(self)
        self._comic_fit_group.setExclusive(True)

        lbl = QLabel("翻页方向", panel)
        lbl.setObjectName("readerPanelLabel")
        lay.addWidget(lbl)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_ltr = self._rbtn("从左向右", "segment")
        self.btn_rtl = self._rbtn("从右向左", "segment")
        for b, rtl in ((self.btn_ltr, False), (self.btn_rtl, True)):
            b.setCheckable(True)
            self._comic_direction_group.addButton(b)
            b.clicked.connect(lambda _checked=False, val=rtl: self._set_comic_rtl(val))
            row.addWidget(b, 1)
        lay.addLayout(row)

        lbl = QLabel("页面布局", panel)
        lbl.setObjectName("readerPanelLabel")
        lay.addWidget(lbl)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_single = self._rbtn("单页", "segment")
        self.btn_double = self._rbtn("双页", "segment")
        for b, double in ((self.btn_single, False), (self.btn_double, True)):
            b.setCheckable(True)
            self._comic_layout_group.addButton(b)
            b.clicked.connect(lambda _checked=False, val=double: self._set_page_mode(val))
            row.addWidget(b, 1)
        lay.addLayout(row)

        lbl = QLabel("页面适应", panel)
        lbl.setObjectName("readerPanelLabel")
        lay.addWidget(lbl)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_fit_page = self._rbtn("适应页面", "segment")
        self.btn_fit_width = self._rbtn("适应宽度", "segment")
        self.btn_fit_height = self._rbtn("适应高度", "segment")
        for b, key in ((self.btn_fit_page, "page"), (self.btn_fit_width, "width"), (self.btn_fit_height, "height")):
            b.setCheckable(True)
            self._comic_fit_group.addButton(b)
            b.clicked.connect(lambda _checked=False, k=key: self._set_comic_fit(k))
            row.addWidget(b, 1)
        lay.addLayout(row)
        self._sync_comic_options()

    def _position_comic_options_panel(self) -> None:
        if not hasattr(self, "comic_options_panel"):
            return
        panel = self.comic_options_panel
        panel.adjustSize()
        rw = max(1, self.reader_root.width())
        x = max(12, rw - panel.width() - 22)
        bottom_top = self.bottom_bar.y() if self.bottom_bar.isVisible() else self.reader_root.height()
        y = max(8, min(self.reader_root.height() - panel.height() - 8, bottom_top - panel.height() - 12))
        panel.move(x, y)

    def _toggle_comic_options(self) -> None:
        panel = self.comic_options_panel
        if panel.isVisible():
            panel.hide()
            return
        self._sync_comic_options()
        self._position_comic_options_panel()
        panel.show()
        panel.raise_()

    def _sync_comic_options(self) -> None:
        if not hasattr(self, "btn_rtl"):
            return
        for b, on in (
            (self.btn_rtl, bool(self._rtl)), (self.btn_ltr, not bool(self._rtl)),
            (self.btn_double, bool(self._double_page)), (self.btn_single, not bool(self._double_page)),
            (self.btn_fit_page, self._fit_mode == "page"),
            (self.btn_fit_width, self._fit_mode == "width"),
            (self.btn_fit_height, self._fit_mode == "height"),
        ):
            b.blockSignals(True)
            b.setChecked(bool(on))
            b.blockSignals(False)
        self._update_comic_mode_label()

    def _update_comic_mode_label(self) -> None:
        if not hasattr(self, "comic_mode_label"):
            return
        dbl = "双页" if self._double_page else "单页"
        direction = "从右向左" if self._rtl else "从左向右"
        fit = {"page": "适应页面", "width": "适应宽度", "height": "适应高度"}.get(self._fit_mode, "适应页面")
        self.comic_mode_label.setText(f"{dbl} · {direction} · {fit}")

    def _set_comic_rtl(self, rtl: bool) -> None:
        self._rtl = bool(rtl)
        if hasattr(self, "btn_rtl"):
            self._sync_comic_options()
        self._rerender_page()

    def _set_comic_fit(self, mode: str) -> None:
        if mode not in ("page", "width", "height"):
            mode = "page"
        self._fit_mode = mode
        self._sync_comic_options()
        if hasattr(self, "page_scroll"):
            if mode == "width":
                self.page_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
                self.page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.page_scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            elif mode == "height":
                self.page_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
                self.page_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
            else:
                self.page_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.page_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._rerender_page()

    def _on_comic_zone(self, side: int) -> None:
        # side=-1 左边缘、+1 右边缘；RTL 时左边缘是下一页
        if self._rtl:
            self._step_page(1 if side < 0 else -1)
        else:
            self._step_page(1 if side > 0 else -1)

    def _on_comic_wheel(self, direction: int) -> None:
        self._step_page(1 if direction > 0 else -1)

    def _handle_comic_key(self, event: QKeyEvent) -> bool:
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        if key == Qt.Key.Key_F11:
            self._toggle_fullscreen()
            return True
        if key == Qt.Key.Key_Escape:
            if hasattr(self, "comic_options_panel") and self.comic_options_panel.isVisible():
                self.comic_options_panel.hide()
                return True
            if hasattr(self, "drawer") and self.drawer.isVisible():
                self._close_drawer()
                return True
            if self._fullscreen:
                self._toggle_fullscreen()
                return True
            return False
        if ctrl and key == Qt.Key.Key_D:
            self._toggle_bookmark()
            return True
        if ctrl or alt:
            return False
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown, Qt.Key.Key_Space) or key == Qt.Key.Key_End:
            if key == Qt.Key.Key_End:
                self._show_page(self._max_page_index())
                return True
            if key == Qt.Key.Key_Space and shift:
                self._step_page(-1)
            elif key == Qt.Key.Key_Right and self._rtl:
                self._step_page(-1)
            else:
                self._step_page(1)
            return True
        if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp, Qt.Key.Key_Home):
            if key == Qt.Key.Key_Home:
                self._show_page(0)
                return True
            if key == Qt.Key.Key_Left and self._rtl:
                self._step_page(1)
            else:
                self._step_page(-1)
            return True
        return False

    def _rbtn(self, text: str, kind: str = "tool") -> QPushButton:
        btn = QPushButton(text, self)
        btn.setObjectName("readerBtn")
        btn.setProperty("kind", kind)
        btn.setAutoDefault(False)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        return btn

    def _icon_btn(self, icon_name: str, tip: str, kind: str = "tool", size: int = 32) -> QPushButton:
        """0.54：阅读器工具按钮统一纯图标 + tooltip（主题切换时重上色）。"""
        btn = self._rbtn("", kind)
        btn.setFixedSize(size, size)
        btn.setIconSize(QSize(18, 18))
        btn.setToolTip(tip)
        btn.setProperty("readerIcon", icon_name)
        btn.setProperty("iconOnly", True)
        self._reader_icon_buttons.append((btn, icon_name))
        return btn

    def _refresh_reader_icons(self) -> None:
        buttons = getattr(self, "_reader_icon_buttons", None)
        if not buttons:
            return
        if getattr(self, "_is_text", False):
            theme = READER_THEMES.get(self._prefs.theme, READER_THEMES["day"])
            muted = theme.get("muted") or theme.get("ink") or "#333333"
            accent = theme.get("accent") or muted
        elif getattr(self, "_comic_ui", False):
            theme = READER_THEMES["night"]
            muted, accent = theme["muted"], theme["accent"]
        else:
            t = app_tokens()
            muted, accent = t["muted"], t["accent"]
        for btn, icon_name in buttons:
            try:
                name = icon_name
                if btn is getattr(self, "btn_fullscreen", None) and btn.isChecked():
                    name = "exit_fullscreen"
                color = accent if (btn.isCheckable() and btn.isChecked()) else muted
                btn.setIcon(AppIcons.get(name, color))
            except RuntimeError:
                continue

    def _prepare_page_drawer(self) -> None:
        """漫画/PDF 共用书签+标注抽屉；隐藏不适用的目录/搜索页签。"""
        if not hasattr(self, "drawer_tabs"):
            return
        for idx in (0, 3):
            if idx < len(self.drawer_tabs):
                self.drawer_tabs[idx].hide()
        self.drawer_stack.setCurrentIndex(1)
        self._drawer_tab = 1
        for i, btn in enumerate(self.drawer_tabs):
            btn.setChecked(i == 1)

    def _build_drawer(self, drawer: QFrame) -> None:
        lay = QVBoxLayout(drawer)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(2)
        self.drawer_tabs: list[QPushButton] = []
        for i, (_label, key) in enumerate((("目录", "toc"), ("书签", "bookmarks"), ("标注", "annotations"), ("搜索", "search"))):
            b = self._rbtn(_label, "tab")
            b.setCheckable(True)
            b.clicked.connect(lambda _checked=False, idx=i: self._set_drawer_tab(idx))
            head.addWidget(b)
            self.drawer_tabs.append(b)
        head.addStretch(1)
        close_btn = self._rbtn("×", "small")
        close_btn.setFixedWidth(28)
        close_btn.setToolTip("收起侧栏")
        close_btn.clicked.connect(self._close_drawer)
        head.addWidget(close_btn)
        lay.addLayout(head)

        self.drawer_stack = QStackedWidget(drawer)
        # 0: TOC
        self.toc_list = QListWidget(drawer)
        self.toc_list.setObjectName("readerList")
        self.toc_list.setWordWrap(True)
        self.toc_list.setUniformItemSizes(False)
        self.toc_list.itemClicked.connect(self._on_toc_clicked)
        self.drawer_stack.addWidget(self.toc_list)
        # 1: bookmarks
        bm_page = QWidget(drawer)
        bm_l = QVBoxLayout(bm_page)
        bm_l.setContentsMargins(0, 0, 0, 0)
        bm_l.setSpacing(6)
        self.bookmark_list = QListWidget(drawer)
        self.bookmark_list.setObjectName("readerList")
        self.bookmark_list.setWordWrap(True)
        self.bookmark_list.setUniformItemSizes(False)
        self.bookmark_list.itemClicked.connect(self._on_bookmark_clicked)
        self.bookmark_list.customContextMenuRequested.connect(self._show_bookmark_menu)
        self.bookmark_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        bm_l.addWidget(self.bookmark_list, 1)
        bm_foot = QHBoxLayout()
        bm_foot.addStretch(1)
        self.btn_delete_bookmark = self._rbtn("删除所选", "small")
        self.btn_delete_bookmark.clicked.connect(lambda: self._delete_selected_annotation(self.bookmark_list, ("bookmark",)))
        bm_foot.addWidget(self.btn_delete_bookmark)
        bm_l.addLayout(bm_foot)
        self.drawer_stack.addWidget(bm_page)
        # 2: annotations (highlights + notes)
        ann_page = QWidget(drawer)
        ann_l = QVBoxLayout(ann_page)
        ann_l.setContentsMargins(0, 0, 0, 0)
        ann_l.setSpacing(6)
        self.annotation_list = QListWidget(drawer)
        self.annotation_list.setObjectName("readerList")
        self.annotation_list.setWordWrap(True)
        self.annotation_list.setUniformItemSizes(False)
        self.annotation_list.itemClicked.connect(self._on_annotation_clicked)
        self.annotation_list.customContextMenuRequested.connect(self._show_annotation_menu)
        self.annotation_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        ann_l.addWidget(self.annotation_list, 1)
        ann_foot = QHBoxLayout()
        ann_foot.addStretch(1)
        self.btn_export_annotations = self._rbtn("导出", "small")
        self.btn_export_annotations.setToolTip("把本书书签、高亮与批注导出为 Markdown 或 JSON")
        self.btn_export_annotations.clicked.connect(self._export_annotations)
        ann_foot.addWidget(self.btn_export_annotations)
        self.btn_delete_annotation = self._rbtn("删除所选", "small")
        self.btn_delete_annotation.clicked.connect(
            lambda: self._delete_selected_annotation(self.annotation_list, ("highlight", "note"))
        )
        ann_foot.addWidget(self.btn_delete_annotation)
        ann_l.addLayout(ann_foot)
        self.drawer_stack.addWidget(ann_page)
        # 3: search
        search_page = QWidget(drawer)
        s_l = QVBoxLayout(search_page)
        s_l.setContentsMargins(0, 0, 0, 0)
        s_l.setSpacing(8)
        self.search_edit = QLineEdit(drawer)
        self.search_edit.setObjectName("readerSearchEdit")
        self.search_edit.setPlaceholderText("搜索全书…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_search_text_changed)
        self.search_edit.returnPressed.connect(self._run_search)
        s_l.addWidget(self.search_edit)
        self.search_empty = QLabel("输入关键词搜索", drawer)
        self.search_empty.setObjectName("readerDrawerEmpty")
        self.search_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.search_empty.setWordWrap(True)
        s_l.addWidget(self.search_empty)
        self.search_list = QListWidget(drawer)
        self.search_list.setObjectName("readerList")
        self.search_list.setWordWrap(True)
        self.search_list.setUniformItemSizes(False)
        self.search_list.itemClicked.connect(self._on_search_result_clicked)
        self.search_list.hide()
        s_l.addWidget(self.search_list, 1)
        self.drawer_stack.addWidget(search_page)
        lay.addWidget(self.drawer_stack, 1)

    def _build_appearance_panel(self) -> None:
        panel = QFrame(self.reader_root)
        panel.setObjectName("readerAppearancePanel")
        panel.setFixedWidth(352)
        self.appearance_panel = panel
        panel.hide()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel("阅读外观", panel)
        title.setObjectName("readerPanelTitle")
        head.addWidget(title)
        head.addStretch(1)
        close_b = self._rbtn("×", "small")
        close_b.setFixedWidth(26)
        close_b.setToolTip("关闭外观设置")
        close_b.clicked.connect(lambda: panel.hide())
        head.addWidget(close_b)
        lay.addLayout(head)

        lbl_theme = QLabel("主题", panel)
        lbl_theme.setObjectName("readerPanelLabel")
        lay.addWidget(lbl_theme)
        theme_row = QHBoxLayout()
        theme_row.setSpacing(6)
        self.theme_buttons: dict[str, QPushButton] = {}
        for key, theme in READER_THEMES.items():
            b = self._rbtn(theme["label"], "theme")
            b.setCheckable(True)
            b.setIcon(self._swatch_icon(theme["swatch"], theme["swatch_border"]))
            b.setIconSize(QSize(14, 14))
            b.clicked.connect(lambda _checked=False, k=key: self._set_theme(k))
            theme_row.addWidget(b, 1)
            self.theme_buttons[key] = b
        lay.addLayout(theme_row)

        lbl_font = QLabel("字体", panel)
        lbl_font.setObjectName("readerPanelLabel")
        lay.addWidget(lbl_font)
        self.font_combo = QComboBox(panel)
        self.font_combo.setObjectName("readerFontCombo")
        self.font_combo.setMaxVisibleItems(14)
        for fam in available_font_families(self._prefs.font_family):
            self.font_combo.addItem(fam)
        self.font_combo.setCurrentText(self._prefs.font_family)
        self.font_combo.currentTextChanged.connect(self._on_font_changed)
        font_row = QHBoxLayout()
        font_row.setSpacing(6)
        font_row.addWidget(self.font_combo, 1)
        self.btn_import_font = self._rbtn("导入字体", "small")
        self.btn_import_font.setToolTip("导入本地 TTF/OTF 字体（复制到 DSLB 配置目录，字体许可由你负责）")
        self.btn_import_font.clicked.connect(self._import_font)
        font_row.addWidget(self.btn_import_font)
        lay.addLayout(font_row)

        size_row = QHBoxLayout()
        size_row.setSpacing(8)
        lbl_size = QLabel("字号", panel)
        lbl_size.setObjectName("readerPanelLabel")
        size_row.addWidget(lbl_size)
        size_row.addStretch(1)
        self.btn_font_minus = self._rbtn("A−", "small")
        self.btn_font_minus.setToolTip("减小字号（Ctrl+-）")
        self.btn_font_minus.clicked.connect(lambda: self._change_font_size(-1))
        size_row.addWidget(self.btn_font_minus)
        self.lbl_font_size = QLabel(str(self._prefs.font_size), panel)
        self.lbl_font_size.setObjectName("readerPanelValue")
        self.lbl_font_size.setMinimumWidth(28)
        self.lbl_font_size.setAlignment(Qt.AlignmentFlag.AlignCenter)
        size_row.addWidget(self.lbl_font_size)
        self.btn_font_plus = self._rbtn("A+", "small")
        self.btn_font_plus.setToolTip("增大字号（Ctrl++）")
        self.btn_font_plus.clicked.connect(lambda: self._change_font_size(1))
        size_row.addWidget(self.btn_font_plus)
        lay.addLayout(size_row)

        lh_row = QHBoxLayout()
        lh_lbl = QLabel("行距", panel)
        lh_lbl.setObjectName("readerPanelLabel")
        lh_row.addWidget(lh_lbl)
        lh_row.addStretch(1)
        self.lbl_line_height = QLabel(f"{self._prefs.line_height:.1f}", panel)
        self.lbl_line_height.setObjectName("readerPanelValue")
        lh_row.addWidget(self.lbl_line_height)
        lay.addLayout(lh_row)
        self.line_height_slider = QSlider(Qt.Orientation.Horizontal, panel)
        self.line_height_slider.setObjectName("readerSlider")
        self.line_height_slider.setRange(int(LINE_HEIGHT_MIN * 100), int(LINE_HEIGHT_MAX * 100))
        self.line_height_slider.setValue(int(round(self._prefs.line_height * 100)))
        self.line_height_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.line_height_slider.valueChanged.connect(self._on_line_height_changed)
        lay.addWidget(self.line_height_slider)

        margin_row = QHBoxLayout()
        margin_lbl = QLabel("页边距", panel)
        margin_lbl.setObjectName("readerPanelLabel")
        margin_row.addWidget(margin_lbl)
        margin_row.addStretch(1)
        self.lbl_margin = QLabel(f"{self._prefs.margin} px", panel)
        self.lbl_margin.setObjectName("readerPanelValue")
        margin_row.addWidget(self.lbl_margin)
        lay.addLayout(margin_row)
        self.margin_slider = QSlider(Qt.Orientation.Horizontal, panel)
        self.margin_slider.setObjectName("readerSlider")
        self.margin_slider.setRange(MARGIN_MIN, MARGIN_MAX)
        self.margin_slider.setValue(self._prefs.margin)
        self.margin_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.margin_slider.valueChanged.connect(self._on_margin_changed)
        lay.addWidget(self.margin_slider)

        mode_row = QHBoxLayout()
        mode_lbl = QLabel("翻页", panel)
        mode_lbl.setObjectName("readerPanelLabel")
        mode_row.addWidget(mode_lbl)
        mode_row.addStretch(1)
        self.btn_mode_paged = self._rbtn("分页", "segment")
        self.btn_mode_scroll = self._rbtn("滚动", "segment")
        for b in (self.btn_mode_paged, self.btn_mode_scroll):
            b.setCheckable(True)
            mode_row.addWidget(b)
        self.btn_mode_paged.clicked.connect(lambda: self._set_reader_page_mode("paged"))
        self.btn_mode_scroll.clicked.connect(lambda: self._set_reader_page_mode("scroll"))
        lay.addLayout(mode_row)

        foot = QHBoxLayout()
        foot.addStretch(1)
        reset_b = self._rbtn("恢复默认", "small")
        reset_b.clicked.connect(self._reset_prefs)
        foot.addWidget(reset_b)
        lay.addLayout(foot)
        self._sync_appearance_controls()

    @staticmethod
    def _swatch_icon(fill: str, border: str) -> QIcon:
        pix = QPixmap(18, 18)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(QColor(fill))
        p.setPen(QColor(border))
        p.drawRoundedRect(1, 1, 16, 16, 4, 4)
        p.end()
        return QIcon(pix)

    def _sync_appearance_controls(self) -> None:
        if not hasattr(self, "theme_buttons"):
            return
        prefs = self._prefs
        for key, b in self.theme_buttons.items():
            b.setChecked(key == prefs.theme)
        if self.font_combo.currentText() != prefs.font_family:
            self.font_combo.blockSignals(True)
            self.font_combo.setCurrentText(prefs.font_family)
            self.font_combo.blockSignals(False)
        self.lbl_font_size.setText(str(prefs.font_size))
        self.lbl_line_height.setText(f"{prefs.line_height:.1f}")
        self.lbl_margin.setText(f"{prefs.margin} px")
        for slider, value in ((self.line_height_slider, int(round(prefs.line_height * 100))), (self.margin_slider, prefs.margin)):
            slider.blockSignals(True)
            slider.setValue(int(value))
            slider.blockSignals(False)
        paged = prefs.page_mode == "paged"
        self.btn_mode_paged.setChecked(paged)
        self.btn_mode_scroll.setChecked(not paged)

    # ====================================================== appearance actions
    def _save_prefs(self) -> None:
        self._prefs = self._prefs.normalized()
        try:
            save_reader_prefs(self._prefs)
        except OSError:
            pass
        self._font_size = self._prefs.font_size
        self._font_family = self._prefs.font_family

    def _set_theme(self, key: str) -> None:
        if key not in READER_THEMES or key == self._prefs.theme:
            self._sync_appearance_controls()
            return
        self._prefs = replace(self._prefs, theme=key)
        self._save_prefs()
        self._sync_appearance_controls()
        self._apply_reader_theme()
        self._refresh_reading_surface(preserve_position=True)

    def _import_font(self) -> None:
        if not self._is_text:
            return
        path, _selected = QFileDialog.getOpenFileName(
            self, "导入字体", str(Path.home()),
            "字体文件 (*.ttf *.otf *.ttc *.otc)",
        )
        if path:
            self._import_font_file(path)

    def _import_font_file(self, path: str | Path) -> str:
        """复制并注册本地字体，成功后立即切换到该字体（供按钮和测试共用）。"""
        try:
            family = import_custom_font(path)
        except (ValueError, OSError) as exc:
            if self.isVisible():
                QMessageBox.warning(self, "导入字体失败", str(exc))
            return ""
        existing = [self.font_combo.itemText(i) for i in range(self.font_combo.count())]
        self.font_combo.blockSignals(True)
        if family not in existing:
            self.font_combo.addItem(family)
        self.font_combo.setCurrentText(family)
        self.font_combo.blockSignals(False)
        self._on_font_changed(family)
        return family

    def _on_font_changed(self, family: str) -> None:
        family = str(family or "").strip()
        if not family or family == self._prefs.font_family:
            return
        self._prefs = replace(self._prefs, font_family=family)
        self._save_prefs()
        self._refresh_reading_surface(preserve_position=True)

    def _change_font_size(self, delta: int) -> None:
        if not self._is_text:
            return
        new_size = max(FONT_SIZE_MIN, min(FONT_SIZE_MAX, int(self._prefs.font_size) + int(delta)))
        self._font_size = new_size
        if new_size == self._prefs.font_size:
            return
        self._prefs = replace(self._prefs, font_size=new_size)
        self._save_prefs()
        self._sync_appearance_controls()
        self._refresh_reading_surface(preserve_position=True)

    def _on_line_height_changed(self, value: int) -> None:
        lh = round(max(LINE_HEIGHT_MIN, min(LINE_HEIGHT_MAX, value / 100.0)), 2)
        self.lbl_line_height.setText(f"{lh:.1f}")
        if abs(lh - self._prefs.line_height) < 0.005:
            return
        self._prefs = replace(self._prefs, line_height=lh)
        self._save_prefs()
        self._refresh_reading_surface(preserve_position=True)

    def _on_margin_changed(self, value: int) -> None:
        margin = max(MARGIN_MIN, min(MARGIN_MAX, int(value)))
        self.lbl_margin.setText(f"{margin} px")
        if margin == self._prefs.margin:
            return
        self._prefs = replace(self._prefs, margin=margin)
        self._save_prefs()
        self._refresh_reading_surface(preserve_position=True)

    def _set_reader_page_mode(self, mode: str) -> None:
        if mode not in ("paged", "scroll"):
            mode = "paged"
        if mode == self._prefs.page_mode:
            self._sync_appearance_controls()
            return
        self._prefs = replace(self._prefs, page_mode=mode)
        self._save_prefs()
        self._sync_appearance_controls()
        self._apply_reader_theme()
        self._sync_paged_padding()
        self._update_turn_callbacks()
        self._update_page_nav_state()
        self._update_progress_ui()
        self._update_bookmark_button()

    def _reset_prefs(self) -> None:
        self._prefs = ReaderPrefs()
        self._save_prefs()
        self._sync_appearance_controls()
        self._apply_reader_theme()
        self._refresh_reading_surface(preserve_position=True)

    def _apply_reader_theme(self) -> None:
        if not self._is_text:
            return
        self.setStyleSheet(reader_qss(self._prefs.theme))
        self.reader_root.setStyleSheet("")
        self._refresh_reader_icons()
        if hasattr(self, "appearance_panel"):
            self.appearance_panel.raise_()
        self._position_appearance_panel()

    def _position_appearance_panel(self) -> None:
        if not hasattr(self, "appearance_panel") or not hasattr(self, "bottom_bar"):
            return
        panel = self.appearance_panel
        panel.adjustSize()
        rw = max(1, self.reader_root.width())
        x = max(12, rw - panel.width() - 22)
        bottom_top = self.bottom_bar.y() if self.bottom_bar.isVisible() else self.reader_root.height()
        y = max(8, min(self.reader_root.height() - panel.height() - 8, bottom_top - panel.height() - 12))
        panel.move(x, y)

    def _toggle_appearance(self) -> None:
        panel = self.appearance_panel
        if panel.isVisible():
            panel.hide()
            return
        self._close_drawer()
        self._position_appearance_panel()
        panel.show()
        panel.raise_()

    def _refresh_reading_surface(self, *, preserve_position: bool = False) -> None:
        """应用字体/主题/行距/边距到当前文本页，尽量保持当前位置。"""
        if not self._is_text:
            return
        loc = self._current_locator() if preserve_position else None
        self._apply_reader_theme()
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            self._apply_text_prefs(loc)
        elif self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
            frac = self._epub_scroll_fraction() if loc is None else float(loc.get("frac", 0.0) or 0.0)
            self._show_epub_chapter(self._chapter_index, scroll_fraction=frac, preserve_extra=True)
        self._apply_extra_selections()
        self._update_page_nav_state()
        self._update_progress_ui()
        self._update_bookmark_button()
        if hasattr(self, "appearance_panel") and self.appearance_panel.isVisible():
            self._position_appearance_panel()

    def _apply_text_prefs(self, loc: dict | None = None) -> None:
        if self._text_book is None:
            return
        pane = self.text_view
        theme = READER_THEMES.get(self._prefs.theme, READER_THEMES["day"])
        font = QFont(self._prefs.font_family)
        font.setPointSize(int(self._prefs.font_size))
        pane.setFont(font)
        pane.document().setDefaultFont(font)
        pane.document().setDocumentMargin(float(self._prefs.margin))
        pane.setStyleSheet(
            "QTextBrowser#readerPane { background: transparent; border: none; "
            f"color: {theme['ink']}; selection-background-color: {theme['selection']}; "
            f"selection-color: {theme['selection_fg']}; "
            f"font-size: {int(self._prefs.font_size)}pt; }}"
        )
        pane.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if self._prefs.page_mode == "paged"
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        # 纯文字行距：按块格式统一设置（不改字符/行数）
        doc = pane.document()
        cur = QTextCursor(doc)
        cur.beginEditBlock()
        cur.select(QTextCursor.SelectionType.Document)
        bf = QTextBlockFormat()
        bf.setLineHeight(
            float(int(round(self._prefs.line_height * 100))),
            QTextBlockFormat.LineHeightTypes.ProportionalHeight.value,
        )
        cur.mergeBlockFormat(bf)
        cur.endEditBlock()
        self._sync_paged_padding()
        if loc is not None:
            line = int(loc.get("line", 0) or 0)
            QTimer.singleShot(0, lambda ln=line: self._jump_to_line(ln))
        self._update_turn_callbacks()

    def _update_turn_callbacks(self) -> None:
        if not self._is_text:
            return
        paged = self._prefs.page_mode == "paged"
        policy = Qt.ScrollBarPolicy.ScrollBarAlwaysOff if paged else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        for pane in (self.text_view, self.epub_view):
            pane.turn_callback = self._turn_from_click if (paged and self._prefs.click_to_turn) else None
            pane.wheel_turn_callback = self._turn_from_wheel if paged else None
            pane.setVerticalScrollBarPolicy(policy)

    # ================================================================ TEXT data
    def _load_annotations(self) -> None:
        if self.asset_id is None:
            self._annotations = []
            return
        try:
            self._annotations = self.catalog.list_annotations(self.item_id, self.asset_id)
        except Exception:
            self._annotations = []

    def _current_locator(self) -> dict:
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            pane = self.text_view
            bar = pane.verticalScrollBar()
            line = self._current_text_line()
            total = max(1, pane.document().blockCount())
            frac = self._reading_progress_fraction()
            pct = frac * 100.0
            snippet = ""
            block = pane.document().findBlockByNumber(line)
            if block.isValid():
                snippet = block.text()
            return {
                "chapter": self._chapter_index, "line": line,
                "frac": frac,
                "percent": pct, "quote": _compact_text(snippet, 80),
            }
        if self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
            pane = self.epub_view
            count = max(1, len(self._epub_book.chapters))
            frac = self._epub_scroll_fraction()
            overall = ((self._chapter_index + frac) / count) * 100.0
            line = self._current_epub_block()
            block = pane.document().findBlockByNumber(line)
            snippet = _compact_text(block.text(), 80) if block.isValid() else ""
            return {
                "chapter": self._chapter_index, "line": line, "frac": frac,
                "percent": overall, "quote": snippet,
            }
        return {}

    def _current_epub_block(self) -> int:
        if self._epub_book is None:
            return 0
        pane = self.epub_view
        margin = int(pane.document().documentMargin())
        cur = pane.cursorForPosition(QPoint(margin + 8, self._top_sample_y(pane)))
        return max(0, cur.blockNumber())

    def _doc_chapter_key(self) -> int:
        return 0 if self.mode == readers_core.MODE_TEXT else int(self._chapter_index)

    def _push_history(self) -> None:
        if self._loading or not self._is_text:
            return
        loc = self._current_locator()
        if not loc:
            return
        if self._history:
            last = self._history[-1]
            if last.get("chapter") == loc.get("chapter") and abs(last.get("line", 0) - loc.get("line", 0)) <= 1 and abs(last.get("frac", 0.0) - loc.get("frac", 0.0)) < 0.02:
                return
        self._history.append(loc)
        if len(self._history) > 80:
            self._history = self._history[-80:]
        self._update_history_buttons()

    def _update_history_buttons(self) -> None:
        if hasattr(self, "btn_history_back"):
            self.btn_history_back.setEnabled(bool(self._history))

    def _go_back(self) -> None:
        if not self._history or not self._is_text:
            return
        loc = self._history.pop()
        self._update_history_buttons()
        self._restore_locator(loc)

    def _restore_locator(self, loc: dict) -> None:
        if not loc or not self._is_text:
            return
        suppress = self._suppress_scroll
        self._suppress_scroll = True
        try:
            if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
                line = max(0, min(self._text_book.text.count("\n"), int(loc.get("line", 0) or 0)))
                self._jump_to_line(line)
                ch = self._text_book.chapter_index_for_line(line)
                self._set_chapter_index(ch)
            elif self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
                ch = max(0, min(len(self._epub_book.chapters) - 1, int(loc.get("chapter", 0) or 0)))
                frac = max(0.0, min(1.0, float(loc.get("frac", 0.0) or 0.0)))
                self._show_epub_chapter(ch, scroll_fraction=frac, preserve_extra=True)
        finally:
            self._suppress_scroll = suppress
        self._update_progress_ui()
        self._update_nav_buttons()
        self._update_bookmark_button()
        self._schedule_progress()

    def _update_nav_buttons(self) -> None:
        if not hasattr(self, "btn_prev_page"):
            return
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            self.btn_prev_page.setEnabled(self._can_turn(-1))
            self.btn_next_page.setEnabled(self._can_turn(1))
        elif self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
            self.btn_prev_page.setEnabled(self._can_turn(-1))
            self.btn_next_page.setEnabled(self._can_turn(1))

    def _set_chapter_index(self, index: int) -> None:
        if self._text_book is not None and self.mode == readers_core.MODE_TEXT:
            index = max(0, min(len(self._text_book.chapters) - 1, int(index)))
        elif self._epub_book is not None and self.mode == readers_core.MODE_EPUB:
            index = max(0, min(len(self._epub_book.chapters) - 1, int(index)))
        self._chapter_index = int(index)
        if hasattr(self, "chapter_combo"):
            self.chapter_combo.blockSignals(True)
            if 0 <= index < self.chapter_combo.count():
                self.chapter_combo.setCurrentIndex(index)
            self.chapter_combo.blockSignals(False)
        if hasattr(self, "drawer"):
            self._sync_toc_selection()
        self._update_top_subtitle()

    def _update_top_subtitle(self) -> None:
        if not self._is_text or not hasattr(self, "subtitle"):
            return
        author = ""
        if self._epub_book is not None and self._epub_book.creator:
            author = self._epub_book.creator
        if not author:
            author = str(self.item.get("creator") or "")
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            title = self._text_book.chapters[self._chapter_index][0] if 0 <= self._chapter_index < len(self._text_book.chapters) else ""
            parts = [p for p in (author, title or "TXT") if p]
        elif self._epub_book is not None:
            title = self._epub_book.chapters[self._chapter_index].title if 0 <= self._chapter_index < len(self._epub_book.chapters) else ""
            parts = [p for p in (author, title) if p]
        else:
            parts = [p for p in (author,) if p]
        self.subtitle.setText(" · ".join(parts))
        full = str(self.item.get("title") or (self._epub_book.title if self._epub_book else "") or "未命名")
        fm = self.heading.fontMetrics()
        max_w = max(180, self.reader_root.width() - 420)
        self.heading.setText(fm.elidedText(full, Qt.TextElideMode.ElideRight, max_w))
        self.heading.setToolTip(full)

    def _on_chapter_combo_changed(self, index: int) -> None:
        if self._loading or index < 0:
            return
        self._go_to_chapter(index)

    def _go_to_chapter(self, index: int, *, frac: float = 0.0) -> None:
        if not self._is_text:
            return
        self._push_history()
        self._set_chapter_index(index)
        suppress = self._suppress_scroll
        self._suppress_scroll = True
        try:
            if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
                line = self._text_book.chapters[self._chapter_index][1]
                self._jump_to_line(line)
            elif self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
                self._show_epub_chapter(self._chapter_index, scroll_fraction=frac, preserve_extra=True)
        finally:
            self._suppress_scroll = suppress
        self._update_progress_ui()
        self._update_nav_buttons()
        self._update_bookmark_button()
        self._schedule_progress()

    def _step_chapter(self, delta: int) -> None:
        if not self._is_text:
            self._step_page(delta)
            return
        book = self._text_book if self.mode == readers_core.MODE_TEXT else self._epub_book
        if not book:
            return
        target = max(0, min(len(book.chapters) - 1, self._chapter_index + int(delta)))
        if target != self._chapter_index:
            self._go_to_chapter(target)

    def _jump_to_line(self, line: int, *, by_user: bool = False) -> None:
        if self._text_book is None:
            return
        pane = self.text_view
        doc = pane.document()
        line = max(0, min(doc.blockCount() - 1, int(line)))
        block = doc.findBlockByNumber(line)
        if not block.isValid():
            return
        cur = QTextCursor(block)
        pane.setTextCursor(cur)
        bar = pane.verticalScrollBar()
        rect = pane.cursorRect(cur)
        target = max(0, bar.value() + rect.top() - 4)
        self._scroll_to_doc_y(pane, target)
        if by_user:
            self._schedule_progress()

    def _scroll_to_doc_y(self, pane, doc_y: float) -> None:
        """分页模式把定位对齐到包含目标行的整页页首；滚动模式保持像素定位。"""
        bar = pane.verticalScrollBar()
        target = max(0, min(bar.maximum(), int(round(float(doc_y)))))
        if self._prefs.page_mode == "paged":
            starts = self._paged_page_starts(pane)
            if starts:
                idx = bisect.bisect_right(starts, float(target) + 1.0) - 1
                idx = max(0, min(len(starts) - 1, idx))
                target = max(0, min(bar.maximum(), int(round(starts[idx]))))
        bar.setValue(target)

    def _show_epub_chapter(
        self, index: int, *, by_user: bool = False, scroll_fraction: float | None = None,
        preserve_extra: bool = True,
    ) -> None:
        book = self._epub_book
        if not book:
            return
        index = max(0, min(len(book.chapters) - 1, int(index)))
        self._chapter_index = index
        if hasattr(self, "chapter_combo"):
            self.chapter_combo.blockSignals(True)
            if index < self.chapter_combo.count():
                self.chapter_combo.setCurrentIndex(index)
            self.chapter_combo.blockSignals(False)
        chapter = book.chapters[index]
        css = reader_html_css(self._prefs.theme, self._prefs)
        html = (
            '<!DOCTYPE html><html><head><meta charset="utf-8">'
            f"<style>{css}</style></head><body>{chapter.html}</body></html>"
        )
        pane = self.epub_view
        theme = READER_THEMES.get(self._prefs.theme, READER_THEMES["day"])
        pane.setStyleSheet(
            "QTextBrowser#readerPane { background: transparent; border: none; "
            f"color: {theme['ink']}; selection-background-color: {theme['selection']}; "
            f"selection-color: {theme['selection_fg']}; "
            f"font-size: {int(self._prefs.font_size)}pt; }}"
        )
        pane.document().setDocumentMargin(float(self._prefs.margin))
        pane.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if self._prefs.page_mode == "paged"
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        suppress = self._suppress_scroll
        self._suppress_scroll = True
        try:
            pane.setHtml(html)
        finally:
            self._suppress_scroll = suppress
        self._sync_paged_padding()
        frac = 0.0 if scroll_fraction is None else max(0.0, min(1.0, float(scroll_fraction)))
        if frac > 0:
            QTimer.singleShot(0, lambda f=frac: self._set_epub_scroll_fraction(f))
        else:
            pane.verticalScrollBar().setValue(0)
        self._apply_extra_selections()
        self._set_chapter_index(index)
        if by_user:
            self._schedule_progress()

    def _set_epub_scroll_fraction(self, frac: float) -> None:
        bar = self.epub_view.verticalScrollBar()
        frac = max(0.0, min(1.0, float(frac)))
        if self._prefs.page_mode == "paged":
            starts = self._paged_page_starts(self.epub_view)
            if not starts:
                return
            if frac <= 0.0:
                bar.setValue(0)
                return
            if frac >= 1.0:
                bar.setValue(int(round(starts[-1])))
                return
            idx = int(round((len(starts) - 1) * frac))
            bar.setValue(int(round(starts[max(0, min(len(starts) - 1, idx))])))
        else:
            bar.setValue(int(bar.maximum() * frac))

    def _epub_scroll_fraction(self) -> float:
        if self._prefs.page_mode == "paged":
            return self._reading_progress_fraction()
        bar = self.epub_view.verticalScrollBar()
        if bar.maximum() <= 0:
            return 0.0
        return max(0.0, min(1.0, bar.value() / bar.maximum()))

    def _reading_progress_fraction(self) -> float:
        if self._prefs.page_mode == "paged":
            _page, pages = self._page_info()
            if pages <= 1:
                return 0.0
            return max(0.0, min(1.0, (_page - 1) / float(pages - 1)))
        bar = self._active_bar()
        if bar is None or bar.maximum() <= 0:
            return 0.0
        return max(0.0, min(1.0, bar.value() / bar.maximum()))

    # ============================================================== navigation
    def _active_pane(self) -> ReaderTextPane | None:
        if not self._is_text:
            return None
        return self.text_view if self.mode == readers_core.MODE_TEXT else self.epub_view

    def _active_bar(self):
        pane = self._active_pane()
        return pane.verticalScrollBar() if pane is not None else None

    def _page_step_px(self) -> int:
        pane = self._active_pane()
        if pane is None:
            return 1
        return max(80, pane.viewport().height() - 18)

    def _sync_paged_padding(self) -> None:
        """分页模式给文档底部补一段虚拟留白，让最后一页也能对齐页首而不裁行；滚动模式还原。"""
        if not self._is_text:
            return
        paged = self._prefs.page_mode == "paged"
        for pane in (self.text_view, self.epub_view):
            doc = pane.document()
            margin = float(doc.documentMargin())
            desired = float(max(int(pane.viewport().height()), int(round(margin)))) if paged else margin
            fmt = doc.rootFrame().frameFormat()
            if abs(fmt.bottomMargin() - desired) <= 0.5:
                continue
            old_suppress = self._suppress_scroll
            self._suppress_scroll = True
            try:
                fmt.setBottomMargin(desired)
                doc.rootFrame().setFrameFormat(fmt)
            finally:
                self._suppress_scroll = old_suppress

    @staticmethod
    def _doc_blocks(doc) -> list[list[tuple[float, float]]]:
        """按段落块返回每个可见文本行的 (top, bottom)（文档坐标）。"""
        _ = doc.size()
        blocks: list[list[tuple[float, float]]] = []
        block = doc.begin()
        while block.isValid():
            layout = block.layout()
            if layout is not None and layout.lineCount() > 0:
                pos = layout.position()
                lines: list[tuple[float, float]] = []
                for i in range(layout.lineCount()):
                    line = layout.lineAt(i)
                    top = float(pos.y() + line.y())
                    lines.append((top, top + max(1.0, float(line.height()))))
                if lines:
                    blocks.append(lines)
            block = block.next()
        return blocks

    @staticmethod
    def _doc_line_rects(doc) -> list[tuple[float, float]]:
        return [rect for block in ReaderDialog._doc_blocks(doc) for rect in block]

    @staticmethod
    def _block_page_model(blocks: list[list[tuple[float, float]]], viewport_h: int, margin: float,
                          forced_tops: list[float] | None = None) -> tuple[list[float], list[float]]:
        """按整段（块）分页，返回每页起始滚动值与最后完整行底部。

        普通段落必须整段留在同页；只有单段本身高于整页内容区时才按行拆分。
        这样句子/段落不会在页边被截成两半；TXT 章节起始块作为硬分页点。
        """
        if not blocks:
            return [0.0], [0.0]
        vh = max(120, int(viewport_h))
        pad = int(round(max(0.0, float(margin))))
        pad = max(0, min(pad, max(0, (vh - 80) // 2)))
        limit = float(vh - pad)
        forced = {round(float(f), 2) for f in (forced_tops or [])}
        records: list[tuple[float, float, int, int]] = []
        for bi, lines in enumerate(blocks):
            for li, (top, bottom) in enumerate(lines):
                records.append((top, bottom, bi, li))
        n = len(records)
        starts: list[float] = [0.0]
        ends: list[float] = [0.0]
        idx = 0
        while idx < n and len(starts) < 20000:
            page_top = starts[-1]
            content_top = page_top + pad
            bottom_limit = page_top + limit
            i = idx
            end: int | None = None
            while i < n:
                top, _bottom, bi, li = records[i]
                if li == 0 and i > idx and round(top, 2) in forced:
                    end = i
                    break
                j = i
                while j < n and records[j][2] == bi:
                    j += 1
                if li > 0:
                    # 上一页已经拆开的超高段落：本次尽量多放它的剩余行，放完再尝试后续块
                    k = i
                    while k < j and records[k][1] <= bottom_limit + 0.5:
                        k += 1
                    if k == i:
                        k = i + 1
                    if k < j:
                        end = k
                        break
                    i = j
                    continue
                block_last_bottom = records[j - 1][1]
                if block_last_bottom <= bottom_limit + 0.5 and top >= content_top - 0.5:
                    # 整段可以完整放下
                    i = j
                    continue
                if i == idx:
                    # 段落本身超过一页（或首行超高）：按整行尽量放，剩余到下一页
                    k = i
                    while k < j and records[k][1] <= bottom_limit + 0.5:
                        k += 1
                    if k == i:
                        k = i + 1
                    end = k
                    break
                # 非首页块：整段放不下就整段推到下一页，不在段落中间断开
                end = i
                break
            if end is None:
                end = n
            if end <= idx:
                end = min(n, idx + 1)
            ends[-1] = records[end - 1][1] if end > idx else content_top
            if end >= n:
                break
            next_top = records[end][0] - float(pad)
            if next_top <= page_top + 0.5:
                next_top = records[end][0]
                if next_top <= page_top + 0.5:
                    next_top = page_top + max(1.0, limit)
            starts.append(float(next_top))
            ends.append(float(ends[-1]))
            idx = end
        return starts, ends

    def _paged_page_model(self, pane) -> tuple[list[float], list[float]]:
        doc = pane.document()
        vh = max(1, int(pane.viewport().height()))
        margin = float(doc.documentMargin())
        doc_key = 0 if self.mode == readers_core.MODE_TEXT else int(self._chapter_index)
        key = (
            self.mode, doc_key, int(pane.viewport().width()), vh, round(margin, 1),
            doc.characterCount(), round(float(doc.size().height()), 1),
            self._prefs.font_family, int(self._prefs.font_size),
            round(float(self._prefs.line_height), 3), self._prefs.theme,
        )
        cache = self._paged_starts_cache
        if cache is not None and cache[0] == key:
            return cache[1], cache[2]
        forced_tops: list[float] = []
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            # TXT 的一章从新页开始（章标题行顶作为硬分页点）
            for _title, line_no in self._text_book.chapters:
                block = doc.findBlockByNumber(int(line_no))
                if not block.isValid():
                    continue
                bl = block.layout()
                if bl is not None and bl.lineCount() > 0:
                    forced_tops.append(float(bl.position().y() + bl.lineAt(0).y()))
        starts, ends = self._block_page_model(self._doc_blocks(doc), vh, margin, forced_tops)
        self._paged_starts_cache = (key, starts, ends)
        return starts, ends

    def _paged_page_starts(self, pane) -> list[float]:
        return self._paged_page_model(pane)[0]

    def _apply_page_mask(self, pane, start: float, end_doc_y: float) -> None:
        if self._prefs.page_mode != "paged":
            pane.clear_page_mask()
            return
        vh = max(1, int(pane.viewport().height()))
        margin = float(pane.document().documentMargin())
        pad = max(0, min(int(round(margin)), max(0, (vh - 80) // 2)))
        clip = int(math.floor(end_doc_y - start)) + 1
        clip = max(pad, min(vh, clip))
        color = QColor(READER_THEMES.get(self._prefs.theme, READER_THEMES["day"])["bg"])
        pane.set_page_mask(pad, clip, color)

    def _page_info(self) -> tuple[int, int]:
        bar = self._active_bar()
        if bar is None:
            return 1, 1
        pane = self._active_pane()
        if pane is None:
            return 1, 1
        if self._prefs.page_mode == "paged":
            starts, ends = self._paged_page_model(pane)
            idx = bisect.bisect_right(starts, float(bar.value()) + 1.0) - 1
            idx = max(0, min(len(starts) - 1, idx))
            self._apply_page_mask(pane, float(starts[idx]), float(ends[idx]))
            return idx + 1, max(1, len(starts))
        pane.clear_page_mask()
        step = self._page_step_px()
        maximum = max(0, bar.maximum())
        if maximum <= 0:
            return 1, 1
        step = max(1, step)
        pages = max(2, int(math.ceil(maximum / step)) + 1)
        page = min(pages, max(1, bar.value() // step + 1))
        if bar.value() >= maximum:
            page = pages
        return page, pages

    def _can_turn(self, delta: int) -> bool:
        if not self._is_text:
            return False
        if self._prefs.page_mode == "scroll":
            bar = self._active_bar()
            if bar is None:
                return False
            if delta > 0 and bar.value() < bar.maximum():
                return True
            if delta < 0 and bar.value() > 0:
                return True
            return self._can_cross_chapter(delta)
        page, pages = self._page_info()
        if delta > 0 and page < pages:
            return True
        if delta < 0 and page > 1:
            return True
        return self._can_cross_chapter(delta)

    def _can_cross_chapter(self, delta: int) -> bool:
        """文字 EPUB 的章末/章首翻页可跨到相邻章节；TXT 本身是一篇连续文档。"""
        if delta == 0 or self.mode != readers_core.MODE_EPUB or self._epub_book is None:
            return False
        target = self._chapter_index + (1 if delta > 0 else -1)
        return 0 <= target < len(self._epub_book.chapters)

    def _turn_across_chapter(self, delta: int) -> bool:
        if not self._can_cross_chapter(delta):
            return False
        target = self._chapter_index + (1 if delta > 0 else -1)
        # 向后翻进入下一章开头；向前翻回到上一章末尾
        self._go_to_chapter(target, frac=0.0 if delta > 0 else 1.0)
        return True

    def _turn_page(self, delta: int) -> None:
        if not self._is_text:
            return
        bar = self._active_bar()
        if bar is None:
            return
        if self._prefs.page_mode == "paged":
            pane = self._active_pane()
            if pane is None:
                return
            starts = self._paged_page_starts(pane)
            page, pages = self._page_info()
            target_page = page + int(delta)
            if 1 <= target_page <= pages:
                new_val = int(round(starts[target_page - 1]))
                if new_val != bar.value():
                    self._animate_scroll(bar, new_val)
                    return
            if delta != 0:
                self._turn_across_chapter(delta)
                return
        else:
            step = self._page_step_px()
            new_val = max(0, min(bar.maximum(), bar.value() + int(delta) * step))
            if new_val == bar.value():
                self._turn_across_chapter(delta)
                return
            self._animate_scroll(bar, new_val)

    def _animate_scroll(self, bar, target: int) -> None:
        # 第一梯队的“舒适翻页”：平滑滚动一页；在真实绘制中即时且不整页重排
        bar.setValue(int(target))

    def _turn_from_click(self, direction: int) -> None:
        if self._prefs.page_mode == "paged":
            self._turn_page(direction)

    def _turn_from_wheel(self, direction: int) -> None:
        if self._prefs.page_mode == "paged":
            self._turn_page(direction)

    def _update_toc_current(self) -> None:
        if hasattr(self, "toc_list"):
            self._sync_toc_selection()

    def _on_toc_clicked(self, item: QListWidgetItem) -> None:
        idx = item.data(Qt.ItemDataRole.UserRole)
        if idx is None:
            return
        self._go_to_chapter(int(idx))

    def _sync_toc_selection(self) -> None:
        if not hasattr(self, "toc_list"):
            return
        self.toc_list.blockSignals(True)
        try:
            self.toc_list.setCurrentRow(-1)
            for i in range(self.toc_list.count()):
                if self.toc_list.item(i).data(Qt.ItemDataRole.UserRole) == self._chapter_index:
                    self.toc_list.setCurrentRow(i)
                    break
        finally:
            self.toc_list.blockSignals(False)

    def _on_epub_link(self, url: QUrl) -> None:
        if self.mode != readers_core.MODE_EPUB or self._epub_book is None:
            return
        href = url.toString() or ""
        if not href:
            return
        if href.startswith("#"):
            loc = self._current_locator()
            self.epub_view.scrollToAnchor(href[1:])
            if loc:
                self._history.append(loc)
                self._update_history_buttons()
                self._schedule_progress()
            return
        parsed = QUrl(href)
        scheme = parsed.scheme().lower()
        if scheme in ("http", "https", "mailto"):
            QDesktopServices.openUrl(parsed)
            return
        if scheme not in ("", "file"):
            return
        path = parsed.path()
        fragment = parsed.fragment()
        if not path:
            return
        target_path = path.lstrip("/")
        # href 可能相对 chapter.href，仅按尾匹配 / 文件名匹配
        target = None
        for i, ch in enumerate(self._epub_book.chapters):
            ch_href = ch.href.split("#")[0].lstrip("/")
            if ch_href == target_path or ch_href.endswith("/" + target_path) or target_path.endswith("/" + ch_href) or Path(ch_href).name == Path(target_path).name:
                target = i
                break
        if target is None:
            return
        self._push_history()
        suppress = self._suppress_scroll
        self._suppress_scroll = True
        try:
            self._show_epub_chapter(target, scroll_fraction=0.0, preserve_extra=True)
        finally:
            self._suppress_scroll = suppress
        if fragment:
            QTimer.singleShot(0, lambda f=fragment: self.epub_view.scrollToAnchor(f))
        self._update_progress_ui()
        self._update_nav_buttons()
        self._update_bookmark_button()
        self._schedule_progress()

    # ============================================================ text rendering
    def _on_text_scroll(self, _value: int = 0) -> None:
        if self._loading or self._suppress_scroll or not self._is_text:
            return
        if self.mode == readers_core.MODE_TEXT:
            self._sync_text_chapter()
        self._update_progress_ui()
        self._update_nav_buttons()
        self._update_bookmark_button()
        self._schedule_progress()

    def _on_text_range_changed(self, _minimum: int = 0, _maximum: int = 0) -> None:
        """字体/窗口/抽屉宽度/章节切换导致滚动范围变化后，刷新总页数与翻页按钮。"""
        if self._loading or self._suppress_scroll or not self._is_text:
            return
        self._sync_paged_padding()
        self._update_progress_ui()
        self._update_nav_buttons()

    def _sync_text_chapter(self) -> None:
        if not self._text_book:
            return
        line = self._current_text_line()
        idx = self._text_book.chapter_index_for_line(line)
        if idx != self._chapter_index:
            self._set_chapter_index(idx)

    def _current_text_line(self) -> int:
        if not hasattr(self, "text_view"):
            return 0
        pane = self.text_view
        margin = int(pane.document().documentMargin())
        cur = pane.cursorForPosition(QPoint(margin + 8, self._top_sample_y(pane)))
        return max(0, cur.blockNumber())

    def _top_sample_y(self, pane) -> int:
        margin = float(pane.document().documentMargin())
        if self._prefs.page_mode == "paged":
            vh = max(1, int(pane.viewport().height()))
            pad = max(0, min(int(round(margin)), max(0, (vh - 80) // 2)))
            return pad + 4
        return max(4, int(margin * 0.25))

    def _after_text_shown(self) -> None:
        if self._closing or not self._is_text:
            return
        self._update_top_subtitle()
        self._update_turn_callbacks()
        self._sync_paged_padding()
        self._update_progress_ui()
        self._update_nav_buttons()
        self._update_bookmark_button()
        self._position_appearance_panel()

    # ================================================================ drawer
    def _open_drawer_tab(self, tab: int) -> None:
        if not hasattr(self, "drawer"):
            return
        if self.drawer.isVisible() and self._drawer_tab == tab:
            self._close_drawer()
            return
        if hasattr(self, "appearance_panel") and self.appearance_panel.isVisible():
            self.appearance_panel.hide()
        self.drawer.show()
        self._set_drawer_tab(tab)
        self._refresh_drawer_panels()
        self._position_appearance_panel()
        if not self._is_text and self.mode == readers_core.MODE_PDF:
            self._resize_timer.start()

    def _set_drawer_tab(self, tab: int) -> None:
        tab = max(0, min(3, int(tab)))
        self._drawer_tab = tab
        self.drawer_stack.setCurrentIndex(tab)
        for i, b in enumerate(self.drawer_tabs):
            b.setChecked(i == tab)
        if tab == 1:
            self._refresh_bookmarks_list()
        elif tab == 2:
            self._refresh_annotations_list()
        elif tab == 3:
            self.search_edit.setFocus()
            if self._search_query:
                self._populate_search_results()
        elif tab == 0:
            self._sync_toc_selection()

    def _close_drawer(self) -> None:
        if hasattr(self, "drawer"):
            self.drawer.hide()
        if hasattr(self, "toc_list"):
            for b in getattr(self, "drawer_tabs", []):
                b.setChecked(False)
        if not self._is_text and self.mode == readers_core.MODE_PDF:
            self._resize_timer.start()

    def _refresh_drawer_panels(self) -> None:
        if not hasattr(self, "toc_list"):
            return
        if self._is_text:
            self._populate_toc()
        self._refresh_bookmarks_list()
        self._refresh_annotations_list()
        if self._is_text and self.search_edit.text().strip():
            self._run_search()
        self._apply_extra_selections()

    def _populate_toc(self) -> None:
        if not hasattr(self, "toc_list"):
            return
        self.toc_list.clear()
        chapters = self._text_book.chapters if self.mode == readers_core.MODE_TEXT and self._text_book else (
            self._epub_book.chapters if self._epub_book else []
        )
        if not chapters:
            it = QListWidgetItem("暂无目录")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.toc_list.addItem(it)
            return
        for i, ch in enumerate(chapters):
            title = ch[0] if isinstance(ch, tuple) else ch.title
            it = QListWidgetItem(str(title))
            it.setData(Qt.ItemDataRole.UserRole, i)
            self.toc_list.addItem(it)
        self._sync_toc_selection()

    def _bookmark_items(self) -> list[dict]:
        return [a for a in self._annotations if a.get("kind") == "bookmark"]

    def _highlight_items(self) -> list[dict]:
        return [a for a in self._annotations if a.get("kind") in ("highlight", "note")]

    def _refresh_bookmarks_list(self) -> None:
        if not hasattr(self, "bookmark_list"):
            return
        self.bookmark_list.clear()
        items = self._bookmark_items()
        if not items:
            it = QListWidgetItem("暂无书签")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.bookmark_list.addItem(it)
            return
        for a in items:
            p = a.get("payload") or {}
            pct = int(float(p.get("percent", 0) or 0))
            page = p.get("page")
            if page is not None and not self._is_text:
                page_label = str(p.get("page_label") or f"第 {int(page) + 1} 页")
                custom = str(p.get("label") or "").strip()
                label = custom or page_label
                text = f"{_compact_text(label, 22)}  ·  {pct}%"
                if custom and custom != page_label:
                    text += f"\n{page_label}"
                tooltip = f"{label}\n{page_label} · {pct}%"
            else:
                label = str(p.get("label") or p.get("quote") or "书签")
                chapter = str(p.get("chapter_title") or "")
                text = f"{_compact_text(label, 22)}  ·  {pct}%"
                if chapter:
                    text += f"\n{_compact_text(chapter, 24)}"
                tooltip = f"{label}\n{chapter} · {pct}%"
            it = QListWidgetItem(text)
            it.setData(Qt.ItemDataRole.UserRole, int(a["id"]))
            it.setToolTip(tooltip)
            self.bookmark_list.addItem(it)

    def _refresh_annotations_list(self) -> None:
        if not hasattr(self, "annotation_list"):
            return
        self.annotation_list.clear()
        items = self._highlight_items()
        if not items:
            it = QListWidgetItem("暂无标注")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.annotation_list.addItem(it)
            return
        for a in items:
            p = a.get("payload") or {}
            note = _compact_text(str(p.get("note") or ""), 24)
            color = str(p.get("color") or "yellow")
            page = p.get("page")
            if page is not None and not self._is_text:
                page_label = str(p.get("page_label") or f"第 {int(page) + 1} 页")
                is_note = bool(str(p.get("note") or "").strip()) or a.get("kind") == "note"
                if is_note:
                    text = f"{page_label}\n批注：{note}" if note else page_label
                else:
                    text = f"{page_label}\n页面标记"
                tooltip = f"{page_label}\n{_norm_quote(str(p.get('note') or ''))}"
            else:
                quote = _compact_text(str(p.get("quote") or ""), 22)
                chapter = str(p.get("chapter_title") or "")
                prefix = "批注" if (a.get("kind") == "note" or str(p.get("note") or "").strip()) else "高亮"
                text = f"“{quote}”"
                if note:
                    text += f"\n{prefix}：{note}"
                elif chapter:
                    text += f"\n{chapter}"
                tooltip = f"{chapter}\n{_norm_quote(str(p.get('quote') or ''))}\n{_norm_quote(str(p.get('note') or ''))}"
            it = QListWidgetItem(text)
            it.setData(Qt.ItemDataRole.UserRole, int(a["id"]))
            if color in HIGHLIGHT_COLORS:
                it.setIcon(self._swatch_icon(HIGHLIGHT_COLORS[color][1], HIGHLIGHT_COLORS[color][1]))
            it.setToolTip(tooltip)
            self.annotation_list.addItem(it)

    def _export_annotations(self) -> None:
        rows = [a for a in self._annotations if str(a.get("kind") or "") in ("highlight", "note", "bookmark")]
        if not rows:
            QMessageBox.information(self, "导出标注", "本书还没有书签、高亮或批注可导出。")
            return
        title = str(self.item.get("title") or "未命名")
        docs = Path.home() / "Documents"
        folder = docs if docs.is_dir() else Path.home()
        path, selected = QFileDialog.getSaveFileName(
            self, "导出标注", str(folder / default_export_filename(title)),
            "Markdown (*.md);;JSON (*.json)",
        )
        if not path:
            return
        if not Path(path).suffix:
            path += ".json" if "JSON" in (selected or "") else ".md"
        try:
            saved = self._export_annotations_to_path(path)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出 {len(rows)} 条标注：\n{saved}")

    def _export_annotations_to_path(self, path: str | Path) -> Path:
        title = str(self.item.get("title") or "未命名")
        creator = str(self.item.get("creator") or self.item.get("author") or "")
        return write_annotations_export(path, title, creator, self._annotations)

    def _find_annotation(self, annotation_id: int) -> dict | None:
        for a in self._annotations:
            if int(a.get("id", -1)) == int(annotation_id):
                return a
        return None

    def _chapter_title(self, idx: int) -> str:
        if self.mode == readers_core.MODE_TEXT and self._text_book and 0 <= idx < len(self._text_book.chapters):
            return str(self._text_book.chapters[idx][0])
        if self.mode == readers_core.MODE_EPUB and self._epub_book and 0 <= idx < len(self._epub_book.chapters):
            return str(self._epub_book.chapters[idx].title)
        return ""

    # ============================================================ bookmarks
    def _current_bookmark(self) -> dict | None:
        if self._is_text:
            loc = self._current_locator()
            if not loc:
                return None
            ch = int(loc.get("chapter", 0) or 0)
            line = int(loc.get("line", 0) or 0)
            for a in self._bookmark_items():
                p = a.get("payload") or {}
                if int(p.get("chapter", -1)) == ch and abs(int(p.get("line", -999)) - line) <= 1:
                    return a
            return None
        if self._page_count() <= 0:
            return None
        page = int(self._page_index)
        for a in self._bookmark_items():
            p = a.get("payload") or {}
            if p.get("page") is not None and int(p.get("page", -1)) == page:
                return a
        return None

    def _add_bookmark(self, label: str = "") -> dict | None:
        if self.asset_id is None:
            return None
        existing = self._current_bookmark()
        if existing is not None:
            return existing
        if self._is_text:
            loc = self._current_locator()
            if not loc:
                return None
            payload = {
                "chapter": int(loc.get("chapter", 0)),
                "line": int(loc.get("line", 0)),
                "frac": float(loc.get("frac", 0.0)),
                "percent": float(loc.get("percent", 0.0)),
                "quote": str(loc.get("quote") or ""),
                "label": str(label or ""),
                "chapter_title": self._chapter_title(int(loc.get("chapter", 0))),
                "created_at": int(time.time() * 1000),
            }
        else:
            if self._page_count() <= 0:
                return None
            page = int(self._page_index)
            page_label = f"第 {page + 1} 页"
            payload = {
                "page": page, "page_index": page, "page_total": self._page_count(),
                "page_label": page_label, "chapter_title": page_label,
                "quote": page_label, "percent": float(self._page_progress_percent()),
                "label": str(label or ""), "created_at": int(time.time() * 1000),
            }
        anno = self.catalog.add_annotation(self.item_id, self.asset_id, "bookmark", payload)
        self._annotations.append(anno)
        self._refresh_bookmarks_list()
        self._update_bookmark_button()
        self._refresh_page_visuals()
        return anno

    def _toggle_bookmark(self) -> None:
        if not self._is_text and self._page_count() <= 0:
            return
        existing = self._current_bookmark()
        if existing is not None:
            self._delete_annotation(int(existing["id"]))
        else:
            self._add_bookmark()
        self._update_bookmark_button()

    def _update_bookmark_button(self) -> None:
        if not hasattr(self, "btn_bookmark"):
            return
        has = self._current_bookmark() is not None
        self.btn_bookmark.blockSignals(True)
        self.btn_bookmark.setChecked(has)
        self.btn_bookmark.setText("")
        self.btn_bookmark.setToolTip("移除当前位置书签（Ctrl+D）" if has else "在当前位置添加/移除书签（Ctrl+D）")
        self.btn_bookmark.blockSignals(False)
        self._refresh_reader_icons()

    def _on_bookmark_clicked(self, item: QListWidgetItem) -> None:
        aid = item.data(Qt.ItemDataRole.UserRole)
        if aid is None:
            return
        self._jump_to_annotation(self._find_annotation(int(aid)))

    # ============================================== page annotations (PDF / manga)
    def _page_annotations_for(self, page: int | None = None) -> list[dict]:
        if self._is_text:
            return []
        idx = self._page_index if page is None else int(page)
        out: list[dict] = []
        for a in self._annotations:
            p = a.get("payload") or {}
            if p.get("page") is not None and int(p.get("page", -1)) == idx:
                out.append(a)
        return out

    def _page_marker_for_current(self) -> dict | None:
        for a in self._page_annotations_for():
            p = a.get("payload") or {}
            if a.get("kind") == "highlight" and bool(p.get("page_marker")):
                return a
        return None

    def _page_note_for_current(self) -> dict | None:
        for a in self._page_annotations_for():
            p = a.get("payload") or {}
            if a.get("kind") == "note" and not bool(p.get("page_marker")):
                return a
        return None

    def _page_annotation_payload(self, color: str = "yellow") -> dict | None:
        if self._is_text or self.asset_id is None or self._page_count() <= 0:
            return None
        idx = int(self._page_index)
        page_label = f"第 {idx + 1} 页"
        return {
            "page": idx, "page_index": idx, "page_total": self._page_count(),
            "page_label": page_label, "chapter_title": page_label,
            "quote": page_label, "percent": float(self._page_progress_percent()),
            "color": color if color in HIGHLIGHT_COLORS else "yellow",
            "created_at": int(time.time() * 1000),
        }

    def _add_page_note(self, note: str, color: str = "yellow") -> dict | None:
        note_text = str(note or "").strip()
        payload = self._page_annotation_payload(color)
        if payload is None or not note_text:
            return None
        payload.update({"note": note_text, "page_marker": False})
        anno = self.catalog.add_annotation(self.item_id, self.asset_id, "note", payload)
        self._annotations.append(anno)
        self._refresh_annotations_list()
        self._apply_extra_selections()
        return anno

    def _edit_or_add_page_note(self) -> None:
        if self._is_text or self.asset_id is None or self._page_count() <= 0:
            return
        existing = self._page_note_for_current()
        old = str((existing or {}).get("payload", {}).get("note") or "")
        title = "编辑页面批注" if existing is not None else "添加页面批注"
        text, ok = QInputDialog.getMultiLineText(
            self, title, f"第 {self._page_index + 1} 页批注：", old
        )
        if not ok:
            return
        note = str(text or "").strip()
        if not note:
            return
        if existing is not None:
            payload = dict(existing.get("payload") or {})
            payload["note"] = note
            updated = self.catalog.update_annotation(int(existing["id"]), payload)
            if updated is not None:
                for i, a in enumerate(self._annotations):
                    if int(a.get("id", -1)) == int(existing["id"]):
                        self._annotations[i] = updated
                        break
            self._refresh_annotations_list()
            self._apply_extra_selections()
        else:
            self._add_page_note(note)

    def _set_page_marker(self, color: str = "yellow") -> dict | None:
        if color not in HIGHLIGHT_COLORS:
            color = "yellow"
        payload = self._page_annotation_payload(color)
        if payload is None:
            return None
        payload.update({"page_marker": True, "note": ""})
        existing = self._page_marker_for_current()
        if existing is not None:
            payload["created_at"] = int((existing.get("payload") or {}).get("created_at") or payload["created_at"])
            updated = self.catalog.update_annotation(int(existing["id"]), payload)
            if updated is not None:
                for i, a in enumerate(self._annotations):
                    if int(a.get("id", -1)) == int(existing["id"]):
                        self._annotations[i] = updated
                        break
            self._refresh_annotations_list()
            self._apply_extra_selections()
            return updated
        anno = self.catalog.add_annotation(self.item_id, self.asset_id, "highlight", payload)
        self._annotations.append(anno)
        self._refresh_annotations_list()
        self._apply_extra_selections()
        return anno

    def _remove_page_marker(self) -> int:
        removed = 0
        for a in list(self._page_annotations_for()):
            p = a.get("payload") or {}
            if a.get("kind") == "highlight" and bool(p.get("page_marker")):
                if self._delete_annotation(int(a["id"])):
                    removed += 1
        return removed

    def _show_page_marker_menu(self) -> None:
        if self._is_text or self._page_count() <= 0:
            return
        existing = self._page_marker_for_current()
        current_color = str((existing or {}).get("payload", {}).get("color") or "")
        menu = QMenu(self)
        menu.setStyleSheet(reader_menu_qss("night" if self._comic_ui else self._prefs.theme))
        for color, (label, _hex) in HIGHLIGHT_COLORS.items():
            prefix = "✓ " if color == current_color else ""
            act = menu.addAction(f"{prefix}标记为{label}")
            act.triggered.connect(lambda _checked=False, c=color: self._set_page_marker(c))
        if existing is not None:
            menu.addSeparator()
            act_remove = menu.addAction("移除本页标记")
            act_remove.triggered.connect(self._remove_page_marker)
        if hasattr(self, "btn_page_mark"):
            menu.exec(self.btn_page_mark.mapToGlobal(QPoint(0, self.btn_page_mark.height())))

    def _refresh_page_visuals(self) -> None:
        if self._is_text or self._loading or self._closing:
            return
        if not hasattr(self, "page_scroll") or self._page_count() <= 0:
            return
        self._render_current_page(preserve_scroll=True)

    def _decorate_page_pixmap(self, pix: QPixmap, page_indices: list[int]) -> QPixmap:
        """在页图右上角绘制书签/标记/批注角标；不改原书，不写盘。"""
        if pix.isNull() or self._is_text or not page_indices:
            return pix
        badges: list[tuple[str, str]] = []
        multi = len(page_indices) > 1
        for raw_idx in page_indices:
            try:
                idx = int(raw_idx)
            except (TypeError, ValueError):
                continue
            anns = self._page_annotations_for(idx)
            if not anns:
                continue
            prefix = f"第{idx + 1}页·" if multi else ""
            if any(a.get("kind") == "bookmark" for a in anns):
                badges.append((prefix + "书签", "#60A5FA"))
            marker = next((
                a for a in anns
                if a.get("kind") == "highlight" and bool((a.get("payload") or {}).get("page_marker"))
            ), None)
            if marker is not None:
                color = str((marker.get("payload") or {}).get("color") or "yellow")
                badges.append((prefix + "标记", HIGHLIGHT_COLORS.get(color, HIGHLIGHT_COLORS["yellow"])[1]))
            if any(
                a.get("kind") == "note" and bool((a.get("payload") or {}).get("note"))
                for a in anns
            ):
                badges.append((prefix + "批注", "#F59E0B"))
        if not badges:
            return pix
        canvas = pix.copy()
        painter = QPainter(canvas)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(12)
            font.setBold(True)
            painter.setFont(font)
            fm = painter.fontMetrics()
            y = 8.0
            for text, color in badges[:6]:
                w = float(fm.horizontalAdvance(text) + 28)
                h = float(fm.height() + 10)
                rect = QRectF(max(4.0, canvas.width() - w - 8.0), y, w, h)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(7, 13, 23, 222))
                painter.drawRoundedRect(rect, 6.0, 6.0)
                painter.setBrush(QColor(color))
                painter.drawEllipse(QRectF(rect.left() + 8.0, rect.center().y() - 4.0, 8.0, 8.0))
                painter.setPen(QColor("#F2F7FF"))
                painter.drawText(
                    rect.adjusted(22.0, 0.0, -4.0, 0.0),
                    int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                    text,
                )
                y += h + 5.0
        finally:
            painter.end()
        return canvas

    # ======================================================= highlights / notes
    def _selected_range(self) -> tuple[int, int, str] | None:
        pane = self._active_pane()
        if pane is None:
            return None
        cur = pane.textCursor()
        if not cur.hasSelection():
            return None
        start = int(cur.selectionStart())
        end = int(cur.selectionEnd())
        quote = cur.selectedText()
        if end <= start or not quote.strip():
            return None
        return start, end, quote

    def _add_highlight(self, color: str = "yellow", note: str = "") -> dict | None:
        if not self._is_text or self.asset_id is None:
            return None
        sel = self._selected_range()
        if sel is None:
            return None
        if color not in HIGHLIGHT_COLORS:
            color = "yellow"
        start, end, quote = sel
        payload = {
            "chapter": self._doc_chapter_key(),
            "chapter_title": self._chapter_title(self._chapter_index),
            "start": start, "end": end, "quote": quote,
            "context_before": quote[:20], "context_after": quote[-20:],
            "color": color, "note": str(note or ""),
            "percent": float(self._current_locator().get("percent", 0.0)),
            "created_at": int(time.time() * 1000),
        }
        kind = "note" if str(note or "").strip() else "highlight"
        anno = self.catalog.add_annotation(self.item_id, self.asset_id, kind, payload)
        self._annotations.append(anno)
        self._apply_extra_selections()
        self._refresh_annotations_list()
        return anno

    def _delete_annotation(self, annotation_id: int) -> bool:
        try:
            ok = self.catalog.delete_annotation(int(annotation_id))
        except Exception:
            ok = False
        self._annotations = [a for a in self._annotations if int(a.get("id", -1)) != int(annotation_id)]
        self._apply_extra_selections()
        self._refresh_bookmarks_list()
        self._refresh_annotations_list()
        self._update_bookmark_button()
        return bool(ok)

    def _delete_selected_annotation(self, widget: QListWidget, kinds: tuple[str, ...]) -> None:
        item = widget.currentItem()
        if item is None:
            return
        aid = item.data(Qt.ItemDataRole.UserRole)
        if aid is None:
            return
        anno = self._find_annotation(int(aid))
        if anno is not None and anno.get("kind") not in kinds:
            return
        self._delete_annotation(int(aid))

    def _edit_annotation_note(self, anno: dict | None) -> None:
        if anno is None:
            return
        payload = dict(anno.get("payload") or {})
        old = str(payload.get("note") or "")
        text, ok = QInputDialog.getMultiLineText(self, "编辑批注", "写下你的想法：", old)
        if not ok:
            return
        payload["note"] = str(text or "").strip()
        updated = self.catalog.update_annotation(int(anno["id"]), payload)
        if updated is not None:
            for i, a in enumerate(self._annotations):
                if int(a.get("id", -1)) == int(anno["id"]):
                    self._annotations[i] = updated
                    break
        self._apply_extra_selections()
        self._refresh_annotations_list()

    def _rename_bookmark(self, anno: dict | None) -> None:
        if anno is None:
            return
        payload = dict(anno.get("payload") or {})
        old = str(payload.get("label") or payload.get("quote") or "")
        text, ok = QInputDialog.getText(self, "书签名称", "书签名称：", text=old)
        if not ok:
            return
        payload["label"] = str(text or "").strip()
        updated = self.catalog.update_annotation(int(anno["id"]), payload)
        if updated is not None:
            for i, a in enumerate(self._annotations):
                if int(a.get("id", -1)) == int(anno["id"]):
                    self._annotations[i] = updated
                    break
        self._refresh_bookmarks_list()

    def _resolve_annotation_range(self, anno: dict) -> tuple[int, int] | None:
        pane = self._active_pane()
        if pane is None:
            return None
        if anno.get("kind") not in ("highlight", "note"):
            return None
        p = anno.get("payload") or {}
        if int(p.get("chapter", -1)) != self._doc_chapter_key():
            return None
        doc = pane.document()
        start = int(p.get("start", -1))
        end = int(p.get("end", -1))
        quote = str(p.get("quote") or "")
        max_pos = max(0, doc.characterCount() - 1)
        if 0 <= start < end <= max_pos:
            c = QTextCursor(doc)
            c.setPosition(start)
            c.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            if not quote or c.selectedText() == quote:
                return start, end
        # 位置漂移时按原文在附近/全文重新定位
        if quote:
            from_pos = max(0, min(max_pos, start - 512))
            found = doc.find(quote, from_pos)
            if found.isNull():
                found = doc.find(quote, 0)
            if not found.isNull():
                return int(found.selectionStart()), int(found.selectionEnd())
        return None

    def _apply_extra_selections(self) -> None:
        if not self._is_text:
            self._refresh_page_visuals()
            return
        pane = self._active_pane()
        if pane is None:
            return
        selections: list[QTextEdit.ExtraSelection] = []
        theme = READER_THEMES.get(self._prefs.theme, READER_THEMES["day"])
        alpha = 112 if self._prefs.theme != "night" else 96
        for anno in self._highlight_items():
            rng = self._resolve_annotation_range(anno)
            if rng is None:
                continue
            start, end = rng
            p = anno.get("payload") or {}
            color_name = str(p.get("color") or "yellow")
            color = QColor(HIGHLIGHT_COLORS.get(color_name, HIGHLIGHT_COLORS["yellow"])[1])
            color.setAlpha(alpha)
            sel = QTextEdit.ExtraSelection()
            cur = QTextCursor(pane.document())
            cur.setPosition(start)
            cur.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            sel.cursor = cur
            sel.format.setBackground(color)
            selections.append(sel)
        if self._search_query and self._search_results:
            for res in self._search_results:
                if int(res.get("chapter", -1)) != self._doc_chapter_key():
                    continue
                sel = QTextEdit.ExtraSelection()
                cur = QTextCursor(pane.document())
                cur.setPosition(int(res.get("start", 0)))
                cur.setPosition(int(res.get("end", 0)), QTextCursor.MoveMode.KeepAnchor)
                sel.cursor = cur
                fmt = QTextCharFormat()
                fmt.setForeground(QColor(theme["accent"]))
                fmt.setFontUnderline(True)
                sel.format = fmt
                selections.append(sel)
        pane.setExtraSelections(selections)

    def _highlight_at_cursor_position(self, pane: ReaderTextPane, pos) -> tuple[dict | None, int]:
        cur = pane.cursorForPosition(pos)
        at = int(cur.position())
        for anno in self._highlight_items():
            rng = self._resolve_annotation_range(anno)
            if rng and rng[0] <= at < rng[1]:
                return anno, at
        return None, at

    def _bookmark_at_cursor_position(self, pos) -> dict | None:
        # 书签只在“添加书签/重命名”时针对当前位置；列表内编辑走菜单
        return None

    def _show_text_context_menu(self, pane: ReaderTextPane, pos: QPoint) -> None:
        if not self._is_text:
            return
        menu = QMenu(self)
        menu.setStyleSheet(reader_menu_qss(self._prefs.theme))
        hit_anno, _at = self._highlight_at_cursor_position(pane, pos)
        sel = self._selected_range()
        if sel is not None:
            act_copy = menu.addAction("复制")
            act_copy.triggered.connect(lambda: self._copy_selection())
            menu.addSeparator()
            hi_menu = menu.addMenu("高亮")
            for color, (label, _hex) in HIGHLIGHT_COLORS.items():
                act = hi_menu.addAction(label)
                act.triggered.connect(lambda _checked=False, c=color: self._add_highlight(c))
            act_note = menu.addAction("添加批注…")
            act_note.triggered.connect(self._add_note_from_selection)
            menu.addSeparator()
        if hit_anno is not None:
            if hit_anno.get("kind") in ("highlight", "note"):
                act_edit = menu.addAction("编辑批注…" if hit_anno.get("kind") == "note" else "添加/编辑批注…")
                act_edit.triggered.connect(lambda _checked=False, a=hit_anno: self._edit_annotation_note(a))
                color_menu = menu.addMenu("更改颜色")
                for color, (label, _hex) in HIGHLIGHT_COLORS.items():
                    act = color_menu.addAction(label)
                    act.triggered.connect(lambda _checked=False, a=hit_anno, c=color: self._recolor_annotation(a, c))
                act_del = menu.addAction("删除标记")
                act_del.triggered.connect(lambda _checked=False, a=hit_anno: self._delete_annotation(int(a["id"])))
                menu.addSeparator()
        act_bm = menu.addAction("添加书签" if self._current_bookmark() is None else "移除当前书签")
        act_bm.triggered.connect(self._toggle_bookmark)
        if menu.actions():
            menu.exec(pane.viewport().mapToGlobal(pos))

    def _copy_selection(self) -> None:
        pane = self._active_pane()
        if pane is None:
            return
        text = pane.textCursor().selectedText().replace("\u2029", "\n")
        if text:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(text)

    def _add_note_from_selection(self) -> None:
        if self._selected_range() is None:
            return
        text, ok = QInputDialog.getMultiLineText(self, "添加批注", "写下你的想法：", "")
        if not ok:
            return
        note = str(text or "").strip()
        if not note:
            return
        self._add_highlight("yellow", note)

    def _recolor_annotation(self, anno: dict, color: str) -> None:
        if color not in HIGHLIGHT_COLORS:
            return
        payload = dict(anno.get("payload") or {})
        payload["color"] = color
        updated = self.catalog.update_annotation(int(anno["id"]), payload)
        if updated is not None:
            for i, a in enumerate(self._annotations):
                if int(a.get("id", -1)) == int(anno["id"]):
                    self._annotations[i] = updated
                    break
        self._apply_extra_selections()
        self._refresh_annotations_list()

    def _on_annotation_clicked(self, item: QListWidgetItem) -> None:
        aid = item.data(Qt.ItemDataRole.UserRole)
        if aid is None:
            return
        self._jump_to_annotation(self._find_annotation(int(aid)))

    def _jump_to_annotation(self, anno: dict | None) -> None:
        if anno is None:
            return
        payload = anno.get("payload") or {}
        if not self._is_text:
            if self._page_count() <= 0:
                return
            raw_page = payload.get("page", payload.get("page_index", 0))
            try:
                page = int(raw_page or 0)
            except (TypeError, ValueError):
                page = 0
            self._show_page(max(0, min(self._page_count() - 1, page)))
            return
        self._push_history()
        if anno.get("kind") == "bookmark":
            target = {
                "chapter": int(payload.get("chapter", 0) or 0),
                "line": int(payload.get("line", 0) or 0),
                "frac": float(payload.get("frac", 0.0) or 0.0),
            }
            self._restore_locator(target)
            return
        ch = max(0, min(
            (len(self._epub_book.chapters) if self.mode == readers_core.MODE_EPUB and self._epub_book else 1) - 1,
            int(payload.get("chapter", 0) or 0),
        ))
        if self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
            self._set_chapter_index(ch)
            self._show_epub_chapter(ch, scroll_fraction=0.0, preserve_extra=True)
        else:
            self._set_chapter_index(self._text_book.chapter_index_for_line(self._current_text_line()) if self._text_book else 0)
        pane = self._active_pane()
        rng = self._resolve_annotation_range(anno)
        if pane is not None and rng is not None:
            start, end = rng
            cur = QTextCursor(pane.document())
            cur.setPosition(start)
            cur.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            pane.setTextCursor(cur)
            rect = pane.cursorRect(cur)
            bar = pane.verticalScrollBar()
            self._scroll_to_doc_y(pane, bar.value() + rect.top() - 32)
        self._apply_extra_selections()
        self._update_progress_ui()
        self._update_nav_buttons()
        self._update_bookmark_button()
        self._schedule_progress()

    def _show_bookmark_menu(self, pos) -> None:
        item = self.bookmark_list.itemAt(pos)
        if item is None:
            return
        aid = item.data(Qt.ItemDataRole.UserRole)
        if aid is None:
            return
        anno = self._find_annotation(int(aid))
        if anno is None:
            return
        menu = QMenu(self)
        menu.setStyleSheet(reader_menu_qss(self._prefs.theme))
        act_jump = menu.addAction("跳转")
        act_jump.triggered.connect(lambda _checked=False: self._jump_to_annotation(anno))
        act_rename = menu.addAction("重命名…")
        act_rename.triggered.connect(lambda _checked=False: self._rename_bookmark(anno))
        menu.addSeparator()
        act_del = menu.addAction("删除")
        act_del.triggered.connect(lambda _checked=False: self._delete_annotation(int(anno["id"])))
        menu.exec(self.bookmark_list.viewport().mapToGlobal(pos))

    def _show_annotation_menu(self, pos) -> None:
        item = self.annotation_list.itemAt(pos)
        if item is None:
            return
        aid = item.data(Qt.ItemDataRole.UserRole)
        if aid is None:
            return
        anno = self._find_annotation(int(aid))
        if anno is None:
            return
        menu = QMenu(self)
        menu.setStyleSheet(reader_menu_qss(self._prefs.theme))
        act_jump = menu.addAction("跳转")
        act_jump.triggered.connect(lambda _checked=False: self._jump_to_annotation(anno))
        act_note = menu.addAction("编辑批注…")
        act_note.triggered.connect(lambda _checked=False: self._edit_annotation_note(anno))
        color_menu = menu.addMenu("更改颜色")
        for color, (label, _hex) in HIGHLIGHT_COLORS.items():
            act = color_menu.addAction(label)
            act.triggered.connect(lambda _checked=False, a=anno, c=color: self._recolor_annotation(a, c))
        menu.addSeparator()
        act_del = menu.addAction("删除")
        act_del.triggered.connect(lambda _checked=False: self._delete_annotation(int(anno["id"])))
        menu.exec(self.annotation_list.viewport().mapToGlobal(pos))

    # ================================================================ search
    def _on_search_text_changed(self, _text: str) -> None:
        self._search_timer.start()

    def _run_search(self) -> None:
        if not self._is_text:
            return
        self._search_timer.stop()
        q = self.search_edit.text().strip() if hasattr(self, "search_edit") else ""
        self._search_query = q
        self._search_results = []
        if q:
            docs = self._search_documents()
            limit = 200
            for chapter_idx, doc in docs:
                plain = doc.toPlainText()
                pos = 0
                while len(self._search_results) < limit:
                    found = doc.find(q, pos)
                    if found.isNull():
                        break
                    start = int(found.selectionStart())
                    end = int(found.selectionEnd())
                    if end <= start:
                        break
                    snippet = plain[max(0, start - 24): min(len(plain), end + 36)]
                    snippet = " ".join(_norm_quote(snippet).split())
                    display_title = self._chapter_title(chapter_idx)
                    if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
                        block_no = doc.findBlock(start).blockNumber()
                        display_title = self._chapter_title(self._text_book.chapter_index_for_line(block_no))
                    self._search_results.append({
                        "chapter": chapter_idx, "start": start, "end": end, "snippet": snippet,
                        "display_title": display_title,
                    })
                    pos = max(end, start + 1)
                if len(self._search_results) >= limit:
                    break
        if hasattr(self, "search_empty"):
            if not q:
                self.search_empty.setText("输入关键词搜索")
                self.search_empty.show()
            elif not self._search_results:
                self.search_empty.setText("没有匹配结果")
                self.search_empty.show()
            else:
                self.search_empty.hide()
        self._populate_search_results()
        self._apply_extra_selections()

    def _search_documents(self) -> list[tuple[int, object]]:
        from PySide6.QtGui import QTextDocument
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            return [(0, self.text_view.document())]
        if self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
            css = reader_html_css(self._prefs.theme, self._prefs)
            out: list[tuple[int, object]] = []
            for i, ch in enumerate(self._epub_book.chapters):
                doc = QTextDocument()
                doc.setDocumentMargin(float(self._prefs.margin))
                doc.setDefaultStyleSheet(css)
                doc.setHtml(f'<html><head><meta charset="utf-8"><style>{css}</style></head><body>{ch.html}</body></html>')
                out.append((i, doc))
            return out
        return []

    def _populate_search_results(self) -> None:
        if not hasattr(self, "search_list"):
            return
        self.search_list.clear()
        if not self._search_results:
            self.search_list.hide()
            return
        self.search_list.show()
        for i, res in enumerate(self._search_results):
            ch = int(res.get("chapter", 0))
            title = str(res.get("display_title") or self._chapter_title(ch))
            snippet = _compact_text(str(res.get("snippet") or ""), 42)
            it = QListWidgetItem(f"{title}  ·  {i + 1}\n{snippet}")
            it.setData(Qt.ItemDataRole.UserRole, i)
            self.search_list.addItem(it)

    def _on_search_result_clicked(self, item: QListWidgetItem) -> None:
        idx = item.data(Qt.ItemDataRole.UserRole)
        if idx is None:
            return
        try:
            res = self._search_results[int(idx)]
        except (IndexError, TypeError):
            return
        self._jump_to_search_result(res)

    def _jump_to_search_result(self, res: dict) -> None:
        if not self._is_text:
            return
        self._push_history()
        ch = int(res.get("chapter", 0))
        if self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
            self._set_chapter_index(ch)
            self._show_epub_chapter(ch, scroll_fraction=0.0, preserve_extra=True)
        pane = self._active_pane()
        if pane is None:
            return
        cur = QTextCursor(pane.document())
        cur.setPosition(int(res.get("start", 0)))
        cur.setPosition(int(res.get("end", 0)), QTextCursor.MoveMode.KeepAnchor)
        pane.setTextCursor(cur)
        if self.mode == readers_core.MODE_TEXT:
            self._sync_text_chapter()
        rect = pane.cursorRect(cur)
        bar = pane.verticalScrollBar()
        self._scroll_to_doc_y(pane, bar.value() + rect.top() - 48)
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            match_block = pane.document().findBlock(int(res.get("start", 0))).blockNumber()
            self._set_chapter_index(self._text_book.chapter_index_for_line(match_block))
        self._apply_extra_selections()
        self._update_progress_ui()
        self._update_nav_buttons()
        self._update_bookmark_button()
        self._schedule_progress()

    # =============================================================== progress
    def _update_progress_ui(self) -> None:
        if not self._is_text or self._loading and not hasattr(self, "_prefs"):
            return
        if not hasattr(self, "progress_label"):
            return
        loc = self._current_locator()
        if not loc:
            return
        pct = float(loc.get("percent", 0.0))
        pct = max(0.0, min(100.0, pct))
        page, pages = self._book_page_info()
        self.progress_label.setText(f"第 {page} / {pages} 页 · {int(round(pct))}%")
        self._update_top_subtitle()

    def _book_page_info(self) -> tuple[int, int]:
        """整本书的页码：TXT 单文档直接整篇；EPUB 累计前面章节页数 + 当前章内页。"""
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            return self._page_info()
        if self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
            counts = self._epub_chapter_page_counts()
            if not counts:
                return 1, 1
            idx = max(0, min(len(counts) - 1, int(self._chapter_index)))
            chapter_page, _chapter_pages = self._page_info()
            chapter_page = max(1, min(int(counts[idx]), int(chapter_page)))
            return sum(counts[:idx]) + chapter_page, max(1, sum(counts))
        return 1, 1

    def _epub_chapter_page_counts(self) -> list[int]:
        """按当前窗口/字体/边距布局估算每个可重排 EPUB 章节的页数并缓存。"""
        book = self._epub_book
        if book is None or not book.chapters:
            return []
        pane = self.epub_view
        vp_w = max(120, int(pane.viewport().width()))
        vp_h = max(120, int(pane.viewport().height()))
        sig = (
            self._prefs.theme, self._prefs.font_family, int(self._prefs.font_size),
            round(float(self._prefs.line_height), 3), int(self._prefs.margin),
            vp_w, vp_h, self._prefs.page_mode,
        )
        if (self._epub_pages_sig == sig
                and len(self._epub_pages_cache) == len(book.chapters)):
            return self._epub_pages_cache
        css = reader_html_css(self._prefs.theme, self._prefs)
        doc = QTextDocument()
        doc.setDocumentMargin(float(self._prefs.margin))
        doc.setPageSize(QSizeF(float(vp_w), -1.0))
        counts: list[int] = []
        for ch in book.chapters:
            html = (
                '<!DOCTYPE html><html><head><meta charset="utf-8">'
                f'<style>{css}</style></head><body>{ch.html}</body></html>'
            )
            doc.setHtml(html)
            blocks = self._doc_blocks(doc)
            starts, _ends = self._block_page_model(blocks, vp_h, float(self._prefs.margin))
            counts.append(len(starts))
        self._epub_pages_sig = sig
        self._epub_pages_cache = counts
        return counts

    def _update_page_nav_state(self) -> None:
        self._update_nav_buttons()

    def _schedule_progress(self) -> None:
        if self._loading or self._closing:
            return
        self._progress_timer.start()

    def _save_progress(self, *, finished: bool = False) -> None:
        if self.asset_id is None:
            return
        try:
            if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
                total = max(1, self.text_view.document().blockCount())
                line = self._current_text_line()
                bar = self.text_view.verticalScrollBar()
                pct = self._reading_progress_fraction() * 100.0
                pct = max(0.0, min(100.0, pct))
                self.catalog.save_progress(
                    self.item_id, self.asset_id, position=float(line), total=float(total), percent=pct,
                    finished=finished or pct >= 99.0 or (bar.maximum() > 0 and bar.value() >= bar.maximum() - 1),
                )
            elif self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
                count = max(1, len(self._epub_book.chapters))
                frac = self._epub_scroll_fraction()
                overall = ((self._chapter_index + frac) / count) * 100.0
                overall = max(0.0, min(100.0, overall))
                self.catalog.save_progress(
                    self.item_id, self.asset_id, position=float(self._chapter_index), total=float(count),
                    percent=overall, finished=finished or (self._chapter_index == count - 1 and frac >= 0.985) or overall >= 99.9,
                )
            elif self.mode in (readers_core.MODE_MANGA, readers_core.MODE_PDF):
                count = self._page_count()
                pct = self._page_progress_percent()
                self.progress_bar.setValue(int(min(100.0, pct) * 10))
                if getattr(self, "_comic_ui", False):
                    self._update_page_status()
                else:
                    self.progress_label.setText(f"第 {self._page_index + 1}/{count} 页 · {int(min(100.0, pct))}%")
                self.catalog.save_progress(
                    self.item_id, self.asset_id, position=float(self._page_index), total=float(count),
                    percent=pct, finished=finished or pct >= 99.9,
                )
        except Exception:
            pass

    def _restore_progress(self) -> None:
        if self.asset_id is None:
            return
        prev = self.catalog.get_progress(self.item_id, self.asset_id)
        if not prev:
            self._save_progress()
            return
        pos = float(prev.get("position") or 0)
        pct = float(prev.get("percent") or 0)
        pct = max(0.0, min(100.0, pct))
        if self.mode == readers_core.MODE_TEXT and self._text_book is not None:
            if pos > 0 and pct < 99.0:
                QTimer.singleShot(0, lambda line=int(pos): self._jump_to_line(line))
            self._set_chapter_index(self._text_book.chapter_index_for_line(int(pos)))
            self._update_progress_ui()
        elif self.mode == readers_core.MODE_EPUB and self._epub_book is not None:
            count = len(self._epub_book.chapters)
            idx = max(0, min(count - 1, int(pos)))
            frac = max(0.0, min(1.0, (pct / 100.0) * count - int(pos)))
            self._set_chapter_index(idx)
            QTimer.singleShot(0, lambda i=idx, f=frac: self._show_epub_chapter(i, scroll_fraction=f, preserve_extra=True))
            self._update_progress_ui()
        elif self.mode in (readers_core.MODE_MANGA, readers_core.MODE_PDF):
            page = int(max(0, min(self._page_count() - 1, pos)))
            if page != self._page_index:
                QTimer.singleShot(0, lambda p=page: self._show_page(p))
            self.progress_bar.setValue(int(pct * 10))
            if getattr(self, "_comic_ui", False):
                if page == self._page_index:
                    self._update_page_status()
            else:
                self.progress_label.setText(f"已恢复第 {page + 1} 页 · {int(pct)}%")

    # =============================================================== events
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if not self._is_text and self.mode == readers_core.MODE_PDF:
            scroll = getattr(self, "page_scroll", None)
            viewport = scroll.viewport() if scroll is not None else None
            label = getattr(self, "page_label", None)
            if scroll is not None and (obj is scroll or obj is viewport or obj is label):
                if event.type() == QEvent.Type.Wheel:
                    return self._handle_pdf_wheel(event)
                if (event.type() == QEvent.Type.MouseButtonRelease
                        and event.button() == Qt.MouseButton.LeftButton
                        and event.modifiers() == Qt.KeyboardModifier.NoModifier):
                    return self._handle_pdf_click(obj, event)
        if self._is_text and getattr(self, "text_view", None) is obj or getattr(self, "epub_view", None) is obj:
            if event.type() == QEvent.Type.KeyPress:
                if self._handle_text_key(event):
                    event.accept()
                    return True
        if (not self._is_text and self.mode == readers_core.MODE_MANGA
                and obj in (getattr(self, "page_scroll", None), getattr(self, "page_label", None))):
            if event.type() == QEvent.Type.KeyPress and self._handle_comic_key(event):
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def _handle_text_key(self, event: QKeyEvent) -> bool:
        if not self._is_text:
            return False
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        if ctrl and key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._change_font_size(1)
            return True
        if ctrl and key == Qt.Key.Key_Minus:
            self._change_font_size(-1)
            return True
        if ctrl and key == Qt.Key.Key_0:
            self._change_font_size(-self._prefs.font_size + ReaderPrefs().font_size)
            return True
        if ctrl and key == Qt.Key.Key_F:
            self._open_drawer_tab(3)
            self.search_edit.setFocus()
            self.search_edit.selectAll()
            return True
        if ctrl and key == Qt.Key.Key_T:
            self._open_drawer_tab(0)
            return True
        if ctrl and key == Qt.Key.Key_D:
            self._toggle_bookmark()
            return True
        if key == Qt.Key.Key_F11:
            self._toggle_fullscreen()
            return True
        if alt and key == Qt.Key.Key_Left:
            self._go_back()
            return True
        if key == Qt.Key.Key_Backspace and not ctrl:
            self._go_back()
            return True
        if key == Qt.Key.Key_Escape:
            if self._fullscreen:
                self._toggle_fullscreen()
                return True
            if hasattr(self, "appearance_panel") and self.appearance_panel.isVisible():
                self.appearance_panel.hide()
                return True
            if hasattr(self, "drawer") and self.drawer.isVisible():
                self._close_drawer()
                return True
            return False
        if ctrl or alt:
            return False
        if key == Qt.Key.Key_Right or key == Qt.Key.Key_PageDown or (key == Qt.Key.Key_Space and not (mods & Qt.KeyboardModifier.ShiftModifier)):
            self._turn_page(1)
            return True
        if key == Qt.Key.Key_Left or key == Qt.Key.Key_PageUp or (key == Qt.Key.Key_Space and (mods & Qt.KeyboardModifier.ShiftModifier)):
            self._turn_page(-1)
            return True
        return False

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._is_text:
            if self._handle_text_key(event):
                event.accept()
                return
            return super().keyPressEvent(event)
        if self._comic_ui:
            if self._handle_comic_key(event):
                event.accept()
                return
            return super().keyPressEvent(event)
        key = event.key()
        if self.mode in (readers_core.MODE_MANGA, readers_core.MODE_PDF):
            ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            if ctrl and key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                self._apply_pdf_zoom(1)
                event.accept()
                return
            if ctrl and key == Qt.Key.Key_Minus:
                self._apply_pdf_zoom(-1)
                event.accept()
                return
            if ctrl and key == Qt.Key.Key_0:
                self._reset_pdf_zoom()
                event.accept()
                return
            if key == Qt.Key.Key_D and bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self._toggle_bookmark()
                event.accept()
                return
            if key == Qt.Key.Key_Escape:
                if hasattr(self, "drawer") and self.drawer.isVisible():
                    self._close_drawer()
                    event.accept()
                    return
                if self._fullscreen:
                    self._toggle_fullscreen()
                    event.accept()
                    return
            if key in (Qt.Key.Key_Right, Qt.Key.Key_PageDown, Qt.Key.Key_Space):
                self._step_page(1)
                event.accept()
                return
            if key in (Qt.Key.Key_Left, Qt.Key.Key_PageUp):
                self._step_page(-1)
                event.accept()
                return
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._loading:
            return
        if self._is_text:
            if hasattr(self, "appearance_panel") and self.appearance_panel.isVisible():
                self._position_appearance_panel()
            self._sync_paged_padding()
            self._update_progress_ui()
            self._update_nav_buttons()
            self._update_top_subtitle()
        elif self._comic_ui:
            if hasattr(self, "comic_options_panel") and self.comic_options_panel.isVisible():
                self._position_comic_options_panel()
            self._resize_timer.start()
        elif self.mode in (readers_core.MODE_MANGA, readers_core.MODE_PDF):
            self._resize_timer.start()

    def _toggle_fullscreen(self) -> None:
        self._fullscreen = not self._fullscreen
        if self._fullscreen:
            self.header.hide()
            self.showFullScreen()
            if hasattr(self, "btn_fullscreen"):
                self.btn_fullscreen.setChecked(True)
        else:
            self.showNormal()
            self.header.show()
            if hasattr(self, "btn_fullscreen"):
                self.btn_fullscreen.setChecked(False)
        self._refresh_reader_icons()

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._closing:
            try:
                self._progress_timer.stop()
            except Exception:
                pass
            self._save_progress()
            self._closing = True
        super().closeEvent(event)

    def done(self, result: int) -> None:
        if not self._closing:
            self._progress_timer.stop()
            self._save_progress()
            self._closing = True
        if self._comic is not None:
            self._comic.close()
        if self._pdf is not None:
            self._pdf.close()
        super().done(result)

    # ============================================================ PAGE UI (legacy)
    def _build_page_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(14, 8, 14, 10)
        root.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        eyebrow = QLabel("// READ 内置阅读", self)
        eyebrow.setObjectName("eyebrowLabel")
        eyebrow.hide()
        self.badge = QLabel(_BADGES.get(self.mode, "READER"), self)
        self.badge.setObjectName("readerBadge")
        self.badge.hide()
        self.file_label = QLabel(str(self.asset.get("original_name") or "") if self.asset else "", self)
        self.file_label.setObjectName("hintLabel")
        self.file_label.hide()

        self.heading = QLabel(str(self.item.get("title") or "未命名"), self)
        self.heading.setObjectName("playerTitle")
        self.heading.setWordWrap(True)
        root.addWidget(self.heading)
        self.subtitle = QLabel("", self)
        self.subtitle.setObjectName("playerSubtitle")
        self.subtitle.setWordWrap(True)
        root.addWidget(self.subtitle)
        self.subtitle.hide()

        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        self.btn_prev = self._rbtn("‹", "nav")
        self.btn_prev.setToolTip("上一页（← / PageUp）")
        self.btn_prev.setFixedSize(30, 30)
        self.btn_prev.clicked.connect(lambda: self._step_page(-1))
        toolbar.addWidget(self.btn_prev)
        self.btn_next = self._rbtn("›", "nav")
        self.btn_next.setToolTip("下一页（→ / PageDown / 空格）")
        self.btn_next.setFixedSize(30, 30)
        self.btn_next.clicked.connect(lambda: self._step_page(1))
        toolbar.addWidget(self.btn_next)
        self.page_seg = QFrame(self)
        self.page_seg.setObjectName("segmentedControl")
        seg_lay = QHBoxLayout(self.page_seg)
        seg_lay.setContentsMargins(2, 2, 2, 2)
        seg_lay.setSpacing(2)
        self.btn_single = QPushButton("单页", self.page_seg)
        self.btn_single.setObjectName("viewSwitch")
        self.btn_single.setCheckable(True)
        self.btn_single.setChecked(True)
        self.btn_single.clicked.connect(lambda: self._set_page_mode(False))
        seg_lay.addWidget(self.btn_single)
        self.btn_double = QPushButton("双页", self.page_seg)
        self.btn_double.setObjectName("viewSwitch")
        self.btn_double.setCheckable(True)
        self.btn_double.clicked.connect(lambda: self._set_page_mode(True))
        seg_lay.addWidget(self.btn_double)
        toolbar.addWidget(self.page_seg)
        # PDF 页视图按单页翻页并有整页适配/缩放；不显示漫画用的双页/RTL 切换。
        self.page_seg.hide()
        self.btn_rtl = QPushButton("从右向左", self)
        self.btn_rtl.setObjectName("viewSwitch")
        self.btn_rtl.setCheckable(True)
        self.btn_rtl.setToolTip("日漫从右向左翻页（双页时右页为先）")
        self.btn_rtl.clicked.connect(self._toggle_rtl)
        toolbar.addWidget(self.btn_rtl)
        self.btn_rtl.hide()
        self.page_label_top = QLabel("", self)
        self.page_label_top.setObjectName("hintLabel")
        toolbar.addWidget(self.page_label_top)
        self.pdf_zoom_label = QLabel("适应页面", self)
        self.pdf_zoom_label.setObjectName("hintLabel")
        self.pdf_zoom_label.setToolTip("Ctrl + 鼠标滚轮缩放页面；Ctrl+0 回到适应页面")
        toolbar.addWidget(self.pdf_zoom_label)
        toolbar.addStretch(1)
        self.btn_bookmarks = self._icon_btn("bookmark", "书签列表")
        self.btn_bookmarks.clicked.connect(lambda: self._open_drawer_tab(1))
        toolbar.addWidget(self.btn_bookmarks)
        self.btn_annotations = self._icon_btn("edit", "页面标记与批注")
        self.btn_annotations.clicked.connect(lambda: self._open_drawer_tab(2))
        toolbar.addWidget(self.btn_annotations)
        self.btn_bookmark = self._icon_btn("bookmark", "在当前页添加/移除书签（Ctrl+D）", kind="bookmark")
        self.btn_bookmark.setCheckable(True)
        self.btn_bookmark.clicked.connect(self._toggle_bookmark)
        toolbar.addWidget(self.btn_bookmark)
        self.btn_page_mark = self._icon_btn("flag", "给当前页添加/更改彩色标记")
        self.btn_page_mark.clicked.connect(self._show_page_marker_menu)
        toolbar.addWidget(self.btn_page_mark)
        self.btn_page_note = self._icon_btn("edit", "给当前页添加/编辑文字批注")
        self.btn_page_note.clicked.connect(self._edit_or_add_page_note)
        toolbar.addWidget(self.btn_page_note)
        root.addLayout(toolbar)

        # bottom controls reused from old page UI (prev/next built in toolbar for pages)
        self.stack = QStackedWidget(self)
        self.stack.setObjectName("readerStack")
        self.page_scroll = QScrollArea(self)
        self.page_scroll.setObjectName("readerScroll")
        self.page_scroll.setWidgetResizable(False)
        self.page_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.page_label = QLabel(self.page_scroll)
        self.page_label.setObjectName("readerPage")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_label.setStyleSheet("background: transparent;")
        self.page_scroll.setWidget(self.page_label)
        for _pdf_widget in (self.page_scroll, self.page_scroll.viewport(), self.page_label):
            _pdf_widget.installEventFilter(self)
        self.stack.addWidget(self.page_scroll)
        self.drawer = QFrame(self)
        self.drawer.setObjectName("readerDrawer")
        self.drawer.setFixedWidth(336)
        self.drawer.hide()
        self._build_drawer(self.drawer)
        self._prepare_page_drawer()
        page_row = QHBoxLayout()
        page_row.setContentsMargins(0, 0, 0, 0)
        page_row.setSpacing(0)
        page_row.addWidget(self.drawer)
        page_row.addWidget(self.stack, 1)
        root.addLayout(page_row, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setObjectName("readerProgressBar")
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        foot.addWidget(self.progress_bar, 1)
        self.progress_label = QLabel("", self)
        self.progress_label.setObjectName("playerStatus")
        foot.addWidget(self.progress_label)
        root.addLayout(foot)

        self.hint = QLabel("", self)
        self.hint.setObjectName("hintLabel")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

        self._apply_mode_visibility()

    def _apply_mode_visibility(self) -> None:
        if self._is_text:
            return
        title = self.item.get("title") or "未命名"
        self.heading.setText(str(title))
        if self.mode == readers_core.MODE_MANGA and self._comic is not None:
            self.subtitle.setText(f"漫画 · {self._comic.page_count} 页 · {self._comic.display_name}")
        elif self.mode == readers_core.MODE_PDF and self._pdf is not None:
            self.subtitle.setText(f"PDF · {self._pdf.page_count} 页 · {self.asset_path.name}")

    # ====================================================== LEGACY page methods
    def _set_page_mode(self, double_page: bool) -> None:
        self._double_page = bool(double_page)
        if hasattr(self, "btn_single"):
            self.btn_single.setChecked(not self._double_page)
            self.btn_double.setChecked(self._double_page)
        if getattr(self, "_comic_ui", False):
            self._sync_comic_options()
        self._show_page(self._page_index)

    def _toggle_rtl(self) -> None:
        self._rtl = self.btn_rtl.isChecked()
        if hasattr(self, "btn_ltr"):
            self._sync_comic_options()
        self._rerender_page()

    def _step_page(self, delta: int) -> None:
        if self.mode == readers_core.MODE_MANGA:
            step = 2 if self._double_page else 1
            target = max(0, min(self._max_page_index(), self._page_index + delta * step))
        else:
            target = max(0, min(self._page_count() - 1, self._page_index + delta))
        if target != self._page_index:
            self._show_page(target)

    def _page_count(self) -> int:
        if self.mode == readers_core.MODE_MANGA and self._comic is not None:
            return self._comic.page_count
        if self.mode == readers_core.MODE_PDF and self._pdf is not None:
            return self._pdf.page_count
        return 0

    def _max_page_index(self) -> int:
        count = self._page_count()
        return count - 1 if count > 0 else 0

    def _fetch_page_image(self, index: int, target_width: int) -> QImage | None:
        if self.mode == readers_core.MODE_MANGA and self._comic is not None:
            return self._comic.page_image(index)
        if self.mode == readers_core.MODE_PDF and self._pdf is not None:
            return self._pdf.page_image(index, target_width)
        return None

    def _show_page(self, index: int, *, preserve_scroll: bool = False) -> None:
        if self._page_count() <= 0:
            return
        index = max(0, min(self._page_count() - 1, int(index)))
        self._page_index = index
        self._render_current_page(preserve_scroll=preserve_scroll)
        if not preserve_scroll:
            self.page_scroll.verticalScrollBar().setValue(0)
            self.page_scroll.horizontalScrollBar().setValue(0)
        self._update_page_status()
        self._schedule_progress()

    def _render_current_page(self, *, preserve_scroll: bool = False) -> None:
        count = self._page_count()
        if count <= 0:
            return
        old_val = self.page_scroll.verticalScrollBar().value()
        old_h = self.page_scroll.horizontalScrollBar().value()
        if self._comic_ui:
            self._render_comic_page(preserve_scroll=preserve_scroll, old_val=old_val, old_h=old_h)
            return
        if self.mode == readers_core.MODE_PDF and self._pdf is not None:
            self._render_pdf_page(preserve_scroll=preserve_scroll, old_val=old_val, old_h=old_h)
            return
        viewport_w = self.page_scroll.viewport().width() - 12
        if viewport_w < 240:
            viewport_w = 760
        if self.mode == readers_core.MODE_MANGA and self._double_page and count > 1:
            first = self._page_index
            second = first + 1 if first + 1 < count else None
            images = []
            for idx in [first, second]:
                if idx is None:
                    continue
                img = self._fetch_page_image(idx, viewport_w)
                if img is not None and not img.isNull():
                    images.append(img)
            if not images:
                self.page_label.setText("无法解码该页图片")
                return
            if self._rtl:
                images.reverse()
            gap = 8
            each_w = max(120, (viewport_w - gap * (len(images) - 1)) // max(1, len(images)))
            scaled = [img.scaledToWidth(each_w, Qt.TransformationMode.SmoothTransformation) for img in images]
            total_w = sum(im.width() for im in scaled) + gap * (len(scaled) - 1)
            total_h = max(im.height() for im in scaled)
            canvas = QPixmap(total_w, total_h)
            canvas.fill(QColor("#0B1020"))
            painter = QPainter(canvas)
            x = 0
            for im in scaled:
                painter.drawPixmap(x, 0, QPixmap.fromImage(im))
                x += im.width() + gap
            painter.end()
            canvas = self._decorate_page_pixmap(canvas, [first] + ([second] if second is not None else []))
            self.page_label.setPixmap(canvas)
            self.page_label.setFixedSize(canvas.size())
        else:
            img = self._fetch_page_image(self._page_index, viewport_w)
            if img is None or img.isNull():
                self.page_label.setText("无法解码该页图片")
                return
            scaled = img.scaledToWidth(viewport_w, Qt.TransformationMode.SmoothTransformation)
            pix = QPixmap.fromImage(scaled)
            pix = self._decorate_page_pixmap(pix, [self._page_index])
            self.page_label.setPixmap(pix)
            self.page_label.setFixedSize(pix.size())
        if preserve_scroll:
            self.page_scroll.verticalScrollBar().setValue(old_val)

    def _render_pdf_page(self, *, preserve_scroll: bool, old_val: int, old_h: int) -> None:
        """PDF 默认适应整页（fit-page）；缩放倍率以适应页面为 1.0，超出视口后由滚动条平移。"""
        if self._pdf is None:
            return
        vp = self.page_scroll.viewport()
        avail_w = max(160, int(vp.width()) - 16)
        avail_h = max(160, int(vp.height()) - 16)
        if not self.isVisible():
            avail_w = max(avail_w, max(320, int(self.width()) - 160))
            avail_h = max(avail_h, max(240, int(self.height()) - 220))
        try:
            pt_w, pt_h = self._pdf.page_size_pt(self._page_index)
        except Exception:
            pt_w, pt_h = 0.0, 0.0
        zoom = max(0.5, min(4.0, float(getattr(self, "_pdf_zoom", 1.0) or 1.0)))
        if pt_w > 0 and pt_h > 0:
            fit = min(avail_w / pt_w, avail_h / pt_h)
            target_w = max(80, int(round(pt_w * fit * zoom)))
            target_h = max(80, int(round(pt_h * fit * zoom)))
        else:
            target_w = max(240, int(round(avail_w * zoom)))
            target_h = int(round(target_w * 1.414))
        screen = self.screen()
        try:
            dpr = max(1.0, float(screen.devicePixelRatio()) if screen is not None else 1.0)
        except Exception:
            dpr = 1.0
        render_w = min(3000, max(300, int(round(target_w * min(2.0, dpr)))))
        img = self._fetch_page_image(self._page_index, render_w)
        if img is None or img.isNull():
            self.page_label.setText("无法解码该页图片")
            return
        scaled = img.scaled(
            target_w, target_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        pix = self._decorate_page_pixmap(QPixmap.fromImage(scaled), [self._page_index])
        self.page_label.setText("")
        self.page_label.setPixmap(pix)
        self.page_label.setFixedSize(pix.size())
        if hasattr(self, "pdf_zoom_label"):
            self.pdf_zoom_label.setText(
                "适应页面" if abs(zoom - 1.0) < 0.011 else f"{int(round(zoom * 100))}%"
            )
        if preserve_scroll:
            hb = self.page_scroll.horizontalScrollBar()
            vb = self.page_scroll.verticalScrollBar()
            hb.setValue(min(old_h, hb.maximum()))
            vb.setValue(min(old_val, vb.maximum()))

    def _apply_pdf_zoom(self, delta: int) -> None:
        if self.mode != readers_core.MODE_PDF or not delta:
            return
        factor = 1.15 if delta > 0 else (1.0 / 1.15)
        new_zoom = max(0.5, min(4.0, float(self._pdf_zoom) * factor))
        if abs(new_zoom - float(self._pdf_zoom)) < 0.002:
            return
        self._pdf_zoom = round(new_zoom, 4)
        self._rerender_page()

    def _reset_pdf_zoom(self) -> None:
        if self.mode != readers_core.MODE_PDF:
            return
        self._pdf_zoom = 1.0
        self._rerender_page()

    def _handle_pdf_wheel(self, event) -> bool:
        if self.mode != readers_core.MODE_PDF:
            return False
        dy = int(event.angleDelta().y())
        if not dy:
            return False
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            self._apply_pdf_zoom(1 if dy > 0 else -1)
            event.accept()
            return True
        if mods == Qt.KeyboardModifier.NoModifier:
            if float(getattr(self, "_pdf_zoom", 1.0)) <= 1.001:
                self._step_page(1 if dy < 0 else -1)
                event.accept()
                return True
            bar = self.page_scroll.verticalScrollBar()
            if bar.maximum() > 0:
                step = max(40, int(bar.pageStep() * 0.25))
                delta = int(round(-dy / 120.0 * step))
                old = bar.value()
                new = max(0, min(bar.maximum(), old + delta))
                if new != old:
                    bar.setValue(new)
                    event.accept()
                    return True
            self._step_page(1 if dy < 0 else -1)
            event.accept()
            return True
        return False

    def _handle_pdf_click(self, obj, event) -> bool:
        try:
            if obj is self.page_label:
                x = self.page_label.mapTo(self.page_scroll.viewport(), event.position().toPoint()).x()
            elif obj is self.page_scroll.viewport():
                x = int(event.position().x())
            else:
                x = self.page_scroll.mapTo(self.page_scroll.viewport(), event.position().toPoint()).x()
        except Exception:
            return False
        w = max(1, int(self.page_scroll.viewport().width()))
        if x < w * 0.18:
            self._step_page(-1)
            return True
        if x > w * 0.82:
            self._step_page(1)
            return True
        return False

    def _render_comic_page(self, *, preserve_scroll: bool, old_val: int, old_h: int) -> None:
        count = self._page_count()
        max_vp = self.page_scroll.maximumViewportSize()
        avail_w = max(120, int(max_vp.width()) - 8)
        avail_h = max(120, int(max_vp.height()) - 8)
        if self._double_page and count > 1:
            page_items = [self._page_index]
            if self._page_index + 1 < count:
                page_items.append(self._page_index + 1)
        else:
            page_items = [self._page_index]
        images = []
        for idx in page_items:
            img = self._fetch_page_image(idx, avail_w)
            if img is not None and not img.isNull():
                images.append(img)
        if not images:
            self.page_label.setPixmap(QPixmap())
            self.page_label.setText("无法解码该页图片")
            self.page_label.setFixedSize(max(240, avail_w), max(80, avail_h // 2))
            return
        if self._rtl:
            images.reverse()
        gap = 8
        mode = self._fit_mode if self._fit_mode in ("page", "width", "height") else "page"
        if mode == "width":
            if len(images) > 1:
                each_w = max(120, (avail_w - gap * (len(images) - 1)) // len(images))
                scaled = [im.scaledToWidth(each_w, Qt.TransformationMode.SmoothTransformation) for im in images]
            else:
                scaled = [images[0].scaledToWidth(avail_w, Qt.TransformationMode.SmoothTransformation)]
        elif mode == "height":
            scaled = [im.scaledToHeight(avail_h, Qt.TransformationMode.SmoothTransformation) for im in images]
        else:
            if len(images) > 1:
                each_w = max(80, (avail_w - gap * (len(images) - 1)) // len(images))
                scaled = [
                    im.scaled(each_w, avail_h, Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
                    for im in images
                ]
            else:
                scaled = [
                    images[0].scaled(avail_w, avail_h, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
                ]
        total_w = sum(im.width() for im in scaled) + gap * (len(scaled) - 1)
        total_h = max(im.height() for im in scaled)
        canvas = QPixmap(max(1, total_w), max(1, total_h))
        canvas.fill(QColor("#0B0D11"))
        painter = QPainter(canvas)
        x = 0
        for im in scaled:
            y = max(0, (total_h - im.height()) // 2) if mode in ("page", "height") else 0
            painter.drawPixmap(x, y, QPixmap.fromImage(im))
            x += im.width() + gap
        painter.end()
        canvas = self._decorate_page_pixmap(canvas, page_items)
        self.page_label.setText("")
        self.page_label.setPixmap(canvas)
        self.page_label.setFixedSize(canvas.size())
        if preserve_scroll:
            self.page_scroll.verticalScrollBar().setValue(min(old_val, self.page_scroll.verticalScrollBar().maximum()))
            self.page_scroll.horizontalScrollBar().setValue(min(old_h, self.page_scroll.horizontalScrollBar().maximum()))

    def _rerender_page(self) -> None:
        if self._closing:
            return
        if not self._is_text and self.mode in (readers_core.MODE_MANGA, readers_core.MODE_PDF) and self._page_count() > 0:
            self._render_current_page(preserve_scroll=True)

    def _update_page_status(self) -> None:
        count = self._page_count()
        if count <= 0:
            return
        if self.mode == readers_core.MODE_MANGA and self._double_page:
            end = min(count, self._page_index + 2)
            label = f"{self._page_index + 1}-{end} / {count}"
        else:
            label = f"{self._page_index + 1} / {count}"
        self.page_label_top.setText(label)
        next_step = 2 if (self.mode == readers_core.MODE_MANGA and self._double_page) else 1
        can_prev = self._page_index > 0
        can_next = self._page_index + next_step < count
        if getattr(self, "_comic_ui", False):
            if hasattr(self, "btn_prev_comic"):
                self.btn_prev_comic.setEnabled(can_prev)
            if hasattr(self, "btn_next_comic"):
                self.btn_next_comic.setEnabled(can_next)
        elif hasattr(self, "btn_prev"):
            self.btn_prev.setEnabled(self._page_index > 0)
            self.btn_next.setEnabled(self._page_index < self._max_page_index())
        pct = self._page_progress_percent()
        if hasattr(self, "progress_bar"):
            self.progress_bar.setValue(int(max(0.0, min(100.0, pct)) * 10))
        if getattr(self, "_comic_ui", False):
            self.progress_label.setText(f"第 {label} 页 · {int(min(100.0, pct))}%")
        else:
            self.progress_label.setText(f"{int(min(100.0, pct))}%")
        self._update_bookmark_button()

    def _page_progress_percent(self) -> float:
        count = self._page_count()
        if count <= 0:
            return 0.0
        step = 2 if (self.mode == readers_core.MODE_MANGA and self._double_page) else 1
        shown = min(count, self._page_index + step)
        return shown / count * 100.0

    def _load_content(self) -> None:
        if self.mode in _TEXT_MODES:
            return self._load_text_content()
        return self._load_legacy_content()

    def _load_text_content(self) -> None:
        if self.mode == readers_core.MODE_TEXT:
            self._text_book = readers_core.load_text_book(self.asset_path)
            self.stack.setCurrentWidget(self.text_view)
            self.text_view.setPlainText(self._text_book.text)
            self.chapter_combo.blockSignals(True)
            self.chapter_combo.clear()
            for title, _line in self._text_book.chapters:
                self.chapter_combo.addItem(title)
            self.chapter_combo.blockSignals(False)
            self._chapter_index = 0
            self._apply_text_prefs(None)
            self._set_chapter_index(0)
            return
        if self.mode == readers_core.MODE_EPUB:
            self._epub_book = readers_core.load_epub_book(self.asset_path)
            self.stack.setCurrentWidget(self.epub_view)
            self.chapter_combo.blockSignals(True)
            self.chapter_combo.clear()
            for ch in self._epub_book.chapters:
                self.chapter_combo.addItem(ch.title)
            self.chapter_combo.blockSignals(False)
            self._chapter_index = 0
            self._update_turn_callbacks()
            self._show_epub_chapter(0, scroll_fraction=0.0, preserve_extra=False)
            self._set_chapter_index(0)
            return
        raise ValueError(f"未知阅读模式：{self.mode}")

    def _load_legacy_content(self) -> None:
        if self._epub_comic_mode and self.asset_path is not None:
            self._comic = readers_core.EpubComicBook(self.asset_path)
            self.stack.setCurrentWidget(self.page_scroll)
            self._apply_mode_visibility()
            self.hint.setText("")
            self._show_page(0)
            return
        if self.mode == readers_core.MODE_MANGA:
            self._comic = readers_core.ComicBook(self.root, self._all_assets, item_id=self.item_id)
            self.stack.setCurrentWidget(self.page_scroll)
            self._apply_mode_visibility()
            self.hint.setText("")
            self._show_page(0)
            return
        if self.mode == readers_core.MODE_PDF:
            self._pdf = readers_core.PdfBook(self.asset_path)
            self.stack.setCurrentWidget(self.page_scroll)
            self._apply_mode_visibility()
            self.hint.setText("")
            self._show_page(0)
            return
        raise ValueError(f"未知阅读模式：{self.mode}")
