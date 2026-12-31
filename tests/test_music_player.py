"""0.24.0 独立音乐播放器：iTunes 式布局、音频专用后端、播放控制、主题、路由。"""
from __future__ import annotations

import hashlib
import io
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QWidget

from dslb.core.player_prefs import PlayerPrefs


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _wav_bytes(seed: int = 1, seconds: float = 0.2) -> bytes:
    b = io.BytesIO()
    sr = 8000
    frames = sr * seconds
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((seed.to_bytes(2, "little", signed=False)) * int(frames))
    return b.getvalue()


def _ensure_music(vault, item_id: str, title: str = "夜航电台 · 城市精选"):
    if vault.catalog.get_item(item_id) is None:
        vault.catalog.create_item("music", title, item_id=item_id)


def _add_track(
    vault,
    item_id: str = "mus_lib001",
    *,
    name: str,
    title: str,
    artist: str = "林深",
    album: str = "夜航电台",
    track: str | None = "1/12",
    duration: float = 200.0,
    fmt: str = "mp3",
    wav_seed: int | None = None,
):
    _ensure_music(vault, item_id)
    if wav_seed is not None:
        data = _wav_bytes(wav_seed)
        fmt = "wav"
    else:
        n = len(vault.catalog.list_assets(item_id))
        data = f"ID3-DSLB-{item_id}-{n}-{name}".encode("utf-8") + b"\x00" * 64
    rel = f"library/music/{item_id}/{name}"
    p = vault.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    meta = {"title": title, "artist": artist, "album": album, "duration": duration, "date": "2026"}
    if track is not None:
        meta["track"] = track
    vault.catalog.add_asset(
        item_id, role="main", kind="audio", rel_path=rel, original_name=name,
        format=fmt, size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta=meta,
    )
    return int(vault.catalog.list_assets(item_id)[-1]["id"])


class FakeMusicEngine:
    def __init__(self, duration: int = 200_000):
        self.loaded: list[dict] = []
        self.terminated = False
        self.paused = True
        self.pos = 0
        self.dur = duration
        self.eof = False
        self.volume = 80.0
        self.muted = False
        self.seeks: list[int] = []

    def load(self, path, *, start_sec: float = 0.0, autoplay: bool = True):
        self.loaded.append({"path": Path(path), "start_sec": float(start_sec), "autoplay": bool(autoplay)})
        self.pos = int(float(start_sec) * 1000)
        self.paused = not autoplay
        self.eof = False

    def play(self):
        self.paused = False
        self.eof = False

    def pause(self):
        self.paused = True

    def is_paused(self) -> bool:
        return self.paused

    def eof_reached(self) -> bool:
        return self.eof

    def position_ms(self) -> int:
        return self.pos

    def duration_ms(self) -> int:
        return self.dur

    def seek_ms(self, ms: int):
        self.seeks.append(int(ms))
        self.pos = int(ms)
        self.eof = False

    def set_volume(self, v: float):
        self.volume = float(v)

    def set_muted(self, m: bool):
        self.muted = bool(m)

    def terminate(self):
        self.terminated = True


def _pump(qapp, n: int = 2):
    for _ in range(n):
        qapp.processEvents()


def _make_dialog(vault, item_id: str, engine=None, *, auto_play=False, prefs=None):
    from dslb.ui.music_player_dialog import MusicPlayerDialog

    prefs = prefs or PlayerPrefs(player_theme="dark", auto_next=True, resume_progress=False)
    return MusicPlayerDialog(
        vault.catalog, vault.root, item_id, engine=engine, auto_play=auto_play, prefs=prefs
    )


# --------------------------------------------------------------------------- layout
def test_music_track_sorting_and_itunes_layout(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.core.readers import MODE_MEDIA, MODE_MUSIC, builtin_kind_for_asset
    from dslb.ui.music_player_dialog import build_music_tracks

    assert builtin_kind_for_asset({"kind": "audio"}) == MODE_MUSIC
    assert builtin_kind_for_asset({"kind": "video"}) == MODE_MEDIA

    _add_track(vault, "mus_layout", name="z-last.mp3", title="第二首", track="2/12", duration=201.0)
    _add_track(vault, "mus_layout", name="a-first.flac", title="第一首", track="1/12", duration=190.0, fmt="flac")
    _add_track(vault, "mus_layout", name="m-tenth.wav", title="第十首", track="10/12", duration=230.0, fmt="wav")
    _add_track(vault, "mus_layout", name="b-untracked.opus", title="无曲号", track=None, duration=180.0, fmt="opus")
    item = vault.catalog.get_item("mus_layout")
    tracks = build_music_tracks(vault.catalog.list_assets("mus_layout"), vault.root, item)
    assert [t.title for t in tracks] == ["第一首", "第二首", "第十首", "无曲号"]
    assert all(t.duration_ms > 0 for t in tracks)
    assert [t.fmt for t in tracks] == ["FLAC", "MP3", "WAV", "OPUS"]

    fake = FakeMusicEngine()
    dlg = _make_dialog(vault, "mus_layout", fake)
    dlg.show()
    _pump(qapp)
    try:
        assert dlg.objectName() == "musicPlayerDialog"
        assert dlg._backend == "mpv"
        assert dlg._theme == "dark" and dlg._dark_dialog is True
        assert [t.title for t in dlg._tracks] == ["第一首", "第二首", "第十首", "无曲号"]
        assert fake.loaded and fake.loaded[0]["path"].name == "a-first.flac"
        assert fake.loaded[0]["autoplay"] is False
        assert dlg.now_title.text() == "第一首"
        assert dlg.now_artist.text() == "林深"
        assert "夜航电台" in dlg.now_album.text()
        assert dlg.eyebrow.text().endswith("01 / 04")
        assert dlg.windowTitle() == "音乐 · 夜航电台 · 城市精选"

        assert dlg.table.rowCount() == 4 and dlg.table.columnCount() == 6
        headers = [dlg.table.horizontalHeaderItem(c).text() for c in range(6)]
        assert headers == ["#", "标题", "艺术家", "专辑", "时长", "格式"]
        assert dlg.table.item(0, 1).text().startswith("▶")
        assert not dlg.table.item(1, 1).text().startswith("▶")
        assert "夜航电台" in dlg.side_album_title.text()
        assert dlg.side_meta.text().startswith("4 首")
        assert dlg.btn_nav_tracks.text().endswith("4")
        assert dlg.btn_theme.text() == "切换到浅色主题"

        # iTunes 式三区布局：左资料栏 + 右上方 Now Playing 主视觉 + 下方曲目表
        sidebar = dlg.findChild(QFrame, "musicSidebar")
        hero = dlg.findChild(QFrame, "musicHero")
        table = dlg.table
        assert sidebar is not None and hero is not None
        assert sidebar.geometry().x() < hero.geometry().x()
        assert hero.geometry().y() < table.geometry().y()
        assert sidebar.width() == 232
        assert dlg.width() >= 1180 and dlg.height() >= 780
        assert dlg.cover_label.pixmap() is not None and not dlg.cover_label.pixmap().isNull()
        assert dlg.cover_label.width() == 136 and dlg.cover_label.height() == 136
        assert isinstance(dlg, QWidget) and dlg.isVisible()

        qss = dlg.styleSheet()
        assert "QDialog#musicPlayerDialog" in qss
        assert "QTableWidget#musicTrackTable" in qss
        assert "$" not in qss
        assert "#000000" in qss  # 深色 · 纯黑影院底色（0.47.0 整体黑色配色）
    finally:
        dlg.close()
        _pump(qapp)
    assert dlg._closed and fake.terminated


# --------------------------------------------------------------------------- controls / theme
def test_music_player_controls_theme_and_prefs(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.core.player_prefs import load_player_prefs

    _add_track(vault, "mus_ctrl", name="01 one.wav", title="第一首", track="1/12", duration=200.0, wav_seed=11)
    _add_track(vault, "mus_ctrl", name="02 two.wav", title="第二首", track="2/12", duration=210.0, wav_seed=12)
    _add_track(vault, "mus_ctrl", name="03 three.wav", title="第三首", track="3/12", duration=220.0, wav_seed=13)
    fake = FakeMusicEngine(duration=200_000)
    dlg = _make_dialog(vault, "mus_ctrl", fake)
    dlg.show()
    _pump(qapp)
    try:
        # 播放/暂停
        dlg.btn_play.click()
        _pump(qapp)
        assert fake.paused is False and dlg._playing_visual is True
        fake.dur = 200_000
        fake.pos = 42_000
        dlg._poll_tick()
        _pump(qapp)
        assert dlg.time_now.text() == "00:42"
        assert dlg.time_total.text() == "03:20"
        assert dlg.seek.value() == 42_000
        dlg.btn_play.click()
        _pump(qapp)
        assert fake.paused is True and dlg._playing_visual is False
        prog = vault.catalog.get_progress("mus_ctrl", int(dlg._tracks[0].asset["id"]))
        assert prog is not None and abs(float(prog["position"]) - 42.0) < 0.2

        # 进度条点击/拖动定位
        dlg._on_seek_pressed()
        dlg.seek.setValue(12_000)  # 模拟拖动时滑块自身值已更新
        dlg._on_seek_moved(12_000)
        assert dlg.time_now.text() == "00:12"
        dlg._on_seek_released()
        assert fake.seeks and fake.seeks[-1] == 12_000
        dlg._seek_relative(5_000)
        assert fake.seeks[-1] == 17_000

        # 音量与静音
        dlg.volume.setValue(35)
        assert abs(fake.volume - 35.0) < 0.01
        dlg.btn_mute.click()
        assert fake.muted is True
        assert dlg.btn_mute.toolTip().startswith("取消静音")
        dlg.btn_mute.click()
        assert fake.muted is False

        # 曲目表双击切歌 + 上一首/下一首
        dlg.table.cellDoubleClicked.emit(1, 1)
        _pump(qapp)
        assert dlg._index == 1 and dlg.now_title.text() == "第二首"
        assert fake.loaded[-1]["path"].name == "02 two.wav"
        assert fake.paused is False
        dlg.btn_next.click()
        _pump(qapp)
        assert dlg._index == 2 and dlg.now_title.text() == "第三首"
        assert dlg.btn_next.isEnabled() is False  # 已是最后一首、循环关闭
        # 手动上一首在播放位置 >3 秒时先回到本曲开头；位置 0 时才切上一首
        dlg.btn_prev.click()
        _pump(qapp)
        assert dlg._index == 1 and dlg.now_title.text() == "第二首"

        # 深浅主题切换即时生效 + 持久化到 player.json；不重载曲目
        loads_before = len(fake.loaded)
        dlg.btn_theme.click()
        _pump(qapp)
        assert dlg._theme == "light" and dlg._dark_dialog is False
        assert dlg.prefs.player_theme == "light"
        assert load_player_prefs().player_theme == "light"
        assert "#EDF2F9" in dlg.styleSheet() and "#FFFFFF" in dlg.styleSheet()
        assert dlg.btn_theme.text() == "切换到深色主题"
        assert len(fake.loaded) == loads_before  # 换肤不重载、不中断播放
        dlg.btn_theme.click()
        _pump(qapp)
        assert dlg._theme == "dark" and dlg._dark_dialog is True
        assert load_player_prefs().player_theme == "dark"
        assert len(fake.loaded) == loads_before
    finally:
        dlg.close()
        _pump(qapp)
    assert fake.terminated


def test_music_player_remembers_volume_and_play_mode(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.core.player_prefs import EQ_PRESETS, load_player_prefs

    _add_track(vault, "mus_comfort", name="01 one.wav", title="第一首", track="1/12", duration=200.0, wav_seed=21)
    _add_track(vault, "mus_comfort", name="02 two.wav", title="第二首", track="2/12", duration=210.0, wav_seed=22)
    engine = FakeMusicEngine()
    initial = PlayerPrefs(
        music_volume=48, music_play_mode="repeat_all",
        eq_enabled=True, eq_preset="rock", eq_gains=tuple(float(v) for v in EQ_PRESETS["rock"]),
        volume=27, aspect="fill",
    )
    dlg = _make_dialog(vault, "mus_comfort", engine, prefs=initial)
    dlg.show()
    _pump(qapp)
    try:
        assert dlg.volume.value() == 48
        assert dlg._repeat == 1 and dlg.btn_repeat.isChecked() and dlg._shuffle is False
        assert abs(engine.volume - 48.0) < 0.01
        dlg.volume.setValue(33)
        _pump(qapp)
        assert abs(engine.volume - 33.0) < 0.01
        saved = load_player_prefs()
        assert saved.music_volume == 33 and saved.music_play_mode == "repeat_all"
        assert saved.volume == 27 and saved.aspect == "fill"
        assert saved.eq_enabled is True and saved.eq_preset == "rock"
        # 循环 关→列表循环→单曲循环→关；随机 开/关 都写入偏好
        dlg.btn_repeat.click()
        _pump(qapp)
        assert dlg._repeat == 2 and load_player_prefs().music_play_mode == "repeat_one"
        dlg.btn_repeat.click()
        _pump(qapp)
        assert dlg._repeat == 0 and load_player_prefs().music_play_mode == "order"
        dlg.btn_shuffle.click()
        _pump(qapp)
        assert dlg._shuffle is True and load_player_prefs().music_play_mode == "shuffle"
    finally:
        dlg.close()
        _pump(qapp)
    engine2 = FakeMusicEngine()
    dlg2 = _make_dialog(vault, "mus_comfort", engine2, prefs=load_player_prefs())
    dlg2.show()
    _pump(qapp)
    try:
        assert dlg2.volume.value() == 33 and abs(engine2.volume - 33.0) < 0.01
        assert dlg2._shuffle is True and dlg2._repeat == 0 and dlg2.btn_shuffle.isChecked()
        assert dlg2.btn_shuffle.toolTip() == "随机播放（开）"
    finally:
        dlg2.close()
        _pump(qapp)


# --------------------------------------------------------------------------- repeat / shuffle / EOF / auto-next
def test_music_player_eof_autonext_repeat_shuffle(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dataclasses import replace

    _add_track(vault, "mus_seq", name="one.wav", title="一", track="1/3", duration=100.0, wav_seed=21)
    _add_track(vault, "mus_seq", name="two.wav", title="二", track="2/3", duration=110.0, wav_seed=22)
    _add_track(vault, "mus_seq", name="three.wav", title="三", track="3/3", duration=120.0, wav_seed=23)
    fake = FakeMusicEngine(duration=100_000)
    prefs = PlayerPrefs(player_theme="dark", auto_next=True, resume_progress=False)
    dlg = _make_dialog(vault, "mus_seq", fake, auto_play=True, prefs=prefs)
    dlg.show()
    _pump(qapp)

    def tick_eof():
        fake.eof = True
        dlg._poll_tick()
        _pump(qapp, 3)

    try:
        assert dlg._playing_visual is True and dlg._index == 0
        # 自动下一首：1→2→3，然后循环关闭且到末尾时停住
        tick_eof()
        assert dlg._index == 1 and fake.loaded[-1]["path"].name == "two.wav"
        assert dlg._playing_visual is True and dlg._eof_handled is False
        tick_eof()
        assert dlg._index == 2 and fake.loaded[-1]["path"].name == "three.wav"
        tick_eof()
        assert dlg._index == 2 and dlg._playing_visual is False
        assert "播放结束" in dlg.status.text()

        # 列表循环：末尾再播完回到第一首
        dlg.btn_repeat.click()  # 0 -> 1
        assert dlg._repeat == 1
        dlg.play_track(2)
        _pump(qapp)
        assert dlg._index == 2
        tick_eof()
        assert dlg._index == 0 and dlg._playing_visual is True

        # 单曲循环：同一首重播
        dlg.btn_repeat.click()  # 1 -> 2
        assert dlg._repeat == 2
        dlg.play_track(1)
        _pump(qapp)
        assert dlg._index == 1
        tick_eof()
        assert dlg._index == 1 and dlg._playing_visual is True
        assert fake.seeks and fake.seeks[-1] == 0

        # 关闭循环（当前 2，再点一次回到 0；button 状态同步）
        dlg.btn_repeat.click()
        assert dlg._repeat == 0 and dlg.btn_repeat.isChecked() is False

        # 随机播放：队列包含全部曲目且当前曲目排第一；手动下一首按队列走
        dlg.btn_shuffle.click()
        assert dlg._shuffle is True
        assert dlg._order[0] == dlg._index and sorted(dlg._order) == [0, 1, 2]
        expected_next = dlg._order[1]
        dlg.btn_next.click()
        _pump(qapp)
        assert dlg._index == expected_next
        dlg.btn_shuffle.click()
        assert dlg._shuffle is False and dlg._order == [0, 1, 2] and dlg._order_pos == dlg._index

        # auto_next 关闭且无循环：播完停在当前曲，不自动切歌
        dlg.prefs = replace(dlg.prefs, auto_next=False)
        dlg.play_track(0)
        _pump(qapp)
        tick_eof()
        assert dlg._index == 0 and dlg._playing_visual is False
    finally:
        dlg.close()
        _pump(qapp)
    assert fake.terminated


# --------------------------------------------------------------------------- routing / backend / theme
def test_music_routing_multi_track_music_item(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.ui import builtin as builtin_mod
    from dslb.ui import frameless_dialog as fd
    from dslb.ui.main_window import MainWindow
    from dslb.ui.media_player_dialog import MediaPlayerDialog
    from dslb.ui.music_player_dialog import MusicPlayerDialog

    _add_track(vault, "mus_route_multi", name="01 a.wav", title="一", track="1/2", duration=0.2, wav_seed=31)
    _add_track(vault, "mus_route_multi", name="02 b.wav", title="二", track="2/2", duration=0.2, wav_seed=32)
    assets = vault.catalog.list_assets("mus_route_multi")
    fake_self = SimpleNamespace(vault=vault)
    # 音乐专辑/歌单多曲目：直接整张进音乐播放器，不必先弹子文件选择窗
    assert MainWindow._item_builtin_mode(fake_self, "mus_route_multi", assets) == "music"

    parent = QWidget()
    parent.setWindowTitle("主窗口模拟")
    parent.resize(420, 280)
    parent.show()
    _pump(qapp)
    try:
        # offscreen 下自动走 QtMultimedia 回退；open_builtin 必须非阻塞且选择 MusicPlayerDialog
        assert builtin_mod.open_builtin(vault.catalog, vault.root, "mus_route_multi", parent=parent) is True
        _pump(qapp)
        players = [d for d in fd._OPEN_MODELESS_DIALOGS if isinstance(d, MusicPlayerDialog)]
        assert len(players) == 1
        player = players[0]
        assert player.isVisible() and parent.isEnabled() and not player.isModal()
        assert not isinstance(player, MediaPlayerDialog)
        assert player.table.rowCount() == 2 and player._backend == "qt"
        assert player.player is not None and player.audio_output is not None
        # 子窗口关闭不影响父窗口
        player.close()
        _pump(qapp)
        assert all(d is not player for d in fd._OPEN_MODELESS_DIALOGS)
        assert parent.isEnabled()
    finally:
        parent.close()
        _pump(qapp)


def test_mpv_engine_audio_only_and_video_options(monkeypatch):
    from dslb.core import mpv_engine as engine_mod

    captured: dict = {}

    class FakeMPV:
        def __init__(self, **kwargs):
            captured.clear()
            captured.update(kwargs)
            self.volume = 0.0
            self.mute = False
            self.speed = 1.0

        def _set_property(self, *_a, **_k):
            return None

    monkeypatch.setattr(engine_mod, "_load_mpv_module", lambda: SimpleNamespace(MPV=FakeMPV))
    monkeypatch.setattr(engine_mod.MpvEngine, "apply_hdr_mode", lambda self, flag: None)

    eng = engine_mod.MpvEngine(audio_only=True, volume=55, muted=True)
    assert captured["vo"] == "null" and captured["vid"] == "no"
    assert captured["keep_open"] == "yes"
    assert "wid" not in captured and "gpu_api" not in captured and "hwdec" not in captured
    assert captured["log_handler"] is not None
    assert eng._audio_only is True
    assert eng._mpv.volume == 55.0 and eng._mpv.mute is True

    vid = engine_mod.MpvEngine(654321, audio_only=False)
    assert vid._audio_only is False
    assert captured["wid"] == "654321" and captured["vo"] == "gpu-next"
    assert captured["gpu_api"] == "d3d11" and captured["hwdec"] == "auto-safe"
    assert "vid" not in captured and captured["keep_open"] == "no"


def test_music_theme_qss_complete_both_modes(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.ui.player_theme import PLAYER_DARK, PLAYER_LIGHT, build_music_qss

    assert set(PLAYER_DARK) == set(PLAYER_LIGHT)
    for key in (
        "music_table_bg", "music_table_alt", "music_header_bg", "music_row_hover",
        "music_row_sel", "music_row_sel_fg", "music_grid", "music_current",
        "music_sidebar_title", "music_hint",
    ):
        assert key in PLAYER_DARK and key in PLAYER_LIGHT
    for mode, tokens in (("dark", PLAYER_DARK), ("light", PLAYER_LIGHT)):
        qss = build_music_qss(mode)
        assert "$" not in qss
        assert f"QDialog#musicPlayerDialog {{ background-color: {tokens['dialog_bg']}; }}" in qss
        assert f"background-color: {tokens['music_table_bg']};" in qss
        assert "musicTrackTable" in qss and "musicSidebar" in qss and "musicHero" in qss
    # 非法 mode 回退深色
    assert build_music_qss("neon") == build_music_qss("dark")

    _add_track(vault, "mus_theme", name="a.wav", title="夜航", duration=0.2, wav_seed=41)
    fake = FakeMusicEngine()
    dlg = _make_dialog(vault, "mus_theme", fake, prefs=PlayerPrefs(player_theme="light", resume_progress=False))
    dlg.show()
    _pump(qapp)
    try:
        assert dlg._theme == "light" and dlg._dark_dialog is False
        assert "#EDF2F9" in dlg.styleSheet() and "#FFFFFF" in dlg.styleSheet()
        # OSD 不适用于纯音乐播放器，但播放器主题 token 与视频播放器共享同一份偏好
        assert "player_theme" in PlayerPrefs.__dataclass_fields__
    finally:
        dlg.close()
        _pump(qapp)
    assert fake.terminated
