"""B 站下载页（0.58.0）：下载工作区内嵌页面。

- 账号行：显示登录状态，支持官方扫码登录 / 退出登录；
- 搜索行：输入关键词搜索 B 站；粘贴 BV / av / ep / ss 或视频、番剧链接则直接解析下载；
- 结果区：复用搜索对话框的 B 站卡片（详情、分 P / 选集、单条下载）。
"""
from __future__ import annotations

import re
import urllib.error
import urllib.request
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...core.models import SearchHit, SearchReport
from ..dialogs.bilibili_login import BilibiliLoginDialog
from ..dialogs.search_dialog import SearchDialog
from ..icons import make_icon
from ..runtime import Runtime
from ..theme import tokens
from ..workers import run_async

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_BILIBILI_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?(?:bilibili\.com|b23\.tv|bili2233\.cn)/[^\s<>\"']+", re.IGNORECASE
)
_BARE_BILIBILI_URL_RE = re.compile(
    r"(?<![\w.])(?:(?:www\.|m\.)?(?:bilibili\.com|b23\.tv|bili2233\.cn)/[^\s<>\"']+)",
    re.IGNORECASE,
)
_BV_RE = re.compile(r"(?<![0-9A-Za-z])(BV[0-9A-Za-z]{10})(?![0-9A-Za-z])")
_AV_RE = re.compile(r"^av(\d+)$", re.IGNORECASE)
_EP_SS_RE = re.compile(r"^(ep|ss)(\d+)$", re.IGNORECASE)
_SHORT_HOST_RE = re.compile(r"^https?://(?:b23\.tv|bili2233\.cn)/", re.IGNORECASE)
_SUPPORTED_URL_RE = re.compile(
    r"bilibili\.com/(?:video/(?:BV[0-9A-Za-z]{10}|av\d+)|bangumi/play/(?:ep|ss)\d+)",
    re.IGNORECASE,
)
_URL_TRAILING = ".,;:!?)]}>'\"，。；：！？）】》」』"


def extract_bilibili_target(text: str) -> str:
    """从搜索框文本中提取 B 站链接；不是链接 / BV / av / ep / ss 时返回空串（按关键词搜索）。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    match = _BILIBILI_URL_RE.search(raw) or _BARE_BILIBILI_URL_RE.search(raw)
    if match:
        url = match.group(0)
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        return url.rstrip(_URL_TRAILING)
    bv = _BV_RE.search(raw)
    if bv:
        return f"https://www.bilibili.com/video/{bv.group(1)}"
    av = _AV_RE.fullmatch(raw)
    if av:
        return f"https://www.bilibili.com/video/av{av.group(1)}"
    ep_ss = _EP_SS_RE.fullmatch(raw)
    if ep_ss:
        return f"https://www.bilibili.com/bangumi/play/{ep_ss.group(1).lower()}{ep_ss.group(2)}"
    return ""


def _url_opener(proxy: str | None):
    if proxy is None:
        return urllib.request.build_opener()
    handler = urllib.request.ProxyHandler(
        {"http": proxy, "https": proxy} if str(proxy) else {}
    )
    return urllib.request.build_opener(handler)


def resolve_bilibili_url(url: str, *, timeout: float = 12.0, proxy: str | None = "") -> str:
    """解析 b23.tv / bili2233.cn 短链接；普通链接原样返回。proxy 语义同 Runtime.proxy。"""
    target = str(url or "").strip()
    if not _SHORT_HOST_RE.match(target):
        return target
    request = urllib.request.Request(
        target, headers={"User-Agent": _UA, "Accept": "text/html,*/*"}, method="GET"
    )
    final = target
    try:
        with _url_opener(proxy).open(request, timeout=timeout) as response:
            final = str(response.geturl() or target)
            try:
                response.read(2048)
            except Exception:
                pass
    except urllib.error.HTTPError as exc:
        final = str(getattr(exc, "url", "") or target)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"短链接解析失败：{exc}") from exc
    if _SHORT_HOST_RE.match(final):
        raise RuntimeError("短链接解析失败，请粘贴完整视频或番剧链接")
    return final


def bilibili_hit_from_url(url: str) -> SearchHit:
    """将 B 站视频 / 番剧链接包装成下载任务解析所需的 SearchHit。"""
    target = str(url or "").strip()
    lower = target.lower()
    is_bangumi = "/bangumi/" in lower or bool(re.search(r"/(ep|ss)\d+", lower))
    return SearchHit(
        source="bilibili",
        kind="release",
        title="",
        url=target,
        extra={
            "provider": "bilibili",
            "bili_type": "bangumi" if is_bangumi else "video",
            "target_kind": "anime" if is_bangumi else "home_video",
            "media_type": "anime" if is_bangumi else "movie",
        },
    )


def supported_bilibili_url(url: str) -> bool:
    return bool(_SUPPORTED_URL_RE.search(str(url or "")))


class _BilibiliResultsDialog(SearchDialog):
    """仅使用 B 站来源的搜索结果视图，复用 B 站卡片/选集/加密详情逻辑。"""

    report_ready = Signal(object, str)

    def selected_sources(self) -> list[str]:
        return ["bilibili"]

    def _start_search(self) -> None:
        super()._start_search()
        self.notice.hide()

    def _on_report(self, generation: int, report: Any) -> None:
        super()._on_report(generation, report)
        self.notice.hide()
        self.status_label.hide()
        if generation == self._generation:
            self.report_ready.emit(report, "")

    def _on_error(self, generation: int, message: str) -> None:
        super()._on_error(generation, message)
        self.notice.hide()
        if generation == self._generation:
            self.report_ready.emit(None, str(message or "搜索失败"))

    def show_hit(self, hit: SearchHit) -> None:
        """显示链接解析出的单条结果，由用户在卡片/选集里选择下载内容，不自动建任务。"""
        self._keyword = str(hit.url or hit.title or "")
        self.keyword_edit.setText(self._keyword)
        self._generation += 1
        report = SearchReport(keyword=self._keyword, hits=[hit], errors={})
        self._report = report
        self._render_results(report)
        self.notice.hide()
        self.status_label.hide()

    def accept(self) -> None:  # noqa: D401 - 内嵌视图不自行关闭
        return None

    def reject(self) -> None:  # noqa: D401 - 内嵌视图不自行关闭
        return None


class BilibiliPage(QWidget):
    download_requested = Signal(object)
    toast_requested = Signal(str, str)

    def __init__(self, runtime: Runtime, parent: QWidget | None = None):
        super().__init__(parent)
        self.runtime = runtime
        self._closed = False
        self._busy = False
        self._workers: set[Any] = set()
        self.setObjectName("dlBilibiliPage")

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 6, 28, 18)
        root.setSpacing(10)

        account_row = QHBoxLayout()
        account_row.setSpacing(8)
        self.account_label = QLabel("未登录", self)
        self.account_label.setObjectName("dlSectionHint")
        account_row.addWidget(self.account_label)
        account_row.addStretch(1)
        self.account_button = QPushButton("扫码登录", self)
        self.account_button.setObjectName("Ghost")
        self.account_button.setAutoDefault(False)
        self.account_button.setCursor(Qt.CursorShape.PointingHandCursor)
        account_row.addWidget(self.account_button)
        root.addLayout(account_row)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_edit = QLineEdit(self)
        self.search_edit.setObjectName("dlSearch")
        self.search_edit.setPlaceholderText("搜索 B 站视频、番剧，或粘贴 BV / 视频 / 番剧链接")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumHeight(40)
        self.search_edit.setAccessibleName("搜索 B 站或粘贴链接")
        self.search_edit.returnPressed.connect(self._start_search)
        self._search_action = self.search_edit.addAction(
            make_icon("search", self._muted_color(), 16), QLineEdit.ActionPosition.LeadingPosition
        )
        search_row.addWidget(self.search_edit, 1)
        self.search_button = QPushButton("搜索", self)
        self.search_button.setObjectName("Primary")
        self.search_button.setAutoDefault(False)
        self.search_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_button.setMinimumWidth(78)
        self.search_button.setMinimumHeight(40)
        search_row.addWidget(self.search_button)
        root.addLayout(search_row)

        options_row = QHBoxLayout()
        options_row.setSpacing(6)
        quality_label = QLabel("清晰度", self)
        quality_label.setObjectName("dlSectionHint")
        options_row.addWidget(quality_label)
        self.quality_combo = QComboBox(self)
        self.quality_combo.setToolTip("限制视频清晰度上限；超出时自动选不高于该上限的最佳画质")
        self.quality_combo.addItem("自动（≤1080P）", None)
        for label, height in (("最高 720P", 720), ("最高 480P", 480), ("最高 360P", 360), ("最高可用", 100000)):
            self.quality_combo.addItem(label, height)
        options_row.addWidget(self.quality_combo)
        audio_label = QLabel("音质", self)
        audio_label.setObjectName("dlSectionHint")
        options_row.addWidget(audio_label)
        self.audio_quality_combo = QComboBox(self)
        self.audio_quality_combo.setToolTip("优先选择指定音质，不可用时自动回退到最佳可用音质")
        self.audio_quality_combo.addItem("自动", "")
        for label in ("192K", "132K", "64K"):
            self.audio_quality_combo.addItem(label, label)
        options_row.addWidget(self.audio_quality_combo)
        self.audio_only_check = QCheckBox("仅下载音源（有声书）", self)
        self.audio_only_check.setToolTip("只保存音频轨为 m4a（不下载视频画面）；适用于 B 站有声书 / 音频内容")
        self.audio_only_check.toggled.connect(self._on_audio_only_toggled)
        options_row.addWidget(self.audio_only_check)
        options_row.addStretch(1)
        root.addLayout(options_row)

        self.status_label = QLabel("", self)
        self.status_label.setObjectName("dlBiliStatus")
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        root.addWidget(self.status_label)

        self.empty_label = QLabel("搜索 B 站视频、番剧，或粘贴链接后选择要下载的内容", self)
        self.empty_label.setObjectName("dlEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        root.addWidget(self.empty_label, 1)

        self.results = _BilibiliResultsDialog(self.runtime, self)
        self._configure_results_dialog()
        root.addWidget(self.results, 1)
        self.results.hide()

        self.account_button.clicked.connect(self._on_account_button)
        self.search_button.clicked.connect(self._start_search)
        self.results.download_requested.connect(self._forward_download_request)
        self.results.report_ready.connect(self._on_results_ready)
        self._refresh_account()

    # ------------------------------------------------------------------ setup
    def _configure_results_dialog(self) -> None:
        dialog = self.results
        dialog.setModal(False)
        dialog.setWindowFlags(Qt.WindowType.Widget)
        dialog.setWindowTitle("")
        dialog.setMinimumSize(0, 0)
        dialog.setMaximumSize(16777215, 16777215)
        dialog.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = dialog.layout()
        if layout is not None:
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
        hero = dialog.search_bar.parentWidget()
        if hero is not None:
            hero.hide()
        for widget in (
            dialog.notice,
            dialog.roll_hint,
            dialog.source_position_label,
            dialog.source_dots_label,
            dialog.prev_source_button,
            dialog.next_source_button,
            dialog.status_label,
        ):
            widget.hide()
        for button in dialog.findChildren(QPushButton):
            if button.text().strip() == "关闭":
                button.hide()

    # ------------------------------------------------------------------ state
    def _muted_color(self) -> str:
        return str(tokens(self.runtime.theme).get("muted", "#6B7280"))

    def _set_status(self, text: str, state: str = "info") -> None:
        self.status_label.setText(str(text or ""))
        self.status_label.setProperty("state", state)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        self.status_label.setVisible(bool(str(text or "").strip()))

    def _refresh_account(self) -> None:
        account = None
        try:
            account = self.runtime.bilibili_account()
        except Exception:
            account = None
        if isinstance(account, dict) and account.get("mid"):
            name = str(account.get("uname") or "B站用户")
            self.account_label.setText(f"已登录 · {name}")
            self.account_button.setText("退出登录")
            self.account_button.setToolTip("退出 B 站登录")
        else:
            self.account_label.setText("未登录")
            self.account_button.setText("扫码登录")
            self.account_button.setToolTip("使用 B 站手机客户端扫码登录")

    def refresh(self) -> None:
        self._refresh_account()
        self._search_action.setIcon(make_icon("search", self._muted_color(), 16))

    def shutdown(self) -> None:
        self._closed = True
        self._busy = False

    # ------------------------------------------------------------------ account
    def _on_account_button(self, *_args) -> None:
        if self._closed:
            return
        account = None
        try:
            account = self.runtime.bilibili_account()
        except Exception:
            account = None
        if isinstance(account, dict) and account.get("mid"):
            try:
                self.runtime.bilibili_logout()
            except Exception as exc:  # noqa: BLE001
                self.toast_requested.emit(f"退出失败：{str(exc)[:60]}", "danger")
                return
            self._refresh_account()
            self.toast_requested.emit("已退出 B 站登录", "info")
            return
        dialog = BilibiliLoginDialog(self.runtime, self.window())
        dialog.logged_in.connect(self._on_logged_in)
        dialog.exec()
        self._refresh_account()

    def _on_logged_in(self, _account: Any) -> None:
        self._refresh_account()
        self.toast_requested.emit("B 站登录成功", "success")

    # ------------------------------------------------------------------ search
    def _start_search(self, *_args) -> None:
        if self._closed or self._busy:
            return
        text = self.search_edit.text().strip()
        if not text:
            self._set_status("请输入关键词或粘贴 B 站链接", "danger")
            return
        target = extract_bilibili_target(text)
        if target:
            self._open_url_target(target)
            return
        self._search_keyword(text)

    def _search_keyword(self, keyword: str) -> None:
        self.results.keyword_edit.setText(keyword)
        self.empty_label.hide()
        self.results.show()
        self._set_status("正在搜索 B 站…", "info")
        self.results._start_search()

    def _on_results_ready(self, report: Any, error: str) -> None:
        if self._closed:
            return
        if error:
            self._set_status(f"B 站搜索失败：{str(error)[:140]}", "danger")
            return
        if report is None:
            return
        hits = list(getattr(report, "hits", []) or [])
        errors = dict(getattr(report, "errors", {}) or {})
        if hits:
            suffix = " · 部分请求异常" if errors else ""
            self._set_status(f"共 {len(hits)} 条结果{suffix}", "success")
            return
        err = errors.get("bilibili") or next(iter(errors.values()), "")
        if err:
            self._set_status(f"B 站搜索失败：{str(err)[:140]}", "danger")
        else:
            self._set_status("没有找到结果", "info")

    # ------------------------------------------------------------------ 选项 / URL 选择
    def _on_audio_only_toggled(self, checked: bool) -> None:
        self.quality_combo.setEnabled(not bool(checked))

    def _download_options(self) -> dict[str, Any]:
        options: dict[str, Any] = {}
        if self.audio_only_check.isChecked():
            options["audio_only"] = True
        else:
            height = self.quality_combo.currentData()
            if height:
                options["max_height"] = int(height)
        audio_quality = str(self.audio_quality_combo.currentData() or "")
        if audio_quality:
            options["audio_quality"] = audio_quality
        return options

    def _forward_download_request(self, payload: Any) -> None:
        data = dict(payload or {})
        data.update(self._download_options())
        self.download_requested.emit(data)

    def _open_url_target(self, target: str) -> None:
        """短链接先解析；结果只展示为卡片/选集，由用户自行选择要下载的内容。"""
        if not _SHORT_HOST_RE.match(target):
            self._show_url_hit(bilibili_hit_from_url(target))
            return
        if self._busy:
            return
        self._busy = True
        self.search_edit.setEnabled(False)
        self.search_button.setEnabled(False)
        self._set_status("正在解析短链接…", "info")
        holder: dict[str, Any] = {}

        def cleanup() -> None:
            worker = holder.get("worker")
            if worker is not None:
                self._workers.discard(worker)

        worker = run_async(
            resolve_bilibili_url,
            args=(target,),
            kwargs={"proxy": getattr(self.runtime, "proxy", "")},
            on_success=self._on_short_link_ok,
            on_error=self._on_short_link_error,
            on_finished=cleanup,
        )
        holder["worker"] = worker
        self._workers.add(worker)

    def _finish_short_link_resolve(self) -> None:
        self._busy = False
        self.search_edit.setEnabled(True)
        self.search_button.setEnabled(True)

    def _on_short_link_ok(self, url: Any) -> None:
        self._finish_short_link_resolve()
        if self._closed:
            return
        self._show_url_hit(bilibili_hit_from_url(str(url or "")))

    def _on_short_link_error(self, message: str) -> None:
        self._finish_short_link_resolve()
        if self._closed:
            return
        self._set_status(f"B 站短链接解析失败：{str(message)[:140]}", "danger")
        self.toast_requested.emit("B 站短链接解析失败", "danger")

    def _show_url_hit(self, hit: SearchHit) -> None:
        if not supported_bilibili_url(hit.url):
            self._set_status("暂不支持该 B 站链接类型（支持视频与番剧链接）", "danger")
            return
        self.empty_label.hide()
        self.results.show()
        self.results.show_hit(hit)
        self._set_status("已解析链接，请在下方选择要下载的内容", "info")


__all__ = [
    "BilibiliPage",
    "bilibili_hit_from_url",
    "extract_bilibili_target",
    "resolve_bilibili_url",
    "supported_bilibili_url",
]
