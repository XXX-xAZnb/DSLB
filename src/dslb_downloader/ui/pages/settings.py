"""设置页：下载后端、网络、默认规则、目录、主题与关于。"""
from __future__ import annotations

from pathlib import Path
import sys

from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ... import __version__
from ..format import join_csv, split_csv
from ..runtime import Runtime
from ..theme import tokens
from ..widgets import NoticeBar, StatusBadge, make_label


class SettingsPage(QWidget):
    toast_requested = Signal(str, str)

    def __init__(self, runtime: Runtime, parent: QWidget | None = None, *, embedded: bool = False):
        super().__init__(parent)
        self.runtime = runtime
        self._embedded = bool(embedded)
        self._build_ui()
        self._load_settings()
        self._run_self_check()
        self.runtime.state_changed.connect(self._on_state_changed)

    def _t(self, key: str) -> str:
        return str(tokens(self.runtime.theme)[key])

    # ------------------------------------------------------------------ 构建

    def _section(self, title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("Card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 15, 18, 16)
        layout.setSpacing(10)
        layout.addWidget(make_label(title, "SectionTitle"))
        if subtitle:
            layout.addWidget(make_label(subtitle, "Hint", wrap=True))
        return frame, layout

    def _field(self, label: str, widget: QWidget) -> QWidget:
        box = QWidget()
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_layout.setSpacing(4)
        box_layout.addWidget(make_label(label, "FieldLabel"))
        box_layout.addWidget(widget)
        return box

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
            self.content_layout.setSpacing(14)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        if self._embedded:
            self.content_layout.addWidget(make_label("下载与订阅", "PageTitle"))
        else:
            self.content_layout.addWidget(make_label("设置", "Eyebrow"))
            self.content_layout.addWidget(make_label("设置", "PageTitle"))
            self.content_layout.addWidget(
                make_label("下载引擎、网络、默认规则、目录与外观。", "PageSubtitle")
            )

        # --- 下载引擎 -----------------------------------------------------
        backend_card, backend_layout = self._section(
            "下载引擎",
            "已内置 HTTP 直链、BT 种子/磁力与网页视频引擎（requests / libtorrent / yt-dlp / PyAV），"
            "无需安装或启动 aria2c、yt-dlp.exe、Bili23 或 ffmpeg；默认下载方式为内置引擎自动识别。",
        )
        save_row = QHBoxLayout()
        save_row.setSpacing(8)
        self.self_check_button = QPushButton("运行自检")
        self.self_check_button.setObjectName("Secondary")
        self.self_check_button.clicked.connect(self._run_self_check)
        save_row.addWidget(self.self_check_button)
        save_row.addStretch(1)
        backend_layout.addLayout(save_row)
        self.inventory_layout = QVBoxLayout()
        self.inventory_layout.setSpacing(6)
        backend_layout.addLayout(self.inventory_layout)
        self.content_layout.addWidget(backend_card)

        # --- 网络与队列 ---------------------------------------------------
        net_card, net_layout = self._section(
            "网络与队列",
            "代理用于来源抓取与内置下载引擎；修改后对新任务生效，正在进行的请求不中断。",
        )
        net_grid = QGridLayout()
        net_grid.setHorizontalSpacing(14)
        net_grid.setVerticalSpacing(10)
        self.network_mode_combo = QComboBox()
        self.network_mode_combo.addItem("自动配置（推荐）", "auto")
        self.network_mode_combo.addItem("手动配置", "manual")
        self.network_mode_combo.currentIndexChanged.connect(self._on_network_mode_changed)
        self.redetect_button = QPushButton("重新检测")
        self.redetect_button.setObjectName("Secondary")
        self.redetect_button.clicked.connect(self._on_redetect_network)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        mode_row.addWidget(self.network_mode_combo)
        mode_row.addWidget(self.redetect_button)
        mode_row.addStretch(1)
        mode_holder = QWidget()
        mode_holder.setLayout(mode_row)
        net_grid.addWidget(self._field("网络与队列配置", mode_holder), 0, 0, 1, 2)
        self.network_hint_label = make_label("", "Hint", wrap=True)
        net_grid.addWidget(self.network_hint_label, 1, 0, 1, 2)
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("例如 http://127.0.0.1:7890；留空 = 直连")
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 16)
        self.concurrency_spin.setSuffix(" 个")
        self.concurrency_spin.setMaximumWidth(120)
        net_grid.addWidget(self._field("HTTP 代理", self.proxy_edit), 2, 0)
        net_grid.addWidget(self._field("同时下载上限", self.concurrency_spin), 2, 1)
        self.bilibili_cookies_edit = QLineEdit()
        self.bilibili_cookies_edit.setPlaceholderText(
            "可选：Netscape cookies.txt（B站登录高画质/会员内容；留空匿名下载）"
        )
        net_grid.addWidget(
            self._field("B站 Cookie 文件（可选）", self.bilibili_cookies_edit), 3, 0, 1, 2
        )
        bili_row = QHBoxLayout()
        bili_row.setSpacing(8)
        self.bili_login_button = QPushButton("扫码登录 B站")
        self.bili_login_button.setObjectName("Secondary")
        self.bili_login_button.clicked.connect(self._open_bili_login)
        self.bili_logout_button = QPushButton("退出登录")
        self.bili_logout_button.setObjectName("Ghost")
        self.bili_logout_button.clicked.connect(self._on_bili_logout)
        self.bili_account_label = make_label("", "CardMeta", wrap=True)
        bili_row.addWidget(self.bili_login_button)
        bili_row.addWidget(self.bili_logout_button)
        bili_row.addWidget(self.bili_account_label, 1)
        bili_row.addStretch(0)
        net_grid.addLayout(bili_row, 4, 0, 1, 2)
        self.cookies_edit = QLineEdit()
        self.cookies_edit.setPlaceholderText(
            "可选：Netscape cookies.txt（通用网页视频/音频登录用；留空匿名）"
        )
        net_grid.addWidget(self._field("通用 Cookie 文件（可选）", self.cookies_edit), 5, 0, 1, 2)
        net_grid.setColumnStretch(0, 3)
        net_layout.addLayout(net_grid)
        self.save_net_button = QPushButton("保存网络与队列")
        self.save_net_button.setObjectName("Secondary")
        self.save_net_button.clicked.connect(self._save_network)
        net_row = QHBoxLayout()
        net_row.addWidget(self.save_net_button)
        net_row.addStretch(1)
        net_layout.addLayout(net_row)
        self.content_layout.addWidget(net_card)

        # --- 默认规则 -----------------------------------------------------
        rules_card, rules_layout = self._section(
            "默认规则",
            "新建订阅向导会用这里的值预填；不会修改已有订阅。",
        )
        rules_grid = QGridLayout()
        rules_grid.setHorizontalSpacing(14)
        rules_grid.setVerticalSpacing(10)
        self.default_include_edit = QLineEdit()
        self.default_include_edit.setPlaceholderText("例如：喵萌奶茶屋，简日双语")
        self.default_exclude_edit = QLineEdit()
        self.default_exclude_edit.setPlaceholderText("例如：预告，PV")
        self.default_max_items_spin = QSpinBox()
        self.default_max_items_spin.setRange(1, 100)
        self.default_max_items_spin.setValue(10)
        self.default_max_items_spin.setSuffix(" 条 / 轮")
        self.default_max_items_spin.setMaximumWidth(140)
        rules_grid.addWidget(self._field("默认包含关键词", self.default_include_edit), 0, 0)
        rules_grid.addWidget(self._field("默认排除关键词", self.default_exclude_edit), 0, 1)
        rules_grid.addWidget(self._field("每轮最多新任务", self.default_max_items_spin), 1, 0)
        rules_grid.setColumnStretch(0, 1)
        rules_grid.setColumnStretch(1, 1)
        rules_layout.addLayout(rules_grid)
        self.save_rules_button = QPushButton("保存默认规则")
        self.save_rules_button.setObjectName("Secondary")
        self.save_rules_button.clicked.connect(self._save_default_rules)
        rules_row = QHBoxLayout()
        rules_row.addWidget(self.save_rules_button)
        rules_row.addStretch(1)
        rules_layout.addLayout(rules_row)
        self.content_layout.addWidget(rules_card)

        # --- 目录 ---------------------------------------------------------
        dir_card, dir_layout = self._section("目录", "")
        self.path_values: dict[str, str] = {}
        self.path_labels: dict[str, object] = {}
        for key, label in (
            ("home", "数据目录"),
            ("db", "数据库"),
            ("staging", "暂存目录"),
            ("logs", "日志目录"),
            ("outbox", "交接 outbox"),
        ):
            row = QHBoxLayout()
            row.setSpacing(10)
            caption = make_label(label, "FieldLabel")
            caption.setFixedWidth(78)
            row.addWidget(caption)
            value_label = make_label("", "MonoMuted")
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(value_label, 1)
            self.path_labels[key] = value_label
            dir_layout.addLayout(row)
        open_row = QHBoxLayout()
        open_row.setSpacing(8)
        for label, key in (("打开数据目录", "home"), ("打开暂存目录", "staging"), ("打开日志目录", "logs")):
            button = QPushButton(label)
            button.setObjectName("Secondary")
            button.clicked.connect(lambda _checked=False, k=key: self._open_dir(k))
            open_row.addWidget(button)
        open_row.addStretch(1)
        dir_layout.addLayout(open_row)
        self.content_layout.addWidget(dir_card)

        # --- 外观 ---------------------------------------------------------
        look_card, look_layout = self._section("外观", "浅色 / 深色主题即时生效并保存。")
        look_row = QHBoxLayout()
        look_row.setSpacing(8)
        self.theme_group = QButtonGroup(self)
        self.theme_group.setExclusive(True)
        self.light_button = QPushButton("浅色")
        self.light_button.setObjectName("Chip")
        self.light_button.setCheckable(True)
        self.dark_button = QPushButton("深色")
        self.dark_button.setObjectName("Chip")
        self.dark_button.setCheckable(True)
        self.theme_group.addButton(self.light_button)
        self.theme_group.addButton(self.dark_button)
        self.light_button.clicked.connect(lambda: self.runtime.save_theme("light"))
        self.dark_button.clicked.connect(lambda: self.runtime.save_theme("dark"))
        look_row.addWidget(self.light_button)
        look_row.addWidget(self.dark_button)
        look_row.addStretch(1)
        look_layout.addLayout(look_row)
        self.content_layout.addWidget(look_card)
        self.look_card = look_card

        # --- 关于 ---------------------------------------------------------
        about_card, about_layout = self._section("关于", "")
        about_lines = [
            f"DSLB-Downloader {__version__}  ·  DSLB 的独立订阅 / 下载管理器",
            f"Python {sys.version.split()[0]}  ·  PySide6 {PYSIDE_VERSION}  ·  内置引擎 requests + libtorrent + yt-dlp + PyAV  ·  SQLite（标准库）",
            "界面底纹灵感：Hero Patterns — Topography by Steve Schoger（CC BY 4.0，heropatterns.com）",
            "第三方许可：PySide6（LGPL-3.0）、requests（Apache-2.0）、libtorrent（BSD-3）、yt-dlp（Unlicense）、PyAV/FFmpeg（BSD-3 绑定 + FFmpeg 库）",
        ]
        for line in about_lines:
            label = make_label(line, "Hint", wrap=True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            about_layout.addWidget(label)
        self.content_layout.addWidget(about_card)
        self.about_card = about_card
        if self._embedded:
            # 外观和关于由主程序设置页统一提供，内嵌时不重复显示。
            look_card.hide()
            about_card.hide()
        self.content_layout.addStretch(1)

    # ------------------------------------------------------------------ 读取/保存

    def refresh(self) -> None:
        self._load_settings()

    def _load_settings(self) -> None:
        db = self.runtime.db
        mode = str(getattr(self.runtime, "network_mode", "auto") or "auto")
        mode_index = self.network_mode_combo.findData(mode)
        self.network_mode_combo.blockSignals(True)
        self.network_mode_combo.setCurrentIndex(mode_index if mode_index >= 0 else 0)
        self.network_mode_combo.blockSignals(False)
        self.proxy_edit.setText(self.runtime.proxy)
        self.concurrency_spin.setValue(self.runtime.max_concurrent())
        self._apply_network_mode_state(mode)
        self.bilibili_cookies_edit.setText(
            str(db.get_setting("bilibili_cookies_file", "") or "")
        )
        self.cookies_edit.setText(str(db.get_setting("cookies_file", "") or ""))
        self._refresh_bili_account()
        rules = self.runtime.default_rules_for_form()
        self.default_include_edit.setText(join_csv(rules.get("include_keywords")))
        self.default_exclude_edit.setText(join_csv(rules.get("exclude_keywords")))
        try:
            max_items = int(rules.get("max_items_per_check") or 10)
        except (TypeError, ValueError):
            max_items = 10
        self.default_max_items_spin.setValue(max(1, min(100, max_items)))
        paths = self.runtime.paths
        values = {
            "home": str(paths.home),
            "db": str(paths.db_path),
            "staging": str(paths.staging_dir),
            "logs": str(paths.logs_dir),
            "outbox": str(paths.handoff_outbox),
        }
        self.path_values = values
        for key, value in values.items():
            label = self.path_labels.get(key)
            if label is not None:
                label.setText(value)  # type: ignore[attr-defined]
        self._sync_theme_buttons()

    def _sync_theme_buttons(self) -> None:
        if str(tokens(self.runtime.theme).get("mode", "light")) == "dark":
            self.dark_button.setChecked(True)
        else:
            self.light_button.setChecked(True)

    def _on_state_changed(self) -> None:
        self._sync_theme_buttons()
        # 自动模式后台重检后，设置页立即同步展示新代理/并发/来源（不覆盖手动编辑中的选择）
        if (
            getattr(self.runtime, "network_mode", "auto") == "auto"
            and self.network_mode_combo.currentData() == "auto"
        ):
            self.proxy_edit.setText(self.runtime.proxy)
            self.concurrency_spin.setValue(self.runtime.max_concurrent())
            self._apply_network_mode_state("auto")

    def _toast(self, text: str, tone: str = "info") -> None:
        self.toast_requested.emit(text, tone)

    # ------------------------------------------------------------------ 网络自动配置

    def _apply_network_mode_state(self, mode: str) -> None:
        auto = mode != "manual"
        self.proxy_edit.setEnabled(not auto)
        self.concurrency_spin.setEnabled(not auto)
        if auto:
            info = self.runtime.network_info()
            proxy = str(info.get("proxy") or "")
            source = str(info.get("proxy_source") or "")
            conc_source = str(info.get("concurrency_source") or "")
            self.network_hint_label.setText(
                f"自动检测：代理 {proxy or '直连'}（{source}） · 并发 {info.get('max_concurrent')}（{conc_source}）"
                "；有特殊情况可切换手动配置覆盖"
            )
        else:
            self.network_hint_label.setText(
                "手动配置：可直接修改下方代理与并发；切换回自动配置会重新检测本机代理/系统代理/端口。"
            )

    def _on_network_mode_changed(self) -> None:
        mode = str(self.network_mode_combo.currentData() or "auto")
        if mode == "auto":
            detected = self.runtime.preview_network_detection()
            self.proxy_edit.setText(str(detected.get("proxy") or ""))
            self.concurrency_spin.setValue(max(1, min(16, int(detected.get("max_concurrent") or 2))))
            self.network_hint_label.setText(
                f"自动检测（未保存）：代理 {detected.get('proxy') or '直连'}"
                f"（{detected.get('proxy_source')}） · 并发 {detected.get('max_concurrent')}"
                f"（{detected.get('max_concurrent_source')}）"
            )
        else:
            self.network_hint_label.setText(
                "手动配置：可直接修改下方代理与并发；点击「保存网络与队列」生效。"
            )
        self.proxy_edit.setEnabled(mode == "manual")
        self.concurrency_spin.setEnabled(mode == "manual")

    def _on_redetect_network(self) -> None:
        detected = self.runtime.preview_network_detection()
        self.proxy_edit.setText(str(detected.get("proxy") or ""))
        self.concurrency_spin.setValue(max(1, min(16, int(detected.get("max_concurrent") or 2))))
        mode = str(self.network_mode_combo.currentData() or "auto")
        suffix = "" if mode == "auto" else "（当前为手动配置，点击保存后不会自动覆盖）"
        self.network_hint_label.setText(
            f"检测结果：代理 {detected.get('proxy') or '直连'}（{detected.get('proxy_source')}）"
            f" · 并发 {detected.get('max_concurrent')}（{detected.get('max_concurrent_source')}）{suffix}"
        )
        self._toast("已重新检测本机网络与代理", "info")

    # ------------------------------------------------------------------ B站扫码登录

    def _refresh_bili_account(self) -> None:
        account = self.runtime.bilibili_account() if hasattr(self.runtime, "bilibili_account") else None
        if isinstance(account, dict) and account.get("mid"):
            vip = f" · {account.get('vip_label')}" if account.get("vip_label") else ""
            text = f"已登录：{account.get('uname') or 'B站用户'}（UID {account.get('mid')}）{vip}"
            self.bili_account_label.setText(text)
            self.bili_logout_button.show()
        else:
            self.bili_account_label.setText("未登录：扫码后自动保存 Cookie，可下载高画质/会员内容")
            self.bili_logout_button.hide()

    def _open_bili_login(self) -> None:
        from ..dialogs.bilibili_login import BilibiliLoginDialog

        dialog = BilibiliLoginDialog(self.runtime, self)
        dialog.start()
        dialog.exec()
        self._load_settings()
        if self.runtime.bilibili_account():
            self._toast("B站账号已登录，高画质/会员内容可用", "success")

    def _on_bili_logout(self) -> None:
        try:
            self.runtime.bilibili_logout()
        except Exception as exc:  # noqa: BLE001
            self._toast(f"退出 B站登录失败：{exc}", "danger")
            return
        self._load_settings()
        self._toast("已退出 B站登录并清理本机 Cookie", "success")

    def _save_network(self) -> None:
        try:
            self.runtime.save_network_settings(
                proxy=self.proxy_edit.text().strip(),
                max_concurrent=int(self.concurrency_spin.value()),
                bilibili_cookies_file=self.bilibili_cookies_edit.text().strip(),
                cookies_file=self.cookies_edit.text().strip(),
                network_mode=str(self.network_mode_combo.currentData() or "auto"),
            )
        except Exception as exc:
            self._toast(f"保存网络设置失败：{exc}", "danger")
            return
        self._load_settings()
        self._toast("已保存网络与队列设置", "success")

    def _save_default_rules(self) -> None:
        try:
            rules = {
                "include_keywords": split_csv(self.default_include_edit.text()),
                "exclude_keywords": split_csv(self.default_exclude_edit.text()),
                "max_items_per_check": int(self.default_max_items_spin.value()),
            }
            self.runtime.save_default_rules(rules)
        except Exception as exc:
            self._toast(f"保存默认规则失败：{exc}", "danger")
            return
        self._toast("已保存默认规则", "success")

    def _open_dir(self, key: str) -> None:
        path = Path(self.path_values.get(key, ""))
        if not path:
            return
        if not path.exists():
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError:
                self._toast(f"目录不存在：{path}", "danger")
                return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # ------------------------------------------------------------------ 自检

    def _run_self_check(self) -> None:
        try:
            rows = self.runtime.backend_inventory()
        except Exception as exc:
            self._show_inventory_error(f"自检失败：{exc}")
            return
        self._show_inventory(rows)

    def _show_inventory_error(self, message: str) -> None:
        while self.inventory_layout.count():
            item = self.inventory_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.inventory_layout.addWidget(NoticeBar(message, "danger"))

    def _show_inventory(self, rows: list[dict]) -> None:
        while self.inventory_layout.count():
            item = self.inventory_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        seen: set[str] = set()
        for row in rows:
            name = str(row.get("name") or "")
            # 外部 RPC 探测结果与初始列表合并时去重（保留最新）
            key = name
            if key in seen:
                continue
            seen.add(key)
            item_row = QHBoxLayout()
            item_row.setSpacing(8)
            available = bool(row.get("available"))
            badge_tone = "success" if available else ""
            item_row.addWidget(StatusBadge(name, badge_tone))
            version = str(row.get("version") or "")
            detail = str(row.get("detail") or "")
            text = (f"{version} · " if version else "") + detail
            if not row.get("integrated", True):
                text += "  ·  后端未接入"
            label = make_label(text, "Hint" if not available else "CardMeta", wrap=True)
            item_row.addWidget(label, 1)
            holder = QWidget()
            holder.setLayout(item_row)
            self.inventory_layout.addWidget(holder)
