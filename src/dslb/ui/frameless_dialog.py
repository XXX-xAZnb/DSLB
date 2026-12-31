"""无边框子窗口基类：与主窗口统一的无边框标题栏、拖动/双击最大化、DWM 圆角描边投影、7px 边缘缩放。"""
from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, QTimer, Qt
from PySide6.QtGui import QColor, QCursor, QGuiApplication
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .app_icons import AppIcons
from .endfield import tokens

_OPEN_MODELESS_DIALOGS: set[QDialog] = set()


class _ResizeGrip(QWidget):
    """无边框窗口边缘/四角缩放手柄：不依赖原生 WM_NCHITTEST 样式，所有子窗口都能用鼠标拖动缩放。"""

    _CURSORS = {
        "l": Qt.CursorShape.SizeHorCursor,
        "r": Qt.CursorShape.SizeHorCursor,
        "t": Qt.CursorShape.SizeVerCursor,
        "b": Qt.CursorShape.SizeVerCursor,
        "tl": Qt.CursorShape.SizeFDiagCursor,
        "br": Qt.CursorShape.SizeFDiagCursor,
        "tr": Qt.CursorShape.SizeBDiagCursor,
        "bl": Qt.CursorShape.SizeBDiagCursor,
    }

    def __init__(self, parent: QWidget, edges: str):
        super().__init__(parent)
        self._edges = edges
        self._active = False
        self._start_global = QPoint()
        self._start_geo = QRect()
        self.setObjectName("dialogResizeGrip")
        self.setCursor(self._CURSORS.get(edges, Qt.CursorShape.SizeFDiagCursor))
        self.setMouseTracking(True)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setStyleSheet("background: transparent;")
        self.setToolTip("拖动调整窗口大小")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._active = True
            self._start_global = event.globalPosition().toPoint()
            self._start_geo = self.parentWidget().geometry()
            self.grabMouse()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._active and (event.buttons() & Qt.MouseButton.LeftButton):
            window = self.parentWidget()
            if window is None:
                return
            pos = event.globalPosition().toPoint()
            dx = pos.x() - self._start_global.x()
            dy = pos.y() - self._start_global.y()
            start = self._start_geo
            min_w = max(120, window.minimumWidth())
            min_h = max(80, window.minimumHeight())
            g = QRect(start)
            if "l" in self._edges:
                g.setLeft(min(start.left() + dx, start.right() - min_w + 1))
            if "r" in self._edges:
                g.setRight(max(start.left() + min_w - 1, start.right() + dx))
            if "t" in self._edges:
                g.setTop(min(start.top() + dy, start.bottom() - min_h + 1))
            if "b" in self._edges:
                g.setBottom(max(start.top() + min_h - 1, start.bottom() + dy))
            window.setGeometry(g)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._active:
            self._active = False
            self.releaseMouse()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def show_modeless_dialog(dialog: QDialog) -> None:
    """非阻塞显示子窗口并保活引用，关闭后自动释放；主窗口/播放器/阅读器/选择窗口互不阻塞。"""
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    _OPEN_MODELESS_DIALOGS.add(dialog)

    def _release(*_args, d=dialog):
        _OPEN_MODELESS_DIALOGS.discard(d)
        try:
            d.deleteLater()
        except RuntimeError:
            pass

    try:
        dialog.finished.connect(_release)
    except (AttributeError, TypeError):
        pass
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()


class FramelessDialog(QDialog):
    """所有子窗口共用：自带标题栏（DS 标记 + 标题 + 最小化/最大化/关闭），DWM 圆角边框跟随主题。"""

    def __init__(
        self,
        parent=None,
        *,
        title: str = "",
        dark: bool = False,
        minimizable: bool = True,
        maximizable: bool = True,
        resizable: bool = True,
        closable: bool = True,
        embedded: bool = False,
    ):
        super().__init__(parent)
        self._embedded = bool(embedded)
        self._dark_dialog = bool(dark)
        self._resizable = bool(resizable) and not self._embedded
        self._minimizable = bool(minimizable)
        self._maximizable = bool(maximizable)
        self._frameless_maximized = False
        self._normal_geometry = None
        self._drag_offset: QPoint | None = None
        if self._embedded:
            # 作为主窗口内容区页面使用：不创建自定义标题栏、缩放握柄和原生窗口样式。
            self.setWindowFlags(Qt.WindowType.Widget)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)
            self.header = None
            self.title_label = None
            self.body = self
            self.body_layout = outer
            self._resize_grips: list[_ResizeGrip] = []
            return
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.header = QFrame(self)
        self.header.setObjectName("dialogHeader")
        self.header.setFixedHeight(34)
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(14, 0, 0, 0)
        hl.setSpacing(8)
        self._brand = QLabel("DS", self.header)
        self._brand.setObjectName("dialogBrand")
        self._brand.setFixedSize(24, 18)
        self._brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._brand.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # 0.54 极简：子窗口头不再显示 DS 品牌小块，只留标题与窗口按钮。
        self._brand.hide()
        self.title_label = QLabel(title or (super().windowTitle() or ""), self.header)
        self.title_label.setObjectName("dialogTitle")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        hl.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
        hl.addStretch(1)

        icon_color = "#DCE8F8" if self._dark_dialog else str(tokens().get("ink", "#0B1424"))

        def _win_btn(name: str, icon_name: str, tip: str, slot) -> QPushButton:
            b = QPushButton(self.header)
            b.setObjectName(name)
            b.setProperty("iconName", icon_name)
            b.setIcon(AppIcons.get(icon_name, icon_color))
            b.setIconSize(QSize(16, 16))
            b.setFixedSize(40, 28)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(slot)
            hl.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
            return b

        self.btn_dlg_min = _win_btn("windowButton", "minimize", "最小化", self.showMinimized) if minimizable else None
        self.btn_dlg_max = _win_btn("windowButton", "maximize", "最大化 / 还原（双击标题栏）", self._toggle_maximize) if maximizable else None
        if self.btn_dlg_min is None and maximizable:
            # 不可最小化时也给最大化留位置（一般不用）
            pass
        self.btn_dlg_close = _win_btn("windowCloseButton", "close", "关闭窗口", self.close) if closable else None
        self.header.installEventFilter(self)
        outer.addWidget(self.header)

        self.body = QWidget(self)
        self.body.setObjectName("dialogBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)
        outer.addWidget(self.body, 1)
        self._resize_grips: list[_ResizeGrip] = []
        if self._resizable:
            for edges in ("l", "r", "t", "b", "tl", "tr", "bl", "br"):
                self._resize_grips.append(_ResizeGrip(self, edges))
            self._layout_resize_grips()
        if title:
            self.setWindowTitle(title)

    # --------------------------------------------------------------- title
    def setWindowTitle(self, title: str) -> None:  # noqa: N802
        super().setWindowTitle(title)
        if getattr(self, "title_label", None) is not None:
            self.title_label.setText(title or "")

    # ------------------------------------------------------- window controls
    def _is_maximized(self) -> bool:
        return bool(self._frameless_maximized or self.isMaximized())

    def _layout_resize_grips(self) -> None:
        if getattr(self, "_embedded", False):
            return
        grips = getattr(self, "_resize_grips", None)
        if not grips:
            return
        visible = bool(self._resizable and not self._is_maximized() and not self.isFullScreen())
        if not visible:
            for grip in grips:
                grip.hide()
            return
        w, h = max(1, self.width()), max(1, self.height())
        b = 7
        for grip in grips:
            e = grip._edges
            if e == "l":
                rect = (0, b, b, max(1, h - 2 * b))
            elif e == "r":
                rect = (max(0, w - b), b, b, max(1, h - 2 * b))
            elif e == "t":
                rect = (b, 0, max(1, w - 2 * b), b)
            elif e == "b":
                rect = (b, max(0, h - b), max(1, w - 2 * b), b)
            elif e == "tl":
                rect = (0, 0, b, b)
            elif e == "tr":
                rect = (max(0, w - b), 0, b, b)
            elif e == "bl":
                rect = (0, max(0, h - b), b, b)
            else:
                rect = (max(0, w - b), max(0, h - b), b, b)
            grip.setGeometry(*rect)
            grip.show()
            grip.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._layout_resize_grips()

    def _toggle_maximize(self) -> None:
        if self.isMinimized() or not self._resizable:
            return
        if self._is_maximized():
            target = self._normal_geometry
            self._frameless_maximized = False
            if target is not None:
                self.setGeometry(target)
            else:
                self.showNormal()
        else:
            self._normal_geometry = self.geometry()
            screen = QGuiApplication.screenAt(self.frameGeometry().center()) or QGuiApplication.primaryScreen()
            if screen is not None:
                self.setGeometry(screen.availableGeometry())
            else:
                self.showMaximized()
            self._frameless_maximized = True
        self._update_max_button()
        self._layout_resize_grips()
        QTimer.singleShot(0, self._apply_dwm_frame)

    def _title_icon_color(self) -> str:
        return "#DCE8F8" if self._dark_dialog else str(tokens().get("ink", "#0B1424"))

    def refresh_title_icons(self) -> None:
        color = self._title_icon_color()
        for btn in (getattr(self, "btn_dlg_min", None), getattr(self, "btn_dlg_close", None)):
            if btn is not None:
                name = btn.property("iconName")
                if name:
                    btn.setIcon(AppIcons.get(str(name), color))
        self._update_max_button()

    def set_dark_dialog(self, dark: bool) -> None:
        """播放器浅色主题时同步标题栏图标/窗口边框（标题栏 QSS 由播放器本地样式覆盖）。"""
        dark = bool(dark)
        if self._dark_dialog == dark:
            return
        self._dark_dialog = dark
        self.refresh_title_icons()
        self._apply_dwm_frame()

    def _update_max_button(self) -> None:
        if getattr(self, "btn_dlg_max", None) is None:
            return
        color = self._title_icon_color()
        icon = "restore" if self._is_maximized() else "maximize"
        self.btn_dlg_max.setProperty("iconName", icon)
        self.btn_dlg_max.setIcon(AppIcons.get(icon, color))

    def _apply_dwm_frame(self) -> None:
        """Windows 11 原生 DWM 圆角 + 主题 1px 描边 + 系统投影（与主窗口一致）。"""
        if getattr(self, "_embedded", False) or sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            dwm = ctypes.windll.dwmapi
            set_attr = dwm.DwmSetWindowAttribute
            set_attr.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
            set_attr.restype = ctypes.c_long
            maximized = self._is_maximized() or self.isFullScreen()
            pref = ctypes.c_int(1 if maximized else 2)  # DWMWCP_DONOTROUND / DWMWCP_ROUND
            set_attr(ctypes.c_void_p(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
            if self._dark_dialog:
                c = QColor("#243C5A")
            else:
                c = QColor(tokens().get("window_border", tokens()["hair"]))
            colorref = ctypes.c_uint(c.red() | (c.green() << 8) | (c.blue() << 16))
            set_attr(ctypes.c_void_p(hwnd), 34, ctypes.byref(colorref), ctypes.sizeof(colorref))
        except Exception:
            pass

    def _apply_native_window_styles(self) -> None:
        """补全无边框弹窗的原生样式：最小化/最大化/可缩放 + 任务栏按钮（WS_EX_APPWINDOW）。

        QDialog 加 FramelessWindowHint 后默认只有 WS_POPUP|WS_SYSMENU，没有 WS_MINIMIZEBOX / WS_EX_APPWINDOW，
        最小化时不会进入 Windows 任务栏，而会缩成屏幕角落的小残条。这里按窗口能力补上原生位，
        并让非模态子窗口（播放器、阅读器、合集列表）拥有独立任务栏按钮，可正常最小化/从任务栏还原。
        """
        if getattr(self, "_embedded", False) or sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            get_long = user32.GetWindowLongPtrW
            get_long.restype = ctypes.c_longlong
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            set_long = user32.SetWindowLongPtrW
            set_long.restype = ctypes.c_longlong
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
            GWL_STYLE, GWL_EXSTYLE = -16, -20
            WS_MINIMIZEBOX, WS_MAXIMIZEBOX = 0x00020000, 0x00010000
            WS_THICKFRAME, WS_SYSMENU = 0x00040000, 0x00080000
            WS_EX_APPWINDOW, WS_EX_TOOLWINDOW = 0x00040000, 0x00000080
            old_style = int(get_long(ctypes.c_void_p(hwnd), GWL_STYLE)) & 0xFFFFFFFF
            old_ex = int(get_long(ctypes.c_void_p(hwnd), GWL_EXSTYLE)) & 0xFFFFFFFF
            style = old_style | WS_SYSMENU
            if self._minimizable:
                style |= WS_MINIMIZEBOX
            if self._maximizable:
                style |= WS_MAXIMIZEBOX
            if self._resizable:
                style |= WS_THICKFRAME
            ex = old_ex
            # 非模态子窗口（播放器/阅读器/合集列表）进入任务栏；模态设置类弹窗保持原样
            if self._minimizable and not self.isModal():
                ex = (ex | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW
            if style != old_style or ex != old_ex:
                set_long(ctypes.c_void_p(hwnd), GWL_STYLE, style)
                set_long(ctypes.c_void_p(hwnd), GWL_EXSTYLE, ex)
                # 仅刷新非客户区样式，不移动/不改大小/不激活/不改变 Z 序
                user32.SetWindowPos(ctypes.c_void_p(hwnd), 0, 0, 0, 0, 0, 0x37)
        except Exception:
            pass

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if getattr(self, "_embedded", False):
            return
        self._layout_resize_grips()
        self._apply_native_window_styles()
        QTimer.singleShot(0, self._apply_dwm_frame)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if getattr(self, "_embedded", False):
            return
        if event.type() == QEvent.Type.WindowStateChange:
            if self.isMaximized() or self.isFullScreen():
                self._frameless_maximized = False
            self._update_max_button()
            self._apply_dwm_frame()
            self._layout_resize_grips()

    # ------------------------------------------------------------- dragging
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, "header", None):
            et = event.type()
            if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if et == QEvent.Type.MouseMove and self._drag_offset is not None:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    if not self._is_maximized() and not self.isFullScreen():
                        self.move(event.globalPosition().toPoint() - self._drag_offset)
                    return True
            if et == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
                return True
            if et == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                self._drag_offset = None
                self._toggle_maximize()
                return True
        return super().eventFilter(obj, event)

    def nativeEvent(self, eventType, message):  # noqa: N802
        """Windows 无边框边缘 7px 拖动缩放（与主窗口一致；最大化/全屏时禁用）。"""
        if (
            not getattr(self, "_embedded", False)
            and
            self._resizable
            and sys.platform == "win32"
            and not self._is_maximized()
            and not self.isFullScreen()
            and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG")
        ):
            try:
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0084:  # WM_NCHITTEST
                    pos = self.mapFromGlobal(QCursor.pos())
                    b = 7
                    left = pos.x() < b
                    right = pos.x() >= self.width() - b
                    top = pos.y() < b
                    bottom = pos.y() >= self.height() - b
                    ht = 0
                    if top and left:
                        ht = 13
                    elif top and right:
                        ht = 14
                    elif bottom and left:
                        ht = 16
                    elif bottom and right:
                        ht = 17
                    elif left:
                        ht = 10
                    elif right:
                        ht = 11
                    elif top:
                        ht = 12
                    elif bottom:
                        ht = 15
                    if ht:
                        return True, ht
            except Exception:
                pass
        return super().nativeEvent(eventType, message)
