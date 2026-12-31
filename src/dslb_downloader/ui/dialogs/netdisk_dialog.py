"""网盘下载对话框：夸克 / 百度 Cookie 登录 → 粘贴分享 → 选文件 → 解析下载直链。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ...core.netdisk import NETDISK_PROVIDERS
from ..format import fmt_size
from ..runtime import Runtime
from ..widgets import NoticeBar, make_label
from ..workers import run_async
from .netdisk_qr_login import NetdiskQrDialog

_SHARE_PLACEHOLDERS = {
    "quark": "https://pan.quark.cn/s/…（可带 ?pwd=提取码；文件夹链接也可以）",
    "baidu": "https://pan.baidu.com/s/1…（可带 ?pwd=提取码）",
}
_COOKIE_HINTS = {
    "quark": "在浏览器登录 pan.quark.cn 后复制完整 Cookie（含 __puus/__pus 等）；用 Windows DPAPI 加密保存，不写日志。",
    "baidu": "在浏览器登录 pan.baidu.com 后复制完整 Cookie（至少包含 BDUSS、STOKEN）；用 Windows DPAPI 加密保存，不写日志。",
}


class NetdiskDialog(QDialog):
    resolved = Signal(list)

    def __init__(self, runtime: Runtime, parent=None, *, embedded: bool = False):
        super().__init__(parent)
        self.runtime = runtime
        self._embedded = bool(embedded)
        self.provider = "quark"
        self.share_id = ""
        self.files: list[dict[str, Any]] = []
        self.payloads: list[dict[str, Any]] = []
        self._workers: set[Any] = set()
        self._busy = False
        self._loading_tree = False
        self._error_prefix = "操作失败："
        if not self._embedded:
            self.setWindowTitle("网盘下载")
            self.setModal(True)
            self.resize(860, 700)
            self.setMinimumSize(720, 580)

        root = QVBoxLayout(self)
        if self._embedded:
            root.setContentsMargins(8, 4, 8, 12)
        else:
            root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        if not self._embedded:
            root.addWidget(make_label("网盘下载", "Eyebrow"))
            root.addWidget(make_label("网盘下载", "PageTitle"))
            root.addWidget(
                make_label(
                    "先在下方登录夸克/百度网盘账号（粘贴浏览器 Cookie），再粘贴别人分享的链接和提取码；打开分享后勾选想下载的文件即可。",
                    "PageSubtitle",
                    wrap=True,
                )
            )

        provider_row = QHBoxLayout()
        provider_row.setSpacing(8)
        provider_row.addWidget(make_label("网盘", "FieldLabel"))
        self.provider_group = QButtonGroup(self)
        self.provider_group.setExclusive(True)
        self.provider_buttons: dict[str, QPushButton] = {}
        for key, label in (("quark", "夸克网盘"), ("baidu", "百度网盘")):
            button = QPushButton(label)
            button.setObjectName("Chip")
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, p=key: self._set_provider(p))
            self.provider_group.addButton(button)
            self.provider_buttons[key] = button
            provider_row.addWidget(button)
        provider_row.addStretch(1)
        root.addLayout(provider_row)
        self.provider_buttons["quark"].setChecked(True)

        account_card = QFrame()
        account_card.setObjectName("Card")
        account_layout = QVBoxLayout(account_card)
        account_layout.setContentsMargins(14, 10, 14, 10)
        account_layout.setSpacing(8)
        account_row = QHBoxLayout()
        account_row.setSpacing(8)
        self.account_label = make_label("", "CardMeta")
        account_row.addWidget(self.account_label, 1)
        self.qr_button = QPushButton("扫码登录")
        self.qr_button.setObjectName("Secondary")
        self.qr_button.clicked.connect(self._open_qr_login)
        account_row.addWidget(self.qr_button)
        self.login_button = QPushButton("Cookie 登录")
        self.login_button.setObjectName("Secondary")
        self.login_button.clicked.connect(self._open_cookie_panel)
        account_row.addWidget(self.login_button)
        self.logout_button = QPushButton("退出登录")
        self.logout_button.setObjectName("Ghost")
        self.logout_button.clicked.connect(self._logout)
        account_row.addWidget(self.logout_button)
        account_layout.addLayout(account_row)

        self.cookie_panel = QFrame()
        self.cookie_panel.setObjectName("Card")
        cookie_layout = QVBoxLayout(self.cookie_panel)
        cookie_layout.setContentsMargins(12, 10, 12, 10)
        cookie_layout.setSpacing(6)
        self.cookie_hint = make_label(_COOKIE_HINTS["quark"], "Hint", wrap=True)
        cookie_layout.addWidget(self.cookie_hint)
        self.cookie_edit = QPlainTextEdit()
        self.cookie_edit.setPlaceholderText("粘贴 Cookie（从浏览器开发者工具请求头复制，不要带 Cookie: 前缀也可以）")
        self.cookie_edit.setFixedHeight(82)
        cookie_layout.addWidget(self.cookie_edit)
        cookie_buttons = QHBoxLayout()
        cookie_buttons.setSpacing(8)
        cookie_buttons.addStretch(1)
        self.cookie_cancel_button = QPushButton("取消")
        self.cookie_cancel_button.setObjectName("Ghost")
        self.cookie_cancel_button.clicked.connect(self._cancel_cookie_panel)
        cookie_buttons.addWidget(self.cookie_cancel_button)
        self.save_cookie_button = QPushButton("保存登录")
        self.save_cookie_button.setObjectName("Primary")
        self.save_cookie_button.clicked.connect(self._save_cookie)
        cookie_buttons.addWidget(self.save_cookie_button)
        cookie_layout.addLayout(cookie_buttons)
        self.cookie_panel.setVisible(False)
        account_layout.addWidget(self.cookie_panel)
        root.addWidget(account_card)

        root.addWidget(make_label("分享链接 / 提取码", "FieldLabel"))
        share_row = QHBoxLayout()
        share_row.setSpacing(8)
        self.share_url_edit = QPlainTextEdit()
        self.share_url_edit.setFixedHeight(64)
        self.share_url_edit.setPlaceholderText(_SHARE_PLACEHOLDERS["quark"])
        share_row.addWidget(self.share_url_edit, 1)
        self.passcode_edit = QLineEdit()
        self.passcode_edit.setPlaceholderText("提取码")
        self.passcode_edit.setMaxLength(24)
        self.passcode_edit.setFixedWidth(100)
        share_row.addWidget(self.passcode_edit)
        self.open_share_button = QPushButton("打开分享")
        self.open_share_button.setObjectName("Primary")
        self.open_share_button.clicked.connect(self._open_share)
        share_row.addWidget(self.open_share_button)
        root.addLayout(share_row)

        self.notice = NoticeBar("", "info")
        self.notice.set_state("", "info")
        root.addWidget(self.notice)

        select_row = QHBoxLayout()
        select_row.setSpacing(8)
        select_row.addWidget(make_label("分享文件", "FieldLabel"))
        self.select_all_button = QPushButton("全选")
        self.select_all_button.setObjectName("Ghost")
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        select_row.addWidget(self.select_all_button)
        self.clear_selection_button = QPushButton("清空选择")
        self.clear_selection_button.setObjectName("Ghost")
        self.clear_selection_button.clicked.connect(lambda: self._set_all_checked(False))
        select_row.addWidget(self.clear_selection_button)
        select_row.addStretch(1)
        self.selection_label = make_label("已选 0 项", "Hint")
        select_row.addWidget(self.selection_label)
        root.addLayout(select_row)

        self.file_tree = QTreeWidget()
        self.file_tree.setHeaderLabels(["文件", "大小", "位置"])
        self.file_tree.setRootIsDecorated(False)
        self.file_tree.setUniformRowHeights(True)
        self.file_tree.setColumnWidth(0, 420)
        self.file_tree.setColumnWidth(1, 90)
        self.file_tree.itemChanged.connect(self._on_item_changed)
        self.file_tree.itemDoubleClicked.connect(self._toggle_item_checked)
        root.addWidget(self.file_tree, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)
        self.close_button = QPushButton("关闭")
        self.close_button.setObjectName("Secondary")
        self.close_button.clicked.connect(self.reject)
        if self._embedded:
            self.close_button.hide()
        else:
            footer.addWidget(self.close_button)
        self.download_button = QPushButton("下载所选")
        self.download_button.setObjectName("Primary")
        self.download_button.setEnabled(False)
        self.download_button.clicked.connect(self._resolve_selected)
        footer.addWidget(self.download_button)
        root.addLayout(footer)

        self._refresh_account()
        self._update_selection_state()

    def refresh(self) -> None:
        self._refresh_account()
        self._update_selection_state()

    # ------------------------------------------------------------------ helpers
    def _notice_error(self, message: str) -> None:
        self._error_prefix = ""
        self.notice.set_state(f"操作失败：{message}", "danger")

    def _show_error(self, prefix: str, message: str) -> None:
        self.notice.set_state(f"{prefix}{message}", "danger")

    def _clear_notice(self) -> None:
        self.notice.set_state("", "info")

    def _refresh_account(self) -> None:
        try:
            status = self.runtime.netdisk_account_status()
        except Exception:
            status = {}
        info = status.get(self.provider) or {}
        label = info.get("label") or NETDISK_PROVIDERS.get(self.provider, self.provider)
        logged = bool(info.get("logged_in"))
        self.account_label.setText(f"{label}：{'已登录（凭据已加密保存）' if logged else '未登录'}")
        self.logout_button.setEnabled(logged and not self._busy)
        self.cookie_hint.setText(_COOKIE_HINTS[self.provider])

    def _set_busy(self, busy: bool, notice: str = "") -> None:
        self._busy = bool(busy)
        for widget in (
            self.open_share_button,
            self.qr_button,
            self.login_button,
            self.logout_button,
            self.save_cookie_button,
            self.cookie_cancel_button,
            self.select_all_button,
            self.clear_selection_button,
            self.passcode_edit,
            self.share_url_edit,
            self.file_tree,
        ):
            widget.setEnabled(not busy)
        for button in self.provider_buttons.values():
            button.setEnabled(not busy)
        self._refresh_account()
        self._update_selection_state()
        if busy and notice:
            self.notice.set_state(notice, "info")

    def _update_selection_state(self) -> None:
        count = len(self._selected_fids()) if hasattr(self, "file_tree") else 0
        if hasattr(self, "selection_label"):
            self.selection_label.setText(f"已选 {count} 项")
        if hasattr(self, "download_button"):
            self.download_button.setEnabled(bool(count) and not self._busy)

    def _selected_fids(self) -> list[str]:
        result: list[str] = []
        for index in range(self.file_tree.topLevelItemCount()):
            item = self.file_tree.topLevelItem(index)
            if item is not None and item.checkState(0) == Qt.CheckState.Checked:
                fid = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
                if fid:
                    result.append(fid)
        return result

    def _set_all_checked(self, checked: bool) -> None:
        if self._busy:
            return
        self._loading_tree = True
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for index in range(self.file_tree.topLevelItemCount()):
            item = self.file_tree.topLevelItem(index)
            if item is not None:
                item.setCheckState(0, state)
        self._loading_tree = False
        self._update_selection_state()

    def _on_item_changed(self, _item: QTreeWidgetItem, _column: int) -> None:
        if self._loading_tree:
            return
        self._update_selection_state()

    def _toggle_item_checked(self, item: QTreeWidgetItem, _column: int = 0) -> None:
        """双击整行等价于点击复选框：可下载列表以勾选为准，不能只能点最前面的小勾。"""
        if self._busy or item is None or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return
        checked = item.checkState(0) == Qt.CheckState.Checked
        item.setCheckState(0, Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)

    def _start_worker(self, fn, args: tuple, on_success, on_error, *, error_prefix: str) -> None:
        holder: dict[str, Any] = {}

        def cleanup() -> None:
            worker = holder.get("worker")
            if worker is not None:
                self._workers.discard(worker)
            self._set_busy(False)

        def fail(message: str) -> None:
            self._show_error(error_prefix, message)

        worker = run_async(fn, args=args, on_success=on_success, on_error=fail, on_finished=cleanup)
        holder["worker"] = worker
        if worker is not None:
            self._workers.add(worker)

    # ------------------------------------------------------------------ account
    def _set_provider(self, provider: str) -> None:
        if self._busy:
            return
        if provider not in NETDISK_PROVIDERS:
            return
        self.provider = provider
        for key, button in self.provider_buttons.items():
            button.setChecked(key == provider)
        self.share_url_edit.setPlaceholderText(_SHARE_PLACEHOLDERS[provider])
        self.cookie_panel.setVisible(False)
        self.cookie_edit.clear()
        self.share_id = ""
        self.files = []
        self.file_tree.clear()
        self._clear_notice()
        self._refresh_account()
        self._update_selection_state()

    def _open_cookie_panel(self) -> None:
        if self._busy:
            return
        self.cookie_panel.setVisible(True)
        self.cookie_edit.clear()
        self.cookie_edit.setFocus()

    def _open_qr_login(self) -> None:
        if self._busy:
            return
        dialog = NetdiskQrDialog(self.runtime, self.provider, self)
        dialog.start()
        dialog.exec()
        self._refresh_account()
        try:
            logged = bool((self.runtime.netdisk_account_status().get(self.provider) or {}).get("logged_in"))
        except Exception:
            logged = False
        if logged:
            self.notice.set_state(
                f"已通过扫码登录 {NETDISK_PROVIDERS[self.provider]}（凭据已加密保存）", "success"
            )

    def _cancel_cookie_panel(self) -> None:
        self.cookie_panel.setVisible(False)
        self.cookie_edit.clear()

    def _save_cookie(self) -> None:
        if self._busy:
            return
        cookie = self.cookie_edit.toPlainText()
        try:
            self.runtime.save_netdisk_cookie(self.provider, cookie)
        except Exception as exc:  # noqa: BLE001
            self._show_error("保存登录失败：", str(exc))
            return
        self.cookie_edit.clear()
        self.cookie_panel.setVisible(False)
        self._refresh_account()
        self.notice.set_state(
            f"已保存 {NETDISK_PROVIDERS[self.provider]} 登录凭据（DPAPI 加密保存）", "success"
        )

    def _logout(self) -> None:
        if self._busy:
            return
        try:
            self.runtime.clear_netdisk_cookie(self.provider)
        except Exception as exc:  # noqa: BLE001
            self._show_error("退出登录失败：", str(exc))
            return
        self.share_id = ""
        self.files = []
        self.file_tree.clear()
        self._refresh_account()
        self._update_selection_state()
        self.notice.set_state(f"已清除 {NETDISK_PROVIDERS[self.provider]} 登录凭据", "info")

    # ------------------------------------------------------------------ share
    def _open_share(self) -> None:
        if self._busy:
            return
        url = self.share_url_edit.toPlainText().strip()
        code = self.passcode_edit.text().strip()
        if not url:
            self._show_error("", "请先粘贴分享链接")
            return
        status = {}
        try:
            status = self.runtime.netdisk_account_status()
        except Exception:
            status = {}
        if not (status.get(self.provider) or {}).get("logged_in"):
            self._show_error("", f"请先登录 {NETDISK_PROVIDERS[self.provider]}（点击上方「Cookie 登录」）")
            self._open_cookie_panel()
            return
        self.file_tree.clear()
        self.files = []
        self.share_id = ""
        self._set_busy(True, f"正在打开 {NETDISK_PROVIDERS[self.provider]} 分享…")
        self._start_worker(
            self.runtime.netdisk_open_share, (self.provider, url, code),
            self._on_share_opened, None, error_prefix="打开分享失败：",
        )

    def _on_share_opened(self, data: Any) -> None:
        if not isinstance(data, dict):
            self._show_error("打开分享失败：", "返回数据格式异常")
            return
        self._error_prefix = ""
        self.share_id = str(data.get("share_id") or "")
        self.files = [dict(item) for item in (data.get("files") or []) if isinstance(item, dict)]
        self._loading_tree = True
        self.file_tree.clear()
        for row in self.files:
            item = QTreeWidgetItem(
                [str(row.get("name") or ""), fmt_size(int(row.get("size") or 0)), str(row.get("path") or "")]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, str(row.get("fid") or ""))
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
            )
            item.setCheckState(0, Qt.CheckState.Unchecked)
            item.setToolTip(0, str(row.get("path") or row.get("name") or ""))
            self.file_tree.addTopLevelItem(item)
        self._loading_tree = False
        self._update_selection_state()
        title = str(data.get("title") or "分享")
        if self.files:
            self.notice.set_state(f"已打开分享「{title}」 · {len(self.files)} 个文件，请勾选要下载的文件", "info")
        else:
            self.notice.set_state(f"分享「{title}」里没有可下载的文件", "warning")

    def _on_resolved(self, items: Any) -> None:
        if not isinstance(items, list) or not items:
            self._show_error("获取下载链接失败：", "没有返回可下载的文件")
            return
        payloads: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            payloads.append(
                {
                    "provider": str(item.get("provider") or self.provider),
                    "fid": str(item.get("fid") or ""),
                    "title": str(item.get("title") or "网盘文件"),
                    "path": str(item.get("path") or ""),
                    "size": int(item.get("size") or 0),
                    "url": url,
                }
            )
        if not payloads:
            self._show_error("获取下载链接失败：", "没有可用的下载直链")
            return
        self.payloads = payloads
        if self._embedded:
            self.notice.set_state(f"已添加 {len(payloads)} 个文件到下载队列，可继续勾选或粘贴新分享", "success")
            self.resolved.emit([dict(item) for item in payloads])
            return
        self.accept()

    def _resolve_selected(self) -> None:
        if self._busy:
            return
        fids = self._selected_fids()
        if not fids:
            self._show_error("", "请先勾选要下载的文件")
            return
        if not self.share_id:
            self._show_error("", "请先打开分享链接")
            return
        self._set_busy(True, f"正在准备 {len(fids)} 个文件的下载链接…")
        self._start_worker(
            self.runtime.netdisk_resolve_downloads, (self.provider, self.share_id, fids),
            self._on_resolved, None, error_prefix="获取下载链接失败：",
        )


__all__ = ["NetdiskDialog"]
