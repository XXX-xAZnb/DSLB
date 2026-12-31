"""DSLB 独立音乐播放器：iTunes 风格布局（左侧资料库/资料栏 + 主区 Now Playing 与曲目表）。

- 与视频播放器（MediaPlayerDialog）分开：只接收 audio 资产，不创建视频输出窗口。
- 音频引擎复用 libmpv（MpvEngine(audio_only=True)：vo=null / vid=no，仅音频输出），
  libmpv 不可用时回退 QtMultimedia QMediaPlayer + QAudioOutput。
- 配色复用播放器独立主题（PlayerPrefs.player_theme：深色·曜石 / 浅色·晨雾），
  在本窗口侧栏可切换并写入 player.json；与视频播放器共享播放器外观偏好。
"""
from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, QTimer, QUrl, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import shell as shell_ops
from ..core.catalog import Catalog
from ..core.kinds import AUDIO_EXT
from ..core.mpv_engine import MpvEngine, mpv_available
from ..core.player_prefs import PlayerPrefs, load_player_prefs, update_player_prefs
from ..core.readers import natural_key
from .endfield import ContourBackground
from .frameless_dialog import FramelessDialog
from .player_icons import player_icon
from .player_theme import (
    build_music_qss,
    build_player_palette,
    normalize_player_theme,
    player_tokens,
)


def _fmt_ms(ms: int | float) -> str:
    total = max(0, int((ms or 0) // 1000))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _fmt_bytes(n: int) -> str:
    try:
        v = float(n or 0)
    except Exception:
        return ""
    if v <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.1f} {unit}" if unit != "B" else f"{int(v)} B"
        v /= 1024.0
    return ""


def _first_int(value) -> int | None:
    if value is None:
        return None
    m = re.search(r"\d+", str(value))
    return int(m.group(0)) if m else None


def _parse_meta(asset: dict) -> dict:
    try:
        obj = json.loads(asset.get("meta_json") or "{}")
        return obj if isinstance(obj, dict) else {}
    except (TypeError, ValueError):
        return {}


@dataclass
class MusicTrack:
    asset: dict
    path: Path
    title: str
    artist: str
    album: str
    track_no: int | None
    disc_no: int | None
    year: str
    duration_ms: int
    fmt: str
    size: int
    meta: dict
    # 0.38.0：在线曲目（如网易云）没有本地 asset；stream_url 由控制器在加载时解析/刷新。
    stream_url: str = ""
    online: dict | None = None


def _duration_fallback(path: Path) -> int:
    try:
        import mutagen  # type: ignore

        info = getattr(mutagen.File(str(path)), "info", None)
        length = float(getattr(info, "length", 0.0) or 0.0)
        return int(length * 1000) if length > 0 else 0
    except Exception:
        return 0


def build_music_tracks(
    all_assets: list[dict],
    vault_root: str | Path,
    item: dict,
    *,
    read_duration_fallback: bool = True,
) -> list[MusicTrack]:
    """把条目音频资产整理成可播放曲目并按 disc/track 号或文件名自然排序。

    read_duration_fallback=False 时不为缺失时长的曲目逐个打开文件（音乐库全量列表用，
    避免数百首时阻塞 UI；表格显示 --:--，播放后由引擎回填时长）。
    """
    root = Path(vault_root)
    audio = [a for a in all_assets if str(a.get("kind") or "").lower() == "audio"]
    if not audio:
        audio = [
            a for a in all_assets
            if Path(str(a.get("original_name") or a.get("rel_path") or "")).suffix.lower() in AUDIO_EXT
        ]
    raw: list[tuple[int, MusicTrack]] = []
    for pos, asset in enumerate(audio):
        meta = _parse_meta(asset)
        name = str(asset.get("original_name") or Path(str(asset.get("rel_path") or "")).name)
        path = shell_ops.asset_path(root, asset)
        title = str(meta.get("title") or meta.get("display_title") or Path(name).stem or name)
        artist = str(
            meta.get("artist") or meta.get("albumartist") or meta.get("creator") or meta.get("composer")
            or item.get("creator") or "未知艺术家"
        )
        album = str(meta.get("album") or item.get("title") or "未知专辑")
        year = str(meta.get("year") or meta.get("date") or item.get("year") or "").strip()
        if len(year) > 4 and re.match(r"^\d{4}", year):
            year = year[:4]
        track_no = _first_int(meta.get("track") or meta.get("tracknumber"))
        disc_no = _first_int(meta.get("disc") or meta.get("discnumber"))
        dur = 0
        for key in ("duration", "length"):
            try:
                val = float(meta.get(key) or 0)
                if val > 0:
                    dur = int(val * 1000) if val < 100000 else int(val)
                    break
            except (TypeError, ValueError):
                continue
        if dur <= 0 and read_duration_fallback and path.exists():
            dur = _duration_fallback(path)
        fmt = str(asset.get("format") or path.suffix.lstrip(".") or "").upper()
        size = int(asset.get("size") or 0)
        raw.append((
            pos,
            MusicTrack(
                asset=asset, path=path, title=title, artist=artist, album=album,
                track_no=track_no, disc_no=disc_no, year=year, duration_ms=dur,
                fmt=fmt, size=size, meta=meta,
            ),
        ))
    has_tracks = any(t.track_no is not None for _, t in raw)
    if has_tracks:
        raw.sort(key=lambda pair: (
            pair[1].disc_no or 1,
            pair[1].track_no if pair[1].track_no is not None else 10 ** 6,
            natural_key(str(pair[1].asset.get("original_name") or pair[1].title)),
            pair[0],
        ))
    else:
        raw.sort(key=lambda pair: (
            natural_key(str(pair[1].asset.get("original_name") or pair[1].title)),
            pair[0],
        ))
    return [t for _, t in raw]


class MusicPlayerDialog(FramelessDialog):
    """独立音乐播放窗口：iTunes 式资料库侧栏 + Now Playing + 曲目表 + 播放控制。"""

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
        engine=None,
    ):
        super().__init__(parent, dark=True, resizable=True)
        self.prefs = prefs if prefs is not None else load_player_prefs()
        self._theme = normalize_player_theme(self.prefs.player_theme)
        self._pt = player_tokens(self._theme)
        self.catalog = catalog
        self.root = Path(vault_root)
        self.item_id = item_id
        self.item = catalog.get_item(item_id) or {}
        all_assets = list(assets) if assets is not None else catalog.list_assets(item_id)
        self._tracks = build_music_tracks(all_assets, self.root, self.item)
        if not self._tracks:
            raise ValueError("这个条目没有可播放的音频文件")
        self._index = 0
        if start_asset_id is not None:
            for i, t in enumerate(self._tracks):
                if t.asset.get("id") is not None and int(t.asset["id"]) == int(start_asset_id):
                    self._index = i
                    break
        self._album_title = str(self.item.get("title") or self._tracks[0].album or "音乐")
        self._album_artist = str(self.item.get("creator") or self._tracks[0].artist or "未知艺术家")
        self._album_year = str(self.item.get("year") or self._tracks[0].year or "").strip()
        saved_mode = self.prefs.music_play_mode if self.prefs.music_play_mode in ("order", "repeat_all", "repeat_one", "shuffle") else "order"
        self._shuffle = saved_mode == "shuffle"
        self._repeat = 2 if saved_mode == "repeat_one" else (1 if saved_mode == "repeat_all" else 0)  # 0=关 1=列表循环 2=单曲循环
        self._order = list(range(len(self._tracks)))
        self._order_pos = self._index
        if self._shuffle:
            self._rebuild_order(self._index)
        self._playing_visual = False
        self._seeking = False
        self._eof_handled = False
        self._qt_eof = False
        self._loaded_once = False
        self._closed = False
        self._current_pos_ms = 0
        self._current_duration_ms = int(self._tracks[self._index].duration_ms or 0)
        self._last_progress_save = time.monotonic()
        self._pending_resume_ms = 0
        self._injected_engine = engine
        self._backend = "mpv"
        self._mpv: MpvEngine | None = None
        self.player: QMediaPlayer | None = None
        self.audio_output: QAudioOutput | None = None
        self._shortcuts: list[QShortcut] = []

        self.setObjectName("musicPlayerDialog")
        self.setWindowTitle(f"音乐 · {self._album_title}")
        self.resize(1180, 780)
        self.setMinimumSize(960, 620)
        self._build_ui()
        self._sync_saved_mode_controls()
        self._init_backend(engine)
        self._install_shortcuts()
        self._apply_theme(self._theme)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(120)
        self._poll_timer.timeout.connect(self._poll_tick)
        self._poll_timer.start()
        self.finished.connect(self._on_finished_signal)
        self._load_track(self._index, autoplay=bool(auto_play), initial=True)

    # ================================================================ build UI
    def _build_ui(self) -> None:
        self._backdrop = ContourBackground(self.body, mode=self._theme)
        self._backdrop.setObjectName("musicBackdrop")
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.addWidget(self._backdrop)
        root = QHBoxLayout(self._backdrop)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(14)

        # ---------------- 左侧：资料库 / 专辑资料 / 导航 / 外观
        side = QFrame(self._backdrop)
        side.setObjectName("musicSidebar")
        side.setFixedWidth(232)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(16, 16, 16, 14)
        sl.setSpacing(8)
        self.side_header = QLabel("MUSIC LIBRARY · 音乐资料库", side)
        self.side_header.setObjectName("musicSidebarTitle")
        sl.addWidget(self.side_header)
        self.side_album_title = QLabel(self._album_title, side)
        self.side_album_title.setObjectName("musicAlbumTitleSide")
        self.side_album_title.setWordWrap(True)
        sl.addWidget(self.side_album_title)
        self.side_artist = QLabel(self._album_artist, side)
        self.side_artist.setObjectName("musicAlbumArtistSide")
        self.side_artist.setWordWrap(True)
        sl.addWidget(self.side_artist)
        self.side_meta = QLabel("", side)
        self.side_meta.setObjectName("musicAlbumMetaSide")
        self.side_meta.setWordWrap(True)
        sl.addWidget(self.side_meta)
        self.side_more = QLabel("", side)
        self.side_more.setObjectName("musicAlbumMetaSide")
        self.side_more.setWordWrap(True)
        sl.addWidget(self.side_more)

        div = QFrame(side)
        div.setObjectName("musicSideDivider")
        div.setFixedHeight(1)
        sl.addSpacing(4)
        sl.addWidget(div)
        sl.addSpacing(2)
        sec = QLabel("浏览", side)
        sec.setObjectName("musicSection")
        sl.addWidget(sec)

        self.btn_nav_now = QPushButton("正在播放", side)
        self.btn_nav_now.setObjectName("musicNavBtn")
        self.btn_nav_now.setCheckable(True)
        self.btn_nav_tracks = QPushButton(f"全部曲目  ·  {len(self._tracks)}", side)
        self.btn_nav_tracks.setObjectName("musicNavBtn")
        self.btn_nav_tracks.setCheckable(True)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_group.addButton(self.btn_nav_now, 0)
        self._nav_group.addButton(self.btn_nav_tracks, 1)
        self.btn_nav_now.setChecked(True)
        for b in (self.btn_nav_now, self.btn_nav_tracks):
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            sl.addWidget(b)
        self.btn_nav_now.clicked.connect(self._on_nav_now)
        self.btn_nav_tracks.clicked.connect(self._on_nav_tracks)

        sl.addStretch(1)
        self.btn_theme = QPushButton("切换到浅色主题", side)
        self.btn_theme.setObjectName("musicSideBtn")
        self.btn_theme.setAutoDefault(False)
        self.btn_theme.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.setToolTip("切换主题")
        self.btn_theme.clicked.connect(self._toggle_theme)
        sl.addWidget(self.btn_theme)
        root.addWidget(side)

        # ---------------- 右侧主区：Now Playing + 曲目表 + 状态
        main = QVBoxLayout()
        main.setSpacing(12)
        hero = QFrame(self._backdrop)
        hero.setObjectName("musicHero")
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(20, 16, 20, 16)
        hl.setSpacing(20)
        self.cover_label = QLabel(hero)
        self.cover_label.setObjectName("musicCover")
        self.cover_label.setFixedSize(136, 136)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(self.cover_label, 0, Qt.AlignmentFlag.AlignTop)

        right = QVBoxLayout()
        right.setSpacing(3)
        self.eyebrow = QLabel("NOW PLAYING", hero)
        self.eyebrow.setObjectName("musicEyebrow")
        right.addWidget(self.eyebrow)
        self.now_title = QLabel("—", hero)
        self.now_title.setObjectName("musicNowTitle")
        self.now_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.now_title.setMinimumHeight(34)
        right.addWidget(self.now_title)
        self.now_artist = QLabel("", hero)
        self.now_artist.setObjectName("musicNowArtist")
        self.now_artist.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right.addWidget(self.now_artist)
        self.now_album = QLabel("", hero)
        self.now_album.setObjectName("musicNowAlbum")
        self.now_album.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right.addWidget(self.now_album)
        right.addSpacing(4)

        seek_row = QHBoxLayout()
        seek_row.setSpacing(8)
        self.time_now = QLabel("00:00", hero)
        self.time_now.setObjectName("musicTime")
        self.time_now.setFixedWidth(44)
        self.time_now.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        seek_row.addWidget(self.time_now)
        from .media_player_dialog import SeekSlider, VolumeSlider

        self.seek = SeekSlider(Qt.Orientation.Horizontal, hero)
        self.seek.setObjectName("musicSeek")
        self.seek.setRange(0, 0)
        self.seek.sliderPressed.connect(self._on_seek_pressed)
        self.seek.sliderMoved.connect(self._on_seek_moved)
        self.seek.sliderReleased.connect(self._on_seek_released)
        seek_row.addWidget(self.seek, 1)
        self.time_total = QLabel("00:00", hero)
        self.time_total.setObjectName("musicTime")
        self.time_total.setFixedWidth(44)
        seek_row.addWidget(self.time_total)
        right.addLayout(seek_row)
        right.addSpacing(4)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(7)
        self.btn_shuffle = QPushButton(hero)
        self.btn_shuffle.setObjectName("musicTransport")
        self.btn_shuffle.setCheckable(True)
        self.btn_shuffle.setFixedSize(38, 38)
        self.btn_shuffle.setIconSize(QSize(19, 19))
        self.btn_shuffle.setToolTip("随机播放（关）")
        self.btn_shuffle.setAccessibleName("随机播放")
        self.btn_shuffle.clicked.connect(self._on_shuffle_toggled)
        ctrl.addWidget(self.btn_shuffle)
        self.btn_prev = QPushButton(hero)
        self.btn_prev.setObjectName("musicTransport")
        self.btn_prev.setFixedSize(38, 38)
        self.btn_prev.setIconSize(QSize(19, 19))
        self.btn_prev.setToolTip("上一首（PgUp）")
        self.btn_prev.setAccessibleName("上一首")
        self.btn_prev.clicked.connect(lambda: self._step(-1, manual=True))
        ctrl.addWidget(self.btn_prev)
        self.btn_play = QPushButton(hero)
        self.btn_play.setObjectName("musicPlayBtn")
        self.btn_play.setFixedSize(50, 50)
        self.btn_play.setIconSize(QSize(21, 21))
        self.btn_play.setToolTip("播放（空格）")
        self.btn_play.setAccessibleName("播放")
        self.btn_play.clicked.connect(self.toggle_play)
        ctrl.addWidget(self.btn_play)
        self.btn_next = QPushButton(hero)
        self.btn_next.setObjectName("musicTransport")
        self.btn_next.setFixedSize(38, 38)
        self.btn_next.setIconSize(QSize(19, 19))
        self.btn_next.setToolTip("下一首（PgDn）")
        self.btn_next.setAccessibleName("下一首")
        self.btn_next.clicked.connect(lambda: self._step(1, manual=True))
        ctrl.addWidget(self.btn_next)
        self.btn_repeat = QPushButton(hero)
        self.btn_repeat.setObjectName("musicTransport")
        self.btn_repeat.setCheckable(True)
        self.btn_repeat.setFixedSize(38, 38)
        self.btn_repeat.setIconSize(QSize(19, 19))
        self.btn_repeat.setToolTip("循环：关")
        self.btn_repeat.setAccessibleName("循环播放")
        self.btn_repeat.clicked.connect(self._on_repeat_toggled)
        ctrl.addWidget(self.btn_repeat)
        ctrl.addStretch(1)
        self.btn_mute = QPushButton(hero)
        self.btn_mute.setObjectName("musicTransport")
        self.btn_mute.setCheckable(True)
        self.btn_mute.setFixedSize(36, 36)
        self.btn_mute.setIconSize(QSize(18, 18))
        self.btn_mute.setToolTip("静音（M）")
        self.btn_mute.setAccessibleName("静音")
        self.btn_mute.toggled.connect(self._on_mute_toggled)
        ctrl.addWidget(self.btn_mute)
        self.volume = VolumeSlider(Qt.Orientation.Horizontal, hero)
        self.volume.setObjectName("musicVolume")
        self.volume.setRange(0, 100)
        self.volume.setValue(max(0, min(100, int(self.prefs.music_volume))))
        self.volume.setFixedWidth(110)
        self.volume.setToolTip("音量（点击/拖动调节；↑/↓ ±5%；自动记住上次音量）")
        self.volume.valueChanged.connect(self._on_volume_changed)
        ctrl.addWidget(self.volume)
        for b in (
            self.btn_shuffle, self.btn_prev, self.btn_play, self.btn_next,
            self.btn_repeat, self.btn_mute,
        ):
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        right.addLayout(ctrl)
        hl.addLayout(right, 1)
        main.addWidget(hero)

        self.table = QTableWidget(0, 6, self._backdrop)
        self.table.setObjectName("musicTrackTable")
        self.table.setHorizontalHeaderLabels(["#", "标题", "艺术家", "专辑", "时长", "格式"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 44)
        self.table.setColumnWidth(2, 150)
        self.table.setColumnWidth(3, 168)
        self.table.setColumnWidth(4, 62)
        self.table.setColumnWidth(5, 58)
        self.table.cellDoubleClicked.connect(self._on_table_double_clicked)
        main.addWidget(self.table, 1)

        self.status = QLabel("就绪", self._backdrop)
        self.status.setObjectName("musicStatus")
        main.addWidget(self.status)
        root.addLayout(main, 1)

    def _install_shortcuts(self) -> None:
        def bind(seq: str, slot):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(slot)
            self._shortcuts.append(sc)

        bind("Space", self.toggle_play)
        bind("Left", lambda: self._seek_relative(-5000))
        bind("Right", lambda: self._seek_relative(5000))
        bind("Up", lambda: self._adjust_volume(5))
        bind("Down", lambda: self._adjust_volume(-5))
        bind("M", self._toggle_mute)
        bind("PgUp", lambda: self._step(-1, manual=True))
        bind("PgDown", lambda: self._step(1, manual=True))
        bind("Esc", self.close)

    # ================================================================ backend
    def _init_backend(self, engine=None) -> None:
        if engine is not None:
            self._mpv = engine
            self._backend = "mpv"
            return
        backend = "mpv"
        try:
            from .media_player_dialog import _choose_player_backend

            backend = _choose_player_backend()
        except Exception:
            backend = "mpv" if mpv_available() else "qt"
        if backend == "mpv" and mpv_available():
            try:
                self._mpv = MpvEngine(
                    audio_only=True,
                    log_callback=self._on_mpv_log,
                    volume=float(self.volume.value()),
                    muted=False,
                )
                self._backend = "mpv"
                return
            except Exception as exc:
                self.status.setText(f"libmpv 不可用，回退 Qt 音频：{exc}")
                self._mpv = None
        self._backend = "qt"
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(float(self.volume.value()) / 100.0)
        self.player.setAudioOutput(self.audio_output)
        self.player.errorOccurred.connect(self._on_qt_error)

    def _on_mpv_log(self, level: str, text: str) -> None:
        if self._closed:
            return
        if level in ("error", "fatal"):
            self.status.setText(f"音频输出：{text[:110]}")

    def _on_qt_error(self, *_args) -> None:
        if self._closed or self.player is None:
            return
        self.status.setText(f"音频播放错误：{self.player.errorString() or '未知错误'}")

    def _save_pref_fields(self, **changes) -> None:
        self.prefs = replace(self.prefs, **changes)
        try:
            self.prefs = update_player_prefs(changes, base=self.prefs)
        except Exception as exc:
            self.status.setText(f"保存播放器设置失败：{exc}")

    def _sync_saved_mode_controls(self) -> None:
        self.btn_shuffle.blockSignals(True)
        self.btn_shuffle.setChecked(bool(self._shuffle))
        self.btn_shuffle.blockSignals(False)
        self.btn_shuffle.setToolTip("随机播放（开）" if self._shuffle else "随机播放（关）")
        self.btn_repeat.blockSignals(True)
        self.btn_repeat.setChecked(self._repeat != 0)
        self.btn_repeat.blockSignals(False)
        self.btn_repeat.setToolTip(f"循环：{ {0: '关', 1: '列表循环', 2: '单曲循环'}[self._repeat] }")

    def _mode_pref_value(self) -> str:
        if self._repeat == 2:
            return "repeat_one"
        if self._shuffle:
            return "shuffle"
        if self._repeat == 1:
            return "repeat_all"
        return "order"

    def _persist_mode(self) -> None:
        self._save_pref_fields(music_play_mode=self._mode_pref_value())

    def _on_finished_signal(self, *_args) -> None:
        self._shutdown()

    # ================================================================ tracks / UI data
    def _rebuild_order(self, start_index: int | None = None) -> None:
        n = len(self._tracks)
        start = self._index if start_index is None else int(start_index)
        rest = [i for i in range(n) if i != start]
        random.shuffle(rest)
        self._order = [start] + rest
        self._order_pos = 0

    def _update_sidebar_meta(self) -> None:
        n = len(self._tracks)
        total_ms = sum(int(t.duration_ms or 0) for t in self._tracks)
        dur_text = _fmt_ms(total_ms) if total_ms > 0 else "时长未知"
        self.side_meta.setText(f"{n} 首  ·  {dur_text}")
        fmts: list[str] = []
        for t in self._tracks:
            if t.fmt and t.fmt not in fmts:
                fmts.append(t.fmt)
        bits: list[str] = []
        if self._album_year:
            bits.append(self._album_year)
        if fmts:
            bits.append(" / ".join(fmts[:4]))
        self.side_more.setText("  ·  ".join(bits))
        self.btn_nav_tracks.setText(f"全部曲目  ·  {n}")

    def _populate_table(self) -> None:
        table = getattr(self, "table", None)
        if table is None:
            return
        table.blockSignals(True)
        table.clearContents()
        table.setRowCount(len(self._tracks))
        for r, track in enumerate(self._tracks):
            num = str(track.track_no if track.track_no is not None else (r + 1))
            dur = _fmt_ms(track.duration_ms) if track.duration_ms > 0 else "--:--"
            values = [num, track.title, track.artist, track.album, dur, track.fmt or "AUDIO"]
            for c, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setData(Qt.ItemDataRole.UserRole, r)
                if c in (0, 4, 5):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                if c == 1:
                    item.setToolTip(f"{track.title}\n{track.artist} · {track.album}")
                else:
                    item.setToolTip(text)
                table.setItem(r, c, item)
        table.blockSignals(False)
        self._refresh_track_styles()
        self._update_sidebar_meta()

    def _refresh_track_styles(self) -> None:
        table = getattr(self, "table", None)
        if table is None or table.rowCount() != len(self._tracks):
            return
        for r, track in enumerate(self._tracks):
            current = r == self._index
            for c in range(table.columnCount()):
                item = table.item(r, c)
                if item is None:
                    continue
                f = QFont(item.font())
                f.setBold(current and c in (0, 1))
                item.setFont(f)
                if c == 1:
                    item.setText(("▶  " if current else "     ") + track.title)
        table.blockSignals(True)
        if 0 <= self._index < table.rowCount():
            table.selectRow(self._index)
            it = table.item(self._index, 1)
            if it is not None:
                table.scrollToItem(it, QAbstractItemView.ScrollHint.PositionAtCenter)
        table.blockSignals(False)

    def _update_track_duration(self, index: int, duration_ms: int) -> None:
        if not (0 <= index < len(self._tracks)) or duration_ms <= 0:
            return
        if self._tracks[index].duration_ms == duration_ms:
            return
        self._tracks[index].duration_ms = int(duration_ms)
        if 0 <= index < self.table.rowCount():
            item = self.table.item(index, 4)
            if item is not None:
                item.setText(_fmt_ms(duration_ms))
        self._update_sidebar_meta()

    # ================================================================ cover / theme
    def _make_cover_pixmap(self, size: int = 136) -> QPixmap:
        ratio = 2
        px = size * ratio
        out = QPixmap(px, px)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        radius = 18.0
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, px, px), radius, radius)
        p.setClipPath(path)
        thumb = self.root / ".vault" / "thumbs" / f"{self.item_id}.jpg"
        src = QPixmap(str(thumb)) if thumb.exists() else QPixmap()
        if not src.isNull():
            scaled = src.scaled(
                px, px, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            dx = max(0, (scaled.width() - px) // 2)
            dy = max(0, (scaled.height() - px) // 2)
            p.drawPixmap(0, 0, scaled, dx, dy, px, px)
        else:
            t = self._pt
            grad = QLinearGradient(0, 0, px, px)
            grad.setColorAt(0.0, QColor(t["accent"]))
            grad.setColorAt(1.0, QColor(t["accent_deep"]))
            p.fillRect(0, 0, px, px, grad)
            # 同心唱片纹 + 专辑首字母
            p.setPen(QPen(QColor(255, 255, 255, 42), 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for r in range(26, px // 2, 24):
                p.drawEllipse(QRectF(px / 2 - r, px / 2 - r, r * 2, r * 2))
            initial = (self._album_title.strip()[:1] or "♪").upper()
            font = QFont("Bahnschrift", 1)
            font.setPixelSize(int(px * 0.42))
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor(t["accent_ink"]))
            p.drawText(QRectF(0, 0, px, px), int(Qt.AlignmentFlag.AlignCenter), initial)
        p.setClipping(False)
        p.setPen(QPen(QColor(self._pt["border"]), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(1, 1, px - 2, px - 2), radius, radius)
        p.end()
        # 以 2x 分辨率绘制后缩到逻辑尺寸，避免高 DPI 位图只显示左上角一块
        return out.scaled(
            size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )

    def _apply_cover(self) -> None:
        if hasattr(self, "cover_label"):
            self.cover_label.setPixmap(self._make_cover_pixmap(136))

    def _refresh_icons(self) -> None:
        t = self._pt
        icon = t["icon"]
        self.btn_shuffle.setIcon(player_icon("shuffle", icon))
        self.btn_prev.setIcon(player_icon("prev", icon))
        self.btn_play.setIcon(player_icon("pause" if self._playing_visual else "play", t["accent_ink"]))
        self.btn_next.setIcon(player_icon("next", icon))
        self.btn_repeat.setIcon(player_icon("repeat_one" if self._repeat == 2 else "repeat", icon))
        self.btn_mute.setIcon(player_icon("muted" if self.btn_mute.isChecked() else "volume", icon))

    def _apply_theme(self, mode: str) -> None:
        mode = normalize_player_theme(mode)
        self._theme = mode
        self._pt = player_tokens(mode)
        self.setPalette(build_player_palette(mode))
        self.setStyleSheet(build_music_qss(mode))
        if hasattr(self, "_backdrop"):
            self._backdrop.set_mode(mode)
        self.set_dark_dialog(mode == "dark")
        self.btn_theme.setText("切换到深色主题" if mode == "light" else "切换到浅色主题")
        self._refresh_icons()
        self._apply_cover()
        self._populate_table()
        self.update()

    def _toggle_theme(self) -> None:
        mode = "light" if self._theme == "dark" else "dark"
        self._apply_theme(mode)
        self._save_pref_fields(player_theme=mode)
        self.status.setText("外观已切换为浅色 · 晨雾" if mode == "light" else "外观已切换为深色 · 曜石")

    # ================================================================ playback
    def play_track(self, index: int) -> None:
        if 0 <= index < len(self._tracks):
            if self._shuffle:
                self._rebuild_order(index)
                self._load_track(index, autoplay=True, preserve_order=True)
            else:
                self._load_track(index, autoplay=True)

    def _resume_position_ms(self, track: MusicTrack) -> int:
        if not self.prefs.resume_progress:
            return 0
        aid = track.asset.get("id")
        if aid is None:
            return 0
        try:
            prog = self.catalog.get_progress(self.item_id, int(aid))
        except Exception:
            prog = None
        if not prog or prog.get("finished"):
            return 0
        try:
            pos_ms = int(float(prog.get("position") or 0.0) * 1000.0)
            total_ms = int(float(prog.get("total") or 0.0) * 1000.0)
        except (TypeError, ValueError):
            return 0
        if pos_ms <= 3000:
            return 0
        if total_ms > 0 and pos_ms >= total_ms * 0.96:
            return 0
        if track.duration_ms > 0 and pos_ms >= track.duration_ms - 1000:
            return 0
        return max(0, pos_ms)

    def _load_track(
        self, index: int, *, autoplay: bool = True, preserve_order: bool = False, initial: bool = False
    ) -> None:
        if not (0 <= index < len(self._tracks)) or self._closed:
            return
        if self._loaded_once and not self._eof_handled:
            self._save_progress()
        self._index = int(index)
        track = self._tracks[self._index]
        if self._shuffle:
            if not preserve_order:
                self._rebuild_order(self._index)
        else:
            self._order_pos = self._index
        self._eof_handled = False
        self._qt_eof = False
        self._seeking = False
        self._current_duration_ms = int(track.duration_ms or 0)
        resume_ms = self._resume_position_ms(track)
        self._pending_resume_ms = resume_ms
        self._current_pos_ms = resume_ms
        self.seek.blockSignals(True)
        self.seek.setRange(0, max(1, int(self._current_duration_ms or 0)))
        self.seek.setValue(int(resume_ms))
        self.seek.blockSignals(False)
        self.time_now.setText(_fmt_ms(resume_ms) if resume_ms > 0 else "00:00")
        self.time_total.setText(_fmt_ms(track.duration_ms) if track.duration_ms > 0 else "--:--")

        loaded_ok = True
        try:
            if self._backend == "mpv" and self._mpv is not None:
                self._mpv.load(track.path, start_sec=resume_ms / 1000.0, autoplay=bool(autoplay))
                try:
                    self._mpv.set_volume(float(self.volume.value()))
                    self._mpv.set_muted(bool(self.btn_mute.isChecked()))
                except Exception:
                    pass
            elif self.player is not None:
                self.player.setSource(QUrl.fromLocalFile(str(track.path)))
                if resume_ms > 0:
                    self.player.setPosition(int(resume_ms))
                if autoplay:
                    self.player.play()
                else:
                    self.player.pause()
        except Exception as exc:
            loaded_ok = False
            self.status.setText(f"无法加载音频：{exc}")
        self._loaded_once = True
        self._playing_visual = bool(autoplay) and loaded_ok
        self._set_play_visual(self._playing_visual)
        self._update_now_playing()
        self._refresh_track_styles()
        self._update_buttons()
        self._last_progress_save = time.monotonic()
        if initial:
            self._update_sidebar_meta()

    def _update_now_playing(self) -> None:
        track = self._tracks[self._index]
        n = len(self._tracks)
        self.eyebrow.setText(f"NOW PLAYING  ·  {self._index + 1:02d} / {n:02d}")
        self.now_title.setText(track.title)
        self.now_title.setToolTip(track.title)
        self.now_artist.setText(track.artist)
        self.now_artist.setToolTip(track.artist)
        album_line = track.album
        if track.year:
            album_line += f"  ·  {track.year}"
        self.now_album.setText(album_line)
        self.now_album.setToolTip(album_line)
        bits = [b for b in (track.fmt or "AUDIO", _fmt_bytes(track.size), track.path.name) if b]
        self.status.setText("  ·  ".join(bits))
        self.setWindowTitle(f"音乐 · {self._album_title}")
        self._update_buttons()

    def _set_play_visual(self, playing: bool) -> None:
        self._playing_visual = bool(playing)
        self.btn_play.setIcon(player_icon("pause" if playing else "play", self._pt["accent_ink"]))
        self.btn_play.setToolTip("暂停（空格）" if playing else "播放（空格）")
        self.btn_play.setAccessibleName("暂停" if playing else "播放")

    def _is_playing(self) -> bool:
        if self._closed:
            return False
        if self._backend == "mpv" and self._mpv is not None:
            try:
                return not bool(self._mpv.is_paused()) and not self._eof_handled and not bool(self._mpv.eof_reached())
            except Exception:
                return self._playing_visual
        if self.player is not None:
            return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        return self._playing_visual

    def play(self) -> None:
        if self._closed or not self._tracks:
            return
        try:
            if self._backend == "mpv" and self._mpv is not None:
                if self._eof_handled:
                    self._eof_handled = False
                    self._seek_to(0)
                self._mpv.play()
            elif self.player is not None:
                if self._qt_eof or self.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                    self._seek_to(0)
                    self._qt_eof = False
                self.player.play()
            self._eof_handled = False
            self._set_play_visual(True)
        except Exception as exc:
            self.status.setText(f"播放失败：{exc}")
            self._set_play_visual(False)

    def pause(self) -> None:
        if self._closed:
            return
        try:
            if self._backend == "mpv" and self._mpv is not None:
                self._mpv.pause()
            elif self.player is not None:
                self.player.pause()
        except Exception:
            pass
        self._set_play_visual(False)
        self._save_progress()

    def toggle_play(self) -> None:
        if self._is_playing():
            self.pause()
        else:
            self.play()

    def _seek_ms_current(self) -> int:
        if self._backend == "mpv" and self._mpv is not None:
            try:
                return int(self._mpv.position_ms())
            except Exception:
                return 0
        if self.player is not None:
            try:
                return int(self.player.position())
            except Exception:
                return 0
        return 0

    def _duration_ms_current(self) -> int:
        if self._backend == "mpv" and self._mpv is not None:
            try:
                return int(self._mpv.duration_ms())
            except Exception:
                return 0
        if self.player is not None:
            try:
                return int(self.player.duration())
            except Exception:
                return 0
        return 0

    def _seek_to(self, ms: int) -> None:
        target = max(0, int(ms))
        if self._current_duration_ms > 0:
            target = min(target, self._current_duration_ms)
        try:
            if self._backend == "mpv" and self._mpv is not None:
                self._mpv.seek_ms(target)
            elif self.player is not None:
                self.player.setPosition(target)
        except Exception as exc:
            self.status.setText(f"跳转失败：{exc}")
            return
        self._current_pos_ms = target
        self._eof_handled = False
        self._qt_eof = False
        self.seek.blockSignals(True)
        self.seek.setValue(target)
        self.seek.blockSignals(False)
        self.time_now.setText(_fmt_ms(target))
        self._update_buttons()

    def _seek_relative(self, delta_ms: int) -> None:
        if self._closed:
            return
        base = self._seek_ms_current()
        target = max(0, base + int(delta_ms))
        if self._current_duration_ms > 0:
            target = min(target, self._current_duration_ms)
        self._seek_to(target)
        self._show_status_hint(f"{'快进' if delta_ms > 0 else '快退'} {abs(int(delta_ms)) // 1000} 秒")

    def _on_seek_pressed(self) -> None:
        self._seeking = True

    def _on_seek_moved(self, value: int) -> None:
        self.time_now.setText(_fmt_ms(value))

    def _on_seek_released(self) -> None:
        self._seeking = False
        self._seek_to(int(self.seek.value()))

    def _on_volume_changed(self, value: int) -> None:
        if self._closed:
            return
        try:
            if self._backend == "mpv" and self._mpv is not None:
                self._mpv.set_volume(float(value))
            elif self.audio_output is not None:
                self.audio_output.setVolume(max(0.0, min(1.0, float(value) / 100.0)))
        except Exception:
            pass
        self._save_pref_fields(music_volume=max(0, min(100, int(value))))

    def _adjust_volume(self, delta: int) -> None:
        self.volume.setValue(max(0, min(100, int(self.volume.value()) + int(delta))))
        self._show_status_hint(f"音量 {int(self.volume.value())}%")

    def _on_mute_toggled(self, checked: bool) -> None:
        try:
            if self._backend == "mpv" and self._mpv is not None:
                self._mpv.set_muted(bool(checked))
            elif self.audio_output is not None:
                self.audio_output.setMuted(bool(checked))
        except Exception:
            pass
        self._refresh_icons()
        self.btn_mute.setToolTip("取消静音（M）" if checked else "静音（M）")
        self.btn_mute.setAccessibleName("取消静音" if checked else "静音")

    def _toggle_mute(self) -> None:
        self.btn_mute.toggle()

    def _on_shuffle_toggled(self, checked: bool) -> None:
        self._shuffle = bool(checked)
        if self._shuffle:
            self._rebuild_order(self._index)
        else:
            self._order = list(range(len(self._tracks)))
            self._order_pos = self._index
        self.btn_shuffle.setToolTip("随机播放（开）" if self._shuffle else "随机播放（关）")
        self._update_buttons()
        self._persist_mode()
        self._show_status_hint("已开启随机播放" if self._shuffle else "已关闭随机播放")

    def _on_repeat_toggled(self, _checked: bool) -> None:
        self._repeat = (self._repeat + 1) % 3
        self.btn_repeat.setChecked(self._repeat != 0)
        self.btn_repeat.setIcon(player_icon("repeat_one" if self._repeat == 2 else "repeat", self._pt["icon"]))
        label = {0: "关", 1: "列表循环", 2: "单曲循环"}[self._repeat]
        self.btn_repeat.setToolTip(f"循环：{label}")
        self._update_buttons()
        self._persist_mode()
        self._show_status_hint(f"循环：{label}")

    def _neighbor(self, delta: int, *, wrap: bool):
        n = len(self._tracks)
        if n <= 0:
            return None
        if self._shuffle:
            pos = self._order_pos + int(delta)
            m = len(self._order)
            if pos < 0:
                if not wrap:
                    return None
                pos = m - 1
            elif pos >= m:
                if not wrap:
                    return None
                pos = 0
            return self._order[pos], pos
        idx = self._index + int(delta)
        if idx < 0:
            if not wrap:
                return None
            idx = n - 1
        elif idx >= n:
            if not wrap:
                return None
            idx = 0
        return idx, None

    def _apply_neighbor(self, target, *, autoplay: bool = True) -> bool:
        if not target:
            return False
        idx, order_pos = target
        if order_pos is not None:
            self._order_pos = order_pos
            self._load_track(idx, autoplay=autoplay, preserve_order=True)
        else:
            self._load_track(idx, autoplay=autoplay)
        return True

    def _step(self, delta: int, *, manual: bool = False) -> None:
        if self._closed or not self._tracks:
            return
        if delta < 0 and manual:
            if self._seek_ms_current() > 3000 and not self._eof_handled:
                self._seek_to(0)
                return
        target = self._neighbor(delta, wrap=(self._repeat == 1))
        if target is None:
            self._show_status_hint("已经是第一首" if delta < 0 else "已经是最后一首")
            return
        self._apply_neighbor(target, autoplay=True)

    def _update_buttons(self) -> None:
        if not hasattr(self, "btn_prev"):
            return
        try:
            can_prev = self._current_pos_ms > 3000 or self._neighbor(-1, wrap=(self._repeat == 1)) is not None
            can_next = self._neighbor(1, wrap=(self._repeat == 1)) is not None
        except Exception:
            can_prev = can_next = True
        self.btn_prev.setEnabled(bool(can_prev))
        self.btn_next.setEnabled(bool(can_next))

    def _on_table_double_clicked(self, row: int, _col: int) -> None:
        self.play_track(int(row))

    def _on_nav_now(self) -> None:
        self.btn_nav_now.setChecked(True)
        self._scroll_to_current()

    def _on_nav_tracks(self) -> None:
        self.btn_nav_tracks.setChecked(True)
        self._scroll_to_current()

    def _scroll_to_current(self) -> None:
        if hasattr(self, "table") and 0 <= self._index < self.table.rowCount():
            self.table.selectRow(self._index)
            item = self.table.item(self._index, 1)
            if item is not None:
                self.table.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _show_status_hint(self, text: str) -> None:
        if hasattr(self, "status"):
            self.status.setText(text)

    # ================================================================ ticking / EOF / progress
    def _poll_tick(self) -> None:
        if self._closed or not hasattr(self, "seek"):
            return
        if self._backend == "mpv" and self._mpv is not None:
            try:
                pos = int(self._mpv.position_ms())
                dur = int(self._mpv.duration_ms())
                eof = bool(self._mpv.eof_reached())
                paused = bool(self._mpv.is_paused())
            except Exception:
                return
        elif self.player is not None:
            try:
                pos = int(self.player.position())
                dur = int(self.player.duration())
                eof = self.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia
                paused = self.player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
            except Exception:
                return
        else:
            return
        if dur > 0 and self._tracks[self._index].duration_ms <= 0:
            self._update_track_duration(self._index, dur)
        if not self._seeking:
            dur_eff = dur or self._current_duration_ms
            if dur_eff > 0:
                self._current_duration_ms = int(dur_eff)
                if self.seek.maximum() != int(dur_eff):
                    self.seek.blockSignals(True)
                    self.seek.setRange(0, int(dur_eff))
                    self.seek.blockSignals(False)
                self.time_total.setText(_fmt_ms(dur_eff))
                p = max(0, min(int(pos), int(dur_eff)))
                self.seek.blockSignals(True)
                self.seek.setValue(p)
                self.seek.blockSignals(False)
                self.time_now.setText(_fmt_ms(p))
                self._current_pos_ms = p
            self._update_buttons()
        if eof and not self._eof_handled:
            self._eof_handled = True
            self._qt_eof = True
            self._save_progress(finished=True)
            QTimer.singleShot(0, self._on_track_finished)
            return
        now = time.monotonic()
        if not paused and not self._seeking and now - self._last_progress_save >= 5.0:
            self._last_progress_save = now
            self._save_progress()

    def _on_track_finished(self) -> None:
        if self._closed:
            return
        if self._repeat == 2:
            self._eof_handled = False
            self._qt_eof = False
            self._seek_to(0)
            self.play()
            return
        can_auto = bool(self.prefs.auto_next) or self._repeat == 1
        if can_auto:
            target = self._neighbor(1, wrap=(self._repeat == 1))
            if self._apply_neighbor(target, autoplay=True):
                return
        self._set_play_visual(False)
        self._current_pos_ms = self._current_duration_ms
        self.seek.blockSignals(True)
        self.seek.setValue(max(0, int(self._current_duration_ms or 0)))
        self.seek.blockSignals(False)
        if self._current_duration_ms > 0:
            self.time_now.setText(_fmt_ms(self._current_duration_ms))
        self.status.setText("播放结束 · 已是最后一首")

    def _save_progress(self, *, finished: bool = False) -> None:
        if not self._tracks or not (0 <= self._index < len(self._tracks)):
            return
        track = self._tracks[self._index]
        aid = track.asset.get("id")
        if aid is None:
            return
        duration_s = float(self._current_duration_ms or 0) / 1000.0
        pos_s = max(0.0, float(self._current_pos_ms or 0) / 1000.0)
        if duration_s <= 0 and pos_s <= 0 and not finished:
            return
        if duration_s > 0 and pos_s > duration_s:
            pos_s = duration_s
        percent = (pos_s / duration_s * 100.0) if duration_s > 0 else None
        try:
            self.catalog.save_progress(
                self.item_id, int(aid), position=pos_s,
                total=duration_s if duration_s > 0 else None,
                percent=percent, finished=bool(finished),
            )
        except Exception:
            pass

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._save_progress(finished=bool(self._eof_handled))
        except Exception:
            pass
        try:
            if getattr(self, "_poll_timer", None) is not None:
                self._poll_timer.stop()
        except Exception:
            pass
        engine = self._mpv
        self._mpv = None
        if engine is not None:
            try:
                engine.terminate()
            except Exception:
                pass
        if self.player is not None:
            try:
                self.player.stop()
                self.player.setSource(QUrl())
            except Exception:
                pass

    def closeEvent(self, event) -> None:  # noqa: N802
        self._shutdown()
        super().closeEvent(event)
