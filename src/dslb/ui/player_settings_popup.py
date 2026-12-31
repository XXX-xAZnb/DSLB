"""播放器的小设置面板：从控制条齿轮按钮弹出，深色玻璃风，选项即时应用并自动保存。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from dataclasses import replace

from ..core.player_prefs import PlayerPrefs, with_video_defaults_reset
from .player_theme import (
    PLAYER_THEME_LABELS,
    PLAYER_THEMES,
    build_player_combo_view_qss,
    build_player_palette,
    build_player_qss,
    normalize_player_theme,
)

_HDR_OPTIONS = (
    ("自动（HDR 输出 / BT.2390）", False),
    ("强制直通 HDR10（需系统 HDR）", True),
)
_ASPECT_OPTIONS = (
    ("适应窗口（留黑边）", "fit"),
    ("铺满裁切", "fill"),
)
_SUB_SIZE_OPTIONS = (("小", 36.0), ("标准", 55.0), ("大", 68.0), ("特大", 80.0))
_SUB_BORDER_OPTIONS = (("无描边", 0.0), ("细", 2.0), ("标准", 3.0), ("粗", 5.0))
_SUB_POS_OPTIONS = (("贴近底部", 100), ("略高", 94), ("更高", 88))
_PLAYER_THEME_OPTIONS = (
    (f"{PLAYER_THEME_LABELS['dark']}（夜览）", "dark"),
    (f"{PLAYER_THEME_LABELS['light']}（日间）", "light"),
)


class PlayerSettingsPopup(QWidget):
    """齿轮设置面板：画面 / 字幕 / 播放行为；任何改动 emit prefs_changed(PlayerPrefs)。"""

    prefs_changed = Signal(object)
    closed = Signal()

    def __init__(self, prefs: PlayerPrefs, *, mpv_supported: bool = True, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("playerSettingsRoot")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._updating = False
        self._mpv_supported = bool(mpv_supported)
        self._closing = False
        self._theme_mode = normalize_player_theme(prefs.player_theme)
        self._base_prefs = prefs
        self.setFixedWidth(368)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.panel = QFrame(self)
        self.panel.setObjectName("playerSettingsPanel")
        outer.addWidget(self.panel)
        lay = QVBoxLayout(self.panel)
        lay.setContentsMargins(16, 14, 16, 13)
        lay.setSpacing(7)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("播放器设置", self.panel)
        title.setObjectName("settingsTitle")
        head.addWidget(title)
        head.addStretch(1)
        hint = QLabel("即时生效 · 自动保存", self.panel)
        hint.setObjectName("settingsHint")
        head.addWidget(hint)
        lay.addLayout(head)
        lay.addWidget(self._divider())

        # ---------------- 外观（播放器独立配色，跟随 player.json，不影响主程序主题）
        lay.addWidget(self._group("外观"))
        self.combo_theme = self._combo_row(lay, "播放器配色", _PLAYER_THEME_OPTIONS)

        # ---------------- 画面
        lay.addWidget(self._divider())
        lay.addWidget(self._group("画面"))
        self.combo_hdr = self._combo_row(lay, "HDR 模式", _HDR_OPTIONS)
        self.combo_aspect = self._combo_row(lay, "画面比例", _ASPECT_OPTIONS)

        # ---------------- 字幕
        lay.addWidget(self._divider())
        lay.addWidget(self._group("字幕"))
        self.combo_sub_size = self._combo_row(lay, "字号", _SUB_SIZE_OPTIONS)
        self.combo_sub_border = self._combo_row(lay, "描边", _SUB_BORDER_OPTIONS)
        self.combo_sub_pos = self._combo_row(lay, "位置", _SUB_POS_OPTIONS)
        self.sub_hint = QLabel("字幕样式仅对 libmpv 内核生效", self.panel)
        self.sub_hint.setObjectName("settingsHint")
        lay.addWidget(self.sub_hint)

        # ---------------- 播放
        lay.addWidget(self._divider())
        lay.addWidget(self._group("播放"))
        self.toggle_auto_next = self._toggle_row(lay, "播完自动播放下一项")
        self.toggle_resume = self._toggle_row(lay, "打开时继续上次播放进度")

        # ---------------- 快捷键速查
        lay.addWidget(self._divider())
        lay.addWidget(self._group("快捷键"))
        self.shortcut_rows: list[tuple[str, str]] = []
        shortcut_box = QVBoxLayout()
        shortcut_box.setContentsMargins(0, 0, 0, 0)
        shortcut_box.setSpacing(3)
        for keys, desc in (
            ("空格 / K", "播放 / 暂停"),
            ("← / →", "快退 / 快进 5 秒"),
            ("↑ / ↓", "音量 ±5%"),
            ("M", "静音 / 取消静音"),
            ("F / F11 / Esc", "全屏 / 退出全屏 / 关闭"),
            ("[ / ]", "减速 / 加速"),
            ("PageUp / PageDown", "上一项 / 下一项"),
            ("单击 / 双击画面", "播放暂停 / 全屏"),
        ):
            self._shortcut_row(shortcut_box, keys, desc)
        lay.addLayout(shortcut_box)

        lay.addWidget(self._divider())
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.btn_reset = QPushButton("恢复默认", self.panel)
        self.btn_reset.setObjectName("settingsGhostBtn")
        self.btn_reset.setAutoDefault(False)
        self.btn_reset.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_reset.clicked.connect(self._reset_defaults)
        foot.addWidget(self.btn_reset)
        foot.addStretch(1)
        self.btn_done = QPushButton("完成", self.panel)
        self.btn_done.setObjectName("settingsPrimaryBtn")
        self.btn_done.setAutoDefault(False)
        self.btn_done.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_done.clicked.connect(self.close)
        foot.addWidget(self.btn_done)
        lay.addLayout(foot)

        for combo in (self.combo_hdr, self.combo_aspect, self.combo_sub_size, self.combo_sub_border, self.combo_sub_pos):
            combo.currentIndexChanged.connect(self._emit_changed)
        self.combo_theme.currentIndexChanged.connect(self._on_theme_changed)
        for btn in (self.toggle_auto_next, self.toggle_resume):
            btn.toggled.connect(self._on_toggle)
        self._set_mpv_enabled(self._mpv_supported)
        self.set_prefs(prefs)

    # ----------------------------------------------------------- builders
    def _divider(self) -> QFrame:
        line = QFrame(self.panel)
        line.setObjectName("settingsDivider")
        line.setFixedHeight(1)
        return line

    def _group(self, text: str) -> QLabel:
        lab = QLabel(text, self.panel)
        lab.setObjectName("settingsGroup")
        return lab

    def _combo_row(self, lay: QVBoxLayout, label: str, options) -> QComboBox:
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel(label, self.panel)
        lab.setObjectName("settingsRow")
        row.addWidget(lab)
        row.addStretch(1)
        combo = QComboBox(self.panel)
        combo.setObjectName("playerSettingsCombo")
        combo.setMinimumWidth(190)
        combo.setMaxVisibleItems(8)
        combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for text, data in options:
            combo.addItem(text, data)
        combo.setProperty("settingsLabel", label)
        row.addWidget(combo)
        lay.addLayout(row)
        return combo

    def _toggle_row(self, lay: QVBoxLayout, label: str) -> QPushButton:
        row = QHBoxLayout()
        row.setSpacing(8)
        lab = QLabel(label, self.panel)
        lab.setObjectName("settingsRow")
        row.addWidget(lab)
        row.addStretch(1)
        btn = QPushButton("关", self.panel)
        btn.setObjectName("playerSettingsToggle")
        btn.setCheckable(True)
        btn.setFixedSize(48, 26)
        btn.setAutoDefault(False)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(btn)
        lay.addLayout(row)
        return btn

    def _shortcut_row(self, lay: QVBoxLayout, keys: str, desc: str) -> None:
        self.shortcut_rows.append((keys, desc))
        row = QHBoxLayout()
        row.setSpacing(8)
        key_lab = QLabel(keys, self.panel)
        key_lab.setObjectName("shortcutKey")
        key_lab.setMinimumWidth(138)
        key_lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        desc_lab = QLabel(desc, self.panel)
        desc_lab.setObjectName("shortcutDesc")
        desc_lab.setWordWrap(False)
        row.addWidget(key_lab)
        row.addWidget(desc_lab, 1)
        lay.addLayout(row)

    # ----------------------------------------------------------- behavior
    def _set_mpv_enabled(self, enabled: bool) -> None:
        for combo in (self.combo_hdr, self.combo_aspect, self.combo_sub_size, self.combo_sub_border, self.combo_sub_pos):
            combo.setEnabled(bool(enabled))
            if not enabled:
                combo.setToolTip("需要 libmpv 内核（当前为 QtMultimedia 回退）")
        self.sub_hint.setVisible(not enabled)
        if not enabled:
            self.sub_hint.setText("HDR / 画面比例 / 字幕样式需 libmpv 内核；播放行为设置仍然有效")

    @property
    def theme_mode(self) -> str:
        return self._theme_mode

    def apply_theme(self, mode: str | None = None) -> None:
        """即时切换设置面板本身的外观（不触发 prefs_changed，由调用方或组合框信号负责）。"""
        mode = normalize_player_theme(mode)
        self._theme_mode = mode
        self.setPalette(build_player_palette(mode))
        self.setStyleSheet(build_player_qss(mode))
        view_qss = build_player_combo_view_qss(mode)
        for combo in (
            self.combo_theme, self.combo_hdr, self.combo_aspect,
            self.combo_sub_size, self.combo_sub_border, self.combo_sub_pos,
        ):
            try:
                combo.view().setStyleSheet(view_qss)
            except Exception:
                pass
        self.update()

    def _on_theme_changed(self, *_args) -> None:
        if self._updating:
            return
        mode = normalize_player_theme(str(self.combo_theme.currentData() or "dark"))
        self.apply_theme(mode)
        self._emit_changed()

    def set_prefs(self, prefs: PlayerPrefs) -> None:
        self._base_prefs = prefs
        self._updating = True
        try:
            for combo, value in (
                (self.combo_theme, normalize_player_theme(prefs.player_theme)),
                (self.combo_hdr, bool(prefs.hdr_force)),
                (self.combo_aspect, prefs.aspect),
                (self.combo_sub_size, float(prefs.sub_font_size)),
                (self.combo_sub_border, float(prefs.sub_border_size)),
                (self.combo_sub_pos, int(prefs.sub_pos)),
            ):
                combo.blockSignals(True)
                idx = -1
                for i in range(combo.count()):
                    data = combo.itemData(i)
                    if isinstance(data, bool):
                        match = data == value
                    elif isinstance(data, float):
                        match = isinstance(value, (int, float)) and abs(float(data) - float(value)) < 0.01
                    else:
                        match = data == value
                    if match:
                        idx = i
                        break
                combo.setCurrentIndex(max(0, idx))
                combo.blockSignals(False)
            for btn, checked in ((self.toggle_auto_next, bool(prefs.auto_next)), (self.toggle_resume, bool(prefs.resume_progress))):
                btn.blockSignals(True)
                btn.setChecked(checked)
                btn.setText("开" if checked else "关")
                btn.blockSignals(False)
        finally:
            self._updating = False
        self.apply_theme(prefs.player_theme)

    def current_prefs(self) -> PlayerPrefs:
        # 只改面板里展示的视频/播放行为字段；音量、速度、音乐 EQ/模式/界面收纳等原样保留。
        return replace(
            self._base_prefs,
            hdr_force=bool(self.combo_hdr.currentData()),
            aspect=str(self.combo_aspect.currentData() or "fit"),
            sub_font_size=float(self.combo_sub_size.currentData()),
            sub_border_size=float(self.combo_sub_border.currentData()),
            sub_pos=int(self.combo_sub_pos.currentData()),
            auto_next=bool(self.toggle_auto_next.isChecked()),
            resume_progress=bool(self.toggle_resume.isChecked()),
            player_theme=normalize_player_theme(str(self.combo_theme.currentData() or "dark")),
        )

    def _emit_changed(self, *_args) -> None:
        if self._updating:
            return
        self.prefs_changed.emit(self.current_prefs())

    def _on_toggle(self, checked: bool) -> None:
        btn = self.sender()
        if isinstance(btn, QPushButton):
            btn.setText("开" if checked else "关")
        self._emit_changed()

    def _reset_defaults(self) -> None:
        defaults = with_video_defaults_reset(self._base_prefs)
        self.set_prefs(defaults)
        self.prefs_changed.emit(defaults)

    def show_above(self, anchor: QWidget) -> None:
        self.adjustSize()
        anchor_global = anchor.mapToGlobal(QPoint(0, 0))
        screen = QGuiApplication.screenAt(anchor_global) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = anchor_global.x() + anchor.width() - self.width()
            y = anchor_global.y() - self.height() - 8
            if y < avail.top() + 8:
                y = anchor_global.y() + anchor.height() + 8
            x = max(avail.left() + 8, min(x, avail.right() - self.width() - 7))
            y = max(avail.top() + 8, min(y, avail.bottom() - self.height() - 7))
            self.move(x, y)
        else:
            self.move(anchor_global.x(), max(0, anchor_global.y() - self.height() - 8))
        self.show()
        self.raise_()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.close()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        if not self._closing:
            self._closing = True
            self.closed.emit()
