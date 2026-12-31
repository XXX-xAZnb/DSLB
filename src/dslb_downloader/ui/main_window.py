"""主窗口：左侧 Fluent NavigationView 导航 + 右侧 Mica 内容区 + Toast。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from .dialogs.search_dialog import SearchDialog, _looks_like_network_failure
from .dialogs.subscription_wizard import SubscriptionWizard
from .format import source_label
from .icons import make_app_icon, make_icon
from .pages.completed import CompletedPage
from .pages.downloads import DownloadsPage
from .pages.resource_sites import ResourceSitesPage
from .pages.settings import SettingsPage
from .pages.subscriptions import SubscriptionsPage
from .runtime import Runtime
from .theme import build_qss, tokens
from .widgets import ContourPanel, make_label
from .workers import run_async

SIDEBAR_WIDTH = 232

NAV_ITEMS: tuple[tuple[str, str, str, str], ...] = (
    ("subscriptions", "索引 / 订阅", "管理索引订阅与筛选规则", "library"),
    ("downloads", "下载", "进行中的下载与队列", "arrow_download"),
    ("completed", "已完成", "本地产物与暂存目录", "checkmark_circle"),
    ("resources", "资源站", "常用资源网站入口与登录状态", "globe"),
    ("settings", "设置", "后端、网络与外观", "settings"),
)


class MainWindow(QMainWindow):
    def __init__(self, runtime: Runtime, parent: QWidget | None = None):
        super().__init__(parent)
        self.runtime = runtime
        self._theme_mode = runtime.theme
        self._page_key = "subscriptions"
        self.setWindowTitle("DSLB-Downloader")
        self.setWindowIcon(make_app_icon())
        self.resize(1220, 800)
        self.setMinimumSize(1040, 690)
        self._build_ui()
        self._apply_theme(self._theme_mode)
        self.navigate("subscriptions")
        self.runtime.state_changed.connect(self._on_state_changed)
        self.runtime.backend_changed.connect(self._update_sidebar_status)
        self._update_sidebar_status()
        self._setup_shortcuts()

    # ------------------------------------------------------------------ 构建

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # ---- 左侧 Fluent 导航 --------------------------------------------
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDTH)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(12, 18, 12, 14)
        side_layout.setSpacing(2)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        brand_icon = QLabel()
        brand_icon.setObjectName("BrandIcon")
        brand_icon.setFixedSize(36, 36)
        brand_icon.setPixmap(make_app_icon(36).pixmap(36, 36))
        brand_row.addWidget(brand_icon)
        brand_text = QVBoxLayout()
        brand_text.setSpacing(0)
        brand_text.addWidget(make_label("DSLB Downloader", "BrandTitle"))
        brand_text.addWidget(make_label("本地下载与索引", "BrandSub"))
        brand_row.addLayout(brand_text)
        brand_row.addStretch(1)
        side_layout.addLayout(brand_row)
        side_layout.addSpacing(18)
        side_layout.addWidget(make_label("导航", "NavSection"))
        side_layout.addSpacing(4)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        self._nav_icon_names: dict[str, str] = {}
        for key, label, tooltip, icon_name in NAV_ITEMS:
            button = QPushButton(label)
            button.setObjectName("NavButton")
            button.setCheckable(True)
            button.setToolTip(tooltip)
            button.setIconSize(QSize(18, 18))
            button.clicked.connect(lambda _checked=False, k=key: self.navigate(k))
            self.nav_group.addButton(button)
            self.nav_buttons[key] = button
            self._nav_icon_names[key] = icon_name
            side_layout.addWidget(button)
        side_layout.addStretch(1)
        self.backend_footer = make_label("内置引擎未启动", "SidebarFoot", wrap=True)
        side_layout.addWidget(self.backend_footer)
        self._version_label = make_label(f"v{__version__}  ·  本地", "SidebarFoot")
        side_layout.addWidget(self._version_label)
        root_layout.addWidget(sidebar)

        # ---- 右侧内容 ----------------------------------------------------
        self.content_root = ContourPanel(self._theme_mode)
        self.content_root.setObjectName("ContentRoot")
        content_layout = QVBoxLayout(self.content_root)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self.stack = QStackedWidget()
        self.stack.setObjectName("PageStack")
        content_layout.addWidget(self.stack)
        root_layout.addWidget(self.content_root, 1)

        self.pages: dict[str, QWidget] = {
            "subscriptions": SubscriptionsPage(self.runtime),
            "downloads": DownloadsPage(self.runtime),
            "completed": CompletedPage(self.runtime),
            "resources": ResourceSitesPage(self.runtime),
            "settings": SettingsPage(self.runtime),
        }
        for page in self.pages.values():
            self.stack.addWidget(page)
        # 只让堆栈自身透明；无选择器的 setStyleSheet 会级联到所有子控件，把卡片/按钮底色洗掉。
        self.stack.setStyleSheet("QStackedWidget#PageStack { background: transparent; }")

        subs_page = self.pages["subscriptions"]
        downloads_page = self.pages["downloads"]
        completed_page = self.pages["completed"]
        resources_page = self.pages["resources"]
        settings_page = self.pages["settings"]
        self.runtime.toast_requested.connect(self.show_toast)
        subs_page.search_requested.connect(self.open_search)
        subs_page.open_downloads.connect(lambda: self.navigate("downloads"))
        subs_page.toast_requested.connect(self.show_toast)
        downloads_page.search_requested.connect(self.open_search)
        downloads_page.open_completed.connect(lambda: self.navigate("completed"))
        downloads_page.toast_requested.connect(self.show_toast)
        completed_page.open_downloads.connect(lambda: self.navigate("downloads"))
        completed_page.toast_requested.connect(self.show_toast)
        resources_page.toast_requested.connect(self.show_toast)
        settings_page.toast_requested.connect(self.show_toast)

        # ---- Toast ------------------------------------------------------
        self.toast = QFrame(self.centralWidget())
        self.toast.setObjectName("Toast")
        toast_layout = QHBoxLayout(self.toast)
        toast_layout.setContentsMargins(14, 9, 14, 9)
        self.toast_label = QLabel("")
        self.toast_label.setObjectName("ToastText")
        self.toast_label.setWordWrap(True)
        toast_layout.addWidget(self.toast_label)
        self.toast.setVisible(False)
        self.toast.setMaximumWidth(620)
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.setInterval(4200)
        self._toast_timer.timeout.connect(self.toast.hide)
        self._refresh_nav_icons()

    def _setup_shortcuts(self) -> None:
        for index, key in enumerate(
            ("subscriptions", "downloads", "completed", "resources", "settings"), start=1
        ):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index}"), self)
            shortcut.activated.connect(lambda k=key: self.navigate(k))
        search_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        search_shortcut.activated.connect(self.open_search)
        refresh_shortcut = QShortcut(QKeySequence("F5"), self)
        refresh_shortcut.activated.connect(self._refresh_current)

    # ------------------------------------------------------------------ 主题/导航/Toast

    def _refresh_nav_icons(self) -> None:
        t = tokens(self._theme_mode)
        for key, button in self.nav_buttons.items():
            selected = key == self._page_key
            color = t["sidebar_accent"] if selected else t["sidebar_text"]
            button.setIcon(make_icon(self._nav_icon_names[key], color, 18))
        if hasattr(self, "_version_label"):
            self._version_label.setText(f"v{__version__}  ·  本地")

    def _apply_theme(self, mode: str) -> None:
        self._theme_mode = mode if mode in ("light", "dark") else "light"
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_qss(self._theme_mode))
        self.content_root.set_mode(self._theme_mode)
        self._refresh_nav_icons()
        for page in self.pages.values():
            if hasattr(page, "refresh"):
                page.refresh()
        self._place_toast()

    def _on_state_changed(self) -> None:
        if self.runtime.theme != self._theme_mode:
            self._apply_theme(self.runtime.theme)
        self._update_sidebar_status()

    def _update_sidebar_status(self) -> None:
        if self.runtime.backend_active:
            self.backend_footer.setText("内置引擎就绪  ·  " + (self.runtime.backend_message or ""))
        else:
            self.backend_footer.setText("内置引擎未启动")

    def navigate(self, key: str) -> None:
        page = self.pages.get(key)
        if page is None:
            return
        self._page_key = key
        self.stack.setCurrentWidget(page)
        self.nav_buttons[key].setChecked(True)
        self._refresh_nav_icons()
        if hasattr(page, "refresh"):
            page.refresh()

    def _refresh_current(self) -> None:
        page = self.pages.get(self._page_key)
        if page is not None and hasattr(page, "refresh"):
            page.refresh()

    def show_toast(self, text: str, tone: str = "info") -> None:
        t = tokens(self._theme_mode)
        self.toast_label.setText(str(text or ""))
        self.toast_label.setStyleSheet(f"color: {t['tooltip_fg']};")
        border = {"danger": t["danger"], "success": t["success"], "warning": t["warning"]}.get(
            tone, t["accent"]
        )
        self.toast.setStyleSheet(
            f"QFrame#Toast {{ background: {t['tooltip_bg']}; border: 1px solid {border}; "
            f"border-radius: 8px; }}"
        )
        self._place_toast()
        self.toast.show()
        self.toast.raise_()
        self._toast_timer.start()

    def _place_toast(self) -> None:
        if not hasattr(self, "toast"):
            return
        max_width = min(620, max(200, self.width() - 280))
        self.toast.setMaximumWidth(max_width)
        width = min(max(self.toast.sizeHint().width(), 220), max_width)
        self.toast.setFixedWidth(width)
        # 先定宽再重算高度：长文本换行后撑高提示条，避免底边被裁切。
        self.toast.adjustSize()
        width = self.toast.width()
        x = SIDEBAR_WIDTH + (self.width() - SIDEBAR_WIDTH - width) // 2
        y = max(20, self.height() - self.toast.height() - 26)
        self.toast.move(x, y)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_toast()

    # ------------------------------------------------------------------ 搜索 / 订阅联动

    def open_search(self) -> None:
        dialog = SearchDialog(self.runtime, self)
        dialog.download_requested.connect(self._on_search_download)
        dialog.subscribe_requested.connect(self._on_search_subscribe)
        dialog.exec()

    def _on_search_download(self, payload: Any) -> None:
        data = dict(payload or {})
        hit = data.get("hit")
        if hit is None:
            return
        request_refresh = getattr(self.runtime, "request_network_refresh", None)
        if callable(request_refresh):
            # 点下载/创建任务前刷新一次自动网络配置，完成后再真正创建下载 worker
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
            self.navigate("downloads")
            self.show_toast(f"正在解析 B 站视频：{display_title}", "info")
            bili_kwargs: dict[str, Any] = {}
            if episode_id:
                bili_kwargs["episode_id"] = episode_id
            if title_override:
                bili_kwargs["title_override"] = title_override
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
        extra = getattr(hit, "extra", None)
        media_type = str(extra.get("media_type") or "anime") if isinstance(extra, dict) else "anime"
        extra_meta: dict[str, Any] = {}
        if isinstance(extra, dict):
            raw_headers = extra.get("download_headers")
            if isinstance(raw_headers, dict):
                source_headers = {
                    str(key): str(value)
                    for key, value in raw_headers.items()
                    if str(key or "").strip() and value is not None
                }
                if source_headers:
                    extra_meta["source_headers"] = source_headers
        download_kwargs: dict[str, Any] = {
            "title": hit.title,
            "media_type": media_type,
            "tags": tags,
        }
        if extra_meta:
            download_kwargs["extra_meta"] = extra_meta
        self.navigate("downloads")
        self.show_toast(f"正在开始下载：{hit.title}", "info")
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
                return self.runtime.download_url(
                    resolved_url,
                    **download_kwargs,
                )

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
        """自动模式网络类失败：重检一次，仅代理/并发确有变化时重试一次下载启动。"""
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
                        self.show_toast(f"{prefix}：{message}", "danger")
                        return
                    self.show_toast("检测到网络配置变化，正在重试下载…", "info")
                    self._start_search_download(data, retried=True)

                request_refresh(retry_if_changed)
                return
        self.show_toast(f"{prefix}：{message}", "danger")

    def _after_search_download(self, task: Any) -> None:
        title = getattr(task, "title", "")
        self.navigate("downloads")
        self.show_toast(f"已加入下载队列：{title}", "success")

    def _after_bilibili_download(self, tasks: Any) -> None:
        rows = list(tasks or [])
        self.navigate("downloads")
        if not rows:
            self.show_toast("没有创建 B 站下载任务", "warning")
            return
        title = getattr(rows[0], "title", "")
        suffix = f" 等 {len(rows)} 个视频" if len(rows) > 1 else ""
        self.show_toast(f"已加入下载队列：{title}{suffix}", "success")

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
        self.navigate("subscriptions")
        wizard = SubscriptionWizard(self.runtime, self, prefill=prefill)
        if wizard.exec() and wizard.saved_subscription is not None:
            saved = wizard.saved_subscription
            self.pages["subscriptions"].refresh()
            self.show_toast(f"已保存订阅「{saved.name}」", "success")

    # ------------------------------------------------------------------ 退出

    def closeEvent(self, event) -> None:  # noqa: N802
        self._toast_timer.stop()
        try:
            self.runtime.shutdown()
        except Exception:
            pass
        super().closeEvent(event)


__all__ = ["MainWindow"]
