"""DSLB 播放器独立主题（深色 · 曜石 / 浅色 · 晨雾）。

播放器配色与主程序主题解耦：在播放器设置里切换并写入 player.json 的 player_theme。
- 深色：与主程序 0.23 曜石墨蓝阶层一致，低饱和长春花蓝强调，夜间观看不刺眼。
- 浅色：晨雾纸白 + 浅蓝等高线底纹、白色半透明面板、深色文字；视频画布仍保持近黑以保证画面判断。
所有 QSS 选择器都以 QDialog#mediaPlayerDialog 或 QWidget#playerSettingsRoot 限定，只覆盖播放器窗口与设置面板；
设置到窗口本身上时可覆盖 app 级 QSS（不依赖系统默认调色板）。
"""
from __future__ import annotations

from string import Template

from PySide6.QtGui import QColor, QPalette

PLAYER_THEMES = ("dark", "light")
PLAYER_THEME_LABELS = {"dark": "深色 · 曜石", "light": "浅色 · 晨雾"}

PLAYER_DARK: dict[str, str] = {
    # 0.47.0 黑色影院主题：纯黑/中性炭黑表面 + 中性灰白文字 + 保留柔蓝强调色（去掉原蓝灰底色）
    "mode": "dark",
    "dialog_bg": "#000000",
    "header_bg": "#060607",
    "header_border": "#1E1F22",
    "header_title": "#E8E9EC",
    "window_hover": "#1A1B1E",
    "window_pressed": "#2A2B2F",
    "border": "#26272B",
    "border_soft": "#18191C",
    "text": "#ECEDEF",
    "title": "#F7F7F8",
    "subtitle": "#A3A4A9",
    "muted": "#86878C",
    "eyebrow_bg": "#161719",
    "eyebrow_fg": "#D7D8DC",
    "eyebrow_border": "#303135",
    "badge_bg": "#0F1012",
    "badge_fg": "#D2D3D7",
    "badge_border": "#2D2E32",
    "stage_bg": "rgba(0, 0, 0, 0.96)",
    "audio_bg": "rgba(7, 7, 8, 0.96)",
    "controls_bg": "rgba(8, 8, 10, 0.94)",
    "fullscreen_bar_top": "#17181B",
    "fullscreen_bar_bottom": "#040405",
    "side_bg": "rgba(7, 7, 8, 0.95)",
    "accent": "#7A9BEF",
    "accent_hover": "#93B1FF",
    "accent_deep": "#587AD4",
    "accent_ink": "#0B1220",
    "icon": "#CECFD3",
    "icon_hover_bg": "#1E1F22",
    "icon_hover_border": "#3A3B40",
    "icon_pressed_bg": "#2B2C30",
    "icon_checked_bg": "#20304D",
    "icon_checked_border": "#7A9BEF",
    "icon_disabled": "#5B5C62",
    "combo_bg": "#121315",
    "combo_fg": "#ECEDEF",
    "combo_border": "#2F3034",
    "combo_hover_border": "#7A9BEF",
    "combo_view_bg": "#121315",
    "combo_view_sel": "#26354F",
    "combo_view_sel_fg": "#FFFFFF",
    "combo_disabled_bg": "#0A0A0C",
    "combo_disabled_fg": "#5D5E64",
    "combo_disabled_border": "#1F2023",
    "seek_groove": "#303135",
    "seek_active": "#7A9BEF",
    "seek_handle": "#F2F2F3",
    "seek_ring": "#F2F2F3",
    "seek_handle_hover": "#FFFFFF",
    "time": "#9B9CA1",
    "status": "#7F8085",
    "playlist_title": "#E8E8EB",
    "playlist_fg": "#BFBFC4",
    "playlist_hover_bg": "#1C1D20",
    "playlist_hover_fg": "#F4F4F5",
    "playlist_sel_bg": "#26354F",
    "playlist_sel_fg": "#FFFFFF",
    "playlist_sel_border": "#7A9BEF",
    # 0.47.0 播放列表浮层：半透明玻璃质感（容器层次由原生分层 alpha 叠加，这里控制描边/行/按钮）
    "playlist_panel_bg": "rgba(9, 10, 13, 0.94)",
    "playlist_panel_border": "rgba(255, 255, 255, 0.14)",
    "playlist_row_hover": "rgba(255, 255, 255, 0.07)",
    "playlist_row_selected": "rgba(122, 155, 239, 0.28)",
    "playlist_btn_bg": "rgba(255, 255, 255, 0.04)",
    "playlist_btn_border": "rgba(255, 255, 255, 0.14)",
    "playlist_btn_hover": "rgba(255, 255, 255, 0.11)",
    "side_btn_fg": "#BBBBC1",
    "side_btn_border": "#2F3034",
    "side_btn_hover_bg": "#202125",
    "side_btn_hover_fg": "#FFFFFF",
    "side_btn_hover_border": "#7A9BEF",
    "side_btn_pressed_bg": "#2B2C30",
    "osd_bg": "#111214",
    "osd_alpha": "240",
    "osd_border": "#3F4045",
    "osd_fg": "#F6F6F7",
    "panel_bg": "#0D0E10",
    "panel_border": "#2F3034",
    "settings_title": "#F4F4F5",
    "settings_hint": "#8F9095",
    "group_fg": "#B7C9FF",
    "group_border": "#7A9BEF",
    "row_fg": "#CFD0D4",
    "divider": "#26272B",
    "toggle_bg": "#17181B",
    "toggle_fg": "#8F9095",
    "toggle_border": "#2F3034",
    "toggle_hover_fg": "#ECEDEF",
    "toggle_hover_border": "#7A9BEF",
    "toggle_on_bg": "#22324D",
    "toggle_on_fg": "#F5F5F6",
    "toggle_on_border": "#7A9BEF",
    "ghost_bg": "transparent",
    "ghost_fg": "#B4B5BA",
    "ghost_border": "#2F3034",
    "ghost_hover_bg": "#1E1F22",
    "ghost_hover_fg": "#FFFFFF",
    "ghost_hover_border": "#7A9BEF",
    "ghost_pressed_bg": "#2B2C30",
    "primary_bg": "#7A9BEF",
    "primary_fg": "#0B1220",
    "primary_hover_bg": "#93B1FF",
    "primary_pressed_bg": "#587AD4",
    "primary_pressed_fg": "#0B1220",
    "shortcut_bg": "#121315",
    "shortcut_fg": "#DADBDE",
    "shortcut_border": "#303135",
    "shortcut_desc": "#AFAFB5",
    "scroll_handle": "#34353A",
    "scroll_handle_hover": "#7A9BEF",
    "window_border": "#34353A",
    "palette_button": "#1A1B1E",
    "palette_base": "#0A0A0C",
    "palette_alt": "#0E0F11",
    "music_table_bg": "rgba(8, 8, 10, 0.94)",
    "music_table_alt": "rgba(255, 255, 255, 0.024)",
    "music_header_bg": "rgba(26, 27, 30, 0.98)",
    "music_row_hover": "rgba(122, 155, 239, 0.12)",
    "music_row_sel": "#26354F",
    "music_row_sel_fg": "#FFFFFF",
    "music_grid": "#222327",
    "music_current": "#B4C9FF",
    "music_sidebar_title": "#B4C9FF",
    "music_hint": "#828389",
}


PLAYER_LIGHT: dict[str, str] = {
    "mode": "light",
    "dialog_bg": "#EDF2F9",
    "header_bg": "#F4F7FB",
    "header_border": "#C4D1E3",
    "header_title": "#0B1424",
    "window_hover": "#E1EBFF",
    "window_pressed": "#C7DAFA",
    "border": "#C4D1E3",
    "border_soft": "#DCE6F2",
    "text": "#1F2E45",
    "title": "#0B1424",
    "subtitle": "#5E6F87",
    "muted": "#64748B",
    "eyebrow_bg": "#E1EBFF",
    "eyebrow_fg": "#1D4ED8",
    "eyebrow_border": "#9BB9F0",
    "badge_bg": "#FFFFFF",
    "badge_fg": "#1D4ED8",
    "badge_border": "#B8CCE9",
    "stage_bg": "rgba(255, 255, 255, 0.90)",
    "audio_bg": "rgba(255, 255, 255, 0.94)",
    "controls_bg": "rgba(255, 255, 255, 0.92)",
    "fullscreen_bar_top": "#F7FAFF",
    "fullscreen_bar_bottom": "#DCE7F6",
    "side_bg": "rgba(255, 255, 255, 0.90)",
    "accent": "#2563EB",
    "accent_hover": "#3B82F6",
    "accent_deep": "#1D4ED8",
    "accent_ink": "#FFFFFF",
    "icon": "#1F2E45",
    "icon_hover_bg": "#E1EBFF",
    "icon_hover_border": "#9BB9F0",
    "icon_pressed_bg": "#C7DAFA",
    "icon_checked_bg": "#D7E6FF",
    "icon_checked_border": "#2563EB",
    "icon_disabled": "#95A5BA",
    "combo_bg": "#FFFFFF",
    "combo_fg": "#0B1424",
    "combo_border": "#C4D1E3",
    "combo_hover_border": "#2563EB",
    "combo_view_bg": "#FFFFFF",
    "combo_view_sel": "#2563EB",
    "combo_view_sel_fg": "#FFFFFF",
    "combo_disabled_bg": "#EEF2F7",
    "combo_disabled_fg": "#95A5BA",
    "combo_disabled_border": "#D6DEE9",
    "seek_groove": "#D5DFEC",
    "seek_active": "#2563EB",
    "seek_handle": "#2563EB",
    "seek_ring": "#2563EB",
    "seek_handle_hover": "#1D4ED8",
    "time": "#5E6F87",
    "status": "#64748B",
    "playlist_title": "#0B1424",
    "playlist_fg": "#1F2E45",
    "playlist_hover_bg": "#F2F7FF",
    "playlist_hover_fg": "#0B1424",
    "playlist_sel_bg": "#D7E6FF",
    "playlist_sel_fg": "#0B1424",
    "playlist_sel_border": "#2563EB",
    "playlist_panel_bg": "rgba(252, 253, 255, 0.94)",
    "playlist_panel_border": "rgba(15, 23, 42, 0.12)",
    "playlist_row_hover": "rgba(37, 99, 235, 0.07)",
    "playlist_row_selected": "rgba(37, 99, 235, 0.16)",
    "playlist_btn_bg": "rgba(255, 255, 255, 0.50)",
    "playlist_btn_border": "rgba(15, 23, 42, 0.14)",
    "playlist_btn_hover": "rgba(37, 99, 235, 0.10)",
    "side_btn_fg": "#334155",
    "side_btn_border": "#C4D1E3",
    "side_btn_hover_bg": "#E1EBFF",
    "side_btn_hover_fg": "#0B1424",
    "side_btn_hover_border": "#2563EB",
    "side_btn_pressed_bg": "#C7DAFA",
    "osd_bg": "#FAFCFF",
    "osd_alpha": "244",
    "osd_border": "#B9C8DD",
    "osd_fg": "#0B1424",
    "panel_bg": "#FFFFFF",
    "panel_border": "#C4D1E3",
    "settings_title": "#0B1424",
    "settings_hint": "#64748B",
    "group_fg": "#1D4ED8",
    "group_border": "#2563EB",
    "row_fg": "#1F2E45",
    "divider": "#DCE6F2",
    "toggle_bg": "#EEF2F7",
    "toggle_fg": "#5E6F87",
    "toggle_border": "#C4D1E3",
    "toggle_hover_fg": "#0B1424",
    "toggle_hover_border": "#2563EB",
    "toggle_on_bg": "#2563EB",
    "toggle_on_fg": "#FFFFFF",
    "toggle_on_border": "#2563EB",
    "ghost_bg": "transparent",
    "ghost_fg": "#334155",
    "ghost_border": "#C4D1E3",
    "ghost_hover_bg": "#E1EBFF",
    "ghost_hover_fg": "#0B1424",
    "ghost_hover_border": "#2563EB",
    "ghost_pressed_bg": "#C7DAFA",
    "primary_bg": "#2563EB",
    "primary_fg": "#FFFFFF",
    "primary_hover_bg": "#3B82F6",
    "primary_pressed_bg": "#1D4ED8",
    "primary_pressed_fg": "#FFFFFF",
    "shortcut_bg": "#F2F7FF",
    "shortcut_fg": "#1F2E45",
    "shortcut_border": "#C4D1E3",
    "shortcut_desc": "#334155",
    "scroll_handle": "#C4D1E3",
    "scroll_handle_hover": "#2563EB",
    "window_border": "#9FB6D6",
    "palette_button": "#FFFFFF",
    "palette_base": "#FFFFFF",
    "palette_alt": "#F2F7FF",
    "music_table_bg": "rgba(255, 255, 255, 0.93)",
    "music_table_alt": "rgba(237, 242, 249, 0.55)",
    "music_header_bg": "rgba(233, 240, 250, 0.96)",
    "music_row_hover": "rgba(37, 99, 235, 0.06)",
    "music_row_sel": "#D7E6FF",
    "music_row_sel_fg": "#0B1424",
    "music_grid": "#E6EEF7",
    "music_current": "#1D4ED8",
    "music_sidebar_title": "#1D4ED8",
    "music_hint": "#7B8CA2",
}

PLAYER_TOKEN_MAP = {"dark": PLAYER_DARK, "light": PLAYER_LIGHT}


def normalize_player_theme(mode: str | None) -> str:
    return mode if mode in PLAYER_TOKEN_MAP else "dark"


def player_tokens(mode: str | None = None) -> dict[str, str]:
    return PLAYER_TOKEN_MAP[normalize_player_theme(mode)]


_PLAYER_QSS = Template("""
/* ================= 播放器窗口 ================= */
QDialog#mediaPlayerDialog { background-color: $dialog_bg; }
QDialog#mediaPlayerDialog QLabel { color: $text; background: transparent; }
QDialog#mediaPlayerDialog QWidget#playerTop, QDialog#mediaPlayerDialog QWidget#playerContent,
QDialog#mediaPlayerDialog QWidget#playerBackdrop { background: transparent; }
QDialog#mediaPlayerDialog QLabel#playerEyebrow {
    background: $eyebrow_bg; color: $eyebrow_fg; border: 1px solid $eyebrow_border; border-radius: 3px;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 700; padding: 3px 9px;
}
QDialog#mediaPlayerDialog QLabel#playerBadge {
    background: $badge_bg; color: $badge_fg; border: 1px solid $badge_border; border-radius: 10px;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 600; padding: 2px 8px;
}
QDialog#mediaPlayerDialog QLabel#playerTitle { color: $title; font-size: 15px; font-weight: 700; }
QDialog#mediaPlayerDialog QLabel#playerSubtitle { color: $subtitle; font-size: 11px; }
QDialog#mediaPlayerDialog QStackedWidget#playerStage {
    background-color: $stage_bg; border: none; border-radius: 0px;
}
QDialog#mediaPlayerDialog QFrame#playerAudioPage { background-color: $audio_bg; border: none; }
QDialog#mediaPlayerDialog QLabel#playerCover { background: transparent; }
QDialog#mediaPlayerDialog QLabel#audioTrackTitle { color: $title; font-size: 18px; font-weight: 700; }
QDialog#mediaPlayerDialog QLabel#audioTrackArtist { color: $subtitle; font-size: 12px; }
QDialog#mediaPlayerDialog QFrame#playerControls {
    background-color: $controls_bg; border: none; border-radius: 10px;
}
QDialog#mediaPlayerDialog QFrame#playerFullscreenBar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 $fullscreen_bar_top, stop:1 $fullscreen_bar_bottom);
    border: none; border-top: 1px solid $border;
}
QDialog#mediaPlayerDialog QFrame#playerFullscreenBar QFrame#playerControls {
    background: transparent; border: none; border-radius: 0;
}
QDialog#mediaPlayerDialog QFrame#playerFullscreenBar QSlider#playerSeek { min-height: 16px; }
QDialog#mediaPlayerDialog QFrame#playerFullscreenBar QLabel#playerTime { font-size: 10px; }
QDialog#mediaPlayerDialog QFrame#playerFullscreenBar QLabel#playerStatus {
    color: $muted; font-size: 10px; padding: 0 14px 3px 14px;
}
QDialog#mediaPlayerDialog QPushButton#playerPlayBtn {
    background: $accent; color: $accent_ink; border: none; border-radius: 16px;
    font-size: 12px; font-weight: 800; padding: 0px;
}
QDialog#mediaPlayerDialog QPushButton#playerPlayBtn:hover { background: $accent_hover; color: $accent_ink; }
QDialog#mediaPlayerDialog QPushButton#playerPlayBtn:pressed { background: $accent_deep; color: $accent_ink; }
QDialog#mediaPlayerDialog QPushButton#playerIcoBtn {
    background: transparent; color: $icon; border: 1px solid transparent; border-radius: 8px;
    padding: 3px 5px; font-size: 11px; font-weight: 600;
}
QDialog#mediaPlayerDialog QPushButton#playerIcoBtn:hover {
    background: $icon_hover_bg; color: $text; border-color: $icon_hover_border;
}
QDialog#mediaPlayerDialog QPushButton#playerIcoBtn:pressed { background: $icon_pressed_bg; color: $text; }
QDialog#mediaPlayerDialog QPushButton#playerIcoBtn:checked {
    background: $icon_checked_bg; color: $text; border-color: $icon_checked_border;
}
QDialog#mediaPlayerDialog QPushButton#playerIcoBtn:disabled {
    background: transparent; color: $icon_disabled; border-color: transparent;
}
QDialog#mediaPlayerDialog QComboBox#playerSpeed {
    background: $combo_bg; color: $combo_fg; border: none; border-radius: 8px;
    padding: 2px 6px; min-width: 40px; font-size: 11px;
}
QDialog#mediaPlayerDialog QComboBox#playerSpeed:hover { border-color: $combo_hover_border; }
QDialog#mediaPlayerDialog QComboBox#playerSpeed:disabled {
    background: $combo_disabled_bg; color: $combo_disabled_fg; border-color: $combo_disabled_border;
}
QDialog#mediaPlayerDialog QSlider#playerSeek { min-height: 16px; }
QDialog#mediaPlayerDialog QSlider#playerSeek::groove:horizontal {
    height: 4px; background: $seek_groove; border-radius: 2px; margin: 0;
}
QDialog#mediaPlayerDialog QSlider#playerSeek::sub-page:horizontal {
    background: $seek_active; border-radius: 2px; height: 4px;
}
QDialog#mediaPlayerDialog QSlider#playerSeek::handle:horizontal {
    background: $seek_handle; border: none; width: 12px; height: 12px;
    margin: -4px 0; border-radius: 6px;
}
QDialog#mediaPlayerDialog QSlider#playerSeek::handle:horizontal:hover { background: $seek_handle_hover; }
QDialog#mediaPlayerDialog QSlider#playerVolume { min-height: 20px; }
QDialog#mediaPlayerDialog QSlider#playerVolume::groove:horizontal {
    height: 4px; background: $seek_groove; border-radius: 2px;
}
QDialog#mediaPlayerDialog QSlider#playerVolume::sub-page:horizontal {
    background: $seek_active; border-radius: 2px; height: 4px;
}
QDialog#mediaPlayerDialog QSlider#playerVolume::handle:horizontal {
    background: $seek_handle; border: none; width: 12px; height: 12px;
    margin: -4px 0; border-radius: 6px;
}
QDialog#mediaPlayerDialog QSlider#playerVolume::handle:horizontal:hover { background: $seek_handle_hover; }
QDialog#mediaPlayerDialog QLabel#playerTime {
    color: $time; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px;
}
QDialog#mediaPlayerDialog QLabel#playerStatus { color: $status; font-size: 10px; padding-left: 2px; padding-bottom: 4px; }
QDialog#mediaPlayerDialog QFrame#playerSide {
    background: $playlist_panel_bg; border: none; border-radius: 12px;
}
QDialog#mediaPlayerDialog QLabel#playerPlaylistTitle {
    color: $playlist_title; font-size: 13px; font-weight: 700; padding: 4px 4px 6px 9px;
    border-left: none;
}
QDialog#mediaPlayerDialog QListWidget#playerPlaylist {
    background: transparent; color: $playlist_fg; border: none; padding: 2px; outline: 0; font-size: 13px;
}
QDialog#mediaPlayerDialog QListWidget#playerPlaylist::item {
    color: $playlist_fg; padding: 9px 10px; margin: 2px 0; border-radius: 4px;
    border-left: 2px solid transparent;
}
QDialog#mediaPlayerDialog QListWidget#playerPlaylist::item:hover:!selected {
    background: $playlist_row_hover; color: $playlist_hover_fg;
}
QDialog#mediaPlayerDialog QListWidget#playerPlaylist::item:selected {
    background: $playlist_row_selected; color: $playlist_sel_fg; border-left: 2px solid $playlist_sel_border;
}
QDialog#mediaPlayerDialog QPushButton#playerSideBtn {
    background: $playlist_btn_bg; color: $side_btn_fg; border: 1px solid $playlist_btn_border; border-radius: 5px;
    padding: 4px 6px; font-size: 11px; font-weight: 600;
}
QDialog#mediaPlayerDialog QPushButton#playerSideBtn:hover {
    background: $playlist_btn_hover; color: $side_btn_hover_fg; border-color: $side_btn_hover_border;
}
QDialog#mediaPlayerDialog QPushButton#playerSideBtn:pressed { background: $side_btn_pressed_bg; color: $text; }
QDialog#mediaPlayerDialog QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QDialog#mediaPlayerDialog QScrollBar::handle:vertical { background: $scroll_handle; min-height: 26px; }
QDialog#mediaPlayerDialog QScrollBar::handle:vertical:hover { background: $scroll_handle_hover; }
QDialog#mediaPlayerDialog QScrollBar::add-line:vertical, QDialog#mediaPlayerDialog QScrollBar::sub-line:vertical { height: 0; }

/* ================= 播放器无边框标题栏 ================= */
QDialog#mediaPlayerDialog QFrame#dialogHeader {
    background-color: transparent; border-bottom: none;
}
QDialog#mediaPlayerDialog QWidget#dialogBody { background-color: transparent; }
QDialog#mediaPlayerDialog QLabel#dialogBrand {
    background-color: $accent; color: $accent_ink; border-radius: 3px;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 9px; font-weight: 800; padding: 1px;
}
QDialog#mediaPlayerDialog QLabel#dialogTitle {
    color: $header_title; font-size: 13px; font-weight: 600; background: transparent;
}
QDialog#mediaPlayerDialog QPushButton#windowButton, QDialog#mediaPlayerDialog QPushButton#windowCloseButton {
    background: transparent; border: none; border-radius: 0px; padding: 0px;
}
QDialog#mediaPlayerDialog QPushButton#windowButton:hover,
QDialog#mediaPlayerDialog QPushButton#windowCloseButton:hover { background: $window_hover; border: none; }
QDialog#mediaPlayerDialog QPushButton#windowButton:pressed,
QDialog#mediaPlayerDialog QPushButton#windowCloseButton:pressed { background: $window_pressed; border: none; }

/* ================= 播放器设置面板（独立 Qt.Popup） ================= */
QWidget#playerSettingsRoot { background: transparent; }
QWidget#playerSettingsRoot QFrame#playerSettingsPanel {
    background-color: $panel_bg; border: 1px solid $panel_border; border-radius: 8px;
}
QWidget#playerSettingsRoot QLabel { color: $text; background: transparent; }
QWidget#playerSettingsRoot QLabel#settingsTitle {
    color: $settings_title; font-size: 15px; font-weight: 700; background: transparent;
}
QWidget#playerSettingsRoot QLabel#settingsHint {
    color: $settings_hint; font-size: 11px; background: transparent;
}
QWidget#playerSettingsRoot QLabel#settingsGroup {
    color: $group_fg; font-size: 11px; font-weight: 700; padding: 2px 0 2px 8px;
    border-left: 3px solid $group_border; background: transparent;
}
QWidget#playerSettingsRoot QLabel#settingsRow {
    color: $row_fg; font-size: 12px; background: transparent;
}
QWidget#playerSettingsRoot QFrame#settingsDivider { background-color: $divider; border: none; }
QWidget#playerSettingsRoot QComboBox#playerSettingsCombo {
    background-color: $combo_bg; color: $combo_fg; border: 1px solid $combo_border; border-radius: 4px;
    padding: 4px 8px; font-size: 12px; min-height: 20px;
}
QWidget#playerSettingsRoot QComboBox#playerSettingsCombo:hover { border-color: $combo_hover_border; }
QWidget#playerSettingsRoot QComboBox#playerSettingsCombo:disabled {
    color: $combo_disabled_fg; background-color: $combo_disabled_bg; border-color: $combo_disabled_border;
}
QWidget#playerSettingsRoot QComboBox#playerSettingsCombo::drop-down { border: none; width: 18px; }
QWidget#playerSettingsRoot QPushButton#playerSettingsToggle {
    background-color: $toggle_bg; color: $toggle_fg; border: 1px solid $toggle_border; border-radius: 13px;
    font-size: 11px; font-weight: 700; padding: 2px 8px;
}
QWidget#playerSettingsRoot QPushButton#playerSettingsToggle:hover {
    border-color: $toggle_hover_border; color: $toggle_hover_fg;
}
QWidget#playerSettingsRoot QPushButton#playerSettingsToggle:checked {
    background-color: $toggle_on_bg; color: $toggle_on_fg; border-color: $toggle_on_border;
}
QWidget#playerSettingsRoot QPushButton#settingsGhostBtn {
    background: $ghost_bg; color: $ghost_fg; border: 1px solid $ghost_border; border-radius: 4px;
    padding: 6px 12px; font-size: 12px; font-weight: 600;
}
QWidget#playerSettingsRoot QPushButton#settingsGhostBtn:hover {
    background-color: $ghost_hover_bg; color: $ghost_hover_fg; border-color: $ghost_hover_border;
}
QWidget#playerSettingsRoot QPushButton#settingsGhostBtn:pressed { background-color: $ghost_pressed_bg; }
QWidget#playerSettingsRoot QPushButton#settingsPrimaryBtn {
    background-color: $primary_bg; color: $primary_fg; border: none; border-radius: 4px;
    padding: 6px 16px; font-size: 12px; font-weight: 800;
}
QWidget#playerSettingsRoot QPushButton#settingsPrimaryBtn:hover { background-color: $primary_hover_bg; }
QWidget#playerSettingsRoot QPushButton#settingsPrimaryBtn:pressed {
    background-color: $primary_pressed_bg; color: $primary_pressed_fg;
}
QWidget#playerSettingsRoot QLabel#shortcutKey {
    color: $shortcut_fg; background-color: $shortcut_bg; border: 1px solid $shortcut_border; border-radius: 4px;
    padding: 2px 7px; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 600;
}
QWidget#playerSettingsRoot QLabel#shortcutDesc { color: $shortcut_desc; font-size: 11px; background: transparent; }
""")


def build_player_qss(mode: str | None = None) -> str:
    return _PLAYER_QSS.substitute(PLAYER_TOKEN_MAP[normalize_player_theme(mode)])


def build_music_qss(mode: str | None = None) -> str:
    """独立音乐播放器（iTunes 式布局）本地样式，只作用于 QDialog#musicPlayerDialog 及其子控件。"""
    return _MUSIC_QSS.substitute(PLAYER_TOKEN_MAP[normalize_player_theme(mode)])


_MUSIC_QSS = Template("""
QDialog#musicPlayerDialog { background-color: $dialog_bg; }
QDialog#musicPlayerDialog QLabel { color: $text; background: transparent; }
QDialog#musicPlayerDialog QWidget#musicContent { background: transparent; }
QDialog#musicPlayerDialog QFrame#dialogHeader { background-color: $header_bg; border-bottom: 1px solid $header_border; }
QDialog#musicPlayerDialog QLabel#dialogBrand {
    background-color: $accent; color: $accent_ink; border-radius: 3px;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 9px; font-weight: 800; padding: 1px;
}
QDialog#musicPlayerDialog QLabel#dialogTitle { color: $header_title; font-size: 13px; font-weight: 600; }
QDialog#musicPlayerDialog QPushButton#windowButton, QDialog#musicPlayerDialog QPushButton#windowCloseButton {
    background: transparent; border: none; border-radius: 0px; padding: 0px;
}
QDialog#musicPlayerDialog QPushButton#windowButton:hover,
QDialog#musicPlayerDialog QPushButton#windowCloseButton:hover { background: $window_hover; border: none; }
QDialog#musicPlayerDialog QPushButton#windowButton:pressed,
QDialog#musicPlayerDialog QPushButton#windowCloseButton:pressed { background: $window_pressed; border: none; }

QFrame#musicSidebar { background: $side_bg; border: 1px solid $border; border-radius: 10px; }
QLabel#musicSidebarTitle { color: $music_sidebar_title; font-size: 11px; font-weight: 700; padding-left: 2px; }
QLabel#musicSection {
    color: $group_fg; font-size: 11px; font-weight: 700; padding: 2px 0 2px 8px;
    border-left: 3px solid $group_border;
}
QLabel#musicAlbumTitleSide { color: $title; font-size: 16px; font-weight: 800; }
QLabel#musicAlbumArtistSide { color: $subtitle; font-size: 12px; }
QLabel#musicAlbumMetaSide { color: $muted; font-size: 11px; }
QLabel#musicHint { color: $music_hint; font-size: 11px; }
QFrame#musicSideDivider { background-color: $divider; border: none; }
QPushButton#musicNavBtn {
    background: transparent; color: $playlist_fg; border: 1px solid transparent; border-radius: 6px;
    text-align: left; padding: 8px 10px; font-size: 12px; font-weight: 600;
}
QPushButton#musicNavBtn:hover { background: $playlist_hover_bg; color: $playlist_hover_fg; }
QPushButton#musicNavBtn:checked {
    background: $playlist_sel_bg; color: $playlist_sel_fg; border-left: 2px solid $accent;
}
QPushButton#musicSideBtn {
    background: transparent; color: $side_btn_fg; border: 1px solid $side_btn_border; border-radius: 6px;
    padding: 6px 10px; font-size: 11px; font-weight: 600;
}
QPushButton#musicSideBtn:hover { background: $side_btn_hover_bg; color: $side_btn_hover_fg; border-color: $side_btn_hover_border; }
QPushButton#musicSideBtn:pressed { background: $side_btn_pressed_bg; color: $text; }

QFrame#musicHero { background: $controls_bg; border: 1px solid $border; border-radius: 10px; }
QLabel#musicCover { background: transparent; border: none; }
QLabel#musicEyebrow { color: $group_fg; font-size: 10px; font-weight: 700; }
QLabel#musicNowTitle { color: $title; font-size: 23px; font-weight: 800; }
QLabel#musicNowArtist { color: $subtitle; font-size: 13px; font-weight: 600; }
QLabel#musicNowAlbum { color: $muted; font-size: 11px; }
QLabel#musicTime { color: $time; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 11px; }
QPushButton#musicTransport {
    background: transparent; color: $icon; border: 1px solid transparent; border-radius: 19px; padding: 0px;
}
QPushButton#musicTransport:hover { background: $icon_hover_bg; border-color: $icon_hover_border; }
QPushButton#musicTransport:pressed { background: $icon_pressed_bg; }
QPushButton#musicTransport:checked { background: $icon_checked_bg; border-color: $icon_checked_border; }
QPushButton#musicTransport:disabled { color: $icon_disabled; background: transparent; border-color: transparent; }
QPushButton#musicPlayBtn { background: $accent; color: $accent_ink; border: none; border-radius: 24px; }
QPushButton#musicPlayBtn:hover { background: $accent_hover; }
QPushButton#musicPlayBtn:pressed { background: $accent_deep; }
QPushButton#musicPlayBtn:disabled { background: $combo_disabled_bg; color: $icon_disabled; }

QDialog#musicPlayerDialog QSlider#musicSeek { min-height: 24px; }
QDialog#musicPlayerDialog QSlider#musicSeek::groove:horizontal {
    height: 4px; background: $seek_groove; border-radius: 2px; margin: 0;
}
QDialog#musicPlayerDialog QSlider#musicSeek::sub-page:horizontal {
    background: $seek_active; border-radius: 2px; height: 4px;
}
QDialog#musicPlayerDialog QSlider#musicSeek::handle:horizontal {
    background: $seek_handle; border: none; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px;
}
QDialog#musicPlayerDialog QSlider#musicSeek::handle:horizontal:hover { background: $seek_handle_hover; }
QDialog#musicPlayerDialog QSlider#musicVolume { min-height: 24px; }
QDialog#musicPlayerDialog QSlider#musicVolume::groove:horizontal {
    height: 4px; background: $seek_groove; border-radius: 2px;
}
QDialog#musicPlayerDialog QSlider#musicVolume::sub-page:horizontal {
    background: $seek_active; border-radius: 2px; height: 4px;
}
QDialog#musicPlayerDialog QSlider#musicVolume::handle:horizontal {
    background: $seek_handle; border: none; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px;
}
QDialog#musicPlayerDialog QSlider#musicVolume::handle:horizontal:hover { background: $seek_handle_hover; }

QDialog#musicPlayerDialog QTableWidget#musicTrackTable {
    background-color: $music_table_bg; alternate-background-color: $music_table_alt;
    color: $text; border: 1px solid $border; border-radius: 8px; gridline-color: $music_grid;
    outline: 0; font-size: 13px;
    selection-background-color: $music_row_sel; selection-color: $music_row_sel_fg;
}
QDialog#musicPlayerDialog QTableWidget#musicTrackTable::item { padding: 0px 8px; border-bottom: 1px solid $music_grid; }
QDialog#musicPlayerDialog QTableWidget#musicTrackTable::item:selected {
    background: $music_row_sel; color: $music_row_sel_fg;
}
QDialog#musicPlayerDialog QHeaderView::section {
    background-color: $music_header_bg; color: $subtitle; border: none; border-bottom: 1px solid $border;
    padding: 9px 10px; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 11px; font-weight: 600;
}
QDialog#musicPlayerDialog QTableCornerButton::section { background-color: $music_header_bg; border: none; }
QDialog#musicPlayerDialog QAbstractScrollArea { background: transparent; }
QDialog#musicPlayerDialog QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QDialog#musicPlayerDialog QScrollBar::handle:vertical { background: $scroll_handle; min-height: 26px; border-radius: 4px; }
QDialog#musicPlayerDialog QScrollBar::handle:vertical:hover { background: $scroll_handle_hover; }
QDialog#musicPlayerDialog QScrollBar::add-line:vertical, QDialog#musicPlayerDialog QScrollBar::sub-line:vertical { height: 0; }
QDialog#musicPlayerDialog QScrollBar:horizontal { background: transparent; height: 8px; margin: 2px; }
QDialog#musicPlayerDialog QScrollBar::handle:horizontal { background: $scroll_handle; min-width: 26px; border-radius: 4px; }
QDialog#musicPlayerDialog QScrollBar::add-line:horizontal, QDialog#musicPlayerDialog QScrollBar::sub-line:horizontal { width: 0; }
QLabel#musicStatus { color: $status; font-size: 11px; }
""")


def build_player_combo_view_qss(mode: str | None = None) -> str:
    """下拉列表是独立弹出 view，单独设它自己的 stylesheet 才不会被 app 级播放器深色规则覆盖。"""
    t = PLAYER_TOKEN_MAP[normalize_player_theme(mode)]
    return (
        "QAbstractItemView { background-color: %s; color: %s; border: 1px solid %s; outline: 0; "
        "selection-background-color: %s; selection-color: %s; }"
        % (t["combo_view_bg"], t["combo_fg"], t["combo_border"], t["combo_view_sel"], t["combo_view_sel_fg"])
    )


def build_player_palette(mode: str | None = None) -> QPalette:
    t = PLAYER_TOKEN_MAP[normalize_player_theme(mode)]
    pal = QPalette()
    R = QPalette.ColorRole
    colors = {
        R.Window: t["panel_bg"],
        R.WindowText: t["text"],
        R.Base: t["palette_base"],
        R.AlternateBase: t["palette_alt"],
        R.Text: t["text"],
        R.Button: t["palette_button"],
        R.ButtonText: t["text"],
        R.Highlight: t["accent"],
        R.HighlightedText: t["accent_ink"],
        R.PlaceholderText: t["muted"],
        R.Link: t["accent"],
        R.ToolTipBase: t["panel_bg"],
        R.ToolTipText: t["text"],
    }
    for role, color in colors.items():
        pal.setColor(role, QColor(color))
    for role in (R.WindowText, R.Text, R.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(t["icon_disabled"]))
    return pal
