"""内置 DSLB-Downloader 0.14.0：DSLB 主窗口「下载与订阅」工作区。

0.51.0 交互定稿 A：
- 不再有 Downloader 自己的侧栏/品牌头/主题开关；整块工作区只有顶部搜索栏 + 一个切换按钮；
- 搜索态（默认）与队列态（下载队列 + 已完成/入库 + 订阅信息）在同一内容区整页切换；
- 右上角按钮在「下载队列图标」与「搜索图标」之间切换，切回搜索态时保留搜索词、结果与滚动位置；
- 资源与账号/下载设置已并入主程序设置中心；队列态「…」只保留新建订阅、手动添加下载、网盘下载与刷新。
"""
from __future__ import annotations

import hashlib
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QRectF, QRunnable, QSize, Qt, QThread,
    QThreadPool, QTimer, Signal,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from dslb_downloader import __version__ as DOWNLOADER_VERSION
from dslb_downloader.core.bangumi_calendar import (
    CALENDAR_CACHE_MAX_AGE, WEEKDAY_LABELS, fetch_calendar, load_calendar_cache,
    save_calendar_cache,
)
from dslb_downloader.core.paths import AppPaths
from dslb_downloader.core.models import TaskStatus
from dslb_downloader.ui.dialogs.search_dialog import SearchDialog, _looks_like_network_failure
from dslb_downloader.ui.dialogs.netdisk_dialog import NetdiskDialog
from dslb_downloader.ui.dialogs.subscription_wizard import SubscriptionWizard
from dslb_downloader.ui.format import fmt_relative, fmt_time, source_label, status_label
from dslb_downloader.ui.icons import make_icon
from dslb_downloader.ui.pages.completed import CompletedPage
from dslb_downloader.ui.pages.bilibili import BilibiliPage
from dslb_downloader.ui.pages.downloads import DownloadsPage
from dslb_downloader.ui.pages.resource_sites import ResourceSitesPage
from dslb_downloader.ui.pages.subscriptions import SubscriptionsPage
from dslb_downloader.ui.runtime import Runtime
from dslb_downloader.ui.theme import THEMES as DL_THEMES, build_qss, tokens
from dslb_downloader.ui.workers import run_async

from ..core.catalog import Catalog
from ..core.downloader_embedded import auto_importable_task_ids, import_task_to_library
from ..core.organize import LibraryManager
from .app_icons import AppIcons
from .spinner import BusySpinner
from .delete_task_dialog import DeleteTaskDialog


class _LibraryImportWorker(QThread):
    progress = Signal(dict)
    job_done = Signal(dict)
    done = Signal(list)
    failed = Signal(str)

    def __init__(
        self,
        downloader_db_path: str,
        staging_root: str,
        task_ids: list[str],
        vault_db_path: str,
        vault_root: str,
        parent=None,
        *,
        cleanup_staging: bool = True,
    ):
        super().__init__(parent)
        self.downloader_db_path = downloader_db_path
        self.staging_root = staging_root
        self.task_ids = list(task_ids)
        self.vault_db_path = vault_db_path
        self.vault_root = vault_root
        self.cleanup_staging = bool(cleanup_staging)

    def run(self) -> None:  # pragma: no cover - 线程异步
        results: list[dict] = []
        try:
            for task_id in self.task_ids:
                def on_progress(payload, tid=task_id):
                    data = dict(payload or {})
                    data["task_id"] = tid
                    self.progress.emit(data)

                result = import_task_to_library(
                    self.downloader_db_path,
                    self.staging_root,
                    task_id,
                    self.vault_db_path,
                    self.vault_root,
                    progress=on_progress,
                    cleanup_staging=self.cleanup_staging,
                )
                results.append(result)
                self.job_done.emit(result)
            self.done.emit(results)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class _FeedFetchSignals(QObject):
    done = Signal(object, str)


class _FeedFetchJob(QRunnable):
    """后台抓取 Bangumi 官方日历，避免阻塞下载页首屏。"""

    def __init__(self, signals: _FeedFetchSignals):
        super().__init__()
        self.signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:  # pragma: no cover - 线程异步
        try:
            days = fetch_calendar()
            self.signals.done.emit(days, "")
        except Exception as exc:  # noqa: BLE001
            try:
                self.signals.done.emit([], str(exc)[:120] or "加载失败")
            except RuntimeError:
                pass


class _FeedCoverSignals(QObject):
    loaded = Signal(str, object)


class _FeedCoverJob(QRunnable):
    """后台抓取番剧封面（带大小/内容类型限制），缓存写入 Downloader 数据目录。"""

    def __init__(self, url: str, signals: _FeedCoverSignals, timeout: float = 8.0):
        super().__init__()
        self.url = str(url or "")
        self.signals = signals
        self.timeout = float(timeout)
        self.setAutoDelete(True)

    def run(self) -> None:  # pragma: no cover - 线程异步
        data = None
        try:
            if self.url.lower().startswith(("http://", "https://")):
                req = urllib.request.Request(
                    self.url,
                    headers={"User-Agent": "DSLB/0.56 (local media manager)", "Referer": "https://bgm.tv/"},
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    if not ctype or ctype.startswith("image/"):
                        raw = resp.read(3 * 1024 * 1024 + 1)
                        if raw and len(raw) <= 3 * 1024 * 1024:
                            data = raw
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError, ValueError):
            data = None
        try:
            self.signals.loaded.emit(self.url, data)
        except RuntimeError:
            pass


class _FeedPoster(QWidget):
    """圆角番剧海报：加载前显示柔和底色+首字，加载后居中裁切填充。"""

    def __init__(self, tokens: dict[str, Any], fallback: str, parent=None):
        super().__init__(parent)
        self._tokens = dict(tokens)
        self._fallback = str(fallback or "♪")[:1]
        self._pixmap = QPixmap()
        self.setFixedSize(158, 214)

    def set_pixmap(self, pixmap: QPixmap) -> None:
        if pixmap is None or pixmap.isNull():
            return
        self._pixmap = pixmap
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 12.0, 12.0)
        p.setClipPath(path)
        if not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            dx = max(0, (scaled.width() - self.width()) // 2)
            dy = max(0, (scaled.height() - self.height()) // 2)
            p.drawPixmap(0, 0, scaled, dx, dy, self.width(), self.height())
        else:
            p.fillRect(self.rect(), QColor(str(self._tokens.get("panel_soft", "#EEF3FB"))))
            font = QFont(self.font())
            font.setPixelSize(44)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor(str(self._tokens.get("muted", "#6B7280"))))
            p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self._fallback)
        p.end()


_FEED_CARD_W = 168
_FEED_CARD_H = 300
_FEED_GAP_X = 14
_FEED_GAP_Y = 16
_FEED_MAX_COLS = 8
# 热播内容块最大宽度 = 8 列满排时的宽度；宽屏整体居中而不是继续拉长或贴左。
_FEED_BLOCK_MAX_WIDTH = _FEED_MAX_COLS * _FEED_CARD_W + (_FEED_MAX_COLS - 1) * _FEED_GAP_X


class _FeedCard(QFrame):
    clicked = Signal(dict)

    def __init__(self, item: dict, tokens: dict[str, Any], parent=None):
        super().__init__(parent)
        self.item = dict(item)
        self.setObjectName("dlFeedCard")
        self.setFixedSize(_FEED_CARD_W, _FEED_CARD_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(5, 5, 5, 7)
        lay.setSpacing(6)
        title = str(self.item.get("title") or "未命名").strip()
        self.poster = _FeedPoster(tokens, title[:1], self)
        lay.addWidget(self.poster, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title_label = QLabel(title, self)
        self.title_label.setObjectName("dlFeedCardTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setFixedHeight(38)
        self.title_label.setToolTip(title)
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.title_label)
        meta_parts: list[str] = []
        try:
            score = float(self.item.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        if score > 0:
            meta_parts.append(f"★ {score:.1f}")
        air_date = str(self.item.get("air_date") or "")
        if len(air_date) >= 7:
            meta_parts.append(air_date[:7].replace("-", "/") + " 开播")
        meta_text = " · ".join(meta_parts) or "连载中"
        self.meta_label = QLabel(meta_text, self)
        self.meta_label.setObjectName("dlFeedCardMeta")
        self.meta_label.setToolTip(air_date or meta_text)
        lay.addWidget(self.meta_label)
        for child in (self.poster, self.title_label, self.meta_label):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setToolTip(f"点击搜索《{title}》，在结果中订阅或下载")

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.item)
        super().mouseReleaseEvent(event)


class _FeedGrid(QWidget):
    """自适应列数的海报网格（随宽度重排，上限 8 列）；每行居中，不足一列也对称。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dlFeedGrid")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self._cards: list[_FeedCard] = []
        self._rows = QVBoxLayout(self)
        self._rows.setContentsMargins(0, 0, 0, 0)
        self._rows.setSpacing(_FEED_GAP_Y)
        self._rows.setAlignment(Qt.AlignmentFlag.AlignTop)

    def set_cards(self, cards: list[_FeedCard]) -> None:
        self._clear_rows()
        for card in self._cards:
            card.setParent(None)
            card.deleteLater()
        self._cards = list(cards)
        for card in self._cards:
            card.setParent(self)
            card.show()
        self._relayout()

    def _clear_rows(self) -> None:
        while self._rows.count():
            item = self._rows.takeAt(0)
            row = item.layout()
            if row is None:
                continue
            while row.count():
                row.takeAt(0)
            row.deleteLater()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        if not self._cards:
            return
        self._clear_rows()
        width = max(1, self.width())
        cols = max(1, min(_FEED_MAX_COLS, (width + _FEED_GAP_X) // (_FEED_CARD_W + _FEED_GAP_X)))
        for start in range(0, len(self._cards), cols):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(_FEED_GAP_X)
            row.addStretch(1)
            for card in self._cards[start:start + cols]:
                row.addWidget(card, 0, Qt.AlignmentFlag.AlignTop)
            row.addStretch(1)
            self._rows.addLayout(row)
        self.updateGeometry()


class _EmbeddedSearchDialog(SearchDialog):
    """嵌入下载页的搜索视图：内部 accept/reject 不再关闭自身（订阅/关闭走外层）。"""

    def accept(self) -> None:  # noqa: D401
        return None

    def reject(self) -> None:  # noqa: D401
        return None


class DownloaderModule(QWidget):
    """DSLB 主窗口内嵌的「下载与订阅」工作区（搜索态 ⇄ 队列态）。"""

    items_imported = Signal(list)
    library_items_removed = Signal(list)
    toast_requested = Signal(str, str)
    open_resource_sites_requested = Signal()

    def __init__(
        self,
        vault_db_path: str | Path,
        vault_root: str | Path,
        parent: QWidget | None = None,
        *,
        runtime: Runtime | None = None,
        auto_import: bool = True,
        theme: str = "light",
    ):
        super().__init__(parent)
        self._vault_db_path = str(vault_db_path)
        self._vault_root = Path(vault_root)
        # 0.55：DSLB 内嵌下载订阅的数据全部放在 <Vault>/.vault/downloader（不再使用 C 盘 LOCALAPPDATA 默认目录）。
        self.runtime = runtime or Runtime(paths=AppPaths.for_vault(self._vault_root))
        # 内置模式：浏览器下载任务也由自动入库处理，不再写 handoff outbox。
        self.runtime._embed_mode = True
        self._auto_import_enabled = bool(auto_import)
        self._auto_import_paused = False
        self._theme_mode = _normalized_theme(theme)
        self._background_alpha = 1.0
        self.runtime.theme = self._theme_mode
        self._mode = "search"
        self._page_key = "subscriptions"
        self._subpage_key: str | None = None
        self._feed_days_list: list[dict] = []
        self._feed_days: dict[int, list[dict]] = {}
        self._feed_weekday = datetime.now().isoweekday()
        self._feed_cache_ts = 0.0
        self._feed_loading = False
        self._feed_error = ""
        self._feed_last_attempt = 0.0
        self._feed_ready = False
        self._feed_cover_cache: dict[str, QPixmap] = {}
        self._feed_cover_requested: set[str] = set()
        self._feed_cover_failed: set[str] = set()
        self._feed_poster_labels: dict[str, list[_FeedPoster]] = {}
        self._feed_fetch_pool = QThreadPool(self)
        self._feed_fetch_pool.setMaxThreadCount(1)
        self._feed_fetch_signals = _FeedFetchSignals(self)
        self._feed_fetch_signals.done.connect(self._on_feed_fetched)
        self._feed_cover_pool = QThreadPool(self)
        self._feed_cover_pool.setMaxThreadCount(6)
        self._feed_cover_signals = _FeedCoverSignals(self)
        self._feed_cover_signals.loaded.connect(self._on_feed_cover_loaded)
        self._search_started = False
        self._worker: _LibraryImportWorker | None = None
        self._closing = False
        self._importing_ids: set[str] = set()
        self._shutdown_complete = False
        self._pending_manual_ids: list[str] = []
        self._import_results: list[dict] = []
        self._context_menu_open = False
        self._toast_handler = None
        self._local_toast: QFrame | None = None
        self._local_toast_anim: QPropertyAnimation | None = None

        self.setObjectName("AppRoot")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumHeight(480)
        self._build_ui()
        self._apply_theme(self._theme_mode)
        self.set_mode("search", focus=False)
        self._bootstrap_feed()
        self.runtime.state_changed.connect(self._on_state_changed)
        self.runtime.backend_changed.connect(self._refresh_status)
        self.runtime.toast_requested.connect(self.show_toast)
        self.runtime.set_task_delete_guard(self._assert_task_not_importing)
        self._auto_import_timer = QTimer(self)
        self._auto_import_timer.setInterval(1500)
        self._auto_import_timer.timeout.connect(self._maybe_start_auto_import)
        if self._auto_import_enabled:
            self._auto_import_timer.start()
        QTimer.singleShot(0, self._maybe_start_auto_import)

    # ------------------------------------------------------------------ build
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.top_bar = QFrame(self)
        self.top_bar.setObjectName("dlTopBar")
        top = QHBoxLayout(self.top_bar)
        top.setContentsMargins(28, 18, 28, 6)
        top.setSpacing(6)

        self.back_button = QPushButton("‹", self.top_bar)
        self.back_button.setObjectName("dlModeButton")
        self.back_button.setFixedSize(38, 38)
        self.back_button.setToolTip("返回下载队列")
        self.back_button.setAutoDefault(False)
        self.back_button.clicked.connect(lambda: self.set_mode("queue"))
        self.back_button.hide()

        self.subpage_title = QLabel("", self.top_bar)
        self.subpage_title.setObjectName("dlQueueTitle")
        self.subpage_title.hide()

        # 0.56：三栏顶栏（左空白等伸展 + 中间搜索/标题最大 560px + 右侧三枚图标按钮），搜索栏严格居中。
        self._top_left_spacer = QWidget(self.top_bar)
        self._top_left_spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(self._top_left_spacer, 1)
        self._top_center = QWidget(self.top_bar)
        self._top_center.setObjectName("dlTopCenter")
        self._top_center.setMinimumWidth(120)
        self._top_center.setMaximumWidth(560)
        self._top_center.setFixedHeight(42)
        self._top_center.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        center_layout = QVBoxLayout(self._top_center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)
        self.search_edit = QLineEdit(self._top_center)
        self.search_edit.setObjectName("dlSearch")
        self.search_edit.setPlaceholderText("搜索番剧、动画、字幕组资源…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumHeight(40)
        self.search_edit.setAccessibleName("搜索作品")
        self.search_edit.returnPressed.connect(self._run_search)
        self.search_edit.textChanged.connect(self._on_search_text_changed)
        self._search_action = self.search_edit.addAction(
            make_icon("search", self._muted_color(), 16), QLineEdit.ActionPosition.LeadingPosition
        )
        center_layout.addWidget(self.search_edit)

        self.queue_title = QLabel("下载与订阅", self._top_center)
        self.queue_title.setObjectName("dlQueueTitle")
        self.queue_title.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        self.queue_title.hide()
        center_layout.addWidget(self.queue_title)
        self.subpage_title.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        center_layout.addWidget(self.subpage_title)
        top.addWidget(self._top_center, 2)

        self.more_button = QPushButton("⋯", self.top_bar)
        self.more_button.setObjectName("dlMoreButton")
        self.more_button.setFixedHeight(32)
        self.more_button.setToolTip("更多")
        self.more_button.setAutoDefault(False)
        self.more_button.hide()

        right_zone = QWidget(self.top_bar)
        right_layout = QHBoxLayout(right_zone)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        right_layout.addStretch(1)

        def top_icon_button(obj: str, tip: str) -> QPushButton:
            button = QPushButton(right_zone)
            button.setObjectName(obj)
            button.setFixedSize(38, 38)
            button.setIconSize(QSize(19, 19))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAutoDefault(False)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            return button

        self.search_button = top_icon_button("dlSearchButton", "搜索")
        self.search_button.clicked.connect(self._open_search_page)
        right_layout.addWidget(self.search_button)
        self.mode_button = top_icon_button("dlModeButton", "下载任务")
        self.mode_button.clicked.connect(lambda: self.set_mode("queue"))
        right_layout.addWidget(self.mode_button)
        self.netdisk_button = top_icon_button("dlNetdiskButton", "网盘下载")
        self.netdisk_button.clicked.connect(self._open_netdisk_page)
        right_layout.addWidget(self.netdisk_button)
        self.resources_button = top_icon_button("dlResourcesButton", "资源站")
        self.resources_button.clicked.connect(self._open_resources_page)
        right_layout.addWidget(self.resources_button)
        self.bilibili_button = top_icon_button("dlBilibiliButton", "B 站下载")
        self.bilibili_button.clicked.connect(self._open_bilibili_page)
        right_layout.addWidget(self.bilibili_button)
        top.addWidget(right_zone, 1)
        root.addWidget(self.top_bar)

        self.category_bar = QWidget(self)
        cat = QHBoxLayout(self.category_bar)
        cat.setContentsMargins(28, 0, 28, 6)
        cat.setSpacing(6)
        cat.addStretch(1)
        self.category_group = QButtonGroup(self)
        self.category_group.setExclusive(True)
        self.category_buttons: dict[str, QPushButton] = {}
        for key, label in (("anime", "番剧"), ("books", "书籍")):
            button = QPushButton(label, self.category_bar)
            button.setObjectName("dlCategoryChip")
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, k=key: self._set_category(k))
            self.category_group.addButton(button)
            self.category_buttons[key] = button
            cat.addWidget(button)
        self.category_buttons["anime"].setChecked(True)
        cat.addStretch(1)
        root.addWidget(self.category_bar)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("PageStack")
        self.stack.setStyleSheet("QStackedWidget#PageStack { background: transparent; }")
        root.addWidget(self.stack, 1)

        # 兼容旧测试/外部访问的页面对象；只有下载/已完成/订阅的内容会被嵌入队列态。
        self.pages: dict[str, QWidget] = {
            "subscriptions": SubscriptionsPage(self.runtime),
            "downloads": DownloadsPage(self.runtime),
            "completed": CompletedPage(self.runtime),
        }
        subs_page = self.pages["subscriptions"]
        downloads_page = self.pages["downloads"]
        completed_page = self.pages["completed"]
        self.netdisk_page = NetdiskDialog(self.runtime, self, embedded=True)
        self.resource_sites_page = ResourceSitesPage(self.runtime, self, embedded=True, show_title=False)
        self.bilibili_page = BilibiliPage(self.runtime, self)
        self.netdisk_page.resolved.connect(self._on_netdisk_payloads)

        # ---------- 搜索态视图：内嵌 SearchDialog，仅保留结果区（搜索栏由顶部提供）
        self.search_view = QFrame(self)
        self.search_view.setObjectName("dlSearchView")
        search_layout = QVBoxLayout(self.search_view)
        search_layout.setContentsMargins(0, 0, 0, 0)
        search_layout.setSpacing(0)
        self.search_dialog = _EmbeddedSearchDialog(self.runtime, self.search_view)
        self.search_dialog.setModal(False)
        self.search_dialog.setWindowFlags(Qt.WindowType.Widget)
        self.search_dialog.setWindowTitle("")
        self.search_dialog.setMinimumSize(0, 0)
        self.search_dialog.setMaximumSize(16777215, 16777215)
        if self.search_dialog.layout() is not None:
            self.search_dialog.layout().setContentsMargins(0, 0, 0, 0)
            self.search_dialog.layout().setSpacing(6)
        hero = self.search_dialog.search_bar.parentWidget()
        if hero is not None:
            hero.hide()
        try:
            self.search_dialog.notice.set_state("输入作品名，按回车搜索", "info")
            self.search_dialog.notice.hide()
            self.search_dialog.roll_hint.hide()
            for button in self.search_dialog.findChildren(QPushButton):
                if button.text().strip() == "关闭":
                    button.hide()
        except Exception:
            pass
        self._hide_search_results()
        # ---------- 热播番剧信息流（搜索空闲时显示；Bangumi 官方日历）
        self.feed_scroll = QScrollArea(self.search_view)
        self.feed_scroll.setObjectName("dlFeedScroll")
        self.feed_scroll.setWidgetResizable(True)
        self.feed_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.feed_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.feed_scroll.setStyleSheet(
            "QScrollArea#dlFeedScroll { background: transparent; border: none; }"
            "QScrollArea#dlFeedScroll > QWidget > QWidget { background: transparent; }"
            "QWidget#dlFeedInner { background: transparent; }"
        )
        self.feed_content = QWidget()
        self.feed_content.setObjectName("dlFeedContent")
        fl = QVBoxLayout(self.feed_content)
        fl.setContentsMargins(28, 6, 28, 24)
        fl.setSpacing(0)
        # 内容块固定最大 8 列宽并水平居中；宽屏（尤其全屏）不再让星期栏/标题贴满整屏、网格贴左。
        self.feed_inner = QWidget(self.feed_content)
        self.feed_inner.setObjectName("dlFeedInner")
        self.feed_inner.setFixedWidth(_FEED_BLOCK_MAX_WIDTH)
        inner = QVBoxLayout(self.feed_inner)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(10)
        self.feed_weekday_host = QWidget(self.feed_inner)
        self.feed_weekday_host.setObjectName("dlFeedWeekdayBar")
        wl = QHBoxLayout(self.feed_weekday_host)
        wl.setContentsMargins(4, 4, 4, 4)
        wl.setSpacing(4)
        self.feed_weekday_group = QButtonGroup(self)
        self.feed_weekday_group.setExclusive(True)
        self.feed_weekday_buttons: dict[int, QPushButton] = {}
        wl.addStretch(1)
        for weekday, label in WEEKDAY_LABELS.items():
            button = QPushButton(label, self.feed_weekday_host)
            button.setObjectName("dlFeedWeekdayChip")
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, wd=weekday: self._set_feed_weekday(wd))
            self.feed_weekday_group.addButton(button)
            self.feed_weekday_buttons[weekday] = button
            wl.addWidget(button)
        wl.addStretch(1)
        inner.addWidget(self.feed_weekday_host)
        feed_head = QHBoxLayout()
        feed_head.setSpacing(8)
        self.feed_day_title = QLabel("正在热播", self.feed_inner)
        self.feed_day_title.setObjectName("dlFeedDayTitle")
        feed_head.addWidget(self.feed_day_title)
        self.feed_day_count = QLabel("", self.feed_inner)
        self.feed_day_count.setObjectName("dlFeedDayCount")
        feed_head.addWidget(self.feed_day_count)
        feed_head.addStretch(1)
        self.feed_hint = QLabel("点击番剧搜索资源，可订阅或下载", self.feed_inner)
        self.feed_hint.setObjectName("dlFeedHint")
        feed_head.addWidget(self.feed_hint)
        inner.addLayout(feed_head)
        self.feed_grid = _FeedGrid(self.feed_inner)
        inner.addWidget(self.feed_grid)
        self.feed_busy_host = QWidget(self.feed_inner)
        busy_row = QHBoxLayout(self.feed_busy_host)
        busy_row.setContentsMargins(0, 0, 0, 0)
        busy_row.setSpacing(8)
        self.feed_spinner = BusySpinner(16, self.feed_busy_host)
        busy_row.addStretch(1)
        busy_row.addWidget(self.feed_spinner)
        self.feed_status = QLabel("正在获取正在热播番剧…", self.feed_busy_host)
        self.feed_status.setObjectName("dlFeedStatus")
        self.feed_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.feed_status.setWordWrap(True)
        busy_row.addWidget(self.feed_status)
        busy_row.addStretch(1)
        inner.addWidget(self.feed_busy_host)
        self.feed_retry_button = QPushButton("重新加载", self.feed_inner)
        self.feed_retry_button.setObjectName("dlFeedRetryButton")
        self.feed_retry_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.feed_retry_button.clicked.connect(lambda: self._refresh_feed(force=True))
        inner.addWidget(self.feed_retry_button, 0, Qt.AlignmentFlag.AlignHCenter)
        fl.addWidget(self.feed_inner, 0, Qt.AlignmentFlag.AlignHCenter)
        fl.addStretch(1)
        self.feed_scroll.setWidget(self.feed_content)
        self.feed_scroll.viewport().installEventFilter(self)
        search_layout.addWidget(self.feed_scroll, 1)
        QTimer.singleShot(0, self._update_feed_inner_width)

        results_wrap = QWidget(self.search_view)
        self.results_wrap = results_wrap
        rw = QVBoxLayout(results_wrap)
        rw.setContentsMargins(28, 4, 28, 16)
        rw.setSpacing(0)
        self.search_hint = QLabel(
            "<div style='font-size:22px; font-weight:700;'>搜索作品</div>"
            "<div style='font-size:13px; margin-top:8px;'>输入番剧或书名，按回车开始搜索。</div>",
            results_wrap,
        )
        self.search_hint.setObjectName("dlSearchHint")
        self.search_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.search_hint.setWordWrap(True)
        self.search_hint.hide()
        rw.addWidget(self.search_hint, 1)
        rw.addWidget(self.search_dialog, 1)
        self.search_dialog.hide()
        results_wrap.hide()
        search_layout.addWidget(results_wrap, 1)
        self.stack.addWidget(self.search_view)

        # ---------- 队列态视图：下载队列 + 已完成/入库 + 订阅信息，同一页纵向滚动
        self.queue_view = QFrame(self)
        self.queue_view.setObjectName("dlQueueView")
        qv = QVBoxLayout(self.queue_view)
        qv.setContentsMargins(0, 0, 0, 0)
        qv.setSpacing(0)
        queue_scroll = QScrollArea(self.queue_view)
        queue_scroll.setWidgetResizable(True)
        queue_scroll.setFrameShape(QFrame.Shape.NoFrame)
        queue_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; } QScrollArea > QWidget > QWidget { background: transparent; }")
        queue_content = QWidget()
        qc = QVBoxLayout(queue_content)
        qc.setContentsMargins(22, 2, 22, 24)
        qc.setSpacing(0)
        queue_scroll.setWidget(queue_content)
        qv.addWidget(queue_scroll, 1)

        queue_action_row = QHBoxLayout()
        queue_action_row.setContentsMargins(4, 2, 4, 8)
        queue_action_row.setSpacing(6)
        self.btn_new_subscription = QPushButton("新建订阅", queue_content)
        self.btn_new_subscription.setObjectName("dlQueueAction")
        self.btn_new_subscription.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_subscription.clicked.connect(lambda _checked=False: self._open_new_subscription())
        queue_action_row.addWidget(self.btn_new_subscription)
        self.btn_manual_download = QPushButton("手动添加下载", queue_content)
        self.btn_manual_download.setObjectName("dlQueueAction")
        self.btn_manual_download.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_manual_download.clicked.connect(self._open_manual_download)
        queue_action_row.addWidget(self.btn_manual_download)
        queue_action_row.addStretch(1)
        qc.addLayout(queue_action_row)

        self.queue_list_widget = QWidget(queue_content)
        self.queue_list_widget.setObjectName("dlQueueList")
        self.queue_list_layout = QVBoxLayout(self.queue_list_widget)
        self.queue_list_layout.setContentsMargins(0, 0, 0, 0)
        self.queue_list_layout.setSpacing(2)
        qc.addWidget(self.queue_list_widget)
        qc.addStretch(1)
        self.stack.addWidget(self.queue_view)
        self._queue_refresh_timer = QTimer(self)
        self._queue_refresh_timer.setSingleShot(True)
        self._queue_refresh_timer.setInterval(140)
        self._queue_refresh_timer.timeout.connect(self._refresh_queue_if_visible)

        # ---------- 低频子页面（资源与账号 / 下载设置）：内容区内打开，不新增顶层窗口
        for page in self.pages.values():
            self.stack.addWidget(page)
        self.stack.addWidget(self.netdisk_page)
        self.stack.addWidget(self.resource_sites_page)
        self.stack.addWidget(self.bilibili_page)

        self.content_root = self._theme_host()
        self._hide_legacy_page_headers()
        self._wire_pages()
        self._wire_runtime()
        self.search_edit.textChanged.connect(self._sync_search_text)
        self._refresh_mode_controls()

    def _theme_host(self):
        """保留给旧测试/外部引用的属性；视觉由全局 QSS + 模块样式维持。"""
        return self.search_view

    def _section_label(self, text: str, object_name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(object_name)
        return label

    def _section_hint(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("dlSectionHint")
        label.setWordWrap(True)
        return label

    def _extract_page_content(self, page: QWidget, *, hide_indices: tuple[int, ...]) -> QWidget | None:
        layout = getattr(page, "content_layout", None)
        scroll = page.findChild(QScrollArea)
        content = scroll.takeWidget() if scroll is not None else None
        if content is None or layout is None:
            return None
        for index in hide_indices:
            item = layout.itemAt(index)
            if item is None:
                continue
            widget = item.widget()
            if widget is not None:
                widget.hide()
            child_layout = item.layout()
            if child_layout is not None:
                for j in range(child_layout.count()):
                    child = child_layout.itemAt(j).widget()
                    if child is not None:
                        child.hide()
        for index in reversed(range(layout.count())):
            item = layout.itemAt(index)
            if item is not None and item.spacerItem() is not None:
                layout.takeAt(index)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        content.setParent(None)
        return content

    def _hide_legacy_page_headers(self) -> None:
        # 资源与账号 / 下载设置子页里移除原生关闭/顶部返回压力由外层 back_button 负责。
        pass

    def _wire_pages(self) -> None:
        subs_page = self.pages["subscriptions"]
        downloads_page = self.pages["downloads"]
        completed_page = self.pages["completed"]
        self.search_dialog.download_requested.connect(self._on_search_download)
        self.search_dialog.subscribe_requested.connect(self._on_search_subscribe)
        subs_page.search_requested.connect(lambda: self.set_mode("search"))
        subs_page.open_downloads.connect(lambda: self.set_mode("queue"))
        subs_page.toast_requested.connect(self.show_toast)
        downloads_page.search_requested.connect(lambda: self.set_mode("search"))
        downloads_page.open_completed.connect(lambda: self.set_mode("queue"))
        downloads_page.toast_requested.connect(self.show_toast)
        completed_page.open_downloads.connect(lambda: self.set_mode("queue"))
        completed_page.toast_requested.connect(self.show_toast)
        completed_page.import_requested.connect(self._on_manual_import_requested)
        self.bilibili_page.download_requested.connect(self._on_search_download)
        self.bilibili_page.toast_requested.connect(self.show_toast)

    def _wire_runtime(self) -> None:
        self._refresh_status()

    # ------------------------------------------------------------------ theme
    def _muted_color(self) -> str:
        return str(tokens(self._theme_mode).get("muted", "#6B7280"))

    def _accent_color(self) -> str:
        return str(tokens(self._theme_mode).get("accent", "#0071E3"))

    def _accent_ink(self) -> str:
        return str(tokens(self._theme_mode).get("accent_ink", "#FFFFFF"))

    def set_app_theme(self, mode: str) -> None:
        target = _normalized_theme(mode)
        if target != self._theme_mode:
            self._apply_theme(target)

    def set_background_alpha(self, alpha: float) -> None:
        value = max(0.0, min(1.0, float(alpha)))
        if value != getattr(self, "_background_alpha", 1.0):
            self._background_alpha = value
            self._apply_theme(self._theme_mode)

    def _background_override_qss(self, alpha: float) -> str:
        t = tokens(self._theme_mode)

        def rgba(key: str) -> str:
            c = QColor(str(t[key]))
            return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha:.3f})"

        return f"""
QWidget#AppRoot {{ background: transparent; }}
QWidget#AppRoot QDialog {{ background: transparent; }}
QWidget#AppRoot QWidget#dlSearchView, QWidget#AppRoot QStackedWidget#PageStack,
QWidget#AppRoot QFrame#dlTopBar {{ background: transparent; }}
"""

    def _apply_theme(self, mode: str) -> None:
        self._theme_mode = _normalized_theme(mode)
        # 内嵌时跟随 DSLB 主程序主题，不读取 Downloader 自己的持久主题。
        self.runtime.theme = self._theme_mode
        qss = build_qss(self._theme_mode)
        alpha = getattr(self, "_background_alpha", 1.0)
        if alpha < 0.999:
            qss += self._background_override_qss(alpha)
        self.setStyleSheet(qss)
        if hasattr(self, "search_edit"):
            self._search_action.setIcon(make_icon("search", self._muted_color(), 16))
            for page in self.pages.values():
                if hasattr(page, "refresh"):
                    page.refresh()
        self._refresh_mode_controls()
        if hasattr(self, "bilibili_page"):
            self.bilibili_page.refresh()
        if self._feed_days:
            self._render_feed_day()

    def _on_state_changed(self) -> None:
        # 嵌入后主题跟随 DSLB；runtime 只负责后台任务状态。
        self._refresh_status()
        self._maybe_start_auto_import()
        if getattr(self, "_mode", "") == "queue" and hasattr(self, "_queue_refresh_timer"):
            self._queue_refresh_timer.start()

    def _refresh_status(self) -> None:
        return None

    # ------------------------------------------------------------------ mode / top bar
    def _refresh_mode_controls(self) -> None:
        t = tokens(self._theme_mode)
        if not hasattr(self, "mode_button"):
            return
        in_queue = self._mode == "queue"
        in_search = self._mode == "search"
        self.mode_button.setProperty("mode", "queue" if in_queue else "search")
        self.mode_button.setIcon(AppIcons.get("download", t["accent"] if in_queue else t["ink_2"]))
        self.mode_button.setToolTip("下载任务")
        self.mode_button.setAccessibleName("下载任务")
        self.mode_button.style().unpolish(self.mode_button)
        self.mode_button.style().polish(self.mode_button)
        self.search_button.setProperty("active", in_search)
        self.search_button.setIcon(AppIcons.get("search", t["accent"] if in_search else t["ink_2"]))
        self.search_button.setToolTip("搜索")
        self.search_button.setAccessibleName("搜索")
        self.search_button.style().unpolish(self.search_button)
        self.search_button.style().polish(self.search_button)
        self.netdisk_button.setProperty(
            "active", self._mode == "subpage" and self._subpage_key == "netdisk"
        )
        self.resources_button.setProperty(
            "active", self._mode == "subpage" and self._subpage_key == "resources"
        )
        self.bilibili_button.setProperty(
            "active", self._mode == "subpage" and self._subpage_key == "bilibili"
        )
        for btn in (self.netdisk_button, self.resources_button, self.bilibili_button):
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.netdisk_button.setIcon(AppIcons.get("cloud", self._accent_ink()))
        resources_active = self._mode == "subpage" and self._subpage_key == "resources"
        self.resources_button.setIcon(AppIcons.get("globe", t["accent"] if resources_active else t["ink_2"]))
        bilibili_active = self._mode == "subpage" and self._subpage_key == "bilibili"
        self.bilibili_button.setIcon(AppIcons.get("bilibili", t["accent"] if bilibili_active else t["ink_2"]))
        if hasattr(self, "btn_new_subscription"):
            self.btn_new_subscription.setIcon(AppIcons.get("plus", t["accent"]))
        if hasattr(self, "btn_manual_download"):
            self.btn_manual_download.setIcon(AppIcons.get("download", t["accent"]))

    def _refresh_visibility(self) -> None:
        search = self._mode == "search"
        queue = self._mode == "queue"
        subpage = self._mode == "subpage"
        self.search_edit.setVisible(search)
        self.search_edit.setMaximumWidth(16777215 if search else 0)
        self.category_bar.setVisible(search)
        self.queue_title.setVisible(queue)
        self.more_button.setVisible(False)
        self.mode_button.setVisible(True)
        self.search_button.setVisible(True)
        self.netdisk_button.setVisible(True)
        self.resources_button.setVisible(True)
        self.bilibili_button.setVisible(True)
        self.back_button.setVisible(False)
        self.subpage_title.setVisible(subpage)
        if subpage:
            page_key = self._subpage_key or ""
            self.subpage_title.setText(
                {"netdisk": "网盘下载", "resources": "资源站", "bilibili": "B 站下载"}.get(page_key, "")
            )
        if search and self.search_edit.width() == 0:
            self.search_edit.setMinimumWidth(80)
        if not search:
            self.search_edit.setMinimumWidth(0)
        self._refresh_mode_controls()

    def set_mode(self, mode: str, *, focus: bool = False) -> None:
        target = "queue" if mode in ("queue", "downloads", "completed") else "search"
        if target == "search":
            self._mode = "search"
            self._page_key = "subscriptions"
            self._subpage_key = None
            self.stack.setCurrentWidget(self.search_view)
            self._refresh_visibility()
            self._sync_search_visibility()
            if getattr(self, "_feed_ready", False):
                self._maybe_auto_refresh_feed()
            if focus:
                self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        else:
            self._mode = "queue"
            self._page_key = "downloads"
            self._subpage_key = None
            self.stack.setCurrentWidget(self.queue_view)
            self._refresh_visibility()
            self._refresh_queue()

    def _open_search_page(self) -> None:
        self.set_mode("search", focus=True)

    def _refresh_queue(self) -> None:
        """0.51.2 极简队列：只保留干净的列表行（标题 + 一行状态 + 一个上下文动作 + ⋯）。"""
        if not hasattr(self, "queue_list_layout") or self._context_menu_open:
            return
        while self.queue_list_layout.count():
            item = self.queue_list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        try:
            all_tasks = list(self.runtime.db.list_tasks(limit=500))
        except Exception:
            all_tasks = []
        done_statuses = {TaskStatus.COMPLETED, TaskStatus.IMPORT_READY, TaskStatus.IMPORTED}
        active = [task for task in all_tasks if task.status not in done_statuses]
        done = [task for task in all_tasks if task.status in done_statuses][:24]
        try:
            subs = list(self.runtime.list_subscriptions())
        except Exception:
            subs = []
        if not active and not done and not subs:
            empty = QLabel("还没有任务或订阅")
            empty.setObjectName("dlEmpty")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(180)
            self.queue_list_layout.addWidget(empty)
            return
        if active:
            self.queue_list_layout.addWidget(self._queue_caption("下载"))
            for task in active:
                self.queue_list_layout.addWidget(self._make_task_row(task))
        if done:
            self.queue_list_layout.addWidget(self._queue_caption("已完成"))
            for task in done:
                self.queue_list_layout.addWidget(self._make_task_row(task))
        if subs:
            self.queue_list_layout.addWidget(self._queue_caption("订阅"))
            for sub in subs:
                self.queue_list_layout.addWidget(self._make_subscription_row(sub))

    def _queue_caption(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("dlGroupTitle")
        return label

    def _make_row(self, title: str, subtitle: str) -> tuple[QFrame, QHBoxLayout]:
        row = QFrame(self.queue_list_widget)
        row.setObjectName("dlRow")
        row.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        row.setMinimumHeight(52)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 7, 6, 7)
        layout.setSpacing(6)
        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(0)
        title_label = QLabel(title)
        title_label.setObjectName("dlRowTitle")
        title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title_label.setToolTip(title)
        sub_label = QLabel(subtitle)
        sub_label.setObjectName("dlRowSub")
        sub_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sub_label.setToolTip(subtitle)
        title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        sub_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        texts.addWidget(title_label)
        texts.addWidget(sub_label)
        layout.addLayout(texts, 1)
        return row, layout

    def _add_row_action(self, layout: QHBoxLayout, text: str, callback) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("dlRowAction")
        button.setAutoDefault(False)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setMinimumWidth(42)
        button.clicked.connect(lambda _checked=False: callback())
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return button

    def _attach_row_context_menu(self, row: QFrame, actions: list[tuple[str, object]]) -> None:
        if not actions:
            return
        row.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        row.customContextMenuRequested.connect(
            lambda pos, r=row, acts=list(actions): self._show_row_context_menu(r, pos, acts)
        )

    def _show_row_context_menu(self, row: QWidget, pos: QPoint, actions: list[tuple[str, object]]) -> None:
        # 0.60：菜单归窗口所有，打开期间暂停重建队列行；菜单动作延后到 menu.exec 返回后再执行，
        # 否则在菜单事件里弹模态对话框会被菜单关闭过程带走（删除失败任务的弹窗闪一下即消失）。
        chosen: dict[str, object] = {}

        def remember(callback: object) -> None:
            chosen["callback"] = callback

        menu = self._build_row_context_menu(actions, remember)
        self._context_menu_open = True
        try:
            self._exec_row_context_menu(menu, row.mapToGlobal(pos))
        finally:
            self._context_menu_open = False
            try:
                menu.deleteLater()
            except RuntimeError:
                pass
        callback = chosen.get("callback")
        if callable(callback):
            callback()
        if self._mode == "queue":
            self._refresh_queue()

    def _build_row_context_menu(
        self, actions: list[tuple[str, object]], on_trigger: Any
    ) -> QMenu:
        menu = QMenu(self.window())
        for text, callback in actions:
            action = menu.addAction(text)
            action.triggered.connect(lambda _checked=False, cb=callback, emit=on_trigger: emit(cb))
        return menu

    def _exec_row_context_menu(self, menu: QMenu, global_pos: QPoint) -> None:
        menu.exec(global_pos)

    def _task_subtitle(self, task) -> str:
        text = status_label(task.status)
        if task.status == TaskStatus.DOWNLOADING:
            text += f" · {task.progress * 100:.0f}%"
            speed = float(getattr(task, "speed_bps", 0) or 0)
            if speed > 0:
                text += f" · {speed / 1048576:.1f} MB/s" if speed >= 1048576 else f" · {speed / 1024:.0f} KB/s"
        elif task.status == TaskStatus.IMPORT_READY and "失败" in str(task.handoff_message or ""):
            text = "入库失败 · 可重试"
        return text

    def _make_task_row(self, task) -> QFrame:
        row, layout = self._make_row(task.title or "未命名任务", self._task_subtitle(task))
        status = task.status
        task_id = str(task.id)
        primary: tuple[str, object] | None = None
        if status in (TaskStatus.PENDING, TaskStatus.QUEUED):
            primary = ("开始", lambda: self._task_action("start", task_id))
        elif status == TaskStatus.DOWNLOADING:
            primary = ("暂停", lambda: self._task_action("pause", task_id))
        elif status == TaskStatus.PAUSED:
            primary = ("继续", lambda: self._task_action("resume", task_id))
        elif status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
            primary = ("重试", lambda: self._task_action("retry", task_id))
        elif status in (TaskStatus.COMPLETED, TaskStatus.IMPORT_READY):
            primary = ("入库", lambda: self._on_manual_import_requested(task_id))
        if primary is not None:
            self._add_row_action(layout, primary[0], primary[1])
        actions: list[tuple[str, object]] = []
        if primary is not None:
            actions.append(primary)
        if status in (TaskStatus.PENDING, TaskStatus.QUEUED, TaskStatus.DOWNLOADING, TaskStatus.PAUSED, TaskStatus.FAILED):
            actions.append(("取消任务", lambda: self._task_action("cancel", task_id)))
        if status not in (TaskStatus.DOWNLOADING,):
            actions.append(("删除记录…", lambda: self._delete_task_interactive(task_id)))
        self._attach_row_context_menu(row, actions)
        return row

    def _task_action(self, action: str, task_id: str) -> None:
        try:
            if action == "start":
                self.runtime.start_queue()
                self.show_toast("已开始下载", "info")
            elif action == "pause":
                self.runtime.pause_task(task_id)
                self.show_toast("已暂停下载", "info")
            elif action == "resume":
                self.runtime.resume_task(task_id)
                self.show_toast("已继续下载", "info")
            elif action == "retry":
                self.runtime.retry_task(task_id)
                self.show_toast("已重新加入队列", "success")
            elif action == "cancel":
                self.runtime.cancel_task(task_id)
                self.show_toast("已取消任务", "info")
        except Exception as exc:
            self.show_toast(f"操作失败：{str(exc)[:60]}", "danger")
        self._refresh_queue()

    # ------------------------------------------------------ 删除记录（可选清理文件）
    def _task_delete_options(self, task) -> dict[str, Any]:
        """检查该任务可清理的暂存产物与归属本任务的库条目（重复条目不算归属）。"""
        staging_path = (
            Path(str(task.staging_dir))
            if str(getattr(task, "staging_dir", "") or "").strip()
            else self.runtime.paths.staging_dir / str(task.id)
        )
        staging_available = False
        staging_size = 0
        try:
            root = self.runtime.paths.staging_dir.resolve()
            resolved = staging_path.resolve()
            if resolved != root and root in resolved.parents and resolved.is_dir():
                files = [p for p in resolved.rglob("*") if p.is_file()]
                staging_available = bool(files)
                staging_size = sum(p.stat().st_size for p in files)
        except OSError:
            pass
        library_ids: list[str] = []
        owned_ids = _owned_imported_item_ids(task)
        if owned_ids:
            try:
                catalog = Catalog(self._vault_db_path)
                try:
                    for item_id in owned_ids:
                        if catalog.get_item(item_id) is not None:
                            library_ids.append(item_id)
                finally:
                    catalog.close()
            except Exception:
                library_ids = []
        return {
            "staging_available": staging_available,
            "staging_size": staging_size,
            "library_available": bool(library_ids),
            "library_count": len(library_ids),
            "library_ids": library_ids,
        }

    def _delete_task_interactive(self, task_id: str) -> None:
        task = self.runtime.db.get_task(task_id)
        if task is None:
            self._refresh_queue()
            return
        options = self._task_delete_options(task)
        dialog = DeleteTaskDialog(
            task.title or "未命名任务",
            staging_available=options["staging_available"],
            staging_size=options["staging_size"],
            library_available=options["library_available"],
            library_count=options["library_count"],
            theme=self._theme_mode,
            parent=self.window(),
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        delete_staging, delete_library = dialog.selection()
        try:
            self._delete_task_apply(task_id, delete_staging=delete_staging, delete_library=delete_library)
        except Exception as exc:
            self.show_toast(f"删除失败：{str(exc)[:80]}", "danger")
        self._refresh_queue()

    def _delete_task_apply(self, task_id: str, *, delete_staging: bool, delete_library: bool) -> None:
        """按选项删除任务：库中归属条目先移入回收站，再删暂存/记录。"""
        self._assert_task_not_importing(str(task_id))
        self._pending_manual_ids = [x for x in self._pending_manual_ids if x != str(task_id)]
        task = self.runtime.db.get_task(task_id)
        if task is None:
            return
        removed_ids: list[str] = []
        if delete_library:
            owned = _owned_imported_item_ids(task)
            if owned:
                catalog = Catalog(self._vault_db_path)
                try:
                    result = LibraryManager(catalog, self._vault_root).delete_items(owned)
                finally:
                    catalog.close()
                errors = {
                    str(iid): str(msg)
                    for iid, msg in dict(result.get("errors") or {}).items()
                    if "不存在" not in str(msg)
                }
                removed_ids = [str(iid) for iid in (result.get("deleted") or [])]
                if errors:
                    raise RuntimeError("；".join(errors.values())[:120])
        self.runtime.delete_task(task_id, delete_files=bool(delete_staging))
        if removed_ids:
            self.library_items_removed.emit(removed_ids)
        parts = ["记录"]
        if delete_staging:
            parts.append("暂存文件")
        if removed_ids:
            parts.append(f"库中 {len(removed_ids)} 项（已移入回收站）")
        self.show_toast("已删除" + "、".join(parts), "success")

    def _make_subscription_row(self, sub) -> QFrame:
        parts = [source_label(sub.source_type), f"每 {sub.interval_min} 分钟"]
        if not sub.enabled:
            parts.append("已停用")
        if sub.last_status == "error":
            parts.append("检查失败")
        elif sub.last_checked_at_ms:
            parts.append(f"上次 {fmt_time(sub.last_checked_at_ms)}")
        row, layout = self._make_row(sub.name or "未命名订阅", " · ".join(str(p) for p in parts if p))
        sub_id = str(sub.id)
        actions: list[tuple[str, object]] = []
        if sub.enabled:
            primary = ("检查", lambda: self._check_subscription(sub))
            self._add_row_action(layout, primary[0], primary[1])
            actions.append(primary)
        actions.extend(
            [
                ("编辑", lambda: self.pages["subscriptions"]._open_wizard(sub)),
                ("停用" if sub.enabled else "启用", lambda: self._toggle_subscription(sub_id, not sub.enabled)),
                ("删除", lambda: self.pages["subscriptions"]._delete(sub)),
            ]
        )
        self._attach_row_context_menu(row, actions)
        return row

    def _check_subscription(self, sub) -> None:
        try:
            self.pages["subscriptions"]._check(sub)
        except Exception as exc:
            self.show_toast(f"检查失败：{str(exc)[:60]}", "danger")

    def _toggle_subscription(self, sub_id: str, enabled: bool) -> None:
        try:
            self.runtime.toggle_subscription(sub_id, enabled)
            self.show_toast("已启用订阅" if enabled else "已停用订阅", "info")
        except Exception as exc:
            self.show_toast(f"操作失败：{str(exc)[:60]}", "danger")
        self._refresh_queue()

    def _refresh_queue_if_visible(self) -> None:
        if self._mode == "queue" and not self._closing:
            self._refresh_queue()

    def refresh_current(self) -> None:
        if self._mode == "queue":
            self._refresh_queue()
        elif self._mode == "subpage" and self._subpage_key:
            page = self.pages.get(self._subpage_key) or getattr(
                self, f"{self._subpage_key}_page", None
            )
            if page is not None and hasattr(page, "refresh"):
                page.refresh()
        self._maybe_start_auto_import()

    def _open_manual_download(self) -> None:
        page = self.pages.get("downloads")
        if page is not None and hasattr(page, "_open_add_download"):
            page._open_add_download()

    def _open_netdisk_download(self) -> None:
        page = self.pages.get("downloads")
        if page is not None and hasattr(page, "_open_netdisk_download"):
            page._open_netdisk_download()

    def _open_netdisk_page(self) -> None:
        if self._mode == "subpage" and self._subpage_key == "netdisk":
            return
        self._show_embedded_page("netdisk")

    def _open_resources_page(self) -> None:
        if self._mode == "subpage" and self._subpage_key == "resources":
            return
        self._show_embedded_page("resources")

    def _open_bilibili_page(self) -> None:
        if self._mode == "subpage" and self._subpage_key == "bilibili":
            return
        self._show_embedded_page("bilibili")

    def _show_embedded_page(self, key: str) -> None:
        page = {
            "netdisk": self.netdisk_page,
            "resources": self.resource_sites_page,
            "bilibili": self.bilibili_page,
        }.get(key)
        if page is None:
            return
        self._mode = "subpage"
        self._subpage_key = key
        self._page_key = key
        self.stack.setCurrentWidget(page)
        self._refresh_visibility()
        if hasattr(page, "refresh"):
            page.refresh()

    def _on_netdisk_payloads(self, payloads: list) -> None:
        data = [dict(item) for item in (payloads or [])]
        if not data:
            return
        page = self.pages.get("downloads")
        if page is not None and hasattr(page, "start_netdisk_payloads"):
            page.start_netdisk_payloads(data)
        self.show_toast(f"已添加 {len(data)} 个网盘下载任务", "info")

    def _open_new_subscription(self, sub=None) -> None:
        if isinstance(sub, bool):
            sub = None
        self.set_mode("queue")
        wizard = SubscriptionWizard(self.runtime, self.window(), subscription=sub)
        if wizard.exec() and wizard.saved_subscription is not None:
            saved = wizard.saved_subscription
            self._refresh_queue()
            self.show_toast(f"已保存订阅「{saved.name}」", "success")

    # ------------------------------------------------------------- search
    def _set_category(self, key: str) -> None:
        target = "books" if key == "books" else "anime"
        for name, button in self.category_buttons.items():
            button.setChecked(name == target)
        self.search_edit.setPlaceholderText(
            "搜索书名、作者（Project Gutenberg / Standard Ebooks / 维基文库）"
            if target == "books"
            else "搜索番剧、动画、字幕组资源…"
        )
        was_category = self.search_dialog.category
        self.search_dialog.keyword_edit.setText(self.search_edit.text())
        self.search_dialog._set_category(target)
        if self.search_edit.text().strip():
            self._search_started = True
            self._show_search_results()
            self.search_hint.hide()
            self.search_dialog.show()
            self.search_dialog.notice.show()
        else:
            self._search_started = False
            self._sync_search_visibility()
        if self.search_edit.text().strip() and target == was_category:
            self._run_search()

    def _on_search_text_changed(self, _text: str) -> None:
        return None

    def _sync_search_text(self, text: str) -> None:
        if hasattr(self, "search_dialog"):
            self.search_dialog.keyword_edit.setText(text)

    def _run_search(self) -> None:
        keyword = self.search_edit.text().strip()
        if not keyword:
            self.search_dialog.notice.set_state("请先输入作品名", "warning")
            return
        self._search_started = True
        self.search_hint.hide()
        self.search_dialog.show()
        self._show_search_results()
        self.search_dialog.notice.show()
        self.search_dialog.keyword_edit.setText(keyword)
        self.search_dialog._start_search()
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _hide_search_results(self) -> None:
        if hasattr(self, "results_wrap"):
            self.results_wrap.hide()
        if hasattr(self, "feed_scroll"):
            self.feed_scroll.show()
        dialog = getattr(self, "search_dialog", None)
        if dialog is None:
            return
        try:
            dialog.deck.hide()
            for widget in (
                dialog.source_position_label,
                dialog.source_dots_label,
                dialog.prev_source_button,
                dialog.next_source_button,
            ):
                widget.hide()
        except Exception:
            pass

    def _show_search_results(self) -> None:
        if hasattr(self, "feed_scroll"):
            self.feed_scroll.hide()
        if hasattr(self, "results_wrap"):
            self.results_wrap.show()
        dialog = getattr(self, "search_dialog", None)
        if dialog is None:
            return
        try:
            dialog.deck.show()
            for widget in (
                dialog.source_position_label,
                dialog.source_dots_label,
                dialog.prev_source_button,
                dialog.next_source_button,
            ):
                widget.show()
        except Exception:
            pass

    def _sync_search_visibility(self) -> None:
        if getattr(self, "_mode", "search") != "search":
            return
        if self._search_started and self.search_dialog.keyword_edit.text().strip():
            self.search_hint.hide()
            self.search_dialog.show()
            self._show_search_results()
            self.search_dialog.notice.show()
        else:
            self.search_hint.hide()
            self.search_dialog.hide()
            self.search_dialog.notice.hide()
            if hasattr(self, "results_wrap"):
                self.results_wrap.hide()
            if hasattr(self, "feed_scroll"):
                self.feed_scroll.show()

    def open_search(self) -> None:
        self.set_mode("search", focus=True)

    # ------------------------------------------------------- trending feed
    def _feed_cache_path(self) -> Path:
        return self.runtime.paths.home / "cache" / "bangumi_calendar.json"

    def _feed_cover_cache_dir(self) -> Path:
        return self.runtime.paths.home / "cache" / "feed_covers"

    def _bootstrap_feed(self) -> None:
        if not hasattr(self, "feed_grid"):
            return
        days, fetched_at = load_calendar_cache(self._feed_cache_path())
        if days:
            self._set_feed_days(days, fetched_at)
        self._render_feed()
        self._feed_ready = True
        self._maybe_auto_refresh_feed()

    def _feed_needs_refresh(self) -> bool:
        if self._feed_loading or self._closing:
            return False
        if not self._feed_days_list or self._feed_error:
            return True
        return time.time() - self._feed_cache_ts > CALENDAR_CACHE_MAX_AGE

    def _maybe_auto_refresh_feed(self) -> None:
        """启动/进入搜索时按需加载；未加载、失败或缓存过期才请求，重试统一带 60 秒冷却。"""
        if not self._feed_needs_refresh():
            return
        now = time.time()
        if self._feed_last_attempt and now - self._feed_last_attempt < 60:
            return
        self._maybe_refresh_feed()

    def check_feed_on_startup(self) -> None:
        """打开软件后检查一次正在热播（未加载/失败/缓存过期才加载，60 秒冷却）。"""
        self._maybe_auto_refresh_feed()

    def _maybe_refresh_feed(self) -> None:
        if self._feed_loading or self._closing:
            return
        app = QApplication.instance()
        if app is not None and app.platformName() == "offscreen":
            return
        self._refresh_feed()

    def _refresh_feed(self, force: bool = False) -> None:
        if self._feed_loading or self._closing:
            return
        self._feed_loading = True
        self._feed_error = ""
        self._feed_last_attempt = time.time()
        if hasattr(self, "feed_grid"):
            self._render_feed()
        self._feed_fetch_pool.start(_FeedFetchJob(self._feed_fetch_signals))

    def _on_feed_fetched(self, days, error) -> None:
        self._feed_loading = False
        if days:
            self._feed_error = ""
            self._feed_cache_ts = time.time()
            self._set_feed_days(days, self._feed_cache_ts)
            save_calendar_cache(self._feed_cache_path(), list(days), self._feed_cache_ts)
        elif not self._feed_days_list:
            self._feed_error = str(error or "加载失败")
        if hasattr(self, "feed_grid"):
            self._render_feed()
        if error and not self._closing:
            QTimer.singleShot(61000, self._maybe_auto_refresh_feed)

    def _set_feed_days(self, days_list, fetched_at: float = 0.0) -> None:
        self._feed_days_list = [
            day for day in (days_list or [])
            if isinstance(day, dict) and isinstance(day.get("items"), list)
        ]
        self._feed_days = {}
        for day in self._feed_days_list:
            try:
                weekday = int(day.get("weekday") or 0)
            except (TypeError, ValueError):
                continue
            if weekday in WEEKDAY_LABELS:
                self._feed_days[weekday] = list(day.get("items") or [])
        self._feed_cache_ts = float(fetched_at or 0.0)
        if self._feed_days and self._feed_weekday not in self._feed_days:
            self._feed_weekday = min(self._feed_days)
        for weekday, button in getattr(self, "feed_weekday_buttons", {}).items():
            button.setChecked(weekday == self._feed_weekday)

    def _set_feed_weekday(self, weekday: int) -> None:
        weekday = int(weekday)
        if weekday not in WEEKDAY_LABELS:
            return
        self._feed_weekday = weekday
        button = getattr(self, "feed_weekday_buttons", {}).get(weekday)
        if button is not None:
            button.setChecked(True)
        self._render_feed_day()

    def _render_feed(self) -> None:
        if not hasattr(self, "feed_grid"):
            return
        if not self._feed_days_list:
            self.feed_weekday_host.hide()
            self.feed_day_title.setText("正在热播")
            self.feed_day_count.setText("")
            self.feed_grid.set_cards([])
            self.feed_grid.hide()
            self.feed_busy_host.show()
            self.feed_spinner.set_running(self._feed_loading)
            if self._feed_loading:
                self.feed_status.setText("正在获取正在热播番剧…")
            elif self._feed_error:
                self.feed_status.setText("暂时无法获取正在热播番剧\n请检查网络后重试")
            else:
                self.feed_status.setText("正在热播暂未加载")
            self.feed_status.show()
            self.feed_retry_button.setVisible(bool(self._feed_error) and not self._feed_loading)
            return
        self.feed_weekday_host.show()
        self.feed_spinner.set_running(False)
        self.feed_busy_host.hide()
        self.feed_status.hide()
        self.feed_retry_button.hide()
        self._render_feed_day()

    def _render_feed_day(self) -> None:
        if not hasattr(self, "feed_grid"):
            return
        items = list(self._feed_days.get(self._feed_weekday) or [])
        day_label = WEEKDAY_LABELS.get(self._feed_weekday, "正在热播")
        self.feed_day_title.setText(f"{day_label} · 正在热播")
        self.feed_day_count.setText(f"{len(items)} 部" if items else "")
        self.feed_grid.set_cards([])
        self._feed_poster_labels = {}
        if not items:
            self.feed_grid.hide()
            self.feed_status.setText("这一天暂无放送信息")
            self.feed_status.show()
            return
        self.feed_status.hide()
        self.feed_grid.show()
        colors = tokens(self._theme_mode)
        cards: list[_FeedCard] = []
        for item in items:
            card = _FeedCard(item, colors)
            card.clicked.connect(self._on_feed_anime_clicked)
            cards.append(card)
            url = str(item.get("cover_url") or "")
            if url:
                self._feed_poster_labels.setdefault(url, []).append(card.poster)
                self._load_feed_cover(card.poster, url)
        self.feed_grid.set_cards(cards)
        QTimer.singleShot(0, self._update_feed_inner_width)

    def _load_feed_cover(self, poster: _FeedPoster, url: str) -> None:
        url = str(url or "").strip()
        if not url:
            return
        cached = self._feed_cover_cache.get(url)
        if cached is not None and not cached.isNull():
            poster.set_pixmap(cached)
            return
        path = self._feed_cover_cache_dir() / f"{hashlib.sha1(url.encode('utf-8')).hexdigest()}.png"
        if path.exists():
            pm = QPixmap(str(path))
            if not pm.isNull():
                self._feed_cover_cache[url] = pm
                poster.set_pixmap(pm)
                return
        if url in self._feed_cover_failed:
            return
        if url not in self._feed_cover_requested:
            self._feed_cover_requested.add(url)
            self._feed_cover_pool.start(_FeedCoverJob(url, self._feed_cover_signals))

    def _on_feed_cover_loaded(self, url, data) -> None:
        key = str(url)
        self._feed_cover_requested.discard(key)
        pm = QPixmap()
        ok = False
        if data:
            try:
                ok = pm.loadFromData(bytes(data)) and not pm.isNull()
            except (TypeError, ValueError):
                ok = False
        if not ok:
            self._feed_cover_failed.add(key)
            return
        self._feed_cover_cache[key] = pm
        try:
            path = self._feed_cover_cache_dir() / f"{hashlib.sha1(key.encode('utf-8')).hexdigest()}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            pm.save(str(path), "PNG")
        except OSError:
            pass
        for poster in list(self._feed_poster_labels.get(key, [])):
            try:
                poster.set_pixmap(pm)
            except RuntimeError:
                continue

    def _on_feed_anime_clicked(self, item) -> None:
        title = str((item or {}).get("title") or "").strip()
        if not title:
            return
        self.search_edit.blockSignals(True)
        self.search_edit.setText("")
        self.search_edit.blockSignals(False)
        self._set_category("anime")
        self.search_edit.blockSignals(True)
        self.search_edit.setText(title)
        self.search_edit.blockSignals(False)
        self._run_search()

    def _on_search_download(self, payload: Any) -> None:
        data = dict(payload or {})
        hit = data.get("hit")
        if hit is None:
            return
        request_refresh = getattr(self.runtime, "request_network_refresh", None)
        if callable(request_refresh):
            request_refresh(lambda: self._start_search_download(data))
        else:
            self._start_search_download(data)

    def _start_search_download(self, data: dict[str, Any], *, retried: bool = False) -> None:
        hit = data.get("hit")
        if hit is None:
            return
        extra = getattr(hit, "extra", None)
        if getattr(hit, "source", "") == "bilibili" or (
            isinstance(extra, dict) and extra.get("provider") == "bilibili"
        ):
            episode_id = str(data.get("episode_id") or "").strip()
            title_override = str(data.get("title_override") or "").strip()
            display_title = title_override or getattr(hit, "title", "")
            # 0.51：不切走搜索态；只给右下角小提示与队列后台任务。
            self.show_toast("正在解析 B 站视频…", "info")
            bili_kwargs: dict[str, Any] = {}
            if episode_id:
                bili_kwargs["episode_id"] = episode_id
            if title_override:
                bili_kwargs["title_override"] = title_override
            for key in ("audio_only", "max_height", "audio_quality"):
                value = data.get(key)
                if key == "audio_only":
                    if value:
                        bili_kwargs[key] = True
                elif value not in (None, "", 0):
                    bili_kwargs[key] = value
            run_async(
                self.runtime.download_bilibili_hit,
                args=(hit,),
                kwargs=bili_kwargs or None,
                on_success=self._after_bilibili_download,
                on_error=lambda message: self._handle_search_download_error(
                    message, data, "B 站任务创建失败", retried=retried
                ),
            )
            return
        tags = [hit.author] if getattr(hit, "author", "") else []
        extra_meta: dict[str, Any] = {}
        if isinstance(extra, dict):
            media_type = str(extra.get("media_type") or "anime")
            raw_headers = extra.get("download_headers")
            if isinstance(raw_headers, dict):
                source_headers = {
                    str(key): value
                    for key, value in raw_headers.items()
                    if str(key or "").strip() and value is not None
                }
                if source_headers:
                    extra_meta["source_headers"] = source_headers
        else:
            media_type = "anime"
        download_kwargs: dict[str, Any] = {
            "title": hit.title,
            "media_type": media_type,
            "tags": tags,
        }
        if extra_meta:
            download_kwargs["extra_meta"] = extra_meta
        self.show_toast("正在加入下载队列…", "info")
        sources = getattr(self.runtime, "sources", None)
        adapter = (
            sources.get(str(getattr(hit, "source", "") or ""))
            if isinstance(sources, dict)
            else None
        )
        resolver = getattr(self.runtime, "resolve_search_download_url", None)
        if callable(resolver) and callable(getattr(adapter, "resolve_download_url", None)):
            def launch() -> Any:
                resolved_url = resolver(hit)
                return self.runtime.download_url(resolved_url, **download_kwargs)

            run_async(
                launch,
                on_success=self._after_search_download,
                on_error=lambda message: self._handle_search_download_error(
                    message, data, "下载启动失败", retried=retried
                ),
            )
        else:
            run_async(
                self.runtime.download_url,
                args=(hit.url,),
                kwargs=download_kwargs,
                on_success=self._after_search_download,
                on_error=lambda message: self._handle_search_download_error(
                    message, data, "下载启动失败", retried=retried
                ),
            )

    def _handle_search_download_error(
        self, message: str, data: dict[str, Any], prefix: str, *, retried: bool = False
    ) -> None:
        runtime = self.runtime
        if (
            not retried
            and getattr(runtime, "network_mode", "auto") == "auto"
            and getattr(runtime, "_start_timers", False)
            and _looks_like_network_failure(message)
        ):
            request_refresh = getattr(runtime, "request_network_refresh", None)
            if callable(request_refresh):
                max_concurrent = getattr(runtime, "max_concurrent", None)
                before = (
                    str(getattr(runtime, "proxy", "") or ""),
                    max_concurrent() if callable(max_concurrent) else None,
                )

                def retry_if_changed() -> None:
                    after = (
                        str(getattr(runtime, "proxy", "") or ""),
                        max_concurrent() if callable(max_concurrent) else None,
                    )
                    if after == before:
                        self.show_toast(f"{prefix}：{str(message)[:80]}", "danger")
                        return
                    self.show_toast("检测到网络配置变化，正在重试…", "info")
                    self._start_search_download(data, retried=True)

                request_refresh(retry_if_changed)
                return
        self.show_toast(f"{prefix}：{str(message)[:80]}", "danger")

    def _after_search_download(self, task: Any) -> None:
        self.show_toast("已加入下载队列", "success")
        self._refresh_queue()

    def _after_bilibili_download(self, tasks: Any) -> None:
        rows = list(tasks or [])
        if not rows:
            self.show_toast("没有创建 B 站下载任务", "warning")
            return
        suffix = f"（{len(rows)} 个）" if len(rows) > 1 else ""
        self.show_toast(f"已加入下载队列{suffix}", "success")
        self._refresh_queue()

    def _on_search_subscribe(self, payload: Any) -> None:
        data = dict(payload or {})
        hit = data.get("hit")
        keyword = str(data.get("keyword") or "")
        if hit is None:
            return
        if hit.kind == "bangumi":
            prefill: dict[str, Any] = {
                "name": hit.title,
                "media_type": "anime",
                "source_type": "mikan",
                "source_url": hit.subscription_url,
                "rules": {},
            }
        else:
            prefill = {
                "name": keyword or hit.title,
                "media_type": "anime",
                "source_type": hit.source,
                "source_url": hit.subscription_url or keyword,
                "rules": ({"include_keywords": [hit.author]} if hit.author else {}),
                "tags": [source_label(hit.source)],
            }
        self.set_mode("queue")
        wizard = SubscriptionWizard(self.runtime, self, prefill=prefill)
        if wizard.exec() and wizard.saved_subscription is not None:
            saved = wizard.saved_subscription
            self._refresh_queue()
            self.show_toast(f"已保存订阅「{saved.name}」", "success")

    # ------------------------------------------------------------- toast
    def set_toast_handler(self, handler) -> None:
        self._toast_handler = handler

    def show_toast(self, text: str, tone: str = "info") -> None:
        text = str(text or "").strip()
        if not text:
            return
        if callable(self._toast_handler):
            try:
                self._toast_handler(text)
                return
            except Exception:
                pass
        self.toast_requested.emit(text, tone)
        self._show_local_toast(text)

    def _show_local_toast(self, text: str) -> None:
        old = self._local_toast
        if old is not None:
            try:
                old.hide()
                old.deleteLater()
            except RuntimeError:
                pass
        toast = QFrame(self)
        toast.setObjectName("Toast")
        layout = QHBoxLayout(toast)
        layout.setContentsMargins(14, 8, 14, 8)
        t = tokens(self._theme_mode)
        toast.setStyleSheet(
            f"QFrame#Toast {{ background: {t['tooltip_bg']}; border: 1px solid {t['tooltip_bg']}; "
            "border-radius: 12px; }"
        )
        label = QLabel(text, toast)
        label.setStyleSheet(f"color: {t['tooltip_fg']}; font-size: 12px; font-weight: 600; background: transparent;")
        layout.addWidget(label)
        toast.adjustSize()
        toast.setMaximumWidth(340)
        if toast.width() > 340:
            label.setWordWrap(True)
            label.setFixedWidth(300)
            toast.adjustSize()
        width = min(toast.width(), 340)
        x = max(16, self.width() - width - 18)
        y = max(16, self.height() - toast.height() - 18)
        start = QPoint(self.width() + 12, y)
        end = QPoint(x, y)
        toast.move(start)
        effect = QGraphicsOpacityEffect(toast)
        effect.setOpacity(0.0)
        toast.setGraphicsEffect(effect)
        toast.show()
        toast.raise_()
        pos_anim = QPropertyAnimation(toast, b"pos", self)
        pos_anim.setDuration(170)
        pos_anim.setStartValue(start)
        pos_anim.setEndValue(end)
        pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        pos_anim.start()
        op_anim = QPropertyAnimation(effect, b"opacity", self)
        op_anim.setDuration(170)
        op_anim.setStartValue(0.0)
        op_anim.setEndValue(1.0)
        op_anim.start()

        def close_toast() -> None:
            try:
                out = QPropertyAnimation(toast, b"pos", self)
                out.setDuration(170)
                out.setStartValue(toast.pos())
                out.setEndValue(QPoint(self.width() + 12, y))
                out.setEasingCurve(QEasingCurve.Type.InCubic)
                out.start()
                fade = QPropertyAnimation(effect, b"opacity", self)
                fade.setDuration(170)
                fade.setStartValue(effect.opacity())
                fade.setEndValue(0.0)
                fade.start()
                self._local_toast_anim = out
                QTimer.singleShot(190, self._drop_local_toast)
            except RuntimeError:
                pass

        toast._fade_out = close_toast  # type: ignore[attr-defined]
        self._local_toast = toast
        QTimer.singleShot(2800, close_toast)

    def _drop_local_toast(self) -> None:
        toast = self._local_toast
        self._local_toast = None
        if toast is not None:
            try:
                toast.hide()
                toast.deleteLater()
            except RuntimeError:
                pass

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "feed_hint"):
            self.feed_hint.setVisible(self.width() >= 620)
        self._update_feed_inner_width()
        self._place_local_toast()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # 页面可能在后台隐藏创建并渲染热播；首次显示时布局才拿到真实宽度，必须重新计算。
        self._update_feed_inner_width()
        QTimer.singleShot(0, self._update_feed_inner_width)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if (
            hasattr(self, "feed_scroll")
            and obj is self.feed_scroll.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            QTimer.singleShot(0, self._update_feed_inner_width)
        return super().eventFilter(obj, event)

    def _update_feed_inner_width(self) -> None:
        """热播内容块随视口收窄，上限为 8 列满排宽度；由外层布局居中。"""
        inner = getattr(self, "feed_inner", None)
        scroll = getattr(self, "feed_scroll", None)
        if inner is None or scroll is None:
            return
        try:
            viewport_w = int(scroll.viewport().width())
        except Exception:
            return
        if viewport_w < 240:
            # 隐藏/未布局页面的视口仍是默认小宽度；用模块宽度兜底，仍过小则等 showEvent/视口 resize。
            module_w = int(self.width())
            if module_w < 320:
                return
            available = module_w - 56
        else:
            available = viewport_w - 56
        if available < 240:
            return
        target = min(_FEED_BLOCK_MAX_WIDTH, available)
        if inner.width() != target:
            inner.setFixedWidth(target)

    def _place_local_toast(self) -> None:
        toast = self._local_toast
        if toast is None or not toast.isVisible():
            return
        try:
            x = max(16, self.width() - toast.width() - 18)
            y = max(16, self.height() - toast.height() - 18)
            toast.move(x, y)
        except RuntimeError:
            pass

    # --------------------------------------------------------- auto library import
    def _maybe_start_auto_import(self) -> None:
        if not self._auto_import_enabled or self._closing or self._auto_import_paused:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        try:
            task_ids = auto_importable_task_ids(self.runtime.db)
        except Exception:
            return
        if task_ids:
            self._start_import_worker(task_ids)

    def import_busy(self) -> bool:
        """是否有自动/手动入库 worker 在运行（库导出/转移前据此等待或拒绝）。"""
        worker = self._worker
        return bool(worker is not None and worker.isRunning())

    def pause_auto_import(self) -> None:
        """库导出/转移期间暂停自动入库：停定时器并拒绝新批次，不打断已在跑的 worker。"""
        self._auto_import_paused = True
        try:
            self._auto_import_timer.stop()
        except Exception:
            pass

    def resume_auto_import(self) -> None:
        """恢复自动入库；转移后将退出时不需调用，导出/失败路径必须调用以恢复定时器。"""
        if not self._auto_import_enabled or self._closing:
            return
        self._auto_import_paused = False
        try:
            self._auto_import_timer.start()
        except Exception:
            pass
        QTimer.singleShot(0, self._maybe_start_auto_import)

    def _on_manual_import_requested(self, task_id: str) -> None:
        if self._closing or not str(task_id or "").strip():
            return
        if self._worker is not None and self._worker.isRunning():
            self._pending_manual_ids.append(str(task_id))
            return
        self._start_import_worker([str(task_id)])

    def _start_import_worker(self, task_ids: list[str]) -> None:
        if self._closing or not task_ids:
            return
        self._import_results = []
        self._importing_ids = {str(t) for t in task_ids}
        worker = _LibraryImportWorker(
            str(self.runtime.paths.db_path),
            str(self.runtime.paths.staging_dir),
            task_ids,
            self._vault_db_path,
            str(self._vault_root),
            self,
        )
        worker.job_done.connect(self._on_import_job_done)
        worker.done.connect(self._on_import_done)
        worker.failed.connect(self._on_import_failed)
        worker.finished.connect(self._on_import_thread_finished)
        self._worker = worker
        worker.start()

    def _assert_task_not_importing(self, task_id: str) -> None:
        if str(task_id) in self._importing_ids:
            raise RuntimeError("该任务正在入库，请稍候再删除")

    def _on_import_job_done(self, result: dict) -> None:
        if isinstance(result, dict):
            self._import_results.append(result)

    def _on_import_done(self, results: list) -> None:
        rows = [r for r in (results or []) if isinstance(r, dict)]
        new_ids: list[str] = []
        all_ids: list[str] = []
        failures: list[str] = []
        for row in rows:
            if row.get("success"):
                for iid in row.get("item_ids") or []:
                    iid = str(iid or "")
                    if iid and iid not in all_ids:
                        all_ids.append(iid)
                for iid in row.get("new_item_ids") or []:
                    iid = str(iid or "")
                    if iid and iid not in new_ids:
                        new_ids.append(iid)
            else:
                failures.append(str(row.get("message") or "入库失败"))
        if new_ids or all_ids:
            payload = list(dict.fromkeys(new_ids)) or list(dict.fromkeys(all_ids))
            self.items_imported.emit(payload)
            self.show_toast(f"已入库 {len(set(all_ids))} 项", "success")
        elif failures:
            self.show_toast("入库失败，可在下载队列重试", "danger")
        completed = self.pages.get("completed")
        if completed is not None:
            completed._signature = None
            completed.refresh()
        if self._mode == "queue":
            self._queue_refresh_timer.start()

    def _on_import_failed(self, message: str) -> None:
        self.show_toast("入库失败，可在下载队列重试", "danger")

    def _on_import_thread_finished(self) -> None:
        if self.sender() is self._worker:
            self._worker = None
            self._importing_ids.clear()
        if self._closing:
            self._finish_shutdown()
            return
        if self._pending_manual_ids:
            pending = list(dict.fromkeys(self._pending_manual_ids))
            self._pending_manual_ids = []
            self._start_import_worker(pending)
            return
        if self._auto_import_enabled:
            QTimer.singleShot(0, self._maybe_start_auto_import)

    # ---------------------------------------------------------------- lifecycle
    def shutdown(self) -> None:
        if self._closing and self._shutdown_complete:
            return
        self._closing = True
        try:
            self._auto_import_timer.stop()
        except Exception:
            pass
        for attr in ("_feed_fetch_pool", "_feed_cover_pool"):
            pool = getattr(self, attr, None)
            if pool is not None:
                try:
                    pool.clear()
                except Exception:
                    pass
        bilibili_page = getattr(self, "bilibili_page", None)
        if bilibili_page is not None and hasattr(bilibili_page, "shutdown"):
            try:
                bilibili_page.shutdown()
            except Exception:
                pass
        if self._worker is not None and self._worker.isRunning():
            # 运行中的 QThread 不能销毁也不能在 UI 线程等：等 finished 槽触发后再收尾。
            # 调用方（主窗口）在 import_busy() 时已阻止退出；这里只做最后一道防崩溃保护。
            return
        if self._worker is not None:
            self._worker = None
        self._finish_shutdown()

    def _finish_shutdown(self) -> None:
        if self._shutdown_complete:
            return
        self._shutdown_complete = True
        self._importing_ids.clear()
        try:
            self.runtime.shutdown()
        except Exception:
            pass

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_F5:
            self.refresh_current()
            return
        super().keyPressEvent(event)


_ITEM_ID_RE = re.compile(r"^[A-Za-z]{2,4}_[0-9a-f]{12}$")


def _unique_item_ids(values: Any) -> list[str]:
    out: list[str] = []
    for value in values or []:
        text = str(value or "").strip()
        if text and _ITEM_ID_RE.match(text) and text not in out:
            out.append(text)
    return out


def _owned_imported_item_ids(task) -> list[str]:
    """返回可确认由该下载任务新建的库条目 id（重复命中的既有条目不算归属）。"""
    meta = getattr(task, "meta", None)
    meta = meta if isinstance(meta, dict) else {}
    if "imported_new_item_ids" in meta:
        raw = meta.get("imported_new_item_ids")
        return _unique_item_ids(raw if isinstance(raw, list) else [])
    # 0.58 之前入库的任务只有 handoff_message 文本：仅「新增」且「重复 0 个」时可确认全部归属本任务。
    message = str(getattr(task, "handoff_message", "") or "")
    if "已自动入库 DSLB" not in message or "新增 " not in message or "重复 0 个" not in message:
        return []
    marker = "条目 "
    index = message.rfind(marker)
    if index < 0:
        return []
    tail = message[index + len(marker):].strip()
    return _unique_item_ids(re.split(r"[,，]\s*", tail))


def _normalized_theme(mode: str | None) -> str:
    value = str(mode or "light")
    return value if value in DL_THEMES else "light"
