"""设置中心：参考 Jellyfin / Kavita / qBittorrent / Calibre 的「左侧分类 + 右侧分组卡片」布局。

当前可用：启动默认视图、显示侧栏、关闭到托盘、自动缩略图；库目录/配置目录/备份目录入口；
在线备份目录数据库、清理缩略图缓存、重建搜索索引。
后续模块（M1 播放阅读、二期下载订阅）先提供入口与只读规划控件，明确标注「规划中/后续版本」。
"""
from __future__ import annotations

from dataclasses import asdict, replace
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, AUTHOR_CREDIT, COPYRIGHT_LINE, GITHUB_URL, OWNER_GITHUB_URL, __version__
from ..config import (
    BACKGROUND_OPACITY_DEFAULT, BACKGROUND_OPACITY_MAX, BACKGROUND_OPACITY_MIN,
    AppConfig, ICON_SIZE_DEFAULT, ICON_SIZE_MAX, ICON_SIZE_MIN,
    TRASH_MAX_MB_DEFAULT, TRASH_MAX_MB_MAX, TRASH_MAX_MB_MIN,
    TRASH_RETENTION_DAYS_DEFAULT, TRASH_RETENTION_DAYS_MAX, TRASH_RETENTION_DAYS_MIN,
    clamp_background_opacity, clamp_icon_size, clamp_trash_max_mb,
    clamp_trash_retention_days, config_file, save_config,
)
from ..core.kinds import FAMILY_LABELS
from ..core.thumbnails import ThumbnailService
from ..core.vault import Vault
from .animations import install_fade_in
from .endfield import THEME_LABELS, THEME_SOURCES, THEMES, CutCornerButton, tokens
from .frameless_dialog import FramelessDialog
from .icons import KindIconFactory
from .models import format_size

PAGES: list[tuple[str, str]] = [
    ("general", "常规与外观"),
    ("storage", "库与存储"),
    ("categories", "内容分类"),
    ("import", "导入与识别"),
    ("playback", "播放与阅读"),
    ("downloader", "下载与订阅"),
    ("resource_sites", "资源与账号"),
    ("about", "关于 DSLB"),
]


class _BackgroundImagePicker(QDialog):
    """从库内图片条目/封面中选择背景图（不复制文件，路径直接引用）。"""

    def __init__(self, candidates: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("从库中选择背景图")
        self.resize(560, 440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        hint = QLabel("选择库内图片作为主窗口背景；不会复制或修改文件。", self)
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.list = QListWidget(self)
        for label, path in candidates:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            self.list.addItem(item)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消", self)
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        ok = QPushButton("使用此图片", self)
        ok.setAutoDefault(False)
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        lay.addLayout(row)

    def selected_path(self) -> str:
        item = self.list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""


class SettingsDialog(FramelessDialog):
    config_changed = Signal(object)
    toast_requested = Signal(str, str)

    def __init__(
        self,
        vault: Vault,
        config: AppConfig,
        thumbs: ThumbnailService | None = None,
        *,
        initial_page: str = "general",
        parent=None,
        embedded: bool = False,
        downloader_runtime=None,
    ):
        super().__init__(parent, embedded=embedded)
        self._embedded = bool(embedded)
        self._autosaving = False
        self._background_image = ""
        self._pending_auto_persist = False
        self._auto_persist_timer = QTimer(self)
        self._auto_persist_timer.setSingleShot(True)
        self._auto_persist_timer.setInterval(110)
        self._auto_persist_timer.timeout.connect(self._flush_auto_persist)
        self.vault = vault
        self._config = AppConfig(**asdict(config))
        self._thumbs = thumbs or ThumbnailService(vault.catalog, vault.root)
        self._pages: dict[str, int] = {}
        self.library_changed = False
        self._owns_downloader_runtime = False
        self._downloader_runtime = downloader_runtime
        if self._downloader_runtime is None:
            from dslb_downloader.core.paths import AppPaths
            from dslb_downloader.ui.runtime import Runtime

            self._downloader_runtime = Runtime(
                paths=AppPaths.for_vault(self.vault.root), start_timer=False
            )
            self._owns_downloader_runtime = True
        self._downloader_runtime.theme = (
            self._config.theme if self._config.theme in THEMES else "light"
        )
        self.setObjectName("settingsDialog")
        self.setWindowTitle(f"设置中心 — {APP_NAME}")
        if not self._embedded:
            self.resize(1020, 740)
            self.setMinimumSize(900, 620)
        self._build_ui()
        self._load_from_config()
        self.set_page(initial_page)
        if not self._embedded:
            install_fade_in(self, 140)
        self._wire_autosave()

    # ------------------------------------------------------------------ build
    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        if not self._embedded:
            header = QFrame(self)
            header.setObjectName("settingsHeader")
            h_layout = QVBoxLayout(header)
            h_layout.setContentsMargins(24, 12, 24, 11)
            h_layout.setSpacing(3)
            eyebrow = QLabel("// PREFERENCES  系统偏好", header)
            eyebrow.setObjectName("eyebrowLabel")
            h_layout.addWidget(eyebrow, 0, Qt.AlignmentFlag.AlignLeft)
            title = QLabel("设置中心", header)
            title.setObjectName("settingsTitle")
            h_layout.addWidget(title)
            root.addWidget(header)

        body = QWidget(self)
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        self.nav = QListWidget(body)
        self.nav.setObjectName("settingsNav")
        self.nav.setFixedWidth(196 if self._embedded else 214)
        for i, (key, label) in enumerate(PAGES, start=1):
            self._pages[key] = len(self._pages)
            self.nav.addItem(QListWidgetItem(label if self._embedded else f"{i:02d}   {label}"))
        body_layout.addWidget(self.nav)

        self.stack = QStackedWidget(body)
        self.stack.setObjectName("settingsStack")
        builders = {
            "general": self._build_general,
            "storage": self._build_storage,
            "categories": self._build_categories,
            "import": self._build_import,
            "playback": self._build_playback,
            "downloader": self._build_downloader,
            "resource_sites": self._build_resource_sites,
            "about": self._build_about,
        }
        for key, _label in PAGES:
            page = builders[key]()
            self.stack.addWidget(page)
        body_layout.addWidget(self.stack, 1)
        root.addWidget(body, 1)

        self.config_label = None
        self.btn_cancel = None
        self.btn_save = None
        if not self._embedded:
            footer = QFrame(self)
            footer.setObjectName("settingsFooter")
            f_layout = QHBoxLayout(footer)
            f_layout.setContentsMargins(24, 10, 24, 10)
            f_layout.setSpacing(10)
            self.config_label = QLabel(f"配置文件：{config_file()}", footer)
            self.config_label.setObjectName("hintLabel")
            self.config_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            f_layout.addWidget(self.config_label, 1)
            self.btn_cancel = QPushButton("取消", footer)
            self.btn_cancel.clicked.connect(self.reject)
            f_layout.addWidget(self.btn_cancel)
            self.btn_save = CutCornerButton("保存设置", footer, variant="primary")
            self.btn_save.setAutoDefault(False)
            self.btn_save.setDefault(False)
            self.btn_save.clicked.connect(self._on_save)
            f_layout.addWidget(self.btn_save)
            root.addWidget(footer)

        self.nav.currentRowChanged.connect(self._on_nav_changed)

    @staticmethod
    def _make_scroll() -> tuple[QScrollArea, QVBoxLayout]:
        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea#settingsScroll { background: transparent; border: none; }"
            "QScrollArea#settingsScroll > QWidget > QWidget { background: transparent; }"
        )
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(12)
        scroll.setWidget(inner)
        return scroll, layout

    @staticmethod
    def _page_header(layout: QVBoxLayout, title: str, desc: str) -> None:
        lbl = QLabel(title)
        lbl.setObjectName("settingsPageTitle")
        layout.addWidget(lbl)

    @staticmethod
    def _badge(text: str = "后续版本") -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("futureBadge")
        return lbl

    def _card(self, layout: QVBoxLayout, title: str | None = None, desc: str | None = None) -> QVBoxLayout:
        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)
        if title:
            lbl = QLabel(title)
            lbl.setObjectName("sectionTitle")
            card_layout.addWidget(lbl)
        layout.addWidget(card)
        return card_layout

    def _field_row(self, card_layout: QVBoxLayout, label: str, widget: QWidget, hint: str | None = None) -> None:
        row = QHBoxLayout()
        row.setSpacing(12)
        lbl = QLabel(label)
        lbl.setObjectName("fieldLabel")
        lbl.setMinimumWidth(148)
        row.addWidget(lbl)
        row.addWidget(widget, 1)
        card_layout.addLayout(row)
        if hint and not getattr(self, "_embedded", False):
            hint_row = QHBoxLayout()
            hint_row.setContentsMargins(148 + 12, 0, 0, 0)
            hint_label = QLabel(hint)
            hint_label.setObjectName("hintLabel")
            hint_label.setWordWrap(True)
            hint_row.addWidget(hint_label, 1)
            card_layout.addLayout(hint_row)
    def _future_card(
        self, layout: QVBoxLayout, title: str, desc: str, badge: str = "后续版本"
    ) -> None:
        return

    def _future_row(self, card_layout: QVBoxLayout, title: str, desc: str) -> None:
        frame = QFrame()
        frame.setObjectName("futureCard")
        fl = QHBoxLayout(frame)
        fl.setContentsMargins(12, 8, 12, 8)
        fl.setSpacing(10)
        fl.addLayout(self._labeled_text(title, desc), 1)
        fl.addWidget(self._badge(), 0, Qt.AlignmentFlag.AlignTop)
        card_layout.addWidget(frame)

    @staticmethod
    def _labeled_text(title: str, desc: str) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("futureTitle")
        box.addWidget(t)
        d = QLabel(desc)
        d.setObjectName("hintLabel")
        d.setWordWrap(True)
        box.addWidget(d)
        return box

    # ------------------------------------------------------------------ pages
    @staticmethod
    def _downloader_page_qss(mode: str) -> str:
        from dslb_downloader.ui.theme import build_qss as build_dl_qss

        return build_dl_qss(mode or "light")

    def _build_downloader(self) -> QWidget:
        from dslb_downloader.ui.pages.settings import SettingsPage

        page = SettingsPage(self._downloader_runtime, embedded=True)
        page.setStyleSheet(self._downloader_page_qss(self._downloader_runtime.theme))
        page.toast_requested.connect(self.toast_requested.emit)
        self.downloader_settings_page = page
        return page

    def _build_resource_sites(self) -> QWidget:
        from dslb_downloader.ui.pages.resource_sites import ResourceSitesPage

        page = ResourceSitesPage(self._downloader_runtime, embedded=True, show_accounts=True)
        page.setStyleSheet(self._downloader_page_qss(self._downloader_runtime.theme))
        page.toast_requested.connect(self.toast_requested.emit)
        self.resource_sites_page = page
        return page

    def set_downloader_theme(self, mode: str) -> None:
        mode = mode if mode in THEMES else "light"
        if self._downloader_runtime is not None:
            self._downloader_runtime.theme = mode
        qss = self._downloader_page_qss(mode)
        for name in ("downloader_settings_page", "resource_sites_page"):
            page = getattr(self, name, None)
            if page is not None:
                page.setStyleSheet(qss)
                if hasattr(page, "refresh"):
                    page.refresh()

    def _refresh_downloader_page(self, row: int) -> None:
        if not (0 <= row < len(PAGES)) or PAGES[row][0] not in ("downloader", "resource_sites"):
            return
        page = self.stack.widget(row)
        if page is not None and hasattr(page, "refresh"):
            page.refresh()

    def _shutdown_owned_downloader(self) -> None:
        if self._owns_downloader_runtime and self._downloader_runtime is not None:
            try:
                self._downloader_runtime.shutdown()
            except Exception:
                pass

    def done(self, result: int) -> None:  # noqa: D401
        self._shutdown_owned_downloader()
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._shutdown_owned_downloader()
        super().closeEvent(event)

    def _build_general(self) -> QWidget:
        scroll, layout = self._make_scroll()
        self._page_header(layout, "常规与外观", "调整启动视图、界面主题、侧栏和托盘行为；主题切换在保存后立即生效。")

        c1 = self._card(layout, "界面与启动")
        self.default_view_combo = QComboBox()
        self.default_view_combo.addItem("详细列表（表格）", "detail")
        self.default_view_combo.addItem("图标网格（封面缩略图）", "icon")
        self._field_row(
            c1,
            "启动默认视图",
            self.default_view_combo,
            "仅在启动时应用；管理带右侧 VIEW 按钮可在「详细 / 图标」之间随时切换（Ctrl+1 图标 / Ctrl+3 详细）。",
        )
        # 0.51.1：左轨缩小功能取消；保留隐藏控件兼容旧配置/旧测试，不再提供收起选项。
        self.show_sidebar_check = QCheckBox("左侧入口栏固定展开")
        self.show_sidebar_check.setChecked(True)
        self.show_sidebar_check.hide()
        c1.addWidget(self.show_sidebar_check)
        self.theme_combo = QComboBox()
        for key, label in THEME_LABELS.items():
            self.theme_combo.addItem(label, key)
            idx = self.theme_combo.count() - 1
            self.theme_combo.setItemData(idx, THEME_SOURCES.get(key, ""), Qt.ItemDataRole.ToolTipRole)
        self._field_row(
            c1,
            "界面主题",
            self.theme_combo,
            "17 套配色（默认浅色已降低亮度、默认深色更黑）；选中即应用到所有页面并写入 config.json。",
        )
        bg_head = QHBoxLayout()
        bg_head.setContentsMargins(0, 0, 0, 0)
        bg_head.setSpacing(10)
        bg_lbl = QLabel("自定义背景图")
        bg_lbl.setObjectName("fieldLabel")
        bg_lbl.setMinimumWidth(148)
        bg_head.addWidget(bg_lbl)
        self.bg_preview = QLabel("无背景")
        self.bg_preview.setObjectName("bgPreview")
        self.bg_preview.setFixedSize(96, 54)
        self.bg_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bg_head.addWidget(self.bg_preview)
        self.bg_image_label = QLabel("未设置")
        self.bg_image_label.setObjectName("fieldLabel")
        self.bg_image_label.setMinimumWidth(0)
        self.bg_image_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.bg_image_label.setWordWrap(False)
        bg_head.addWidget(self.bg_image_label, 1)
        c1.addLayout(bg_head)
        bg_actions = QHBoxLayout()
        bg_actions.setContentsMargins(0, 0, 0, 0)
        bg_actions.setSpacing(8)
        bg_actions.addStretch(1)
        self.btn_choose_bg = QPushButton("选择图片…")
        self.btn_choose_bg.setAutoDefault(False)
        self.btn_choose_bg.setToolTip("从本机选择图片作为主窗口底层背景（png/jpg/webp/bmp）")
        self.btn_choose_bg.clicked.connect(lambda _checked=False: self._choose_background_image())
        bg_actions.addWidget(self.btn_choose_bg)
        self.btn_lib_bg = QPushButton("从库中选择…")
        self.btn_lib_bg.setAutoDefault(False)
        self.btn_lib_bg.setToolTip("从资料库内的图片条目或封面中选择背景（无需复制文件）")
        self.btn_lib_bg.clicked.connect(lambda _checked=False: self._choose_background_from_library())
        bg_actions.addWidget(self.btn_lib_bg)
        self.btn_clear_bg = QPushButton("清除")
        self.btn_clear_bg.setAutoDefault(False)
        self.btn_clear_bg.setToolTip("移除自定义背景图，恢复纯主题画布")
        self.btn_clear_bg.clicked.connect(lambda _checked=False: self._clear_background_image())
        bg_actions.addWidget(self.btn_clear_bg)
        c1.addLayout(bg_actions)
        opacity_host = QWidget()
        opacity_row = QHBoxLayout(opacity_host)
        opacity_row.setContentsMargins(0, 0, 0, 0)
        opacity_row.setSpacing(10)
        self.bg_opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.bg_opacity_slider.setObjectName("bgOpacitySlider")
        self.bg_opacity_slider.setRange(BACKGROUND_OPACITY_MIN, BACKGROUND_OPACITY_MAX)
        self.bg_opacity_slider.setSingleStep(5)
        self.bg_opacity_slider.setToolTip("0% 隐藏背景图，100% 最明显；文字与控件始终在上层并保持主题配色")
        opacity_row.addWidget(self.bg_opacity_slider, 1)
        self.bg_opacity_label = QLabel(f"{BACKGROUND_OPACITY_DEFAULT}%")
        self.bg_opacity_label.setObjectName("fieldLabel")
        self.bg_opacity_label.setMinimumWidth(50)
        self.bg_opacity_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        opacity_row.addWidget(self.bg_opacity_label)
        self.bg_opacity_slider.valueChanged.connect(self._on_bg_opacity_changed)
        self._field_row(c1, "背景图可见度", opacity_host, "与主题互不冲突：背景图在下，主题表面按可见度半透明透出图片")

        c2 = self._card(layout, "关闭与托盘")
        self.close_to_tray_check = QCheckBox("关闭主窗口时最小化到系统托盘（不退出程序）")
        c2.addWidget(self.close_to_tray_check)

        c3 = self._card(layout, "图标视图")
        icon_row = QHBoxLayout()
        icon_row.setSpacing(10)
        icon_lbl = QLabel("缩略图大小")
        icon_lbl.setObjectName("fieldLabel")
        icon_lbl.setMinimumWidth(148)
        icon_row.addWidget(icon_lbl)
        self.icon_size_slider = QSlider(Qt.Orientation.Horizontal)
        self.icon_size_slider.setObjectName("iconSizeSlider")
        self.icon_size_slider.setRange(ICON_SIZE_MIN, ICON_SIZE_MAX)
        self.icon_size_slider.setSingleStep(8)
        self.icon_size_slider.setPageStep(32)
        self.icon_size_slider.setToolTip("调整图标网格的缩略图边长（120–320 px），保存后立即生效")
        icon_row.addWidget(self.icon_size_slider, 1)
        self.icon_size_label = QLabel(f"{ICON_SIZE_DEFAULT} px")
        self.icon_size_label.setObjectName("fieldLabel")
        self.icon_size_label.setMinimumWidth(60)
        self.icon_size_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        icon_row.addWidget(self.icon_size_label)
        c3.addLayout(icon_row)
        preview_row = QVBoxLayout()
        preview_row.setContentsMargins(0, 4, 0, 2)
        preview_row.setSpacing(6)
        self.icon_preview_frame = QFrame()
        self.icon_preview_frame.setObjectName("iconPreviewTile")
        preview_layout = QVBoxLayout(self.icon_preview_frame)
        preview_layout.setContentsMargins(8, 8, 8, 8)
        self.icon_preview_label = QLabel("示例封面", self.icon_preview_frame)
        self.icon_preview_label.setObjectName("iconPreviewLabel")
        self.icon_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview_layout.addWidget(self.icon_preview_label)
        preview_row.addWidget(self.icon_preview_frame, 0, Qt.AlignmentFlag.AlignLeft)
        self.icon_preview_caption = QLabel("")
        self.icon_preview_caption.setObjectName("hintLabel")
        self.icon_preview_caption.setWordWrap(True)
        preview_row.addWidget(self.icon_preview_caption)
        c3.addLayout(preview_row)
        self.icon_size_slider.valueChanged.connect(self._on_icon_size_changed)

        self._future_card(layout, "语言与区域", "切换界面语言（简体中文 / English）与日期格式。")
        self._future_card(layout, "强调色自定义与界面缩放", "自定义强调色（当前为蓝色信号）、界面缩放比例与紧凑密度。")
        self._future_card(layout, "快捷键自定义", "自定义导入、搜索、视图切换等操作的快捷键。")
        layout.addStretch(1)
        return scroll

    def _build_storage(self) -> QWidget:
        scroll, layout = self._make_scroll()
        self._page_header(layout, "库与存储", "查看内容库位置与占用，打开目录，执行在线备份、缓存清理与索引重建。")

        c1 = self._card(layout, "当前内容库")
        self.vault_path_label = QLabel(str(self.vault.root))
        self.vault_path_label.setWordWrap(True)
        self.vault_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._field_row(c1, "库目录", self.vault_path_label)
        cfg_label = QLabel(str(config_file()))
        cfg_label.setWordWrap(True)
        cfg_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._field_row(c1, "配置文件", cfg_label)
        self.stats_label = QLabel("—")
        self._field_row(c1, "库统计", self.stats_label)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_open_vault = QPushButton("打开库目录")
        self.btn_open_vault.clicked.connect(lambda: self._open_dir(self.vault.root))
        row.addWidget(self.btn_open_vault)
        self.btn_open_config = QPushButton("打开配置目录")
        self.btn_open_config.clicked.connect(lambda: self._open_dir(config_file().parent))
        row.addWidget(self.btn_open_config)
        self.btn_open_backups = QPushButton("打开备份目录")
        self.btn_open_backups.clicked.connect(lambda: self._open_dir(self.vault.layout.backups_dir))
        row.addWidget(self.btn_open_backups)
        row.addStretch(1)
        c1.addLayout(row)
        c2 = self._card(
            layout,
            "维护",
        )
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.btn_backup = QPushButton("立即备份目录数据库")
        self.btn_backup.setToolTip("SQLite 在线备份到 .vault/backups/catalog-manual-时间.db")
        self.btn_backup.clicked.connect(self._on_backup)
        row2.addWidget(self.btn_backup)
        self.btn_library_health = QPushButton("库体检…")
        self.btn_library_health.setToolTip("只读检查缺失资产/孤儿文件/坏缩略图/重复项，并按确认隔离或重置")
        self.btn_library_health.clicked.connect(self._on_library_health)
        row2.addWidget(self.btn_library_health)
        self.btn_clear_thumbs = QPushButton("清理缩略图缓存")
        self.btn_clear_thumbs.setToolTip("删除 .vault/thumbs 下的缩略图并重置封面状态，下次刷新按需重生成")
        self.btn_clear_thumbs.clicked.connect(self._on_clear_thumbs)
        row2.addWidget(self.btn_clear_thumbs)
        self.btn_rebuild_index = QPushButton("重建搜索索引")
        self.btn_rebuild_index.setToolTip("按当前条目与标签重建 FTS5 搜索索引")
        self.btn_rebuild_index.clicked.connect(self._on_rebuild_index)
        row2.addWidget(self.btn_rebuild_index)
        row2.addStretch(1)
        c2.addLayout(row2)
        c3 = self._card(layout, "回收站")
        self.trash_retention_spin = QSpinBox()
        self.trash_retention_spin.setObjectName("trashRetentionDaysSpin")
        self.trash_retention_spin.setRange(TRASH_RETENTION_DAYS_MIN, TRASH_RETENTION_DAYS_MAX)
        self.trash_retention_spin.setSingleStep(1)
        self.trash_retention_spin.setSuffix(" 天")
        self.trash_retention_spin.setSpecialValueText("不自动清理")
        self.trash_retention_spin.setToolTip("超过保留天数的回收站条目会在启动、打开回收站或保存设置时自动永久清理；0 = 不自动清理")
        self._field_row(c3, "保留天数", self.trash_retention_spin)
        self.trash_max_spin = QSpinBox()
        self.trash_max_spin.setObjectName("trashMaxMbSpin")
        self.trash_max_spin.setRange(TRASH_MAX_MB_MIN, TRASH_MAX_MB_MAX)
        self.trash_max_spin.setSingleStep(256)
        self.trash_max_spin.setSuffix(" MB")
        self.trash_max_spin.setSpecialValueText("不限")
        self.trash_max_spin.setToolTip("回收站总占用超过上限时从最早的条目开始清理（始终保留最新 1 条）；0 = 不限")
        self._field_row(c3, "容量上限", self.trash_max_spin)
        trash_hint = QLabel("达到保留天数或容量上限的旧条目会被永久清理（始终保留最新 1 条）；原始来源文件不受影响。")
        trash_hint.setObjectName("hintLabel")
        trash_hint.setWordWrap(True)
        c3.addWidget(trash_hint)
        self._future_card(layout, "切换内容库位置 / 多库管理", "在设置里选择或移动另一个内容库目录，支持多库切换。")
        self._future_card(layout, "配置导出与恢复", "导出全部设置、分类与标签预设，换机后一键恢复。")
        layout.addStretch(1)
        self._refresh_stats()
        return scroll

    def _build_categories(self) -> QWidget:
        scroll, layout = self._make_scroll()
        self._page_header(
            layout,
            "内容分类",
            "新增、改名、排序自定义内容分类；内置分类可改名但不可删除。更改立即写入库并同步侧栏、导入与批量整理。",
        )
        c1 = self._card(layout, "分类列表")
        self.category_list = QListWidget()
        self.category_list.setObjectName("settingsList")
        self.category_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.category_list.setIconSize(QSize(26, 26))
        self.category_list.setFixedHeight(38 * 10 + 16)
        self.category_list.itemSelectionChanged.connect(self._on_category_selection_changed)
        c1.addWidget(self.category_list)
        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.btn_rename_category = QPushButton("重命名…")
        self.btn_rename_category.setAutoDefault(False)
        self.btn_rename_category.clicked.connect(self._rename_category)
        action_row.addWidget(self.btn_rename_category)
        self.btn_delete_category = QPushButton("删除分类…")
        self.btn_delete_category.setAutoDefault(False)
        self.btn_delete_category.setToolTip("仅自定义且没有条目的分类可删除；内置分类不可删除")
        self.btn_delete_category.clicked.connect(self._delete_category)
        action_row.addWidget(self.btn_delete_category)
        self.btn_category_up = QPushButton("上移")
        self.btn_category_up.setAutoDefault(False)
        self.btn_category_up.clicked.connect(lambda: self._move_category(-1))
        action_row.addWidget(self.btn_category_up)
        self.btn_category_down = QPushButton("下移")
        self.btn_category_down.setAutoDefault(False)
        self.btn_category_down.clicked.connect(lambda: self._move_category(1))
        action_row.addWidget(self.btn_category_down)
        action_row.addStretch(1)
        c1.addLayout(action_row)

        c2 = self._card(layout, "新增自定义分类")
        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.new_category_edit = QLineEdit()
        self.new_category_edit.setPlaceholderText("新分类名称（例如：画集、有声书）")
        self.new_category_edit.setMaxLength(24)
        self.new_category_edit.returnPressed.connect(self._add_category)
        add_row.addWidget(self.new_category_edit, 1)
        self.new_category_family = QComboBox()
        for family_key, family_label in FAMILY_LABELS.items():
            self.new_category_family.addItem(family_label, family_key)
        default_idx = self.new_category_family.findData("other")
        if default_idx >= 0:
            self.new_category_family.setCurrentIndex(default_idx)
        self.new_category_family.setToolTip("媒体形态：决定可接受的导入文件类型与内置打开方式（如漫画归档/音频/电子书）")
        add_row.addWidget(self.new_category_family)
        self.btn_add_category = QPushButton("添加分类")
        self.btn_add_category.setObjectName("primaryButton")
        self.btn_add_category.setAutoDefault(False)
        self.btn_add_category.clicked.connect(self._add_category)
        add_row.addWidget(self.btn_add_category)
        c2.addLayout(add_row)
        self.category_feedback = QLabel("")
        self.category_feedback.setObjectName("hintLabel")
        self.category_feedback.setWordWrap(True)
        c2.addWidget(self.category_feedback)
        self._reload_category_list()
        layout.addStretch(1)
        return scroll

    def _reload_category_list(self, select_key: str | None = None) -> None:
        if select_key is None:
            select_key = self._selected_category_key()
        try:
            cats = self.vault.catalog.list_categories(enabled_only=False)
            counts = self.vault.catalog.counts_by_kind()
        except Exception as exc:
            cats, counts = [], {}
            self.category_feedback.setText(f"读取分类失败：{exc}")
        self.category_list.blockSignals(True)
        self.category_list.clear()
        target_row = -1
        for idx, cat in enumerate(cats):
            key = str(cat["key"])
            label = str(cat["label"])
            family = FAMILY_LABELS.get(str(cat.get("family") or ""), str(cat.get("family") or ""))
            count = int(counts.get(key, 0))
            li = QListWidgetItem(f"{label} · {family} · {count} 项    {key}")
            li.setData(Qt.ItemDataRole.UserRole, key)
            li.setIcon(KindIconFactory.icon(key))
            li.setSizeHint(QSize(10, 38))
            self.category_list.addItem(li)
            if key == select_key:
                target_row = idx
        self.category_list.blockSignals(False)
        if target_row >= 0:
            self.category_list.setCurrentRow(target_row)
        elif self.category_list.count():
            self.category_list.setCurrentRow(0)
        self._on_category_selection_changed()

    def _selected_category_key(self) -> str | None:
        row = self.category_list.currentRow()
        item = self.category_list.item(row) if row >= 0 else None
        if item is None:
            return None
        return str(item.data(Qt.ItemDataRole.UserRole) or "") or None

    def _selected_category(self) -> dict | None:
        key = self._selected_category_key()
        if not key:
            return None
        try:
            return self.vault.catalog.get_category(key)
        except Exception:
            return None

    def _on_category_selection_changed(self) -> None:
        cat = self._selected_category()
        row = self.category_list.currentRow()
        count = self.category_list.count()
        self.btn_rename_category.setEnabled(cat is not None)
        self.btn_delete_category.setEnabled(bool(cat is not None and not int(cat.get("builtin") or 0)))
        self.btn_category_up.setEnabled(bool(cat is not None and row > 0))
        self.btn_category_down.setEnabled(bool(cat is not None and 0 <= row < count - 1))

    def _mark_library_changed(self) -> None:
        self.library_changed = True
        self._refresh_stats()

    def _add_category(self) -> None:
        text = self.new_category_edit.text()
        family = str(self.new_category_family.currentData() or "other")
        try:
            cat = self.vault.catalog.create_category(text, family)
        except Exception as exc:
            self.category_feedback.setText(f"无法添加分类：{exc}")
            return
        self.new_category_edit.clear()
        self._reload_category_list(str(cat["key"]))
        self.category_feedback.setText(f"已添加分类「{cat['label']}」")
        self._mark_library_changed()

    def _rename_category(self) -> None:
        cat = self._selected_category()
        if cat is None:
            return
        text, ok = QInputDialog.getText(
            self, "重命名分类", "分类名称：", text=str(cat.get("label") or "")
        )
        if not ok:
            return
        try:
            updated = self.vault.catalog.rename_category(str(cat["key"]), text)
        except Exception as exc:
            self.category_feedback.setText(f"无法重命名：{exc}")
            return
        self._reload_category_list(str(updated["key"]))
        self.category_feedback.setText(f"已重命名为「{updated['label']}」")
        self._mark_library_changed()

    def _delete_category(self) -> None:
        cat = self._selected_category()
        if cat is None:
            return
        if int(cat.get("builtin") or 0):
            self.category_feedback.setText("内置分类不能删除，只能重命名")
            return
        answer = QMessageBox.question(
            self,
            "删除分类",
            f"确定删除自定义分类「{cat['label']}」吗？\n仅当该分类下没有条目时才允许删除。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.vault.catalog.delete_category(str(cat["key"]))
        except Exception as exc:
            self.category_feedback.setText(f"无法删除分类：{exc}")
            return
        self._reload_category_list()
        self.category_feedback.setText(f"已删除分类「{cat['label']}」")
        self._mark_library_changed()

    def _move_category(self, delta: int) -> None:
        row = self.category_list.currentRow()
        count = self.category_list.count()
        target = row + int(delta)
        if row < 0 or target < 0 or target >= count or delta == 0:
            return
        keys = [
            str(self.category_list.item(i).data(Qt.ItemDataRole.UserRole) or "")
            for i in range(count)
        ]
        if not keys[row] or not keys[target]:
            return
        keys[row], keys[target] = keys[target], keys[row]
        self.vault.catalog.reorder_categories(keys)
        self._reload_category_list(keys[target])
        self.category_feedback.setText("已调整分类顺序")
        self._mark_library_changed()

    def _build_import(self) -> QWidget:
        scroll, layout = self._make_scroll()
        self._page_header(layout, "导入与识别", "管理导入时的探测与缩略图缓存策略；媒体识别格式覆盖见 docs/IMPORT_SYSTEM.md。")

        c1 = self._card(layout, "探测与缩略图")
        self.auto_thumbnails_check = QCheckBox("浏览时自动生成缩略图 / 封面")
        self.auto_thumbnails_check.setToolTip("关闭后仅使用已有缓存")
        c1.addWidget(self.auto_thumbnails_check)

        self._future_card(layout, "自动监视文件夹", "指定文件夹新增文件时自动进入导入弹窗或按规则入库。")
        self._future_card(layout, "导入命名与整理规则", "按电影/剧集/音乐命名模板自动重命名与分目录（参考 Calibre、Jellyfin 模板）。")
        self._future_card(layout, "拖拽文件进主窗口", "把文件或文件夹拖进窗口时直接打开导入弹窗。")
        self._future_card(layout, "元数据自动刮削", "从 Bangumi / TMDB / MusicBrainz 拉取封面、简介、集数等元数据（先预览再写入）。")
        layout.addStretch(1)
        return scroll

    def _disabled_combo(self, items: list[str]) -> QComboBox:
        combo = QComboBox()
        combo.addItems(items)
        combo.setEnabled(False)
        return combo

    def _build_playback(self) -> QWidget:
        scroll, layout = self._make_scroll()
        self._page_header(
            layout,
            "播放与阅读",
            "",
        )
        c = self._card(layout, "内置播放与阅读")
        self.playback_video_combo = self._disabled_combo(["libmpv gpu-next/D3D11（当前）", "QtMultimedia FFmpeg（回退）"])
        self._field_row(c, "视频播放引擎", self.playback_video_combo)
        self.playback_audio_combo = self._disabled_combo(["libmpv 内置音频（当前）", "外部播放器（右键可选）"])
        self._field_row(c, "音频播放方式", self.playback_audio_combo)
        self.manga_mode_combo = self._disabled_combo(
            ["双页（当前可用）", "单页（当前默认）", "连续卷轴（后续）", "从右到左 RTL（当前可切换）"]
        )
        self._field_row(c, "漫画默认阅读模式", self.manga_mode_combo)
        self.pdf_engine_combo = self._disabled_combo(["pypdfium2 / PDFium（当前已接入）"])
        self._field_row(c, "PDF 渲染引擎", self.pdf_engine_combo)
        self.epub_engine_combo = self._disabled_combo(["Qt 富文本（当前轻量回退）", "QtWebEngine + foliate-js（后续）"])
        self._field_row(c, "EPUB 排版与阅读", self.epub_engine_combo)
        self.resume_check = QCheckBox("自动记忆播放 / 阅读进度（当前已启用）")
        self.resume_check.setChecked(True)
        self.resume_check.setEnabled(False)
        c.addWidget(self.resume_check)
        self._future_card(layout, "自定义播放器与扩展名关联", "后续可指定外部播放器路径、按扩展名绑定程序与参数。")
        self._future_card(layout, "字幕、音轨与画面", "内置播放器后续高级增强：ASS 特效字幕、多音轨切换、强制硬件解码与画面比例（当前 QtMultimedia 自动处理基础音视频与常见容器）。")
        layout.addStretch(1)
        return scroll

    def _build_about(self) -> QWidget:
        scroll, layout = self._make_scroll()
        self._page_header(layout, "关于 DSLB", f"{APP_NAME} — 本地内容库与订阅中心")
        c1 = self._card(layout, f"{APP_NAME} · DSLB")
        for line in (
            f"版本：{__version__} · 本地内容库 / 播放与阅读中心 / 下载与订阅工作台",
            "技术栈：Python 3.13 · PySide6（Qt 6）· SQLite FTS5 · PyAV（FFmpeg）· libmpv · Pillow / pillow-heif · rawpy",
            "本地优先：内容、封面、进度、设置与下载数据保存在你的主库中，不上传云端。",
            "开源组件：PySide6（LGPL-3.0）、libmpv / FFmpeg、7-Zip、yt-dlp（Unlicense）、libtorrent（BSD-3-Clause）等；版权归原作者所有。",
            AUTHOR_CREDIT,
            COPYRIGHT_LINE,
        ):
            lbl = QLabel(line)
            lbl.setWordWrap(True)
            c1.addWidget(lbl)
            if line == AUTHOR_CREDIT:
                gh = QLabel(
                    f'GitHub：<a href="{OWNER_GITHUB_URL}">HATAYA-Xiao</a> · '
                    f'<a href="{GITHUB_URL}">予诺-Fathom</a>',
                    self,
                )
                gh.setOpenExternalLinks(True)
                gh.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
                c1.addWidget(gh)
        docs = Path(__file__).resolve().parents[3] / "docs"
        if docs.exists():
            row_btn = QHBoxLayout()
            btn_docs = QPushButton("打开文档目录")
            btn_docs.clicked.connect(self._open_docs)
            row_btn.addWidget(btn_docs)
            row_btn.addStretch(1)
            c1.addLayout(row_btn)
        else:
            note = QLabel("《使用说明》与《用户声明》位于安装目录。")
            note.setWordWrap(True)
            c1.addWidget(note)
        layout.addStretch(1)
        return scroll

    # ---------------------------------------------------------------- logic
    def _set_background_label(self) -> None:
        if not hasattr(self, "bg_image_label"):
            return
        path = str(getattr(self, "_background_image", "") or "")
        if not path:
            self.bg_image_label.setText("未设置")
            self.bg_image_label.setToolTip("")
            return
        self.bg_image_label.setText(Path(path).name)
        self.bg_image_label.setToolTip(path)

    def _theme_tokens(self) -> dict:
        theme = str(getattr(self._config, "theme", "light") or "light")
        return tokens(theme if theme in THEMES else "light")

    def _refresh_background_preview(self) -> None:
        """在设置页内实时预览背景图叠加在主题纸面上的可见度。"""
        if not hasattr(self, "bg_preview"):
            return
        path = str(getattr(self, "_background_image", "") or "")
        image = QPixmap(path) if path else QPixmap()
        if image.isNull():
            self.bg_preview.setPixmap(QPixmap())
            self.bg_preview.setText("无背景")
            return
        width, height = self.bg_preview.width(), self.bg_preview.height()
        pix = QPixmap(width, height)
        pix.fill(QColor(self._theme_tokens()["paper"]))
        visibility = (
            clamp_background_opacity(self.bg_opacity_slider.value()) / 100.0
            if hasattr(self, "bg_opacity_slider") else 0.0
        )
        scaled = image.scaled(
            width, height,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter = QPainter(pix)
        painter.setOpacity(max(0.0, min(1.0, visibility)))
        painter.drawPixmap((width - scaled.width()) // 2, (height - scaled.height()) // 2, scaled)
        painter.end()
        self.bg_preview.setText("")
        self.bg_preview.setPixmap(pix)

    def _sync_background_controls(self) -> None:
        has_image = bool(getattr(self, "_background_image", ""))
        if hasattr(self, "btn_clear_bg"):
            self.btn_clear_bg.setEnabled(has_image)
        if hasattr(self, "bg_opacity_slider"):
            self.bg_opacity_slider.setEnabled(has_image)

    def _on_bg_opacity_changed(self, value: int) -> None:
        self.bg_opacity_label.setText(f"{int(value)}%")
        self._refresh_background_preview()
        self._schedule_auto_persist()

    def _update_icon_preview(self, size: int) -> None:
        if not hasattr(self, "icon_preview_frame"):
            return
        width = clamp_icon_size(size)
        height = max(90, int(round(width * 0.75)))
        self.icon_preview_frame.setFixedSize(width, height)
        self.icon_preview_caption.setText(
            f"演示大小：{width} × {height} px\n实际图标视图按此尺寸排列缩略图。"
        )

    def _on_icon_size_changed(self, value: int) -> None:
        self.icon_size_label.setText(f"{int(value)} px")
        self._update_icon_preview(int(value))
        self._schedule_auto_persist()

    def _set_background_image(self, path: str) -> None:
        self._background_image = str(path or "")
        self._set_background_label()
        self._refresh_background_preview()
        self._sync_background_controls()
        self._auto_persist()

    def _choose_background_image(self) -> None:
        start = str(Path(self._background_image).parent) if self._background_image else str(self.vault.root)
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择背景图片",
            start,
            "图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.jfif *.tif *.tiff);;所有文件 (*.*)",
        )
        if not path:
            return
        if not Path(path).is_file():
            QMessageBox.warning(self, "无法读取图片", f"找不到图片文件：\n{path}")
            return
        self._set_background_image(str(Path(path)))

    def _library_background_candidates(self) -> list[tuple[str, str]]:
        """返回 (显示名, 库内图片路径) 列表：图片资产优先，其次条目封面/缩略图。"""
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        root = self.vault.root.resolve()
        try:
            rows = self.vault.catalog.conn.execute(
                "SELECT i.title, i.cover_rel, a.rel_path "
                "FROM items i LEFT JOIN assets a ON a.item_id = i.id AND a.kind = 'image' "
                "ORDER BY i.title COLLATE NOCASE"
            ).fetchall()
        except Exception:
            rows = []
        for row in rows:
            title = str(row["title"] or "未命名")
            for rel in (row["rel_path"], row["cover_rel"]):
                if not rel:
                    continue
                try:
                    path = (self.vault.root / str(rel)).resolve()
                    path.relative_to(root)
                except (ValueError, OSError):
                    continue
                key = str(path)
                if not path.is_file() or key in seen:
                    continue
                seen.add(key)
                out.append((f"{title} · {path.name}", key))
                break
        return out

    def _choose_background_from_library(self) -> None:
        candidates = self._library_background_candidates()
        if not candidates:
            QMessageBox.information(
                self, "库里没有图片", "当前资料库里没有可用作背景的图片条目或封面。"
            )
            return
        picker = _BackgroundImagePicker(candidates, self)
        if int(picker.exec()) != int(QDialog.DialogCode.Accepted):
            return
        path = picker.selected_path()
        if path and Path(path).is_file():
            self._set_background_image(path)

    def _clear_background_image(self) -> None:
        self._background_image = ""
        self._set_background_label()
        self._refresh_background_preview()
        self._sync_background_controls()
        self._auto_persist()

    def _load_from_config(self) -> None:
        idx = self.default_view_combo.findData(
            self._config.default_view if self._config.default_view in ("icon", "detail") else "detail"
        )
        if idx >= 0:
            self.default_view_combo.setCurrentIndex(idx)
        self.show_sidebar_check.setChecked(True)
        theme_idx = self.theme_combo.findData(getattr(self._config, "theme", "light"))
        if theme_idx >= 0:
            self.theme_combo.setCurrentIndex(theme_idx)
        self.close_to_tray_check.setChecked(bool(self._config.close_to_tray))
        self.auto_thumbnails_check.setChecked(bool(self._config.auto_thumbnails))
        self._background_image = str(getattr(self._config, "background_image", "") or "")
        self._set_background_label()
        opacity = clamp_background_opacity(
            getattr(self._config, "background_opacity", BACKGROUND_OPACITY_DEFAULT)
        )
        self.bg_opacity_slider.blockSignals(True)
        self.bg_opacity_slider.setValue(opacity)
        self.bg_opacity_slider.blockSignals(False)
        self.bg_opacity_label.setText(f"{opacity}%")
        self._refresh_background_preview()
        self._sync_background_controls()
        size = clamp_icon_size(getattr(self._config, "icon_size", ICON_SIZE_DEFAULT))
        self.icon_size_slider.blockSignals(True)
        self.icon_size_slider.setValue(size)
        self.icon_size_slider.blockSignals(False)
        self.icon_size_label.setText(f"{size} px")
        self._update_icon_preview(size)
        self.trash_retention_spin.setValue(clamp_trash_retention_days(
            getattr(self._config, "trash_retention_days", TRASH_RETENTION_DAYS_DEFAULT)
        ))
        self.trash_max_spin.setValue(clamp_trash_max_mb(
            getattr(self._config, "trash_max_mb", TRASH_MAX_MB_DEFAULT)
        ))

    def set_page(self, key: str) -> None:
        idx = self._pages.get(key, 0)
        self.nav.setCurrentRow(idx)
        self.stack.setCurrentIndex(idx)
        self._refresh_downloader_page(idx)

    def current_page_key(self) -> str:
        row = self.nav.currentRow()
        if 0 <= row < len(PAGES):
            return PAGES[row][0]
        return "general"

    def _on_nav_changed(self, row: int) -> None:
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)
        if 0 <= row < len(PAGES) and PAGES[row][0] == "storage":
            self._refresh_stats()
        self._refresh_downloader_page(row)

    def _refresh_stats(self) -> None:
        try:
            stats = self.vault.catalog.stats()
            self.stats_label.setText(
                f"{stats.get('items', 0)} 个条目 · {stats.get('assets', 0)} 个文件 · {format_size(stats.get('bytes', 0))}"
            )
        except Exception as exc:
            self.stats_label.setText(f"读取统计失败：{exc}")

    def _open_dir(self, path: Path) -> None:
        try:
            path = Path(path)
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception as exc:
            QMessageBox.warning(self, "无法打开目录", f"{path}\n{exc}")

    def _open_docs(self) -> None:
        docs = Path(__file__).resolve().parents[3] / "docs"
        if not docs.exists():
            QMessageBox.information(self, "文档目录", "源码仓库的 docs 目录不存在（可能是安装版）。")
            return
        self._open_dir(docs)

    def _on_backup(self) -> None:
        try:
            dest = self.vault.backup_catalog("manual")
        except Exception as exc:
            QMessageBox.warning(self, "备份失败", f"无法备份目录数据库：\n{exc}")
            return
        self._refresh_stats()
        QMessageBox.information(self, "备份完成", f"已备份目录数据库到：\n{dest}")

    def _on_clear_thumbs(self) -> None:
        try:
            removed = self._thumbs.clear_cache()
        except Exception as exc:
            QMessageBox.warning(self, "清理失败", f"无法清理缩略图缓存：\n{exc}")
            return
        # 缩略图缓存和 cover_rel 已重置：标记资料库需要刷新，返回后重建图标与角标。
        self._mark_library_changed()
        QMessageBox.information(
            self,
            "缓存已清理",
            f"已清理 {removed} 个缩略图文件，并重置条目的封面状态。\n返回主界面刷新后会按需重新生成。",
        )

    def _on_library_health(self) -> None:
        from .library_health_dialog import LibraryHealthDialog

        dialog = LibraryHealthDialog(self.vault.catalog, self.vault.root, self)
        dialog.changed.connect(self._on_library_health_changed)
        dialog.exec()
        self._refresh_stats()

    def _on_library_health_changed(self) -> None:
        self._mark_library_changed()

    def _on_rebuild_index(self) -> None:
        try:
            count = self.vault.catalog.rebuild_search_index()
        except Exception as exc:
            QMessageBox.warning(self, "重建失败", f"无法重建搜索索引：\n{exc}")
            return
        self._refresh_stats()
        QMessageBox.information(self, "索引已重建", f"已按当前条目与标签重建 {count} 个条目的搜索索引。")

    def _on_save(self) -> None:
        if self._persist_config():
            self.accept()

    def _persist_config(self) -> bool:
        try:
            new_config = replace(
                self._config,
                default_view=str(self.default_view_combo.currentData() or "detail"),
                show_sidebar=True,
                close_to_tray=self.close_to_tray_check.isChecked(),
                auto_thumbnails=self.auto_thumbnails_check.isChecked(),
                theme=str(self.theme_combo.currentData() or "light"),
                icon_size=int(self.icon_size_slider.value()),
                trash_retention_days=clamp_trash_retention_days(self.trash_retention_spin.value()),
                trash_max_mb=clamp_trash_max_mb(self.trash_max_spin.value()),
                background_image=str(getattr(self, "_background_image", "") or ""),
                background_opacity=clamp_background_opacity(self.bg_opacity_slider.value()),
            )
            save_config(new_config)
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", f"无法写入配置：\n{exc}")
            return False
        self._config = new_config
        if (
            self._downloader_runtime is not None
            and self._downloader_runtime.theme != new_config.theme
        ):
            self.set_downloader_theme(new_config.theme)
        self._refresh_background_preview()
        return True

    def _wire_autosave(self) -> None:
        """内嵌设置页无「保存/取消」按钮：单值项改动即时保存。"""
        if not self._embedded:
            return
        for signal in (
            self.default_view_combo.currentIndexChanged,
            self.theme_combo.currentIndexChanged,
            self.show_sidebar_check.toggled,
            self.close_to_tray_check.toggled,
            self.auto_thumbnails_check.toggled,
            self.trash_retention_spin.valueChanged,
            self.trash_max_spin.valueChanged,
        ):
            signal.connect(self._auto_persist)
        self.icon_size_slider.valueChanged.connect(self._schedule_auto_persist)
        self.bg_opacity_slider.valueChanged.connect(self._schedule_auto_persist)

    def _schedule_auto_persist(self, *_args) -> None:
        """滑块拖动期间合并保存/应用，避免每移动一格都写配置和重算界面。"""
        if not self._embedded or self._autosaving:
            return
        self._pending_auto_persist = True
        self._auto_persist_timer.start()

    def _flush_auto_persist(self) -> None:
        if not self._embedded or not getattr(self, "_pending_auto_persist", False):
            return
        self._pending_auto_persist = False
        self._auto_persist()

    def _auto_persist(self, *_args) -> None:
        self._pending_auto_persist = False
        try:
            self._auto_persist_timer.stop()
        except Exception:
            pass
        if not self._embedded or self._autosaving:
            return
        self._autosaving = True
        try:
            if self._persist_config():
                self.config_changed.emit(self.config())
        finally:
            self._autosaving = False

    def config(self) -> AppConfig:
        return AppConfig(**asdict(self._config))

    def sync_config(self, config: AppConfig) -> None:
        """外部（主窗口）改了配置后，内嵌设置页重载显示值，不触发即时保存。"""
        self._config = AppConfig(**asdict(config))
        self._autosaving = True
        try:
            self._load_from_config()
            self._refresh_stats()
            if (
                self._downloader_runtime is not None
                and self._downloader_runtime.theme != self._config.theme
            ):
                self.set_downloader_theme(self._config.theme)
        finally:
            self._autosaving = False
