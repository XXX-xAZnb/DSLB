"""DSLB-Downloader UI 主题：Windows 11 / WinUI Fluent。

- 语义色板与字阶参考用户提供的 WPF UI 4.3.0（MIT）Light/Dark 资源：
  背景 #F3F3F3 / #202020、卡片层级、Segoe UI Variable 字阶、4px 控件圆角、8px 卡片圆角；
- 左侧 Fluent NavigationView（图标 + 选中指示条），内容区 Mica 风格柔和层叠底；
- 图标使用 Microsoft Fluent UI System Icons（MIT，字体位于 ui/assets/fluent-icons/）。
"""
from __future__ import annotations

from typing import Any

LIGHT: dict[str, Any] = {
    "mode": "light",
    # 0.51.0 Apple 风格白蓝，与 DSLB 主程序一致
    "base": "#F4F7FB",
    "paper": "#FFFFFF",
    "card": "#FFFFFF",
    "panel_soft": "#EEF3FB",
    "ink": "#111827",
    "ink_2": "#374151",
    "muted": "#6B7280",
    "hair": "#DCE5F2",
    "hair_soft": "#EAF0F8",
    "accent": "#0071E3",
    "accent_hover": "#0A84FF",
    "accent_deep": "#005BB5",
    "accent_soft": "#E8F3FF",
    "accent_line": "#9CC9FF",
    "accent_ink": "#FFFFFF",
    "selection": "#D9EBFF",
    "input_bg": "#FFFFFF",
    "hover_bg": "rgba(10, 132, 255, 0.06)",
    "danger": "#D92D20",
    "danger_hover": "#B42318",
    "danger_soft": "#FDECEA",
    "success": "#1A7F37",
    "success_soft": "#E6F4EA",
    "warning": "#9A6700",
    "warning_soft": "#FFF4D6",
    "sidebar_bg": "#F2F5FB",
    "sidebar_bg2": "#EAF0FA",
    "sidebar_hover": "#E3EBF8",
    "sidebar_selected": "#E8F3FF",
    "sidebar_line": "#D7E1F0",
    "sidebar_text": "#1F2937",
    "sidebar_muted": "#6B7280",
    "sidebar_stat": "#0071E3",
    "sidebar_accent": "#0071E3",
    "mica_tint": "#F8FAFE",
    "mica_bottom": "#F1F5FB",
    "contour": "#E4EDF9",
    "contour_major": "#D5E3F7",
    "tooltip_bg": "#1F2937",
    "tooltip_fg": "#FFFFFF",
    "overlay": "rgba(0, 0, 0, 0.32)",
    "scrollbar": "#C9D6E8",
}

DARK: dict[str, Any] = {
    "mode": "dark",
    # 0.51.0 黑曜石黑紫，与 DSLB 主程序一致
    "base": "#0B0912",
    "paper": "#12101B",
    "card": "#171322",
    "panel_soft": "#1E1A2B",
    "ink": "#F5F2FB",
    "ink_2": "#D6D0E6",
    "muted": "#A69DB8",
    "hair": "#322B44",
    "hair_soft": "#262033",
    "accent": "#A78BFA",
    "accent_hover": "#BBA4FF",
    "accent_deep": "#8B6FF0",
    "accent_soft": "#2B2342",
    "accent_line": "#4A3C72",
    "accent_ink": "#120C22",
    "selection": "#3A2E5C",
    "input_bg": "#14101F",
    "hover_bg": "rgba(167, 139, 250, 0.12)",
    "danger": "#FF8A9A",
    "danger_hover": "#FFB3BF",
    "danger_soft": "#3A2430",
    "success": "#6DD58C",
    "success_soft": "#1E3227",
    "warning": "#E8B45C",
    "warning_soft": "#3D3320",
    "sidebar_bg": "#08060D",
    "sidebar_bg2": "#100C1A",
    "sidebar_hover": "#1D1729",
    "sidebar_selected": "#2B2342",
    "sidebar_line": "#2A223A",
    "sidebar_text": "#E6E0F4",
    "sidebar_muted": "#9A90AE",
    "sidebar_stat": "#C4B0FF",
    "sidebar_accent": "#A78BFA",
    "mica_tint": "#14101F",
    "mica_bottom": "#0D0A15",
    "contour": "#241D35",
    "contour_major": "#312647",
    "tooltip_bg": "#2B2340",
    "tooltip_fg": "#F7F4FC",
    "overlay": "rgba(0, 0, 0, 0.50)",
    "scrollbar": "#4A3C72",
}

THEMES: dict[str, dict[str, Any]] = {"light": LIGHT, "dark": DARK}


def _mix_hex(a: str, b: str, t: float) -> str:
    a = str(a).lstrip("#")
    b = str(b).lstrip("#")
    if len(a) == 3:
        a = "".join(ch * 2 for ch in a)
    if len(b) == 3:
        b = "".join(ch * 2 for ch in b)
    t = max(0.0, min(1.0, float(t)))
    return "#%02X%02X%02X" % tuple(
        round(int(a[i:i + 2], 16) + (int(b[i:i + 2], 16) - int(a[i:i + 2], 16)) * t)
        for i in (0, 2, 4)
    )


def _adapt_app_theme(t: dict[str, Any]) -> dict[str, Any]:
    """把主程序主题 token 映射到下载器语义 token，使下载订阅页跟随系统主题配色。"""
    dark = str(t.get("mode") or "light") == "dark"
    danger = t["danger"]
    success = "#6DD58C" if dark else "#1A7F37"
    warning = "#E8B45C" if dark else "#9A6700"
    return {
        "mode": "dark" if dark else "light",
        "base": t["base"],
        "paper": t["paper"],
        "card": t["card"],
        "panel_soft": t["panel_soft"],
        "ink": t["ink"],
        "ink_2": t["ink_2"],
        "muted": t["muted"],
        "hair": t["hair"],
        "hair_soft": t["hair_soft"],
        "accent": t["accent"],
        "accent_hover": t["accent_hover"],
        "accent_deep": t["accent_deep"],
        "accent_soft": t["accent_soft"],
        "accent_line": t["accent_line"],
        "accent_ink": t["accent_ink"],
        "selection": t["selection"],
        "input_bg": t["input_bg"],
        "hover_bg": t["hover_bg"],
        "danger": danger,
        "danger_hover": _mix_hex(danger, "#FFFFFF" if dark else "#000000", 0.16),
        "danger_soft": _mix_hex(t["paper"], danger, 0.14),
        "success": success,
        "success_soft": _mix_hex(t["paper"], success, 0.14),
        "warning": warning,
        "warning_soft": _mix_hex(t["paper"], warning, 0.16),
        "sidebar_bg": t["sidebar_bg"],
        "sidebar_bg2": t["sidebar_bg2"],
        "sidebar_hover": t["sidebar_hover"],
        "sidebar_selected": t["accent_soft"],
        "sidebar_line": t["sidebar_line"],
        "sidebar_text": t["sidebar_text"],
        "sidebar_muted": t["sidebar_muted"],
        "sidebar_stat": t["sidebar_stat"],
        "sidebar_accent": t["accent"],
        "mica_tint": t.get("top_bg", t["base"]),
        "mica_bottom": t["base"],
        "contour": t["contour"],
        "contour_major": t["contour_major"],
        "tooltip_bg": t["tooltip_bg"],
        "tooltip_fg": t["tooltip_fg"],
        "overlay": "rgba(0, 0, 0, 0.50)" if dark else "rgba(0, 0, 0, 0.32)",
        "scrollbar": t["accent_line"],
    }


try:
    from dslb.ui.endfield import THEMES as _APP_THEMES
except Exception:  # 独立 Downloader 运行时退回自带 light/dark
    _APP_THEMES = {}
if _APP_THEMES:
    for _theme_key, _theme_tokens in _APP_THEMES.items():
        THEMES[_theme_key] = _adapt_app_theme(_theme_tokens)

FONT_UI = '"Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif'
FONT_MONO = '"Cascadia Mono", "Cascadia Code", "Consolas", "Microsoft YaHei UI", monospace'


def tokens(mode: str | None) -> dict[str, Any]:
    return THEMES.get(str(mode or "light"), THEMES.get("light", LIGHT))


def build_qss(mode: str | None) -> str:
    t = tokens(mode)
    return f"""
* {{
    font-family: {FONT_UI};
    font-size: 14px;
    color: {t["ink"]};
    outline: none;
}}
QMainWindow, QDialog, QWidget#AppRoot, QWidget#PageRoot {{
    background: {t["base"]};
}}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QWidget#ContentRoot {{ background: transparent; }}
QFrame#Sidebar {{
    background: {t["sidebar_bg"]};
    border-right: 1px solid {t["sidebar_line"]};
}}
QLabel#BrandTitle {{
    color: {t["sidebar_text"]};
    font-size: 16px;
    font-weight: 600;
    background: transparent;
}}
QLabel#BrandSub {{
    color: {t["sidebar_muted"]};
    font-size: 11px;
    background: transparent;
}}
QLabel#NavSection {{
    color: {t["sidebar_muted"]};
    font-size: 11px;
    font-weight: 600;
    padding: 10px 10px 4px 10px;
    background: transparent;
}}
QPushButton#NavButton {{
    text-align: left;
    background: transparent;
    border: none;
    border-left: 3px solid transparent;
    color: {t["sidebar_text"]};
    padding: 9px 12px 9px 13px;
    font-size: 14px;
    border-radius: 4px;
    margin: 1px 0px;
}}
QPushButton#NavButton:hover {{ background: {t["sidebar_hover"]}; }}
QPushButton#NavButton:checked {{
    background: {t["sidebar_selected"]};
    border-left: 3px solid {t["sidebar_accent"]};
    color: {t["sidebar_accent"]};
    font-weight: 600;
}}
QLabel#SidebarFoot {{
    color: {t["sidebar_muted"]};
    font-size: 11px;
    background: transparent;
}}
QLabel#Eyebrow {{
    color: {t["accent"]};
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.6px;
    background: transparent;
}}
QLabel#PageTitle {{
    font-size: 28px;
    font-weight: 600;
    color: {t["ink"]};
    background: transparent;
}}
QLabel#PageSubtitle {{ color: {t["muted"]}; font-size: 13px; background: transparent; }}
QLabel#SectionTitle {{ font-size: 16px; font-weight: 600; color: {t["ink"]}; background: transparent; }}
QLabel#Muted {{ color: {t["muted"]}; background: transparent; }}
QLabel#MonoMuted {{ color: {t["muted"]}; font-family: {FONT_MONO}; font-size: 11px; background: transparent; }}
QLabel#CardTitle {{ font-size: 15px; font-weight: 600; color: {t["ink"]}; background: transparent; }}
QLabel#CardMeta {{ color: {t["muted"]}; font-size: 12px; background: transparent; }}
QLabel#FieldLabel {{ color: {t["ink_2"]}; font-size: 12px; font-weight: 600; background: transparent; }}
QLabel#Hint {{ color: {t["muted"]}; font-size: 12px; background: transparent; }}
QLabel#DangerText {{ color: {t["danger"]}; background: transparent; }}
QLabel#EmptyTitle {{ font-size: 18px; font-weight: 600; color: {t["ink"]}; background: transparent; }}
QLabel#EmptyText {{ color: {t["muted"]}; background: transparent; }}
QFrame#Card, QFrame#TaskCard, QFrame#SubCard, QFrame#DetailCard {{
    background: {t["card"]};
    border: 1px solid {t["hair"]};
    border-radius: 8px;
}}
QFrame#Card {{ border-radius: 8px; }}
QFrame#SubCard {{ border-left: 3px solid {t["accent"]}; }}
QFrame#SubCard[enabledState="false"] {{ border-left: 3px solid {t["hair"]}; }}
QFrame#StatCard {{
    background: {t["card"]};
    border: 1px solid {t["hair"]};
    border-radius: 8px;
}}
QLabel#StatValue {{ font-family: {FONT_UI}; font-size: 28px; font-weight: 600; color: {t["ink"]}; background: transparent; }}
QLabel#StatCaption {{ color: {t["muted"]}; font-size: 12px; background: transparent; }}
QLabel#StatValue[tone="accent"] {{ color: {t["accent"]}; }}
QLabel#StatValue[tone="danger"] {{ color: {t["danger"]}; }}
QFrame#EmptyState {{
    background: {t["paper"]};
    border: 1px dashed {t["hair"]};
    border-radius: 8px;
}}
QFrame#Notice {{
    background: {t["accent_soft"]};
    border: 1px solid {t["hair"]};
    border-left: 3px solid {t["accent"]};
    border-radius: 4px;
}}
QFrame#Notice[tone="danger"] {{ background: {t["danger_soft"]}; border-color: {t["danger"]}; }}
QFrame#Notice[tone="warning"] {{ background: {t["warning_soft"]}; border-color: {t["warning"]}; }}
QFrame#Notice[tone="success"] {{ background: {t["success_soft"]}; border-color: {t["success"]}; }}
QLabel#NoticeText {{ background: transparent; color: {t["ink"]}; }}
QLabel#StatusBadge {{
    border-radius: 10px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 600;
    background: {t["panel_soft"]};
    color: {t["ink_2"]};
}}
QLabel#StatusBadge[tone="info"] {{ background: {t["accent_soft"]}; color: {t["accent"]}; }}
QLabel#StatusBadge[tone="danger"] {{ background: {t["danger_soft"]}; color: {t["danger"]}; }}
QLabel#StatusBadge[tone="success"] {{ background: {t["success_soft"]}; color: {t["success"]}; }}
QLabel#StatusBadge[tone="warning"] {{ background: {t["warning_soft"]}; color: {t["warning"]}; }}
QPushButton {{
    background: {t["card"]};
    color: {t["ink"]};
    border: 1px solid {t["hair"]};
    border-radius: 4px;
    padding: 7px 14px;
    min-height: 18px;
    font-weight: 500;
}}
QPushButton:hover {{ background: {t["hover_bg"]}; border-color: {t["hair"]}; }}
QPushButton:pressed {{ background: {t["panel_soft"]}; }}
QPushButton:disabled {{ color: {t["muted"]}; background: {t["panel_soft"]}; border-color: {t["hair_soft"]}; }}
QPushButton#Primary {{
    background: {t["accent"]};
    color: {t["accent_ink"]};
    border: 1px solid {t["accent"]};
    font-weight: 600;
    padding: 8px 18px;
}}
QPushButton#Primary:hover {{ background: {t["accent_hover"]}; border-color: {t["accent_hover"]}; }}
QPushButton#Primary:pressed {{ background: {t["accent_deep"]}; }}
QPushButton#Primary:disabled {{ background: {t["panel_soft"]}; color: {t["muted"]}; border-color: {t["hair_soft"]}; }}
QPushButton#Secondary {{ background: {t["card"]}; color: {t["ink"]}; border: 1px solid {t["hair"]}; }}
QPushButton#Secondary:hover {{ border-color: {t["accent"]}; color: {t["accent"]}; background: {t["hover_bg"]}; }}
QPushButton#Ghost {{
    background: transparent;
    border: 1px solid transparent;
    color: {t["ink_2"]};
    padding: 6px 10px;
}}
QPushButton#Ghost:hover {{ background: {t["hover_bg"]}; color: {t["accent"]}; }}
QPushButton#Danger {{
    background: transparent;
    border: 1px solid {t["hair"]};
    color: {t["danger"]};
    padding: 6px 10px;
}}
QPushButton#Danger:hover {{ background: {t["danger_soft"]}; border-color: {t["danger"]}; }}
QPushButton#Link {{
    background: transparent;
    border: none;
    color: {t["accent"]};
    padding: 2px 4px;
    font-weight: 600;
}}
QPushButton#Link:hover {{ color: {t["accent_hover"]}; text-decoration: underline; }}
QPushButton#Chip {{
    background: {t["card"]};
    border: 1px solid {t["hair"]};
    color: {t["ink_2"]};
    border-radius: 16px;
    padding: 6px 14px;
}}
QPushButton#Chip:hover {{ border-color: {t["accent_line"]}; }}
QPushButton#Chip:checked {{
    background: {t["accent_soft"]};
    border-color: {t["accent"]};
    color: {t["accent"]};
    font-weight: 600;
}}
QPushButton#StepChip {{
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    color: {t["muted"]};
    padding: 6px 10px;
    font-size: 12px;
}}
QPushButton#StepChip:checked {{ color: {t["accent"]}; border-bottom-color: {t["accent"]}; font-weight: 600; }}
QPushButton#IconButton {{
    background: transparent;
    border: 1px solid transparent;
    padding: 5px;
    min-width: 26px;
}}
QPushButton#IconButton:hover {{ background: {t["hover_bg"]}; border-color: {t["hair"]}; }}
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {t["input_bg"]};
    color: {t["ink"]};
    border: 1px solid {t["hair"]};
    border-radius: 4px;
    padding: 8px 10px;
    selection-background-color: {t["selection"]};
    selection-color: {t["ink"]};
}}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border: 1px solid {t["accent"]};
}}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{
    background: {t["panel_soft"]}; color: {t["muted"]};
}}
QLineEdit#SearchInput {{ padding: 10px 12px; font-size: 14px; }}
QLabel#SearchHeroTitle {{
    font-size: 40px;
    font-weight: 600;
    color: {t["ink"]};
    background: transparent;
}}
QFrame#GoogleSearchBar {{
    background: {t["card"]};
    border: 1px solid {t["hair"]};
    border-radius: 28px;
}}
QLineEdit#GoogleSearchInput {{
    background: transparent;
    border: none;
    border-radius: 0px;
    padding: 8px 4px;
    font-size: 15px;
    color: {t["ink"]};
    selection-background-color: {t["selection"]};
    selection-color: {t["ink"]};
}}
QLineEdit#GoogleSearchInput:focus {{
    border: none;
}}
QPushButton#GoogleSearchButton {{
    background: {t["accent"]};
    color: {t["accent_ink"]};
    border: 1px solid {t["accent"]};
    border-radius: 20px;
    padding: 7px 18px;
    font-weight: 600;
}}
QPushButton#GoogleSearchButton:hover {{ background: {t["accent_hover"]}; border-color: {t["accent_hover"]}; }}
QPushButton#GoogleSearchButton:pressed {{ background: {t["accent_deep"]}; }}
QPushButton#GoogleSearchButton:disabled {{ background: {t["panel_soft"]}; color: {t["muted"]}; border-color: {t["hair_soft"]}; }}
QPushButton#SearchCategoryTab {{
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0px;
    color: {t["muted"]};
    padding: 7px 18px;
    font-size: 14px;
}}
QPushButton#SearchCategoryTab:hover {{ color: {t["ink"]}; background: {t["hover_bg"]}; }}
QPushButton#SearchCategoryTab:checked {{
    color: {t["accent"]};
    border-bottom: 2px solid {t["accent"]};
    font-weight: 600;
    background: transparent;
}}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{
    background: {t["card"]};
    color: {t["ink"]};
    border: 1px solid {t["hair"]};
    selection-background-color: {t["selection"]};
    selection-color: {t["ink"]};
    outline: none;
}}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    width: 16px; border: none; background: transparent;
}}
QCheckBox, QRadioButton {{ spacing: 7px; background: transparent; color: {t["ink"]}; }}
QCheckBox::indicator {{
    width: 15px; height: 15px;
    border: 1px solid {t["hair"]};
    border-radius: 4px;
    background: {t["input_bg"]};
}}
QCheckBox::indicator:hover {{ border-color: {t["accent"]}; }}
QCheckBox::indicator:checked {{ background: {t["accent"]}; border-color: {t["accent"]}; }}
QRadioButton::indicator {{
    width: 14px; height: 14px;
    border: 1px solid {t["hair"]};
    border-radius: 8px;
    background: {t["input_bg"]};
}}
QRadioButton::indicator:hover {{ border-color: {t["accent"]}; }}
QRadioButton::indicator:checked {{ border: 4px solid {t["accent"]}; background: {t["card"]}; }}
QProgressBar#TaskProgress {{
    background: {t["panel_soft"]};
    border: none;
    border-radius: 3px;
    height: 5px;
    text-align: center;
}}
QProgressBar#TaskProgress::chunk {{ background: {t["accent"]}; border-radius: 3px; }}
QScrollBar:vertical {{
    background: transparent; width: 8px; margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {t["scrollbar"]}; min-height: 28px; border-radius: 3px;
}}
QScrollBar::handle:vertical:hover {{ background: {t["accent"]}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {t["scrollbar"]}; min-width: 28px; border-radius: 3px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QStatusBar {{ background: transparent; }}
QToolTip {{
    background: {t["tooltip_bg"]};
    color: {t["tooltip_fg"]};
    border: 1px solid {t["hair"]};
    padding: 5px 8px;
}}
QListWidget {{
    background: {t["card"]};
    border: 1px solid {t["hair"]};
    border-radius: 4px;
    color: {t["ink"]};
    outline: none;
}}
QListWidget::item {{ padding: 7px 9px; border-bottom: 1px solid {t["hair_soft"]}; }}
QListWidget::item:selected {{ background: {t["selection"]}; color: {t["ink"]}; }}
QListWidget::item:hover {{ background: {t["hover_bg"]}; }}
QFrame#Divider {{ background: {t["hair_soft"]}; max-height: 1px; min-height: 1px; border: none; }}
QFrame#StepRail {{ background: {t["paper"]}; border-right: 1px solid {t["hair_soft"]}; }}
QLabel#StepLabel {{ color: {t["muted"]}; padding: 8px 10px; font-size: 12px; border-left: 3px solid transparent; background: transparent; }}
QLabel#StepLabel[active="true"] {{ color: {t["accent"]}; font-weight: 600; border-left: 3px solid {t["accent"]}; background: {t["accent_soft"]}; }}
QFrame#Toast {{
    background: {t["tooltip_bg"]};
    color: {t["tooltip_fg"]};
    border: 1px solid {t["hair"]};
    border-radius: 8px;
}}
QLabel#ToastText {{ color: {t["tooltip_fg"]}; background: transparent; }}

/* ---------- 0.51 Apple 风格圆角覆盖 ---------- */
QPushButton {{ border-radius: 9px; padding: 7px 14px; }}
QPushButton#Primary {{ border-radius: 10px; padding: 8px 18px; }}
QPushButton#Secondary, QPushButton#Ghost, QPushButton#Danger {{ border-radius: 9px; }}
QPushButton#IconButton {{ border-radius: 9px; }}
QFrame#Card, QFrame#TaskCard, QFrame#SubCard, QFrame#DetailCard, QFrame#StatCard, QFrame#EmptyState {{
    border-radius: 14px;
    border: 1px solid {t["hair"]};
}}
QFrame#SubCard, QFrame#SubCard[enabledState="false"] {{ border-left: 1px solid {t["hair"]}; }}
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QListWidget {{
    border-radius: 9px;
}}
QFrame#GoogleSearchBar {{ border-radius: 20px; }}
QPushButton#SearchCategoryTab {{ border-radius: 12px; border-bottom: none; padding: 6px 14px; }}
QPushButton#SearchCategoryTab:checked {{ border-bottom: none; background: {t["accent_soft"]}; }}
QPushButton#Chip {{ border-radius: 15px; }}
QFrame#Notice {{ border-radius: 10px; border-left: 1px solid {t["hair"]}; }}
QFrame#Toast {{ border-radius: 12px; }}
QLineEdit#dlSearch {{
    background: {t["card"]}; color: {t["ink"]}; border: 1px solid {t["hair"]};
    border-radius: 17px; padding: 9px 16px; font-size: 14px; min-height: 20px;
}}
QLineEdit#dlSearch:focus {{ border-color: {t["accent"]}; }}
QPushButton#dlModeButton, QPushButton#dlResourcesButton, QPushButton#dlBilibiliButton, QPushButton#dlSearchButton {{
    background: {t["panel_soft"]}; color: {t["ink_2"]}; border: none;
    border-radius: 19px; padding: 6px;
}}
QPushButton#dlModeButton:hover, QPushButton#dlResourcesButton:hover, QPushButton#dlBilibiliButton:hover, QPushButton#dlSearchButton:hover {{
    background: {t["hover_bg"]}; border-radius: 19px;
}}
QPushButton#dlModeButton:pressed, QPushButton#dlResourcesButton:pressed, QPushButton#dlBilibiliButton:pressed, QPushButton#dlSearchButton:pressed {{
    background: {t["accent_soft"]}; border-radius: 19px;
}}
QPushButton#dlModeButton[mode="queue"], QPushButton#dlResourcesButton[active="true"], QPushButton#dlBilibiliButton[active="true"], QPushButton#dlSearchButton[active="true"] {{
    background: {t["accent_soft"]}; color: {t["accent"]}; border: none;
    border-radius: 19px;
}}
QPushButton#dlModeButton[mode="queue"]:hover, QPushButton#dlResourcesButton[active="true"]:hover, QPushButton#dlBilibiliButton[active="true"]:hover, QPushButton#dlSearchButton[active="true"]:hover {{
    background: {t["hover_bg"]}; border-radius: 19px;
}}
QPushButton#dlNetdiskButton, QPushButton#dlNetdiskButton[active="true"] {{
    background: {t["accent"]}; color: {t["accent_ink"]}; border: none;
    border-radius: 19px; padding: 6px;
}}
QPushButton#dlNetdiskButton:hover, QPushButton#dlNetdiskButton:pressed {{
    background: {t["accent_hover"]}; border-radius: 19px;
}}
QPushButton#dlQueueAction {{
    background: transparent; color: {t["accent"]}; border: none;
    border-radius: 8px; padding: 4px 8px; font-size: 12px; font-weight: 600;
}}
QPushButton#dlQueueAction:hover {{ background: {t["accent_soft"]}; }}
QPushButton#dlCategoryChip {{
    background: {t["panel_soft"]}; color: {t["ink_2"]}; border: none;
    border-radius: 14px; padding: 5px 14px; font-size: 12px; font-weight: 500;
}}
QPushButton#dlCategoryChip:hover {{ color: {t["accent"]}; }}
QPushButton#dlCategoryChip:checked {{
    background: {t["accent_soft"]}; color: {t["accent"]}; border: none; font-weight: 600;
}}
QLabel#dlQueueTitle {{ color: {t["ink"]}; font-size: 22px; font-weight: 700; background: transparent; }}
QLabel#dlSectionTitle {{ color: {t["ink"]}; font-size: 15px; font-weight: 700; background: transparent; }}
QLabel#dlSectionHint {{ color: {t["muted"]}; font-size: 12px; background: transparent; }}
QLabel#dlSearchHint {{ color: {t["muted"]}; background: transparent; padding: 72px 24px; }}
QPushButton#dlMoreButton {{
    background: transparent; color: {t["ink_2"]}; border: none;
    border-radius: 15px; padding: 4px 10px; font-size: 14px; font-weight: 600;
}}
QPushButton#dlMoreButton:hover {{ background: {t["hover_bg"]}; color: {t["ink"]}; }}
QLabel#dlGroupTitle {{
    color: {t["muted"]}; font-size: 12px; font-weight: 600; padding: 14px 10px 4px 10px; background: transparent;
}}
QFrame#dlRow {{ background: transparent; border: none; border-radius: 10px; }}
QFrame#dlRow:hover {{ background: {t["hover_bg"]}; }}
QLabel#dlRowTitle {{ color: {t["ink"]}; font-size: 14px; font-weight: 600; background: transparent; }}
QLabel#dlRowSub {{ color: {t["muted"]}; font-size: 12px; background: transparent; }}
QPushButton#dlRowAction {{
    background: transparent; color: {t["accent"]}; border: none; border-radius: 8px;
    padding: 4px 10px; font-size: 12.5px; font-weight: 600;
}}
QPushButton#dlRowAction:hover {{ background: {t["accent_soft"]}; }}
QPushButton#dlRowMore {{
    background: transparent; color: {t["muted"]}; border: none; border-radius: 8px;
    padding: 0; font-size: 16px;
}}
QPushButton#dlRowMore:hover {{ background: {t["hover_bg"]}; color: {t["ink"]}; }}
QLabel#dlEmpty {{ color: {t["muted"]}; font-size: 14px; background: transparent; }}
QLabel#dlBiliStatus {{ color: {t["muted"]}; font-size: 12px; background: transparent; }}
QLabel#dlBiliStatus[state="success"] {{ color: {t["accent"]}; }}
QLabel#dlBiliStatus[state="danger"] {{ color: {t["danger"]}; }}
QWidget#dlFeedWeekdayBar {{ background: {t["panel_soft"]}; border-radius: 16px; }}
QPushButton#dlFeedWeekdayChip {{
    background: transparent; color: {t["ink_2"]}; border: none;
    border-radius: 12px; padding: 5px 14px; font-size: 12px; font-weight: 600;
}}
QPushButton#dlFeedWeekdayChip:hover {{ background: {t["hover_bg"]}; color: {t["ink"]}; }}
QPushButton#dlFeedWeekdayChip:checked {{
    background: {t["accent"]}; color: {t["accent_ink"]};
}}
QLabel#dlFeedDayTitle {{ color: {t["ink"]}; font-size: 22px; font-weight: 700; background: transparent; }}
QLabel#dlFeedDayCount {{ color: {t["muted"]}; font-size: 13px; background: transparent; }}
QLabel#dlFeedHint {{ color: {t["muted"]}; font-size: 12px; background: transparent; }}
QFrame#dlFeedCard {{ background: transparent; border: none; border-radius: 12px; }}
QFrame#dlFeedCard:hover {{ background: {t["hover_bg"]}; }}
QLabel#dlFeedCardTitle {{ color: {t["ink"]}; font-size: 12px; font-weight: 600; background: transparent; }}
QLabel#dlFeedCardMeta {{ color: {t["muted"]}; font-size: 11px; background: transparent; }}
QLabel#dlFeedStatus {{ color: {t["muted"]}; font-size: 13px; padding: 48px 24px; background: transparent; }}
QPushButton#dlFeedRetryButton {{
    background: {t["panel_soft"]}; color: {t["ink_2"]}; border: none;
    border-radius: 14px; padding: 6px 18px; font-size: 12px; font-weight: 600;
}}
QPushButton#dlFeedRetryButton:hover {{ background: {t["accent_soft"]}; color: {t["accent"]}; }}
"""


__all__ = ["LIGHT", "DARK", "THEMES", "FONT_UI", "FONT_MONO", "tokens", "build_qss"]
