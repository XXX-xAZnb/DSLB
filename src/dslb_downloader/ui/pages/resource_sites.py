"""资源站独立页：添加入口、打开内置浏览器、管理登录状态。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..dialogs.resource_site_dialog import ResourceSiteDialog
from ..dialogs.site_browser import SiteBrowserDialog
from ..format import fmt_time
from ..icons import make_icon
from ..runtime import Runtime
from ..theme import tokens
from ..widgets import (
    ElidedLabel,
    EmptyState,
    PageHeader,
    confirm_action,
    make_label,
)

_MUSIC_PLATFORMS = (
    ("netease", "网易云音乐"),
    ("qqmusic", "QQ音乐"),
    ("kugou", "酷狗音乐"),
    ("kuwo", "酷我音乐"),
)


class ResourceSitesPage(QWidget):
    toast_requested = Signal(str, str)

    def __init__(
        self,
        runtime: Runtime,
        parent: QWidget | None = None,
        *,
        embedded: bool = False,
        show_title: bool = True,
        show_accounts: bool = False,
    ):
        super().__init__(parent)
        self.runtime = runtime
        self._embedded = bool(embedded)
        self._show_title = bool(show_title)
        self._show_accounts = bool(show_accounts)
        self._signature: tuple = ()
        self._build_ui()
        self.refresh()

    def _t(self, key: str) -> str:
        return str(tokens(self.runtime.theme)[key])

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        self.content_layout = QVBoxLayout(content)
        if self._embedded:
            self.content_layout.setContentsMargins(6, 4, 6, 12)
            self.content_layout.setSpacing(10)
        else:
            self.content_layout.setContentsMargins(32, 24, 32, 28)
            self.content_layout.setSpacing(16)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        self.add_button = QPushButton("添加资源站")
        self.add_button.setObjectName("Primary")
        self.add_button.setIcon(make_icon("plus", self._t("accent_ink"), 15))
        self.add_button.clicked.connect(self._add_site)
        self.accounts_container: QWidget | None = None
        self.accounts_layout: QVBoxLayout | None = None
        if self._embedded:
            if self._show_title:
                self.content_layout.addWidget(make_label("资源与账号", "PageTitle"))
            if self._show_accounts:
                self.accounts_container = QWidget(self)
                self.accounts_layout = QVBoxLayout(self.accounts_container)
                self.accounts_layout.setContentsMargins(0, 0, 0, 0)
                self.accounts_layout.setSpacing(6)
                self.content_layout.addWidget(self.accounts_container)
                sites_head = QHBoxLayout()
                sites_head.setSpacing(8)
                sites_head.addWidget(make_label("资源站", "dlSectionTitle"))
                sites_head.addStretch(1)
                sites_head.addWidget(self.add_button)
                self.content_layout.addLayout(sites_head)
            else:
                action_row = QHBoxLayout()
                action_row.addStretch(1)
                action_row.addWidget(self.add_button)
                self.content_layout.addLayout(action_row)
        else:
            header = PageHeader(
                "资源站",
                "资源站",
                "添加常用资源网站入口，用内置浏览器打开并保留登录状态；站内下载自动进入下载任务，完成后生成交接清单。",
            )
            header.add_action(self.add_button)
            self.content_layout.addWidget(header)

        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(10)
        self.content_layout.addWidget(self.list_container)
        self.content_layout.addStretch(1)

    def _signature_for(
        self,
        sites: list[dict[str, Any]],
        site_stats: dict[str, dict[str, Any]] | None = None,
        accounts: dict[str, Any] | None = None,
    ) -> tuple:
        stats = site_stats or {}
        return (
            self.runtime.theme,
            tuple(
                (
                    s.get("id"), s.get("name"), s.get("url"), s.get("note"), s.get("last_opened_at_ms"),
                    int((stats.get(str(s.get("id") or "")) or {}).get("count") or 0),
                )
                for s in sites
            ),
            dict(accounts or {}),
        )

    def _collect_accounts(self) -> dict[str, Any]:
        try:
            bili = self.runtime.bilibili_account()
        except Exception:
            bili = None
        bili_logged = isinstance(bili, dict) and bool(bili.get("mid"))
        try:
            # 登录 Cookie 现在保存在 DPAPI，只有运行期才有临时文件；不再依赖 DB 里的明文路径。
            bili_cookie = bool(bili_logged or self.runtime.has_bilibili_cookies())
        except Exception:
            bili_cookie = False
        try:
            netdisk = self.runtime.netdisk_account_status()
        except Exception:
            netdisk = {}
        music: dict[str, dict[str, Any]] = {}
        try:
            from dslb.core.music_providers import make_music_client
        except Exception:
            make_music_client = None
        for platform, _label in _MUSIC_PLATFORMS:
            try:
                if make_music_client is None:
                    raise RuntimeError("音乐客户端不可用")
                account = make_music_client(platform).saved_account()
                logged = bool(getattr(account, "logged_in", False))
                music[platform] = {
                    "logged": logged,
                    "name": str(getattr(account, "nickname", "") or ""),
                }
            except Exception:
                music[platform] = {"logged": False, "name": "", "error": True}
        return {
            "bili_logged": bili_logged,
            "bili_name": str((bili or {}).get("uname") or "B站用户") if bili_logged else "",
            "bili_cookie": bili_cookie,
            "quark": bool((netdisk.get("quark") or {}).get("logged_in")),
            "baidu": bool((netdisk.get("baidu") or {}).get("logged_in")),
            "music": music,
        }

    def refresh(self) -> None:
        try:
            sites = self.runtime.list_resource_sites()
        except Exception:
            return
        site_stats: dict[str, dict[str, Any]] = {}
        for site in sites:
            site_id = str(site.get("id") or "")
            try:
                site_stats[site_id] = self.runtime.resource_site_cookie_info(site_id)
            except Exception:
                site_stats[site_id] = {"count": 0, "found": False}
        accounts = (
            self._collect_accounts()
            if self._show_accounts and self.accounts_layout is not None
            else {}
        )
        signature = self._signature_for(sites, site_stats, accounts)
        if signature == self._signature:
            return
        self._signature = signature
        self._rebuild(sites, site_stats, accounts)

    def _clear(self) -> None:
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    def _rebuild(
        self,
        sites: list[dict[str, Any]],
        site_stats: dict[str, dict[str, Any]] | None = None,
        accounts: dict[str, Any] | None = None,
    ) -> None:
        site_stats = site_stats or {}
        if self.accounts_layout is not None:
            self._rebuild_accounts(accounts or {}, sites, site_stats)
        self._clear()
        if not sites:
            empty = EmptyState(
                "还没有资源站",
                "添加你常用的资源网站入口，之后可以从这里打开并保留登录状态。",
                [self._make_empty_button("添加资源站", "Primary", self._add_site)],
                glyph="▤",
            )
            self.list_layout.addWidget(empty)
            return
        for site in sites:
            site_id = str(site.get("id") or "")
            count = int((site_stats.get(site_id) or {}).get("count") or 0)
            self.list_layout.addWidget(self._make_card(site, count))

    def _add_account_row(self, title: str, status: str, actions: list[tuple[str, object]]) -> None:
        if self.accounts_layout is None:
            return
        row_widget = QWidget(self.accounts_container)
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        title_label = make_label(title, "dlRowTitle")
        title_label.setMinimumWidth(78)
        row.addWidget(title_label)
        status_label = make_label(status, "dlRowSub")
        status_label.setWordWrap(True)
        row.addWidget(status_label, 1)
        for text, callback in actions:
            button = QPushButton(text)
            button.setObjectName("Ghost")
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, cb=callback: cb())
            row.addWidget(button)
        self.accounts_layout.addWidget(row_widget)

    def _rebuild_accounts(
        self,
        accounts: dict[str, Any],
        sites: list[dict[str, Any]],
        site_stats: dict[str, dict[str, Any]],
    ) -> None:
        layout = self.accounts_layout
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        with_cookie = sum(
            1
            for site in sites
            if int((site_stats.get(str(site.get("id") or "")) or {}).get("count") or 0) > 0
        )
        logged_accounts = (
            int(bool(accounts.get("bili_logged")))
            + int(bool(accounts.get("quark")))
            + int(bool(accounts.get("baidu")))
            + sum(
                1
                for item in (accounts.get("music") or {}).values()
                if bool(item.get("logged"))
            )
        )
        layout.addWidget(make_label("账号与 Cookie", "dlSectionTitle"))
        layout.addWidget(
            make_label(
                f"资源站 {len(sites)} 个 · 已保存 Cookie 的站点 {with_cookie} 个 · 已登录账号 {logged_accounts} 个",
                "dlSectionHint",
            )
        )
        if accounts.get("bili_logged"):
            bili_status = f"已登录 · {accounts.get('bili_name') or 'B站用户'}"
            if not accounts.get("bili_cookie"):
                bili_status += "（Cookie 文件缺失）"
            bili_actions: list[tuple[str, object]] = [("退出登录", self._logout_bilibili)]
        else:
            bili_status = "未登录" + ("（Cookie 文件已保存）" if accounts.get("bili_cookie") else "")
            bili_actions = [("扫码登录", self._login_bilibili)]
        self._add_account_row("B 站", bili_status, bili_actions)
        for provider, title in (("quark", "夸克网盘"), ("baidu", "百度网盘")):
            logged = bool(accounts.get(provider))
            actions: list[tuple[str, object]] = []
            if logged:
                actions.append(("清除 Cookie", lambda p=provider: self._clear_netdisk(p)))
            self._add_account_row(title, "Cookie 已保存" if logged else "未保存 Cookie", actions)
        layout.addWidget(make_label("音乐平台", "dlSectionTitle"))
        layout.addWidget(make_label("登录 Cookie 使用 Windows DPAPI 加密保存在本机", "dlSectionHint"))
        music = accounts.get("music") or {}
        for platform, label in _MUSIC_PLATFORMS:
            item = music.get(platform) or {}
            if bool(item.get("logged")):
                name = str(item.get("name") or "").strip() or f"{label}用户"
                status = f"已登录 · {name} · Cookie 已保存"
                actions: list[tuple[str, object]] = [
                    ("退出登录", lambda p=platform: self._logout_music(p))
                ]
            else:
                status = "读取登录信息失败" if item.get("error") else "未登录"
                actions = [("扫码登录", lambda p=platform: self._login_music(p))]
                if platform == "netease":
                    actions.append(("导入 Cookie…", self._import_netease_cookie))
            self._add_account_row(label, status, actions)

    @staticmethod
    def _make_empty_button(text: str, object_name: str, slot) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(object_name)
        button.clicked.connect(slot)
        return button

    def _make_card(self, site: dict[str, Any], cookie_count: int = 0) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 14, 12)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        title = make_label(str(site.get("name") or "资源站"), "CardTitle")
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(make_label(f"Cookie {cookie_count} 条" if cookie_count > 0 else "无 Cookie", "Hint"))
        opened = int(site.get("last_opened_at_ms") or 0)
        if opened:
            top.addWidget(make_label(f"上次打开 {fmt_time(opened)}", "Hint"))
        layout.addLayout(top)
        url_label = ElidedLabel(str(site.get("url") or ""), mode=Qt.TextElideMode.ElideMiddle)
        url_label.setObjectName("MonoMuted")
        url_label.setToolTip(str(site.get("url") or ""))
        layout.addWidget(url_label)
        note = str(site.get("note") or "").strip()
        if note:
            layout.addWidget(make_label(note, "Hint", wrap=True))
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        open_button = QPushButton("打开")
        open_button.setObjectName("Primary")
        open_button.clicked.connect(lambda _checked=False, s=dict(site): self._open_site(s))
        actions.addWidget(open_button)
        edit_button = QPushButton("编辑")
        edit_button.setObjectName("Secondary")
        edit_button.clicked.connect(lambda _checked=False, s=dict(site): self._edit_site(s))
        actions.addWidget(edit_button)
        clear_button = QPushButton("清除登录")
        clear_button.setObjectName("Ghost")
        clear_button.setEnabled(cookie_count > 0)
        if cookie_count <= 0:
            clear_button.setToolTip("当前没有已保存的登录 Cookie")
        clear_button.clicked.connect(lambda _checked=False, s=dict(site): self._clear_login(s))
        actions.addWidget(clear_button)
        delete_button = QPushButton("删除")
        delete_button.setObjectName("Danger")
        delete_button.clicked.connect(lambda _checked=False, s=dict(site): self._delete_site(s))
        actions.addWidget(delete_button)
        layout.addLayout(actions)
        return card

    def _add_site(self) -> None:
        dialog = ResourceSiteDialog(self.runtime, None, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.saved_site:
            return
        self.refresh()
        self.toast_requested.emit(f"已添加资源站：{dialog.saved_site.get('name') or ''}", "success")

    def _edit_site(self, site: dict[str, Any]) -> None:
        dialog = ResourceSiteDialog(self.runtime, site, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.saved_site:
            return
        self.refresh()
        self.toast_requested.emit(f"已保存资源站：{dialog.saved_site.get('name') or ''}", "success")

    def _open_site(self, site: dict[str, Any]) -> None:
        try:
            dialog = SiteBrowserDialog(self.runtime, site, self)
        except Exception as exc:  # noqa: BLE001
            self.toast_requested.emit(f"打开资源站失败：{exc}", "danger")
            return
        dialog.exec()
        try:
            self.runtime.touch_resource_site(str(site.get("id") or ""))
        except Exception:
            pass
        self.refresh()

    def _clear_login(self, site: dict[str, Any]) -> None:
        if not confirm_action(
            self,
            "清除登录",
            f"清除资源站「{site.get('name') or ''}」的登录状态？\n不会删除已下载的文件和任务记录。",
            "清除登录",
            destructive=True,
        ):
            return
        try:
            self.runtime.clear_resource_site_session(str(site.get("id") or ""))
        except Exception as exc:  # noqa: BLE001
            self.toast_requested.emit(f"清除登录失败：{exc}", "danger")
            return
        self.refresh()
        self.toast_requested.emit(f"已清除「{site.get('name') or ''}」的登录状态", "info")

    def _account_changed(self, message: str, tone: str = "info") -> None:
        self.refresh()
        self.toast_requested.emit(message, tone)

    def _login_bilibili(self) -> None:
        from ..dialogs.bilibili_login import BilibiliLoginDialog

        dialog = BilibiliLoginDialog(self.runtime, self.window())
        dialog.logged_in.connect(lambda _account: self._account_changed("B 站登录成功", "success"))
        dialog.exec()
        self.refresh()

    def _logout_bilibili(self) -> None:
        if not confirm_action(
            self,
            "退出 B 站登录",
            "退出后将清除本机保存的 B 站登录 Cookie；需要时可重新扫码登录。",
            "退出登录",
            destructive=True,
        ):
            return
        try:
            self.runtime.bilibili_logout()
        except Exception as exc:  # noqa: BLE001
            self.toast_requested.emit(f"退出失败：{exc}", "danger")
            return
        self._account_changed("已退出 B 站登录", "info")

    def _clear_netdisk(self, provider: str) -> None:
        from ...core.netdisk import NETDISK_PROVIDERS

        label = NETDISK_PROVIDERS.get(provider, provider)
        if not confirm_action(
            self,
            f"清除{label}登录",
            f"清除本机保存的{label} Cookie？",
            "清除 Cookie",
            destructive=True,
        ):
            return
        try:
            self.runtime.clear_netdisk_cookie(provider)
        except Exception as exc:  # noqa: BLE001
            self.toast_requested.emit(f"清除失败：{exc}", "danger")
            return
        self._account_changed(f"已清除{label} Cookie", "info")

    def _music_client(self, platform: str):
        from dslb.core.music_providers import make_music_client

        return make_music_client(platform)

    def _login_music(self, platform: str) -> None:
        from dslb.ui.online_music_dock import NeteaseLoginDialog
        from dslb.core.music_providers import platform_label

        label = platform_label(platform)
        try:
            dialog = NeteaseLoginDialog(self._music_client(platform), self.window())
        except Exception as exc:  # noqa: BLE001
            self.toast_requested.emit(f"打开{label}登录失败：{exc}", "danger")
            return
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.account is not None:
            self._account_changed(f"{label}登录成功", "success")
        else:
            self.refresh()

    def _import_netease_cookie(self) -> None:
        from dslb.ui.online_music_dock import NeteaseCookieDialog

        try:
            dialog = NeteaseCookieDialog(self._music_client("netease"), self.window())
        except Exception as exc:  # noqa: BLE001
            self.toast_requested.emit(f"打开 Cookie 导入失败：{exc}", "danger")
            return
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.account is not None:
            self._account_changed("网易云音乐 Cookie 已保存", "success")
        else:
            self.refresh()

    def _logout_music(self, platform: str) -> None:
        from dslb.core.music_providers import platform_label

        label = platform_label(platform)
        if not confirm_action(
            self,
            f"退出{label}",
            f"退出后将清除本机保存的{label} Cookie/登录凭据；需要时可重新扫码登录。",
            "退出登录",
            destructive=True,
        ):
            return
        try:
            self._music_client(platform).logout()
        except Exception as exc:  # noqa: BLE001
            self.toast_requested.emit(f"退出失败：{exc}", "danger")
            return
        self._account_changed(f"已退出{label}", "info")

    def _delete_site(self, site: dict[str, Any]) -> None:
        if not confirm_action(
            self,
            "删除资源站",
            f"删除资源站「{site.get('name') or ''}」？\n登录状态和本机站点浏览器数据会一并清除，已下载文件不受影响。",
            "删除",
            destructive=True,
        ):
            return
        try:
            self.runtime.delete_resource_site(str(site.get("id") or ""))
        except Exception as exc:  # noqa: BLE001
            self.toast_requested.emit(f"删除失败：{exc}", "danger")
            return
        self.refresh()
        self.toast_requested.emit(f"已删除资源站：{site.get('name') or ''}", "info")


__all__ = ["ResourceSitesPage"]
