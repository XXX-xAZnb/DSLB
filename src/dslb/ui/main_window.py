"""DSLB 主窗口（M0：原生壳 + 库列表 + 搜索 + 复制导入 + 托盘）。"""
from __future__ import annotations

from collections import OrderedDict
import ctypes
import os
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QEasingCurve,
    QItemSelectionModel,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QBrush,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .. import APP_ABBR, APP_NAME, BRAND_NAME, __version__
from ..config import (
    AppConfig, LIBRARY_SORT_KEYS, TRASH_MAX_MB_DEFAULT, TRASH_RETENTION_DAYS_DEFAULT,
    clamp_background_opacity, clamp_icon_size, clamp_trash_max_mb,
    clamp_trash_retention_days, config_file, save_config,
)
from ..core import shell as shell_ops
from ..core.catalog import UNSET
from ..core.library_transfer import validate_target
from ..core.organize import LibraryManager
from ..core.planning import plan_candidates
from ..core.thumbnails import ThumbnailService
from ..core.vault import Vault
from .about_dialog import AboutDialog
from .animations import install_fade_in, play_fade_in
from .app_icons import AppIcons
from .asset_picker_dialog import AssetPickerDialog
from .batch_edit_dialog import BatchEditDialog
from .builtin import builtin_mode_for_item, open_builtin
from .device_transfer_dialog import DeviceTransferDialog
from .endfield import (
    AppCanvas, ContourBackground, CutCornerButton, SidebarPanel, THEMES, brand_pixmap,
    tokens,
)
from .frameless_dialog import show_modeless_dialog
from .icons import KindIconFactory, icon_from_file
from .icon_delegate import LibraryIconDelegate
from .import_dialog import ImportDialog
from .item_dialog import ItemDialog
from .library_filter import PROGRESS_FILTER_LABELS, LibraryFilterPopup
from .metadata_scrape_dialog import MetadataScrapeDialog
from .merge_dialog import MergeItemsDialog
from .models import PROGRESS_COLUMN, LibraryListModel, LibraryTableModel, format_ms, format_size
from .music_dock import MusicBar, MusicOverlay, MusicPlaybackController
from .music_player_dialog import build_music_tracks
from .open_with_menu import build_open_with_menu, choose_other_application
from .progress_dialog import ProgressDialog
from .search_tag_popup import TagSearchPopup
from .settings_dialog import SettingsDialog
from .sidebar import (
    ROLE_COUNT,
    ROLE_EXPANDED,
    ROLE_INDEX,
    ROLE_PARENT,
    ROLE_TITLE,
    SidebarDelegate,
    SidebarListWidget,
)
from .tag_manager_dialog import TagManagerDialog
from .theme import apply_theme, build_background_qss
from .toast import show_toast
from .trash_dialog import TrashDialog
from .workers import ImportWorker, LibraryTransferWorker, ScanWorker, ThumbnailWorker


# 大库分页/增量加载：首屏与每批加载条数；不再有 20000 条单次上限。
LIST_PAGE_SIZE = 200

LIBRARY_SORT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("created_at", "入库时间"),
    ("updated_at", "最近更新"),
    ("title", "标题"),
    ("creator", "作者"),
    ("size", "大小"),
    ("last_played", "最近播放"),
)
SORT_DEFAULT_DESC: dict[str, bool] = {
    "created_at": True,
    "updated_at": True,
    "title": False,
    "creator": False,
    "size": True,
    "last_played": True,
}

VIEW_MODES: tuple[str, ...] = ("icon", "detail")
VIEW_MODE_LABELS: dict[str, str] = {"icon": "图标", "detail": "详细"}
VIEW_MODE_ICONS: dict[str, str] = {"icon": "grid", "detail": "detail"}
VIEW_MODE_TIPS: dict[str, str] = {
    "icon": "大图标网格",
    "detail": "详细表格",
}
RAIL_WIDTH_EXPANDED = 176
RAIL_WIDTH_COLLAPSED = 56
SMART_VIEW_CONTINUE = "continue"
SMART_VIEW_RECENT = "recent"
SMART_VIEW_FAVORITES = "favorites"
SMART_VIEW_LABELS: dict[str, str] = {
    SMART_VIEW_CONTINUE: "继续观看 · 阅读 · 收听",
    SMART_VIEW_RECENT: "最近加入",
    SMART_VIEW_FAVORITES: "收藏",
}
SMART_VIEW_TIPS: dict[str, str] = {
    SMART_VIEW_CONTINUE: "只看已开始且未看完的条目，按最近播放/阅读时间倒序；看完即从这里消失。普通音乐不算；有声书/播客请标「有声书」「播客」等标签或放入书籍/小说等非音乐分类（支持搜索、标签/收藏筛选）",
    SMART_VIEW_RECENT: "全部条目按入库时间从新到旧；编辑元数据不会改变这里的位置",
    SMART_VIEW_FAVORITES: "已收藏的条目（Ctrl+D 切换所选；可继续搜索/标签/进度筛选和排序）",
}


class MainWindow(QMainWindow):
    def __init__(self, vault: Vault, parent=None, *, config: AppConfig | None = None):
        super().__init__(parent)
        self.setObjectName("mainWindow")
        self.vault = vault
        self._persist_config = config is not None
        self.config = config if config is not None else AppConfig()
        if self.config.default_view not in ("icon", "detail"):
            self.config.default_view = "detail"
        if getattr(self.config, "theme", "light") not in THEMES:
            self.config.theme = "light"
        self.config.background_opacity = clamp_background_opacity(
            getattr(self.config, "background_opacity", 35)
        )
        self.config.icon_size = clamp_icon_size(getattr(self.config, "icon_size", 176))
        if getattr(self.config, "library_sort", "created_at") not in LIBRARY_SORT_KEYS:
            self.config.library_sort = "created_at"
        if not isinstance(getattr(self.config, "library_sort_desc", True), bool):
            self.config.library_sort_desc = True
        app = QApplication.instance()
        if app is not None and app.property("dslb_theme") != self.config.theme:
            apply_theme(app, self.config.theme)
        self.model = LibraryTableModel(self)
        self.list_model = LibraryListModel(self)
        self._manager = LibraryManager(vault.catalog, vault.root)
        self._thumbs = ThumbnailService(vault.catalog, vault.root)
        self._view_mode = self.config.default_view
        self._archive_collapsed = True  # 0.30.1：本地资源库分类默认收起，智能视图仍保留
        self.tray: QSystemTrayIcon | None = None
        self._worker: ImportWorker | None = None
        self._mobile_import_dirs: set[Path] = set()
        self._scan_worker: ScanWorker | None = None
        self._scan_dialog: ProgressDialog | None = None
        self._scan_result: tuple[list, list] | None = None
        self._scan_error: str | None = None
        self._library_transfer_worker: LibraryTransferWorker | None = None
        self._library_transfer_dialog: ProgressDialog | None = None
        self._library_frozen = False
        self._transfer_restart_pending = False
        self._import_dialog: ProgressDialog | None = None
        self._import_scrape_after = False
        self._pending_import_scrape_ids: list[str] = []
        self._downloader_page = None
        self._downloader_runtime = None
        self._downloader_visible = False
        self._metadata_page = None
        self._settings_page = None
        self._current_workspace = "library"
        self._rail_collapsed = False
        self._rail_section_labels: list[QLabel] = []
        self._rail_icon_names: dict[str, str] = {}
        self._saved_sidebar_row = 0
        self._saved_smart_row = -1
        self._filter_bar_was_visible = False
        self._thumb_worker: ThumbnailWorker | None = None
        self._thumb_pending_ids: list[str] = []
        self._icon_cache: "OrderedDict[str, tuple[str, QIcon]]" = OrderedDict()
        self._icon_cache_max = 600  # LRU 上限：约 600×264×198 ARGB，控制内存；471 条以内不抖动
        self._icon_update_buffer: dict[str, QIcon] = {}
        self._thumb_image_sink: dict[str, object] = {}
        self._icon_candidates: list[str] = []
        self._icon_candidates_set: set[str] = set()
        self._icon_failed_ids: set[str] = set()
        self._loaded_items: list[dict] = []
        self._view_total = 0
        self._query_state: dict = {}
        self._loading_more = False
        self._icon_prefetch_pages = 3  # 当前可见区域上下各预取 3 屏图标（视口按需加载）
        self._icon_schedule_timer = QTimer(self)
        self._icon_schedule_timer.setSingleShot(True)
        self._icon_schedule_timer.setInterval(70)
        self._icon_schedule_timer.timeout.connect(self._load_viewport_icons)
        self._icon_flush_timer = QTimer(self)
        self._icon_flush_timer.setSingleShot(True)
        self._icon_flush_timer.setInterval(70)
        self._icon_flush_timer.timeout.connect(self._flush_icon_updates)
        self._import_buttons: list[QPushButton] = []
        self._quitting = False
        self._exit_waiting = False
        self._exit_wait_timer = QTimer(self)
        self._exit_wait_timer.setInterval(100)
        self._exit_wait_timer.timeout.connect(self._continue_exit_wait)
        self._tray_hint_shown = False
        self._categories = self.vault.catalog.list_categories()
        self._category_labels = {c["key"]: c["label"] for c in self._categories}
        self.model.set_kind_labels(self._category_labels)
        self.list_model.set_kind_labels(self._category_labels)
        # 0.30 主体库：智能视图/筛选/排序状态（排序持久化在 AppConfig，其余为会话状态）。
        self._smart_view: str | None = None
        self._filter_tags: list[str] = []
        self._filter_favorite = False
        self._filter_progress: str | None = None
        self._filter_untagged = False
        self._tag_search_popup: TagSearchPopup | None = None
        self._tag_token_span: tuple[int, int] | None = None
        self._syncing_scope = False
        self._syncing_sort = False
        self._filter_popup: LibraryFilterPopup | None = None
        self._filter_chips: list[QPushButton] = []

        # 无边框窗口：去掉 Windows 原生标题栏（默认空白图标 + 重复应用名），改由应用内极简顶栏承载；
        # 顶部右侧仅保留最小化 / 最大化·还原 / 关闭三个窗口控制按钮，拖动顶栏移动、双击最大化、边缘拖拽缩放。
        self._frameless_maximized = False
        self._normal_geometry = None
        self._drag_offset: QPoint | None = None
        self._dragging = False
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowTitle(BRAND_NAME)
        self.setWindowIcon(self._make_tray_icon())
        self.resize(1200, 740)
        self.setMinimumSize(1000, 620)
        self.setAcceptDrops(True)  # 0.31：文件/文件夹拖入窗口即可进入导入确认

        self.music_controller = MusicPlaybackController(self.vault.catalog, self.vault.root, parent=self)
        self._music_expanded = False
        self._music_status_was_visible = True
        self._build_ui()
        self._build_menu()
        self._set_rail_expanded(bool(self.config.show_sidebar), persist=False)
        self._build_tray()
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(self.refresh)
        self.refresh()
        self._restore_music_session()
        pruned = self._prune_trash_by_policy()
        if pruned.get("count"):
            self.statusBar().showMessage(
                f"已按保留策略清理回收站 {pruned['count']} 个条目（释放 {format_size(int(pruned.get('freed_bytes') or 0))}）",
                10000,
            )
        install_fade_in(self.centralWidget(), 180)

    # ------------------------------------------------------------------ build
    def _build_ui(self) -> None:
        central = AppCanvas(self)
        central.setObjectName("central")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 顶部栏：只保留应用名，没有任何多余内容
        app_header = QFrame(central)
        app_header.setObjectName("appHeader")
        app_header.setFixedHeight(34)
        header_layout = QHBoxLayout(app_header)
        header_layout.setContentsMargins(18, 0, 10, 0)
        header_layout.setSpacing(0)
        self.app_brand = QLabel(BRAND_NAME, app_header)
        self.app_brand.setObjectName("appBrand")
        # 文本本身不响应鼠标，顶栏空白区统一负责拖动 / 双击最大化
        self.app_brand.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        header_layout.addWidget(self.app_brand)
        header_layout.addStretch(1)

        # 自绘无边框窗口控制（替代被去掉的原生标题栏按钮）
        def _window_button(name: str, icon_name: str, tip: str, slot) -> QPushButton:
            btn = QPushButton(app_header)
            btn.setObjectName(name)
            btn.setIcon(AppIcons.get(icon_name, "#0B1424"))
            btn.setIconSize(QSize(18, 18))
            btn.setFixedSize(44, 30)
            btn.setToolTip(tip)
            btn.setAutoDefault(False)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(slot)
            header_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            return btn

        self.btn_win_min = _window_button("windowButton", "minimize", "最小化", self.showMinimized)
        self.btn_win_max = _window_button("windowButton", "maximize", "最大化 / 还原（也可双击顶栏）", self._toggle_maximize)
        self.btn_win_close = _window_button("windowCloseButton", "close", "关闭窗口（默认最小化到托盘）", self.close)
        self.app_header = app_header
        app_header.installEventFilter(self)
        root.addWidget(app_header)

        body_row = QWidget(central)
        body_row.setObjectName("bodyRow")
        body_row_layout = QHBoxLayout(body_row)
        body_row_layout.setContentsMargins(0, 0, 0, 0)
        body_row_layout.setSpacing(0)

        # ---- 0.51 窄左轨（Apple Music 风格入口栏）：入口切换主内容区，不再保留第二层侧栏
        self.sidebar_panel = SidebarPanel(body_row)
        self.sidebar_panel.setObjectName("sidebarPanel")
        self.sidebar_panel.setFixedWidth(
            RAIL_WIDTH_EXPANDED if self.config.show_sidebar else RAIL_WIDTH_COLLAPSED
        )
        panel_layout = QVBoxLayout(self.sidebar_panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)

        rail_head = QWidget(self.sidebar_panel)
        rail_head.setObjectName("railHead")
        rail_head_layout = QHBoxLayout(rail_head)
        rail_head_layout.setContentsMargins(14, 10, 8, 6)
        rail_head_layout.setSpacing(6)
        self.rail_title_label = QLabel("DSLB", rail_head)
        self.rail_title_label.setObjectName("railBrand")
        rail_head_layout.addWidget(self.rail_title_label, 1)
        self.btn_rail_toggle = QPushButton("‹", rail_head)
        self.btn_rail_toggle.setObjectName("railCollapseBtn")
        self.btn_rail_toggle.setFixedSize(28, 28)
        self.btn_rail_toggle.setAutoDefault(False)
        self.btn_rail_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_rail_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rail_toggle.setToolTip("收起入口栏（Ctrl+B）")
        self.btn_rail_toggle.clicked.connect(
            lambda: self._set_rail_expanded(not self._rail_is_expanded(), persist=True)
        )
        rail_head_layout.addWidget(self.btn_rail_toggle, 0, Qt.AlignmentFlag.AlignRight)
        self.btn_rail_toggle.hide()
        panel_layout.addWidget(rail_head)

        self._nav_scroll = QScrollArea(self.sidebar_panel)
        self._nav_scroll.setObjectName("sidebarNavScroll")
        self._nav_scroll.setWidgetResizable(True)
        self._nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._nav_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._nav_scroll.setStyleSheet(
            "QScrollArea#sidebarNavScroll { background: transparent; border: none; }"
            "QScrollArea#sidebarNavScroll > QWidget > QWidget { background: transparent; }"
        )

        nav_container = QWidget()
        nav_container.setObjectName("sidebarNavContainer")
        nav_layout = QVBoxLayout(nav_container)
        nav_layout.setContentsMargins(4, 2, 4, 6)
        nav_layout.setSpacing(0)

        self._rail_section("浏览")
        self.smart_sidebar = SidebarListWidget(nav_container)
        self.smart_sidebar.setObjectName("smartNav")
        self.smart_sidebar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.smart_sidebar.setFrameShape(QFrame.Shape.NoFrame)
        self.smart_sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.smart_sidebar.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.smart_sidebar.setMouseTracking(True)
        self.smart_sidebar.setUniformItemSizes(False)
        self.smart_sidebar.setItemDelegate(SidebarDelegate(self.smart_sidebar))
        self._add_smart_item(
            SMART_VIEW_LABELS[SMART_VIEW_CONTINUE], SMART_VIEW_CONTINUE,
            index="▶", tip=SMART_VIEW_TIPS[SMART_VIEW_CONTINUE],
        )
        self._add_smart_item(
            SMART_VIEW_LABELS[SMART_VIEW_RECENT], SMART_VIEW_RECENT,
            index="＋", tip=SMART_VIEW_TIPS[SMART_VIEW_RECENT],
        )
        self._add_smart_item(
            SMART_VIEW_LABELS[SMART_VIEW_FAVORITES], SMART_VIEW_FAVORITES,
            index="★", tip=SMART_VIEW_TIPS[SMART_VIEW_FAVORITES],
        )
        self.smart_sidebar.setFixedHeight(3 * 28 + 2)
        nav_layout.addWidget(self.smart_sidebar)
        nav_layout.addSpacing(8)

        self._rail_section("资料库")
        self.sidebar = SidebarListWidget(nav_container)
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sidebar.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar.setMouseTracking(True)
        self.sidebar.setUniformItemSizes(False)
        self.sidebar.setItemDelegate(SidebarDelegate(self.sidebar))
        self.sidebar.toggleRequested.connect(self._toggle_archive_group)
        self._add_sidebar_item("本地资源库", None, parent=True, index="00")
        for i, cat in enumerate(self._categories, start=1):
            self._add_sidebar_item(cat["label"], cat["key"], parent=False, index=f"{i:02d}")
        self._apply_archive_group_state()
        self.sidebar.setCurrentRow(0)
        nav_layout.addWidget(self.sidebar)
        nav_layout.addSpacing(8)

        self._rail_section("功能")
        module_box = QWidget(nav_container)
        module_box.setObjectName("sidebarNavContainer")
        module_layout = QVBoxLayout(module_box)
        module_layout.setContentsMargins(4, 2, 4, 4)
        module_layout.setSpacing(2)
        self._rail_buttons: dict[str, QPushButton] = {}
        self._rail_button_group = QButtonGroup(self)
        self._rail_button_group.setExclusive(True)
        self._add_rail_button(
            module_layout,
            "下载与订阅",
            lambda: self._open_downloader_module(),
            "搜索、订阅、下载队列与自动入库",
            icon_name="download",
            checkable=True,
        )
        self._add_rail_button(
            module_layout,
            "元数据与封面",
            lambda: self._open_metadata_scrape(),
            "元数据与封面刮削",
            icon_name="edit",
            checkable=True,
            attr_key="元数据与工具",
        )
        nav_layout.addWidget(module_box)
        nav_layout.addSpacing(8)

        self._rail_section("系统")
        system_box = QWidget(nav_container)
        system_box.setObjectName("sidebarNavContainer")
        system_layout = QVBoxLayout(system_box)
        system_layout.setContentsMargins(4, 2, 4, 4)
        system_layout.setSpacing(2)
        self._add_rail_button(
            system_layout,
            "设置",
            lambda: self._open_settings("general"),
            "设置中心（Ctrl+,）",
            icon_name="settings",
            checkable=True,
            attr_key="设置中心",
        )
        self.more_button = QPushButton("更多", system_box)
        self.more_button.setObjectName("railAction")
        self.more_button.setFixedHeight(32)
        self.more_button.setIcon(AppIcons.get("more", "#6B7280"))
        self.more_button.setIconSize(QSize(16, 16))
        self.more_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_button.setAutoDefault(False)
        self.more_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.more_button.setToolTip("回收站 / 库与备份 / 库导出 / 库转移 / 帮助与关于")
        self.more_button.setProperty("fullText", "更多")
        self.more_button.clicked.connect(self._show_rail_more_menu)
        system_layout.addWidget(self.more_button)
        # 兼容旧 tests/快捷键：保留旧入口按钮但藏进「更多」菜单，不占左轨位置。
        self._add_rail_button(
            system_layout, "库与备份", lambda: self._open_settings("storage"), "库目录、在线备份、缓存与索引维护",
            hidden=True,
        )
        self._add_rail_button(
            system_layout, "回收站", self._open_trash_dialog,
            "查看已删除条目（.vault/trash 库内副本快照），可恢复或清空",
            hidden=True,
        )
        self._add_rail_button(
            system_layout, "帮助与关于", self._show_help, "版本、路线图、快捷键与文档入口", hidden=True
        )
        nav_layout.addWidget(system_box)
        nav_layout.addStretch(1)
        self._nav_scroll.setWidget(nav_container)
        panel_layout.addWidget(self._nav_scroll, 1)

        footer_wrap = QWidget(self.sidebar_panel)
        self._sidebar_footer_wrap = footer_wrap
        footer_wrap_layout = QVBoxLayout(footer_wrap)
        footer_wrap_layout.setContentsMargins(10, 4, 10, 8)
        footer_wrap_layout.setSpacing(0)
        sidebar_footer = QFrame(footer_wrap)
        sidebar_footer.setObjectName("sidebarFooter")
        footer_layout = QVBoxLayout(sidebar_footer)
        footer_layout.setContentsMargins(12, 8, 12, 8)
        footer_layout.setSpacing(1)
        footer_title = QLabel("库内内容", sidebar_footer)
        footer_title.setObjectName("sidebarFooterLabel")
        footer_layout.addWidget(footer_title)
        self.sidebar_stats = QLabel("00 ITEMS · 0 B", sidebar_footer)
        self.sidebar_stats.setObjectName("sidebarStats")
        footer_layout.addWidget(self.sidebar_stats)
        version_lbl = QLabel(f"DSLB v{__version__}", sidebar_footer)
        version_lbl.setObjectName("sidebarVersion")
        footer_layout.addWidget(version_lbl)
        footer_wrap_layout.addWidget(sidebar_footer)
        panel_layout.addWidget(footer_wrap)
        footer_wrap.hide()
        body_row_layout.addWidget(self.sidebar_panel)

        right = QWidget(body_row)
        self._right_panel = right
        right_layout = QVBoxLayout(right)
        self._right_layout = right_layout
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        self._workspace_stack = QStackedWidget(right)
        self._workspace_stack.setObjectName("workspaceStack")
        right_layout.addWidget(self._workspace_stack, 1)
        self._library_page = QWidget(self._workspace_stack)
        self._library_page.setObjectName("libraryPage")
        lib_layout = QVBoxLayout(self._library_page)
        lib_layout.setContentsMargins(0, 0, 0, 0)
        lib_layout.setSpacing(0)
        self._workspace_stack.addWidget(self._library_page)

        # ---- 命令带：搜索 + 设置 / 打开库目录 + 导入
        command_bar = QFrame(self._library_page)
        command_bar.setObjectName("commandBar")
        self._command_bar = command_bar
        cmd_layout = QHBoxLayout(command_bar)
        cmd_layout.setContentsMargins(24, 10, 24, 10)
        cmd_layout.setSpacing(8)

        # 0.53 极简顶栏：所有功能收成简略图标；搜索默认收起，点放大镜才展开（带宽度动效）。
        self.btn_search = QPushButton(command_bar)
        self.btn_search.setObjectName("searchToggleButton")
        self.btn_search.setIcon(AppIcons.get("search", "#475569"))
        self.btn_search.setIconSize(QSize(17, 17))
        self.btn_search.setFixedSize(34, 34)
        self.btn_search.setAutoDefault(False)
        self.btn_search.setToolTip("搜索（Ctrl+F）")
        self.btn_search.clicked.connect(self._toggle_search_box)
        cmd_layout.addWidget(self.btn_search)

        self.search_box = QLineEdit(command_bar)
        self.search_box.setObjectName("searchBox")
        self.search_box.setPlaceholderText("搜索标题、作者、简介、文件名、路径…  输入 # 选择标签")
        self.search_box.setClearButtonEnabled(True)
        self._search_action = self.search_box.addAction(
            AppIcons.get("search", "#5E6F87"), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search_box.setMinimumWidth(0)
        self.search_box.setMaximumWidth(0)
        self.search_box.hide()
        self.search_box.installEventFilter(self)
        self._search_expanded = False
        self._search_anim = None
        cmd_layout.addWidget(self.search_box, 1)

        self.btn_filter = QPushButton(command_bar)
        self.btn_filter.setObjectName("filterButton")
        self.btn_filter.setIcon(AppIcons.get("filter", "#475569"))
        self.btn_filter.setIconSize(QSize(17, 17))
        self.btn_filter.setFixedSize(34, 34)
        self.btn_filter.setAutoDefault(False)
        self.btn_filter.setToolTip("筛选标签、收藏与进度")
        self.btn_filter.clicked.connect(self._toggle_filter_panel)
        cmd_layout.addWidget(self.btn_filter)

        self.sort_label = QLabel("排序", command_bar)
        self.sort_label.setObjectName("sortLabel")
        self.sort_label.hide()
        cmd_layout.addWidget(self.sort_label)
        self.sort_combo = QComboBox(command_bar)
        self.sort_combo.setObjectName("librarySort")
        self.sort_combo.setFixedWidth(108)
        for key, label in LIBRARY_SORT_OPTIONS:
            self.sort_combo.addItem(label, key)
        self.sort_combo.setToolTip("排序方式")
        self.sort_combo.currentIndexChanged.connect(self._on_sort_key_changed)
        self.sort_combo.hide()
        cmd_layout.addWidget(self.sort_combo)
        self.btn_sort = QPushButton(command_bar)
        self.btn_sort.setObjectName("sortMenuButton")
        self.btn_sort.setIcon(AppIcons.get("sort", "#475569"))
        self.btn_sort.setIconSize(QSize(17, 17))
        self.btn_sort.setFixedSize(34, 34)
        self.btn_sort.setAutoDefault(False)
        self.btn_sort.setToolTip("排序方式")
        self.btn_sort.clicked.connect(self._show_sort_menu)
        cmd_layout.addWidget(self.btn_sort)
        self.btn_sort_order = QPushButton(command_bar)
        self.btn_sort_order.setObjectName("sortOrderButton")
        self.btn_sort_order.setIcon(AppIcons.get("sort_down", "#475569"))
        self.btn_sort_order.setIconSize(QSize(16, 16))
        self.btn_sort_order.setFixedSize(34, 34)
        self.btn_sort_order.setAutoDefault(False)
        self.btn_sort_order.setToolTip("切换升降序")
        self.btn_sort_order.clicked.connect(self._toggle_sort_order)
        cmd_layout.addWidget(self.btn_sort_order)
        cmd_layout.addStretch(1)

        self.btn_settings = QPushButton(command_bar)
        self.btn_settings.setObjectName("squareIconButton")
        self.btn_settings.setIcon(AppIcons.get("settings", "#0B1424"))
        self.btn_settings.setIconSize(QSize(18, 18))
        self.btn_settings.setFixedSize(34, 34)
        self.btn_settings.setToolTip("设置中心（Ctrl+,）")
        self.btn_settings.clicked.connect(lambda: self._open_settings("general"))
        self.btn_settings.hide()

        self.btn_open_vault = QPushButton(command_bar)
        self.btn_open_vault.setObjectName("squareIconButton")
        self.btn_open_vault.setIcon(AppIcons.get("folder_open", "#0B1424"))
        self.btn_open_vault.setIconSize(QSize(18, 18))
        self.btn_open_vault.setFixedSize(34, 34)
        self.btn_open_vault.setToolTip("在资源管理器里打开内容库根目录")
        self.btn_open_vault.clicked.connect(self._open_vault_dir)
        self.btn_open_vault.hide()

        # 0.51 少按钮：文件/文件夹合并为一个「导入」按钮（菜单选方式）；旧 btn_import_folder 仅保留兼容引用。
        self.btn_import_folder = QPushButton("导入文件夹", command_bar)
        self.btn_import_folder.setIcon(AppIcons.get("folder", "#0B1424"))
        self.btn_import_folder.setIconSize(QSize(16, 16))
        self.btn_import_folder.setToolTip("整个文件夹作为一个条目导入（保留子目录结构）")
        self.btn_import_folder.clicked.connect(self.import_folder)
        self.btn_import_folder.hide()

        self.btn_import_files = CutCornerButton("", command_bar, variant="primary", circle=True)
        self.btn_import_files.setIcon(AppIcons.get("plus", "#FFFFFF"))
        self.btn_import_files.setIconSize(QSize(18, 18))
        self.btn_import_files.setFixedSize(36, 36)
        self.btn_import_files.setToolTip("导入文件或文件夹（文件会复制进库，原件不动）")
        self.btn_import_files.setAutoDefault(False)
        self._import_menu = QMenu(self.btn_import_files)
        self._import_menu.addAction("导入文件…", self.import_files)
        self._import_menu.addAction("导入文件夹…", self.import_folder)
        self._import_menu.addAction("通过移动设备导入…", self.import_from_mobile)
        self.btn_import_files.setMenu(self._import_menu)
        cmd_layout.addWidget(self.btn_import_files)
        self._import_buttons = [self.btn_import_files, self.btn_import_folder]
        lib_layout.addWidget(command_bar)

        # ---- 活动筛选条件 chips（仅在启用条件时出现；参考 Immich/PhotoPrism 的筛选标签）
        self.filter_bar = QFrame(self._library_page)
        self.filter_bar.setObjectName("filterBar")
        self.filter_chips_layout = QHBoxLayout(self.filter_bar)
        self.filter_chips_layout.setContentsMargins(24, 5, 24, 5)
        self.filter_chips_layout.setSpacing(6)
        self.filter_bar.hide()
        lib_layout.addWidget(self.filter_bar)

        # ---- 主体：等高线背景 + 管理带 + 内容
        self.body = ContourBackground(self._library_page)
        self.body.setObjectName("mainBody")
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        manage_bar = QFrame(self.body)
        manage_bar.setObjectName("manageBar")
        self.manage_bar = manage_bar
        manage = QHBoxLayout(manage_bar)
        manage.setContentsMargins(24, 8, 24, 8)
        manage.setSpacing(7)
        self.btn_edit = QPushButton("编辑 / 整理", manage_bar)
        self.btn_edit.setIcon(AppIcons.get("edit", "#0B1424"))
        self.btn_edit.setIconSize(QSize(15, 15))
        self.btn_edit.setToolTip("编辑 / 整理")
        self.btn_edit.setEnabled(False)
        self.btn_edit.hide()
        self.btn_edit.clicked.connect(self._edit_selected)
        manage.addWidget(self.btn_edit)
        self.btn_merge = QPushButton("合并所选", manage_bar)
        self.btn_merge.setIcon(AppIcons.get("merge", "#0B1424"))
        self.btn_merge.setIconSize(QSize(15, 15))
        self.btn_merge.setToolTip("合并所选")
        self.btn_merge.setEnabled(False)
        self.btn_merge.hide()
        self.btn_merge.clicked.connect(self._merge_selected)
        manage.addWidget(self.btn_merge)
        self.btn_delete = QPushButton("删除条目", manage_bar)
        self.btn_delete.setObjectName("dangerButton")
        self.btn_delete.setIcon(AppIcons.get("trash", "#B42318"))
        self.btn_delete.setIconSize(QSize(15, 15))
        self.btn_delete.setToolTip("删除条目")
        self.btn_delete.setEnabled(False)
        self.btn_delete.hide()
        self.btn_delete.clicked.connect(self._delete_selected)
        manage.addWidget(self.btn_delete)
        self.btn_batch_edit = QPushButton("批量编辑…", manage_bar)
        self.btn_batch_edit.setIcon(AppIcons.get("edit", "#0B1424"))
        self.btn_batch_edit.setIconSize(QSize(15, 15))
        self.btn_batch_edit.setToolTip("批量编辑标签、分类、收藏与评分")
        self.btn_batch_edit.setEnabled(False)
        self.btn_batch_edit.setVisible(False)
        self.btn_batch_edit.clicked.connect(self._batch_edit_selected)
        manage.addWidget(self.btn_batch_edit)
        self.manage_hint = QLabel("双击打开 · Ctrl/Shift 多选", manage_bar)
        self.manage_hint.setObjectName("hintLabel")
        self.manage_hint.hide()
        self.btn_selection = QPushButton("已选 0 项 · 取消选择", manage_bar)
        self.btn_selection.setObjectName("selectionChip")
        self.btn_selection.setAutoDefault(False)
        self.btn_selection.setToolTip("点击取消全部选择（Ctrl+Shift+A）")
        self.btn_selection.setVisible(False)
        self.btn_selection.clicked.connect(self._clear_selection)
        manage.addWidget(self.btn_selection)
        manage.addStretch(1)
        self.list_summary = QLabel("", manage_bar)
        self.list_summary.setObjectName("listSummary")
        manage.addWidget(self.list_summary)
        manage.addSpacing(8)
        view_label = QLabel("VIEW", manage_bar)
        view_label.setObjectName("eyebrowLabel")
        view_label.hide()
        manage.addWidget(view_label)
        self.btn_view_mode = QPushButton(manage_bar)
        self.btn_view_mode.setObjectName("viewModeButton")
        self.btn_view_mode.setAutoDefault(False)
        self.btn_view_mode.setIconSize(QSize(14, 14))
        self.btn_view_mode.setFixedSize(34, 32)
        self.btn_view_mode.setToolTip("切换视图（Ctrl+1 图标 / Ctrl+3 详细）")
        self.btn_view_mode.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_view_mode.clicked.connect(self._cycle_view_mode)
        # 0.53 极简：结果摘要不再显示（仅内部保留文本供兼容）；视图切换图标放到顶栏右端。
        for widget in (self.list_summary, self.btn_view_mode):
            manage.removeWidget(widget)
        self.list_summary.hide()
        insert_at = cmd_layout.indexOf(self.btn_import_files)
        cmd_layout.insertWidget(insert_at, self.btn_view_mode)
        self._update_view_button_icons()
        body_layout.addWidget(manage_bar)
        manage_bar.hide()

        content = QWidget(self.body)
        content.setObjectName("mainContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(24, 14, 24, 18)
        content_layout.setSpacing(10)

        # 空状态
        self.empty_card = QFrame(content)
        self.empty_card.setObjectName("emptyCard")
        empty_layout = QVBoxLayout(self.empty_card)
        empty_layout.setContentsMargins(32, 36, 32, 36)
        empty_layout.setSpacing(12)
        empty_layout.addStretch(1)
        self.empty_icon = QLabel(self.empty_card)
        self.empty_icon.setObjectName("emptyIcon")
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_icon)
        self.empty_label = QLabel("", self.empty_card)
        self.empty_label.setObjectName("emptyLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        empty_layout.addWidget(self.empty_label)
        empty_buttons = QHBoxLayout()
        empty_buttons.setSpacing(10)
        empty_buttons.addStretch(1)
        self.empty_btn_files = CutCornerButton("导入", self.empty_card, variant="primary")
        self.empty_btn_files.setIcon(AppIcons.get("plus", "#FFFFFF"))
        self.empty_btn_files.setIconSize(QSize(15, 15))
        self.empty_btn_files.setAutoDefault(False)
        empty_import_menu = QMenu(self.empty_btn_files)
        empty_import_menu.addAction("导入文件…", self.import_files)
        empty_import_menu.addAction("导入文件夹…", self.import_folder)
        empty_import_menu.addAction("通过移动设备导入…", self.import_from_mobile)
        self.empty_btn_files.setMenu(empty_import_menu)
        empty_buttons.addWidget(self.empty_btn_files)
        self.empty_btn_folder = CutCornerButton("导入文件夹", self.empty_card, variant="ghost")
        self.empty_btn_folder.setIcon(AppIcons.get("folder", "#0B1424"))
        self.empty_btn_folder.setIconSize(QSize(15, 15))
        self.empty_btn_folder.setAutoDefault(False)
        self.empty_btn_folder.clicked.connect(self.import_folder)
        self.empty_btn_folder.hide()
        empty_buttons.addStretch(1)
        empty_layout.addLayout(empty_buttons)
        empty_layout.addStretch(1)
        content_layout.addWidget(self.empty_card, 1)

        # 图标视图 QListView（大图标缩略图网格；0.32.1 起移除紧凑列表视图）
        self.list_view = QListView(content)
        self.list_view.setObjectName("libraryList")
        self._icon_delegate = LibraryIconDelegate(self.list_view)
        self.list_view.setItemDelegate(self._icon_delegate)
        self.list_view.setModel(self.list_model)
        self.list_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.list_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.list_view.setMovement(QListView.Movement.Static)
        self.list_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_view.customContextMenuRequested.connect(self._on_list_context_menu)
        self.list_view.doubleClicked.connect(self._on_list_activated)
        self.list_view.verticalScrollBar().valueChanged.connect(self._on_library_scroll)
        self.list_view.installEventFilter(self)
        self.list_view.viewport().installEventFilter(self)
        self.list_view.hide()
        content_layout.addWidget(self.list_view, 1)

        self.table = QTableView(content)
        self.table.setObjectName("libraryTable")
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.table.setIconSize(QSize(34, 26))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        header_view = self.table.horizontalHeader()
        header_view.setHighlightSections(False)
        header_view.setSectionsClickable(True)
        header_view.setSortIndicatorShown(True)
        header_view.sectionClicked.connect(self._on_table_header_clicked)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header_view.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(4, 124)
        self.table.doubleClicked.connect(self._on_item_activated)
        self.table.verticalScrollBar().valueChanged.connect(self._on_library_scroll)
        self.table.installEventFilter(self)
        content_layout.addWidget(self.table, 1)
        body_layout.addWidget(content, 1)

        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.list_view.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self._configure_list_view()

        lib_layout.addWidget(self.body, 1)
        body_row_layout.addWidget(right, 1)
        root.addWidget(body_row, 1)
        self._central = central
        self._body_row = body_row
        # 0.25 嵌入式音乐播放器：底部常驻轻量控制栏；上拉/点音乐库展开覆盖内容区的完整音乐中心
        self.music_bar = MusicBar(
            self.music_controller, self.config.theme, central, vault_root=self.vault.root
        )
        self.music_bar.expand_requested.connect(self.toggle_music_overlay)
        self.music_bar.library_requested.connect(self.open_music_library)
        root.addWidget(self.music_bar, 0)
        self.music_overlay = MusicOverlay(
            self.music_controller, self.vault.catalog, self.vault.root, self.config.theme, central
        )
        self.music_overlay.collapse_requested.connect(self.collapse_music_overlay)
        self.music_overlay.page_changed.connect(lambda _p: self._sync_music_bar_library_hint())
        self.music_overlay.library_changed.connect(self.refresh)
        self.music_overlay.hide()
        self.setCentralWidget(central)

        status = self.statusBar()
        self.vault_label = QLabel(f"库：{self.vault.root}", self)
        self.vault_label.setObjectName("vaultLabel")
        status.addPermanentWidget(self.vault_label)
        status.showMessage("就绪")

        self._refresh_theme_assets()
        self.sidebar.currentRowChanged.connect(self._on_sidebar_changed)
        self.smart_sidebar.currentRowChanged.connect(self._on_smart_changed)
        self.search_box.textChanged.connect(self._on_search_changed)
        self.search_box.cursorPositionChanged.connect(self._on_search_cursor_moved)
        self.search_box.installEventFilter(self)

    # ------------------------------------------ rounded frameless window (Win11 DWM)
    def _apply_window_corners(self) -> None:
        """Windows 11 原生 DWM 圆角 + 主题色 1px 窗口描边 + 系统投影。

        FramelessWindowHint 去掉了整条原生标题栏后，窗口默认变成直角并失去视觉边界；
        这里用 DWM 属性而非整窗透明 QPainter 自绘（原生抗锯齿、系统投影、圆角裁切子控件更干净）：
        - DWMWA_WINDOW_CORNER_PREFERENCE(33) = DWMWCP_ROUND(2)：标准 Win11 圆角（随 DPI 缩放）
        - DWMWA_BORDER_COLOR(34)：取主题 window_border，浅色淡蓝灰 / 深色蓝灰，1px 优雅细边
        系统投影由 DWM 自动附带；Windows 10 或调用失败时静默回退为普通无边框窗口。
        """
        if sys.platform != "win32":
            return
        try:
            from ctypes import wintypes

            hwnd = int(self.winId())
            dwm = ctypes.windll.dwmapi
            set_attr = dwm.DwmSetWindowAttribute
            set_attr.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
            set_attr.restype = ctypes.c_long
            pref = ctypes.c_int(1 if self._is_maximized() else 2)  # 最大化贴边直角；还原/普通为 DWMWCP_ROUND
            set_attr(ctypes.c_void_p(int(self.winId())), 33, ctypes.byref(pref), ctypes.sizeof(pref))
            t = tokens(getattr(self.config, "theme", None))
            c = QColor(t.get("window_border", t["hair"]))
            colorref = ctypes.c_uint(c.red() | (c.green() << 8) | (c.blue() << 16))
            set_attr(ctypes.c_void_p(hwnd), 34, ctypes.byref(colorref), ctypes.sizeof(colorref))
        except Exception:
            pass

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._apply_native_window_styles()
        # 首次显示后窗口句柄与 DWM 合成已就绪，再设置圆角/边框
        QTimer.singleShot(0, self._apply_window_corners)

    def _apply_native_window_styles(self) -> None:
        """补 WS_THICKFRAME：否则无边框窗口虽能返回 WM_NCHITTEST 的 HT 值，系统也不会进入边缘缩放。"""
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            get_long = user32.GetWindowLongPtrW
            get_long.restype = ctypes.c_longlong
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            set_long = user32.SetWindowLongPtrW
            set_long.restype = ctypes.c_longlong
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
            style = int(get_long(ctypes.c_void_p(hwnd), -16)) & 0xFFFFFFFF
            style |= 0x00040000 | 0x00020000 | 0x00010000 | 0x00080000
            set_long(ctypes.c_void_p(hwnd), -16, style)
            # SWP_NOSIZE | SWP_NOMOVE | SWP_ZOOM | SWP_FRAMECHANGED | SWP_NOACTIVATE
            user32.SetWindowPos(ctypes.c_void_p(hwnd), 0, 0, 0, 0, 0, 0x37)
        except Exception:
            pass

    def _rail_section(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("sidebarSection")
        if hasattr(self, "_rail_section_labels"):
            self._rail_section_labels.append(lbl)
        return lbl

    def _add_rail_button(
        self,
        layout,
        label: str,
        callback,
        tooltip: str,
        *,
        icon_name: str = "",
        checkable: bool = False,
        attr_key: str | None = None,
        hidden: bool = False,
    ) -> QPushButton:
        btn = QPushButton(label, self.sidebar_panel if hidden else None)
        btn.setObjectName("railAction")
        btn.setToolTip(tooltip)
        btn.setProperty("fullText", label)
        btn.setProperty("fullTip", tooltip)
        btn.setFixedHeight(32)
        if icon_name:
            btn.setIcon(AppIcons.get(icon_name, tokens(self.config.theme)["sidebar_muted"]))
            btn.setIconSize(QSize(16, 16))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setAutoDefault(False)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if checkable:
            btn.setCheckable(True)
            self._rail_button_group.addButton(btn)
        btn.clicked.connect(lambda _checked=False: callback())
        if hidden:
            btn.hide()
        else:
            layout.addWidget(btn)
        key = attr_key or label
        self._rail_buttons[key] = btn
        if icon_name:
            self._rail_icon_names[key] = icon_name
        return btn

    def _rail_is_expanded(self) -> bool:
        # 0.51.1：取消左轨缩小功能，左轨固定展开。
        return True

    def _set_rail_expanded(self, expanded: bool, *, persist: bool = True) -> None:
        # 0.51.1：无论旧配置/快捷键传入什么，左轨始终展开为 176px；不再提供图标轨。
        expanded = True
        self._rail_collapsed = False
        if hasattr(self, "sidebar_panel"):
            self.sidebar_panel.setFixedWidth(RAIL_WIDTH_EXPANDED)
            self.sidebar_panel.setProperty("railCollapsed", False)
            self.sidebar_panel.update()
        for view_name in ("smart_sidebar", "sidebar"):
            view = getattr(self, view_name, None)
            if view is None:
                continue
            view.setProperty("railCollapsed", False)
            try:
                view.doItemsLayout()
            except Exception:
                pass
            view.viewport().update()
        for lbl in getattr(self, "_rail_section_labels", []):
            lbl.setVisible(False)
        if hasattr(self, "rail_title_label"):
            self.rail_title_label.setVisible(True)
        if hasattr(self, "_sidebar_footer_wrap"):
            self._sidebar_footer_wrap.setVisible(False)
        for key, btn in getattr(self, "_rail_buttons", {}).items():
            if btn.isHidden():
                continue
            full_text = str(btn.property("fullText") or key)
            btn.setText(full_text)
            btn.setToolTip(str(btn.property("fullTip") or full_text))
            btn.setStyleSheet("")
            btn.setIconSize(QSize(16, 16))
        if hasattr(self, "more_button"):
            self.more_button.setText("更多")
            self.more_button.setIconSize(QSize(16, 16))
        if hasattr(self, "btn_rail_toggle"):
            # 收起入口已取消，折叠按钮不再出现。
            self.btn_rail_toggle.hide()
        self.config.show_sidebar = True
        action = getattr(self, "_sidebar_action", None)
        if action is not None:
            action.blockSignals(True)
            action.setChecked(True)
            action.blockSignals(False)
        if persist and self._persist_config:
            try:
                save_config(self.config)
            except Exception as exc:
                self.statusBar().showMessage(f"保存显示设置失败：{exc}", 8000)

    def _build_rail_more_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addAction("回收站", self._open_trash_dialog)
        menu.addAction("库与备份", lambda: self._open_settings("storage"))
        menu.addAction("库导出…", self._export_library)
        menu.addAction("库转移…", self._transfer_library)
        menu.addAction("帮助与关于", self._show_help)
        return menu

    def _show_rail_more_menu(self) -> None:
        menu = self._build_rail_more_menu()
        anchor = getattr(self, "more_button", self.sidebar_panel)
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 2)))

    def _fit_sidebar_height(self) -> None:
        n_categories = len(getattr(self, "_categories", []) or [])
        rows = 36 if getattr(self, "_archive_collapsed", False) else 36 + n_categories * 28
        self.sidebar.setFixedHeight(rows + 2)

    def _toggle_archive_group(self) -> None:
        self._archive_collapsed = not getattr(self, "_archive_collapsed", False)
        self._apply_archive_group_state()

    def _apply_archive_group_state(self) -> None:
        """按 _archive_collapsed 同步父行箭头、分类子行显隐与高度。"""
        if not hasattr(self, "sidebar"):
            return
        item = self.sidebar.item(0)
        if item is not None:
            item.setData(ROLE_EXPANDED, not self._archive_collapsed)
        for row in range(1, self.sidebar.count()):
            self.sidebar.setRowHidden(row, self._archive_collapsed)
        self.sidebar.update()
        self._fit_sidebar_height()
        if self._archive_collapsed and self.sidebar.currentRow() > 0:
            self.sidebar.setCurrentRow(0)

    def _reload_categories(self) -> None:
        """设置中心改动内容分类后重建侧栏/模型标签；尽量保留当前分类。"""
        current_kind = None if self._smart_view else self._current_kind()
        self._categories = self.vault.catalog.list_categories()
        self._category_labels = {c["key"]: c["label"] for c in self._categories}
        self.model.set_kind_labels(self._category_labels)
        self.list_model.set_kind_labels(self._category_labels)
        if not hasattr(self, "sidebar"):
            return
        self.sidebar.blockSignals(True)
        try:
            self.sidebar.clear()
            self._add_sidebar_item("本地资源库", None, parent=True, index="00")
            for i, cat in enumerate(self._categories, start=1):
                self._add_sidebar_item(cat["label"], cat["key"], parent=False, index=f"{i:02d}")
            self._apply_archive_group_state()
            target = 0
            if current_kind and not self._archive_collapsed:
                for row in range(1, self.sidebar.count()):
                    item = self.sidebar.item(row)
                    if str(item.data(Qt.ItemDataRole.UserRole) or "") == current_kind:
                        target = row
                        break
            self.sidebar.setCurrentRow(target)
        finally:
            self.sidebar.blockSignals(False)

    def _add_smart_item(self, text: str, key: str, *, index: str = "", tip: str = "") -> None:
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, key)
        item.setData(ROLE_TITLE, text)
        item.setData(ROLE_COUNT, 0)
        item.setData(ROLE_INDEX, index)
        item.setData(ROLE_PARENT, False)
        item.setData(ROLE_EXPANDED, True)
        if tip:
            item.setToolTip(tip)
        self.smart_sidebar.addItem(item)

    def _add_sidebar_item(
        self, text: str, kind: str | None, *, parent: bool = False, index: str = ""
    ) -> None:
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, kind)
        item.setData(ROLE_TITLE, text)
        item.setData(ROLE_COUNT, 0)
        item.setData(ROLE_INDEX, index)
        item.setData(ROLE_PARENT, bool(parent))
        item.setData(ROLE_EXPANDED, True)
        self.sidebar.addItem(item)

    def _apply_icons_for_theme(self) -> None:
        t = tokens(getattr(self.config, "theme", None))
        self._search_action.setIcon(AppIcons.get("search", t["muted"]))
        self.btn_settings.setIcon(AppIcons.get("settings", t["ink"]))
        self.btn_open_vault.setIcon(AppIcons.get("folder_open", t["ink"]))
        self.btn_import_folder.setIcon(AppIcons.get("folder", t["ink"]))
        self.btn_import_files.setIcon(AppIcons.get("plus", t["accent_ink"]))
        self.btn_search.setIcon(AppIcons.get("search", t["accent"] if self._search_box_has_activity() else t["ink_2"]))
        self.btn_filter.setIcon(AppIcons.get("filter", t["ink_2"]))
        self.btn_sort.setIcon(AppIcons.get("sort", t["ink_2"]))
        self._refresh_sort_order_icon()
        self.btn_edit.setIcon(AppIcons.get("edit", t["ink"]))
        self.btn_merge.setIcon(AppIcons.get("merge", t["ink"]))
        self.btn_delete.setIcon(AppIcons.get("trash", t["danger"]))
        if hasattr(self, "btn_batch_edit"):
            self.btn_batch_edit.setIcon(AppIcons.get("edit", t["ink"]))
        self.empty_btn_files.setIcon(AppIcons.get("plus", t["accent_ink"]))
        self.empty_btn_folder.setIcon(AppIcons.get("folder", t["ink"]))
        self.btn_win_min.setIcon(AppIcons.get("minimize", t["ink"]))
        self.btn_win_close.setIcon(AppIcons.get("close", t["ink"]))
        self._update_max_button()
        self._update_view_button_icons()
        self._refresh_rail_icons()

    def _refresh_rail_icons(self) -> None:
        t = tokens(getattr(self, "config", None).theme if getattr(self, "config", None) is not None else None)
        for key, icon_name in getattr(self, "_rail_icon_names", {}).items():
            btn = getattr(self, "_rail_buttons", {}).get(key)
            if btn is None:
                continue
            color = t["accent"] if btn.isChecked() else t["sidebar_muted"]
            btn.setIcon(AppIcons.get(icon_name, color))
        if hasattr(self, "more_button"):
            self.more_button.setIcon(AppIcons.get("more", t["sidebar_muted"]))

    def _background_visibility(self) -> float:
        return clamp_background_opacity(getattr(self.config, "background_opacity", 35)) / 100.0

    def _effective_background_visibility(self) -> float:
        path = str(getattr(self.config, "background_image", "") or "")
        if not path or not Path(path).expanduser().is_file():
            return 0.0
        return self._background_visibility()

    def _apply_background(self) -> None:
        """把 config 中的自定义背景图应用到主窗口底层画布；缺失/无效图片自动忽略。"""
        path = str(getattr(self.config, "background_image", "") or "")
        image = ""
        if path:
            candidate = Path(path).expanduser()
            if candidate.is_file():
                image = str(candidate)
        v = self._effective_background_visibility()
        active = bool(image) and v > 0
        # 表面透明度使用固定值：滑块只改底层图片的 opacity，拖拽时不重刷整窗样式
        surface_alpha = 0.62 if active else 1.0
        theme = getattr(self.config, "theme", "light")
        central = getattr(self, "_central", None)
        if central is not None and hasattr(central, "set_background"):
            central.set_background(image, v, theme)
        if hasattr(self, "sidebar_panel"):
            self.sidebar_panel.set_surface_alpha(surface_alpha)
        body = getattr(self, "body", None)
        if body is not None and hasattr(body, "set_surface_alpha"):
            body.set_surface_alpha(0.0 if active else 1.0)
        overlay = getattr(self, "music_overlay", None)
        if overlay is not None and hasattr(overlay, "set_surface_alpha"):
            overlay.set_surface_alpha(surface_alpha)
        downloader = getattr(self, "_downloader_page", None)
        if downloader is not None and hasattr(downloader, "set_background_alpha"):
            downloader.set_background_alpha(
                surface_alpha
            )
        override = (
            build_background_qss(theme, 1.0, surface_alpha=surface_alpha) if active else ""
        )
        if self.styleSheet() != override:
            self.setStyleSheet(override)
        if central is not None:
            central.update()

    def _refresh_theme_assets(self) -> None:
        """主题切换后刷新自绘图标、托盘、缩略图/分类图标与等高线底。"""
        if not hasattr(self, "btn_import_files"):
            return
        self._apply_icons_for_theme()
        self.setWindowIcon(self._make_tray_icon())
        if getattr(self, "tray", None) is not None:
            self.tray.setIcon(self._make_tray_icon())
        self.sidebar_panel.update()
        self.body.update()
        self.sidebar.viewport().update()
        self.app_header.update()
        self._apply_window_corners()
        for btn in self.findChildren(CutCornerButton):
            btn.update()
        if hasattr(self, "music_bar"):
            self.music_bar.refresh_theme(getattr(self.config, "theme", "light"))
        if hasattr(self, "music_overlay"):
            self.music_overlay.refresh_theme(getattr(self.config, "theme", "light"))
        if self._downloader_page is not None and hasattr(self._downloader_page, "set_app_theme"):
            self._downloader_page.set_app_theme(getattr(self.config, "theme", "light"))
        self._apply_background()

    # ------------------------------------------------- frameless window
    def _is_maximized(self) -> bool:
        return bool(self._frameless_maximized or self.isMaximized() or self.isFullScreen())

    def _update_max_button(self) -> None:
        if not hasattr(self, "btn_win_max"):
            return
        t = tokens(getattr(self.config, "theme", None))
        if self._is_maximized():
            self.btn_win_max.setIcon(AppIcons.get("restore", t["ink"]))
            self.btn_win_max.setToolTip("还原窗口（也可双击顶栏）")
        else:
            self.btn_win_max.setIcon(AppIcons.get("maximize", t["ink"]))
            self.btn_win_max.setToolTip("最大化（也可双击顶栏）")

    def _toggle_maximize(self) -> None:
        """自绘无边框最大化：按当前屏幕可用区域（避开任务栏）铺满；再次点击还原。"""
        if self.isMinimized():
            return
        if self.isMaximized() or self.isFullScreen():
            self.showNormal()
            self._frameless_maximized = False
            self._update_max_button()
            return
        if self._frameless_maximized:
            self._frameless_maximized = False
            if self._normal_geometry is not None:
                self.setGeometry(self._normal_geometry)
        else:
            self._normal_geometry = self.geometry()
            screen = QGuiApplication.screenAt(self.frameGeometry().center()) or self.screen()
            if screen is not None:
                self.setGeometry(screen.availableGeometry())
            self._frameless_maximized = True
        self._update_max_button()
        self._apply_window_corners()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, "app_header", None):
            et = event.type()
            if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if self._is_maximized():
                    return False
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                self._dragging = True
                return True
            if et == QEvent.Type.MouseMove and self._dragging:
                if event.buttons() & Qt.MouseButton.LeftButton and self._drag_offset is not None and not self._is_maximized():
                    self.move(event.globalPosition().toPoint() - self._drag_offset)
                    return True
            if et == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                self._dragging = False
                self._drag_offset = None
            if et == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                self._toggle_maximize()
                return True
        # 0.32：搜索栏 # 标签自动补全，搜索框保留键盘焦点，弹层只展示
        if obj is getattr(self, "search_box", None) and event.type() == QEvent.Type.KeyPress:
            popup = getattr(self, "_tag_search_popup", None)
            if popup is not None and popup.isVisible():
                key = event.key()
                if key == Qt.Key.Key_Down:
                    popup.move_selection(1)
                    return True
                if key == Qt.Key.Key_Up:
                    popup.move_selection(-1)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    popup.accept_current()
                    return True
                if key == Qt.Key.Key_Escape:
                    popup.hide()
                    self._tag_token_span = None
                    return True
            if event.key() == Qt.Key.Key_Escape and getattr(self, "_search_expanded", False):
                if self.search_box.text():
                    self.search_box.clear()
                else:
                    self._collapse_search()
                return True
        # 0.31：拖到条目视图/视口上时由主窗口统一接收（视图本身不接受外部拖放）
        if obj in (
            getattr(self, "table", None), getattr(self, "table", None) and self.table.viewport(),
            getattr(self, "list_view", None), getattr(self, "list_view", None) and self.list_view.viewport(),
        ):
            et = event.type()
            if et in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                if self._dropped_local_paths(event.mimeData()):
                    event.acceptProposedAction()
                    if et == QEvent.Type.DragEnter:
                        self.statusBar().showMessage("松开导入", 4000)
                    return True
            elif et == QEvent.Type.Drop:
                if self._dropped_local_paths(event.mimeData()):
                    self.dropEvent(event)
                    return True
        # 图标视图：显式处理滚轮（QListView IconMode + 网格/静止移动在部分平台滚轮不滚或极慢）
        list_view = getattr(self, "list_view", None)
        if (
            list_view is not None
            and obj is list_view.viewport()
            and event.type() == QEvent.Type.Wheel
            and getattr(self, "_view_mode", "") == "icon"
        ):
            bar = list_view.verticalScrollBar()
            if bar is not None and bar.maximum() > bar.minimum():
                pixel = event.pixelDelta().y()
                angle = event.angleDelta().y()
                if pixel:
                    delta = -int(pixel)
                elif angle:
                    step = max(96, list_view.gridSize().height() or 180)
                    delta = -int(angle / 120.0 * step)
                else:
                    delta = 0
                if delta:
                    bar.setValue(max(bar.minimum(), min(bar.maximum(), bar.value() + delta)))
                    event.accept()
                    return True
        # 条目视图：Enter 打开主文件（与 Windows 资源管理器一致）
        if obj in (getattr(self, "table", None), getattr(self, "list_view", None)):
            if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                idx = obj.currentIndex()
                if idx.isValid():
                    if obj is self.table:
                        self._on_item_activated(idx)
                    else:
                        self._on_list_activated(idx)
                    return True
        return super().eventFilter(obj, event)

    def nativeEvent(self, eventType, message):  # noqa: N802
        """Windows 无边框边缘命中测试：左/右/上/下 + 四角可拖拽缩放（DPI 安全的 QCursor.pos）。"""
        if sys.platform == "win32" and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0084 and not self._is_maximized():  # WM_NCHITTEST
                    pos = self.mapFromGlobal(QCursor.pos())
                    b = 8
                    left = pos.x() < b
                    right = pos.x() >= self.width() - b
                    top = pos.y() < b
                    bottom = pos.y() >= self.height() - b
                    ht = 0
                    if top and left:
                        ht = 13  # HTTOPLEFT
                    elif top and right:
                        ht = 14  # HTTOPRIGHT
                    elif bottom and left:
                        ht = 16  # HTBOTTOMLEFT
                    elif bottom and right:
                        ht = 17  # HTBOTTOMRIGHT
                    elif left:
                        ht = 10  # HTLEFT
                    elif right:
                        ht = 11  # HTRIGHT
                    elif top:
                        ht = 12  # HTTOP
                    elif bottom:
                        ht = 15  # HTBOTTOM
                    if ht:
                        return True, ht
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "btn_win_max"):
            if self.isMaximized() or self.isFullScreen():
                self._frameless_maximized = False
            self._update_max_button()
            self._apply_window_corners()

    def _update_view_button_icons(self) -> None:
        btn = getattr(self, "btn_view_mode", None)
        if btn is None:
            return
        t = tokens(getattr(self.config, "theme", None))
        mode = self._view_mode if self._view_mode in VIEW_MODES else "detail"
        idx = VIEW_MODES.index(mode)
        nxt = VIEW_MODES[(idx + 1) % len(VIEW_MODES)]
        btn.setIcon(AppIcons.get(VIEW_MODE_ICONS[mode], t["ink"]))
        btn.setText("")
        btn.setToolTip(
            f"当前：{VIEW_MODE_LABELS[mode]}视图\n"
            f"点击切换到：{VIEW_MODE_LABELS[nxt]}视图（Ctrl+1 图标 / Ctrl+3 详细）"
        )

    def _cycle_view_mode(self) -> None:
        """单按钮循环切换视图：图标 → 列表 → 详细 → 图标。"""
        if self._view_mode not in VIEW_MODES:
            self._set_view_mode(VIEW_MODES[0])
            return
        nxt = VIEW_MODES[(VIEW_MODES.index(self._view_mode) + 1) % len(VIEW_MODES)]
        self._set_view_mode(nxt)


    # ---------------------------------------------------------- shortcuts
    def _shortcut_action(
        self,
        text: str,
        shortcut: str | None,
        slot,
        *,
        checkable: bool = False,
        icon: QIcon | None = None,
        checked: bool = False,
    ) -> QAction:
        act = QAction(text, self)
        if icon is not None:
            act.setIcon(icon)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        if checkable:
            act.setCheckable(True)
            act.setChecked(checked)
        act.triggered.connect(slot)
        self.addAction(act)
        return act

    def _build_menu(self) -> None:
        """顶部菜单栏已收进左侧轨道；此处只创建窗口级快捷键动作，不显示菜单栏。"""
        ink = tokens(getattr(self.config, "theme", None))["ink"]
        self._view_action_group = QActionGroup(self)
        self._view_action_group.setExclusive(True)
        self._view_actions: dict[str, QAction] = {}
        for mode, text, shortcut, icon_name in (
            ("icon", "图标视图", "Ctrl+1", "grid"),
            ("detail", "详细视图", "Ctrl+3", "detail"),
        ):
            act = QAction(AppIcons.get(icon_name, ink), text, self)
            act.setCheckable(True)
            act.setChecked(mode == self._view_mode)
            act.setShortcut(QKeySequence(shortcut))
            act.triggered.connect(lambda _checked=False, m=mode: self._set_view_mode(m))
            self._view_action_group.addAction(act)
            self.addAction(act)
            self._view_actions[mode] = act

        self.act_edit = QAction(AppIcons.get("edit", ink), "编辑 / 整理…", self)
        self.act_edit.setShortcut(QKeySequence("Ctrl+E"))
        self.act_edit.triggered.connect(self._edit_selected)
        self.addAction(self.act_edit)

        self.act_batch = QAction(AppIcons.get("edit", ink), "批量编辑…", self)
        self.act_batch.triggered.connect(self._batch_edit_selected)
        self.addAction(self.act_batch)

        self.act_merge = QAction(AppIcons.get("merge", ink), "合并所选…", self)
        self.act_merge.triggered.connect(self._merge_selected)
        self.addAction(self.act_merge)

        self.act_delete = QAction(AppIcons.get("trash", ink), "删除条目…", self)
        self.act_delete.setShortcut(QKeySequence("Delete"))
        self.act_delete.triggered.connect(self._delete_selected)
        self.addAction(self.act_delete)

        self.act_settings = QAction(AppIcons.get("settings", ink), "设置中心…", self)
        self.act_settings.setShortcut(QKeySequence("Ctrl+,"))
        self.act_settings.triggered.connect(lambda: self._open_settings("general"))
        self.addAction(self.act_settings)

        self._sidebar_action = QAction("左侧入口栏（固定展开）", self)
        self._sidebar_action.setCheckable(True)
        self._sidebar_action.setChecked(True)
        self._sidebar_action.setEnabled(False)
        self._sidebar_action.triggered.connect(self._toggle_sidebar)
        self.addAction(self._sidebar_action)

        self._shortcut_action("导入文件…", "Ctrl+O", self.import_files, icon=AppIcons.get("plus", ink))
        self._shortcut_action("导入文件夹…", "Ctrl+Shift+O", self.import_folder, icon=AppIcons.get("folder", ink))
        self._shortcut_action("刷新", "F5", self.refresh, icon=AppIcons.get("refresh", ink))
        self._shortcut_action("搜索", "Ctrl+F", self._focus_search, icon=AppIcons.get("search", ink))
        self._shortcut_action("全选", "Ctrl+A", self._select_all_rows)
        self._shortcut_action("取消选择", "Ctrl+Shift+A", self._clear_selection)
        self.act_favorite = self._shortcut_action("收藏", "Ctrl+D", self._toggle_favorite_selected)
        self._shortcut_action("退出 DSLB", "Ctrl+Q", self._quit_from_tray)
        self._shortcut_action("设置中心", None, lambda: self._open_settings("general"))


    # ----------------------------------------------------------- menu helpers
    def _focus_search(self) -> None:
        if not getattr(self, "_search_expanded", False):
            self._expand_search(focus=True, reason=Qt.FocusReason.ShortcutFocusReason)
        else:
            self.search_box.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.search_box.selectAll()

    # -------------------------------------------- 0.53 collapsible search
    SEARCH_BOX_WIDTH = 280

    def _search_box_has_activity(self) -> bool:
        box = getattr(self, "search_box", None)
        return bool(getattr(self, "_search_expanded", False) or (box is not None and box.text().strip()))

    def _refresh_search_toggle_icon(self) -> None:
        btn = getattr(self, "btn_search", None)
        if btn is None:
            return
        t = tokens(getattr(self, "config", None).theme if getattr(self, "config", None) is not None else None)
        active = self._search_box_has_activity()
        btn.setProperty("active", active)
        btn.style().unpolish(btn)
        btn.style().polish(btn)
        btn.setIcon(AppIcons.get("search", t["accent"] if active else t["ink_2"]))
        box = getattr(self, "search_box", None)
        text = box.text().strip() if box is not None else ""
        if getattr(self, "_search_expanded", False):
            btn.setToolTip("收起搜索（Esc）" + (f"；当前关键词：{text[:18]}" if text else ""))
        else:
            btn.setToolTip("搜索（Ctrl+F）" + (f"；当前关键词：{text[:18]}" if text else ""))

    def _stop_search_anim(self) -> None:
        anim = getattr(self, "_search_anim", None)
        self._search_anim = None
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass

    def _toggle_search_box(self) -> None:
        if getattr(self, "_search_expanded", False):
            self._collapse_search()
        else:
            self._expand_search()

    def _expand_search(self, focus: bool = True, reason: Qt.FocusReason = Qt.FocusReason.OtherFocusReason) -> None:
        box = getattr(self, "search_box", None)
        if box is None:
            return
        self._stop_search_anim()
        self._search_expanded = True
        box.show()
        target = int(self.SEARCH_BOX_WIDTH)
        if self._music_animations_enabled():
            box.setMinimumWidth(0)
            box.setMaximumWidth(0)
            anim = QPropertyAnimation(box, b"maximumWidth", self)
            anim.setDuration(220)
            anim.setStartValue(0)
            anim.setEndValue(target)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda a=anim: self._finish_search_expand(a, target))
            self._search_anim = anim
            anim.start()
        else:
            box.setMinimumWidth(target)
            box.setMaximumWidth(target)
        if focus:
            box.setFocus(reason)
        self._refresh_search_toggle_icon()

    def _finish_search_expand(self, anim, target: int) -> None:
        if getattr(self, "_search_anim", None) is not anim:
            return
        self._search_anim = None
        box = getattr(self, "search_box", None)
        if box is not None and getattr(self, "_search_expanded", False):
            box.setMinimumWidth(int(target))
            box.setMaximumWidth(int(target))
        try:
            anim.deleteLater()
        except RuntimeError:
            pass

    def _collapse_search(self, clear: bool = False) -> None:
        box = getattr(self, "search_box", None)
        if box is None:
            return
        self._stop_search_anim()
        self._close_tag_search_popup()
        self._search_expanded = False
        if clear:
            box.clear()
        box.setMinimumWidth(0)
        if self._music_animations_enabled() and box.isVisible():
            start = max(1, int(box.width()))
            box.setMaximumWidth(start)
            anim = QPropertyAnimation(box, b"maximumWidth", self)
            anim.setDuration(180)
            anim.setStartValue(start)
            anim.setEndValue(0)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.finished.connect(lambda a=anim: self._finish_search_collapse(a))
            self._search_anim = anim
            anim.start()
        else:
            box.setMaximumWidth(0)
            box.hide()
        self._refresh_search_toggle_icon()

    def _finish_search_collapse(self, anim) -> None:
        if getattr(self, "_search_anim", None) is not anim:
            return
        self._search_anim = None
        box = getattr(self, "search_box", None)
        if box is not None and not getattr(self, "_search_expanded", False):
            box.setMinimumWidth(0)
            box.setMaximumWidth(0)
            box.hide()
        try:
            anim.deleteLater()
        except RuntimeError:
            pass

    def _select_all_rows(self) -> None:
        self._view_for_mode().selectAll()

    def _clear_selection(self) -> None:
        view = self._view_for_mode()
        sm = view.selectionModel()
        if sm is not None:
            sm.clearSelection()
        self._update_action_state()

    def _toggle_favorite_selected(self) -> None:
        """收藏/取消收藏所选（Ctrl+D 或右键）；不改 updated_at，不移动文件。"""
        rows = self._selected_rows()
        ids = [str(r.get("id")) for r in rows if r.get("id")]
        if not ids:
            return
        target = not all(bool(int(r.get("favorite") or 0)) for r in rows)
        try:
            changed = self.vault.catalog.set_items_favorite(ids, target)
        except Exception as exc:
            QMessageBox.warning(self, "收藏失败", f"无法更新收藏状态：\n{exc}")
            return
        self.refresh()
        self._select_item_ids(ids)
        self._update_action_state()
        self.statusBar().showMessage(
            f"已{'收藏' if target else '取消收藏'} {changed} 项（仅库内标记）", 4000
        )

    def _clear_item_progress(self, item_id: str) -> None:
        """右键「移除继续播放（清空播放进度）」：删除条目全部进度行，刷新后从继续视图消失。"""
        try:
            self.vault.catalog.clear_progress(item_id)
        except Exception as exc:
            QMessageBox.warning(self, "清空播放进度失败", f"无法清空播放进度：\n{exc}")
            return
        self.refresh()
        self._show_toast("已移除继续播放")

    def _mark_item_finished(self, item_id: str) -> None:
        """右键「标记已看完」：finished=1、percent=100，从继续视图移除并进入已看完筛选。"""
        try:
            self.vault.catalog.mark_item_finished(item_id)
        except Exception as exc:
            QMessageBox.warning(self, "标记已看完失败", f"无法标记已看完：\n{exc}")
            return
        self.refresh()
        self._show_toast("已标记为已看完")

    def _toggle_sidebar(self, checked: bool) -> None:
        # 0.51.1：取消左轨缩小，快捷键/旧入口不再改变左轨宽度。
        self._set_rail_expanded(True, persist=False)

    def _show_toast(self, text: str, duration: int = 2400) -> None:
        try:
            show_toast(self, text, duration)
        except Exception:
            pass

    def _open_metadata_scrape(
        self, item_ids: list[str] | None = None, *, auto_match: bool = False
    ) -> None:
        """在主窗口内容区打开元数据与封面页；不再弹独立窗口。"""
        ids = [str(iid) for iid in item_ids if str(iid)] if item_ids is not None else None
        page = self._ensure_metadata_page(item_ids=ids, auto_match=auto_match)
        if page is None:
            return
        self._show_workspace("metadata")

    def _ensure_metadata_page(self, *, item_ids: list[str] | None = None, auto_match: bool = False):
        if self._metadata_page is not None and item_ids is None:
            return self._metadata_page
        if self._metadata_page is not None:
            old = self._metadata_page
            if callable(getattr(old, "is_busy", None)) and old.is_busy():
                # 刮削/应用 worker 的 parent 是当前页面；忙时删除旧页会连带销毁运行中的
                # QThread 并让 Qt abort。保留页面继续显示进行中的任务，完成后再切换。
                self._show_toast("元数据任务进行中，完成后再切换条目")
                return old
            self._workspace_stack.removeWidget(old)
            old.deleteLater()
            self._metadata_page = None
        try:
            page = MetadataScrapeDialog(
                self.vault.catalog,
                self.vault.root,
                self._workspace_stack,
                item_ids=item_ids,
                auto_match=auto_match,
                focus_pending=bool(item_ids) and not auto_match,
                embedded=True,
            )
        except Exception as exc:
            self._show_toast(f"无法打开元数据刮削：{str(exc)[:80]}")
            return None
        if hasattr(page, "changed"):
            page.changed.connect(self._on_metadata_changed)
        self._workspace_stack.addWidget(page)
        self._metadata_page = page
        return page

    def _on_metadata_changed(self, changed_ids: list) -> None:
        changed = [str(iid) for iid in (changed_ids or []) if str(iid)]
        if not changed:
            return
        for iid in changed:
            self._forget_item_icon(iid)
        self.refresh()
        self._show_toast(f"已更新 {len(changed)} 项元数据/封面")

    def _ensure_downloader_runtime(self):
        """0.55：主窗口与设置中心共用同一个 Downloader Runtime，数据固定在 <Vault>/.vault/downloader。"""
        runtime = getattr(self, "_downloader_runtime", None)
        if runtime is not None:
            return runtime
        try:
            from dslb_downloader.core.paths import AppPaths, migrate_legacy_home
            from dslb_downloader.ui.runtime import Runtime

            app = QApplication.instance()
            # 真实桌面首次启动时把旧 %LOCALAPPDATA%\\DSLB-Downloader 数据迁入库内；
            # 离屏测试/设置了 DSLB_DOWNLOADER_HOME 的隔离实例不触碰真实旧数据。
            if (
                app is not None
                and app.platformName() != "offscreen"
                and not os.environ.get("DSLB_DOWNLOADER_HOME")
            ):
                try:
                    migrate_legacy_home(self.vault.root)
                except Exception:
                    pass
            runtime = Runtime(paths=AppPaths.for_vault(self.vault.root))
            runtime._embed_mode = True
            runtime.theme = self.config.theme
            self._downloader_runtime = runtime
        except Exception as exc:
            self._show_toast(f"内置下载模块启动失败：{str(exc)[:80]}")
            return None
        return runtime

    def _ensure_downloader_page(self):
        """懒创建内置 Downloader 工作区（无自己的侧栏/品牌头，跟随 DSLB 主题）。"""
        page = getattr(self, "_downloader_page", None)
        if page is not None:
            return page
        try:
            from .downloader_module import DownloaderModule

            runtime = self._ensure_downloader_runtime()
            if runtime is None:
                return None
            page = DownloaderModule(
                str(self.vault.db_path),
                self.vault.root,
                self._workspace_stack,
                runtime=runtime,
                theme=self.config.theme,
            )
        except Exception as exc:
            self._show_toast(f"内置下载模块启动失败：{str(exc)[:80]}")
            return None
        self._workspace_stack.addWidget(page)
        if hasattr(page, "items_imported"):
            page.items_imported.connect(self._on_downloader_items_imported)
        if hasattr(page, "library_items_removed"):
            page.library_items_removed.connect(self._on_downloader_items_imported)
        if hasattr(page, "open_resource_sites_requested"):
            page.open_resource_sites_requested.connect(lambda: self._open_settings("resource_sites"))
        if hasattr(page, "set_toast_handler"):
            page.set_toast_handler(lambda text, tone="info": self._show_toast(text))
        self._downloader_page = page
        self._apply_background()
        return page

    def start_downloader_background(self) -> None:
        """生产入口可在窗口显示后调用：启动内置 Downloader 的订阅/自动入库定时器。"""
        try:
            page = self._ensure_downloader_page()
            if page is not None and hasattr(page, "check_feed_on_startup"):
                page.check_feed_on_startup()
            if page is not None and hasattr(page, "refresh_current"):
                page.refresh_current()
        except Exception:
            pass

    def _open_downloader_module(self) -> None:
        # 刮削任务跑在元数据页自己的 QThread 里；切到下载页只是隐藏该页，不销毁线程，
        # 也不能把通用忙碌锁当成导航锁复用。导出/转移/导入等其他忙碌条件仍然拦截。
        if not self._ensure_idle(check_scrape=False):
            return
        page = self._ensure_downloader_page()
        if page is None:
            return
        self._show_workspace("downloader")
        if hasattr(page, "refresh_current"):
            page.refresh_current()

    def _remember_library_scope(self) -> None:
        if hasattr(self, "sidebar") and self.sidebar.currentRow() >= 0:
            self._saved_sidebar_row = self.sidebar.currentRow()
        if hasattr(self, "smart_sidebar") and self.smart_sidebar.currentRow() >= 0:
            self._saved_smart_row = self.smart_sidebar.currentRow()

    def _clear_library_scope_selection(self) -> None:
        for view in (getattr(self, "sidebar", None), getattr(self, "smart_sidebar", None)):
            if view is None:
                continue
            view.blockSignals(True)
            try:
                view.setCurrentRow(-1)
                view.clearSelection()
            finally:
                view.blockSignals(False)

    def _restore_library_scope_selection(self) -> None:
        if not hasattr(self, "sidebar"):
            return
        if self.sidebar.currentRow() < 0 and self.smart_sidebar.currentRow() < 0:
            if self._saved_smart_row >= 0:
                self.smart_sidebar.blockSignals(True)
                self.smart_sidebar.setCurrentRow(self._saved_smart_row)
                self.smart_sidebar.blockSignals(False)
                self.sidebar.blockSignals(True)
                self.sidebar.setCurrentRow(-1)
                self.sidebar.clearSelection()
                self.sidebar.blockSignals(False)
            else:
                self.sidebar.blockSignals(True)
                self.sidebar.setCurrentRow(max(0, int(self._saved_sidebar_row)))
                self.sidebar.blockSignals(False)
                self.smart_sidebar.blockSignals(True)
                self.smart_sidebar.setCurrentRow(-1)
                self.smart_sidebar.clearSelection()
                self.smart_sidebar.blockSignals(False)

    def _set_active_rail(self, key: str | None) -> None:
        group = getattr(self, "_rail_button_group", None)
        if group is not None:
            group.setExclusive(False)
        for name, btn in getattr(self, "_rail_buttons", {}).items():
            if btn.isHidden() or not btn.isCheckable():
                continue
            btn.blockSignals(True)
            btn.setChecked(name == key)
            btn.blockSignals(False)
        if group is not None:
            group.setExclusive(True)
        self._refresh_rail_icons()

    def _show_workspace(self, key: str) -> None:
        if key == "library":
            self._show_library_page()
            return
        page = None
        rail_key = None
        if key == "downloader":
            page = self._downloader_page
            rail_key = "下载与订阅"
        elif key == "metadata":
            page = self._metadata_page
            rail_key = "元数据与工具"
        elif key == "settings":
            page = self._settings_page
            rail_key = "设置中心"
        if page is None:
            return
        self._remember_library_scope()
        self._clear_library_scope_selection()
        self._workspace_stack.setCurrentWidget(page)
        self._current_workspace = key
        self._downloader_visible = key == "downloader"
        self._set_active_rail(rail_key)

    def _show_library_page(self) -> None:
        if getattr(self, "_current_workspace", "library") == "library" and self._library_page.isVisible():
            return
        library_changed = self._consume_settings_library_changes()
        self._current_workspace = "library"
        self._downloader_visible = False
        self._workspace_stack.setCurrentWidget(self._library_page)
        self._restore_library_scope_selection()
        self._set_active_rail(None)
        self._schedule_viewport_icons()
        if library_changed:
            self.refresh()

    def _on_downloader_items_imported(self, item_ids: list) -> None:
        ids = [str(i) for i in (item_ids or []) if str(i)]
        if not ids:
            return
        self.refresh()

    def _shutdown_downloader(self) -> None:
        page = getattr(self, "_downloader_page", None)
        if page is not None and hasattr(page, "shutdown"):
            try:
                page.shutdown()
            except Exception:
                pass
        runtime = getattr(self, "_downloader_runtime", None)
        if runtime is not None and not self._downloader_import_busy():
            try:
                runtime.shutdown()
            except Exception:
                pass

    def _show_help(self) -> None:
        dialog = AboutDialog(self)
        dialog.exec()

    def _open_settings(self, page: str = "general") -> None:
        page_widget = self._ensure_settings_page()
        if page_widget is None:
            return
        if hasattr(page_widget, "sync_config"):
            page_widget.sync_config(self.config)
        self._show_workspace("settings")
        page_widget.set_page(page)
        if self._consume_settings_library_changes():
            self.refresh()

    def _consume_settings_library_changes(self) -> bool:
        """设置里的分类/库体检/缩略图清理等改动：回到资料库或再次应用配置前统一刷新。"""
        page = self._settings_page
        if page is None or not getattr(page, "library_changed", False):
            return False
        page.library_changed = False
        self._reload_categories()
        self._icon_cache.clear()
        return True

    def _ensure_settings_page(self):
        if self._settings_page is not None:
            return self._settings_page
        try:
            page = SettingsDialog(
                self.vault,
                self.config,
                self._thumbs,
                parent=self._workspace_stack,
                embedded=True,
                downloader_runtime=self._ensure_downloader_runtime(),
            )
        except Exception as exc:
            self._show_toast(f"无法打开设置：{str(exc)[:80]}")
            return None
        if hasattr(page, "config_changed"):
            page.config_changed.connect(self._apply_embedded_settings_config)
        if hasattr(page, "toast_requested"):
            page.toast_requested.connect(self._show_toast)
        self._workspace_stack.addWidget(page)
        self._settings_page = page
        return page

    def _apply_embedded_settings_config(self, cfg: AppConfig) -> None:
        previous = self.config
        library_changed = self._consume_settings_library_changes()
        self.config = AppConfig(**cfg.__dict__)
        self._apply_config_from_settings(toast=False, previous=previous)
        if library_changed:
            self.refresh()

    def _theme_transition_pixmap(self):
        app = QApplication.instance()
        if app is None or app.platformName() == "offscreen" or not self.isVisible():
            return None
        central = getattr(self, "_central", None)
        if central is None or not central.isVisible():
            return None
        try:
            return central.grab()
        except Exception:
            return None

    def _begin_theme_transition(self, pixmap):
        """先盖住旧界面截图，让主题重刷在遮罩下完成，再淡出到新主题。"""
        if pixmap is None or pixmap.isNull() or not hasattr(self, "_central"):
            return None
        try:
            old = getattr(self, "_theme_transition_overlay", None)
            if old is not None:
                try:
                    old.deleteLater()
                except RuntimeError:
                    pass
            overlay = QLabel(self._central)
            overlay.setPixmap(pixmap)
            overlay.setGeometry(self._central.rect())
            overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            overlay.setStyleSheet("background: transparent; border: none;")
            effect = QGraphicsOpacityEffect(overlay)
            effect.setOpacity(1.0)
            overlay.setGraphicsEffect(effect)
            overlay.show()
            overlay.raise_()
            anim = QPropertyAnimation(effect, b"opacity", overlay)
            anim.setDuration(200)
            anim.setStartValue(1.0)
            anim.setEndValue(0.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)

            def _done() -> None:
                try:
                    overlay.hide()
                    overlay.deleteLater()
                except RuntimeError:
                    pass
                if getattr(self, "_theme_transition_overlay", None) is overlay:
                    self._theme_transition_overlay = None

            anim.finished.connect(_done)
            overlay._theme_fade_anim = anim
            self._theme_transition_overlay = overlay
            return overlay, effect, anim
        except Exception:
            return None

    def _start_theme_transition_fade(self, state) -> None:
        if not state:
            return
        overlay, _effect, anim = state
        try:
            overlay.raise_()
            anim.start()
        except Exception:
            pass

    def _play_theme_transition(self, pixmap) -> None:
        self._start_theme_transition_fade(self._begin_theme_transition(pixmap))

    def _apply_config_from_settings(
        self, *, toast: bool = True, previous: AppConfig | None = None
    ) -> None:
        app = QApplication.instance()

        def changed(key: str) -> bool:
            return previous is None or getattr(previous, key, None) != getattr(self.config, key, None)

        theme_changed = changed("theme")
        if theme_changed:
            pixmap = self._theme_transition_pixmap()
            transition = self._begin_theme_transition(pixmap)
            if app is not None and app.property("dslb_theme") != self.config.theme:
                apply_theme(app, self.config.theme)
            self._refresh_theme_assets()
            if self._settings_page is not None and hasattr(self._settings_page, "set_downloader_theme"):
                self._settings_page.set_downloader_theme(self.config.theme)
            self._start_theme_transition_fade(transition)
        elif any(changed(k) for k in ("background_image", "background_opacity")):
            # 背景图设置只重画底层画布与本地 QSS，不切页、不刷新资料库
            self._apply_background()
        if changed("show_sidebar"):
            self._set_rail_expanded(bool(self.config.show_sidebar), persist=False)
        if changed("icon_size"):
            # 图标大小只更新网格几何，设置页保持当前页面；离开设置回资料库时已生效
            self._configure_list_view()
            try:
                self.list_view.viewport().update()
            except Exception:
                pass
        if changed("default_view"):
            self._set_view_mode(self.config.default_view)
        if changed("auto_thumbnails"):
            self.refresh()
        if previous is None:
            self._refresh_theme_assets()
            self._set_rail_expanded(bool(self.config.show_sidebar), persist=False)
            self._set_view_mode(self.config.default_view)
            self.refresh()
        if previous is None or changed("trash_retention_days") or changed("trash_max_mb"):
            pruned = self._prune_trash_by_policy()
            if pruned.get("count"):
                self.statusBar().showMessage(
                    f"清理回收站 {pruned['count']} 个条目（释放 {format_size(int(pruned.get('freed_bytes') or 0))}）",
                    10000,
                )
        if toast:
            self._show_toast("设置已保存并生效")

    def _make_tray_icon(self) -> QIcon:
        """托盘图标：蓝色切角 DS 标（随当前主题取色），16–64 多尺寸。"""
        icon = QIcon()
        for size in (16, 20, 24, 32, 48, 64):
            icon.addPixmap(brand_pixmap(size, getattr(self.config, "theme", None)))
        return icon

    def _build_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = None
            return
        self.tray = QSystemTrayIcon(self._make_tray_icon(), self)
        menu = QMenu(self)
        header = menu.addAction(APP_NAME)
        header.setEnabled(False)
        menu.addSeparator()
        act_show = QAction("显示主窗口", self)
        act_show.triggered.connect(self._show_from_tray)
        act_settings = QAction("设置…", self)
        act_settings.triggered.connect(lambda: (self._show_from_tray(), self._open_settings("general")))
        act_quit = QAction("退出 DSLB", self)
        act_quit.triggered.connect(self._quit_from_tray)
        menu.addAction(act_show)
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_quit)
        self._tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.setToolTip(f"{APP_NAME} — 本地内容库")
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()
        app = QApplication.instance()
        if app is not None:
            app.setQuitOnLastWindowClosed(False)

    # ---------------------------------------------------------------- helpers
    def _current_kind(self) -> str | None:
        item = self.sidebar.currentItem()
        if item is None:
            return None
        kind = item.data(Qt.ItemDataRole.UserRole)
        return str(kind) if kind else None

    def _update_smart_counts(self, stats: dict) -> None:
        if not hasattr(self, "smart_sidebar"):
            return
        try:
            continue_count = self.vault.catalog.count_items(
                progress="in_progress", continue_only=True
            )
            favorite_count = self.vault.catalog.count_items(favorite=True)
        except Exception:
            continue_count = favorite_count = 0
        values = {
            SMART_VIEW_CONTINUE: continue_count,
            SMART_VIEW_RECENT: int(stats.get("items") or 0),
            SMART_VIEW_FAVORITES: favorite_count,
        }
        for row in range(self.smart_sidebar.count()):
            item = self.smart_sidebar.item(row)
            key = item.data(Qt.ItemDataRole.UserRole)
            item.setData(ROLE_COUNT, values.get(str(key), 0))

    # ------------------------------------------------ 0.30 主体库范围/筛选/排序
    def _lock_sort(self) -> bool:
        return self._smart_view in (SMART_VIEW_CONTINUE, SMART_VIEW_RECENT)

    def _effective_favorite(self) -> bool | None:
        if self._smart_view == SMART_VIEW_FAVORITES:
            return True
        return True if self._filter_favorite else None

    def _effective_progress(self) -> str | None:
        if self._smart_view == SMART_VIEW_CONTINUE:
            return "in_progress"
        prog = self._filter_progress
        return prog if prog in ("in_progress", "finished", "unstarted") else None

    def _effective_sort(self) -> tuple[str, bool]:
        if self._smart_view == SMART_VIEW_CONTINUE:
            return "last_played", True
        if self._smart_view == SMART_VIEW_RECENT:
            return "created_at", True
        key = getattr(self.config, "library_sort", "created_at")
        if key not in LIBRARY_SORT_KEYS:
            key = "created_at"
        return key, bool(getattr(self.config, "library_sort_desc", True))

    def _persist_library_prefs(self) -> None:
        if not self._persist_config:
            return
        try:
            save_config(self.config)
        except Exception as exc:
            self.statusBar().showMessage(f"保存排序偏好失败：{exc}", 8000)

    def _sync_sort_controls(self) -> None:
        if not hasattr(self, "sort_combo"):
            return
        key, desc = self._effective_sort()
        locked = self._lock_sort()
        self._syncing_sort = True
        try:
            idx = self.sort_combo.findData(key)
            if idx >= 0:
                self.sort_combo.setCurrentIndex(idx)
            self.sort_combo.setEnabled(not locked)
            self.btn_sort_order.setEnabled(not locked)
            self.btn_sort_order.setText("")
            self.btn_sort_order.setProperty("desc", bool(desc))
            self.btn_sort_order.style().unpolish(self.btn_sort_order)
            self.btn_sort_order.style().polish(self.btn_sort_order)
            self._refresh_sort_order_icon(desc)
            if locked:
                label = "最近播放" if key == "last_played" else "入库时间"
                self.btn_sort_order.setToolTip(f"当前智能视图固定按{label}{'从新到旧' if desc else '从旧到新'}排序")
            else:
                self.btn_sort_order.setToolTip(
                    f"当前{'降序' if desc else '升序'}；点击切换为{'升序' if desc else '降序'}"
                )
            if hasattr(self, "btn_sort"):
                sort_label = dict(LIBRARY_SORT_OPTIONS).get(key, "入库时间")
                self.btn_sort.setEnabled(not locked)
                self.btn_sort.setProperty("active", bool(desc != SORT_DEFAULT_DESC.get(key, True)))
                self.btn_sort.style().unpolish(self.btn_sort)
                self.btn_sort.style().polish(self.btn_sort)
                self.btn_sort.setToolTip(
                    f"排序方式：{sort_label}" + ("（当前视图固定）" if locked else "")
                )
            columns = {"title": 0, "size": 3, "creator": 4, "created_at": 6}
            col = columns.get(key)
            header = self.table.horizontalHeader()
            header.setSortIndicatorShown(col is not None)
            if col is not None:
                header.setSortIndicator(
                    col,
                    Qt.SortOrder.DescendingOrder if desc else Qt.SortOrder.AscendingOrder,
                )
        finally:
            self._syncing_sort = False

    def _refresh_sort_order_icon(self, desc: bool | None = None) -> None:
        btn = getattr(self, "btn_sort_order", None)
        if btn is None:
            return
        if desc is None:
            _key, desc = self._effective_sort()
        t = tokens(getattr(self, "config", None).theme if getattr(self, "config", None) is not None else None)
        btn.setIcon(AppIcons.get("sort_down" if desc else "sort_up", t["ink_2"]))

    def _show_sort_menu(self) -> None:
        if self._lock_sort():
            self.statusBar().showMessage("当前智能视图使用固定排序；切回分类或收藏视图可自由排序。", 5000)
            return
        key, _desc = self._effective_sort()
        menu = QMenu(self)
        menu.setObjectName("sortMenu")
        for sort_key, label in LIBRARY_SORT_OPTIONS:
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(sort_key == key)
            act.triggered.connect(
                lambda _checked=False, k=sort_key: self._set_library_sort(k, bool(SORT_DEFAULT_DESC.get(k, True)))
            )
        btn = self.btn_sort
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height() + 4)))

    def _set_library_sort(self, key: str, descending: bool) -> None:
        if key not in LIBRARY_SORT_KEYS:
            return
        old_ids = self._selected_item_ids()
        self.config.library_sort = key
        self.config.library_sort_desc = bool(descending)
        self._persist_library_prefs()
        self.refresh()
        if old_ids:
            self._select_item_ids(old_ids)
            self._update_action_state()

    def _on_sort_key_changed(self, _index: int) -> None:
        if getattr(self, "_syncing_sort", False) or self._lock_sort():
            return
        key = str(self.sort_combo.currentData() or "created_at")
        if key not in LIBRARY_SORT_KEYS:
            return
        self._set_library_sort(key, bool(SORT_DEFAULT_DESC.get(key, True)))

    def _toggle_sort_order(self) -> None:
        if self._lock_sort():
            return
        key = getattr(self.config, "library_sort", "created_at")
        if key not in LIBRARY_SORT_KEYS:
            key = "created_at"
        self._set_library_sort(key, not bool(getattr(self.config, "library_sort_desc", True)))

    def _on_table_header_clicked(self, column: int) -> None:
        if self._lock_sort():
            self.statusBar().showMessage("当前智能视图使用固定排序；切回分类或收藏视图可自由排序。", 5000)
            return
        key = {0: "title", 3: "size", 4: "creator", 6: "created_at"}.get(int(column))
        if key is None:
            return
        current = getattr(self.config, "library_sort", "created_at")
        if current == key:
            self._set_library_sort(key, not bool(getattr(self.config, "library_sort_desc", True)))
        else:
            self._set_library_sort(key, bool(SORT_DEFAULT_DESC.get(key, True)))

    def _on_smart_changed(self, row: int) -> None:
        if getattr(self, "_syncing_scope", False) or row < 0:
            return
        self._saved_smart_row = row
        self._saved_sidebar_row = 0
        item = self.smart_sidebar.item(row)
        if item is None:
            return
        key = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if key not in SMART_VIEW_LABELS:
            return
        if key == self._smart_view:
            # 从设置/下载/元数据页回来时智能视图状态未变，但必须把资料库页切回来
            self._show_library_page()
            return
        self._show_library_page()
        self._smart_view = key
        self._filter_tags = []
        self._filter_favorite = False
        self._filter_progress = None
        self._filter_untagged = False
        self._close_filter_popup()
        self._syncing_scope = True
        try:
            self.sidebar.setCurrentRow(-1)
            self.sidebar.clearSelection()
        finally:
            self._syncing_scope = False
        self.refresh()

    def _remove_smart_view(self) -> None:
        self._smart_view = None
        self._close_filter_popup()
        self._syncing_scope = True
        try:
            self.smart_sidebar.setCurrentRow(-1)
            self.smart_sidebar.clearSelection()
            self.sidebar.setCurrentRow(0)
        finally:
            self._syncing_scope = False
        self.refresh()

    def _close_filter_popup(self) -> None:
        popup = getattr(self, "_filter_popup", None)
        if popup is not None:
            try:
                popup.close()
            except RuntimeError:
                self._filter_popup = None

    def _ensure_filter_popup(self) -> LibraryFilterPopup:
        popup = getattr(self, "_filter_popup", None)
        if popup is None:
            popup = LibraryFilterPopup(self)
            popup.tags_changed.connect(self._on_filter_tags_changed)
            popup.favorite_changed.connect(self._on_filter_favorite_changed)
            popup.progress_changed.connect(self._on_filter_progress_changed)
            popup.reset_requested.connect(self._reset_manual_filters)
            popup.untagged_changed.connect(self._on_filter_untagged_changed)
            popup.manage_requested.connect(self._open_tag_manager_dialog)
            self._filter_popup = popup
        return popup

    def _toggle_filter_panel(self) -> None:
        popup = getattr(self, "_filter_popup", None)
        if popup is not None and popup.isVisible():
            popup.close()
            return
        self._open_filter_panel()

    def _open_filter_panel(self) -> None:
        popup = self._ensure_filter_popup()
        try:
            tags = self.vault.catalog.all_tags()
        except Exception:
            tags = []
        popup.populate(
            tags,
            self._filter_tags,
            favorite=self._filter_favorite,
            progress=self._filter_progress,
            allow_favorite=self._smart_view != SMART_VIEW_FAVORITES,
            allow_progress=self._smart_view != SMART_VIEW_CONTINUE,
            untagged=self._filter_untagged,
        )
        popup.show_below(self.btn_filter)

    def _on_filter_tags_changed(self, tags: list) -> None:
        self._filter_tags = [str(t) for t in (tags or []) if str(t)]
        if self._filter_tags:
            self._filter_untagged = False
        self.refresh()

    def _on_filter_untagged_changed(self, checked: bool) -> None:
        self._filter_untagged = bool(checked)
        if self._filter_untagged:
            self._filter_tags = []
        self.refresh()

    def _on_filter_favorite_changed(self, checked: bool) -> None:
        if self._smart_view == SMART_VIEW_FAVORITES:
            return
        self._filter_favorite = bool(checked)
        self.refresh()

    def _on_filter_progress_changed(self, value) -> None:
        if self._smart_view == SMART_VIEW_CONTINUE:
            return
        progress = str(value) if value in ("in_progress", "finished", "unstarted") else None
        self._filter_progress = progress
        self.refresh()

    def _reset_manual_filters(self) -> None:
        self._filter_tags = []
        self._filter_favorite = False
        self._filter_progress = None
        self._filter_untagged = False
        self.refresh()

    def _remove_filter_tag(self, tag: str) -> None:
        self._filter_tags = [t for t in self._filter_tags if t != tag]
        self.refresh()

    def _remove_filter_chip(self, kind: str, value) -> None:
        if kind == "smart":
            self._remove_smart_view()
        elif kind == "tag":
            self._remove_filter_tag(str(value))
        elif kind == "favorite":
            self._filter_favorite = False
            self.refresh()
        elif kind == "progress":
            self._filter_progress = None
            self.refresh()
        elif kind == "untagged":
            self._filter_untagged = False
            self.refresh()

    def _clear_all_filters(self) -> None:
        had_smart = self._smart_view is not None
        self._smart_view = None
        self._filter_tags = []
        self._filter_favorite = False
        self._filter_progress = None
        self._filter_untagged = False
        self._close_filter_popup()
        self._syncing_scope = True
        try:
            self.smart_sidebar.setCurrentRow(-1)
            self.smart_sidebar.clearSelection()
            if had_smart:
                self.sidebar.setCurrentRow(0)
        finally:
            self._syncing_scope = False
        self.refresh()

    def _update_filter_ui(self) -> None:
        if not hasattr(self, "filter_bar"):
            return
        manual_count = len(self._filter_tags)
        if self._filter_untagged:
            manual_count += 1
        if self._smart_view != SMART_VIEW_FAVORITES and self._filter_favorite:
            manual_count += 1
        if self._smart_view != SMART_VIEW_CONTINUE and self._filter_progress:
            manual_count += 1
        self.btn_filter.setText("")
        t = tokens(getattr(self, "config", None).theme if getattr(self, "config", None) is not None else None)
        self.btn_filter.setIcon(AppIcons.get("filter", t["accent"] if manual_count else t["ink_2"]))
        self.btn_filter.setProperty("active", bool(manual_count))
        self.btn_filter.style().unpolish(self.btn_filter)
        self.btn_filter.style().polish(self.btn_filter)
        self.btn_filter.setToolTip(
            f"筛选（已启用 {manual_count} 项）；点击打开/关闭筛选面板"
            if manual_count
            else "筛选：按标签、收藏与进度；条件显示在内容上方"
        )

        lay = self.filter_chips_layout
        while lay.count():
            child = lay.takeAt(0)
            w = child.widget()
            if w is not None:
                # 立即隐藏并脱离父级，避免 deleteLater 尚未落地时旧 chip 残影叠在新 chip 上。
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._filter_chips = []
        active: list[tuple[str, object, str, str]] = []
        if self._smart_view:
            chip_label = {
                SMART_VIEW_CONTINUE: "继续 · 进行中",
                SMART_VIEW_RECENT: "最近加入",
                SMART_VIEW_FAVORITES: "收藏",
            }.get(self._smart_view, self._smart_view)
            active.append(("smart", self._smart_view, f"{chip_label}  ×", "关闭当前智能视图，回到全部内容"))
        for tag in self._filter_tags:
            active.append(("tag", tag, f"标签：{tag}  ×", f"移除标签条件「{tag}」"))
        if self._filter_untagged:
            active.append(("untagged", True, "未打标签  ×", "移除「未打标签」条件"))
        if self._smart_view != SMART_VIEW_FAVORITES and self._filter_favorite:
            active.append(("favorite", True, "仅收藏  ×", "移除仅收藏条件"))
        if self._smart_view != SMART_VIEW_CONTINUE and self._filter_progress:
            label = PROGRESS_FILTER_LABELS.get(self._filter_progress, self._filter_progress)
            active.append(("progress", self._filter_progress, f"进度：{label}  ×", f"移除进度条件「{label}」"))
        if not active:
            self.filter_bar.hide()
            return
        prefix = QLabel("已启用", self.filter_bar)
        prefix.setObjectName("filterBarLabel")
        lay.addWidget(prefix)
        for kind, value, text, tip in active:
            chip = QPushButton(text, self.filter_bar)
            chip.setObjectName("filterChip")
            chip.setAutoDefault(False)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(tip)
            chip.clicked.connect(
                lambda _checked=False, k=kind, v=value: self._remove_filter_chip(k, v)
            )
            lay.addWidget(chip)
            self._filter_chips.append(chip)
        clear_btn = QPushButton("清空全部", self.filter_bar)
        clear_btn.setObjectName("filterClearBtn")
        clear_btn.setAutoDefault(False)
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.setToolTip("清空全部条件")
        clear_btn.clicked.connect(self._clear_all_filters)
        lay.addWidget(clear_btn)
        lay.addStretch(1)
        self.filter_bar.show()

    def _update_sidebar_counts(self, counts: dict[str, int]) -> None:
        for row in range(self.sidebar.count()):
            item = self.sidebar.item(row)
            kind = item.data(Qt.ItemDataRole.UserRole)
            is_parent = bool(item.data(ROLE_PARENT))
            label = "本地资源库" if is_parent else self._category_labels.get(kind, kind)
            count = counts.get(kind or "all", 0)
            item.setData(ROLE_TITLE, label)
            item.setData(ROLE_COUNT, count)
            item.setText(f"{label}（{count}）")

    def _query_state_now(self) -> dict:
        smart = self._smart_view
        kind = None if smart else self._current_kind()
        sort_key, descending = self._effective_sort()
        return {
            "smart": smart,
            "kind": kind,
            "query": self._search_free_text(),
            "favorite": self._effective_favorite(),
            "progress": self._effective_progress(),
            "tags": list(self._filter_tags),
            "untagged": bool(self._filter_untagged),
            "sort_key": sort_key,
            "descending": descending,
        }

    @staticmethod
    def _list_filter_kwargs(state: dict) -> dict:
        return {
            "kind": state.get("kind"),
            "query": state.get("query") or "",
            "favorite": state.get("favorite"),
            "progress": state.get("progress"),
            "tags": list(state.get("tags") or []),
            "continue_only": state.get("smart") == SMART_VIEW_CONTINUE,
            "untagged": bool(state.get("untagged")),
        }

    def _decorate_items(self, items: list[dict], media_map: dict | None = None) -> None:
        for row in items:
            iid = str(row.get("id") or "")
            row["_media"] = (media_map or {}).get(iid, {})
            row["_kind_label"] = self._category_labels.get(
                str(row.get("kind") or ""), str(row.get("kind") or "")
            )

    def refresh(self) -> None:
        state = self._query_state_now()
        smart = state["smart"]
        kind = state["kind"]
        query = state["query"]
        favorite = state["favorite"]
        progress = state["progress"]
        tags = state["tags"]
        untagged = state["untagged"]
        self._update_progress_visibility()
        filter_kwargs = self._list_filter_kwargs(state)
        if hasattr(self, "music_overlay"):
            self.music_overlay.invalidate_library()
        try:
            total = self.vault.catalog.count_items(**filter_kwargs)
            items = self.vault.catalog.list_items(
                **filter_kwargs,
                sort_by=state["sort_key"], descending=state["descending"],
                limit=LIST_PAGE_SIZE, offset=0,
            )
            counts = self.vault.catalog.counts_by_kind()
            stats = self.vault.catalog.stats()
        except Exception as exc:  # 目录库偶发错误不要炸窗口
            self.statusBar().showMessage(f"读取库失败：{exc}", 8000)
            total, items, counts, stats = 0, [], {}, {"items": 0, "bytes": 0}
        self._last_stats = dict(stats)
        self._query_state = state
        self._loaded_items = list(items)
        self._view_total = int(total)
        self._loading_more = False
        # 图标视图角标：挂载类别名与内部媒体摘要（照片格式/张数、视频集数/时长、音乐格式/曲数）
        try:
            media_map = self.vault.catalog.asset_media_summaries(
                [str(row.get("id") or "") for row in items]
            )
        except Exception:
            media_map = {}
        self._decorate_items(items, media_map)
        icons, pending_icons = self._load_icons(items)
        self.model.set_kind_labels(self._category_labels)
        self.model.set_icons(icons)
        self.model.set_items(items)
        self.list_model.set_kind_labels(self._category_labels)
        self.list_model.set_icons(icons)
        self.list_model.set_items(items)
        self._update_sidebar_counts(counts)
        self._update_smart_counts(stats)
        self._sync_sort_controls()
        self._update_filter_ui()
        if self._view_total > len(items):
            self.list_summary.setText(
                f"已加载 {len(items):02d} / 共 {self._view_total:02d} 条 · "
                f"库内 {stats.get('items', 0):02d} 条 · {format_size(stats.get('bytes', 0))}"
            )
        else:
            self.list_summary.setText(
                f"当前 {len(items):02d} / 库内 {stats.get('items', 0):02d} 条 · {format_size(stats.get('bytes', 0))}"
            )
        self.sidebar_stats.setText(
            f"{stats.get('items', 0):02d} ITEMS · {format_size(stats.get('bytes', 0))}"
        )
        t = tokens(getattr(self.config, "theme", None))
        filtered_scope = bool(smart or tags or favorite is not None or progress is not None or untagged)
        filtered_empty = filtered_scope and int(stats.get("items") or 0) > 0
        if items:
            self.empty_card.hide()
        else:
            self.empty_icon.setPixmap(KindIconFactory.icon(kind or "all").pixmap(88, 88))
            self.empty_icon.hide()
            if query:
                title, desc = "没有找到匹配的内容", "换个关键词，或清空搜索。"
            elif filtered_empty:
                title, desc = "当前视图下没有条目", "调整或清空筛选条件。"
            elif kind:
                title = f"「{self._category_labels.get(kind, kind)}」还是空的"
                desc = "导入文件或文件夹，原件不会移动。"
            else:
                title, desc = "资料库还是空的", "导入文件或文件夹，原件不会移动；重复内容自动跳过。"
            self.empty_label.setText(
                f"<div style='font-size:16px; font-weight:700; color:{t['ink']};'>{title}</div>"
                f"<div style='font-size:13px; color:{t['muted']}; margin-top:6px;'>{desc}</div>"
            )
            self.empty_btn_files.setVisible(not query and not filtered_empty)
            self.empty_btn_folder.setVisible(False)
            self.empty_card.show()
        self._update_views_visibility()
        self._update_action_state()
        # 只把当前视口 + 上下各 3 屏的候选图标交给后台；大库不再全量预热图标
        self._icon_candidates = pending_icons
        self._icon_candidates_set = {
            str(row.get("id"))
            for row in items
            if row.get("id")
            and (
                ("" if str(row.get("cover_rel") or "") == "-" else str(row.get("cover_rel") or ""))
                or self.config.auto_thumbnails
            )
        }
        self._icon_failed_ids.clear()
        self._icon_schedule_timer.stop()
        self._load_viewport_icons()

    def _on_library_scroll(self, *_args) -> None:
        self._schedule_viewport_icons()
        self._maybe_load_more()

    def _maybe_load_more(self) -> None:
        if getattr(self, "_loading_more", False):
            return
        if len(self._loaded_items) >= self._view_total:
            return
        view = self.table if getattr(self, "_view_mode", "detail") == "detail" else self.list_view
        if not view.isVisible():
            return
        bar = view.verticalScrollBar()
        if bar is None or bar.maximum() <= 0:
            return
        page = max(1, bar.pageStep())
        threshold = max(page * 2, 8 if self._view_mode == "detail" else 160)
        if bar.value() >= bar.maximum() - min(bar.maximum(), threshold):
            self._load_more_items()

    def _load_more_items(self) -> int:
        """滚动到底部附近时追加下一页；不重置已有行/选中/滚动。"""
        if getattr(self, "_loading_more", False):
            return 0
        loaded = len(self._loaded_items)
        if loaded <= 0 or loaded >= self._view_total:
            return 0
        state = dict(self._query_state or {})
        if not state:
            return 0
        self._loading_more = True
        try:
            try:
                rows = self.vault.catalog.list_items(
                    **self._list_filter_kwargs(state),
                    sort_by=state["sort_key"], descending=state["descending"],
                    limit=LIST_PAGE_SIZE, offset=loaded,
                )
            except Exception as exc:
                self.statusBar().showMessage(f"加载更多失败：{exc}", 8000)
                return 0
            if not rows:
                self._view_total = loaded
                return 0
            try:
                media_map = self.vault.catalog.asset_media_summaries(
                    [str(row.get("id") or "") for row in rows]
                )
            except Exception:
                media_map = {}
            self._decorate_items(rows, media_map)
            self._loaded_items.extend(rows)
            icons, pending = self._load_icons(rows)
            self.model.set_icons_batch(icons, emit=False)
            self.list_model.set_icons_batch(icons, emit=False)
            self.model.append_items(rows)
            self.list_model.append_items(rows)
            self._icon_candidates.extend(pending)
            self._icon_candidates_set.update(pending)
            stats = self._last_stats or {"items": 0, "bytes": 0}
            if self._view_total > len(self._loaded_items):
                self.list_summary.setText(
                    f"已加载 {len(self._loaded_items):02d} / 共 {self._view_total:02d} 条 · "
                    f"库内 {stats.get('items', 0):02d} 条 · {format_size(stats.get('bytes', 0))}"
                )
            else:
                self.list_summary.setText(
                    f"当前 {len(self._loaded_items):02d} / 库内 {stats.get('items', 0):02d} 条 · "
                    f"{format_size(stats.get('bytes', 0))}"
                )
            self._update_action_state()
            self._schedule_viewport_icons()
            return len(rows)
        finally:
            self._loading_more = False

    def _schedule_viewport_icons(self, *_args) -> None:
        """滚动/切换分类/切换视图/窗口缩放后防抖重算要加载的可见窗口。"""
        timer = getattr(self, "_icon_schedule_timer", None)
        if timer is not None and not getattr(self, "_quitting", False):
            timer.start()

    def _visible_row_span(self) -> tuple[int, int]:
        """稳健获取当前激活视图的首/末可见行号（兼容表格、列表、图标网格的左右空白/网格间距）。

        不能只在 (2,2) 用 indexAt：图标模式左侧留白/网格间隙会让 indexAt 返回无效，
        导致误判 top=0，滚动后仍只加载顶部窗口。这里多点采样 x×y，再用 visualRect 回退校正。
        """
        if self._view_mode == "detail":
            view, model = self.table, self.model
        else:
            view, model = self.list_view, self.list_model
        count = model.rowCount()
        if count <= 0 or not view.isVisible():
            return 0, -1
        vp = view.viewport()
        w, h = max(1, vp.width()), max(1, vp.height())
        rows: set[int] = set()
        ys = [2, max(2, h // 4), max(2, h // 2), max(2, 3 * h // 4), max(2, h - 2)]
        xs = [max(2, int(w * i / 12)) for i in range(1, 12)] + [max(2, w - 6)]
        for y in ys:
            for x in xs:
                idx = view.indexAt(QPoint(min(x, w - 1), min(y, h - 1)))
                if idx.isValid():
                    rows.add(idx.row())
        if rows:
            top, bottom = min(rows), max(rows)
        else:
            # 回退：按滚动条比例估算中心行，扫描附近行的 visualRect 是否落在视口内
            bar = view.verticalScrollBar()
            maxv = max(1, bar.maximum())
            center = int(bar.value() / maxv * max(0, count - 1))
            top, bottom = count, -1
            for r in range(max(0, center - 120), min(count, center + 121)):
                rect = view.visualRect(model.index(r, 0))
                if rect.isValid() and rect.bottom() >= 0 and rect.top() <= h:
                    top = min(top, r)
                    bottom = max(bottom, r)
            if bottom < 0:
                return 0, 0
        # 用 visualRect 对首末行做一次校正，确保不遗漏屏幕边缘半露出的行
        for r in range(max(0, top - 2), top):
            rect = view.visualRect(model.index(r, 0))
            if rect.isValid() and rect.bottom() >= 0 and rect.top() <= h:
                top = r
        for r in range(bottom + 1, min(count, bottom + 3)):
            rect = view.visualRect(model.index(r, 0))
            if rect.isValid() and rect.bottom() >= 0 and rect.top() <= h:
                bottom = r
        return max(0, top), min(count - 1, bottom)

    def _row_range_for_prefetch(self) -> tuple[int, int]:
        """当前激活视图中：可见行上下各扩展 3 个视口（prefetch_pages）的行范围。"""
        model = self.model if self._view_mode == "detail" else self.list_model
        count = model.rowCount()
        if count <= 0:
            return 0, -1
        top, bottom = self._visible_row_span()
        if bottom < top:
            return 0, -1
        visible = bottom - top + 1
        margin = visible * max(0, int(self._icon_prefetch_pages))
        start = max(0, top - margin)
        end = min(count - 1, bottom + margin)
        return start, end

    def _viewport_icon_ids(self) -> list[str]:
        start, end = self._row_range_for_prefetch()
        if end < start:
            return []
        model = self.model if self._view_mode == "detail" else self.list_model
        ids: list[str] = []
        for r in range(start, end + 1):
            row = model.row_at(r)
            if not row:
                continue
            iid = str(row.get("id") or "")
            if not iid or iid in self._icon_cache or iid in self._icon_failed_ids:
                continue
            if iid in self._icon_candidates_set:
                ids.append(iid)
        return ids

    def _load_viewport_icons(self) -> None:
        """只加载视口上下各 3 屏内的图标；滚出窗口的待加载项丢弃，滚入新区域再排队。"""
        if self._quitting:
            return
        ids = self._viewport_icon_ids()
        if not ids:
            return
        worker = self._thumb_worker
        if worker is not None and worker.isRunning():
            worker_ids = set(getattr(worker, "item_ids", ()) or ())
            if set(ids) <= worker_ids and not self._thumb_pending_ids:
                return  # 当前批次已经覆盖所需窗口，继续跑
            self._thumb_pending_ids = ids  # 滚动/切类到新区域：旧窗口剩余项不再需要，优先新窗口
            worker.stop()
            return
        self._thumb_pending_ids = ids
        self._launch_thumbnail_worker()

    def _launch_thumbnail_worker(self) -> None:
        if self._quitting:
            return
        if self._thumb_worker is not None and self._thumb_worker.isRunning():
            return
        ids = [iid for iid in self._thumb_pending_ids if iid not in self._icon_cache]
        self._thumb_pending_ids = []
        if not ids:
            return
        worker = ThumbnailWorker(
            str(self.vault.db_path), str(self.vault.root), ids, self, image_sink=self._thumb_image_sink
        )
        worker.ready.connect(self._on_thumbnail_ready)
        worker.finished.connect(self._on_thumbnail_worker_finished)
        self._thumb_worker = worker
        worker.start()

    def _on_thumbnail_ready(self, batch) -> None:
        """接收后台线程批量交接 (item_id, rel_path, 图像已在 _thumb_image_sink)；转图标并合批刷新。"""
        if isinstance(batch, tuple):
            batch = [batch]
        for item_id, rel_path in batch or []:
            image = self._thumb_image_sink.pop(item_id, None)
            if not rel_path or image is None or image.isNull():
                self._icon_failed_ids.add(item_id)
                continue
            # QImage 已在后台线程解码/缩放，此处仅转 QPixmap/QIcon（每人很快）
            icon = QIcon(QPixmap.fromImage(image))
            self._icon_cache[item_id] = (str(rel_path), icon)
            self._icon_cache.move_to_end(item_id)
            while len(self._icon_cache) > self._icon_cache_max:
                self._icon_cache.popitem(last=False)
            self._icon_update_buffer[item_id] = icon
        if self._icon_update_buffer and not self._icon_flush_timer.isActive():
            self._icon_flush_timer.start()

    def _visible_item_ids(self) -> set[str]:
        """当前真正可见（含上下少量缓冲行）的条目 id；不可见行的图标只需静默进模型，无需重绘。"""
        if self._view_mode == "detail" and self.table.isVisible():
            model = self.model
        elif self.list_view.isVisible():
            model = self.list_model
        else:
            return set()
        if model.rowCount() <= 0:
            return set()
        top, bottom = self._visible_row_span()
        if bottom < top:
            return set()
        top = max(0, top - 4)
        bottom = min(model.rowCount() - 1, bottom + 4)
        out: set[str] = set()
        for r in range(top, bottom + 1):
            row = model.row_at(r)
            if row and row.get("id"):
                out.add(str(row["id"]))
        return out

    def _flush_icon_updates(self) -> None:
        if not self._icon_update_buffer:
            return
        batch = self._icon_update_buffer
        self._icon_update_buffer = {}
        # 全量静默写进两个模型的图标字典（滚动到可见时 data() 直接拿到正确图标）
        self.model.set_icons_batch(batch, emit=False)
        self.list_model.set_icons_batch(batch, emit=False)
        # 只有当前可见行触发一次区间重绘：后台加载 470 张图标不会造成数百次表格重排/卡顿
        visible = self._visible_item_ids()
        if not visible:
            return
        vis_batch = {iid: icon for iid, icon in batch.items() if iid in visible}
        if not vis_batch:
            return
        if self._view_mode == "detail" and self.table.isVisible():
            self.model.set_icons_batch(vis_batch, emit=True)
        elif self.list_view.isVisible():
            self.list_model.set_icons_batch(vis_batch, emit=True)

    def _on_thumbnail_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._thumb_worker:
            self._thumb_worker = None
        if worker is not None:
            worker.deleteLater()
        if not self._quitting and self._thumb_pending_ids:
            self._launch_thumbnail_worker()
        elif not self._quitting:
            self._schedule_viewport_icons()

    def _stop_thumbnail_worker(self) -> None:
        timer = getattr(self, "_icon_schedule_timer", None)
        if timer is not None:
            timer.stop()
        self._thumb_pending_ids = []
        worker = self._thumb_worker
        if worker is not None and worker.isRunning():
            worker.stop()
            # 正在解码的视频/RAW 缩略图可能超过 3 秒；等满 3 秒就清引用会在父对象销毁时
            # 触发 QThread Destroyed while running 的 abort。必须等到线程真正退出。
            while worker.isRunning():
                worker.wait(200)
        self._thumb_worker = None
        self._thumb_image_sink.clear()

    def _load_icons(self, items: list[dict]) -> tuple[dict[str, QIcon], list[str]]:
        """构建当前列表的图标映射：只复用内存缓存/分类兜底图标，绝不在 UI 线程读图。

        返回 (icons, pending_ids)：
        - `_icon_cache[item_id] = (cover_rel, QIcon)`，命中直接复用；主题切换不影响位图缩略图；
        - 有缓存封面但尚未解码、或缺失封面且 auto_thumbnails=True 的条目进入 pending_ids，
          交给后台 ThumbnailWorker 解码/生成后 `_on_thumbnail_ready` 局部替换；
        - 0.31 起旧失败标记 '-' 在 auto_thumbnails=True 时也重新排队生成占位封面；
          未启用自动缩略图且无封面 → 分类兜底图标。
        """
        icons: dict[str, QIcon] = {}
        pending: list[str] = []
        for row in items:
            iid = str(row.get("id") or "")
            kind = str(row.get("kind") or "docs")
            rel = str(row.get("cover_rel") or "")
            if rel == "-":
                rel = ""  # 旧失败标记不再永久封死：自动缩略图开启时生成占位封面
            cached = self._icon_cache.get(iid)
            if not rel and cached is not None:
                # 条目缩略图被失效/重建（改分类/改标题/恢复自动封面）：丢弃旧图标，
                # 否则 _viewport_icon_ids 会因仍在缓存而永远不重新生成新封面。
                self._icon_cache.pop(iid, None)
                cached = None
            if rel and cached is not None and cached[0] == rel:
                self._icon_cache.move_to_end(iid)
                icons[iid] = cached[1]
                continue
            icons[iid] = KindIconFactory.icon(kind)
            if rel or self.config.auto_thumbnails:
                if iid:
                    pending.append(iid)
        return icons, pending

    # ------------------------------------------------------------- view modes
    def _update_progress_visibility(self) -> None:
        """0.32.1：主库日常视图/收藏/最近加入不显示进度；仅「继续观看、阅读、收听」显示。"""
        show = getattr(self, "_smart_view", None) == SMART_VIEW_CONTINUE
        if hasattr(self, "_icon_delegate"):
            self._icon_delegate.show_progress = show
        if hasattr(self, "table"):
            self.table.setColumnHidden(PROGRESS_COLUMN, not show)
        for attr in ("model", "list_model"):
            model = getattr(self, attr, None)
            if model is not None and hasattr(model, "set_show_progress"):
                model.set_show_progress(show)

    def _configure_list_view(self) -> None:
        mode = self._view_mode
        if hasattr(self, "_icon_delegate"):
            self._icon_delegate.icon_mode = mode == "icon"
        self._update_progress_visibility()
        self.list_view.setViewMode(QListView.ViewMode.IconMode)
        self.list_view.setFlow(QListView.Flow.LeftToRight)
        self.list_view.setWrapping(True)
        self.list_view.setUniformItemSizes(False)
        icon_w = clamp_icon_size(getattr(self.config, "icon_size", 176))
        icon_h = max(90, int(round(icon_w * 0.75)))
        self.list_view.setIconSize(QSize(icon_w, icon_h))
        self.list_view.setGridSize(QSize(icon_w + 40, icon_h + 80))
        # 网格尺寸已含图标四周留白；spacing 会额外占用内部宽度，导致整列居中时少排一列。
        self.list_view.setSpacing(0)
        self.list_view.setWordWrap(True)
        self.list_view.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        QTimer.singleShot(0, self._center_list_view_grid)

    def _center_list_view_grid(self) -> None:
        """图标网格按整列块视觉居中：左右边距补偿 QListView 内部右侧余量，避免宽屏列整体偏左。"""
        lv = getattr(self, "list_view", None)
        if lv is None or getattr(self, "_view_mode", "") != "icon" or not lv.isVisible():
            return
        grid_w = int(lv.gridSize().width())
        if grid_w <= 0:
            return
        try:
            viewport_w = int(lv.viewport().width())
        except Exception:
            return
        if viewport_w <= 0:
            return
        current = int(getattr(self, "_list_center_margin", 0))
        left_cur, right_cur = getattr(self, "_list_center_margins", (current, current))
        natural = viewport_w + left_cur + right_cur
        # QListView 内部会为最后一列预留少量余量；固定留 48px 再按列数居中。
        cols = max(1, (natural - 48) // grid_w)
        target_view_w = min(natural, cols * grid_w + 48)
        dead = max(0, target_view_w - cols * grid_w)
        total_margin = natural - target_view_w
        left = (total_margin + dead) // 2
        right = total_margin - left
        if right < 0:
            right = 0
            left = total_margin
        if (left, right) == (left_cur, right_cur):
            return
        self._list_center_margins = (left, right)
        self._list_center_margin = (left + right) // 2
        lv.setViewportMargins(left, 0, right, 0)

    def _update_views_visibility(self) -> None:
        has = self.model.rowCount() > 0
        if not has:
            self.table.hide()
            self.list_view.hide()
            return
        if self._view_mode == "detail":
            self.table.show()
            self.list_view.hide()
            active, active_name = self.table, "table"
        else:
            self.table.hide()
            self.list_view.show()
            active, active_name = self.list_view, "icon"
        if getattr(self, "_active_view_name", None) != active_name:
            self._active_view_name = active_name
            if self.isVisible():
                play_fade_in(active, 110, 0.0)
        if active is self.list_view:
            QTimer.singleShot(0, self._center_list_view_grid)

    def _set_view_mode(self, mode: str) -> None:
        if mode not in VIEW_MODES:
            return
        old_ids = self._selected_item_ids()
        self._view_mode = mode
        act = getattr(self, "_view_actions", {}).get(mode)
        if act is not None and not act.isChecked():
            act.setChecked(True)
        self._update_view_button_icons()
        self._configure_list_view()
        self._update_views_visibility()
        if old_ids:
            self._select_item_ids(old_ids)
        self._update_action_state()
        self._schedule_viewport_icons()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._center_list_view_grid()
        self._schedule_viewport_icons()
        self._position_music_overlay()

    # ------------------------------------------ 0.25 embedded music player
    def _music_overlay_target_rect(self) -> QRect:
        overlay = getattr(self, "music_overlay", None)
        if overlay is None:
            return QRect()
        central = getattr(self, "_central", None)
        bar = getattr(self, "music_bar", None)
        header = getattr(self, "app_header", None)
        if central is None or bar is None or header is None:
            return QRect()
        layout = central.layout()
        if layout is not None:
            layout.activate()
        top = header.geometry().bottom() + 1
        bottom = bar.geometry().top() - 1
        return QRect(0, top, central.width(), max(0, bottom - top + 1))

    def _position_music_overlay(self) -> None:
        overlay = getattr(self, "music_overlay", None)
        if overlay is None or not getattr(self, "_music_expanded", False):
            return
        anim = getattr(self, "_music_expand_anim", None)
        if anim is not None:
            try:
                anim.stop()
            except Exception:
                pass
            self._music_expand_anim = None
        target = self._music_overlay_target_rect()
        if target.isValid():
            overlay.setGeometry(target)

    def _music_animations_enabled(self) -> bool:
        app = QApplication.instance()
        return bool(
            self.isVisible()
            and app is not None
            and app.platformName() != "offscreen"
        )

    def _music_expand_start_rect(self, target: QRect) -> QRect:
        width = max(120, target.width() - 48)
        height = 38
        x = target.left() + (target.width() - width) // 2
        y = max(target.top(), target.bottom() - height + 1)
        return QRect(x, y, width, height)

    def _clear_music_collapse_clone(self) -> None:
        clone = getattr(self, "_music_collapse_clone", None)
        self._music_collapse_clone = None
        self._music_collapse_anims = []
        if clone is not None:
            try:
                clone.hide()
                clone.deleteLater()
            except RuntimeError:
                pass

    def play_music_item(
        self, item_id: str, asset_id: int | None = None, assets: list[dict] | None = None
    ) -> bool:
        """嵌入式音乐播放：加载条目/歌单全部音频到主窗口底栏播放器（不打开独立窗口）。"""
        try:
            all_assets = list(assets) if assets is not None else self.vault.catalog.list_assets(item_id)
            item = self.vault.catalog.get_item(item_id) or {}
            tracks = build_music_tracks(all_assets, self.vault.root, item)
        except Exception as exc:
            QMessageBox.warning(self, "无法播放音乐", f"读取音乐条目失败：\n{exc}")
            return False
        if not tracks:
            return False
        start = 0
        if asset_id is not None:
            for i, t in enumerate(tracks):
                if t.asset.get("id") is not None and int(t.asset["id"]) == int(asset_id):
                    start = i
                    break
        ok = self.music_controller.load_queue(tracks, start, autoplay=True, queue_name=str(item.get("title") or ""))
        if ok:
            cur = self.music_controller.current_track
            name = cur.title if cur is not None else str(item.get("title") or "")
            self.statusBar().showMessage(f"正在播放：{name}", 5000)
        return ok

    def _sync_music_bar_library_hint(self) -> None:
        if hasattr(self, "music_bar") and hasattr(self, "music_overlay"):
            self.music_bar.set_library_state(
                bool(getattr(self, "_music_expanded", False)),
                getattr(self.music_overlay, "_page", None) == getattr(self.music_overlay, "PAGE_LIBRARY", 1),
            )

    def open_music_library(self) -> None:
        """底栏「音乐库」按钮：唯一的展开/收起入口；收起时展开并进入音乐库，展开时收回到底栏。"""
        if not getattr(self, "_music_expanded", False):
            self.expand_music_overlay(page="library")
        else:
            self.collapse_music_overlay()

    def expand_music_overlay(self, page: str | None = None) -> None:
        if self._music_expanded:
            if page:
                self.music_overlay.show_page(page)
            self.music_overlay.raise_()
            self._position_music_overlay()
            self._sync_music_bar_library_hint()
            return
        self._clear_music_collapse_clone()
        self._music_expanded = True
        # 0.53.1 状态栏保持可见：中央区域高度不变，底栏在展开/收起前后的位置与尺寸完全一致。
        self._music_status_was_visible = True
        self.music_overlay.show()
        self.music_bar.set_expanded(True)
        target_page = page or ("now" if self.music_controller.has_queue else "library")
        self.music_overlay.show_page(target_page)
        target = self._music_overlay_target_rect()
        if target.isValid() and self._music_animations_enabled():
            start = self._music_expand_start_rect(target)
            self.music_overlay.setGeometry(start)
            anim = QPropertyAnimation(self.music_overlay, b"geometry", self)
            anim.setDuration(280)
            anim.setStartValue(start)
            anim.setEndValue(target)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda a=anim, t=target: self._finish_music_expand(a, t))
            self._music_expand_anim = anim
            anim.start()
        else:
            self._position_music_overlay()
        self.music_overlay.raise_()
        self.music_overlay.setFocus(Qt.FocusReason.OtherFocusReason)
        self._sync_music_bar_library_hint()

    def _finish_music_expand(self, anim, target: QRect) -> None:
        if getattr(self, "_music_expand_anim", None) is anim:
            self._music_expand_anim = None
        if getattr(self, "_music_expanded", False) and hasattr(self, "music_overlay"):
            try:
                self.music_overlay.setGeometry(target)
                self.music_overlay.raise_()
            except RuntimeError:
                pass

    def collapse_music_overlay(self) -> None:
        if not getattr(self, "_music_expanded", False):
            return
        anim = getattr(self, "_music_expand_anim", None)
        if anim is not None:
            try:
                anim.stop()
            except Exception:
                pass
            self._music_expand_anim = None
        collapse_pixmap = None
        collapse_geom = None
        if self._music_animations_enabled() and self.music_overlay.isVisible():
            try:
                collapse_pixmap = self.music_overlay.grab()
                collapse_geom = self.music_overlay.geometry()
            except Exception:
                collapse_pixmap = None
                collapse_geom = None
        self._music_expanded = False
        self.music_overlay.hide()
        self.music_bar.set_expanded(False)
        layout = self._central.layout() if hasattr(self, "_central") else None
        if layout is not None:
            layout.activate()
        self._sync_music_bar_library_hint()
        if collapse_pixmap is not None and collapse_geom is not None:
            self._start_music_collapse_clone(collapse_pixmap, collapse_geom)
        self.statusBar().showMessage("已收起音乐播放器 · 底栏继续控制播放", 3000)

    def _start_music_collapse_clone(self, pixmap: QPixmap, geom: QRect) -> None:
        self._clear_music_collapse_clone()
        try:
            clone = QLabel(self._central)
            clone.setObjectName("musicCollapseClone")
            clone.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            clone.setPixmap(pixmap)
            clone.setGeometry(geom)
            effect = QGraphicsOpacityEffect(clone)
            effect.setOpacity(1.0)
            clone.setGraphicsEffect(effect)
            clone.show()
            clone.raise_()
            target = QRect(
                geom.left() + 24,
                max(geom.top(), geom.bottom() - 34),
                max(80, geom.width() - 48),
                34,
            )
            pos_anim = QPropertyAnimation(clone, b"geometry", self)
            pos_anim.setDuration(220)
            pos_anim.setStartValue(geom)
            pos_anim.setEndValue(target)
            pos_anim.setEasingCurve(QEasingCurve.Type.InCubic)
            fade_anim = QPropertyAnimation(effect, b"opacity", self)
            fade_anim.setDuration(200)
            fade_anim.setStartValue(1.0)
            fade_anim.setEndValue(0.0)
            fade_anim.setEasingCurve(QEasingCurve.Type.InCubic)
            pos_anim.finished.connect(lambda c=clone: self._finish_music_collapse_clone(c))
            self._music_collapse_clone = clone
            self._music_collapse_anims = [pos_anim, fade_anim]
            pos_anim.start()
            fade_anim.start()
        except Exception:
            self._clear_music_collapse_clone()

    def _finish_music_collapse_clone(self, clone) -> None:
        if getattr(self, "_music_collapse_clone", None) is clone:
            self._music_collapse_clone = None
            self._music_collapse_anims = []
        try:
            clone.hide()
            clone.deleteLater()
        except RuntimeError:
            pass

    def toggle_music_overlay(self) -> None:
        if getattr(self, "_music_expanded", False):
            self.collapse_music_overlay()
        else:
            self.expand_music_overlay()

    def _shutdown_music(self) -> None:
        overlay = getattr(self, "music_overlay", None)
        page = getattr(overlay, "online_page", None)
        if page is not None:
            try:
                page.shutdown_downloads()
            except Exception:
                pass
        ctrl = getattr(self, "music_controller", None)
        if ctrl is not None:
            try:
                ctrl.shutdown()
            except Exception:
                pass

    def _downloader_import_busy(self) -> bool:
        page = getattr(self, "_downloader_page", None)
        if page is None:
            return False
        try:
            checker = getattr(page, "import_busy", None)
            return bool(callable(checker) and checker())
        except Exception:
            return False

    def _online_music_download_busy(self) -> bool:
        overlay = getattr(self, "music_overlay", None)
        page = getattr(overlay, "online_page", None)
        if page is None:
            return False
        try:
            checker = getattr(page, "download_busy", None)
            if callable(checker):
                return bool(checker())
            worker = getattr(page, "_download_thread", None)
            return bool(worker is not None and worker.isRunning())
        except Exception:
            return False

    def _cancel_online_music_downloads(self) -> None:
        overlay = getattr(self, "music_overlay", None)
        page = getattr(overlay, "online_page", None)
        if page is None:
            return
        try:
            fn = getattr(page, "cancel_downloads", None) or getattr(page, "shutdown_downloads", None)
            if callable(fn):
                fn()
        except Exception:
            pass

    def _defer_exit_for_online_music(self, event) -> bool:
        """在线音乐下载线程未退出时先取消并隐藏窗口，等 finished 后再收尾，避免销毁运行中 QThread。"""
        if not self._online_music_download_busy():
            return False
        self._cancel_online_music_downloads()
        self._quitting = True
        self._exit_waiting = True
        self.hide()
        self._exit_wait_timer.start(100)
        event.ignore()
        return True

    def _begin_exit(self) -> None:
        if getattr(self, "_exit_waiting", False):
            return
        if self._online_music_download_busy():
            self._cancel_online_music_downloads()
            self._quitting = True
            self._exit_waiting = True
            self.hide()
            self._exit_wait_timer.start(100)
            return
        self._finalize_exit()

    def _continue_exit_wait(self) -> None:
        if not getattr(self, "_exit_waiting", False):
            return
        if self._online_music_download_busy():
            return
        self._exit_wait_timer.stop()
        self._exit_waiting = False
        self._finalize_exit()

    def _finalize_exit(self) -> None:
        self._quitting = True
        self._discard_mobile_import_dirs()
        self._stop_thumbnail_worker()
        self._shutdown_music()
        self._shutdown_downloader()
        if self.tray is not None:
            self.tray.hide()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _restore_music_session(self) -> None:
        """启动时恢复上次退出/关闭时的曲目、队列与播放节点（暂停态，点播放继续）。"""
        ctrl = getattr(self, "music_controller", None)
        if ctrl is None:
            return
        try:
            restored = ctrl.restore_last_session()
        except Exception:
            restored = False
        if restored and ctrl.current_track is not None:
            self.statusBar().showMessage(f"已恢复上次播放：{ctrl.current_track.title} · 点击播放继续", 5000)

    def _view_for_mode(self, mode: str | None = None):
        return self.table if (mode or self._view_mode) == "detail" else self.list_view

    def _model_for_mode(self, mode: str | None = None):
        return self.model if (mode or self._view_mode) == "detail" else self.list_model

    def _selected_rows(self) -> list[dict]:
        view = self._view_for_mode()
        model = self._model_for_mode()
        sm = view.selectionModel()
        if sm is None:
            return []
        rows = sorted({idx.row() for idx in sm.selectedRows(0)})
        out = []
        for r in rows:
            row = model.row_at(r)
            if row:
                out.append(row)
        return out

    def _selected_item_ids(self) -> list[str]:
        return [str(row.get("id")) for row in self._selected_rows() if row.get("id")]

    def _select_item_ids(self, ids: list[str]) -> None:
        wanted = set(ids)
        view = self._view_for_mode()
        model = self._model_for_mode()
        sm = view.selectionModel()
        if sm is None:
            return
        sm.clearSelection()
        for r in range(model.rowCount()):
            row = model.row_at(r)
            if row and row.get("id") in wanted:
                sm.select(
                    model.index(r, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                )

    def _on_selection_changed(self, *_args) -> None:
        self._update_action_state()

    def _update_action_state(self) -> None:
        if not hasattr(self, "btn_edit"):
            return
        rows = self._selected_rows()
        if hasattr(self, "manage_bar"):
            # 0.53.1：选中后在列表上不再显示管理条；编辑/批量/合并/删除统一走右键菜单。
            self.manage_bar.hide()
        self.btn_edit.setEnabled(len(rows) == 1)
        self.btn_edit.hide()
        self.btn_merge.setEnabled(len(rows) >= 2)
        self.btn_merge.hide()
        self.btn_delete.setEnabled(len(rows) >= 1)
        self.btn_delete.hide()
        if hasattr(self, "btn_batch_edit"):
            self.btn_batch_edit.hide()
            self.btn_batch_edit.setEnabled(len(rows) >= 2)
        fav_all = bool(rows) and all(bool(int(r.get("favorite") or 0)) for r in rows)
        fav_target = "取消收藏" if fav_all else ("收藏所选" if len(rows) > 1 else "收藏")
        if hasattr(self, "btn_selection"):
            self.btn_selection.hide()
            self.manage_hint.hide()
            self.btn_selection.setText(f"已选 {len(rows)} 项 · 取消选择")
        act_fav = getattr(self, "act_favorite", None)
        if act_fav is not None:
            act_fav.setEnabled(bool(rows))
            act_fav.setText(fav_target)
        act_fav.setToolTip("收藏 / 取消收藏")
        for name, enabled in (
            ("act_edit", len(rows) == 1),
            ("act_batch", len(rows) >= 2),
            ("act_merge", len(rows) >= 2),
            ("act_delete", len(rows) >= 1),
        ):
            act = getattr(self, name, None)
            if act is not None:
                act.setEnabled(enabled)

    # ---------------------------------------------------------------- manage
    def _edit_item(self, item_id: str) -> None:
        try:
            dialog = ItemDialog(self.vault.catalog, self.vault.root, item_id, self)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开条目", f"读取条目失败：{exc}")
            return
        dialog.exec()
        self.refresh()

    def _edit_selected(self) -> None:
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        self._edit_item(str(rows[0]["id"]))

    # ------------------------------------------------ external open (Explorer style)
    def _item_primary_asset(self, item_id: str):
        try:
            assets = self.vault.catalog.list_assets(item_id)
        except Exception:
            assets = []
        asset = shell_ops.pick_primary_asset(assets)
        if asset is None:
            return None, None
        return asset, shell_ops.asset_path(self.vault.root, asset)

    def _item_folder(self, item_id: str) -> Path | None:
        item = self.vault.catalog.get_item(item_id)
        if not item:
            return None
        return self.vault.root / "library" / str(item.get("kind") or "") / item_id

    def _item_builtin_mode(self, item_id: str, assets: list[dict] | None = None) -> str | None:
        """支持内置播放/阅读的范围：单文件媒体/读物；音乐专辑/歌单整张进独立音乐播放器；漫画/图集多图；多文件番剧先走子文件窗口。"""
        all_assets = assets if assets is not None else self.vault.catalog.list_assets(item_id)
        if not all_assets:
            return None
        item = self.vault.catalog.get_item(item_id) or {}
        kind = str(item.get("kind") or "")
        try:
            cat = self.vault.catalog.get_category(kind) or {}
        except Exception:
            cat = {}
        family = str(cat.get("family") or "")
        if len(all_assets) > 1:
            if (kind == "music" or family == "audio") and all(str(a.get("kind") or "").lower() == "audio" for a in all_assets):
                return "music"
            if not ((kind in ("manga", "comic") or family == "comic") and all(str(a.get("kind") or "") == "image" for a in all_assets)):
                return None
        return builtin_mode_for_item(self.vault.catalog, item_id, all_assets)

    def _open_item_builtin(self, item_id: str) -> bool:
        assets = self.vault.catalog.list_assets(item_id)
        if self._item_builtin_mode(item_id, assets) is None:
            return False
        handled = open_builtin(self.vault.catalog, self.vault.root, item_id, parent=self, assets=assets)
        if handled:
            title = (self.vault.catalog.get_item(item_id) or {}).get("title") or item_id
            self.statusBar().showMessage(f"已用内置播放/阅读打开：{title}", 5000)
        return handled

    def _open_item_default(self, item_id: str) -> None:
        try:
            assets = self.vault.catalog.list_assets(item_id)
        except Exception:
            assets = []
        if not assets:
            QMessageBox.information(self, "打开", "这个条目还没有文件，请先导入或整理文件。")
            return
        if self._open_item_builtin(item_id):
            return
        if len(assets) > 1:
            # 多文件作品（番剧/相册/合集）：先展示库内子文件窗口，由用户选文件；不直接把主文件丢给播放器
            try:
                dialog = AssetPickerDialog(self.vault.catalog, self.vault.root, item_id, self)
                # 非阻塞：子合集窗口与主程序互不占用模态事件循环，播放/阅读时主窗口仍可操作
                show_modeless_dialog(dialog)
            except Exception as exc:
                QMessageBox.warning(self, "无法打开文件列表", f"打开文件选择窗口失败：\n{exc}")
            return
        self._open_item_external(item_id)

    def _open_item_external(self, item_id: str) -> None:
        """系统默认关联程序外部打开（原 M1 行为；照片等无内置阅读器的类型默认走这里）。"""
        asset, path = self._item_primary_asset(item_id)
        if asset is None or path is None:
            QMessageBox.information(self, "打开", "这个条目还没有文件，请先导入或整理文件。")
            return
        if not path.exists():
            QMessageBox.warning(
                self,
                "文件不存在",
                f"库内文件不存在：\n{path}\n\n可能已被移动或移除；可刷新列表后打开「编辑 / 整理」检查。",
            )
            return
        try:
            shell_ops.open_default(path)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"无法用系统默认程序打开该文件：\n{exc}\n\n路径：{path}")
            return
        self.statusBar().showMessage(f"已用系统默认程序打开：{path.name}", 5000)

    def _open_item_with_app(self, item_id: str, app) -> None:
        asset, path = self._item_primary_asset(item_id)
        if asset is None or path is None:
            QMessageBox.information(self, "打开方式", "这个条目还没有文件。")
            return
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"库内文件不存在：\n{path}")
            return
        try:
            shell_ops.open_with_application(path, app)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"无法用所选程序打开该文件：\n{exc}\n\n路径：{path}")
            return
        self.statusBar().showMessage(f"已用 {getattr(app, 'name', '所选程序')} 打开：{path.name}", 5000)

    def _open_item_with_other(self, item_id: str) -> None:
        asset, path = self._item_primary_asset(item_id)
        if asset is None or path is None:
            QMessageBox.information(self, "打开方式", "这个条目还没有文件。")
            return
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
        self.statusBar().showMessage(f"已用 {exe.name} 打开：{path.name}", 5000)

    def _reveal_item(self, item_id: str) -> None:
        _asset, path = self._item_primary_asset(item_id)
        folder = self._item_folder(item_id)
        try:
            shell_ops.reveal_in_explorer(path if path is not None and path.exists() else None, fallback_dir=folder)
        except Exception as exc:
            QMessageBox.warning(self, "无法在资源管理器中显示", f"未找到条目文件夹或文件：\n{exc}")

    def _copy_item_path(self, item_id: str) -> None:
        _asset, path = self._item_primary_asset(item_id)
        if path is None:
            QMessageBox.information(self, "复制文件地址", "这个条目还没有文件。")
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(str(path))
            self.statusBar().showMessage("已复制文件地址", 4000)

    def _merge_selected(self) -> None:
        rows = self._selected_rows()
        if len(rows) < 2:
            return
        dialog = MergeItemsDialog(rows, self._categories, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        title, kind = dialog.values()
        try:
            self._manager.merge_items([str(r["id"]) for r in rows], title, kind)
        except Exception as exc:
            QMessageBox.warning(self, "合并失败", f"未能合并所选条目：\n{exc}")
            self.refresh()
            return
        self.refresh()
        self.statusBar().showMessage(
            f"已合并 {len(rows)} 个条目为一个作品（仅库内副本，来源原件未动）", 10000
        )
        self._show_toast(f"已合并 {len(rows)} 个条目为一个作品")

    def _delete_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        n = len(rows)
        answer = QMessageBox.question(
            self,
            "移入回收站",
            f"确定将所选 {n} 个条目移入回收站吗？\n\n"
            "可从左侧「BIN 回收站」恢复；只移动库内副本与条目记录，原始来源文件不受影响。"
            "清空回收站后才会永久删除库内副本。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        result = self._manager.delete_items([str(r["id"]) for r in rows])
        trashed = result.get("trashed") or result.get("deleted", [])
        errors = result.get("errors", {})
        self.refresh()
        self.statusBar().showMessage(f"已移入回收站 {len(trashed)} 个条目（可恢复）", 10000)
        if trashed:
            self._show_toast(f"已移入回收站 {len(trashed)} 个条目")
        if errors:
            lines = [f"• {k}：{v}" for k, v in list(errors.items())[:8]]
            QMessageBox.warning(self, "部分条目未删除", "以下条目移入回收站失败：\n\n" + "\n".join(lines))

    # ---------------------------------------------------------- batch/cover/trash
    def _batch_edit_selected(self) -> None:
        rows = self._selected_rows()
        if len(rows) < 2:
            return
        ids = [str(r["id"]) for r in rows if r.get("id")]
        dialog = BatchEditDialog(self.vault.catalog, ids, self._categories, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        plan = dialog.values()
        add_tags = list(plan.get("add_tags") or [])
        remove_tags = list(plan.get("remove_tags") or [])
        category = plan.get("category")
        favorite = plan.get("favorite")
        rating = plan.get("rating", UNSET)
        if not add_tags and not remove_tags and category is None and favorite is None and rating is UNSET:
            return
        try:
            result = self._manager.batch_edit(
                ids,
                add_tags=add_tags,
                remove_tags=remove_tags,
                category=category,
                favorite=favorite,
                rating=rating,
            )
        except Exception as exc:
            QMessageBox.warning(self, "批量编辑失败", f"无法应用批量编辑：\n{exc}")
            return
        updated = list(result.get("updated_ids") or [])
        errors = result.get("errors") or {}
        self.refresh()
        remaining = [i for i in ids if self.vault.catalog.get_item(i) is not None]
        if remaining:
            self._select_item_ids(remaining)
            self._update_action_state()
        text = f"已批量编辑 {int(result.get('updated') or 0)} 项"
        if result.get("moved"):
            text += f"（其中分类移动 {int(result.get('moved') or 0)} 项）"
        self.statusBar().showMessage(text + " · 未设置的字段保持每条原值", 10000)
        self._show_toast(text)
        if errors:
            lines = [f"• {k}：{v}" for k, v in list(errors.items())[:8]]
            QMessageBox.warning(self, "部分条目未更新", "以下条目批量编辑失败：\n\n" + "\n".join(lines))

    def _forget_item_icon(self, item_id: str) -> None:
        self._icon_cache.pop(item_id, None)
        self._icon_failed_ids.discard(item_id)
        self._icon_update_buffer.pop(item_id, None)
        self._icon_candidates_set.discard(item_id)

    def _set_cover_for_item(self, item_id: str) -> None:
        item = self.vault.catalog.get_item(item_id)
        if item is None:
            return
        path, _selected = QFileDialog.getOpenFileName(
            self,
            f"为「{item.get('title', '未命名')}」选择封面图片",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff);;所有文件 (*)",
        )
        if not path:
            return
        try:
            self._thumbs.set_manual_cover(item_id, path)
        except Exception as exc:
            QMessageBox.warning(self, "设置封面失败", f"无法使用所选图片作为封面：\n{exc}")
            return
        self._forget_item_icon(item_id)
        self.refresh()
        self._select_item_ids([item_id])
        self._update_action_state()
        self.statusBar().showMessage("已设置手动封面（库内副本；原图与来源文件不变）", 6000)

    def _restore_auto_cover_item(self, item_id: str) -> None:
        try:
            self._thumbs.restore_auto_cover(item_id)
        except Exception as exc:
            QMessageBox.warning(self, "恢复自动封面失败", f"无法恢复自动封面：\n{exc}")
            return
        self._forget_item_icon(item_id)
        self.refresh()
        self._select_item_ids([item_id])
        self._update_action_state()
        self.statusBar().showMessage("已恢复自动封面（重新抽取或生成占位封面）", 6000)

    def _trash_policy(self) -> tuple[int, int]:
        """当前回收站保留策略：(保留天数, 容量上限字节)；0 表示对应维度不启用。"""
        days = clamp_trash_retention_days(getattr(self.config, "trash_retention_days", TRASH_RETENTION_DAYS_DEFAULT))
        max_mb = clamp_trash_max_mb(getattr(self.config, "trash_max_mb", TRASH_MAX_MB_DEFAULT))
        return days, max_mb * 1024 * 1024

    def _prune_trash_by_policy(self, *, announce: bool = False) -> dict:
        """按当前配置清理回收站；策略为 0 时不做任何事。返回 prune_trash 结果字典。"""
        result: dict = {"expired": [], "overflow": [], "removed": [], "count": 0, "freed_bytes": 0, "remaining": 0}
        days, max_bytes = self._trash_policy()
        if days <= 0 and max_bytes <= 0:
            return result
        try:
            result.update(self._manager.prune_trash(days, max_bytes))
        except Exception as exc:
            if announce:
                self.statusBar().showMessage(f"回收站自动清理失败：{exc}", 8000)
            return result
        if announce and result.get("count"):
            self.statusBar().showMessage(
                f"已按保留策略清理回收站 {result['count']} 个条目（释放 {format_size(int(result.get('freed_bytes') or 0))}）",
                10000,
            )
            self._show_toast(f"已按保留策略清理回收站 {result['count']} 个条目")
        return result

    def _open_trash_dialog(self) -> None:
        self._close_filter_popup()
        self._prune_trash_by_policy(announce=True)
        dialog = TrashDialog(self._manager, self)
        if hasattr(dialog, "set_retention_policy"):
            days, max_bytes = self._trash_policy()
            dialog.set_retention_policy(days, max_bytes)
        dialog.changed.connect(self.refresh)
        dialog.exec()
        self.refresh()

    def _build_background_context_menu(self) -> QMenu:
        """空白处右键：仿资源管理器的轻量背景菜单。"""
        menu = QMenu(self)
        act_import_files = menu.addAction("导入文件…")
        act_import_files.triggered.connect(self.import_files)
        act_import_folder = menu.addAction("导入文件夹…")
        act_import_folder.triggered.connect(self.import_folder)
        act_import_mobile = menu.addAction("通过移动设备导入…")
        act_import_mobile.triggered.connect(self.import_from_mobile)
        menu.addSeparator()
        act_refresh = menu.addAction("刷新")
        act_refresh.triggered.connect(self.refresh)
        act_open_vault = menu.addAction("在资源管理器中打开库目录")
        act_open_vault.triggered.connect(self._open_vault_dir)
        return menu

    def _build_item_context_menu(self, rows: list[dict]) -> QMenu:
        """条目右键：前半段模拟 Windows 资源管理器（打开/打开方式/定位/复制地址），后半段是本库管理。"""
        menu = QMenu(self)
        single = len(rows) == 1
        if single:
            item_id = str(rows[0].get("id") or "")
            assets = self.vault.catalog.list_assets(item_id)
            builtin_mode = self._item_builtin_mode(item_id, assets)
            if builtin_mode is not None:
                act_builtin = menu.addAction("内置播放 / 阅读")
                bf = act_builtin.font()
                bf.setBold(True)
                act_builtin.setFont(bf)
                menu.setDefaultAction(act_builtin)
                act_builtin.triggered.connect(lambda _checked=False, iid=item_id: self._open_item_builtin(iid))
                act_open = menu.addAction("用系统程序打开")
                act_open.triggered.connect(lambda _checked=False, iid=item_id: self._open_item_external(iid))
            else:
                act_open = menu.addAction("打开")
                font = act_open.font()
                font.setBold(True)
                act_open.setFont(font)
                menu.setDefaultAction(act_open)
                act_open.triggered.connect(lambda _checked=False, iid=item_id: self._open_item_default(iid))
            multi = len(assets) > 1
            if not multi:
                # 单文件条目才直接在条目上提供「打开方式」；多文件作品在子文件窗口里对每个文件选
                _asset, path = self._item_primary_asset(item_id)
                with_menu = menu.addMenu("打开方式")
                if path is not None and path.exists():
                    build_open_with_menu(
                        with_menu,
                        path,
                        lambda app, iid=item_id: self._open_item_with_app(iid, app),
                        lambda iid=item_id: self._open_item_with_other(iid),
                    )
                else:
                    info = with_menu.addAction("没有文件" if path is None else "文件不存在")
                    info.setEnabled(False)
                    with_menu.addSeparator()
                    other = with_menu.addAction("选择其他程序…")
                    other.setEnabled(False)
            act_reveal = menu.addAction("在资源管理器中显示")
            act_reveal.triggered.connect(lambda _checked=False, iid=item_id: self._reveal_item(iid))
            act_copy = menu.addAction("复制文件地址")
            act_copy.triggered.connect(lambda _checked=False, iid=item_id: self._copy_item_path(iid))
            act_cover = menu.addAction("设置封面…")
            act_cover.triggered.connect(lambda _checked=False, iid=item_id: self._set_cover_for_item(iid))
            act_auto_cover = menu.addAction("恢复自动封面")
            act_auto_cover.setEnabled(self._thumbs.has_explicit_cover(item_id))
            act_auto_cover.setToolTip("移除手动/刮削封面，重新按文件内嵌封面/自动抽取/占位生成")
            act_auto_cover.triggered.connect(
                lambda _checked=False, iid=item_id: self._restore_auto_cover_item(iid)
            )
            prog = self.vault.catalog.get_progress(item_id)
            if prog is not None:
                menu.addSeparator()
                act_clear_progress = menu.addAction("移除继续播放（清空播放进度）")
                act_clear_progress.triggered.connect(
                    lambda _checked=False, iid=item_id: self._clear_item_progress(iid)
                )
                finished = bool(int(prog.get("finished") or 0)) or float(prog.get("percent") or 0) >= 99.0
                act_mark_finished = menu.addAction("标记已看完")
                act_mark_finished.setEnabled(not finished)
                act_mark_finished.triggered.connect(
                    lambda _checked=False, iid=item_id: self._mark_item_finished(iid)
                )
            menu.addSeparator()

        export_files = self._mobile_export_files(rows)
        act_device_export = menu.addAction("导出到移动设备…")
        act_device_export.setEnabled(bool(export_files))
        act_device_export.triggered.connect(
            lambda _checked=False, files=export_files: self._export_files_to_mobile(files)
        )

        fav_all = all(bool(int(r.get("favorite") or 0)) for r in rows)
        act_fav = menu.addAction("取消收藏" if fav_all else ("收藏所选" if len(rows) > 1 else "收藏"))
        act_fav.triggered.connect(self._toggle_favorite_selected)
        menu.addSeparator()

        act_edit = menu.addAction("编辑 / 整理…")
        act_edit.setEnabled(single)
        act_edit.triggered.connect(self._edit_selected)
        row_ids = [str(r.get("id")) for r in rows if r.get("id")]
        act_scrape = menu.addAction(
            f"刮削元数据与封面（{len(rows)}）…" if len(rows) > 1 else "刮削元数据与封面…"
        )
        act_scrape.setEnabled(bool(row_ids))
        act_scrape.triggered.connect(
            lambda _checked=False, ids=row_ids: self._open_metadata_scrape(ids)
        )
        if len(rows) >= 2:
            act_batch = menu.addAction(f"批量编辑（{len(rows)}）…")
            act_batch.triggered.connect(self._batch_edit_selected)
        act_merge = menu.addAction(f"合并所选（{len(rows)}）…")
        act_merge.setEnabled(len(rows) >= 2)
        act_merge.triggered.connect(self._merge_selected)
        act_del = menu.addAction(f"删除所选条目（{len(rows)}）…")
        act_del.triggered.connect(self._delete_selected)
        return menu

    def _show_context_menu(self, view, pos) -> None:
        index = view.indexAt(pos)
        if not index.isValid():
            self._build_background_context_menu().exec(view.viewport().mapToGlobal(pos))
            return
        sm = view.selectionModel()
        if not sm.isSelected(index):
            view.setCurrentIndex(index)
            sm.select(
                index,
                QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
            )
        rows = self._selected_rows()
        if not rows:
            return
        self._build_item_context_menu(rows).exec(view.viewport().mapToGlobal(pos))

    def _on_table_context_menu(self, pos) -> None:
        self._show_context_menu(self.table, pos)

    def _on_list_context_menu(self, pos) -> None:
        self._show_context_menu(self.list_view, pos)

    def _on_list_activated(self, index) -> None:
        row = self.list_model.row_at(index.row())
        if row:
            self._open_item_default(str(row["id"]))

    # ----------------------------------------------------------------- events
    def _on_sidebar_changed(self, _row: int) -> None:
        if getattr(self, "_syncing_scope", False):
            return
        if self.sidebar.currentRow() >= 0:
            self._saved_sidebar_row = self.sidebar.currentRow()
            self._saved_smart_row = -1
        self._show_library_page()
        if self._smart_view is not None:
            self._smart_view = None
            self._close_filter_popup()
            self._syncing_scope = True
            try:
                self.smart_sidebar.setCurrentRow(-1)
                self.smart_sidebar.clearSelection()
            finally:
                self._syncing_scope = False
        self.refresh()

    # ------------------------------------------------ 0.32 search #tag / tag manager
    def _active_tag_token_span(self) -> tuple[int, int, str] | None:
        """当前光标所在的 `#标签` 片段：返回 (start, end, query)。无活动片段返回 None。"""
        if not hasattr(self, "search_box"):
            return None
        text = self.search_box.text()
        pos = self.search_box.cursorPosition()
        if pos < 0:
            pos = len(text)
        left = text[:pos]
        idx = left.rfind("#")
        if idx < 0:
            return None
        if idx > 0:
            prev = left[idx - 1]
            # ASCII 字母数字/下划线连在一起（如 C#、abc#）不当作标签语法；中文词后可直接 #标签
            if prev.isascii() and (prev.isalnum() or prev == "_"):
                return None
        end = idx + 1
        while end < len(text) and (not text[end].isspace()) and text[end] not in "，,;；、)）":
            end += 1
        if pos > end:
            return None
        query = text[idx + 1:end]
        return idx, end, query

    def _search_free_text(self) -> str:
        """去掉活动 # 标签片段后的自由搜索词；关闭弹层后 `#词` 作为普通词兜底（仍可搜到标签名）。"""
        text = self.search_box.text() if hasattr(self, "search_box") else ""
        popup = getattr(self, "_tag_search_popup", None)
        if popup is not None and popup.isVisible():
            span = self._active_tag_token_span()
            if span is not None:
                text = text[:span[0]] + text[span[1]:]
        words = []
        for token in text.split():
            if token.startswith("#") and len(token) > 1:
                token = token[1:]
            if token:
                words.append(token)
        return " ".join(words)

    def _on_search_cursor_moved(self, *_args) -> None:
        self._sync_tag_search_popup()

    def _close_tag_search_popup(self) -> None:
        popup = getattr(self, "_tag_search_popup", None)
        if popup is not None:
            try:
                popup.hide()
            except RuntimeError:
                self._tag_search_popup = None
        self._tag_token_span = None

    def _sync_tag_search_popup(self) -> None:
        span = self._active_tag_token_span()
        if span is None:
            self._close_tag_search_popup()
            return
        popup = self._tag_search_popup
        if popup is None:
            popup = TagSearchPopup(self)
            popup.tagChosen.connect(self._apply_tag_search_choice)
            self._tag_search_popup = popup
        try:
            tags = self.vault.catalog.all_tags()
        except Exception:
            tags = []
        popup.populate(tags, span[2])
        self._tag_token_span = (span[0], span[1])
        popup.show_below(self.search_box)
        if QApplication.activeWindow() is self:
            self.search_box.setFocus(Qt.FocusReason.OtherFocusReason)

    def _add_filter_tag(self, name: str) -> None:
        name = str(name or "").strip()
        if not name:
            return
        tags = list(self._filter_tags)
        if not any(t.casefold() == name.casefold() for t in tags):
            tags.append(name)
        self._filter_tags = tags
        self._filter_untagged = False

    def _apply_tag_search_choice(self, name: str) -> None:
        text = self.search_box.text()
        span = self._active_tag_token_span()
        if span is None and self._tag_token_span is not None:
            start, end = self._tag_token_span
            if 0 <= start <= end <= len(text):
                span = (start, end, text[start + 1:end])
        if span is not None:
            start, end, _query = span
            new_text = (text[:start] + text[end:]).strip()
            cursor = min(len(new_text), start)
        else:
            new_text = text
            cursor = self.search_box.cursorPosition()
        self._close_tag_search_popup()
        self.search_box.blockSignals(True)
        try:
            self.search_box.setText(new_text)
            self.search_box.setCursorPosition(max(0, min(len(new_text), cursor)))
        finally:
            self.search_box.blockSignals(False)
        self._add_filter_tag(name)
        timer = getattr(self, "_search_timer", None)
        if timer is not None:
            timer.stop()
        self.refresh()
        self.search_box.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_search_changed(self, _text: str) -> None:
        self._refresh_search_toggle_icon()
        self._sync_tag_search_popup()
        timer = getattr(self, "_search_timer", None)
        if timer is not None:
            timer.start()

    def _open_tag_manager_dialog(self) -> None:
        self._close_tag_search_popup()
        self._close_filter_popup()
        dialog = TagManagerDialog(self.vault.catalog, self)
        dialog.changed.connect(self._on_tags_organized)
        dialog.exec()
        self._on_tags_organized()

    def _on_tags_organized(self) -> None:
        """标签重命名/合并/删除后，清理已不存在的活动筛选并刷新浏览器/搜索数据。"""
        try:
            canonical = {
                str(t.get("name") or "").casefold(): str(t.get("name") or "")
                for t in self.vault.catalog.all_tags()
                if str(t.get("name") or "")
            }
        except Exception:
            canonical = {}
        new_tags: list[str] = []
        seen: set[str] = set()
        for t in self._filter_tags:
            key = t.casefold()
            if key in canonical and key not in seen:
                new_tags.append(canonical[key])
                seen.add(key)
        self._filter_tags = new_tags
        self.refresh()
        popup = getattr(self, "_tag_search_popup", None)
        if popup is not None and popup.isVisible():
            self._sync_tag_search_popup()

    def _open_vault_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.vault.root)))

    # ------------------------------------------------ 库导出 / 库转移（0.64.0）
    def _has_active_transfer(self) -> bool:
        worker = getattr(self, "_library_transfer_worker", None)
        return worker is not None and worker.isRunning()

    def _downloader_active_downloads(self) -> int:
        runtime = getattr(self, "_downloader_runtime", None)
        if runtime is None or not hasattr(runtime, "active_download_count"):
            return 0
        try:
            return int(runtime.active_download_count())
        except Exception:
            return 0

    def _set_library_background_paused(self, paused: bool) -> None:
        """冻结/恢复下载器的自动入库与后台计时器，避免库导出/转移期间再写入。"""
        page = getattr(self, "_downloader_page", None)
        if page is not None:
            try:
                if paused and hasattr(page, "pause_auto_import"):
                    page.pause_auto_import()
                elif not paused and hasattr(page, "resume_auto_import"):
                    page.resume_auto_import()
            except Exception:
                pass
        runtime = getattr(self, "_downloader_runtime", None)
        if runtime is not None:
            try:
                if paused and hasattr(runtime, "pause_background"):
                    runtime.pause_background()
                elif not paused and hasattr(runtime, "resume_background"):
                    runtime.resume_background()
            except Exception:
                pass

    @staticmethod
    def _library_operation_text(mode: str, target: Path) -> tuple[str, str, str]:
        if mode == "export":
            return (
                "库导出",
                f"将把当前内容库导出到：\n{target}",
                "包含：媒体文件、目录数据库、封面/缩略图、歌单与会话。\n"
                "不包含：下载任务、登录凭据、浏览器数据与下载暂存。\n"
                "导出不会修改或删除当前库；目标文件夹必须为空。",
            )
        return (
            "库转移",
            f"将把当前内容库转移到：\n{target}",
            "包含：内容库全部内容 + 下载任务/订阅数据库、下载暂存、B 站 Cookie 与 DPAPI 凭据。\n"
            "不包含：资源站浏览器 Profile、下载缓存与日志（资源站需重新登录）。\n"
            "完成后会切换 DSLB 的库位置，需要重启后生效；原库会保留，不会自动删除。",
        )

    def _confirm_library_operation(self, mode: str, target: Path) -> bool:
        title, text, info = self._library_operation_text(mode, target)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(title)
        box.setText(text)
        box.setInformativeText(info)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Yes)
        yes = box.button(QMessageBox.StandardButton.Yes)
        if yes is not None:
            yes.setText("继续导出" if mode == "export" else "继续转移")
        return int(box.exec()) == int(QMessageBox.StandardButton.Yes)

    def _export_library(self) -> None:
        if not self._ensure_idle():
            return
        folder = QFileDialog.getExistingDirectory(
            self, "选择库导出位置（目标文件夹需为空）", str(Path.home())
        )
        if not folder:
            return
        try:
            validate_target(self.vault.root, Path(folder))
        except Exception as exc:
            QMessageBox.warning(self, "无法导出库", str(exc))
            return
        if not self._confirm_library_operation("export", Path(folder)):
            return
        self._start_library_transfer("export", Path(folder))

    def _transfer_library(self) -> None:
        if not self._ensure_idle():
            return
        active_downloads = self._downloader_active_downloads()
        if active_downloads:
            QMessageBox.information(
                self,
                "有下载任务进行中",
                f"还有 {active_downloads} 个下载任务正在写入暂存区；请等待完成或取消后再转移库。",
            )
            return
        folder = QFileDialog.getExistingDirectory(
            self, "选择新的库位置（目标文件夹需为空）", str(Path.home())
        )
        if not folder:
            return
        try:
            validate_target(self.vault.root, Path(folder))
        except Exception as exc:
            QMessageBox.warning(self, "无法转移库", str(exc))
            return
        if not self._confirm_library_operation("transfer", Path(folder)):
            return
        self._start_library_transfer("transfer", Path(folder))

    def _start_library_transfer(self, mode: str, target: Path) -> None:
        label = "导出" if mode == "export" else "转移"
        detail = (
            "库导出不包含下载任务、登录凭据与浏览器数据。"
            if mode == "export"
            else "库转移会同时复制下载任务/订阅数据库与 B 站登录凭据（不含浏览器 Profile 与缓存）。"
        )
        dialog = ProgressDialog(
            self,
            title=f"正在{label}库",
            eyebrow=f"// LIBRARY 库{label}中",
            heading=f"正在{label}内容库",
            summary=f"从 {self.vault.root} 到 {target}；{detail}",
            hint="请保持程序开启并等待完成；完成后窗口会自动关闭。",
        )
        worker = LibraryTransferWorker(mode, str(self.vault.root), str(target), self)
        worker.progress.connect(dialog.update_progress)
        worker.succeeded.connect(self._on_library_transfer_succeeded)
        worker.failed.connect(self._on_library_transfer_failed)
        worker.finished.connect(self._on_library_transfer_finished)
        self._library_transfer_worker = worker
        self._library_transfer_dialog = dialog
        # 导出/转移期间锁住后台写库来源：自动入库、队列派发与元数据应用都不得启动新写入。
        self._library_frozen = True
        self._set_library_background_paused(True)
        self._set_busy(True)
        dialog.show()
        worker.start()

    def _on_library_transfer_succeeded(self, mode: str, result: dict) -> None:
        dest = str(result.get("dest") or "")
        files = int(result.get("files") or 0)
        size_text = format_size(int(result.get("bytes") or 0))
        if mode == "transfer":
            old_root = self.config.vault_root
            self.config.vault_root = dest
            try:
                if self._persist_config:
                    save_config(self.config)
            except Exception as exc:
                # 配置没写成时还原内存值，避免运行实例与磁盘配置指向不同的库。
                self.config.vault_root = old_root
                QMessageBox.warning(
                    self,
                    "库已转移但配置保存失败",
                    f"新库已完整复制到：\n{dest}\n\n但无法写入配置：{exc}\n"
                    "请检查配置目录权限后，在设置中手动调整库目录（当前版本请重启后再试）。",
                )
                return
            self._transfer_restart_pending = bool(self._persist_config)
            QMessageBox.information(
                self,
                "库转移完成",
                f"已转移 {files} 个文件（{size_text}）到：\n{dest}\n\n"
                "库位置配置已更新，程序将自动退出；重新启动 DSLB 后使用新库。\n"
                f"原库仍保留在：\n{self.vault.root}\n确认新库正常后可自行删除旧库。",
            )
            return
        QMessageBox.information(
            self,
            "库导出完成",
            f"已导出 {files} 个文件（{size_text}）到：\n{dest}\n\n"
            "该文件夹是一份独立的内容库副本；当前库未改动。",
        )

    def _on_library_transfer_failed(self, mode: str, message: str) -> None:
        label = "导出" if mode == "export" else "转移"
        QMessageBox.critical(self, f"库{label}失败", message)

    def _on_library_transfer_finished(self) -> None:
        worker = self.sender()
        if worker is self._library_transfer_worker:
            self._library_transfer_worker = None
        if worker is not None:
            worker.deleteLater()
        dialog = self._library_transfer_dialog
        self._library_transfer_dialog = None
        if dialog is not None:
            try:
                dialog.finish()
            except Exception:
                pass
            dialog.deleteLater()
        self._set_busy(False)
        pending = bool(getattr(self, "_transfer_restart_pending", False))
        self._transfer_restart_pending = False
        if pending:
            # 配置已经指向新库：旧库会话不再接受操作，直接退出，重启后打开新库。
            QTimer.singleShot(0, self._quit_after_library_transfer)
            return
        self._library_frozen = False
        self._set_library_background_paused(False)

    def _quit_after_library_transfer(self) -> None:
        if self._has_active_transfer():
            QTimer.singleShot(100, self._quit_after_library_transfer)
            return
        self._begin_exit()

    def _on_item_activated(self, index) -> None:
        row = self.model.row_at(index.row())
        if not row:
            return
        self._open_item_default(str(row["id"]))

    # ------------------------------------------------------------- drag & drop
    @staticmethod
    def _dropped_local_paths(mime) -> list[Path]:
        if mime is None or not mime.hasUrls():
            return []
        out: list[Path] = []
        seen: set[str] = set()
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            raw = str(url.toLocalFile() or "").strip()
            if not raw:
                continue
            key = raw.casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append(Path(raw))
        return out

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        paths = self._dropped_local_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self.statusBar().showMessage(f"松开导入 {len(paths)} 项", 4000)
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._dropped_local_paths(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        paths = self._dropped_local_paths(event.mimeData())
        if not paths:
            super().dropEvent(event)
            return
        event.acceptProposedAction()
        if self._worker is not None and self._worker.isRunning():
            self.statusBar().showMessage("导入进行中；请等待当前任务结束后再拖入", 5000)
            return
        if self._scan_worker is not None and self._scan_worker.isRunning():
            self.statusBar().showMessage("正在扫描；请扫描完成后再拖入", 5000)
            return
        self._open_import_dialog(paths)

    # ----------------------------------------------------------------- import
    def _ensure_idle(self, *, check_scrape: bool = True) -> bool:
        if getattr(self, "_library_frozen", False):
            QMessageBox.information(self, "正在处理库", "库导出/转移正在进行，请等它完成后再试。")
            return False
        if check_scrape and self._metadata_scrape_busy():
            QMessageBox.information(self, "正在刮削", "元数据匹配/应用正在进行，请等它完成后再试。")
            return False
        downloader_page = getattr(self, "_downloader_page", None)
        if (
            downloader_page is not None
            and callable(getattr(downloader_page, "import_busy", None))
            and downloader_page.import_busy()
        ):
            QMessageBox.information(self, "正在入库", "下载任务正在自动入库，请等它完成后再试。")
            return False
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "正在导入", "已有导入任务在进行，请等它完成后再试。")
            return False
        if self._scan_worker is not None and self._scan_worker.isRunning():
            QMessageBox.information(self, "正在扫描", "正在扫描所选文件，请等扫描完成后再试。")
            return False
        if self._has_active_transfer():
            QMessageBox.information(self, "正在处理库", "库导出/转移正在进行，请等它完成后再试。")
            return False
        return True

    def _metadata_scrape_busy(self) -> bool:
        page = getattr(self, "_metadata_page", None)
        return bool(
            page is not None
            and callable(getattr(page, "is_busy", None))
            and page.is_busy()
        )

    def _open_import_dialog(self, paths: list[Path]) -> None:
        """后台扫描所选路径（模态读条），扫描完成后打开导入确认弹窗；确认前不落任何文件。"""
        if not self._ensure_idle():
            return
        self._scan_result = None
        self._scan_error = None
        dialog = ProgressDialog(
            self,
            title="正在扫描所选文件",
            eyebrow="// SCANNING 扫描识别中",
            heading="正在识别所选内容",
            summary=f"已选择 {len(paths)} 项；正在读取文件名、类型和基础信息（不会复制或修改任何原件）。",
            hint="扫描完成后将自动打开导入确认窗口；请稍候，不要关闭主程序。",
        )
        self._scan_dialog = dialog
        worker = ScanWorker([Path(p) for p in paths], self)
        worker.progress.connect(dialog.update_progress)
        worker.succeeded.connect(self._on_scan_succeeded)
        worker.failed.connect(self._on_scan_failed)
        worker.finished.connect(self._on_scan_finished)
        self._scan_worker = worker
        self._set_busy(True)
        dialog.show()
        worker.start()

    def _on_scan_succeeded(self, drafts, errors) -> None:
        self._scan_result = (list(drafts), list(errors))

    def _on_scan_failed(self, message: str) -> None:
        self._scan_error = message

    def _on_scan_finished(self) -> None:
        worker = self.sender()
        if worker is self._scan_worker:
            self._scan_worker = None
        if worker is not None:
            worker.deleteLater()
        dialog = self._scan_dialog
        self._scan_dialog = None
        if dialog is not None:
            try:
                dialog.finish()
            except Exception:
                pass
            dialog.deleteLater()
        result = self._scan_result
        error = self._scan_error
        self._scan_result = None
        self._scan_error = None
        self._set_busy(False)
        if error:
            self._discard_mobile_import_dirs()
            QMessageBox.critical(self, "扫描失败", f"扫描所选文件时出错：\n{error}")
            return
        if result is None:
            self._discard_mobile_import_dirs()
            return
        self._present_import_candidates(result[0], result[1])

    def _present_import_candidates(self, candidates: list, errors: list[str]) -> None:
        """扫描完成后：展示错误摘要并打开导入确认弹窗。"""
        if errors:
            more = f"\n… 另 {len(errors) - 8} 条" if len(errors) > 8 else ""
            QMessageBox.warning(self, "部分内容已跳过", "\n".join(errors[:8]) + more)
        if not candidates:
            self._discard_mobile_import_dirs()
            if not errors:
                QMessageBox.information(self, "没有可导入的内容", "所选内容里没有支持的文件。")
            return
        # 重新读取分类，确保分类列表最新
        self._categories = self.vault.catalog.list_categories()
        self._category_labels = {c["key"]: c["label"] for c in self._categories}
        known_tags = [t["name"] for t in self.vault.catalog.all_tags()]
        dialog = ImportDialog(candidates, self._categories, known_tags, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self._discard_mobile_import_dirs()
            return
        drafts = dialog.selected_drafts()
        if not drafts:
            self._discard_mobile_import_dirs()
            return
        payload = {"drafts": [d.to_dict() for d in drafts]}
        scrape_after = bool(getattr(dialog, "scrape_after_import", lambda: False)())
        self._start_import(
            payload, f"{len(drafts)} 个条目", scrape_after_import=scrape_after
        )

    def import_files(self) -> None:
        if not self._ensure_idle():
            return
        files, _ = QFileDialog.getOpenFileNames(self, "选择要导入的文件", "", "所有文件 (*.*)")
        if not files:
            return
        self._open_import_dialog([Path(p) for p in files])

    def import_folder(self) -> None:
        if not self._ensure_idle():
            return
        folder = QFileDialog.getExistingDirectory(
            self, "选择要导入的文件夹（整个文件夹作为一个条目）", ""
        )
        if not folder:
            return
        self._open_import_dialog([Path(folder)])

    def import_from_mobile(self) -> None:
        """扫码后在手机浏览器上传文件到本机临时目录，再走普通扫描/导入确认流程。"""
        if not self._ensure_idle():
            return
        dialog = DeviceTransferDialog(self, mode="import", vault_root=self.vault.root)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        paths = [Path(p) for p in dialog.uploaded_files if Path(p).is_file()]
        if not paths:
            return
        self._mobile_import_dirs.update(p.parent for p in paths)
        self._open_import_dialog(paths)

    def _mobile_export_files(self, rows: list[dict]) -> list[Path]:
        files: list[Path] = []
        seen: set[str] = set()
        for row in rows:
            item_id = str(row.get("id") or "")
            if not item_id:
                continue
            try:
                assets = self.vault.catalog.list_assets(item_id)
            except Exception:
                assets = []
            for asset in assets:
                path = shell_ops.asset_path(self.vault.root, asset)
                try:
                    key = str(path.resolve())
                except OSError:
                    key = str(path)
                if key in seen or not path.is_file():
                    continue
                seen.add(key)
                files.append(path)
        return files

    def _export_files_to_mobile(self, files: list[Path]) -> None:
        if not files:
            self._show_toast("所选条目没有可导出的文件")
            return
        DeviceTransferDialog(self, mode="export", files=files, vault_root=self.vault.root).exec()

    def _cleanup_mobile_import_dirs(self, error_sources: set[str]) -> None:
        """导入成功后清掉本次移动设备上传的临时文件；失败的源文件保留。"""
        if not self._mobile_import_dirs:
            return
        errors: set[str] = set()
        for source in error_sources:
            try:
                errors.add(str(Path(source).resolve()))
            except OSError:
                errors.add(str(source))
        remaining: set[Path] = set()
        for folder in list(self._mobile_import_dirs):
            if not folder.is_dir():
                continue
            for path in list(folder.iterdir()):
                if not path.is_file():
                    remaining.add(folder)
                    continue
                try:
                    key = str(path.resolve())
                    if key in errors:
                        remaining.add(folder)
                    else:
                        path.unlink()
                except OSError:
                    remaining.add(folder)
            try:
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
            except OSError:
                remaining.add(folder)
        self._mobile_import_dirs = remaining

    def _discard_mobile_import_dirs(self) -> None:
        """取消扫描/导入确认或退出时整目录丢弃移动上传临时文件，避免隐私文档留在临时盘。"""
        for folder in list(self._mobile_import_dirs):
            try:
                if folder.is_dir():
                    shutil.rmtree(folder, ignore_errors=True)
            except OSError:
                pass
        self._mobile_import_dirs.clear()

    def _start_import(
        self, payload: dict, label: str, *, scrape_after_import: bool = False
    ) -> None:
        self._import_scrape_after = bool(scrape_after_import)
        self._pending_import_scrape_ids = []
        drafts = payload.get("drafts", []) or []
        total_files = sum(len(d.get("files", []) or []) for d in drafts)
        total_bytes = 0
        for draft in drafts:
            for src, _rel in draft.get("files", []) or []:
                try:
                    total_bytes += Path(src).stat().st_size
                except OSError:
                    pass
        try:
            job_id = self.vault.catalog.enqueue_job("import", payload)
        except Exception as exc:
            QMessageBox.critical(self, "无法创建任务", str(exc))
            return
        dialog = ProgressDialog(
            self,
            title="正在导入到资料库",
            eyebrow="// IMPORTING 复制收纳中",
            heading="正在导入到资料库",
            summary=f"「{label}」 · 共 {total_files} 个文件 · {format_size(total_bytes)}",
            hint="正在复制入库，完成后自动关闭。",
        )
        dialog.update_progress(
            {"percent": 0, "message": "正在创建导入任务…", "files_done": 0, "files_total": total_files}
        )
        self._import_dialog = dialog
        worker = ImportWorker(
            str(self.vault.db_path), str(self.vault.root), job_id, payload, self
        )
        worker.progress.connect(dialog.update_progress)
        worker.succeeded.connect(self._on_import_succeeded)
        worker.failed.connect(self._on_import_failed)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        self._set_busy(True)
        self.statusBar().showMessage(f"正在导入「{label}」…")
        dialog.show()
        worker.start()

    def _finish_import_dialog(self) -> None:
        dialog = self._import_dialog
        self._import_dialog = None
        if dialog is not None:
            try:
                dialog.finish()
            except Exception:
                pass
            dialog.deleteLater()

    def _set_busy(self, busy: bool) -> None:
        for button in self._import_buttons:
            button.setEnabled(not busy)

    def _on_import_succeeded(self, _job_id: int, data: dict) -> None:
        self._finish_import_dialog()
        errors = int(data.get("errors", 0) or 0)
        duplicates = int(data.get("duplicates", 0) or 0)
        copied = int(data.get("copied", 0) or 0)
        outcomes = data.get("outcomes", []) or []
        self._cleanup_mobile_import_dirs(
            {str(o.get("source", "")) for o in outcomes if o.get("status") == "error"}
        )
        item_ids = [str(i) for i in (data.get("item_ids", []) or []) if str(i)]
        items = len(item_ids)
        if self._import_scrape_after and item_ids:
            self._pending_import_scrape_ids = item_ids
        self._import_scrape_after = False
        self.statusBar().showMessage(
            f"导入完成：新增 {copied} 个文件 / {items} 个条目，重复跳过 {duplicates}，失败 {errors}",
            15000,
        )
        self.refresh()
        self._show_toast(
            f"导入完成：新增 {copied} 个文件 / {items} 个条目"
            + (f"，重复跳过 {duplicates}" if duplicates else "")
        )
        if errors:
            details = [
                f"• {o.get('source', '')}：{o.get('message', '')}"
                for o in data.get("outcomes", [])
                if o.get("status") == "error"
            ]
            more = f"\n… 另 {len(details) - 8} 条" if len(details) > 8 else ""
            QMessageBox.warning(
                self, "部分文件未导入", "以下文件导入失败：\n\n" + "\n".join(details[:8]) + more
            )

    def _on_import_failed(self, _job_id: int, message: str) -> None:
        self._finish_import_dialog()
        self._import_scrape_after = False
        self._pending_import_scrape_ids = []
        self.statusBar().showMessage("导入失败", 10000)
        QMessageBox.critical(self, "导入失败", message)
        self.refresh()

    def _on_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._worker:
            self._worker = None
        if worker is not None:
            worker.deleteLater()
        if self._import_dialog is not None:
            self._finish_import_dialog()
        self._set_busy(False)
        pending_scrape = list(self._pending_import_scrape_ids)
        self._pending_import_scrape_ids = []
        if pending_scrape:
            QTimer.singleShot(
                0, lambda ids=pending_scrape: self._open_metadata_scrape(ids, auto_match=True)
            )

    # ------------------------------------------------------------------- tray
    def _on_tray_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_from_tray()

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit_from_tray(self) -> None:
        if (self._worker is not None and self._worker.isRunning()) or (
            self._scan_worker is not None and self._scan_worker.isRunning()
        ) or self._has_active_transfer() or self._metadata_scrape_busy() or self._downloader_import_busy():
            self._show_from_tray()
            QMessageBox.information(
                self, "正在处理", "扫描、导入、元数据刮削、自动入库或库导出/转移还在进行，完成后再退出。"
            )
            return
        self._begin_exit()

    def closeEvent(self, event) -> None:  # noqa: N802
        if (self._worker is not None and self._worker.isRunning()) or (
            self._scan_worker is not None and self._scan_worker.isRunning()
        ) or self._has_active_transfer() or self._metadata_scrape_busy() or self._downloader_import_busy():
            QMessageBox.information(
                self, "正在处理", "扫描、导入、元数据刮削、自动入库或库导出/转移还在进行，完成后再关闭。"
            )
            event.ignore()
            return
        if getattr(self, "_exit_waiting", False):
            event.ignore()
            return
        if self._quitting or self.tray is None:
            if self._defer_exit_for_online_music(event):
                return
            self._discard_mobile_import_dirs()
            self._stop_thumbnail_worker()
            self._shutdown_music()
            self._shutdown_downloader()
            event.accept()
            return
        if not self.config.close_to_tray:
            if self._defer_exit_for_online_music(event):
                return
            self._quitting = True
            self._discard_mobile_import_dirs()
            self._stop_thumbnail_worker()
            self._shutdown_music()
            self._shutdown_downloader()
            self.tray.hide()
            event.accept()
            app = QApplication.instance()
            if app is not None:
                QTimer.singleShot(0, app.quit)
            return
        event.ignore()
        self.hide()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.tray.showMessage(
                APP_NAME,
                "DSLB 仍在后台运行，双击托盘图标可重新打开。",
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )
