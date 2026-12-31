"""阅读器视觉：Apple Books 风格阅读面、四套阅读主题与配套 QSS。"""
from __future__ import annotations

import shutil
from pathlib import Path
from string import Template

from PySide6.QtGui import QFontDatabase

from ..config import app_home

READER_THEMES: dict[str, dict[str, str]] = {
    "day": {
        "key": "day", "label": "日间", "bg": "#F7F6F2", "surface": "#FFFFFF",
        "ink": "#1D1D1F", "muted": "#75757A", "border": "#E6E4DD",
        "control": "#F0EFEA", "control_hover": "#E6E4DC",
        "accent": "#2F6BDE", "accent_hover": "#255FCB", "accent_fg": "#FFFFFF",
        "selection": "rgba(47, 107, 222, 0.22)", "selection_fg": "#1D1D1F",
        "swatch": "#FFFFFF", "swatch_border": "#D7D4CC",
    },
    "sepia": {
        "key": "sepia", "label": "护眼", "bg": "#F2E9DA", "surface": "#F7EFE1",
        "ink": "#3B2F23", "muted": "#877560", "border": "#DBCBB4",
        "control": "#EADDC9", "control_hover": "#E1D1BA",
        "accent": "#8A5A2C", "accent_hover": "#774C22", "accent_fg": "#FFFFFF",
        "selection": "rgba(138, 90, 44, 0.24)", "selection_fg": "#3B2F23",
        "swatch": "#F7EFE1", "swatch_border": "#CDB99E",
    },
    "green": {
        "key": "green", "label": "护眼绿", "bg": "#E4EEE0", "surface": "#EAF2E6",
        "ink": "#263627", "muted": "#617360", "border": "#C8D8C3",
        "control": "#D8E6D4", "control_hover": "#CDDFC8",
        "accent": "#3D7652", "accent_hover": "#326444", "accent_fg": "#FFFFFF",
        "selection": "rgba(61, 118, 82, 0.24)", "selection_fg": "#263627",
        "swatch": "#EAF2E6", "swatch_border": "#B5CCB0",
    },
    "night": {
        "key": "night", "label": "夜间", "bg": "#0F1115", "surface": "#14171C",
        "ink": "#D8D4CA", "muted": "#8D949F", "border": "#272C34",
        "control": "#1D2229", "control_hover": "#282E37",
        "accent": "#7EA8FF", "accent_hover": "#93B7FF", "accent_fg": "#08101F",
        "selection": "rgba(126, 168, 255, 0.28)", "selection_fg": "#F2F5FA",
        "swatch": "#262C35", "swatch_border": "#3C4554",
    },
}

HIGHLIGHT_COLORS: dict[str, tuple[str, str]] = {
    "yellow": ("黄色", "#FFD866"),
    "green": ("绿色", "#9BE29B"),
    "blue": ("蓝色", "#90C9FF"),
    "pink": ("粉色", "#FFA8C6"),
}

_PREFERRED_FONTS = (
    "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Songti SC",
    "SimSun", "SimHei", "KaiTi", "FangSong", "Noto Serif CJK SC",
    "Source Han Serif SC", "Noto Sans CJK SC", "Segoe UI", "Georgia", "Times New Roman",
)

CUSTOM_FONT_EXTS = (".ttf", ".otf", ".ttc", ".otc")


def custom_fonts_dir() -> Path:
    return app_home() / "fonts"


def load_custom_fonts() -> list[str]:
    """注册用户导入到 DSLB 配置目录的字体文件；返回已加载家族名。"""
    families: list[str] = []
    folder = custom_fonts_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        paths = sorted(p for p in folder.iterdir()
                       if p.is_file() and p.suffix.lower() in CUSTOM_FONT_EXTS)
    except OSError:
        return families
    for path in paths:
        try:
            fid = QFontDatabase.addApplicationFont(str(path))
        except Exception:
            fid = -1
        if fid >= 0:
            families.extend(str(n) for n in QFontDatabase.applicationFontFamilies(fid))
    return families


def import_custom_font(source: str | Path) -> str:
    """把本地 TTF/OTF/TTC/OTC 复制到 DSLB 配置字体目录并立即注册；返回字体家族名。"""
    src = Path(source)
    if not src.is_file():
        raise ValueError("字体文件不存在")
    if src.suffix.lower() not in CUSTOM_FONT_EXTS:
        raise ValueError("仅支持 TTF / OTF / TTC / OTC 字体文件")
    folder = custom_fonts_dir()
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / src.name
    try:
        same = dst.is_file() and dst.resolve() == src.resolve()
    except OSError:
        same = False
    if not same:
        try:
            same = dst.is_file() and dst.read_bytes() == src.read_bytes()
        except OSError:
            same = False
    if not same:
        counter = 1
        while dst.exists():
            dst = folder / f"{src.stem}-{counter}{src.suffix.lower()}"
            counter += 1
        shutil.copy2(src, dst)
    fid = QFontDatabase.addApplicationFont(str(dst))
    families = [str(n) for n in QFontDatabase.applicationFontFamilies(fid)] if fid >= 0 else []
    if not families:
        raise ValueError("无法识别该字体文件")
    return families[0]


def available_font_families(current: str = "") -> list[str]:
    """已安装字体 + 常见中文字体兜底（离屏环境无字体库时仍可选）。"""
    names: list[str] = []
    try:
        names = [str(n) for n in QFontDatabase.families() if n and not str(n).startswith("@")]
    except Exception:
        names = []
    seen: set[str] = set()
    ordered: list[str] = []
    for name in (*_PREFERRED_FONTS, *(names), current):
        if not name or name in seen:
            continue
        seen.add(name)
        ordered.append(name)
    return ordered


_QSS = Template(r"""
QDialog#readerDialog { background-color: $bg; }
QWidget#readerRoot { background-color: $bg; }
QDialog#readerDialog QFrame#dialogHeader { background-color: transparent; border: none; }
QDialog#readerDialog QLabel#dialogTitle { color: $ink; font-size: 13px; font-weight: 600; }
QDialog#readerDialog QPushButton#windowButton, QDialog#readerDialog QPushButton#windowCloseButton {
    background: transparent; border: none; border-radius: 0px; padding: 0px;
}
QDialog#readerDialog QPushButton#windowButton:hover, QDialog#readerDialog QPushButton#windowCloseButton:hover {
    background: $control_hover; border: none;
}
QFrame#readerTopBar, QFrame#readerBottomBar { background-color: transparent; border: none; }
QFrame#readerStage { background-color: $bg; }
QLabel#readerTopTitle { color: $ink; font-size: 15px; font-weight: 700; background: transparent; }
QLabel#readerTopSub { color: $muted; font-size: 11px; background: transparent; }
QLabel#readerBottomLabel, QLabel#readerProgressLabel { color: $muted; font-size: 11px; background: transparent; }
QTextBrowser#readerPane {
    background-color: transparent; color: $ink; border: none; outline: 0;
    selection-background-color: $selection; selection-color: $selection_fg;
    padding: 0px;
}
QPushButton#readerBtn {
    background-color: transparent; color: $ink; border: 1px solid transparent;
    border-radius: 9px; padding: 5px 9px; font-size: 13px; font-weight: 500;
}
QPushButton#readerBtn[iconOnly="true"] { padding: 0px; border-radius: 8px; }
QPushButton#readerBtn:hover { background-color: $control_hover; }
QPushButton#readerBtn:pressed { background-color: $control; }
QPushButton#readerBtn:disabled { color: $muted; background-color: transparent; }
QPushButton#readerBtn[kind="primary"] {
    background-color: $accent; color: $accent_fg; border: 1px solid $accent; font-weight: 600;
}
QPushButton#readerBtn[kind="primary"]:hover { background-color: $accent_hover; border-color: $accent_hover; }
QPushButton#readerBtn[kind="nav"] {
    background-color: $control; color: $ink; border: 1px solid transparent;
    border-radius: 17px; padding: 3px 0px; font-size: 20px; font-weight: 500;
}
QPushButton#readerBtn[kind="nav"]:hover { background-color: $control_hover; }
QPushButton#readerBtn[kind="tab"] {
    background-color: transparent; color: $muted; border: none; border-bottom: 2px solid transparent;
    border-radius: 0px; padding: 9px 12px; font-size: 13px; font-weight: 600;
}
QPushButton#readerBtn[kind="tab"]:hover { color: $ink; background-color: transparent; }
QPushButton#readerBtn[kind="tab"]:checked { color: $accent; border-bottom: 2px solid $accent; }
QPushButton#readerBtn[kind="bookmark"] { background-color: transparent; color: $ink; }
QPushButton#readerBtn[kind="bookmark"]:checked { color: $accent; background-color: $control; }
QPushButton#readerBtn[kind="theme"] {
    background-color: $control; color: $ink; border: 1px solid $border;
    border-radius: 11px; padding: 7px 8px; font-size: 12px; font-weight: 600;
}
QPushButton#readerBtn[kind="theme"]:hover { background-color: $control_hover; }
QPushButton#readerBtn[kind="theme"]:checked { border: 2px solid $accent; background-color: $surface; }
QPushButton#readerBtn[kind="small"] { padding: 4px 9px; font-size: 12px; border-radius: 8px; color: $muted; }
QPushButton#readerBtn[kind="small"]:hover { color: $ink; }
QPushButton#readerBtn[kind="segment"] {
    background-color: $control; color: $ink; border: 1px solid $border;
    border-radius: 8px; padding: 5px 12px; font-size: 12px; font-weight: 600;
}
QPushButton#readerBtn[kind="segment"]:hover { background-color: $control_hover; }
QPushButton#readerBtn[kind="segment"]:checked {
    background-color: $accent; color: $accent_fg; border-color: $accent;
}
QFrame#readerDrawer { background-color: $surface; border: none; }
QLabel#readerDrawerHeader { color: $ink; font-size: 14px; font-weight: 700; background: transparent; }
QLabel#readerDrawerEmpty { color: $muted; font-size: 12px; background: transparent; }
QListWidget#readerList {
    background-color: transparent; color: $ink; border: none; outline: 0; font-size: 13px;
    padding: 0px;
}
QListWidget#readerList::item {
    color: $ink; padding: 9px 10px; border-radius: 8px; margin: 2px 0px;
}
QListWidget#readerList::item:hover { background-color: $control_hover; }
QListWidget#readerList::item:selected { background-color: $control; color: $ink; }
QListWidget#readerList::item:disabled { color: $muted; }
QLineEdit#readerSearchEdit {
    background-color: $control; color: $ink; border: none; border-radius: 10px;
    padding: 8px 12px; font-size: 13px; selection-background-color: $accent; selection-color: $accent_fg;
}
QLineEdit#readerSearchEdit:focus { border: none; background-color: $surface; }
QFrame#readerAppearancePanel {
    background-color: $surface; border: none; border-radius: 16px;
}
QLabel#readerPanelTitle { color: $ink; font-size: 14px; font-weight: 700; background: transparent; }
QLabel#readerPanelLabel { color: $muted; font-size: 11px; background: transparent; }
QLabel#readerPanelValue { color: $ink; font-size: 12px; font-weight: 600; background: transparent; }
QComboBox#readerFontCombo {
    background-color: $control; color: $ink; border: 1px solid $border; border-radius: 9px;
    padding: 6px 10px; font-size: 13px;
}
QComboBox#readerFontCombo QAbstractItemView {
    background-color: $surface; color: $ink; border: 1px solid $border;
    selection-background-color: $accent; selection-color: $accent_fg; outline: 0;
}
QSlider#readerSlider::groove:horizontal, QSlider#readerProgressSlider::groove:horizontal {
    height: 4px; background: $border; border-radius: 2px;
}
QSlider#readerSlider::sub-page:horizontal, QSlider#readerProgressSlider::sub-page:horizontal {
    background: $accent; border-radius: 2px;
}
QSlider#readerSlider::handle:horizontal {
    background: $accent; width: 16px; height: 16px; margin: -6px 0px; border-radius: 8px;
    border: 2px solid $surface;
}
QSlider#readerSlider::add-page:horizontal, QSlider#readerProgressSlider::add-page:horizontal {
    background: $border; border-radius: 2px;
}
QSlider#readerProgressSlider { min-height: 22px; max-height: 22px; }
QSlider#readerProgressSlider::handle:horizontal {
    background: $accent; width: 12px; height: 12px; margin: -4px 0px; border-radius: 6px; border: none;
}
QSlider#readerProgressSlider::groove:horizontal { height: 3px; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: $border; min-height: 26px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: $muted; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
""")

_MENU_QSS = Template(r"""
QMenu { background-color: $surface; color: $ink; border: 1px solid $border; border-radius: 10px; padding: 6px; }
QMenu::item { color: $ink; padding: 7px 22px 7px 12px; border-radius: 6px; }
QMenu::item:selected { background-color: $control_hover; }
QMenu::item:disabled { color: $muted; }
QMenu::separator { height: 1px; background: $border; margin: 5px 6px; }
""")


def reader_qss(theme_key: str) -> str:
    theme = READER_THEMES.get(theme_key) or READER_THEMES["day"]
    return _QSS.substitute(**theme)


def reader_menu_qss(theme_key: str) -> str:
    theme = READER_THEMES.get(theme_key) or READER_THEMES["day"]
    return _MENU_QSS.substitute(**theme)


def reader_html_css(theme_key: str, prefs) -> str:
    """可重排 EPUB 正文的内联 CSS：强制正文配色/字体，但保留图片与表格结构。"""
    theme = READER_THEMES.get(theme_key) or READER_THEMES["day"]
    family = str(prefs.font_family or "Microsoft YaHei UI").replace('"', "'").replace("<", "")
    accent = theme["accent"]
    ink = theme["ink"]
    return (
        "html, body { background-color: transparent; }\n"
        f"body {{ color: {ink}; font-family: '{family}', 'Microsoft YaHei UI', sans-serif; "
        f"font-size: {int(prefs.font_size)}pt; line-height: {float(prefs.line_height):.2f}; margin: 0; }}\n"
        "p { margin: 0 0 0.8em 0; }\n"
        "p, div, span, li, dd, dt, td, th, blockquote, h1, h2, h3, h4, h5, h6 {\n"
        f"  color: {ink} !important; font-family: '{family}', 'Microsoft YaHei UI', sans-serif !important;\n"
        "}\n"
        "h1 { font-size: 1.55em; line-height: 1.35; margin: 0.8em 0 0.7em 0; }\n"
        "h2 { font-size: 1.3em; line-height: 1.4; margin: 0.8em 0 0.6em 0; }\n"
        "h3, h4, h5, h6 { font-size: 1.12em; line-height: 1.45; margin: 0.75em 0 0.5em 0; }\n"
        "blockquote { margin: 0.7em 1.1em; padding-left: 0.8em; border-left: 3px solid "
        f"{theme['border']}; color: {ink}; }}\n"
        f"a {{ color: {accent} !important; text-decoration: none; }}\n"
        "img { max-width: 100%; }\n"
        "pre, code { font-family: Consolas, 'Microsoft YaHei UI', monospace !important; }\n"
        "table { border-collapse: collapse; }\n"
        "td, th { padding: 4px 8px; }\n"
    )
