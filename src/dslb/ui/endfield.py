"""DSLB 视觉基础：终末地式工业编辑风，蓝色信号强调 + 等高线背景 + 浅色/深色双主题。

- 结构借鉴公开的终末地风格设计规范（唯一强调色、切角=可点击、宽体英文微标签、数字装饰、细线分区、短促动效）；
- 不搬用任何官方素材或第三方 UI 代码；配色本轮改为蓝色信号（Cobalt #2563EB / 夜间 #4C8DFF）；
- 背景为 Hero Patterns Topography（Steve Schoger，CC BY 4.0）蓝色无缝等高线瓷砖：
  ContourBackground 平铺主区、SidebarPanel 以低透明度复用同一底纹；署名为必要条件。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QFrame, QPushButton, QWidget

def _color_rgb(color: str) -> tuple[int, int, int]:
    s = str(color).strip()
    if s.lower().startswith("rgb"):
        inner = s[s.find("(") + 1:s.rfind(")")]
        parts = [p.strip() for p in inner.split(",") if p.strip()]
        return int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
    h = s.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _mix_color(a: str, b: str, t: float) -> str:
    ar, ag, ab = _color_rgb(a)
    br, bg, bb = _color_rgb(b)
    t = max(0.0, min(1.0, float(t)))
    return "#%02X%02X%02X" % (
        round(ar + (br - ar) * t),
        round(ag + (bg - ag) * t),
        round(ab + (bb - ab) * t),
    )


def _rgba_color(color: str, alpha: float) -> str:
    r, g, b = _color_rgb(color)
    return f"rgba({r}, {g}, {b}, {alpha})"


def _build_theme(
    mode: str,
    *,
    base: str,
    paper: str,
    panel: str,
    ink: str,
    muted: str,
    accent: str,
    accent_ink: str,
    sidebar: str,
    ink2: str | None = None,
) -> dict[str, Any]:
    """由少量核心色派生完整语义 token；浅色/深色只在明暗方向和对比上分层。"""
    dark = mode == "dark"
    card = _mix_color(paper, panel, 0.5) if dark else paper
    control_bg = _mix_color(panel, ink, 0.06) if dark else paper
    manage_bg = card if dark else paper
    tooltip_bg = _mix_color(ink, base, 0.08)
    return {
        "mode": mode,
        "base": base,
        "paper": paper,
        "panel": panel,
        "panel_translucent": _rgba_color(paper, 0.90),
        "panel_soft": _mix_color(paper, ink, 0.06) if dark else _mix_color(paper, base, 0.55),
        "card": card,
        "ink": ink,
        "ink_2": ink2 or _mix_color(ink, base, 0.18),
        "muted": muted,
        "muted_light": _mix_color(muted, base, 0.28),
        "hair": _mix_color(base, ink, 0.12),
        "hair_soft": _mix_color(base, ink, 0.06),
        "accent": accent,
        "accent_hover": _mix_color(accent, "#FFFFFF", 0.12 if dark else 0.08),
        "accent_deep": _mix_color(accent, "#000000", 0.22),
        "accent_ink": accent_ink,
        "accent_soft": _mix_color(base, accent, 0.16 if dark else 0.12),
        "accent_line": _mix_color(base, accent, 0.42),
        "selection": _mix_color(base, accent, 0.30 if dark else 0.25),
        "control_bg": control_bg,
        "control_hover": _mix_color(paper, accent, 0.07),
        "view_bg": paper,
        "view_header": _mix_color(paper, panel, 0.6) if dark else _mix_color(paper, ink, 0.04),
        "top_bg": base,
        "command_bg": _mix_color(base, paper, 0.55),
        "manage_bg": manage_bg,
        "music_bar_bg": base,
        "chrome_border": _mix_color(base, ink, 0.12),
        "chrome_muted": muted,
        "input_bg": paper,
        "hover_bg": _rgba_color(accent, 0.12 if dark else 0.07),
        "sidebar_bg": sidebar,
        "sidebar_bg2": _mix_color(sidebar, ink, 0.05),
        "sidebar_hover": _mix_color(sidebar, accent, 0.16),
        "sidebar_line": _mix_color(sidebar, ink, 0.12),
        "sidebar_contour": _mix_color(sidebar, ink, 0.05),
        "sidebar_contour_major": _mix_color(sidebar, ink, 0.09),
        "sidebar_text": ink,
        "sidebar_muted": muted,
        "sidebar_stat": accent,
        "contour": _mix_color(base, ink, 0.06),
        "contour_major": _mix_color(base, ink, 0.11),
        "contour_alpha": 0,
        "contour_major_alpha": 0,
        "icon_bg": _mix_color(paper, ink, 0.85),
        "icon_fg": paper,
        "tooltip_bg": tooltip_bg,
        "tooltip_fg": paper,
        "toast_bg": tooltip_bg,
        "toast_fg": paper,
        "status_bg": base,
        "status_fg": muted,
        "danger": "#FF8A9A" if dark else "#D92D20",
        "disabled_bg": _mix_color(paper, base, 0.5),
        "disabled_fg": _mix_color(muted, base, 0.28),
        "disabled_border": _mix_color(base, ink, 0.12),
        "future_bg": _mix_color(paper, accent, 0.05),
        "future_border": _mix_color(base, accent, 0.22),
        "badge_bg": accent,
        "badge_fg": accent_ink,
        "window_border": _mix_color(base, ink, 0.16),
    }


_THEME_SPECS: list[tuple[str, str, dict[str, Any]]] = [
    # 默认浅色：降低底亮度（云白），避免旧版大面积亮白刺眼。
    ("light", "light", dict(
        base="#E4EAF2", paper="#F5F7FA", panel="#EDF1F6", ink="#0F172A",
        muted="#58677D", accent="#0071E3", accent_ink="#FFFFFF", sidebar="#DAE2EC",
    )),
    # 新增浅色候选（低饱和、不同色相，供朋友测试选留）。
    ("dawn", "light", dict(
        base="#EFE9E1", paper="#FAF7F1", panel="#F4EFE6", ink="#2B2620",
        muted="#6E6257", accent="#B4532A", accent_ink="#FFFFFF", sidebar="#E7DFD4",
    )),
    ("sand", "light", dict(
        base="#EAE2D4", paper="#F5F0E6", panel="#EFE8DC", ink="#2C261E",
        muted="#6F6353", accent="#8C6239", accent_ink="#FFFFFF", sidebar="#E0D5C3",
    )),
    ("sage", "light", dict(
        base="#E3EAE3", paper="#F2F6F1", panel="#EAF0E9", ink="#1F2A22",
        muted="#56685C", accent="#3F6F55", accent_ink="#FFFFFF", sidebar="#D6E0D7",
    )),
    ("mist", "light", dict(
        base="#E0ECEA", paper="#F0F7F5", panel="#E7F1EF", ink="#1C2A28",
        muted="#586C69", accent="#2C7A70", accent_ink="#FFFFFF", sidebar="#D2E3E0",
    )),
    ("lilac", "light", dict(
        base="#E9E5F1", paper="#F6F3FA", panel="#EFEBF5", ink="#272134",
        muted="#655E76", accent="#6B54C4", accent_ink="#FFFFFF", sidebar="#DFD9EB",
    )),
    ("rose", "light", dict(
        base="#EFE1E4", paper="#F9F0F2", panel="#F3E7EA", ink="#2E2024",
        muted="#75606A", accent="#A84563", accent_ink="#FFFFFF", sidebar="#E6D4D9",
    )),
    ("slate", "light", dict(
        base="#DEE4EC", paper="#EFF2F6", panel="#E6EBF2", ink="#17202B",
        muted="#536273", accent="#2C5C8A", accent_ink="#FFFFFF", sidebar="#D2DAE5",
    )),
    # 默认深色：曜石黑（近纯黑底 + 黑紫层次 + 柔和紫罗兰强调）。
    ("dark", "dark", dict(
        base="#050506", paper="#0B0B0D", panel="#131316", ink="#F5F2FB",
        muted="#A69DB8", accent="#A78BFA", accent_ink="#120C22", sidebar="#020203",
    )),
    # 新增深色候选（参考公开配色案例，统一派生语义色并校验对比度）。
    ("graphite", "dark", dict(
        base="#0D0D0F", paper="#141416", panel="#1B1B1E", ink="#F2F2F4",
        muted="#A4A4AB", accent="#D4D4D8", accent_ink="#111113", sidebar="#08080A",
    )),
    ("midnight", "dark", dict(
        base="#060A13", paper="#0C1220", panel="#131C2E", ink="#E6EDF7",
        muted="#93A4BC", accent="#5EA2FF", accent_ink="#06101F", sidebar="#04070E",
    )),
    ("catppuccin", "dark", dict(
        base="#11111B", paper="#181825", panel="#1E1E2E", ink="#CDD6F4",
        muted="#A6ADC8", accent="#89B4FA", accent_ink="#11111B", sidebar="#0B0B12",
    )),
    ("nord", "dark", dict(
        base="#242933", paper="#2E3440", panel="#3B4252", ink="#ECEFF4",
        muted="#A9B4C4", accent="#88C0D0", accent_ink="#1B222C", sidebar="#1E242D",
    )),
    ("gruvbox", "dark", dict(
        base="#1D2021", paper="#282828", panel="#32302F", ink="#EBDBB2",
        muted="#A89984", accent="#FABD2F", accent_ink="#1D2021", sidebar="#161819",
    )),
    ("tokyo", "dark", dict(
        base="#0B0E17", paper="#16161E", panel="#1F2335", ink="#C0CAF5",
        muted="#9AA5CE", accent="#7AA2F7", accent_ink="#0B0E17", sidebar="#070910",
    )),
    ("everforest", "dark", dict(
        base="#141C18", paper="#1E2A24", panel="#27352D", ink="#E0E6D2",
        muted="#A7B59A", accent="#A7C080", accent_ink="#141C18", sidebar="#0F1612",
    )),
    ("rosepine", "dark", dict(
        base="#191724", paper="#1F1D2E", panel="#26233A", ink="#E0DEF4",
        muted="#908CAA", accent="#C4A7E7", accent_ink="#191724", sidebar="#14121F",
    )),
]

THEME_LABELS: dict[str, str] = {
    "light": "浅色 · 云白（默认）",
    "dawn": "浅色 · 晨光",
    "sand": "浅色 · 沙丘",
    "sage": "浅色 · 鼠尾草",
    "mist": "浅色 · 薄荷",
    "lilac": "浅色 · 雾紫",
    "rose": "浅色 · 樱粉",
    "slate": "浅色 · 石板蓝",
    "dark": "深色 · 曜石黑（默认）",
    "graphite": "深色 · 石墨",
    "midnight": "深色 · 午夜蓝",
    "catppuccin": "深色 · 猫布奇诺",
    "nord": "深色 · 北欧夜",
    "gruvbox": "深色 · 复古棕",
    "tokyo": "深色 · 东京夜",
    "everforest": "深色 · 森绿",
    "rosepine": "深色 · 玫瑰松",
}

THEME_SOURCES: dict[str, str] = {
    "light": "自研白蓝，降低画布亮度",
    "dawn": "自研暖米色系", "sand": "自研沙丘色系", "sage": "自研鼠尾草绿",
    "mist": "自研薄荷青", "lilac": "自研雾紫", "rose": "自研樱粉", "slate": "自研石板蓝",
    "dark": "自研黑曜石，近纯黑底",
    "graphite": "中性石墨灰", "midnight": "深海午夜蓝",
    "catppuccin": "参考 Catppuccin Mocha", "nord": "参考 Nord",
    "gruvbox": "参考 Gruvbox Dark", "tokyo": "参考 Tokyo Night",
    "everforest": "参考 Everforest Dark", "rosepine": "参考 Rosé Pine",
}

THEMES: dict[str, dict[str, Any]] = {
    key: _build_theme(mode, **values) for key, mode, values in _THEME_SPECS
}
LIGHT: dict[str, Any] = THEMES["light"]
DARK: dict[str, Any] = THEMES["dark"]


def current_mode() -> str:
    app = QApplication.instance()
    if app is not None:
        mode = app.property("dslb_theme")
        if isinstance(mode, str) and mode in THEMES:
            return mode
    return "light"


def tokens(mode: str | None = None) -> dict[str, Any]:
    key = mode if mode in THEMES else current_mode()
    return THEMES[key]


def theme_base_mode(mode: str | None = None) -> str:
    """主题 id → 明暗基色（下载器、播放器等只关心 light/dark 的模块使用）。"""
    key = mode if mode in THEMES else current_mode()
    return "dark" if THEMES.get(key, LIGHT).get("mode") == "dark" else "light"


def brand_pixmap(size: int = 38, mode: str | None = None) -> QPixmap:
    """DSLB 品牌图标：品牌蓝渐变 squircle 上的对称展开书本（0.70.1）。

    全部几何竖直、左右对称、居中；16/24/32px 托盘尺寸省略浅色页线，
    保留白色书页轮廓 + 蓝色书脊，避免细线糊成一片。
    """
    px = max(8, int(size))
    s = px / 256.0
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    def _path(commands):
        path = QPainterPath()
        for cmd, pts in commands:
            if cmd == "M":
                path.moveTo(pts[0] * s, pts[1] * s)
            elif cmd == "L":
                path.lineTo(pts[0] * s, pts[1] * s)
            elif cmd == "C":
                path.cubicTo(
                    pts[0] * s, pts[1] * s, pts[2] * s, pts[3] * s, pts[4] * s, pts[5] * s
                )
            elif cmd == "Z":
                path.closeSubpath()
        return path

    outer = QPainterPath()
    outer.addRoundedRect(QRectF(8 * s, 8 * s, 240 * s, 240 * s), 56 * s, 56 * s)
    bg = QLinearGradient(QPointF(72 * s, 8 * s), QPointF(160 * s, 248 * s))
    bg.setColorAt(0.0, QColor("#7CC5FF"))
    bg.setColorAt(0.42, QColor("#3E8DFF"))
    bg.setColorAt(0.86, QColor("#1260EE"))
    bg.setColorAt(1.0, QColor("#0B4ACC"))
    p.fillPath(outer, bg)

    glow = QRadialGradient(QPointF(73 * s, 34 * s), 115 * s)
    glow.setColorAt(0.0, QColor(255, 255, 255, 82))
    glow.setColorAt(0.58, QColor(255, 255, 255, 0))
    glow.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillPath(outer, glow)

    border = QPen(QColor(255, 255, 255, 56))
    border.setWidthF(max(0.6, 2.0 * s))
    p.setPen(border)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(outer)

    left_page = _path([
        ("M", (128, 78)),
        ("C", (110, 66, 86, 64, 64, 70)),
        ("L", (64, 172)),
        ("C", (86, 166, 110, 168, 128, 180)),
        ("Z", ()),
    ])
    right_page = _path([
        ("M", (128, 78)),
        ("C", (146, 66, 170, 64, 192, 70)),
        ("L", (192, 172)),
        ("C", (170, 166, 146, 168, 128, 180)),
        ("Z", ()),
    ])
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 245))
    p.drawPath(left_page)
    p.setBrush(QColor(255, 255, 255, 255))
    p.drawPath(right_page)

    spine = QPen(QColor("#2E7BF2"))
    spine.setWidthF(max(1.2, 5.0 * s))
    spine.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(spine)
    p.drawLine(QPointF(128 * s, 82 * s), QPointF(128 * s, 178 * s))

    if px > 32:
        lines = QPen(QColor("#BCE0FF"))
        lines.setWidthF(max(1.0, 4.0 * s))
        lines.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(lines)
        for path in (
            _path([("M", (84, 98)), ("C", (98, 96, 110, 99, 118, 104))]),
            _path([("M", (84, 122)), ("C", (98, 120, 110, 123, 118, 128))]),
            _path([("M", (84, 146)), ("C", (98, 144, 110, 147, 118, 152))]),
            _path([("M", (172, 98)), ("C", (158, 96, 146, 99, 138, 104))]),
            _path([("M", (172, 122)), ("C", (158, 120, 146, 123, 138, 128))]),
            _path([("M", (172, 146)), ("C", (158, 144, 146, 147, 138, 152))]),
        ):
            p.drawPath(path)
    p.end()
    return pm


# ---------------------------------------------------------------- contours
# 等高线底纹：Hero Patterns — Topography（Steve Schoger，CC BY 4.0）
# 源文件：docs/assets/heropatterns_topography.svg（600×600 无缝矢量图案，https://heropatterns.com/svg/topography.svg）
# 由 tools/build_contour_assets.py 以 1200×1200 渲染并分别染成浅色蓝 #2D5FA9 / 深色夜览灰蓝 #7A94C4，
# 生成 ui/assets/contour_light.png、contour_dark.png（透明底、无缝平铺瓷砖）。
# 许可：CC BY 4.0（要求署名）——署名见 AboutDialog、CONTOUR_LICENSE.txt、docs/OPEN_SOURCE.md、README。
_ASSET_DIR = Path(__file__).with_name("assets")
_PIX_CACHE: dict[str, QPixmap] = {}
_TILE_CACHE: dict[tuple[str, int], QPixmap] = {}
TILE_SIZE = 560


def contour_pixmap(mode: str | None = None) -> QPixmap:
    key = mode if mode in THEMES else current_mode()
    pix = _PIX_CACHE.get(key)
    if pix is None:
        pix = QPixmap(str(_ASSET_DIR / f"contour_{key}.png"))
        _PIX_CACHE[key] = pix
    return pix


def clear_contour_cache() -> None:
    _PIX_CACHE.clear()
    _TILE_CACHE.clear()


def _tile_pixmap(mode: str) -> QPixmap:
    """把 1200px 源瓷砖缩到显示尺寸 560px 并缓存（SmoothTransformation，保持无缝）。"""
    key = (mode, TILE_SIZE)
    tile = _TILE_CACHE.get(key)
    if tile is None:
        src = contour_pixmap(mode)
        if src.isNull():
            tile = QPixmap()
        else:
            tile = src.scaled(TILE_SIZE, TILE_SIZE, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        _TILE_CACHE[key] = tile
    return tile


def _draw_tiled(painter: QPainter, mode: str, rect: QRectF, *, offset_x: int = 0, offset_y: int = 0) -> None:
    """按无缝瓷砖平铺等高线底纹（Hero Patterns Topography 设计为四方连续）。"""
    tile = _tile_pixmap(mode)
    if tile.isNull() or rect.width() <= 0 or rect.height() <= 0:
        return
    ts = TILE_SIZE
    x0 = rect.left() + (offset_x % ts) - ts
    y0 = rect.top() + (offset_y % ts) - ts
    painter.save()
    painter.setClipRect(rect)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    y = y0
    while y < rect.bottom():
        x = x0
        while x < rect.right():
            painter.drawPixmap(int(x), int(y), tile)
            x += ts
        y += ts
    painter.restore()


class ContourBackground(QWidget):
    """主内容区底：主题基色 + Hero Patterns Topography 无缝蓝色等高线底纹（浅色清晰可见）。
    mode 可固定 \"dark\"/\"light\"（播放器等固定深色的窗口用），默认跟随当前主题。"""

    def __init__(self, parent=None, *, mode: str | None = None):
        super().__init__(parent)
        self._contour_mode = mode if mode in THEMES else None
        self._surface_alpha = 1.0

    def set_mode(self, mode: str | None) -> None:
        """运行时切换底纹主题（播放器可在深/浅色间即时切换）。"""
        new_mode = mode if mode in THEMES else None
        if new_mode != self._contour_mode:
            self._contour_mode = new_mode
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        t = tokens(self._contour_mode)
        p = QPainter(self)
        # 0.51.2 极简：去掉等高线底纹与分界线，只保留干净的 Apple 风格画布。
        c = QColor(t["base"])
        c.setAlphaF(max(0.0, min(1.0, self._surface_alpha)))
        p.fillRect(self.rect(), c)
        p.end()

    def set_surface_alpha(self, alpha: float) -> None:
        """自定义背景图启用时降低自身表面不透明度（0 = 完全透明让底层图片透出）。"""
        value = max(0.0, min(1.0, float(alpha)))
        if value != self._surface_alpha:
            self._surface_alpha = value
            self.update()


class AppCanvas(QWidget):
    """主窗口最底层画布：主题底色 + 可选自定义背景图（可见度 0–1，铺满裁切）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mode: str | None = None
        self._image_path = ""
        self._image = QPixmap()
        self._scaled = QPixmap()
        self._scaled_key: tuple | None = None
        self._visibility = 0.0

    def set_background(self, image_path: str, visibility: float, mode: str | None = None) -> None:
        self._mode = mode if mode in THEMES else None
        path = str(image_path or "")
        v = max(0.0, min(1.0, float(visibility or 0.0)))
        if path != self._image_path:
            self._image_path = path
            self._image = QPixmap(path) if path else QPixmap()
            self._scaled = QPixmap()
            self._scaled_key = None
        self._visibility = v if not self._image.isNull() else 0.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        t = tokens(self._mode)
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(t["base"]))
        if not self._image.isNull() and self._visibility > 0 and self.width() > 0 and self.height() > 0:
            key = (self._image.cacheKey(), self.width(), self.height())
            if self._scaled_key != key:
                self._scaled = self._image.scaled(
                    self.size(),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self._scaled_key = key
            x = (self._scaled.width() - self.width()) // 2
            y = (self._scaled.height() - self.height()) // 2
            p.setOpacity(self._visibility)
            p.drawPixmap(-x, -y, self._scaled)
            p.setOpacity(1.0)
        p.end()


# 兼容旧导入名
EndfieldPaper = ContourBackground


class SidebarPanel(QFrame):
    """深色轨道：墨蓝/夜蓝纵向渐变 + 低透明度同款等高线底纹 + 右边界细线。"""

    def paintEvent(self, event) -> None:  # noqa: N802
        t = tokens()
        p = QPainter(self)
        # 0.51.2 极简：纯色侧栏，无等高线、无右侧竖线。
        c = QColor(t["sidebar_bg"])
        alpha = getattr(self, "_surface_alpha", 1.0)
        c.setAlphaF(max(0.0, min(1.0, float(alpha))))
        p.fillRect(self.rect(), c)
        p.end()

    def set_surface_alpha(self, alpha: float) -> None:
        value = max(0.0, min(1.0, float(alpha)))
        if value != getattr(self, "_surface_alpha", 1.0):
            self._surface_alpha = value
            self.update()


class CutCornerButton(QPushButton):
    """切角=可点击：右下 45° 切角按钮，随当前主题读取颜色（primary / ghost / dark）。"""

    def __init__(
        self, text: str = "", parent=None, *, variant: str = "primary", cut: int = 9, circle: bool = False
    ):
        super().__init__(text, parent)
        self._variant = variant
        self._cut = int(cut)
        self._circle = bool(circle)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMinimumHeight(34)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        w = fm.horizontalAdvance(self.text()) + 30
        if not self.icon().isNull():
            w += 22
        return QSize(max(w, 72), max(34, fm.height() + 16))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def _colors(self, t: dict[str, Any], enabled: bool, hover: bool, down: bool) -> tuple[QColor, QColor, QColor, bool]:
        if self._variant == "dark":
            if not enabled:
                return QColor(t["disabled_bg"]), QColor(t["disabled_fg"]), QColor(t["disabled_border"]), True
            bg = QColor(t["ink"]) if not hover else QColor(t["accent_deep"])
            if down:
                bg = QColor(t["accent"])
            fg = QColor(t["paper"]) if not hover else QColor(t["accent_ink"])
            return bg, fg, QColor(t["ink"]), False
        if self._variant == "ghost":
            if not enabled:
                return QColor(t["disabled_bg"]), QColor(t["disabled_fg"]), QColor(t["disabled_border"]), True
            if down:
                return QColor(t["accent_soft"]), QColor(t["accent"]), QColor(t["accent_soft"]), False
            if hover:
                return QColor(t["hover_bg"]), QColor(t["ink"]), QColor(t["hover_bg"]), False
            return QColor(0, 0, 0, 0), QColor(t["ink"]), QColor(0, 0, 0, 0), False
        # primary
        if not enabled:
            return QColor(t["disabled_bg"]), QColor(t["disabled_fg"]), QColor(t["disabled_border"]), True
        if down:
            return QColor(t["accent_deep"]), QColor(t["accent_ink"]), QColor(t["accent_deep"]), False
        if hover:
            return QColor(t["accent_hover"]), QColor(t["accent_ink"]), QColor(t["accent_hover"]), False
        return QColor(t["accent"]), QColor(t["accent_ink"]), QColor(t["accent"]), False

    def paintEvent(self, event) -> None:  # noqa: N802
        t = tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self._circle:
            radius = min(r.height() / 2.0, r.width() / 2.0)
        else:
            radius = min(10.0, r.height() / 2.0, r.width() / 2.0)
        enabled = self.isEnabled()
        hover = self.underMouse() and enabled
        down = self.isDown() and enabled
        bg, fg, border, stroked = self._colors(t, enabled, hover, down)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, radius, radius)
        if stroked:
            p.setPen(QPen(border, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, radius, radius)
        font = self.font()
        if self._variant == "primary":
            font.setWeight(QFont.Weight.Bold)
        p.setFont(font)
        p.setPen(fg)
        fm = QFontMetrics(font)
        text = self.text()
        has_text = bool(text)
        tw = fm.horizontalAdvance(text)
        icon = self.icon()
        iw = max(1, self.iconSize().width()) if not icon.isNull() else 0
        gap = 6 if (iw and has_text) else 0
        total = iw + gap + tw
        x = r.center().x() - total / 2.0
        if iw:
            mode = icon.Mode.Normal if enabled else icon.Mode.Disabled
            pm = icon.pixmap(iw, iw, mode, icon.State.Off)
            ph = pm.height() / max(1.0, pm.devicePixelRatio())
            # 0.54.2：纯图标（如导入 +）必须水平/垂直都严格居中，不再给隐藏文字预留 gap。
            p.drawPixmap(int(round(x)), int(round(r.center().y() - ph / 2.0)), pm)
            x += iw + gap
        if has_text:
            p.drawText(
                QRectF(x, r.top(), tw + 4, r.height()),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                text,
            )
        if self.hasFocus():
            p.setPen(QPen(border, 1.0, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r, radius, radius)
        p.end()
