"""内置媒体播放窗口：QtMultimedia（FFmpeg 后端）播放库内视频/音频，支持播放列表、续播进度。"""
from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRectF, QSize, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontMetrics, QImage, QKeyEvent, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSlider,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core import shell as shell_ops
from ..core.catalog import Catalog
from ..core.kinds import AUDIO_EXT
from ..core.mpv_engine import MpvEngine, mpv_available, mpv_import_error
from ..core.player_prefs import VIDEO_SETTING_FIELDS, PlayerPrefs, load_player_prefs, update_player_prefs
from .frameless_dialog import FramelessDialog
from .player_theme import (
    build_player_combo_view_qss,
    build_player_palette,
    build_player_qss,
    normalize_player_theme,
    player_tokens,
)
from .icons import KindIconFactory
from .player_icons import player_icon
from .player_settings_popup import PlayerSettingsPopup
from .models import format_size

_SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)


def _fmt_ms(ms: int | float) -> str:
    total = max(0, int((ms or 0) // 1000))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _asset_label(asset: dict) -> str:
    try:
        meta = json.loads(asset.get("meta_json") or "{}")
    except (TypeError, ValueError):
        meta = {}
    title = meta.get("display_title") or meta.get("title") if isinstance(meta, dict) else None
    name = str(title or asset.get("original_name") or Path(str(asset.get("rel_path") or "")).name)
    return name


def _asset_sub(asset: dict) -> str:
    try:
        meta = json.loads(asset.get("meta_json") or "{}")
    except (TypeError, ValueError):
        meta = {}
    parts: list[str] = []
    if isinstance(meta, dict):
        artist = meta.get("artist") or meta.get("creator") or meta.get("author")
        album = meta.get("album")
        if artist:
            parts.append(str(artist))
        if album:
            parts.append(f"《{album}》")
    fmt = str(asset.get("format") or "").upper()
    if fmt:
        parts.append(fmt)
    size = int(asset.get("size") or 0)
    if size:
        parts.append(format_size(size))
    return " · ".join(parts)


class _BaseVideoSurface(QFrame):
    """视频画布基类：左键单击/双击信号（由对话框做单双击消歧：单击暂停、双击全屏）。"""

    clicked = Signal()
    doubleClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._press_pos: QPoint | None = None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            delta = (event.position().toPoint() - self._press_pos).manhattanLength()
            self._press_pos = None
            if delta <= 6:
                self.clicked.emit()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class VideoSurface(_BaseVideoSurface):
    """自绘视频画布：接收 QVideoSink 的 QVideoFrame，转 QImage 后按比例居中绘制。

    不使用 QVideoWidget：本机 PySide6 6.12.1 ffmpeg 后端下 QVideoWidget 收到 RGBA 纹理但不出画
    （只有声音、画面区始终是背景色）；QVideoFrame.toImage() + QWidget.paintEvent 稳定出画，
    实测 1080p HEVC 约 23fps，转图平均约 2.7ms/帧。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("playerVideo")
        self.setMinimumSize(320, 180)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._image: QImage | None = None
        self._scaled: QImage | None = None

    def clear_frame(self) -> None:
        self._image = None
        self._scaled = None
        self.update()

    def set_frame(self, frame) -> None:
        if frame is None or not frame.isValid():
            return
        try:
            img = frame.toImage()
        except Exception:
            return
        if img.isNull():
            return
        self._image = img
        self._rescale()
        self.update()

    def _rescale(self) -> None:
        if self._image is None:
            self._scaled = None
            return
        w, h = max(1, self.width()), max(1, self.height())
        self._scaled = self._image.scaled(
            w, h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._rescale()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        # 视频画布（含浅色播放器主题）均保持近黑，保证画面判断与黑边一致
        painter.fillRect(self.rect(), QColor("#080B10"))
        if self._scaled is None or self._scaled.isNull():
            painter.setPen(QColor("#9AA7B9"))
            painter.drawText(
                self.rect(), int(Qt.AlignmentFlag.AlignCenter),
                "内置视频画面 · 等待视频帧",
            )
        else:
            x = max(0, (self.width() - self._scaled.width()) // 2)
            y = max(0, (self.height() - self._scaled.height()) // 2)
            painter.drawImage(x, y, self._scaled)
        painter.end()


class MpvVideoSurface(_BaseVideoSurface):
    """libmpv 原生渲染画布：提供真实 HWND，mpv gpu-next/D3D11 直接嵌入绘制。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("playerVideo")
        self.setMinimumSize(320, 180)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setStyleSheet("background-color:#080B10;")

    def clear_frame(self) -> None:
        self.update()


class SeekSlider(QSlider):
    """播放器进度条：点击任意位置直达 + 按住拖动实时预览、松开后跳转。"""

    def __init__(self, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self._drag_active = False
        self.setFixedHeight(24)
        self.setPageStep(10000)
        self.setSingleStep(1000)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _value_at(self, x: float) -> int:
        span = max(1.0, float(self.width()) - 12.0)
        ratio = max(0.0, min(1.0, (float(x) - 6.0) / span))
        if self.invertedAppearance():
            ratio = 1.0 - ratio
        lo, hi = int(self.minimum()), int(self.maximum())
        return int(round(lo + ratio * (hi - lo)))

    def _apply_position(self, x: float) -> None:
        value = self._value_at(x)
        if value != self.value():
            self.setValue(value)
        self.sliderMoved.emit(value)

    def _set_down_silent(self, down: bool) -> None:
        # 屏蔽 setSliderDown 可能自带的信号，统一由下面显式 emit，确保跨平台只触发一次
        self.blockSignals(True)
        self.setSliderDown(down)
        self.blockSignals(False)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > self.minimum():
            self._drag_active = True
            self._set_down_silent(True)
            self.sliderPressed.emit()
            self._apply_position(event.position().x())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_active and (event.buttons() & Qt.MouseButton.LeftButton):
            self._apply_position(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_active:
            self._drag_active = False
            self._apply_position(event.position().x())
            self._set_down_silent(False)
            self.sliderReleased.emit()  # 仅一次提交 seek
            event.accept()
            return
        super().mouseReleaseEvent(event)


class VolumeSlider(SeekSlider):
    """音量条：同样支持点击任意位置直达 + 按住拖动；值变化经 valueChanged 直接驱动音量。"""

    def __init__(self, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self.setPageStep(5)
        self.setSingleStep(5)
        self.setFixedWidth(96)
        self.setToolTip("音量（点击/拖动调节；↑/↓ 键 ±5%）")


class PlayerBackdrop(QWidget):
    """0.47.0 播放器窗口背景：极简的深/浅色垂直渐变 + 顶部微弱柔光，不使用等高线底纹。"""

    def __init__(self, parent=None, mode: str = "dark"):
        super().__init__(parent)
        self._mode = normalize_player_theme(mode)
        self.setObjectName("playerBackdrop")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def set_mode(self, mode: str) -> None:
        mode = normalize_player_theme(mode)
        if mode != self._mode:
            self._mode = mode
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        w = max(1, rect.width())
        h = max(1, rect.height())
        if self._mode == "light":
            top, bottom = QColor("#F8FBFF"), QColor("#E4ECF6")
            glow = QColor(255, 255, 255, 200)
            grad = QLinearGradient(0, 0, 0, h)
            grad.setColorAt(0.0, top)
            grad.setColorAt(1.0, bottom)
            p.fillRect(rect, grad)
            # 浅色主题保留顶部柔和柔光
            radial = QRadialGradient(w * 0.5, -h * 0.2, max(w, h) * 0.95)
            radial.setColorAt(0.0, glow)
            radial.setColorAt(1.0, QColor(glow.red(), glow.green(), glow.blue(), 0))
            p.fillRect(rect, radial)
        else:
            # 用户最终要求：深色播放器背景直接纯黑（去掉渐变/柔光/暗角），更干净直接
            p.fillRect(rect, QColor("#000000"))
        p.end()


class _PlayerOsd(QWidget):
    """独立顶层透明提示窗：自绘圆角深色胶囊，位于 mpv 原生 HWND 之上，避免兄弟 QLabel 被重绘撕成重影/乱码。"""

    def __init__(self, parent=None):
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
        )
        super().__init__(parent, flags)
        self._text = ""
        font = QFont(self.font())
        font.setPixelSize(14)
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)
        self.setObjectName("playerOsd")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._osd_theme = player_tokens("dark")

    def set_theme(self, mode: str) -> None:
        self._osd_theme = player_tokens(mode)
        self.update()

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:  # noqa: N802
        self._text = text or ""
        self.setAccessibleName(self._text)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        width = max(48, fm.horizontalAdvance(self._text) + 34)
        height = max(36, fm.height() + 18)
        return QSize(width, height)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        t = self._osd_theme
        bg = QColor(t["osd_bg"])
        bg.setAlpha(int(t["osd_alpha"]))
        p.setPen(QPen(QColor(t["osd_border"]), 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(rect, 6.0, 6.0)
        p.setPen(QColor(t["osd_fg"]))
        p.setFont(self.font())
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self._text)
        p.end()


def _choose_player_backend() -> str:
    explicit = os.environ.get("DSLB_PLAYER_BACKEND", "").strip().lower()
    if explicit == "qt":
        return "qt"
    if explicit == "mpv":
        return "mpv" if mpv_available() else "qt"
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return "qt"
    return "mpv" if mpv_available() else "qt"


class MediaPlayerDialog(FramelessDialog):
    def __init__(
        self,
        catalog: Catalog,
        vault_root: str | Path,
        item_id: str,
        *,
        assets: list[dict] | None = None,
        start_asset_id: int | None = None,
        parent=None,
        auto_play: bool = True,
        prefs: PlayerPrefs | None = None,
    ):
        super().__init__(parent, dark=True, resizable=True)
        # 0.54 极简：播放器内部已有标题行，外框不再重复显示窗口标题；保留可拖动区域和窗口按钮。
        if getattr(self, "title_label", None) is not None:
            self.title_label.hide()
        self.prefs = prefs if prefs is not None else load_player_prefs()
        self._player_theme = normalize_player_theme(self.prefs.player_theme)
        self._pt = player_tokens(self._player_theme)
        self._playing_visual = False
        self._settings_popup: PlayerSettingsPopup | None = None
        self.catalog = catalog
        self.root = Path(vault_root)
        self.item_id = item_id
        self.item = catalog.get_item(item_id) or {}
        all_assets = assets if assets is not None else catalog.list_assets(item_id)
        self.assets = [
            a for a in all_assets if str(a.get("kind") or "").lower() in ("video", "audio")
        ]
        self.assets.sort(key=self._sort_key)
        if not self.assets:
            raise ValueError("这个条目没有可播放的视频或音频文件")
        self._removed_vault_ids: set[int] = set()
        self._index = 0
        if start_asset_id is not None:
            for i, asset in enumerate(self.assets):
                if int(asset["id"]) == int(start_asset_id):
                    self._index = i
                    break
        self._pending_resume_ms = 0
        self._seeking = False
        self._updating_seek = False
        self._auto_next = auto_play
        self._closed = False
        self._pending_pref_changes: dict = {}
        self._prefs_save_timer = QTimer(self)
        self._prefs_save_timer.setSingleShot(True)
        self._prefs_save_timer.setInterval(180)
        self._prefs_save_timer.timeout.connect(self._flush_pending_prefs)
        self._backend = _choose_player_backend()
        self._asset_loaded = False
        self._eof_handled = False
        self._mpv: MpvEngine | None = None
        self.player: QMediaPlayer | None = None
        self.audio_output: QAudioOutput | None = None
        self.video_sink: QVideoSink | None = None
        self._last_badge = ""

        self.setObjectName("mediaPlayerDialog")
        self.setWindowTitle(f"内置播放 · {self.item.get('title') or '未命名'}")
        self.resize(1100, 700)
        self.setMinimumSize(860, 560)

        self._build_ui()
        self._apply_player_theme(self._player_theme)
        self._init_backend()
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(100)
        self._poll_timer.timeout.connect(self._poll_tick)
        if self._backend == "mpv":
            self._poll_timer.start()
        if self.assets:
            self.playlist.blockSignals(True)
            self.playlist.setCurrentRow(self._index)
            self.playlist.blockSignals(False)
        self._load_asset_to_ui(self._index, autoplay=auto_play)

    def _init_backend(self) -> None:
        if self._backend == "mpv":
            try:
                self._mpv = MpvEngine(
                    int(self.video_widget.winId()),
                    log_callback=self._on_mpv_log,
                    hdr_passthrough=bool(self.prefs.hdr_force),
                    volume=float(self.volume.value()),
                    speed=float(self.speed_combo.currentData() or 1.0),
                    muted=False,
                )
                self.badge.setText("MEDIA · libmpv (gpu-next / D3D11)")
                self.btn_hdr.setEnabled(True)
                self.btn_sub.setEnabled(True)
                self.btn_audio.setEnabled(True)
                self.btn_hdr.blockSignals(True)
                self.btn_hdr.setChecked(bool(self.prefs.hdr_force))
                self.btn_hdr.blockSignals(False)
                self._aspect_mode = self.prefs.aspect if self.prefs.aspect in ("fit", "fill") else "fit"
                self._update_aspect_visual()
                self._mpv.set_aspect_mode(self._aspect_mode)
                self._mpv.apply_subtitle_style(
                    self.prefs.sub_font_size, self.prefs.sub_border_size, self.prefs.sub_pos
                )
                return
            except Exception as exc:
                self.badge.setText(f"MEDIA · QtMultimedia（libmpv 失败回退：{str(exc)[:40]}）")
                self._backend = "qt"
                self._replace_video_widget()
        self._init_qt_backend()

    def _replace_video_widget(self) -> None:
        old = self.video_widget
        idx = self.stage.indexOf(old)
        new = VideoSurface(self)
        self.stage.insertWidget(max(0, idx), new)
        self.stage.removeWidget(old)
        old.deleteLater()
        self.video_widget = new
        # 回退到 QtMultimedia 时替换出的新画布同样不抢焦点，并继续接收全屏鼠标移动事件
        new.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        new.setMouseTracking(True)
        new.installEventFilter(self)

    def _init_qt_backend(self) -> None:
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(self.volume.value() / 100.0)
        self.player.setAudioOutput(self.audio_output)
        self.video_sink = QVideoSink(self)
        self.video_sink.videoFrameChanged.connect(self._on_video_frame)
        self.player.setVideoOutput(self.video_sink)
        self._connect_player()
        if self._backend == "qt":
            self.btn_hdr.setEnabled(False)
            self.btn_hdr.setToolTip("HDR（需要 libmpv）")
            self.btn_sub.setEnabled(False)
            self.btn_audio.setEnabled(False)
            self.btn_aspect.setEnabled(False)
            self.btn_sub.setToolTip("字幕轨道（需要 libmpv）")
            self.btn_audio.setToolTip("音轨（需要 libmpv）")
            self.btn_aspect.setToolTip("画面比例（需要 libmpv）")
            self.btn_hdr.blockSignals(True)
            self.btn_hdr.setChecked(False)
            self.btn_hdr.blockSignals(False)
            self.badge.setText("MEDIA · QtMultimedia")

    def _on_mpv_log(self, level: str, msg: str) -> None:
        if self._closed:
            return
        self.status.setText(f"播放错误：{msg[:160]}")

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        # 0.47.0：极简渐变背景（无等高线底纹），让播放内容成为绝对主角
        backdrop_host = self.body_layout
        backdrop_host.setContentsMargins(0, 0, 0, 0)
        self._player_backdrop = PlayerBackdrop(self.body, mode=self._player_theme)
        self._player_backdrop.setObjectName("playerBackdrop")
        backdrop_host.addWidget(self._player_backdrop)
        backdrop_layout = QVBoxLayout(self._player_backdrop)
        backdrop_layout.setContentsMargins(0, 0, 0, 0)
        backdrop_layout.setSpacing(0)
        self._player_content = QWidget(self._player_backdrop)
        self._player_content.setObjectName("playerContent")
        # 不要给子控件设 WA_TranslucentBackground：对非顶层 QWidget 该属性不受支持，在真实 mpv 原生子窗下会造成
        # 不清理旧像素的残影（顶部信息/进度条重复、控制条错位）。普通透明子控件由 PlayerBackdrop 统一绘制背景即可。
        self._player_content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        backdrop_layout.addWidget(self._player_content)
        root = QVBoxLayout(self._player_content)
        root.setContentsMargins(10, 4, 10, 6)
        root.setSpacing(4)
        self._player_content_layout = root

        # 顶部信息区（全屏时隐藏；0.47.0 收紧为单行：标题 + 副标题 + 清晰度徽标）
        self.top_area = QWidget(self)
        self.top_area.setObjectName("playerTop")
        top_layout = QHBoxLayout(self.top_area)
        top_layout.setContentsMargins(2, 0, 2, 0)
        top_layout.setSpacing(8)
        self.heading = QLabel(str(self.item.get("title") or "未命名"), self.top_area)
        self.heading.setObjectName("playerTitle")
        self.heading.setWordWrap(False)
        top_layout.addWidget(self.heading, 0)
        self.subtitle = QLabel("", self.top_area)
        self.subtitle.setObjectName("playerSubtitle")
        self.subtitle.setWordWrap(False)
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top_layout.addWidget(self.subtitle, 1)
        self.badge = QLabel("MEDIA · libmpv" if self._backend == "mpv" else "MEDIA · QtMultimedia", self.top_area)
        self.badge.setObjectName("playerBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.hide()
        root.addWidget(self.top_area)

        body = QHBoxLayout()
        body.setSpacing(8)
        left = QVBoxLayout()
        left.setSpacing(4)
        self._left_layout = left

        self.stage = QStackedWidget(self)
        self.stage.setObjectName("playerStage")
        self.stage.setMinimumHeight(290)
        self.video_widget = MpvVideoSurface(self) if self._backend == "mpv" else VideoSurface(self)
        self.stage.addWidget(self.video_widget)
        if hasattr(self.video_widget, "clicked"):
            self.video_widget.clicked.connect(self._on_surface_clicked)
            self.video_widget.doubleClicked.connect(self._on_surface_double_clicked)

        self.audio_page = QFrame(self)
        self.audio_page.setObjectName("playerAudioPage")
        audio_layout = QVBoxLayout(self.audio_page)
        audio_layout.setContentsMargins(24, 14, 24, 14)
        audio_layout.setSpacing(8)
        audio_layout.addStretch(1)
        self.cover_label = QLabel(self.audio_page)
        self.cover_label.setObjectName("playerCover")
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setMinimumHeight(200)
        audio_layout.addWidget(self.cover_label)
        self.audio_title = QLabel("", self.audio_page)
        self.audio_title.setObjectName("audioTrackTitle")
        self.audio_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.audio_title.setWordWrap(True)
        audio_layout.addWidget(self.audio_title)
        self.audio_artist = QLabel("", self.audio_page)
        self.audio_artist.setObjectName("audioTrackArtist")
        self.audio_artist.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.audio_artist.setWordWrap(True)
        audio_layout.addWidget(self.audio_artist)
        audio_layout.addStretch(1)
        self.stage.addWidget(self.audio_page)
        left.addWidget(self.stage, 1)

        # 控制条（深色玻璃条）
        self.controls = QFrame(self)
        self.controls.setObjectName("playerControls")
        ctrl_box = QVBoxLayout(self.controls)
        ctrl_box.setContentsMargins(10, 2, 10, 2)
        ctrl_box.setSpacing(1)

        seek_row = QHBoxLayout()
        seek_row.setSpacing(6)
        self.time_now = QLabel("00:00", self.controls)
        self.time_now.setObjectName("playerTime")
        self.time_now.setFixedWidth(44)
        self.time_now.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        seek_row.addWidget(self.time_now)
        self.seek = SeekSlider(Qt.Orientation.Horizontal, self.controls)
        self.seek.setObjectName("playerSeek")
        self.seek.setFixedHeight(16)
        self.seek.setRange(0, 0)
        # 不论 libmpv 还是 QtMultimedia 后端都必须连接进度条信号（此前只在 Qt 回退初始化里连接，mpv 下拖动/点击无效）
        self.seek.sliderPressed.connect(self._on_seek_pressed)
        self.seek.sliderReleased.connect(self._on_seek_released)
        self.seek.sliderMoved.connect(self._on_seek_moved)
        seek_row.addWidget(self.seek, 1)
        self.time_total = QLabel("00:00", self.controls)
        self.time_total.setObjectName("playerTime")
        self.time_total.setFixedWidth(44)
        seek_row.addWidget(self.time_total)
        ctrl_box.addLayout(seek_row)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)
        self.btn_prev = QPushButton(self.controls)
        self.btn_prev.setObjectName("playerIcoBtn")
        self.btn_prev.setFixedSize(28, 26)
        self.btn_prev.setIcon(player_icon("prev", self._pt["icon"]))
        self.btn_prev.setIconSize(QSize(18, 18))
        self.btn_prev.setAccessibleName("上一项")
        self.btn_prev.setToolTip("上一项（PageUp）")
        self.btn_prev.clicked.connect(lambda: self._step(-1))
        ctrl.addWidget(self.btn_prev)
        self.btn_play = QPushButton(self.controls)
        self.btn_play.setObjectName("playerPlayBtn")
        self.btn_play.setFixedSize(32, 32)
        self.btn_play.setIcon(player_icon("play", self._pt["accent_ink"]))
        self.btn_play.setIconSize(QSize(18, 18))
        self.btn_play.setAccessibleName("播放")
        self.btn_play.setToolTip("播放 / 暂停（空格）")
        self.btn_play.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_play.clicked.connect(self.toggle_play)
        ctrl.addWidget(self.btn_play)
        self.btn_next = QPushButton(self.controls)
        self.btn_next.setObjectName("playerIcoBtn")
        self.btn_next.setFixedSize(28, 26)
        self.btn_next.setIcon(player_icon("next", self._pt["icon"]))
        self.btn_next.setIconSize(QSize(18, 18))
        self.btn_next.setAccessibleName("下一项")
        self.btn_next.setToolTip("下一项（PageDown）")
        self.btn_next.clicked.connect(lambda: self._step(1))
        ctrl.addWidget(self.btn_next)
        ctrl.addSpacing(4)
        self.btn_mute = QPushButton(self.controls)
        self.btn_mute.setObjectName("playerIcoBtn")
        self.btn_mute.setCheckable(True)
        self.btn_mute.setIcon(player_icon("volume", self._pt["icon"]))
        self.btn_mute.setIconSize(QSize(18, 18))
        self.btn_mute.setAccessibleName("静音")
        self.btn_mute.setToolTip("静音（M）")
        self.btn_mute.toggled.connect(self._on_mute_toggled)
        ctrl.addWidget(self.btn_mute)
        self.volume = VolumeSlider(Qt.Orientation.Horizontal, self.controls)
        self.volume.setObjectName("playerVolume")
        self.volume.setRange(0, 100)
        self.volume.setValue(max(0, min(100, int(self.prefs.volume))))
        self.volume.setToolTip("音量（点击/拖动调节；↑/↓ 键 ±5%；自动记住上次音量）")
        self.volume.valueChanged.connect(self._on_volume_changed)
        ctrl.addWidget(self.volume)
        ctrl.addStretch(1)
        self.btn_playlist = QPushButton(self.controls)
        self.btn_playlist.setObjectName("playerIcoBtn")
        self.btn_playlist.setCheckable(True)
        self.btn_playlist.setChecked(False)
        self.btn_playlist.setIcon(player_icon("playlist", self._pt["icon"]))
        self.btn_playlist.setIconSize(QSize(18, 18))
        self.btn_playlist.setAccessibleName("播放列表")
        self.btn_playlist.setToolTip("显示 / 隐藏播放列表")
        self.btn_playlist.clicked.connect(self._toggle_playlist)
        ctrl.addWidget(self.btn_playlist)
        self.speed_combo = QComboBox(self.controls)
        self.speed_combo.setObjectName("playerSpeed")
        self.speed_combo.setToolTip("播放速度（[ / ]；自动记住上次倍速）")
        for sp in _SPEEDS:
            self.speed_combo.addItem(f"{sp:g}x", sp)
        saved_speed = self.speed_combo.findData(float(self.prefs.video_speed))
        self.speed_combo.setCurrentIndex(saved_speed if saved_speed >= 0 else _SPEEDS.index(1.0))
        self.speed_combo.currentIndexChanged.connect(self._on_speed_changed)
        ctrl.addWidget(self.speed_combo)
        self.btn_hdr = QPushButton("HDR", self.controls)
        self.btn_hdr.setObjectName("playerIcoBtn")
        self.btn_hdr.setCheckable(True)
        self.btn_hdr.setChecked(bool(self.prefs.hdr_force))
        self.btn_hdr.setToolTip(
            "不勾选 = 自动：mpv 按显示器能力输出（Windows HDR 开启时自动 HDR 输出；\n"
            "SDR 显示器则用 BT.2390 色调映射到 SDR）。\n"
            "勾选 = 强制 HDR10 直通（PQ / BT.2020 / 10000nit），需 Windows 已开启 HDR，否则会过曝。"
        )
        self.btn_hdr.clicked.connect(self._on_hdr_toggled)
        ctrl.addWidget(self.btn_hdr)
        self.btn_sub = QPushButton(self.controls)
        self.btn_sub.setObjectName("playerIcoBtn")
        self.btn_sub.setIcon(player_icon("subtitles", self._pt["icon"]))
        self.btn_sub.setIconSize(QSize(18, 18))
        self.btn_sub.setAccessibleName("字幕")
        self.btn_sub.setToolTip("选择字幕轨 / 关闭字幕 / 加载外挂字幕…")
        self.btn_sub.clicked.connect(lambda: self._show_track_menu("sub", self.btn_sub))
        ctrl.addWidget(self.btn_sub)
        self.btn_audio = QPushButton(self.controls)
        self.btn_audio.setObjectName("playerIcoBtn")
        self.btn_audio.setIcon(player_icon("audio", self._pt["icon"]))
        self.btn_audio.setIconSize(QSize(18, 18))
        self.btn_audio.setAccessibleName("音轨")
        self.btn_audio.setToolTip("选择音轨")
        self.btn_audio.clicked.connect(lambda: self._show_track_menu("audio", self.btn_audio))
        ctrl.addWidget(self.btn_audio)
        self.btn_aspect = QPushButton(self.controls)
        self.btn_aspect.setObjectName("playerIcoBtn")
        self.btn_aspect.setIcon(player_icon("aspect_fit", self._pt["icon"]))
        self.btn_aspect.setIconSize(QSize(18, 18))
        self.btn_aspect.setAccessibleName("画面比例")
        self.btn_aspect.setToolTip("画面比例：适应窗口（点击切换铺满裁切）")
        self.btn_aspect.clicked.connect(self._cycle_aspect)
        ctrl.addWidget(self.btn_aspect)
        self.btn_settings = QPushButton(self.controls)
        self.btn_settings.setObjectName("playerIcoBtn")
        self.btn_settings.setIcon(player_icon("settings", self._pt["icon"]))
        self.btn_settings.setIconSize(QSize(18, 18))
        self.btn_settings.setAccessibleName("播放器设置")
        self.btn_settings.setToolTip("播放器设置（HDR / 画面比例 / 字幕样式 / 自动下一项 / 续播）")
        self.btn_settings.clicked.connect(self._open_settings)
        ctrl.addWidget(self.btn_settings)
        self.btn_fullscreen = QPushButton(self.controls)
        self.btn_fullscreen.setObjectName("playerIcoBtn")
        self.btn_fullscreen.setCheckable(True)
        self.btn_fullscreen.setIcon(player_icon("fullscreen", self._pt["icon"]))
        self.btn_fullscreen.setIconSize(QSize(18, 18))
        self.btn_fullscreen.setAccessibleName("全屏")
        self.btn_fullscreen.setToolTip("全屏 / 退出全屏（F / F11 / 双击画面）")
        self.btn_fullscreen.clicked.connect(self._toggle_fullscreen)
        ctrl.addWidget(self.btn_fullscreen)
        ctrl_box.addLayout(ctrl)
        left.addWidget(self.controls)

        self.status = QLabel("", self)
        self.status.setObjectName("playerStatus")
        left.addWidget(self.status)
        body.addLayout(left, 1)

        # 0.47.0：播放列表改为覆盖在视频舞台右侧的抽屉式浮层（不再占用 body 布局宽度），
        # 展开/收起时 stage/video_widget 尺寸不变，播放画面不会缩放/重排。
        self.side = QFrame(self.stage)
        self.side.setObjectName("playerSide")
        self.side.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.side.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.side.setFixedWidth(220)
        side_layout = QVBoxLayout(self.side)
        side_layout.setContentsMargins(10, 10, 10, 10)
        side_layout.setSpacing(7)
        self.playlist_title = QLabel("", self.side)
        self.playlist_title.setObjectName("playerPlaylistTitle")
        side_layout.addWidget(self.playlist_title)
        pl_actions = QHBoxLayout()
        pl_actions.setSpacing(5)
        self.btn_playlist_add = QPushButton("添加", self.side)
        self.btn_playlist_add.setObjectName("playerSideBtn")
        self.btn_playlist_add.setToolTip("添加视频/音频文件到播放列表（按名称/集数自然排序）")
        self.btn_playlist_add.clicked.connect(self._add_playlist_files)
        self.btn_playlist_update = QPushButton("更新", self.side)
        self.btn_playlist_update.setObjectName("playerSideBtn")
        self.btn_playlist_update.setToolTip("更新播放列表：重新读取资料库条目 + 检查外部文件并排序（已移除项不自动加回）")
        self.btn_playlist_update.clicked.connect(self._refresh_playlist)
        self.btn_playlist_remove = QPushButton("移除", self.side)
        self.btn_playlist_remove.setObjectName("playerSideBtn")
        self.btn_playlist_remove.setToolTip("从播放列表移除所选项目（不删除库内文件/原文件）")
        self.btn_playlist_remove.clicked.connect(self._remove_playlist_selected)
        for btn in (self.btn_playlist_add, self.btn_playlist_update, self.btn_playlist_remove):
            btn.setAutoDefault(False)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            pl_actions.addWidget(btn, 1)
        side_layout.addLayout(pl_actions)
        self.playlist = QListWidget(self.side)
        self.playlist.setObjectName("playerPlaylist")
        self.playlist.itemClicked.connect(self._on_playlist_clicked)
        side_layout.addWidget(self.playlist, 1)
        self.side.setVisible(False)  # 默认隐藏抽屉；点列表按钮在舞台右侧浮出，不改变视频尺寸
        root.addLayout(body, 1)
        self._refresh_playlist_widget()

        # 播放 OSD：独立顶层透明 Tool 窗口，稳定盖在 mpv 原生 HWND 之上（不再用 QLabel 兄弟控件重影）
        self.osd = _PlayerOsd(self)
        self._osd_timer = QTimer(self)
        self._osd_timer.setSingleShot(True)
        self._osd_timer.setInterval(1100)
        self._osd_timer.timeout.connect(self.osd.hide)
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(200)
        self._click_timer.timeout.connect(self.toggle_play)
        self._aspect_mode = self.prefs.aspect if self.prefs.aspect in ("fit", "fill") else "fit"
        self._last_sub_text = ""
        self._last_audio_text = ""
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(500)
        self._hide_timer.timeout.connect(self._maybe_hide_fullscreen_controls)
        self._fullscreen_controls_hidden = False
        self._fullscreen_pointer_over_bar = False
        self._fullscreen_bar_anim: QPropertyAnimation | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # 0.45.0：播放器快捷键统一由对话框/事件过滤器处理；控件不抢键盘焦点（鼠标点击/拖动仍正常）。
        for w in (
            self.top_area, self.stage, self.video_widget, self.audio_page, self.seek, self.volume,
            self.btn_prev, self.btn_play, self.btn_next, self.btn_mute, self.btn_playlist,
            self.speed_combo, self.btn_hdr, self.btn_sub, self.btn_audio, self.btn_aspect,
            self.btn_settings, self.btn_fullscreen, self.playlist,
            self.btn_playlist_add, self.btn_playlist_update, self.btn_playlist_remove,
        ):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # 子控件（尤其 QPushButton / QComboBox / QListWidget）会在 keyPressEvent 前截走方向键，
        # 因此对所有子控件安装事件过滤器，在控件消费前统一分发给播放器快捷键。
        self.setMouseTracking(True)
        for child in self.findChildren(QWidget):
            try:
                child.installEventFilter(self)
                child.setMouseTracking(True)
            except Exception:
                pass
        self._update_aspect_visual()

    def _update_playlist_header(self) -> None:
        self.playlist_title.setText(
            f"播放列表  <span style='color:{self._pt['muted']}'>{len(self.assets)}</span>"
        )

    def _refresh_player_icons(self) -> None:
        """主题切换后按各控件当前状态刷新自绘图标颜色。"""
        t = self._pt
        icon = t["icon"]
        self.btn_prev.setIcon(player_icon("prev", icon))
        self.btn_play.setIcon(player_icon("pause" if getattr(self, "_playing_visual", False) else "play", t["accent_ink"]))
        self.btn_next.setIcon(player_icon("next", icon))
        self.btn_mute.setIcon(player_icon("muted" if self.btn_mute.isChecked() else "volume", icon))
        self.btn_playlist.setIcon(player_icon("playlist", icon))
        self.btn_sub.setIcon(player_icon("subtitles", icon))
        self.btn_audio.setIcon(player_icon("audio", icon))
        self.btn_aspect.setIcon(player_icon("aspect_fill" if getattr(self, "_aspect_mode", "fit") == "fill" else "aspect_fit", icon))
        self.btn_settings.setIcon(player_icon("settings", icon))
        self.btn_fullscreen.setIcon(player_icon("exit_fullscreen" if self.btn_fullscreen.isChecked() else "fullscreen", icon))

    def _apply_player_theme(self, mode: str) -> None:
        """切换播放器自身深浅主题：本地 QSS/调色板/底纹/标题栏/OSD/图标/设置面板同步，不持久化。"""
        mode = normalize_player_theme(mode)
        self._player_theme = mode
        self._pt = player_tokens(mode)
        self.setPalette(build_player_palette(mode))
        self.setStyleSheet(build_player_qss(mode))
        if hasattr(self, "_player_backdrop"):
            self._player_backdrop.set_mode(mode)
        self.set_dark_dialog(mode == "dark")
        if hasattr(self, "osd"):
            self.osd.set_theme(mode)
        try:
            self.speed_combo.view().setStyleSheet(build_player_combo_view_qss(mode))
        except Exception:
            pass
        if hasattr(self, "btn_play"):
            self._refresh_player_icons()
        if hasattr(self, "playlist_title"):
            self._update_playlist_header()
        popup = getattr(self, "_settings_popup", None)
        if popup is not None and getattr(popup, "theme_mode", None) != mode:
            try:
                popup.apply_theme(mode)
            except Exception:
                pass
        self.update()

    # ------------------------------------------------------------- playlist
    def _entry_key(self, asset: dict):
        if asset.get("_external"):
            return ("ext", str(asset.get("_external_path") or ""))
        return ("lib", asset.get("id"))

    def _refresh_playlist_widget(self) -> None:
        self.playlist.blockSignals(True)
        self.playlist.clear()
        for asset in self.assets:
            item = QListWidgetItem(_asset_label(asset))
            tip = str(asset.get("original_name") or "")
            if asset.get("_external"):
                tip = f"{tip}\n外部文件（仅加入本次播放列表）"
            item.setToolTip(tip)
            self.playlist.addItem(item)
        if 0 <= self._index < self.playlist.count():
            self.playlist.setCurrentRow(self._index)
        self.playlist.blockSignals(False)
        self._update_playlist_header()

    def _add_playlist_files(self) -> None:
        files, _flt = QFileDialog.getOpenFileNames(
            self,
            "添加播放项目",
            "",
            "媒体文件 (*.mp4 *.mkv *.webm *.avi *.mov *.wmv *.flv *.ts *.m2ts *.m4v *.mpg *.mpeg *.rmvb *.3gp "
            "*.mp3 *.flac *.wav *.m4a *.aac *.ogg *.opus *.wma *.ape *.mka);;所有文件 (*.*)",
        )
        if files:
            self._add_playlist_paths(files)

    def _add_playlist_paths(self, paths) -> int:
        """添加本地媒体到播放列表：跳过不存在/重复项，加入后按文件名/集数自然排序，不打断当前播放。"""
        if not self.assets:
            return 0
        current_key = self._entry_key(self.assets[self._index])
        existing_paths: set[str] = set()
        for asset in self.assets:
            try:
                existing_paths.add(str(self._asset_path(asset).resolve()).lower())
            except Exception:
                continue
        added = 0
        skipped = 0
        for raw in paths:
            try:
                p = Path(raw).expanduser()
                resolved = p.resolve()
                if not resolved.is_file():
                    skipped += 1
                    continue
                key = str(resolved).lower()
                if key in existing_paths:
                    skipped += 1
                    continue
            except Exception:
                skipped += 1
                continue
            ext = resolved.suffix.lower()
            kind = "audio" if ext in AUDIO_EXT else "video"
            asset = {
                "id": None,
                "_external": True,
                "_external_path": str(resolved),
                "kind": kind,
                "original_name": resolved.name,
                "format": ext.lstrip("."),
                "size": resolved.stat().st_size,
            }
            self.assets.append(asset)
            existing_paths.add(key)
            added += 1
        if not added:
            self.status.setText("没有新的播放项目可添加（文件不存在或已在播放列表中）")
            return 0
        self.assets.sort(key=self._sort_key)
        for i, asset in enumerate(self.assets):
            if self._entry_key(asset) == current_key:
                self._index = i
                break
        self._refresh_playlist_widget()
        msg = f"已添加 {added} 个播放项目"
        if skipped:
            msg += f"，跳过 {skipped} 个（不存在或重复）"
        self.status.setText(msg)
        self._show_osd(f"播放列表：已添加 {added} 项")
        return added

    def _remove_playlist_selected(self) -> None:
        row = self.playlist.currentRow()
        if row < 0 or row >= len(self.assets):
            self.status.setText("请先在播放列表中选择要移除的项目")
            return
        if len(self.assets) <= 1:
            self.status.setText("播放列表至少保留一个播放项目")
            return
        asset = self.assets[row]
        was_current = row == self._index
        if was_current:
            self._save_progress()
        if not asset.get("_external") and asset.get("id") is not None:
            try:
                self._removed_vault_ids.add(int(asset["id"]))
            except (TypeError, ValueError):
                pass
        self.assets.pop(row)
        if was_current:
            self._index = min(row, len(self.assets) - 1)
            self._refresh_playlist_widget()
            self._load_asset_to_ui(self._index, autoplay=True)
        else:
            if row < self._index:
                self._index -= 1
            self._refresh_playlist_widget()
        self.status.setText(f"已从播放列表移除：{_asset_label(asset)}")
        self._show_osd("已从播放列表移除")

    def _refresh_playlist(self) -> None:
        """更新播放列表：重新读取资料库本条目资产、保留仍存在的外部项、按自然顺序重排；不打断当前播放。"""
        if not self.assets:
            return
        current_asset = self.assets[self._index]
        current_key = self._entry_key(current_asset)
        old_index = self._index
        old_external = [a for a in self.assets if a.get("_external")]
        try:
            fresh_all = self.catalog.list_assets(self.item_id)
        except Exception as exc:
            self.status.setText(f"更新播放列表失败：{exc}")
            return
        fresh: list[dict] = []
        for a in fresh_all:
            if str(a.get("kind") or "").lower() not in ("video", "audio"):
                continue
            try:
                aid = int(a["id"])
            except (KeyError, TypeError, ValueError):
                continue
            if aid in self._removed_vault_ids:
                continue
            fresh.append(dict(a))
        seen_paths: set[str] = set()
        for a in fresh:
            try:
                seen_paths.add(str(self._asset_path(a).resolve()).lower())
            except Exception:
                pass
        externals: list[dict] = []
        missing = 0
        for a in old_external:
            try:
                p = Path(str(a.get("_external_path") or ""))
                if not p.is_file():
                    missing += 1
                    continue
                key = str(p.resolve()).lower()
                if key in seen_paths:
                    continue
                seen_paths.add(key)
                externals.append(a)
            except Exception:
                missing += 1
        new_assets = fresh + externals
        if not new_assets:
            self.status.setText("更新播放列表失败：没有可播放项目（保留当前列表）")
            return
        new_assets.sort(key=self._sort_key)
        self.assets = new_assets
        new_index = next((i for i, a in enumerate(self.assets) if self._entry_key(a) == current_key), None)
        need_reload = new_index is None
        self._index = min(old_index, len(self.assets) - 1) if need_reload else int(new_index)
        self._refresh_playlist_widget()
        if need_reload:
            self._load_asset_to_ui(self._index, autoplay=True)
        msg = f"播放列表已更新：{len(self.assets)} 项"
        if missing:
            msg += f"，移除 {missing} 个失效外部文件"
        self.status.setText(msg)
        self._show_osd("播放列表已更新")

    # ------------------------------------------------------------ OSD / click
    def _show_osd(self, text: str) -> None:
        if not text or not hasattr(self, "osd"):
            return
        self.osd.setText(text)
        self.osd.adjustSize()
        self.osd.show()
        self.osd.raise_()
        self._reposition_osd()
        self._osd_timer.start()

    def _reposition_osd(self) -> None:
        if not hasattr(self, "osd"):
            return
        stage_top_left = self.stage.mapToGlobal(QPoint(0, 0))
        x = stage_top_left.x() + max(0, (self.stage.width() - self.osd.width()) // 2)
        y = stage_top_left.y() + 18
        self.osd.move(x, y)

    def _on_surface_clicked(self) -> None:
        if time.monotonic() < getattr(self, "_suppress_click_until", 0.0):
            return
        self._click_timer.start()

    def _on_surface_double_clicked(self) -> None:
        self._suppress_click_until = time.monotonic() + 0.4
        self._click_timer.stop()
        self._toggle_fullscreen()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._reposition_osd()

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        self._reposition_osd()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self.isFullScreen():
            try:
                self._update_fullscreen_mouse(event.globalPosition().toPoint())
            except Exception:
                pass
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self.isFullScreen() and not self._fullscreen_controls_hidden:
            if not self._seeking and not self._is_popup_open():
                try:
                    if not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                        self._fullscreen_pointer_over_bar = False
                        if not self._hide_timer.isActive():
                            self._hide_timer.start()
                except Exception:
                    pass
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        if hasattr(self, "osd"):
            self._osd_timer.stop()
            self.osd.hide()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if (
            event.type() == QEvent.Type.ActivationChange
            and not self.isActiveWindow()
            and hasattr(self, "osd")
        ):
            self._osd_timer.stop()
            self.osd.hide()

    # -------------------------------------------------------- playlist/fullscreen
    def _toggle_playlist(self) -> None:
        show = bool(self.btn_playlist.isChecked()) and not self.isFullScreen()
        if show:
            self.side.setVisible(True)
            self._position_playlist_overlay()
            self.side.raise_()
        else:
            self.side.setVisible(False)

    def _position_playlist_overlay(self) -> None:
        """把播放列表抽屉贴在 stage 右侧内部（8px 内缩），作为原生子窗覆盖在 mpv 画布之上；
        只改抽屉几何，不影响 stage/video_widget 的布局尺寸。"""
        side = getattr(self, "side", None)
        stage = getattr(self, "stage", None)
        if side is None or stage is None or self.isFullScreen():
            return
        margin = 8
        width = min(220, max(120, int(stage.width()) - 2 * margin))
        height = max(80, int(stage.height()) - 2 * margin)
        side.setFixedWidth(width)
        side.setGeometry(int(stage.width()) - width - margin, margin, width, height)
        if side.isVisible():
            self._apply_playlist_translucency()
            side.raise_()

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.top_area.setVisible(True)
            if self.btn_playlist.isChecked():
                self.side.setVisible(True)
                QTimer.singleShot(0, self._position_playlist_overlay)
            else:
                self.side.setVisible(False)
            self.header.setVisible(True)
            self.btn_fullscreen.setChecked(False)
            self.btn_fullscreen.setIcon(player_icon("fullscreen", self._pt["icon"]))
            self.btn_fullscreen.setAccessibleName("全屏")
            self.btn_fullscreen.setToolTip("全屏 / 退出全屏（F / F11 / 双击画面）")
            self._set_fullscreen_controls(False)
        else:
            self.showFullScreen()
            self.top_area.setVisible(False)
            self.side.setVisible(False)
            self.header.setVisible(False)
            self.btn_fullscreen.setChecked(True)
            self.btn_fullscreen.setIcon(player_icon("exit_fullscreen", self._pt["icon"]))
            self.btn_fullscreen.setAccessibleName("退出全屏")
            self.btn_fullscreen.setToolTip("退出全屏（Esc / F / 双击画面）")
            self._set_fullscreen_controls(True)
        QTimer.singleShot(0, self._apply_dwm_frame)
        self._show_osd("退出全屏" if not self.isFullScreen() else "全屏（双击画面 / Esc 退出）")

    _FULLSCREEN_HOT_ZONE = 36      # 鼠标移到画面底部 36px 热区才唤出控制条（Bilibili 网页全屏式）
    _FULLSCREEN_HIDE_DELAY = 500   # 鼠标离开控制条/底边后 0.5s 收起横条
    _FULLSCREEN_SHOW_MS = 170
    _FULLSCREEN_HIDE_MS = 145
    _FULLSCREEN_BAR_ALPHA = 170    # Windows 分层子窗均匀透明度：约 67% 不透明，明显透出底部画面
    _PLAYLIST_DRAWER_ALPHA = 200   # 播放列表半透明抽屉：约 78% 不透明，透出视频画面
    _FULLSCREEN_HIDDEN_BUTTONS = ("btn_playlist", "btn_hdr", "btn_sub", "btn_audio", "btn_aspect", "btn_settings")

    def _set_fullscreen_controls(self, fullscreen: bool) -> None:
        if not fullscreen:
            self._hide_timer.stop()
            self._stop_fullscreen_bar_animation()
            self._fullscreen_controls_hidden = False
            self._fullscreen_pointer_over_bar = False
            self._leave_fullscreen_bar()
            if hasattr(self, "controls"):
                self.controls.setVisible(True)
            self._apply_fullscreen_compact(False)
            QTimer.singleShot(0, self._position_playlist_overlay)
            self.unsetCursor()
            try:
                self.video_widget.unsetCursor()
            except Exception:
                pass
            self._player_content_layout.setContentsMargins(12, 6, 12, 8)
            self._reposition_osd()
            return
        self._player_content_layout.setContentsMargins(0, 0, 0, 0)
        self._apply_fullscreen_compact(True)
        self._fullscreen_controls_hidden = True
        self._fullscreen_pointer_over_bar = False
        self._enter_fullscreen_bar()
        QTimer.singleShot(0, self._after_fullscreen_layout)
        self._reposition_osd()

    def _after_fullscreen_layout(self) -> None:
        if not self.isFullScreen():
            return
        self._position_fullscreen_bar()
        try:
            pos = QCursor.pos()
        except Exception:
            pos = QPoint(-10000, -10000)
        self._update_fullscreen_mouse(pos)

    def _enter_fullscreen_bar(self) -> None:
        """全屏时把底部控制条/状态行移入覆盖在画面底部的原生子窗横条；初始隐藏，
        只有鼠标进入画面底部热区才上滑显示。显示/隐藏不改变舞台尺寸，不会缩放重排画面。"""
        if getattr(self, "_fullscreen_bar", None) is not None:
            return
        bar = QFrame(self.stage)
        bar.setObjectName("playerFullscreenBar")
        bar.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        bar.setMouseTracking(True)
        bar.installEventFilter(self)
        bar_layout = QVBoxLayout(bar)
        bar_layout.setContentsMargins(0, 0, 0, 0)
        bar_layout.setSpacing(0)
        self._left_layout.removeWidget(self.controls)
        self.controls.setParent(bar)
        bar_layout.addWidget(self.controls)
        self._fullscreen_bar = bar
        self._fullscreen_bar_height = 0
        self.controls.show()
        self._apply_fullscreen_bar_translucency(bar)
        self._position_fullscreen_bar()

    def _apply_fullscreen_compact(self, compact: bool) -> None:
        """0.47.0：窗口化/全屏统一使用薄控制条尺寸；全屏时仅额外隐藏状态行与 6 个次要按钮，
        只保留 prev/play/next、静音+音量、进度时间、倍速、全屏；退出全屏恢复全部按钮与状态行。"""
        for name in self._FULLSCREEN_HIDDEN_BUTTONS:
            btn = getattr(self, name, None)
            if btn is not None:
                btn.setVisible(not compact)
        self.status.setVisible(not compact)

    def _apply_fullscreen_bar_translucency(self, bar) -> bool:
        """Windows 8+ 支持对子窗口使用 WS_EX_LAYERED：给原生覆盖横条设置整体半透明（alpha），
        让底部面板略微透出视频画面（Qt 子控件不支持 WA_TranslucentBackground，故走原生分层）。"""
        return self._apply_native_window_alpha(bar, self._FULLSCREEN_BAR_ALPHA)

    def _apply_playlist_translucency(self) -> bool:
        """播放列表浮层同样走原生子窗分层半透明，让视频从半透明玻璃面板下透出。"""
        side = getattr(self, "side", None)
        if side is None:
            return False
        return self._apply_native_window_alpha(side, self._PLAYLIST_DRAWER_ALPHA)

    def _apply_native_window_alpha(self, widget, alpha: int) -> bool:
        """给原生子窗设置 WS_EX_LAYERED + 均匀 alpha（保留原生画布内容，不改变布局几何）。"""
        if os.name != "nt":
            return False
        try:
            import ctypes

            user32 = ctypes.windll.user32
            user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
            user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetLayeredWindowAttributes.restype = ctypes.c_int
            user32.SetLayeredWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint8, ctypes.c_uint32]
            hwnd = ctypes.c_void_p(int(widget.winId()))
            gwl_exstyle = -20
            ws_ex_layered = 0x00080000
            lwa_alpha = 0x00000002
            style = int(user32.GetWindowLongPtrW(hwnd, gwl_exstyle) or 0)
            if not (style & ws_ex_layered):
                user32.SetWindowLongPtrW(hwnd, gwl_exstyle, style | ws_ex_layered)
            ok = user32.SetLayeredWindowAttributes(hwnd, 0, max(0, min(255, int(alpha))), lwa_alpha)
            return bool(ok)
        except Exception:
            return False

    def _leave_fullscreen_bar(self) -> None:
        bar = getattr(self, "_fullscreen_bar", None)
        if bar is None:
            return
        self._stop_fullscreen_bar_animation()
        self._fullscreen_bar = None
        bar_layout = bar.layout()
        if bar_layout is not None:
            bar_layout.removeWidget(self.controls)
        idx = self._left_layout.indexOf(self.stage)
        self._left_layout.insertWidget(idx + 1, self.controls)
        self.controls.setVisible(True)
        bar.hide()
        bar.setParent(None)
        bar.deleteLater()

    def _stop_fullscreen_bar_animation(self) -> None:
        anim = getattr(self, "_fullscreen_bar_anim", None)
        if anim is not None:
            try:
                anim.stop()
            except Exception:
                pass
        self._fullscreen_bar_anim = None

    def _position_fullscreen_bar(self) -> None:
        bar = getattr(self, "_fullscreen_bar", None)
        if bar is None or not self.isFullScreen():
            return
        stage = getattr(self, "stage", None)
        if stage is None:
            return
        anim = getattr(self, "_fullscreen_bar_anim", None)
        if anim is not None:
            try:
                if anim.state() == QPropertyAnimation.State.Running:
                    self._stop_fullscreen_bar_animation()
            except Exception:
                pass
        width = max(1, int(stage.width()))
        bar_layout = bar.layout()
        if bar_layout is not None:
            bar_layout.activate()
        height = max(1, int(bar.sizeHint().height()))
        self._fullscreen_bar_height = height
        visible_y = max(0, int(stage.height()) - height)
        hidden_y = int(stage.height())
        if self._fullscreen_controls_hidden:
            bar.setGeometry(0, hidden_y, width, height)
            bar.hide()
        else:
            bar.setGeometry(0, visible_y, width, height)
            bar.show()
            bar.raise_()

    def _blank_fullscreen_cursor(self) -> None:
        if not self.isFullScreen():
            return
        self.setCursor(Qt.CursorShape.BlankCursor)
        try:
            self.video_widget.setCursor(Qt.CursorShape.BlankCursor)
        except Exception:
            pass

    def _unblank_fullscreen_cursor(self) -> None:
        if not self.isFullScreen():
            return
        self.unsetCursor()
        try:
            self.video_widget.unsetCursor()
        except Exception:
            pass

    def _animate_fullscreen_bar(self, show: bool) -> None:
        """覆盖横条上滑/下滑小动效（QPropertyAnimation 移动原生子窗位置）。"""
        bar = getattr(self, "_fullscreen_bar", None)
        if bar is None:
            return
        self._stop_fullscreen_bar_animation()
        stage = self.stage
        width = max(1, int(stage.width()))
        bar_layout = bar.layout()
        if bar_layout is not None:
            bar_layout.activate()
        height = max(1, int(bar.sizeHint().height()))
        self._fullscreen_bar_height = height
        visible_y = max(0, int(stage.height()) - height)
        hidden_y = int(stage.height())
        if show:
            self._apply_fullscreen_bar_translucency(bar)
            start = bar.pos() if bar.isVisible() else QPoint(0, hidden_y)
            if start.y() > hidden_y:
                start = QPoint(0, hidden_y)
            bar.setGeometry(0, start.y(), width, height)
            bar.show()
            bar.raise_()
            anim = QPropertyAnimation(bar, b"pos", self)
            anim.setDuration(self._FULLSCREEN_SHOW_MS)
            anim.setStartValue(start)
            anim.setEndValue(QPoint(0, visible_y))
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(self._on_fullscreen_bar_shown)
        else:
            start = bar.pos()
            if start.y() < 0:
                start = QPoint(0, visible_y)
            anim = QPropertyAnimation(bar, b"pos", self)
            anim.setDuration(self._FULLSCREEN_HIDE_MS)
            anim.setStartValue(start)
            anim.setEndValue(QPoint(0, hidden_y))
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.finished.connect(self._on_fullscreen_bar_hidden)
        self._fullscreen_bar_anim = anim
        anim.start()

    def _on_fullscreen_bar_shown(self) -> None:
        self._fullscreen_bar_anim = None
        if self._fullscreen_controls_hidden:
            return
        self._position_fullscreen_bar()

    def _on_fullscreen_bar_hidden(self) -> None:
        self._fullscreen_bar_anim = None
        bar = getattr(self, "_fullscreen_bar", None)
        if bar is None:
            return
        if self._fullscreen_controls_hidden:
            bar.hide()
            if self.isFullScreen():
                bar.move(0, int(self.stage.height()))

    def _reveal_fullscreen_bar(self) -> None:
        """鼠标到达底边热区时唤出横条（上滑动效）。"""
        if not self.isFullScreen():
            return
        bar = getattr(self, "_fullscreen_bar", None)
        if bar is None:
            return
        was_hidden = bool(self._fullscreen_controls_hidden) or not bar.isVisible()
        self._fullscreen_controls_hidden = False
        self._fullscreen_pointer_over_bar = True
        self._hide_timer.stop()
        self.controls.setVisible(True)
        self._unblank_fullscreen_cursor()
        if was_hidden:
            self._animate_fullscreen_bar(True)
        else:
            bar.raise_()
        self._reposition_osd()

    def _hide_fullscreen_bar(self) -> None:
        """收起横条（下滑动效）并隐藏光标。"""
        if not self.isFullScreen():
            return
        bar = getattr(self, "_fullscreen_bar", None)
        if bar is None:
            return
        if self._fullscreen_controls_hidden and not bar.isVisible():
            return
        self._fullscreen_controls_hidden = True
        self._fullscreen_pointer_over_bar = False
        self._hide_timer.stop()
        self._blank_fullscreen_cursor()
        self._animate_fullscreen_bar(False)

    def _update_fullscreen_mouse(self, global_pos: QPoint) -> None:
        """全屏鼠标位置驱动显隐：只有到达画面底部热区才唤出横条；离开横条/底边后短暂延时收起。"""
        if not self.isFullScreen() or self._closed:
            return
        bar = getattr(self, "_fullscreen_bar", None)
        stage = getattr(self, "stage", None)
        if bar is None or stage is None:
            return
        local = stage.mapFromGlobal(global_pos)
        inside = stage.rect().contains(local)
        dist_bottom = int(stage.height()) - int(local.y())
        in_hot = inside and dist_bottom <= self._FULLSCREEN_HOT_ZONE
        over_bar = bar.isVisible() and bar.rect().contains(bar.mapFromGlobal(global_pos))
        self._unblank_fullscreen_cursor()
        if self._fullscreen_controls_hidden or not bar.isVisible():
            self._fullscreen_pointer_over_bar = False
            if in_hot:
                self._reveal_fullscreen_bar()
            return
        self._fullscreen_pointer_over_bar = bool(over_bar or in_hot)
        if over_bar or in_hot:
            self._hide_timer.stop()
            return
        if self._seeking or self._is_popup_open():
            self._hide_timer.stop()
            return
        if not self._hide_timer.isActive():
            self._hide_timer.start()

    def _maybe_hide_fullscreen_controls(self) -> None:
        """鼠标离开横条/底边 0.5s 后收起；拖动进度条、弹出菜单/设置面板打开时不收起。"""
        if not self.isFullScreen() or self._closed:
            return
        bar = getattr(self, "_fullscreen_bar", None)
        if bar is None or self._fullscreen_controls_hidden:
            return
        if self._seeking or self._is_popup_open():
            self._hide_timer.start()
            return
        if self._fullscreen_pointer_over_bar:
            self._hide_timer.stop()
            return
        self._hide_fullscreen_bar()

    def _is_popup_open(self) -> bool:
        """下拉框/右键菜单/设置浮层等临时弹出界面打开时，播放器快捷键让位给它们。"""
        try:
            if QApplication.activePopupWidget() is not None:
                return True
        except Exception:
            pass
        try:
            view = self.speed_combo.view()
            if view is not None and view.isVisible():
                return True
        except Exception:
            pass
        popup = getattr(self, "_settings_popup", None)
        if popup is not None:
            try:
                if popup.isVisible():
                    return True
            except Exception:
                pass
        return False

    def _player_is_paused(self) -> bool:
        if self._backend == "mpv" and self._mpv is not None:
            try:
                return bool(self._mpv.is_paused())
            except Exception:
                return True
        if self.player is not None:
            try:
                return self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
            except Exception:
                return True
        return True

    # -------------------------------------------------------- tracks / subtitle
    _LANG_NAMES = {
        "zh": "中文", "chi": "中文", "zho": "中文", "chs": "简中", "cht": "繁中",
        "ja": "日语", "jpn": "日语", "en": "英语", "eng": "英语", "ko": "韩语", "kor": "韩语",
    }

    def _track_label(self, track: dict) -> str:
        tid = track.get("id")
        lang = str(track.get("lang") or "").lower()
        lang_name = self._LANG_NAMES.get(lang, lang.upper() if lang else "")
        title = str(track.get("title") or "").strip()
        codec = str(track.get("codec") or "").upper()
        external = bool(track.get("external"))
        parts = [p for p in (lang_name, title, codec) if p]
        label = " · ".join(parts) or f"轨道 {tid}"
        return label + ("（外挂）" if external else "")

    def _set_play_visual(self, playing: bool) -> None:
        self._playing_visual = bool(playing)
        self.btn_play.setIcon(player_icon("pause" if playing else "play", self._pt["accent_ink"]))
        self.btn_play.setToolTip("暂停（空格）" if playing else "播放（空格）")
        self.btn_play.setAccessibleName("暂停" if playing else "播放")

    def _set_mute_visual(self, muted: bool) -> None:
        self.btn_mute.setIcon(player_icon("muted" if muted else "volume", self._pt["icon"]))
        self.btn_mute.setToolTip("取消静音（M）" if muted else "静音（M）")
        self.btn_mute.setAccessibleName("取消静音" if muted else "静音")

    def _update_track_labels(self) -> None:
        if self._backend != "mpv" or self._mpv is None or self._closed:
            return
        try:
            sub_id = self._mpv.current_track_id("sub")
            sub_label = ""
            if sub_id is not None:
                for t in self._mpv.track_list("sub"):
                    if int(t.get("id", -1)) == int(sub_id):
                        sub_label = self._track_label(t)
                        break
            sub_text = f"字幕：{sub_label}" if sub_label else "字幕（无字幕，点击选择或加载外挂字幕）"
            if sub_text != self._last_sub_text:
                self._last_sub_text = sub_text
                self.btn_sub.setToolTip(sub_text)
                self.btn_sub.setAccessibleName(sub_text)
            audio_id = self._mpv.current_track_id("audio")
            audio_label = ""
            if audio_id is not None:
                for t in self._mpv.track_list("audio"):
                    if int(t.get("id", -1)) == int(audio_id):
                        audio_label = self._track_label(t)
                        break
            audio_text = f"音轨：{audio_label}" if audio_label else "音轨（点击选择）"
            if audio_text != self._last_audio_text:
                self._last_audio_text = audio_text
                self.btn_audio.setToolTip(audio_text)
                self.btn_audio.setAccessibleName(audio_text)
        except Exception:
            pass

    def _show_track_menu(self, kind: str, button) -> None:
        if self._backend != "mpv" or self._mpv is None:
            self.status.setText("字幕/音轨切换需要 libmpv 内核")
            return
        menu = QMenu(self)
        tracks = self._mpv.track_list(kind)
        current = self._mpv.current_track_id(kind)
        if kind == "sub":
            act_off = menu.addAction("关闭字幕")
            act_off.setCheckable(True)
            act_off.setChecked(current is None)
            act_off.triggered.connect(lambda _checked=False: self._select_track("sub", None))
            menu.addSeparator()
        if not tracks:
            info = menu.addAction("（无可用轨道）")
            info.setEnabled(False)
        for t in tracks:
            try:
                tid = int(t.get("id"))
            except (TypeError, ValueError):
                continue
            act = menu.addAction(self._track_label(t))
            act.setCheckable(True)
            act.setChecked(current is not None and str(current) == str(tid))
            act.triggered.connect(lambda _checked=False, k=kind, i=tid: self._select_track(k, i))
        if kind == "sub":
            menu.addSeparator()
            act_load = menu.addAction("加载外挂字幕…")
            act_load.triggered.connect(self._load_external_subtitle)
        menu.exec(button.mapToGlobal(QPoint(0, button.height())))

    def _select_track(self, kind: str, track_id) -> None:
        if self._backend != "mpv" or self._mpv is None:
            return
        try:
            if kind == "sub":
                self._mpv.set_subtitle_track(track_id)
                if track_id is None:
                    self._show_osd("字幕：关闭")
                    self.status.setText("字幕已关闭")
                else:
                    label = ""
                    for t in self._mpv.track_list("sub"):
                        if int(t.get("id", -1)) == int(track_id):
                            label = self._track_label(t)
                            break
                    self._show_osd(f"字幕：{label or ('轨道 ' + str(track_id))}")
                    self.status.setText(f"已切换字幕：{label or track_id}")
            else:
                self._mpv.set_audio_track(track_id)
                label = ""
                for t in self._mpv.track_list("audio"):
                    if int(t.get("id", -1)) == int(track_id):
                        label = self._track_label(t)
                        break
                self._show_osd(f"音轨：{label or ('轨道 ' + str(track_id))}")
                self.status.setText(f"已切换音轨：{label or track_id}")
            self._update_track_labels()
        except Exception as exc:
            self.status.setText(f"切换轨道失败：{exc}")

    def _load_external_subtitle(self) -> None:
        if self._backend != "mpv" or self._mpv is None:
            return
        path, _flt = QFileDialog.getOpenFileName(
            self, "加载外挂字幕", "",
            "字幕文件 (*.srt *.ass *.ssa *.sub *.sup *.vtt *.lrc);;所有文件 (*.*)",
        )
        if not path:
            return
        try:
            self._mpv.add_subtitle(path)
            self._show_osd(f"已加载字幕：{Path(path).name}")
            self.status.setText(f"已加载外挂字幕：{Path(path).name}")
            self._update_track_labels()
        except Exception as exc:
            self.status.setText(f"加载字幕失败：{exc}")

    # ------------------------------------------------------------- aspect/shot
    def _update_aspect_visual(self) -> None:
        if getattr(self, "_aspect_mode", "fit") == "fill":
            self.btn_aspect.setIcon(player_icon("aspect_fill", self._pt["icon"]))
            self.btn_aspect.setToolTip("画面比例：铺满裁切（点击切换适应窗口）")
            self.btn_aspect.setAccessibleName("画面比例：铺满裁切")
        else:
            self.btn_aspect.setIcon(player_icon("aspect_fit", self._pt["icon"]))
            self.btn_aspect.setToolTip("画面比例：适应窗口（点击切换铺满裁切）")
            self.btn_aspect.setAccessibleName("画面比例：适应窗口")

    def _persist_fields_now(self, **changes) -> bool:
        """字段级合并写入：只覆盖本次改动的字段，并带走尚未落盘的防抖音量/速度改动。"""
        if changes:
            self.prefs = replace(self.prefs, **changes)
        merged = dict(self._pending_pref_changes) if hasattr(self, "_pending_pref_changes") else {}
        merged.update(changes)
        if hasattr(self, "_prefs_save_timer"):
            self._prefs_save_timer.stop()
        if hasattr(self, "_pending_pref_changes"):
            self._pending_pref_changes.clear()
        if not merged:
            return True
        try:
            self.prefs = update_player_prefs(merged, base=self.prefs)
            return True
        except Exception as exc:
            if hasattr(self, "_pending_pref_changes"):
                self._pending_pref_changes.update(merged)
            self.status.setText(f"保存播放器设置失败：{exc}")
            return False

    def _queue_pref_changes(self, **changes) -> None:
        """拖动音量时先改内存并防抖落盘，关闭窗口时强制 flush。"""
        self.prefs = replace(self.prefs, **changes)
        self._pending_pref_changes.update(changes)
        self._prefs_save_timer.start()

    def _flush_pending_prefs(self) -> bool:
        if not self._pending_pref_changes:
            return True
        changes = dict(self._pending_pref_changes)
        self._pending_pref_changes.clear()
        self._prefs_save_timer.stop()
        try:
            self.prefs = update_player_prefs(changes, base=self.prefs)
            return True
        except Exception as exc:
            self._pending_pref_changes.update(changes)
            self.status.setText(f"保存播放器设置失败：{exc}")
            return False

    def _persist_prefs(self) -> bool:
        return self._flush_pending_prefs()

    def _cycle_aspect(self) -> None:
        if self._backend != "mpv" or self._mpv is None:
            return
        self._aspect_mode = "fill" if self._aspect_mode == "fit" else "fit"
        self._mpv.set_aspect_mode(self._aspect_mode)
        self._update_aspect_visual()
        self._persist_fields_now(aspect=self._aspect_mode)
        if self._aspect_mode == "fill":
            self._show_osd("画面：铺满窗口（裁切）")
        else:
            self._show_osd("画面：适应窗口（留黑边）")

    # -------------------------------------------------------------- settings
    def _open_settings(self) -> None:
        if self._settings_popup is not None:
            try:
                self._settings_popup.close()
            except Exception:
                pass
            return
        popup = PlayerSettingsPopup(self.prefs, mpv_supported=(self._backend == "mpv"), parent=self)
        popup.prefs_changed.connect(self._apply_prefs)
        popup.closed.connect(lambda p=popup: self._on_settings_closed(p))
        self._settings_popup = popup
        popup.show_above(self.btn_settings)

    def _on_settings_closed(self, popup: PlayerSettingsPopup) -> None:
        if self._settings_popup is popup:
            self._settings_popup = None
            popup.deleteLater()
            try:
                self.activateWindow()
            except Exception:
                pass

    def _apply_prefs(self, prefs: PlayerPrefs, *, announce: bool = False) -> None:
        # 设置面板只管理视频/播放行为字段；音乐 EQ、音量、音乐模式等由各自路径合并保存，不能被旧快照覆盖。
        changes = {name: getattr(prefs, name) for name in VIDEO_SETTING_FIELDS if hasattr(prefs, name)}
        self.prefs = replace(self.prefs, **changes)
        theme = normalize_player_theme(prefs.player_theme)
        if theme != self._player_theme:
            self._apply_player_theme(theme)
        self.btn_hdr.blockSignals(True)
        self.btn_hdr.setChecked(bool(prefs.hdr_force) if self._backend == "mpv" else False)
        self.btn_hdr.blockSignals(False)
        self._aspect_mode = prefs.aspect if prefs.aspect in ("fit", "fill") else "fit"
        if self._backend == "mpv":
            self._update_aspect_visual()
        if self._mpv is not None:
            try:
                self._mpv.apply_hdr_mode(bool(prefs.hdr_force))
                self._mpv.set_aspect_mode(self._aspect_mode)
                self._mpv.apply_subtitle_style(prefs.sub_font_size, prefs.sub_border_size, prefs.sub_pos)
                self._update_mpv_badge(force=True)
            except Exception as exc:
                self.status.setText(f"应用播放器设置失败：{exc}")
        if self._persist_fields_now(**changes):
            self.status.setText("播放器设置已更新（自动保存）")
        if announce:
            self._show_osd("播放器设置已更新")

    # -------------------------------------------------------------- signals
    def _connect_player(self) -> None:
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.playbackStateChanged.connect(self._on_state_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.errorOccurred.connect(self._on_player_error)
        # 进度条 sliderPressed/sliderReleased/sliderMoved 已在 _build_ui 中统一连接（两套后端共用）

    def _sort_key(self, asset: dict):
        from ..core.readers import natural_key

        return natural_key(str(asset.get("original_name") or ""))

    def _on_video_frame(self, frame) -> None:
        if self._closed:
            return
        self.video_widget.set_frame(frame)

    # ---------------------------------------------------------------- assets
    def _asset_path(self, asset: dict) -> Path:
        if asset.get("_external"):
            return Path(str(asset.get("_external_path") or asset.get("rel_path") or ""))
        return shell_ops.asset_path(self.root, asset)

    def _on_hdr_toggled(self, checked: bool) -> None:
        if self._backend == "mpv" and self._mpv is not None:
            self._mpv.apply_hdr_mode(bool(checked))
            self._persist_fields_now(hdr_force=bool(checked))
            self.status.setText(
                "HDR 强制直通已开启：需 Windows 系统 HDR 已开启，否则请关闭本按钮"
                if checked else "HDR 自动：按显示器能力自动选择 HDR 输出或 BT.2390→SDR"
            )
            self._show_osd("HDR：强制直通 HDR10" if checked else "HDR：自动（HDR 输出 / BT.2390）")
            self._update_mpv_badge(force=True)
        else:
            self.btn_hdr.blockSignals(True)
            self.btn_hdr.setChecked(False)
            self.btn_hdr.blockSignals(False)
            self.status.setText("HDR 直通需要 libmpv 内核（当前为 QtMultimedia 回退）")

    def _load_asset_to_ui(self, index: int, *, autoplay: bool) -> None:
        index = max(0, min(len(self.assets) - 1, int(index)))
        self._index = index
        self._eof_handled = False
        self._asset_loaded = False
        asset = self.assets[index]
        label = _asset_label(asset)
        self.subtitle.setText(f"{_asset_sub(asset)} · {asset.get('original_name') or ''}")
        self.playlist.blockSignals(True)
        self.playlist.setCurrentRow(index)
        self.playlist.blockSignals(False)
        self._update_buttons()

        is_video = str(asset.get("kind") or "") == "video"
        is_mpv = self._backend == "mpv"
        self.btn_aspect.setEnabled(is_mpv and is_video)
        self.btn_sub.setEnabled(is_mpv and is_video)
        self.btn_audio.setEnabled(is_mpv)
        self.video_widget.clear_frame()
        self.stage.setCurrentWidget(self.video_widget if is_video else self.audio_page)
        if hasattr(self, "side") and self.side.isVisible():
            self._position_playlist_overlay()
            self.side.raise_()
        if not is_video:
            self.audio_title.setText(label)
            self.audio_artist.setText(_asset_sub(asset) or str(asset.get("original_name") or ""))
            self._set_cover_art()

        path = self._asset_path(asset)
        if not path.exists():
            self.status.setText(f"文件不存在：{path}")
            return
        if asset.get("_external") or asset.get("id") is None:
            prev = None
        else:
            prev = self.catalog.get_progress(self.item_id, int(asset["id"]))
        self._pending_resume_ms = 0
        if (
            self.prefs.resume_progress
            and prev
            and float(prev.get("percent") or 0) < 98
            and float(prev.get("position") or 0) > 1
        ):
            self._pending_resume_ms = int(float(prev["position"]) * 1000)
        self._updating_seek = True
        self.seek.setRange(0, 0)
        self.seek.setValue(0)
        self._updating_seek = False
        self.time_now.setText("00:00")
        self.time_total.setText("00:00")
        if self._backend == "mpv" and self._mpv is not None:
            try:
                self._mpv.set_speed(float(self.speed_combo.currentData() or 1.0))
                self._mpv.set_volume(float(self.volume.value()))
                self._mpv.set_muted(bool(self.btn_mute.isChecked()))
                self._mpv.apply_hdr_mode(bool(self.btn_hdr.isChecked()))
                self._mpv.set_aspect_mode(self._aspect_mode)
                self._mpv.apply_subtitle_style(
                    self.prefs.sub_font_size, self.prefs.sub_border_size, self.prefs.sub_pos
                )
                self._mpv.load(path, autoplay=bool(autoplay))
                self._asset_loaded = True
            except Exception as exc:
                self.status.setText(f"libmpv 加载失败：{exc}")
                return
            self.status.setText(f"正在播放：{path.name}" if autoplay else f"已载入：{path.name}")
            self._update_mpv_badge(force=True)
            self._last_sub_text = ""
            self._last_audio_text = ""
            self._update_track_labels()
            return
        if self.player is None:
            self.status.setText("播放后端未初始化")
            return
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        rate = self.speed_combo.currentData()
        self.player.setPlaybackRate(float(rate or 1.0))
        self._asset_loaded = True
        if autoplay:
            self.player.play()
            self.status.setText(f"正在播放：{path.name}")
        else:
            self.status.setText(f"已载入：{path.name}")

    def _set_cover_art(self) -> None:
        item = self.item
        thumb = self.root / ".vault" / "thumbs" / f"{self.item_id}.jpg"
        pix = QPixmap(str(thumb)) if thumb.exists() else QPixmap()
        if pix.isNull():
            icon = KindIconFactory.icon(str(item.get("kind") or "music"))
            pix = icon.pixmap(260, 200)
        self.cover_label.setPixmap(
            pix.scaled(320, 230, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        )

    def _update_buttons(self) -> None:
        n = len(self.assets)
        self.btn_prev.setEnabled(self._index > 0)
        self.btn_next.setEnabled(self._index < n - 1)

    def _step(self, delta: int) -> None:
        target = self._index + delta
        if 0 <= target < len(self.assets):
            self.play_asset(target)

    def _play_current(self) -> None:
        if self._backend == "mpv" and self._mpv is not None:
            # 只有真正播放结束才重新载入；暂停时 core-idle 也会为真，绝不能当成结束重载（否则会跳回旧续播进度）
            if self._mpv.eof_reached():
                self._load_asset_to_ui(self._index, autoplay=True)
                return
            self._eof_handled = False
            self._mpv.play()
        elif self.player is not None:
            self.player.play()

    def play_asset(self, index: int, *, autoplay: bool = True) -> None:
        if index == self._index and self._asset_loaded:
            if autoplay:
                self._play_current()
            return
        self._save_progress()
        self._load_asset_to_ui(index, autoplay=autoplay)

    # -------------------------------------------------------------- controls
    def toggle_play(self) -> None:
        self._show_osd("播放" if (self._mpv.is_paused() if (self._backend == "mpv" and self._mpv is not None) else (self.player is not None and self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState)) else "暂停")
        if self._backend == "mpv" and self._mpv is not None:
            if not self._asset_loaded:
                self._load_asset_to_ui(self._index, autoplay=True)
                return
            if self._mpv.eof_reached():
                self._play_current()
            else:
                # 暂停时 mpv 的 core-idle 也可能为 True；这里只能用「是否播完」判断重载，
                # 否则点暂停后再点继续会重载文件并跳到上次保存进度。
                self._mpv.toggle_pause()
            return
        if self.player is None:
            return
        state = self.player.playbackState()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if self.player.mediaStatus() == QMediaPlayer.MediaStatus.NoMedia:
                self._load_asset_to_ui(self._index, autoplay=True)
            else:
                self.player.play()

    def _on_playlist_clicked(self, item: QListWidgetItem) -> None:
        row = self.playlist.row(item)
        if row >= 0 and row != self._index:
            self.play_asset(row)

    def _on_speed_changed(self, _index: int) -> None:
        rate = self.speed_combo.currentData()
        try:
            if self._backend == "mpv" and self._mpv is not None:
                self._mpv.set_speed(float(rate or 1.0))
            elif self.player is not None:
                self.player.setPlaybackRate(float(rate or 1.0))
            self._persist_fields_now(video_speed=float(rate or 1.0))
            if hasattr(self, "osd"):
                self._show_osd(f"倍速 {float(rate or 1.0):g}x")
        except Exception:
            pass

    def _on_mute_toggled(self, checked: bool) -> None:
        if self._backend == "mpv" and self._mpv is not None:
            self._mpv.set_muted(bool(checked))
        elif self.audio_output is not None:
            self.audio_output.setMuted(bool(checked))
        self._set_mute_visual(bool(checked))
        if hasattr(self, "osd"):
            self._show_osd("静音" if checked else "取消静音")

    def _on_volume_changed(self, value: int) -> None:
        if self._backend == "mpv" and self._mpv is not None:
            self._mpv.set_volume(float(value))
        elif self.audio_output is not None:
            self.audio_output.setVolume(max(0.0, min(1.0, value / 100.0)))
        self._queue_pref_changes(volume=max(0, min(100, int(value))))
        if hasattr(self, "osd"):
            self._show_osd(f"音量 {int(value)}%")

    def _on_seek_pressed(self) -> None:
        self._seeking = True
        if hasattr(self, "_hide_timer"):
            self._hide_timer.stop()
        # 用户一旦手动定位进度，就取消尚未应用的“续播上次进度”，避免松手/暂停时被旧进度覆盖
        self._pending_resume_ms = 0

    def _on_seek_moved(self, value: int) -> None:
        self.time_now.setText(_fmt_ms(value))

    def _on_seek_released(self) -> None:
        self._seeking = False
        self._pending_resume_ms = 0
        if self._backend == "mpv" and self._mpv is not None:
            self._mpv.seek_ms(int(self.seek.value()))
        elif self.player is not None:
            self.player.setPosition(int(self.seek.value()))
        self._show_osd(f"跳转至 {_fmt_ms(self.seek.value())}")
        self._save_progress()
        if self.isFullScreen() and not self._fullscreen_controls_hidden:
            if self._fullscreen_pointer_over_bar:
                self._hide_timer.stop()
            else:
                self._hide_timer.start()

    # --------------------------------------------------------------- player
    # ------------------------------------------------------- libmpv polling
    def _update_mpv_badge(self, *, force: bool = False) -> None:
        if self._backend != "mpv" or self._mpv is None:
            return
        info = self._mpv.video_info()
        codec = str(info.get("video-codec") or "").upper() or "音频"
        if "H.265" in codec or "HEVC" in codec:
            codec = "HEVC"
        elif "H.264" in codec or "AVC" in codec:
            codec = "H.264"
        gamma = str(info.get("video-params/gamma") or "").lower()
        prim = str(info.get("video-params/primaries") or "").lower()
        hw = str(info.get("hwdec-current") or "")
        target = info.get("video-target-params")
        t_gamma = str((target or {}).get("gamma") or "").lower() if isinstance(target, dict) else ""
        t_prim = str((target or {}).get("primaries") or "").lower() if isinstance(target, dict) else ""
        is_hdr = gamma in ("pq", "hlg", "smpte2084", "arib-std-b67") or "2020" in prim
        if is_hdr:
            kind = "HDR10" if gamma in ("pq", "smpte2084") else ("HLG" if gamma else "HDR")
            if t_gamma in ("pq", "hlg") and "2020" in t_prim:
                mode = "HDR自动输出" if not self._mpv.hdr_passthrough() else "HDR直通"
            else:
                mode = "BT.2390→SDR"
            text = f"libmpv · {codec} · {kind} · {mode}"
        else:
            hw_txt = f" · 硬解 {hw}" if hw and hw not in ("no", "auto") else ""
            text = f"libmpv · {codec} · SDR{hw_txt}"
        if force or text != self._last_badge:
            self._last_badge = text
            self.badge.setText(text)

    def _poll_tick(self) -> None:
        if self._closed or self._backend != "mpv" or self._mpv is None:
            return
        try:
            pos = self._mpv.position_ms()
            dur = self._mpv.duration_ms()
        except Exception:
            return
        if dur > 0:
            self._updating_seek = True
            if self.seek.maximum() != dur:
                self.seek.setRange(0, dur)
            if not self._seeking:
                self.seek.setValue(min(dur, pos))
            self._updating_seek = False
            self.time_total.setText(_fmt_ms(dur))
            if not self._seeking:
                self.time_now.setText(_fmt_ms(pos))
            # 续播：mpv 读完文件后按保存的 position 精确 seek；
            # 暂停状态不在这里抢跳，避免“暂停 => 又续播回旧进度”；等用户恢复播放后再应用。
            if self._pending_resume_ms > 0 and not self._mpv.is_paused() and not self._seeking:
                target = min(self._pending_resume_ms, max(0, dur - 2000))
                if target > 0:
                    self._mpv.seek_ms(target)
                    self.status.setText(f"已续播上次进度：{_fmt_ms(target)}")
                    self.seek.setValue(target)
                    self.time_now.setText(_fmt_ms(target))
                self._pending_resume_ms = 0
            if self._mpv.eof_reached() and not self._eof_handled:
                self._eof_handled = True
                asset = self.assets[self._index]
                self._save_progress(finished=True)
                if self.prefs.auto_next and self._index < len(self.assets) - 1:
                    self.play_asset(self._index + 1)
                else:
                    self.status.setText(f"播放完成：{_asset_label(asset)}")
                    self._show_osd("播放完成")
        try:
            self._tick_count = getattr(self, "_tick_count", 0) + 1
            if self._tick_count % 5 == 0 or self._tick_count <= 2:
                self._update_track_labels()
        except Exception:
            pass
        self._set_play_visual(self._mpv.is_playing())
        self._update_mpv_badge()

    def _on_position_changed(self, pos: int) -> None:
        if not self._seeking:
            self._updating_seek = True
            self.seek.setValue(int(pos))
            self._updating_seek = False
            self.time_now.setText(_fmt_ms(pos))

    def _on_duration_changed(self, duration: int) -> None:
        self._updating_seek = True
        self.seek.setRange(0, max(0, int(duration)))
        self.seek.setValue(int(self.player.position()))
        self._updating_seek = False
        self.time_total.setText(_fmt_ms(duration))
        if self._pending_resume_ms > 0 and duration > 0:
            target = min(self._pending_resume_ms, max(0, duration - 2000))
            if target > 0:
                self.player.setPosition(target)
                self.status.setText(f"已续播上次进度：{_fmt_ms(target)}")
                self.seek.setValue(target)
                self.time_now.setText(_fmt_ms(target))
            self._pending_resume_ms = 0

    def _on_state_changed(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self._set_play_visual(playing)
        if not playing and state == QMediaPlayer.PlaybackState.StoppedState:
            self._save_progress()

    def _on_media_status_changed(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            asset = self.assets[self._index]
            self._save_progress(finished=True)
            if self.prefs.auto_next and self._index < len(self.assets) - 1:
                self.play_asset(self._index + 1)
            else:
                self.status.setText(f"播放完成：{_asset_label(asset)}")
                self._show_osd("播放完成")
                self._update_buttons()

    def _on_player_error(self, error, error_string: str = "") -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        msg = error_string or str(error)
        self.status.setText(f"无法播放：{msg}")

    # -------------------------------------------------------------- progress
    def _save_progress(self, *, finished: bool = False) -> None:
        if not self.assets:
            return
        asset = self.assets[self._index]
        if asset.get("_external") or asset.get("id") is None:
            return
        if self._backend == "mpv" and self._mpv is not None:
            duration = self._mpv.duration_ms()
            pos_ms = self._mpv.position_ms()
        elif self.player is not None:
            duration = int(self.player.duration() or 0)
            pos_ms = int(self.player.position() or 0)
        else:
            return
        if duration <= 0 and pos_ms <= 0 and not finished:
            return
        if finished and pos_ms <= 0 and duration > 0:
            pos_ms = duration
        if pos_ms <= 0 and not finished:
            return  # 仅加载/未播放时不要把已有续播进度覆盖为 0
        try:
            self.catalog.save_progress(
                self.item_id, int(asset["id"]),
                position=pos_ms / 1000.0,
                total=(duration / 1000.0) if duration > 0 else None,
                finished=finished,
            )
        except Exception:
            pass

    _PLAYER_SHORTCUT_KEYS = frozenset({
        Qt.Key.Key_Space, Qt.Key.Key_K, Qt.Key.Key_F, Qt.Key.Key_F11, Qt.Key.Key_Escape,
        Qt.Key.Key_M, Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down,
        Qt.Key.Key_BracketLeft, Qt.Key.Key_BracketRight, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown,
    })

    def _handle_player_key(self, event: QKeyEvent) -> bool:
        """统一处理播放器快捷键（0.45.0）：无论焦点在对话框还是任何子控件，都先走这里。"""
        key = event.key()
        if key not in self._PLAYER_SHORTCUT_KEYS:
            return False
        mods = event.modifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
            return False
        # 下拉框/菜单/设置浮层打开时，让方向键等服务于弹出界面本身
        if self._is_popup_open():
            return False
        if key in (Qt.Key.Key_Space, Qt.Key.Key_K):
            self.toggle_play()
        elif key in (Qt.Key.Key_F, Qt.Key.Key_F11):
            self._toggle_fullscreen()
        elif key == Qt.Key.Key_Escape:
            if self.isFullScreen():
                self._toggle_fullscreen()
            else:
                self.reject()
        elif key == Qt.Key.Key_M:
            self.btn_mute.toggle()
        elif key == Qt.Key.Key_Left:
            self._seek_relative(-5000)
        elif key == Qt.Key.Key_Right:
            self._seek_relative(5000)
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            delta = 5 if key == Qt.Key.Key_Up else -5
            self.volume.setValue(max(0, min(100, self.volume.value() + delta)))
            if not self.btn_mute.isChecked():
                if self._backend == "mpv" and self._mpv is not None:
                    self._mpv.set_muted(False)
                elif self.audio_output is not None:
                    self.audio_output.setMuted(False)
        elif key in (Qt.Key.Key_BracketLeft, Qt.Key.Key_BracketRight):
            idx = self.speed_combo.currentIndex() + (-1 if key == Qt.Key.Key_BracketLeft else 1)
            self.speed_combo.setCurrentIndex(max(0, min(self.speed_combo.count() - 1, idx)))
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            self._step(-1 if key == Qt.Key.Key_PageUp else 1)
        else:
            return False
        return True

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        try:
            etype = event.type()
            if etype == QEvent.Type.Resize and watched is getattr(self, "stage", None):
                self._position_fullscreen_bar()
                self._position_playlist_overlay()
                self._reposition_osd()
            if etype == QEvent.Type.KeyPress and isinstance(watched, QWidget):
                if self._handle_player_key(event):
                    event.accept()
                    return True
                return super().eventFilter(watched, event)
            if self.isFullScreen() and etype in (
                QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                QEvent.Type.Wheel,
            ):
                try:
                    pos = event.globalPosition().toPoint()
                except Exception:
                    pos = QCursor.pos()
                self._update_fullscreen_mouse(pos)
        except Exception:
            pass
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self._handle_player_key(event):
            event.accept()
            return
        super().keyPressEvent(event)

    def _seek_relative(self, delta_ms: int) -> None:
        if self._backend == "mpv" and self._mpv is not None:
            duration = self._mpv.duration_ms()
            if duration <= 0:
                return
            self._pending_resume_ms = 0
            target = max(0, min(duration, self._mpv.position_ms() + delta_ms))
            self._mpv.seek_ms(target)
            self.seek.setValue(target)
            self.time_now.setText(_fmt_ms(target))
            self._show_osd(("快进 +" if delta_ms > 0 else "快退 ") + f"{abs(delta_ms) // 1000} 秒 · {_fmt_ms(target)}")
            return
        if self.player is None:
            return
        duration = int(self.player.duration() or 0)
        if duration <= 0:
            return
        self._pending_resume_ms = 0
        target = max(0, min(duration, int(self.player.position() or 0) + delta_ms))
        self.player.setPosition(target)
        self.seek.setValue(target)
        self.time_now.setText(_fmt_ms(target))
        self._show_osd(("快进 +" if delta_ms > 0 else "快退 ") + f"{abs(delta_ms) // 1000} 秒 · {_fmt_ms(target)}")

    def _cleanup_backend(self) -> None:
        poll = getattr(self, "_poll_timer", None)
        if poll is not None:
            poll.stop()
        if getattr(self, "_osd_timer", None) is not None:
            self._osd_timer.stop()
        if getattr(self, "_hide_timer", None) is not None:
            self._hide_timer.stop()
        if hasattr(self, "osd"):
            self.osd.hide()
        popup = getattr(self, "_settings_popup", None)
        if popup is not None:
            try:
                popup.close()
            except Exception:
                pass
            self._settings_popup = None
        if self._mpv is not None:
            mpv = self._mpv
            self._mpv = None
            try:
                mpv.stop()
            except Exception:
                pass
            try:
                mpv.terminate()
            except Exception:
                pass
        if self.player is not None:
            try:
                self.player.stop()
            except Exception:
                pass

    def done(self, result: int) -> None:
        if not self._closed:
            self._flush_pending_prefs()
            self._save_progress()
            self._closed = True
            self._cleanup_backend()
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._flush_pending_prefs()
        if not self._closed:
            self._save_progress()
            self._closed = True
            self._cleanup_backend()
        super().closeEvent(event)
