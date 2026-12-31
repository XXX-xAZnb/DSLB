"""搜索作品对话框（0.10.0）：按来源堆叠整页结果 + 分层信息补全。

- 每个来源一页，置于堆叠卡片中；当前来源页内部可纵向滚动；
- 顶部「上一来源 / 下一来源」按钮切换来源；滚轮只在当前来源页内正常滚动，不自动切源；
- B站：封面（异步）、完整简介/统计、视频分P/番剧选集（异步补全，单集可直接下载）；
- BT/磁力来源：显示已有发布信息，点击「查看种子内容」按需解析/显示文件列表。
"""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...core.models import SearchHit, SearchReport
from ..format import (
    fmt_count,
    fmt_duration,
    fmt_size,
    fmt_time,
    source_label,
)
from ..icons import make_icon
from ..runtime import Runtime
from ..theme import tokens
from ..widgets import ElidedLabel, NoticeBar, StatusBadge, make_label
from ..workers import run_async

_NETWORK_FAILURE_MARKERS = (
    "winerror",
    "timed out",
    "timeout",
    "urlerror",
    "connection",
    "getaddrinfo",
    "network is unreachable",
    "remote end closed",
    "请求失败",
    "连接失败",
    "无法连接",
    "超时",
    "远程主机",
    "网络不可达",
)
ANIME_SEARCH_SOURCES = ("mikan", "nyaa", "dmhy", "acgrip", "bangumimoe", "bilibili")
BOOK_SEARCH_SOURCES = ("gutenberg", "standardebooks", "wikisource")
BOOK_SOURCE_NAMES = frozenset(BOOK_SEARCH_SOURCES)
_BOOK_SOURCE_HINTS = {
    "gutenberg": "Project Gutenberg 公版电子书（EPUB）",
    "standardebooks": "Standard Ebooks 精校公版电子书（EPUB）",
    "wikisource": "中文维基文库公版文本（EPUB）",
}


def _looks_like_network_failure(message: object) -> bool:
    text = str(message or "").casefold()
    return any(marker in text for marker in _NETWORK_FAILURE_MARKERS)


class _PagedScrollArea(QScrollArea):
    """当前来源的内部滚动区；滚轮只做页内正常滚动，不触发切源。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setObjectName("SourcePaneScroll")
        self.setStyleSheet("QScrollArea#SourcePaneScroll { background: transparent; border: none; } QScrollArea#SourcePaneScroll > QWidget > QWidget { background: transparent; }")

class _SourceDeck(QWidget):
    """来源堆叠容器：统一圆角外框完整包住当前来源页，底部堆叠层留在外框内。"""

    def __init__(self, stack: QStackedWidget, theme_getter, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme_getter = theme_getter
        self.stack = stack
        layout = QVBoxLayout(self)
        # 四边统一留白，外框完整包住当前来源页，不再绘制像滚动条的底部条
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(0)
        layout.addWidget(stack)
        self.setMinimumHeight(280)

    def _colors(self) -> tuple[QColor, QColor, QColor]:
        try:
            t = tokens(self._theme_getter())
        except Exception:
            t = {}
        card = QColor(str(t.get("card") or "#FFFFFF"))
        soft = QColor(str(t.get("panel_soft") or "#E6EEF9"))
        hair = QColor(str(t.get("hair") or "#C9D4E6"))
        return card, soft, hair

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        card, soft, hair = self._colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        frame = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        painter.setPen(QPen(hair, 1))
        painter.setBrush(soft)
        painter.drawRoundedRect(frame, 12, 12)
        painter.end()


class SearchDialog(QDialog):
    download_requested = Signal(object)  # {"hit": SearchHit, "keyword": str, 可带 episode_id/title_override}
    subscribe_requested = Signal(object)  # {"hit": SearchHit, "keyword": str}

    def __init__(self, runtime: Runtime, parent=None, *, initial_keyword: str = ""):
        super().__init__(parent)
        self.runtime = runtime
        self._generation = 0
        self._keyword = initial_keyword
        self._report: SearchReport | None = None
        self._page_sources: list[str] = []
        self._work_views: dict[str, dict[str, Any]] = {}
        self._hit_views: dict[int, dict[str, Any]] = {}
        self._enriched: dict[int, dict[str, Any]] = {}
        self._enriching: set[int] = set()
        self._inspect_cache: dict[int, dict[str, Any]] = {}
        self._cover_cache: dict[str, QPixmap] = {}
        self._cover_labels: dict[str, list[QLabel]] = {}
        self._workers: set[Any] = set()
        self._network_retry_generation = -1
        self._last_search_sources: list[str] = []
        self.category = "anime"
        self.setWindowTitle("搜索作品")
        self.setModal(True)
        self.resize(1120, 820)
        self.setMinimumSize(900, 640)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 14, 24, 16)
        root.setSpacing(10)

        # Google 式居中搜索区：大标题 + 圆角胶囊搜索栏 + 番剧/书籍分类。
        hero = QWidget()
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(0, 26, 0, 8)
        hero_layout.setSpacing(14)
        self.hero_title = make_label("搜索作品", "SearchHeroTitle")
        self.hero_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hero_layout.addWidget(self.hero_title)

        self.search_bar = QFrame()
        self.search_bar.setObjectName("GoogleSearchBar")
        self.search_bar.setFixedHeight(54)
        self.search_bar.setMaximumWidth(760)
        bar_layout = QHBoxLayout(self.search_bar)
        bar_layout.setContentsMargins(18, 5, 6, 5)
        bar_layout.setSpacing(8)
        self.search_icon_label = QLabel()
        self.search_icon_label.setObjectName("SearchIcon")
        self.search_icon_label.setPixmap(make_icon("search", self._accent_color(), 18).pixmap(18, 18))
        bar_layout.addWidget(self.search_icon_label)
        self.keyword_edit = QLineEdit(initial_keyword)
        self.keyword_edit.setObjectName("GoogleSearchInput")
        self.keyword_edit.setPlaceholderText(self._placeholder_for_category("anime"))
        self.keyword_edit.returnPressed.connect(self._start_search)
        bar_layout.addWidget(self.keyword_edit, 1)
        self.search_button = QPushButton("搜索")
        self.search_button.setObjectName("GoogleSearchButton")
        self.search_button.setFixedHeight(40)
        self.search_button.setMinimumWidth(78)
        self.search_button.clicked.connect(self._start_search)
        bar_layout.addWidget(self.search_button)
        hero_layout.addWidget(self.search_bar, 0, Qt.AlignmentFlag.AlignHCenter)

        category_row = QHBoxLayout()
        category_row.setSpacing(4)
        category_row.addStretch(1)
        self.category_group = QButtonGroup(self)
        self.category_group.setExclusive(True)
        self.category_buttons: dict[str, QPushButton] = {}
        for key, label in (("anime", "番剧"), ("books", "书籍")):
            button = QPushButton(label)
            button.setObjectName("SearchCategoryTab")
            button.setCheckable(True)
            button.setChecked(key == "anime")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, k=key: self._set_category(k))
            self.category_group.addButton(button)
            self.category_buttons[key] = button
            category_row.addWidget(button)
        category_row.addStretch(1)
        hero_layout.addLayout(category_row)
        root.addWidget(hero)

        self.notice = NoticeBar("输入作品名后按 Enter 或点击「搜索」", "info")
        root.addWidget(self.notice)

        # 结果区仍按来源分页浏览（来源选择芯片已隐藏，由分类决定本次搜索来源集合）
        switch_row = QHBoxLayout()
        switch_row.setSpacing(8)
        self.source_position_label = make_label("来源 0 / 0", "CardMeta")
        switch_row.addWidget(self.source_position_label)
        self.source_dots_label = make_label("", "MonoMuted")
        switch_row.addWidget(self.source_dots_label)
        switch_row.addStretch(1)
        self.prev_source_button = QPushButton("‹ 上一来源")
        self.prev_source_button.setObjectName("Ghost")
        self.prev_source_button.clicked.connect(lambda: self.switch_source(-1))
        self.next_source_button = QPushButton("下一来源 ›")
        self.next_source_button.setObjectName("Ghost")
        self.next_source_button.clicked.connect(lambda: self.switch_source(1))
        switch_row.addWidget(self.prev_source_button)
        switch_row.addWidget(self.next_source_button)
        root.addLayout(switch_row)

        self.source_stack = QStackedWidget()
        self.source_stack.setObjectName("SourceStack")
        self.results_host = self.source_stack
        self.deck = _SourceDeck(self.source_stack, lambda: self.runtime.theme)
        root.addWidget(self.deck, 1)
        self.roll_hint = make_label(
            "使用上方「上一来源 / 下一来源」按钮切换来源；滚轮只滚动当前来源内容",
            "Hint",
            wrap=True,
        )
        root.addWidget(self.roll_hint)

        footer = QHBoxLayout()
        self.status_label = make_label("", "MonoMuted")
        footer.addWidget(self.status_label)
        footer.addStretch(1)
        close = QPushButton("关闭")
        close.setObjectName("Secondary")
        close.clicked.connect(self.reject)
        footer.addWidget(close)
        root.addLayout(footer)

        self._update_source_nav()
        if initial_keyword.strip():
            self.keyword_edit.setFocus()
            self.keyword_edit.selectAll()
        # 打开搜索窗口即触发一次自动网络检测（后台；manual/离线测试直接跳过）
        request_refresh = getattr(self.runtime, "request_network_refresh", None)
        if callable(request_refresh):
            request_refresh()

    # ------------------------------------------------------------------ 搜索

    @staticmethod
    def _placeholder_for_category(category: str) -> str:
        if category == "books":
            return "搜索书名、作者（Project Gutenberg / Standard Ebooks / 维基文库）"
        return "搜索番剧、动画、字幕组资源…"

    def selected_sources(self) -> list[str]:
        return list(BOOK_SEARCH_SOURCES if self.category == "books" else ANIME_SEARCH_SOURCES)

    def _set_category(self, category: str) -> None:
        target = "books" if str(category) == "books" else "anime"
        for key, button in self.category_buttons.items():
            button.setChecked(key == target)
        if target == self.category:
            return
        self.category = target
        self.keyword_edit.setPlaceholderText(self._placeholder_for_category(target))
        if self.keyword_edit.text().strip():
            self._start_search()
        else:
            self._clear_results()
            self.notice.set_state("输入作品名后按 Enter 或点击「搜索」", "info")
            self.status_label.setText("")

    def _start_search(self) -> None:
        keyword = self.keyword_edit.text().strip()
        if not keyword:
            self.notice.set_state("请先输入作品名", "warning")
            return
        sources = self.selected_sources()
        if not sources:
            self.notice.set_state("至少选择一个来源", "warning")
            return
        self._keyword = keyword
        self._generation += 1
        generation = self._generation
        self._last_search_sources = list(sources)
        self.search_button.setEnabled(False)
        self.notice.set_state(
            f"正在搜索「{keyword}」：{len(sources)} 个来源" + ("…" if len(sources) > 1 else "…"),
            "info",
        )
        self.notice.set_busy(True)
        self._clear_results()
        self.status_label.setText("")
        request_refresh = getattr(self.runtime, "request_network_refresh", None)
        if callable(request_refresh):
            # 真正发起检索前刷新一次；探测完成并应用新代理后再派发搜索 worker
            request_refresh(lambda: self._launch_search(generation, keyword, sources))
        else:
            self._launch_search(generation, keyword, sources)

    def _launch_search(self, generation: int, keyword: str, sources: list[str]) -> None:
        if generation != self._generation:
            return
        self._spawn(
            self.runtime.search,
            args=(keyword, sources, 12),
            on_success=lambda report: self._on_report(generation, report),
            on_error=lambda message: self._on_error(generation, message),
        )

    def _spawn(
        self,
        fn,
        *,
        on_success=None,
        on_error=None,
        on_finished=None,
        args=(),
    ):
        """启动后台 worker 并保留引用直到 finished（避免 QRunnable/信号被 GC 丢回调）。"""
        holder: dict[str, Any] = {}

        def cleanup() -> None:
            worker = holder.get("worker")
            if worker is not None:
                self._workers.discard(worker)
            if on_finished is not None:
                on_finished()

        worker = run_async(
            fn,
            on_success=on_success,
            on_error=on_error,
            on_finished=cleanup,
            args=tuple(args or ()),
        )
        holder["worker"] = worker
        if worker is not None:
            self._workers.add(worker)
        return worker

    def _on_report(self, generation: int, report: SearchReport) -> None:
        if generation != self._generation:
            return
        self.search_button.setEnabled(True)
        self.notice.set_busy(False)
        self._report = report
        hits = report.hits
        error_count = len(report.errors)
        if hits:
            tone = "warning" if error_count else "info"
            text = f"「{report.keyword}」共 {len(hits)} 条结果"
            if error_count:
                text += f"，{error_count} 个来源失败：" + "；".join(
                    f"{source_label(src)} {msg}" for src, msg in report.errors.items()
                )
            self.notice.set_state(text, tone)
        else:
            tone = "warning" if error_count else "info"
            text = f"「{report.keyword}」没有找到结果"
            if error_count:
                text += "；失败来源：" + "；".join(
                    f"{source_label(src)} {msg}" for src, msg in report.errors.items()
                )
            self.notice.set_state(text, tone)
        self.status_label.setText(
            f"搜索完成 · {len(hits)} 条 · {len(self.selected_sources())} 个来源"
        )
        self._render_results(report)
        self._maybe_retry_search_after_network_error(generation, report)

    def _maybe_retry_search_after_network_error(self, generation: int, report: SearchReport) -> None:
        """自动模式下连接类失败：后台重检一次；仅当代理/并发确有变化时自动重试一次。"""
        if generation != self._generation or self._network_retry_generation == generation:
            return
        if getattr(self.runtime, "network_mode", "auto") != "auto":
            return
        if not getattr(self.runtime, "_start_timers", False):
            return
        if not any(_looks_like_network_failure(msg) for msg in (report.errors or {}).values()):
            return
        request_refresh = getattr(self.runtime, "request_network_refresh", None)
        if not callable(request_refresh):
            return
        self._network_retry_generation = generation
        max_concurrent = getattr(self.runtime, "max_concurrent", None)
        before = (
            str(getattr(self.runtime, "proxy", "") or ""),
            max_concurrent() if callable(max_concurrent) else None,
        )

        def retry_if_changed() -> None:
            if generation != self._generation:
                return
            after = (
                str(getattr(self.runtime, "proxy", "") or ""),
                max_concurrent() if callable(max_concurrent) else None,
            )
            if after == before:
                return
            self.search_button.setEnabled(False)
            self.notice.set_state(f"检测到网络配置变化，正在重试搜索「{self._keyword}」…", "info")
            self.notice.set_busy(True)
            self._clear_results()
            self.status_label.setText("")
            self._launch_search(generation, self._keyword, list(self._last_search_sources))

        request_refresh(retry_if_changed)

    def _on_error(self, generation: int, message: str) -> None:
        if generation != self._generation:
            return
        self.search_button.setEnabled(True)
        self.notice.set_busy(False)
        self.notice.set_state(f"搜索失败：{message}", "danger")

    # ------------------------------------------------------------------ 源页/导航

    def _clear_results(self) -> None:
        self._page_sources = []
        self._work_views.clear()
        self._hit_views.clear()
        self._enriched.clear()
        self._enriching.clear()
        self._inspect_cache.clear()
        self._cover_labels.clear()
        while self.source_stack.count():
            widget = self.source_stack.widget(0)
            self.source_stack.removeWidget(widget)
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._update_source_nav()

    def _render_results(self, report: SearchReport) -> None:
        self._clear_results()
        if not report.hits and not report.errors:
            page = _PagedScrollArea()
            inner = QWidget()
            layout = QVBoxLayout(inner)
            layout.setContentsMargins(24, 36, 24, 24)
            layout.setSpacing(12)
            glyph = make_label("没有找到结果", "SectionTitle")
            glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(glyph)
            empty = make_label("换个关键词，或确认已勾选来源。", "Hint", wrap=True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(empty)
            layout.addStretch(1)
            page.setWidget(inner)
            self.source_stack.addWidget(page)
            self._page_sources = [""]
            self.source_stack.setCurrentIndex(0)
            self._update_source_nav()
            return
        by_source: dict[str, list[SearchHit]] = {}
        for hit in report.hits:
            by_source.setdefault(hit.source, []).append(hit)
        ordered_sources = list(self.selected_sources())
        for source in report.errors:
            if source not in ordered_sources:
                ordered_sources.append(source)
        for source in by_source:
            if source not in ordered_sources:
                ordered_sources.append(source)
        first_index = 0
        for source in ordered_sources:
            hits = by_source.get(source, [])
            error = report.errors.get(source)
            page = self._build_source_page(source, hits, error, report.keyword)
            self.source_stack.addWidget(page)
            self._page_sources.append(source)
        for idx, source in enumerate(self._page_sources):
            if by_source.get(source) or report.errors.get(source):
                first_index = idx
                break
        self.source_stack.setCurrentIndex(first_index)
        self._update_source_nav()
        self._activate_current_source()

    def _build_source_page(
        self, source: str, hits: list[SearchHit], error: str | None, keyword: str
    ) -> _PagedScrollArea:
        page = _PagedScrollArea()
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(8)
        header = make_label(f"{source_label(source).upper()}  ·  {len(hits)}", "Eyebrow")
        head.addWidget(header)
        head.addStretch(1)
        if error:
            error_label = make_label(error, "DangerText", wrap=True)
            head.addWidget(error_label)
        layout.addLayout(head)
        if not hits and not error:
            layout.addWidget(make_label("该来源没有结果。", "Hint"))
        if not hits and error:
            layout.addWidget(make_label("该来源搜索失败，可稍后重试或取消勾选该来源。", "Hint", wrap=True))
        if source == "bilibili":
            for hit in hits:
                card = self._make_hit_card(hit, keyword)
                layout.addWidget(card)
        elif source in BOOK_SOURCE_NAMES:
            for hit in hits:
                layout.addWidget(self._make_book_row(hit, keyword))
        elif hits:
            work_card, work_view = self._make_work_card(source, hits, keyword)
            self._work_views[source] = work_view
            layout.addWidget(work_card)
        layout.addStretch(1)
        page.setWidget(inner)
        return page

    def _make_book_row(self, hit: SearchHit, keyword: str) -> QFrame:
        """公开电子书来源的书目卡：封面/作者/格式/简介 + 下载这一条。"""
        extra = hit.extra if isinstance(hit.extra, dict) else {}
        card = QFrame()
        card.setObjectName("Card")
        outer = QVBoxLayout(card)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)
        body = QHBoxLayout()
        body.setSpacing(12)
        cover_label = self._placeholder_cover(source_label(hit.source), 84, 118)
        cover_url = str(extra.get("cover_url") or "").strip()
        if cover_url:
            cover_label.setPixmap(QPixmap())
            cover_label.setText("封面加载中…")
            self._load_cover(cover_url, cover_label, self._generation, 84, 118)
        body.addWidget(cover_label, 0, Qt.AlignmentFlag.AlignTop)
        info = QVBoxLayout()
        info.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(StatusBadge("电子书", "info"))
        title = make_label(hit.title or hit.url, "CardTitle", wrap=True)
        title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(title, 1)
        info.addLayout(top)
        meta_parts: list[str] = []
        if hit.author:
            meta_parts.append(hit.author)
        if hit.quality:
            meta_parts.append(hit.quality)
        if hit.size_bytes is not None:
            meta_parts.append(fmt_size(hit.size_bytes))
        language = str(extra.get("language") or "").strip()
        if language:
            meta_parts.append("中文" if language == "zh" else language)
        if meta_parts:
            meta_label = make_label(" · ".join(meta_parts), "CardMeta", wrap=True)
            meta_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            info.addWidget(meta_label)
        description = str(extra.get("description") or "").strip() or _BOOK_SOURCE_HINTS.get(hit.source, "公开电子书（EPUB）")
        summary = make_label(description, "Hint", wrap=True)
        summary.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        info.addWidget(summary)
        source_url = str(extra.get("source_url") or hit.url)
        url_label = ElidedLabel(source_url, mode=Qt.TextElideMode.ElideMiddle)
        url_label.setObjectName("MonoMuted")
        url_label.setToolTip(source_url)
        info.addWidget(url_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        download = QPushButton("下载这一条")
        download.setObjectName("Primary")
        download.setIcon(make_icon("download", self._primary_icon_color(), 14))
        download.clicked.connect(lambda _checked=False, h=hit: self._request_download(h, keyword))
        actions.addWidget(download)
        copy = QPushButton("复制下载地址")
        copy.setObjectName("Ghost")
        copy.setIcon(make_icon("copy", self._accent_color(), 14))
        copy.clicked.connect(lambda _checked=False, u=hit.url: self._copy(u))
        actions.addWidget(copy)
        info.addLayout(actions)
        body.addLayout(info, 1)
        outer.addLayout(body)
        self._hit_views[id(hit)] = {"hit": hit, "kind": "book", "cover_label": cover_label}
        return card

    def _update_source_nav(self) -> None:
        count = len(self._page_sources)
        current = self.source_stack.currentIndex() if count else -1
        source = self._page_sources[current] if 0 <= current < count else ""
        if count and source:
            self.source_position_label.setText(
                f"来源 {current + 1} / {count} · {source_label(source)}"
            )
        elif count:
            self.source_position_label.setText(f"来源 1 / {count} · 无结果")
        else:
            self.source_position_label.setText("来源 0 / 0")
        self.source_dots_label.setText(
            " ".join("●" if i == current else "○" for i in range(count))
        )
        has_prev = current > 0
        has_next = 0 <= current < count - 1
        self.prev_source_button.setEnabled(has_prev)
        self.next_source_button.setEnabled(has_next)

    def switch_source(self, delta: int) -> None:
        count = len(self._page_sources)
        if not count:
            return
        current = self.source_stack.currentIndex()
        target = max(0, min(count - 1, current + int(delta)))
        if target == current:
            return
        self.source_stack.setCurrentIndex(target)
        self._update_source_nav()
        self._activate_current_source()

    def _activate_current_source(self) -> None:
        idx = self.source_stack.currentIndex()
        if not (0 <= idx < len(self._page_sources)):
            return
        source = self._page_sources[idx]
        generation = self._generation
        if source and source != "bilibili" and source in self._work_views:
            self._ensure_work_meta(source, generation)
            return
        for hit in (self._report.hits if self._report else []):
            if hit.source != source:
                continue
            vid = id(hit)
            view = self._hit_views.get(vid)
            if view is None:
                continue
            if view.get("kind") == "bilibili" and vid not in self._enriched and vid not in self._enriching:
                self._ensure_enriched(hit, view, generation)

    # ------------------------------------------------------------------ 非 B站：作品卡 + 字幕组分组

    def _ensure_work_meta(self, source: str, generation: int) -> None:
        view = self._work_views.get(source)
        if view is None or view.get("loaded") or view.get("loading"):
            return
        status = view.get("status_label")
        retry = view.get("retry_button")
        if not hasattr(self.runtime, "fetch_work_metadata"):
            view["loaded"] = True
            if status is not None:
                status.setText("当前运行时未提供作品元数据接口")
            if retry is not None:
                retry.show()
            return
        view["loading"] = True
        token = object()
        view["token"] = token
        if status is not None:
            status.setText("正在加载作品封面与简介…")
            status.show()
        if retry is not None:
            retry.hide()
        keyword = str(view.get("keyword") or self._keyword or "")
        sample_hit = view.get("sample_hit")

        def on_ok(result: Any) -> None:
            if generation != self._generation:
                return
            if self._work_views.get(source) is not view or view.get("token") is not token:
                return
            view["loading"] = False
            view["loaded"] = True
            if not isinstance(result, dict):
                result = {"works": [], "error": "元数据返回格式异常", "note": ""}
            self._apply_work_meta(source, result, generation)

        def on_err(message: str) -> None:
            if generation != self._generation:
                return
            if self._work_views.get(source) is not view or view.get("token") is not token:
                return
            view["loading"] = False
            view["loaded"] = True
            self._apply_work_meta(
                source, {"works": [], "error": str(message or "元数据加载失败"), "note": ""}, generation
            )

        self._spawn(
            self.runtime.fetch_work_metadata,
            args=(keyword, source, sample_hit),
            on_success=on_ok,
            on_error=on_err,
        )

    def _retry_work_meta(self, source: str) -> None:
        view = self._work_views.get(source)
        if view is None:
            return
        view["loaded"] = False
        view["loading"] = False
        view["token"] = None
        self._ensure_work_meta(source, self._generation)

    def _apply_work_meta(self, source: str, result: dict[str, Any], generation: int) -> None:
        view = self._work_views.get(source)
        if view is None:
            return
        keyword = str(view.get("keyword") or self._keyword or "").strip()
        works = result.get("works") if isinstance(result.get("works"), list) else []
        error = str(result.get("error") or "").strip()
        note = str(result.get("note") or "").strip()
        title_label: QLabel = view["title_label"]
        original_label: QLabel = view["original_label"]
        meta_label: QLabel = view["meta_label"]
        summary_label: QLabel = view["summary_label"]
        status_label: QLabel = view["status_label"]
        retry_button: QPushButton = view["retry_button"]
        cover_label: QLabel = view["cover_label"]

        work = works[0] if works and isinstance(works[0], dict) else None
        if work is not None:
            title = str(work.get("title") or keyword or "作品").strip() or keyword or "作品"
            title_label.setText(title)
            original = str(work.get("original_title") or "").strip()
            if original and original != title:
                original_label.setText(f"原名：{original}")
                original_label.show()
            else:
                original_label.setText("")
                original_label.hide()
            parts: list[str] = []
            eps = work.get("episodes")
            if eps not in (None, "", 0):
                parts.append(f"全 {eps} 话")
            air_date = str(work.get("air_date") or "").strip()
            if air_date:
                parts.append(air_date)
            score = work.get("score")
            if score not in (None, ""):
                try:
                    parts.append(f"评分 {float(score):.1f}")
                except (TypeError, ValueError):
                    parts.append(f"评分 {score}")
            if parts:
                meta_label.setText(" · ".join(parts))
                meta_label.show()
            else:
                meta_label.setText("")
                meta_label.hide()
            summary_text = str(work.get("summary") or "").strip()
            summary_label.setText(summary_text or "暂无简介")
            summary_label.show()
            cover_url = str(work.get("cover_url") or "").strip()
            if cover_url:
                cover_label.setText("封面加载中…")
                cover_label.setPixmap(QPixmap())
                self._load_cover(cover_url, cover_label, generation, 150, 210)
            else:
                cover_label.setPixmap(QPixmap())
                cover_label.setText("暂无封面")
            if note:
                status_label.setText(note)
                status_label.show()
                retry_button.show()
            elif error:
                status_label.setText(error)
                status_label.show()
                retry_button.show()
            else:
                status_label.setText("")
                status_label.hide()
                retry_button.hide()
            return

        title_label.setText(keyword or "作品")
        original_label.setText("")
        original_label.hide()
        meta_label.setText("")
        meta_label.hide()
        summary_label.setText("暂无简介")
        summary_label.show()
        cover_label.setPixmap(QPixmap())
        cover_label.setText("暂无封面")
        status_label.setText(error or "未找到匹配的 Bangumi 作品；可重试或查看下方来源发布信息")
        status_label.show()
        retry_button.show()

    def _group_releases(self, hits: list[SearchHit]) -> dict[str, list[SearchHit]]:
        groups: dict[str, list[SearchHit]] = {}
        for hit in hits:
            groups.setdefault(self._release_team(hit), []).append(hit)
        return groups

    def _release_team(self, hit: SearchHit) -> str:
        author = str(hit.author or "").strip()
        if author:
            return author
        match = re.match(r"^\s*[\[【]([^\]】]{1,48})[\]】]", str(hit.title or ""))
        if match:
            team = match.group(1).strip()
            if team:
                return team
        return "其他发布"

    def _make_work_card(self, source: str, hits: list[SearchHit], keyword: str) -> tuple[QFrame, dict[str, Any]]:
        card = QFrame()
        card.setObjectName("TaskCard")
        outer = QVBoxLayout(card)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)
        body = QHBoxLayout()
        body.setSpacing(14)
        cover_label = self._placeholder_cover("封面加载中…", 150, 210)
        body.addWidget(cover_label, 0, Qt.AlignmentFlag.AlignTop)
        info = QVBoxLayout()
        info.setSpacing(5)
        info.addWidget(make_label(f"{source_label(source)} · 作品", "Eyebrow"))
        title_label = make_label(keyword or "作品", "EmptyTitle", wrap=True)
        title_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(title_label)
        original_label = make_label("", "CardMeta", wrap=True)
        original_label.hide()
        info.addWidget(original_label)
        meta_label = make_label("", "CardMeta", wrap=True)
        meta_label.hide()
        info.addWidget(meta_label)
        summary_label = make_label("正在加载作品简介…", "Hint", wrap=True)
        summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(summary_label)
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        status_label = make_label("正在加载作品封面与简介…", "Hint", wrap=True)
        retry_button = QPushButton("重试获取封面与简介")
        retry_button.setObjectName("Ghost")
        retry_button.clicked.connect(lambda _checked=False, s=source: self._retry_work_meta(s))
        retry_button.hide()
        status_row.addWidget(status_label, 1)
        status_row.addWidget(retry_button, 0)
        info.addLayout(status_row)
        # wordWrap QLabel 在 QHBoxLayout 里默认 Preferred 会把长简介挤成窄列；显式 Expanding
        for lbl in (title_label, original_label, meta_label, summary_label, status_label):
            lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        body.addLayout(info, 1)
        outer.addLayout(body)

        bangumi_hits = [hit for hit in hits if hit.kind == "bangumi"]
        for hit in bangumi_hits:
            outer.addWidget(self._make_subscription_row(hit, keyword))

        release_hits = [hit for hit in hits if hit.kind != "bangumi"]
        if release_hits:
            section_row = QHBoxLayout()
            section_row.setSpacing(8)
            section_row.addWidget(make_label("字幕组 / 发布组", "FieldLabel"))
            section_row.addWidget(make_label(f"{len(release_hits)} 条发布", "Hint"))
            section_row.addStretch(1)
            outer.addLayout(section_row)
            for team, items in self._group_releases(release_hits).items():
                outer.addWidget(self._make_team_group(team, items, keyword))

        sample_hit = next(
            (
                hit
                for hit in hits
                if isinstance(hit.extra, dict)
                and (hit.extra.get("cover_url") or (hit.extra.get("suggested_meta") or {}).get("description"))
            ),
            hits[0],
        )
        view: dict[str, Any] = {
            "source": source,
            "keyword": keyword,
            "hits": hits,
            "sample_hit": sample_hit,
            "cover_label": cover_label,
            "title_label": title_label,
            "original_label": original_label,
            "meta_label": meta_label,
            "summary_label": summary_label,
            "status_label": status_label,
            "retry_button": retry_button,
            "loaded": False,
            "loading": False,
            "token": None,
        }
        return card, view

    def _make_subscription_row(self, hit: SearchHit, keyword: str) -> QFrame:
        row = QFrame()
        row.setObjectName("Card")
        layout = QVBoxLayout(row)
        layout.setContentsMargins(12, 9, 12, 10)
        layout.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(StatusBadge("番剧", "info"))
        sub_title = make_label(hit.title or hit.url, "CardTitle", wrap=True)
        sub_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(sub_title, 1)
        layout.addLayout(top)
        extra = hit.extra if isinstance(hit.extra, dict) else {}
        bangumi_id = str(extra.get("bangumi_id") or "")
        meta = f"bangumiId {bangumi_id} · Mikan 番剧条目" if bangumi_id else "Mikan 番剧条目"
        sub_meta = make_label(meta, "CardMeta", wrap=True)
        sub_meta.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(sub_meta)
        url = hit.subscription_url or hit.url
        url_label = ElidedLabel(url, mode=Qt.TextElideMode.ElideMiddle)
        url_label.setObjectName("MonoMuted")
        url_label.setToolTip(url)
        layout.addWidget(url_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        use = QPushButton("用 RSS 建订阅")
        use.setObjectName("Primary")
        use.clicked.connect(lambda _checked=False, h=hit: self._request_subscribe(h, keyword))
        actions.addWidget(use)
        copy = QPushButton("复制 RSS 地址")
        copy.setObjectName("Ghost")
        copy.setIcon(make_icon("copy", self._accent_color(), 14))
        copy.clicked.connect(lambda _checked=False, h=hit: self._copy(h.subscription_url or h.url))
        actions.addWidget(copy)
        layout.addLayout(actions)
        return row

    def _make_team_group(self, team: str, items: list[SearchHit], keyword: str) -> QFrame:
        group = QFrame()
        group.setObjectName("Card")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        team_label = make_label(team, "CardTitle", wrap=True)
        team_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        head.addWidget(team_label, 1)
        head.addWidget(make_label(f"{len(items)} 个链接", "Hint"))
        links = QWidget()
        links_layout = QVBoxLayout(links)
        links_layout.setContentsMargins(0, 4, 0, 0)
        links_layout.setSpacing(10)
        for hit in items:
            links_layout.addWidget(self._make_release_row(hit, keyword))
        toggle: QPushButton | None = None
        if len(items) > 1:
            toggle = QPushButton(f"展开 {len(items)} 个链接")
            toggle.setObjectName("Ghost")
            toggle.clicked.connect(
                lambda _checked=False, w=links, b=toggle, n=len(items): self._toggle_team_group(w, b, n)
            )
            head.addWidget(toggle)
            links.hide()
        layout.addLayout(head)
        layout.addWidget(links)
        return group

    def _toggle_team_group(self, links: QWidget, button: QPushButton, count: int) -> None:
        expand = links.isHidden()
        links.setVisible(expand)
        button.setText("收起" if expand else f"展开 {count} 个链接")

    def _make_release_row(self, hit: SearchHit, keyword: str) -> QWidget:
        row = QWidget()
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        title = make_label(hit.title or hit.url, "CardTitle", wrap=True)
        title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(title)
        meta_parts: list[str] = []
        if hit.size_bytes is not None:
            meta_parts.append(fmt_size(hit.size_bytes))
        if hit.season is not None:
            meta_parts.append(f"第 {hit.season} 季")
        if hit.episode is not None:
            meta_parts.append(f"第 {hit.episode:g} 话")
        if hit.author:
            meta_parts.append(hit.author)
        if hit.seeders is not None:
            meta_parts.append(f"做种 {hit.seeders}")
        if hit.published_at_ms:
            meta_parts.append(fmt_time(hit.published_at_ms))
        if hit.quality:
            meta_parts.append(hit.quality)
        if meta_parts:
            meta_label = make_label(" · ".join(meta_parts), "CardMeta", wrap=True)
            meta_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            layout.addWidget(meta_label)
        url_label = ElidedLabel(hit.url, mode=Qt.TextElideMode.ElideMiddle)
        url_label.setObjectName("MonoMuted")
        url_label.setToolTip(hit.url)
        layout.addWidget(url_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        download = QPushButton("下载这一条")
        download.setObjectName("Primary")
        download.setIcon(make_icon("download", self._primary_icon_color(), 14))
        download.clicked.connect(lambda _checked=False, h=hit: self._request_download(h, keyword))
        actions.addWidget(download)
        if hit.subscription_url:
            use = QPushButton("按此建订阅")
            use.setObjectName("Secondary")
            use.clicked.connect(lambda _checked=False, h=hit: self._request_subscribe(h, keyword))
            actions.addWidget(use)
        copy = QPushButton("复制链接")
        copy.setObjectName("Ghost")
        copy.setIcon(make_icon("copy", self._accent_color(), 14))
        copy.clicked.connect(lambda _checked=False, h=hit: self._copy(h.url))
        actions.addWidget(copy)
        inspect_button = QPushButton("查看种子内容")
        inspect_button.setObjectName("Ghost")
        actions.addWidget(inspect_button)
        layout.addLayout(actions)
        inspect_widget = QWidget()
        inspect_layout = QVBoxLayout(inspect_widget)
        inspect_layout.setContentsMargins(0, 2, 0, 0)
        inspect_layout.setSpacing(6)
        layout.addWidget(inspect_widget)
        self._hit_views[id(hit)] = {
            "hit": hit,
            "kind": "other",
            "inspect_layout": inspect_layout,
            "inspect_button": inspect_button,
            "inspect_open": False,
        }
        inspect_button.clicked.connect(
            lambda _checked=False, h=hit: self._toggle_inspect(
                h, self._hit_views.get(id(h), {}), self._generation
            )
        )
        return row

    # ------------------------------------------------------------------ 异步补全/封面/种子内容

    def _load_cover(
        self, url: str, label: QLabel, generation: int, target_w: int = 220, target_h: int = 124
    ) -> None:
        clean = str(url or "").strip()
        if not clean:
            return
        cache_key = f"{clean}|{int(target_w)}x{int(target_h)}"
        cached = self._cover_cache.get(cache_key)
        if cached is not None and not cached.isNull():
            label.setPixmap(cached)
            return
        labels = self._cover_labels.setdefault(cache_key, [])
        if label not in labels:
            labels.append(label)

        def on_data(data: Any) -> None:
            if generation != self._generation:
                return
            try:
                pixmap = QPixmap()
                if not pixmap.loadFromData(bytes(data or b"")):
                    return
                scaled = pixmap.scaled(
                    int(target_w), int(target_h), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self._cover_cache[cache_key] = scaled
                for target in list(self._cover_labels.get(cache_key, [])):
                    try:
                        target.setPixmap(scaled)
                    except RuntimeError:
                        pass
            except Exception:
                pass

        def on_error(_message: str) -> None:
            return

        if not hasattr(self.runtime, "fetch_image_bytes"):
            return
        self._spawn(self.runtime.fetch_image_bytes, args=(clean,), on_success=on_data, on_error=on_error)

    def _ensure_enriched(self, hit: SearchHit, view: dict[str, Any], generation: int) -> None:
        vid = id(hit)
        if vid in self._enriched or vid in self._enriching:
            return
        self._enriching.add(vid)
        detail_label = view.get("detail_status")
        if detail_label is not None:
            try:
                detail_label.setText("正在加载完整简介与选集…")
            except RuntimeError:
                pass
        if not hasattr(self.runtime, "enrich_search_hit"):
            self._enriching.discard(vid)
            return

        def on_ok(result: Any) -> None:
            if generation != self._generation:
                return
            self._enriching.discard(vid)
            if not isinstance(result, dict):
                return
            self._enriched[vid] = result
            self._render_bili_detail(hit, view, result, generation)

        def on_err(message: str) -> None:
            if generation != self._generation:
                return
            self._enriching.discard(vid)
            try:
                if detail_label is not None:
                    detail_label.setText(f"选集/详情加载失败：{message}")
            except RuntimeError:
                pass

        self._spawn(self.runtime.enrich_search_hit, args=(hit,), on_success=on_ok, on_error=on_err)

    def _render_bili_detail(
        self, hit: SearchHit, view: dict[str, Any], result: dict[str, Any], generation: int
    ) -> None:
        container_layout: QVBoxLayout = view["detail_layout"]
        status_label: QLabel | None = view.get("detail_status")
        if status_label is not None:
            try:
                status_label.deleteLater()
            except RuntimeError:
                pass
        while container_layout.count():
            item = container_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())
        kind = str(result.get("kind") or "")
        if kind == "bilibili_video":
            detail = result.get("detail") if isinstance(result.get("detail"), dict) else {}
            pages = detail.get("pages") if isinstance(detail.get("pages"), list) else []
            info = (hit.extra or {}).get("video_info") if isinstance(hit.extra, dict) else {}
            info = info if isinstance(info, dict) else {}
            bvid = str(detail.get("bvid") or info.get("bvid") or "")
            base_title = str(detail.get("title") or hit.title or bvid)
            title_label = view.get("title_label")
            if title_label is not None and base_title:
                try:
                    title_label.setText(base_title)
                    title_label.setToolTip(base_title)
                except RuntimeError:
                    pass
            # 补全缺失封面/简介
            cover_url = str(detail.get("cover_url") or "")
            if cover_url and view.get("cover_label") is not None and not view.get("cover_loaded"):
                view["cover_label"].setText("封面加载中…")
                self._load_cover(cover_url, view["cover_label"], generation)
                view["cover_loaded"] = True
            desc = str(detail.get("description") or "").strip()
            if desc and view.get("desc_label") is not None:
                view["desc_label"].setText(desc if len(desc) <= 600 else desc[:600].rstrip() + "…")
                view["desc_label"].show()
            if not pages:
                return
            header = make_label(f"分P内容（{len(pages)} P）· 可单独下载", "FieldLabel", wrap=True)
            container_layout.addWidget(header)
            for page in pages:
                if not isinstance(page, dict):
                    continue
                page_no = str(page.get("page") or "")
                part = str(page.get("part") or "").strip()
                dur = fmt_duration(page.get("duration"))
                label = f"P{page_no}" + (f" · {part}" if part else "") + (f" · {dur}" if dur else "")
                row_widget = QWidget()
                row = QHBoxLayout(row_widget)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(8)
                row.addWidget(make_label(label, "CardMeta", wrap=True), 1)
                btn = QPushButton("下载本P")
                btn.setObjectName("Ghost")
                btn.setProperty("episode_id", page_no)
                btn.setProperty("bvid", bvid)
                btn.clicked.connect(
                    lambda _checked=False, p=page, h=hit, b=bvid, pg=page_no, t=base_title: self._request_episode_video(
                        h, b, pg, p, t
                    )
                )
                row.addWidget(btn)
                container_layout.addWidget(row_widget)
        elif kind == "bilibili_bangumi":
            episodes = result.get("episodes") if isinstance(result.get("episodes"), list) else []
            if not episodes:
                container_layout.addWidget(make_label("未解析到可下载剧集。", "Hint"))
                return
            season = result.get("season") if isinstance(result.get("season"), dict) else {}
            season_title = str(season.get("season_title") or hit.title or "").strip()
            title_label = view.get("title_label")
            if title_label is not None and season_title:
                try:
                    title_label.setText(season_title)
                    title_label.setToolTip(season_title)
                except RuntimeError:
                    pass
            cover_url = str(season.get("cover_url") or "").strip()
            if cover_url and view.get("cover_label") is not None and not view.get("cover_loaded"):
                view["cover_label"].setText("封面加载中…")
                self._load_cover(cover_url, view["cover_label"], generation)
                view["cover_loaded"] = True
            desc = str(season.get("description") or "").strip()
            if desc and view.get("desc_label") is not None:
                view["desc_label"].setText(desc if len(desc) <= 600 else desc[:600].rstrip() + "…")
                view["desc_label"].show()
            container_layout.addWidget(make_label(f"选集内容（{len(episodes)} 集）· 可单独下载", "FieldLabel", wrap=True))
            for ep in episodes:
                if not isinstance(ep, dict):
                    continue
                ep_id = str(ep.get("episode_id") or "")
                ep_title = str(ep.get("title") or f"第{ep_id}集").strip()
                duration = fmt_duration(ep.get("duration"))
                badge = str(ep.get("badge") or "").strip()
                text = ep_title + (f" · {duration}" if duration else "") + (f" · {badge}" if badge else "")
                row_widget = QWidget()
                row = QHBoxLayout(row_widget)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(8)
                row.addWidget(make_label(text, "CardMeta", wrap=True), 1)
                btn = QPushButton("下载本集")
                btn.setObjectName("Ghost")
                btn.setProperty("episode_id", ep_id)
                btn.clicked.connect(
                    lambda _checked=False, e=ep, h=hit, st=season_title: self._request_episode_bangumi(h, e, st)
                )
                row.addWidget(btn)
                container_layout.addWidget(row_widget)

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _toggle_inspect(self, hit: SearchHit, view: dict[str, Any], generation: int) -> None:
        vid = id(hit)
        layout: QVBoxLayout = view["inspect_layout"]
        button: QPushButton = view["inspect_button"]
        if view.get("inspect_open"):
            view["inspect_open"] = False
            self._clear_layout(layout)
            button.setText("查看种子内容")
            return
        view["inspect_open"] = True
        cached = self._inspect_cache.get(vid)
        if isinstance(cached, dict):
            self._render_inspect_result(hit, view, cached)
            return
        button.setText("加载中…")
        button.setEnabled(False)
        if not hasattr(self.runtime, "inspect_search_hit"):
            button.setText("查看种子内容")
            button.setEnabled(True)
            return

        def on_ok(result: Any) -> None:
            if generation != self._generation:
                return
            try:
                button.setEnabled(True)
                if not isinstance(result, dict):
                    result = {"kind": "error", "files": [], "message": "返回内容异常"}
                self._inspect_cache[vid] = result
                self._render_inspect_result(hit, view, result)
            except RuntimeError:
                pass

        def on_err(message: str) -> None:
            if generation != self._generation:
                return
            try:
                button.setEnabled(True)
                self._inspect_cache[vid] = {"kind": "error", "files": [], "message": message}
                self._render_inspect_result(hit, view, {"kind": "error", "files": [], "message": message})
            except RuntimeError:
                pass

        self._spawn(self.runtime.inspect_search_hit, args=(hit,), on_success=on_ok, on_error=on_err)

    def _render_inspect_result(self, hit: SearchHit, view: dict[str, Any], result: dict[str, Any]) -> None:
        layout: QVBoxLayout = view["inspect_layout"]
        button: QPushButton = view["inspect_button"]
        self._clear_layout(layout)
        button.setText("收起种子内容")
        button.setEnabled(True)
        kind = str(result.get("kind") or "")
        if kind == "torrent":
            name = str(result.get("name") or "").strip()
            files = result.get("files") if isinstance(result.get("files"), list) else []
            total = int(result.get("total_size") or 0)
            summary = f"种子内容：{name or '未命名'} · {len(files)} 个文件 · {fmt_size(total)}" if total else f"种子内容：{name or '未命名'} · {len(files)} 个文件"
            layout.addWidget(make_label(summary, "FieldLabel", wrap=True))
            if not files:
                layout.addWidget(make_label("没有文件信息。", "Hint"))
            else:
                scroll = QScrollArea()
                scroll.setObjectName("InspectFiles")
                scroll.setWidgetResizable(True)
                scroll.setFrameShape(QFrame.Shape.NoFrame)
                scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
                scroll.setStyleSheet(
                    "QScrollArea#InspectFiles { background: transparent; border: none; }"
                    " QScrollArea#InspectFiles > QWidget > QWidget { background: transparent; }"
                )
                inner = QWidget()
                inner.setObjectName("InspectFilesInner")
                files_layout = QVBoxLayout(inner)
                files_layout.setContentsMargins(2, 2, 8, 2)
                files_layout.setSpacing(5)
                for row in files:
                    if not isinstance(row, dict):
                        continue
                    file_row = QWidget()
                    file_layout = QHBoxLayout(file_row)
                    file_layout.setContentsMargins(0, 0, 0, 0)
                    file_layout.setSpacing(12)
                    path_label = make_label(f"• {row.get('path') or '?'}", "CardMeta", wrap=True)
                    path_label.setToolTip(str(row.get("path") or ""))
                    path_label.setSizePolicy(
                        QSizePolicy.Policy.Expanding,
                        QSizePolicy.Policy.Preferred,
                    )
                    size_label = make_label(fmt_size(int(row.get("size") or 0)), "MonoMuted")
                    size_label.setAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop
                    )
                    file_layout.addWidget(path_label, 1)
                    file_layout.addWidget(size_label, 0, Qt.AlignmentFlag.AlignTop)
                    files_layout.addWidget(file_row)
                files_layout.addStretch(1)
                scroll.setWidget(inner)
                scroll.setFixedHeight(max(64, min(230, 28 + len(files) * 24)))
                layout.addWidget(scroll)
        else:
            message = str(result.get("message") or "没有可显示的种子内容")
            layout.addWidget(make_label(message, "Hint", wrap=True))
            desc = str(result.get("description") or "").strip()
            if desc:
                layout.addWidget(make_label(desc, "CardMeta", wrap=True))

    # ------------------------------------------------------------------ 卡片

    def _placeholder_cover(self, text: str, width: int = 220, height: int = 124) -> QLabel:
        label = make_label(text, "CardMeta", wrap=True)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setFixedSize(int(width), int(height))
        try:
            t = tokens(self.runtime.theme)
            label.setStyleSheet(
                f"background-color: {t.get('panel_soft', '#2C3645')}; color: {t.get('muted', '#8A9AB0')};"
                f" border: 1px solid {t.get('hair', '#364253')}; border-radius: 8px;"
            )
        except Exception:
            pass
        return label

    def _make_hit_card(self, hit: SearchHit, keyword: str) -> QFrame:
        card = QFrame()
        card.setObjectName("TaskCard")
        outer = QVBoxLayout(card)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)
        body = QHBoxLayout()
        body.setSpacing(12)
        extra = hit.extra if isinstance(hit.extra, dict) else {}
        is_bilibili = extra.get("provider") == "bilibili" or hit.source == "bilibili"
        bili_type = str(extra.get("bili_type") or "")
        info = extra.get("video_info") if isinstance(extra.get("video_info"), dict) else {}

        # 左侧封面/来源占位
        cover_label: QLabel | None = None
        cover_loaded = False
        cover_url = str(info.get("cover_url") or extra.get("cover_url") or "").strip()
        if cover_url and is_bilibili:
            cover_label = self._placeholder_cover("封面加载中…")
            self._load_cover(cover_url, cover_label, self._generation)
            cover_loaded = True
        else:
            cover_label = self._placeholder_cover(source_label(hit.source))
        body.addWidget(cover_label, 0, Qt.AlignmentFlag.AlignTop)

        content = QVBoxLayout()
        content.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        if is_bilibili:
            badge = StatusBadge("B站番剧" if bili_type == "bangumi" else "B站视频", "info" if bili_type == "bangumi" else "")
        elif hit.kind == "bangumi":
            badge = StatusBadge("番剧", "info")
        else:
            badge = StatusBadge("发布", "")
        top.addWidget(badge)
        title = make_label(hit.title or hit.url, "CardTitle", wrap=True)
        top.addWidget(title, 1)
        content.addLayout(top)

        meta_parts: list[str] = []
        if is_bilibili:
            if bili_type == "bangumi":
                if info.get("index_show"):
                    meta_parts.append(str(info["index_show"]))
                if info.get("styles"):
                    meta_parts.append(str(info["styles"]))
                if info.get("areas"):
                    meta_parts.append(str(info["areas"]))
                score = info.get("score")
                if score not in (None, ""):
                    meta_parts.append(f"评分 {score}")
                if info.get("season_id") is not None:
                    meta_parts.append(f"ss{info['season_id']}")
            else:
                if info.get("author"):
                    meta_parts.append(str(info["author"]))
                duration_text = fmt_duration(info.get("duration_seconds"))
                if duration_text:
                    meta_parts.append(duration_text)
                stats = info.get("stats") if isinstance(info.get("stats"), dict) else {}
                views = fmt_count(stats.get("view"))
                if views:
                    meta_parts.append(f"播放 {views}")
                if info.get("bvid"):
                    meta_parts.append(str(info["bvid"]))
                if info.get("published_at_ms"):
                    meta_parts.append(fmt_time(info.get("published_at_ms")))
        elif hit.kind == "release":
            if hit.size_bytes is not None:
                meta_parts.append(fmt_size(hit.size_bytes))
            if hit.season is not None:
                meta_parts.append(f"第 {hit.season} 季")
            if hit.episode is not None:
                meta_parts.append(f"第 {hit.episode:g} 话")
            if hit.author:
                meta_parts.append(hit.author)
            if hit.seeders is not None:
                meta_parts.append(f"做种 {hit.seeders}")
            if hit.published_at_ms:
                meta_parts.append(fmt_time(hit.published_at_ms))
            if hit.quality:
                meta_parts.append(hit.quality)
        else:
            bangumi_id = str((hit.extra or {}).get("bangumi_id") or "")
            if bangumi_id:
                meta_parts.append(f"bangumiId {bangumi_id}")
            meta_parts.append("Mikan 番剧条目")
        if meta_parts:
            content.addWidget(make_label(" · ".join(meta_parts), "CardMeta", wrap=True))

        tags: list[str] = []
        if isinstance(info.get("tags"), list):
            tags = [str(t) for t in info["tags"] if str(t).strip()]
        elif isinstance(extra.get("suggested_tags"), list):
            tags = [str(t) for t in extra["suggested_tags"] if str(t).strip()]
        if tags:
            content.addWidget(make_label("标签：" + " / ".join(tags[:12]), "Hint", wrap=True))

        description = ""
        if is_bilibili:
            description = str(info.get("description") or "").strip()
        else:
            suggested_meta = extra.get("suggested_meta") if isinstance(extra.get("suggested_meta"), dict) else {}
            description = str(extra.get("description") or suggested_meta.get("description") or "").strip()
        desc_label: QLabel | None = None
        if description:
            snippet = description if len(description) <= 360 else description[:360].rstrip() + "…"
            desc_label = make_label(snippet, "Hint", wrap=True)
            content.addWidget(desc_label)
        elif is_bilibili:
            # 粘贴链接解析出的 B 站卡片初始没有简介；补全后由 _render_bili_detail 填入并显示
            desc_label = make_label("", "Hint", wrap=True)
            desc_label.hide()
            content.addWidget(desc_label)

        if is_bilibili:
            url_label = ElidedLabel(hit.url, mode=Qt.TextElideMode.ElideMiddle)
            url_label.setObjectName("MonoMuted")
            url_label.setToolTip(hit.url)
            content.addWidget(url_label)
        elif hit.kind == "bangumi":
            url_label = ElidedLabel(hit.subscription_url)
            url_label.setObjectName("MonoMuted")
            url_label.setToolTip(hit.subscription_url)
            content.addWidget(url_label)
        else:
            url_label = ElidedLabel(hit.url, mode=Qt.TextElideMode.ElideMiddle)
            url_label.setObjectName("MonoMuted")
            url_label.setToolTip(hit.url)
            content.addWidget(url_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        inspect_layout: QVBoxLayout | None = None
        inspect_button: QPushButton | None = None
        if is_bilibili:
            if bili_type == "bangumi":
                url_lower = str(hit.url or "").lower()
                if "/ep" in url_lower and "/ss" not in url_lower:
                    button_text = "下载本集"
                else:
                    count = extra.get("episode_count") or info.get("episode_count") or info.get("ep_size")
                    try:
                        count_int = int(count or 0)
                    except (TypeError, ValueError):
                        count_int = 0
                    button_text = f"下载本季（{count_int} 话）" if count_int > 0 else "下载本季"
            else:
                button_text = "下载这一条"
            download = QPushButton(button_text)
            download.setObjectName("Primary")
            download.setIcon(make_icon("download", self._primary_icon_color(), 14))
            download.clicked.connect(lambda _checked=False, h=hit: self._request_download(h, keyword))
            actions.addWidget(download)
            copy = QPushButton("复制链接")
            copy.setObjectName("Ghost")
            copy.setIcon(make_icon("copy", self._accent_color(), 14))
            copy.clicked.connect(lambda _checked=False, h=hit: self._copy(h.url))
            actions.addWidget(copy)
        elif hit.kind == "bangumi":
            use = QPushButton("用 RSS 建订阅")
            use.setObjectName("Primary")
            use.clicked.connect(lambda _checked=False, h=hit: self._request_subscribe(h, keyword))
            actions.addWidget(use)
            copy = QPushButton("复制 RSS 地址")
            copy.setObjectName("Ghost")
            copy.setIcon(make_icon("copy", self._accent_color(), 14))
            copy.clicked.connect(lambda _checked=False, h=hit: self._copy(h.subscription_url))
            actions.addWidget(copy)
        else:
            download = QPushButton("下载这一条")
            download.setObjectName("Primary")
            download.setIcon(make_icon("download", self._primary_icon_color(), 14))
            download.clicked.connect(lambda _checked=False, h=hit: self._request_download(h, keyword))
            actions.addWidget(download)
            if hit.subscription_url:
                use = QPushButton("按此建订阅")
                use.setObjectName("Secondary")
                use.clicked.connect(lambda _checked=False, h=hit: self._request_subscribe(h, keyword))
                actions.addWidget(use)
            copy = QPushButton("复制链接")
            copy.setObjectName("Ghost")
            copy.setIcon(make_icon("copy", self._accent_color(), 14))
            copy.clicked.connect(lambda _checked=False, h=hit: self._copy(h.url))
            actions.addWidget(copy)
            inspect_button = QPushButton("查看种子内容")
            inspect_button.setObjectName("Ghost")
            inspect_button.clicked.connect(
                lambda _checked=False, h=hit: self._toggle_inspect(
                    h, self._hit_views.get(id(h), {}), self._generation
                )
            )
            actions.addWidget(inspect_button)
        content.addLayout(actions)

        if is_bilibili:
            detail_widget = QWidget()
            detail_layout = QVBoxLayout(detail_widget)
            detail_layout.setContentsMargins(0, 2, 0, 0)
            detail_layout.setSpacing(6)
            detail_status = make_label("正在加载选集与详情…", "Hint", wrap=True)
            detail_layout.addWidget(detail_status)
            content.addWidget(detail_widget)
            self._hit_views[id(hit)] = {
                "hit": hit,
                "kind": "bilibili",
                "cover_label": cover_label,
                "cover_loaded": cover_loaded,
                "title_label": title,
                "desc_label": desc_label,
                "detail_layout": detail_layout,
                "detail_status": detail_status,
            }
        else:
            self._hit_views[id(hit)] = {"hit": hit, "kind": "other", "cover_label": cover_label}
            if inspect_button is not None:
                inspect_widget = QWidget()
                inspect_layout = QVBoxLayout(inspect_widget)
                inspect_layout.setContentsMargins(0, 2, 0, 0)
                inspect_layout.setSpacing(4)
                content.addWidget(inspect_widget)
                self._hit_views[id(hit)]["inspect_layout"] = inspect_layout
                self._hit_views[id(hit)]["inspect_button"] = inspect_button
                self._hit_views[id(hit)]["inspect_open"] = False
        body.addLayout(content, 1)
        outer.addLayout(body)
        return card

    # ------------------------------------------------------------------ 交互

    def _accent_color(self) -> str:
        return str(tokens(self.runtime.theme)["accent"])

    def _primary_icon_color(self) -> str:
        return str(tokens(self.runtime.theme)["accent_ink"])

    def _copy(self, text: str) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(str(text or ""))
        self.status_label.setText("已复制链接")

    def _request_download(self, hit: SearchHit, keyword: str) -> None:
        self.download_requested.emit({"hit": hit, "keyword": keyword})
        self.status_label.setText("已发送下载请求 · 搜索页保持打开，可继续下载其他条目")

    def _request_subscribe(self, hit: SearchHit, keyword: str) -> None:
        self.subscribe_requested.emit({"hit": hit, "keyword": keyword})
        self.accept()

    def _request_episode_video(
        self, hit: SearchHit, bvid: str, page_no: str, page: dict[str, Any], base_title: str
    ) -> None:
        new_url = f"https://www.bilibili.com/video/{bvid}?p={page_no}"
        new_hit = replace(hit, url=new_url)
        part = str(page.get("part") or "").strip()
        label = f"P{page_no}" + (f" {part}" if part else "")
        self.download_requested.emit(
            {
                "hit": new_hit,
                "keyword": self._keyword,
                "episode_id": str(page_no),
                "title_override": f"{base_title} · {label}",
            }
        )
        self.status_label.setText("已发送下载请求 · 搜索页保持打开，可继续下载其他条目")

    def _request_episode_bangumi(
        self, hit: SearchHit, episode: dict[str, Any], season_title: str
    ) -> None:
        ep_id = str(episode.get("episode_id") or "")
        ep_title = str(episode.get("title") or f"第{ep_id}集").strip()
        if season_title and season_title not in ep_title:
            title_override = f"{season_title} · {ep_title}"
        else:
            title_override = ep_title
        self.download_requested.emit(
            {
                "hit": hit,
                "keyword": self._keyword,
                "episode_id": ep_id,
                "title_override": title_override,
            }
        )
        self.status_label.setText("已发送下载请求 · 搜索页保持打开，可继续下载其他条目")


__all__ = ["SearchDialog"]
