"""0.25 嵌入式音乐播放器：主窗口底部常驻栏 + 上拉覆盖式完整音乐中心 + 真实均衡器指令。"""
from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QItemSelectionModel, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from dslb.config import AppConfig
from dslb.core.player_prefs import (
    DEFAULT_EQ_GAINS,
    EQ_PRESETS,
    PlayerPrefs,
    load_player_prefs,
    normalize_player_prefs,
    save_player_prefs,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _pump(qapp, n: int = 2):
    for _ in range(n):
        qapp.processEvents()


def _ensure_item(vault, item_id: str, title: str = "夜航电台 · 城市精选"):
    if vault.catalog.get_item(item_id) is None:
        vault.catalog.create_item("music", title, item_id=item_id)


def _add_track(
    vault, item_id="mus_dock", *, name="01 night.flac", title="夜航", artist="林深",
    album="夜航电台", track="1/10", duration=232.0, fmt="flac",
):
    _ensure_item(vault, item_id, album)
    # 音频内容无需真实可解码：嵌入式测试全部注入 FakeEngine；文件唯一避免 sha256 冲突
    data = f"DSLB-DOCK-{item_id}-{name}-{duration}".encode("utf-8") * 4
    rel = f"library/music/{item_id}/{name}"
    p = vault.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    meta = {"title": title, "artist": artist, "album": album, "track": track, "duration": duration, "date": "2026"}
    vault.catalog.add_asset(
        item_id, role="main", kind="audio", rel_path=rel, original_name=name,
        format=fmt, size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta=meta,
    )
    return int(vault.catalog.list_assets(item_id)[-1]["id"])


class FakeEngine:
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
        self.eq_calls: list = []
        self.af = ""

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

    def set_volume(self, v):
        self.volume = float(v)

    def set_muted(self, m):
        self.muted = bool(m)

    def set_equalizer(self, gains):
        self.eq_calls.append(None if gains is None else [float(g) for g in gains])

    def terminate(self):
        self.terminated = True


def _window(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.ui.main_window import MainWindow

    win = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    fake = FakeEngine()
    win.music_controller._engine_factory = lambda: fake
    win.show()
    _pump(qapp)
    return win, fake


def _seed_album(vault, item_id="mus_dock", album="夜航电台"):
    ids = []
    specs = [
        ("01 night.flac", "夜航", "林深", "1/10", 232.0, "flac"),
        ("02 neon.flac", "海风与霓虹", "林深", "2/10", 252.0, "flac"),
        ("03 store.mp3", "凌晨三点的便利店", "阿澈", "3/10", 221.0, "mp3"),
    ]
    for name, title, artist, track, dur, fmt in specs:
        ids.append(_add_track(vault, item_id, name=name, title=title, artist=artist, album=album, track=track, duration=dur, fmt=fmt))
    return ids


# --------------------------------------------------------------------------- layout / theme / gesture
def test_music_bar_overlay_layout_theme_and_gesture(qapp, vault, tmp_path, monkeypatch):
    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    try:
        central = win.centralWidget()
        bar = win.music_bar
        ov = win.music_overlay
        ctrl = win.music_controller
        # 未播放时底栏常驻，引擎惰性创建（不提前占音频设备）
        assert bar.isVisible() and not ov.isVisible() and not win._music_expanded
        assert ctrl._engine is None and ctrl._qt_player is None
        assert bar.parent() is central and bar.height() == 56
        assert bar.geometry().top() >= win._body_row.geometry().bottom()
        assert bar.geometry().bottom() == central.height() - 1
        assert bar.lbl_title.full_text() == "未在播放" and not bar.btn_play.isEnabled()
        assert bar.btn_library.isEnabled() and not hasattr(bar, "btn_expand")

        # 打开音乐条目：进入底栏，不弹独立窗口、不自动覆盖主界面
        assert win.play_music_item("mus_dock", ids[1]) is True
        _pump(qapp)
        assert ctrl.current_index == 1 and ctrl.is_playing
        assert fake.loaded and fake.loaded[0]["path"].name == "02 neon.flac"
        assert bar.lbl_title.full_text() == "海风与霓虹"
        assert bar.lbl_artist.full_text() == "林深  ·  夜航电台"
        assert bar.lbl_total.text() == "04:12"
        assert bar.seek.maximum() == 252000 and bar.btn_play.isEnabled()
        assert not win._music_expanded and not ov.isVisible()
        assert win._body_row.isVisible()

        # 位置同步：底栏与展开面板一致
        fake.dur = 252000
        fake.pos = 84000
        ctrl._poll_tick()
        _pump(qapp)
        assert bar.lbl_now.text() == "01:24" and bar.seek.value() == 84000
        assert ov.lbl_now.text() == "01:24" and ov.seek.value() == 84000

        # 展开：覆盖标题栏以下、底栏以上的全部主界面内容；状态栏保持可见，底栏位置/尺寸不变
        bar_geom_before = bar.geometry()
        win.expand_music_overlay()
        _pump(qapp)
        top = win.app_header.geometry().bottom() + 1
        bottom = bar.geometry().top() - 1
        assert win._music_expanded and ov.isVisible() and win.statusBar().isVisible()
        assert bar.geometry() == bar_geom_before
        assert ov.geometry() == QRect(0, top, central.width(), bottom - top + 1)
        assert ov.geometry().bottom() == bar.geometry().top() - 1
        assert bar.isVisible()
        assert ov._page == ov.PAGE_NOW and ov.lbl_title.full_text() == "海风与霓虹"
        assert ov.lbl_artist.full_text() == "林深"
        assert "夜航电台" in ov.lbl_album.full_text()
        assert ov.chip_format.text() == "FLAC" and ov.chip_duration.text() == "04:12"
        assert ov.chip_size.text() not in ("", "—")
        assert ov.chip_track.text() == "曲目 2 / 3"
        assert "02 neon.flac" in ov.lbl_path.full_text()
        assert ov.queue_table.rowCount() == 3
        assert ov.queue_table.item(1, 1).text().startswith("▶")
        assert ov.cover_label.pixmap() is not None and not ov.cover_label.pixmap().isNull()
        assert ov.lbl_status.text() == "" or isinstance(ov.lbl_status.text(), str)

        # 展开后主界面按钮点击应落在 overlay 上，而不是下面的原主界面
        assert ov.geometry().contains(win._body_row.geometry().topLeft())
        assert win._body_row.geometry().intersected(ov.geometry()) == win._body_row.geometry()

        # 跟随主程序明暗主题：底栏和 overlay 都切到深色「黑曜石黑紫」token
        win.config.theme = "dark"
        win._refresh_theme_assets()
        _pump(qapp)
        assert bar._theme == "dark" and ov._theme == "dark"
        assert "#A78BFA" in ov.styleSheet() and "#A78BFA" in bar.styleSheet()
        assert "#050506" in ov.styleSheet() or "#0B0B0D" in ov.styleSheet()
        win.config.theme = "light"
        win._refresh_theme_assets()
        _pump(qapp)
        assert bar._theme == "light" and ov._theme == "light"
        assert "#0071E3" in ov.styleSheet() and "#0071E3" in bar.styleSheet()

        # 收起：恢复主界面与状态栏，播放不中断
        win.collapse_music_overlay()
        _pump(qapp)
        assert not win._music_expanded and not ov.isVisible()
        assert not win.statusBar().isHidden() and bar.isVisible()
        assert bar.geometry() == bar_geom_before
        assert ctrl.current_index == 1 and ctrl.is_playing and not fake.paused

        # 从底栏向上拖动 >28px 展开（QMouseEvent 真实事件路径）
        def send_mouse(kind, local_y, global_y, button, buttons):
            ev = QMouseEvent(
                kind, QPointF(8.0, float(local_y)),
                QPointF(bar.mapToGlobal(QPoint(8, int(local_y))).x(), float(global_y)),
                button, buttons, Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(bar, ev)

        send_mouse(QEvent.Type.MouseButtonPress, 40, 700.0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        send_mouse(QEvent.Type.MouseMove, 10, 650.0, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        send_mouse(QEvent.Type.MouseButtonRelease, 10, 650.0, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        _pump(qapp)
        assert win._music_expanded and ov.isVisible()
        # 0.54.2：右上角「收起」按钮移除（仅保留隐藏兼容对象）；唯一收起入口在底栏音乐库按钮
        assert not ov.btn_collapse.isVisible()
        bar.btn_library.click()
        _pump(qapp)
        assert not win._music_expanded and not ov.isVisible()
        # 音乐库按钮：展开并直接进入音乐库页；再次点击收回到更底栏
        bar.btn_library.click()
        _pump(qapp)
        assert win._music_expanded and ov._page == ov.PAGE_LIBRARY
        assert ov.library_table.rowCount() == 3
        assert "收起" in bar.btn_library.toolTip()
        bar.btn_library.click()
        _pump(qapp)
        assert not win._music_expanded and not ov.isVisible()
        assert "打开音乐库" in bar.btn_library.toolTip()
        assert bar.geometry().top() >= win._body_row.geometry().bottom()
        # 向上拖动展开默认进入当前播放页；音乐库按钮是唯一入口，展开时点击即收起，再点重新展开并进入音乐库
        win.expand_music_overlay()
        _pump(qapp)
        assert win._music_expanded and ov._page == ov.PAGE_NOW
        bar.btn_library.click()
        _pump(qapp)
        assert not win._music_expanded and not ov.isVisible()
        bar.btn_library.click()
        _pump(qapp)
        assert win._music_expanded and ov._page == ov.PAGE_LIBRARY
    finally:
        win.close()
        _pump(qapp)
    assert win.music_controller._closed and fake.terminated


def test_music_bar_local_and_online_cover_art(qapp, vault, tmp_path, monkeypatch):
    import io
    import time

    from PIL import Image
    from PySide6.QtCore import QRunnable

    from dslb.ui import music_dock as md

    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    try:
        bar = win.music_bar
        # 本地曲目：库缩略图直接显示在底栏封面胶囊中
        thumb = vault.root / ".vault" / "thumbs" / "mus_dock.jpg"
        thumb.parent.mkdir(parents=True, exist_ok=True)
        img = QImage(80, 80, QImage.Format.Format_RGB32)
        img.fill(QColor(220, 30, 30))
        assert img.save(str(thumb), "JPG")
        assert win.play_music_item("mus_dock", ids[1]) is True
        _pump(qapp)
        pix = bar.art.pixmap()
        assert pix is not None and not pix.isNull()
        center = pix.toImage().pixelColor(20, 20)
        assert center.red() > 170 and center.green() < 100 and center.blue() < 100
        assert bar.art.width() == 40 and bar.art.text() == ""

        # 在线曲目：异步抓取 -> 本地缓存 -> 胶囊/封面使用同一圆角渲染
        url = "https://example.invalid/online-cover.png"
        cache_path = md._CoverCache.cache_path(url)
        if cache_path.exists():
            cache_path.unlink()
        buf = io.BytesIO()
        Image.new("RGB", (80, 80), (30, 200, 60)).save(buf, format="PNG")
        png_bytes = buf.getvalue()

        class FakeJob(QRunnable):
            def __init__(self, url, signals, timeout=8.0):
                super().__init__()
                self.url = url
                self.signals = signals

            def run(self):
                self.signals.loaded.emit(self.url, png_bytes)

        monkeypatch.setattr(md, "_CoverJob", FakeJob)
        cache = md._CoverCache()
        ready: list[str] = []
        cache.ready.connect(lambda u: ready.append(u))
        assert cache.request(url) is True
        deadline = time.time() + 3
        while not ready and time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert ready == [url] and cache_path.exists()
        online_track = md._remote_playlist_track({
            "platform": "netease", "id": "online-1", "title": "在线封面",
            "artist": "歌手", "album": "专辑", "cover_url": url,
        })
        assert md._track_cover_url(online_track) == url
        opix = md._cover_pixmap(online_track, vault.root, md.tokens("light"), 40)
        assert not opix.isNull()
        ocenter = opix.toImage().pixelColor(20, 20)
        assert ocenter.green() > 150 and ocenter.red() < 100
        # 底栏实际刷新路径也使用同一在线封面（直接切到在线曲目，不走在线解析/播放）
        ctrl = win.music_controller
        ctrl._tracks = [online_track]
        ctrl._index = 0
        bar._refresh_track()
        _pump(qapp)
        bimg = bar.art.pixmap().toImage()
        assert not bimg.isNull()
        bcenter = bimg.pixelColor(20, 20)
        assert bcenter.green() > 150 and bcenter.red() < 100 and bcenter.blue() < 130
    finally:
        win.close()
        _pump(qapp)


# --------------------------------------------------------------------------- transport controls
def test_music_bar_and_overlay_controls_and_seek(qapp, vault, tmp_path, monkeypatch):
    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ctrl = win.music_controller
    bar = win.music_bar
    try:
        win.play_music_item("mus_dock", ids[0])
        _pump(qapp)
        win.expand_music_overlay()
        _pump(qapp)
        ov = win.music_overlay
        assert ctrl.is_playing and not fake.paused
        # 底栏暂停/继续
        bar.btn_play.click()
        _pump(qapp)
        assert ctrl.is_playing is False and fake.paused is True
        assert ov.btn_play.isEnabled() and ov.lbl_now.text() == "00:00"
        # 展开面板继续
        ov.btn_play.click()
        _pump(qapp)
        assert ctrl.is_playing and not fake.paused

        # 底栏 seek（点击/拖动值）
        fake.dur = 232000
        ctrl._poll_tick()
        _pump(qapp)
        bar._on_seek_pressed()
        bar.seek.setValue(61000)
        bar._on_seek_moved(61000)
        assert bar.lbl_now.text() == "01:01"
        bar._on_seek_released()
        assert fake.seeks[-1] == 61000 and ctrl.position_ms == 61000
        # 展开面板 seek 同步到引擎
        ov._on_seek_pressed()
        ov.seek.setValue(42000)
        ov._on_seek_moved(42000)
        ov._on_seek_released()
        assert fake.seeks[-1] == 42000
        ctrl._poll_tick()
        _pump(qapp)

        # 音量与静音：两个视图互相同步并下发到引擎
        bar.volume.setValue(35)
        _pump(qapp)
        assert ctrl.volume == 35 and fake.volume == 35.0 and ov.volume.value() == 35
        ov.volume.setValue(62)
        _pump(qapp)
        assert ctrl.volume == 62 and fake.volume == 62.0 and bar.volume.value() == 62
        bar.btn_mute.click()
        _pump(qapp)
        assert ctrl.muted is True and fake.muted is True and ov.btn_mute.isChecked()
        ov.btn_mute.click()
        _pump(qapp)
        assert ctrl.muted is False and fake.muted is False and not bar.btn_mute.isChecked()

        # 切歌：下一首/上一首；首尾边界与循环
        fake.pos = 0
        ctrl._poll_tick()
        bar.btn_next.click()
        _pump(qapp)
        assert ctrl.current_index == 1 and bar.lbl_title.full_text() == "海风与霓虹"
        bar.btn_prev.click()
        _pump(qapp)
        assert ctrl.current_index == 0 and ov.lbl_title.full_text() == "夜航"
        # 开到最后一首：下一首禁用（循环关闭）
        bar.btn_next.click()
        bar.btn_next.click()
        _pump(qapp)
        assert ctrl.current_index == 2 and not bar.btn_next.isEnabled() and not ov.btn_next.isEnabled()
        # 随机/循环/单曲循环/顺序统一为一个模式按钮；底栏与展开面板共用同一控制器
        from dslb.ui.music_dock import (
            PLAY_MODE_ORDER, PLAY_MODE_REPEAT_ALL, PLAY_MODE_REPEAT_ONE, PLAY_MODE_SHUFFLE,
        )

        assert ctrl.play_mode == PLAY_MODE_ORDER
        assert not hasattr(bar, "btn_shuffle") and not hasattr(bar, "btn_repeat")
        assert not hasattr(ov, "btn_shuffle") and not hasattr(ov, "btn_repeat")
        assert "顺序播放" in bar.btn_mode.toolTip() and "顺序播放" in ov.btn_mode.toolTip()
        assert not bar.btn_next.isEnabled() and not ov.btn_next.isEnabled()
        # 点展开面板的模式按钮：顺序 → 列表循环；列表循环末尾允许回到第一首
        ov.btn_mode.click()
        _pump(qapp)
        assert ctrl.play_mode == PLAY_MODE_REPEAT_ALL
        assert "列表循环" in bar.btn_mode.toolTip() and "列表循环" in ov.btn_mode.toolTip()
        assert bar.btn_next.isEnabled() and ov.btn_next.isEnabled()
        bar.btn_next.click()
        _pump(qapp)
        assert ctrl.current_index == 0
        # 点底栏模式按钮：列表循环 → 单曲循环
        bar.btn_mode.click()
        _pump(qapp)
        assert ctrl.play_mode == PLAY_MODE_REPEAT_ONE
        assert "单曲循环" in bar.btn_mode.toolTip() and "单曲循环" in ov.btn_mode.toolTip()
        # 单曲循环下仍可手动下一首；到末尾不再列表回绕
        bar.btn_next.click()
        _pump(qapp)
        assert ctrl.current_index == 1
        # 再点展开面板：单曲循环 → 随机播放
        ov.btn_mode.click()
        _pump(qapp)
        assert ctrl.play_mode == PLAY_MODE_SHUFFLE
        assert "随机播放" in bar.btn_mode.toolTip() and "随机播放" in ov.btn_mode.toolTip()
        assert sorted(ctrl._order) == [0, 1, 2] and ctrl._order[0] == ctrl.current_index
        assert bar.btn_next.isEnabled() and bar.btn_next.isEnabled()
        # 再点底栏：随机播放 → 顺序播放，队列恢复自然顺序
        bar.btn_mode.click()
        _pump(qapp)
        assert ctrl.play_mode == PLAY_MODE_ORDER
        assert ctrl._order == [0, 1, 2] and ctrl._order_pos == ctrl.current_index
        assert "顺序播放" in bar.btn_mode.toolTip() and "顺序播放" in ov.btn_mode.toolTip()
        # 队列表双击直接切歌
        ov.queue_table.cellDoubleClicked.emit(1, 1)
        _pump(qapp)
        assert ctrl.current_index == 1 and ctrl.is_playing
    finally:
        win.close()
        _pump(qapp)
    assert fake.terminated


# --------------------------------------------------------------------------- library
def test_music_library_search_play_and_refresh(qapp, vault, tmp_path, monkeypatch):
    ids_a = _seed_album(vault, "mus_album_a", "夜航电台")
    _add_track(vault, "mus_album_b", name="01 rain.flac", title="雨声留白", artist="阿澈", album="白噪音", track="1/2", duration=178.0)
    _add_track(vault, "mus_album_b", name="02 dawn.flac", title="天亮之前", artist="林深 / 小满", album="白噪音", track="2/2", duration=276.0)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ctrl = win.music_controller
    try:
        win.music_bar.btn_library.click()
        _pump(qapp)
        ov = win.music_overlay
        assert win._music_expanded and ov._page == ov.PAGE_LIBRARY
        assert len(ov._library_tracks) == 5
        assert ov.library_table.rowCount() == 5
        assert "5 首" in ov.lbl_library_count.text()
        assert "5 首" in ov.lbl_library_stats.text() and "2 张专辑" in ov.lbl_library_stats.text()
        assert ov.library_stack.currentWidget() is ov.library_table

        # 搜索过滤：队列按筛选结果排列
        ov.library_search.setText("霓虹")
        _pump(qapp)
        assert len(ov._filtered_tracks) == 1 and ov.library_table.rowCount() == 1
        assert "显示 1 / 5 首" in ov.lbl_library_count.text()
        ov.library_table.cellDoubleClicked.emit(0, 0)
        _pump(qapp)
        assert ctrl.current_track.title == "海风与霓虹" and ctrl.is_playing
        assert len(ctrl.tracks) == 1
        assert win.music_bar.lbl_title.full_text() == "海风与霓虹"

        # 清空搜索恢复全部歌曲；双击另一张专辑的歌进入整库队列
        ov.library_search.setText("")
        _pump(qapp)
        assert ov.library_table.rowCount() == 5
        row_rain = next(i for i, t in enumerate(ov._filtered_tracks) if t.title == "雨声留白")
        ov.library_table.cellDoubleClicked.emit(row_rain, 0)
        _pump(qapp)
        assert ctrl.current_track.title == "雨声留白" and len(ctrl.tracks) == 5
        assert ctrl.current_index == row_rain

        # 无匹配空态
        ov.library_search.setText("不存在的关键词")
        _pump(qapp)
        assert ov.library_table.rowCount() == 0
        assert ov.library_stack.currentWidget() is ov.library_empty

        # 新增一首歌后刷新按钮重新扫描资料库
        ov.library_search.setText("")
        _add_track(vault, "mus_album_b", name="03 extra.mp3", title="慢车", artist="林深", album="白噪音", track="3/3", duration=204.0, fmt="mp3")
        ov.btn_refresh_library.click()
        _pump(qapp)
        assert len(ov._library_tracks) == 6 and ov.library_table.rowCount() == 6
        # 主窗口 refresh() 会标记音乐库缓存失效，下次进音乐库页重新扫描
        ov.invalidate_library()
        assert ov._library_loaded is False
        ov.show_page("now")
        ov.show_page("library")
        _pump(qapp)
        assert ov._library_loaded is True and len(ov._library_tracks) == 6
        # 侧栏导航：回正在播放页
        ov._nav_buttons[0].click()
        _pump(qapp)
        assert ov._page == ov.PAGE_NOW
    finally:
        win.close()
        _pump(qapp)
    assert fake.terminated


def test_music_library_empty_state(qapp, vault, tmp_path, monkeypatch):
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    try:
        win.music_bar.btn_library.click()
        _pump(qapp)
        ov = win.music_overlay
        assert win._music_expanded and ov._page == ov.PAGE_LIBRARY
        assert len(ov._library_tracks) == 0
        assert ov.library_stack.currentWidget() is ov.library_empty
        assert "还没有歌曲" in ov.library_empty.text()
        assert "暂无歌曲" in ov.lbl_library_stats.text()
        assert not win.music_bar.btn_play.isEnabled()
        # 空库时均衡器页仍可打开（滑杆/开关按后端能力判断）
        ov.show_page("eq")
        _pump(qapp)
        assert ov._page == ov.PAGE_EQ
    finally:
        win.close()
        _pump(qapp)


# --------------------------------------------------------------------------- equalizer
def test_music_equalizer_ui_commands_and_persistence(qapp, vault, tmp_path, monkeypatch):
    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ctrl = win.music_controller
    try:
        win.play_music_item("mus_dock", ids[0])
        _pump(qapp)
        win.expand_music_overlay()
        _pump(qapp)
        ov = win.music_overlay
        ov.show_page("eq")
        _pump(qapp)
        assert ov._page == ov.PAGE_EQ
        assert ctrl.eq_supported is True
        assert ov.btn_eq_toggle.isEnabled() and ov.eq_preset.isEnabled()
        assert ov.lbl_eq_warning.isHidden()
        assert ctrl.prefs.eq_enabled is False and ctrl.prefs.eq_gains == DEFAULT_EQ_GAINS
        assert ov.btn_eq_toggle.text() == "均衡器：关闭"
        assert [sl.value() for sl in ov.eq_sliders] == [0] * 10
        assert ov.eq_preset.count() == len(EQ_PRESETS) + 1

        # 开启（默认平直）→ 不产生 needs 滤镜；开启状态持久化
        ov.btn_eq_toggle.click()
        _pump(qapp)
        assert ctrl.prefs.eq_enabled is True
        assert ov.btn_eq_toggle.text() == "均衡器：开启" and ov.btn_eq_toggle.isChecked()
        assert fake.eq_calls[-1] is None
        assert load_player_prefs().eq_enabled is True
        assert "已启用" in ov.lbl_eq_badge.text()

        # 手动拖动两个频段：自定义 preset + 实时下发真实 mpv filter 参数（传给 FakeEngine 列表）
        ov.eq_sliders[0].setValue(6)
        ov.eq_sliders[4].setValue(-2)
        _pump(qapp)
        expected = [6.0, 0.0, 0.0, 0.0, -2.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        assert list(ctrl.prefs.eq_gains) == expected
        assert ctrl.prefs.eq_preset == "custom"
        assert fake.eq_calls[-1] == expected
        assert [lbl.text() for lbl in ov.eq_value_labels[:5]] == ["+6.0", "0.0", "0.0", "0.0", "-2.0"]
        assert ov.eq_preset.currentData() == "custom"
        # 松手持久化到 player.json
        ov._on_eq_slider_released()
        _pump(qapp)
        saved = load_player_prefs()
        assert saved.eq_enabled is True and saved.eq_preset == "custom"
        assert list(saved.eq_gains) == expected

        # 预设选择：摇滚 → 立即更新滑杆/增益/滤镜链/持久化
        ov.eq_preset.setCurrentIndex(ov.eq_preset.findData("rock"))
        _pump(qapp)
        assert ctrl.prefs.eq_preset == "rock"
        assert tuple(ctrl.prefs.eq_gains) == tuple(EQ_PRESETS["rock"])
        assert [sl.value() for sl in ov.eq_sliders] == [int(v) for v in EQ_PRESETS["rock"]]
        assert fake.eq_calls[-1] == [float(v) for v in EQ_PRESETS["rock"]]
        saved = load_player_prefs()
        assert saved.eq_preset == "rock" and tuple(saved.eq_gains) == tuple(EQ_PRESETS["rock"])

        # 关闭时清空滤镜；关闭状态下选预设不发送滤镜，再开启后才发送
        ov.btn_eq_toggle.click()
        _pump(qapp)
        assert ctrl.prefs.eq_enabled is False and fake.eq_calls[-1] is None
        assert ov.btn_eq_toggle.text() == "均衡器：关闭"
        assert load_player_prefs().eq_enabled is False
        ov.eq_preset.setCurrentIndex(ov.eq_preset.findData("jazz"))
        _pump(qapp)
        assert ctrl.prefs.eq_preset == "jazz" and fake.eq_calls[-1] is None
        ov.btn_eq_toggle.click()
        _pump(qapp)
        assert ctrl.prefs.eq_enabled is True and fake.eq_calls[-1] == [float(v) for v in EQ_PRESETS["jazz"]]
        # 重置平直
        ov.btn_eq_reset.click()
        _pump(qapp)
        assert ctrl.prefs.eq_preset == "flat" and tuple(ctrl.prefs.eq_gains) == DEFAULT_EQ_GAINS
        assert fake.eq_calls[-1] is None
        assert load_player_prefs().eq_preset == "flat"
        # 真实播放没有被均衡器操作中断
        assert ctrl.is_playing and not fake.paused
    finally:
        win.close()
        _pump(qapp)
    assert fake.terminated


def test_mpv_set_equalizer_and_prefs_roundtrip(monkeypatch, tmp_path):
    from dslb.core import mpv_engine as engine_mod

    captured: dict = {}

    class FakeMPV:
        def __init__(self, **kwargs):
            captured.clear()
            captured.update(kwargs)
            self.volume = 0.0
            self.mute = False
            self.speed = 1.0
            self.af = ""

    monkeypatch.setattr(engine_mod, "_load_mpv_module", lambda: SimpleNamespace(MPV=FakeMPV))
    monkeypatch.setattr(engine_mod.MpvEngine, "apply_hdr_mode", lambda self, flag: None)
    eng = engine_mod.MpvEngine(audio_only=True)
    eng.set_equalizer([4.0, 3.0, 2.0, 0.0, -1.0, 1.0, 3.0, 4.0, 4.0, 3.0])
    chain = eng._mpv.af
    assert chain.count("equalizer=") == 9  # 0.0 dB 的 250Hz 段省略
    assert "equalizer=f=31:t=q:w=1.0:g=4.0" in chain
    assert "equalizer=f=500:t=q:w=1.0:g=-1.0" in chain
    assert "equalizer=f=16000:t=q:w=1.0:g=3.0" in chain
    assert "; equalizer=f=250:" not in ("; " + chain)
    eng.set_equalizer(None)
    assert eng._mpv.af == ""
    eng.set_equalizer([99.0] * 10)
    assert "g=12.0" in eng._mpv.af and "g=99.0" not in eng._mpv.af
    eng.set_equalizer(None)
    assert eng._mpv.af == ""

    prefs = PlayerPrefs(eq_enabled=True, eq_preset="rock", eq_gains=tuple(float(v) for v in EQ_PRESETS["rock"]))
    p = tmp_path / "player.json"
    save_player_prefs(prefs, p)
    loaded = load_player_prefs(p)
    assert loaded.eq_enabled is True and loaded.eq_preset == "rock"
    assert tuple(loaded.eq_gains) == tuple(float(v) for v in EQ_PRESETS["rock"])
    # 非法数据归一化：非 bool 开关回退、预设非法回退、长度/类型错回退默认、越界裁剪
    base = PlayerPrefs(eq_enabled=True, eq_preset="vocal", eq_gains=tuple(float(v) for v in EQ_PRESETS["vocal"]))
    bad = normalize_player_prefs({"eq_enabled": "yes", "eq_preset": "bogus", "eq_gains": [1, 2, 3]}, base)
    assert bad.eq_enabled is True and bad.eq_preset == "vocal" and bad.eq_gains == base.eq_gains
    clamped = normalize_player_prefs({"eq_enabled": False, "eq_preset": "custom", "eq_gains": [20, -99, 2.34, "x", 0, 0, 0, 0, 0, 0]})
    assert clamped.eq_enabled is False and clamped.eq_preset == "custom"
    assert clamped.eq_gains[0] == 12.0 and clamped.eq_gains[1] == -12.0 and clamped.eq_gains[2] == 2.3
    assert clamped.eq_gains[3] == 0.0


# --------------------------------------------------------------------------- controller EOF / resume
def test_embedded_controller_eof_repeat_shuffle_resume_and_progress(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.ui.music_dock import MusicPlaybackController
    from dslb.ui.music_player_dialog import build_music_tracks

    ids = _seed_album(vault)
    vault.catalog.save_progress("mus_dock", ids[1], position=42.0, total=252.0, finished=False)
    fake = FakeEngine(duration=200000)
    prefs = PlayerPrefs(auto_next=True, resume_progress=True, eq_enabled=False)
    ctrl = MusicPlaybackController(vault.catalog, vault.root, prefs=prefs, engine_factory=lambda: fake)
    tracks = build_music_tracks(vault.catalog.list_assets("mus_dock"), vault.root, vault.catalog.get_item("mus_dock"))
    assert len(tracks) == 3
    try:
        assert ctrl.load_queue(tracks, 1, autoplay=False) is True
        _pump(qapp)
        assert fake.loaded[-1]["path"].name == "02 neon.flac"
        # 0.27：旧的逐曲进度（目录中记的 42s）不再用于自动续播；手动点歌/歌单一律从头开始。
        assert abs(fake.loaded[-1]["start_sec"] - 0.0) < 0.01
        assert ctrl.position_ms == 0
        assert ctrl.current_index == 1 and not ctrl.is_playing
        ctrl.play()
        _pump(qapp)
        assert ctrl.is_playing and not fake.paused
        from dslb.ui.music_dock import (
            PLAY_MODE_ORDER, PLAY_MODE_REPEAT_ALL, PLAY_MODE_REPEAT_ONE, PLAY_MODE_SHUFFLE,
        )

        # 初始顺序：自动下一首；最后一首播完 → 停止
        assert ctrl.play_mode == PLAY_MODE_ORDER
        fake.eof = True
        ctrl._poll_tick()
        _pump(qapp, 3)
        assert ctrl.current_index == 2 and ctrl.is_playing
        assert fake.loaded[-1]["path"].name == "03 store.mp3"
        fake.eof = True
        ctrl._poll_tick()
        _pump(qapp, 3)
        assert ctrl.current_index == 2 and not ctrl.is_playing
        # 单曲循环：同一首重播（seek 0）
        ctrl.set_play_mode(PLAY_MODE_REPEAT_ONE)
        ctrl.play_track(1)
        ctrl.play()
        _pump(qapp)
        fake.eof = True
        ctrl._poll_tick()
        _pump(qapp, 3)
        assert ctrl.current_index == 1 and ctrl.is_playing and fake.seeks[-1] == 0
        # 列表循环：末尾回到第一首
        ctrl.set_play_mode(PLAY_MODE_REPEAT_ALL)
        ctrl.play_track(2)
        ctrl.play()
        _pump(qapp)
        fake.eof = True
        ctrl._poll_tick()
        _pump(qapp, 3)
        assert ctrl.current_index == 0 and ctrl.is_playing
        # 随机播放：全部曲目且当前曲第一；next 按队列；到末尾自动回绕（保持播放）
        ctrl.set_play_mode(PLAY_MODE_SHUFFLE)
        assert ctrl.play_mode == PLAY_MODE_SHUFFLE
        assert ctrl._order[0] == ctrl.current_index and sorted(ctrl._order) == [0, 1, 2]
        expected = ctrl._order[1]
        ctrl.next_track()
        _pump(qapp)
        assert ctrl.current_index == expected
        assert ctrl.is_playing
        last_order = list(ctrl._order)
        # 随机轮到当前队列末尾时，播完自动回绕到该轮随机队列开头并继续播放
        ctrl.play_track(last_order[-1])
        _pump(qapp)
        fresh_order = list(ctrl._order)
        ctrl.next_track()
        _pump(qapp)
        ctrl.next_track()
        _pump(qapp)
        assert ctrl._order_pos == len(fresh_order) - 1 and ctrl.current_index == fresh_order[-1]
        fake.eof = True
        ctrl._poll_tick()
        _pump(qapp, 3)
        assert ctrl.current_index == fresh_order[0] and ctrl.is_playing
        # 切回顺序：恢复自然顺序；auto_next=False → 播完停住
        ctrl.set_play_mode(PLAY_MODE_ORDER)
        assert ctrl._order == [0, 1, 2] and ctrl._order_pos == ctrl.current_index
        ctrl.prefs = replace(ctrl.prefs, auto_next=False)
        ctrl.play_track(0)
        ctrl.play()
        _pump(qapp)
        fake.eof = True
        ctrl._poll_tick()
        _pump(qapp, 3)
        assert ctrl.current_index == 0 and not ctrl.is_playing
        # 进度写回：seek + pause
        ctrl.play(); _pump(qapp)
        ctrl.seek_to(50000)
        ctrl.pause()
        _pump(qapp)
        prog = vault.catalog.get_progress("mus_dock", ids[0])
        assert prog is not None and abs(float(prog["position"]) - 50.0) < 0.2
    finally:
        ctrl.shutdown()
    assert ctrl._closed and fake.terminated


# --------------------------------------------------------------------------- routing
def test_music_routing_opens_embedded_not_dialog(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.ui import builtin as builtin_mod
    from dslb.ui import frameless_dialog as fd
    from dslb.ui.main_window import MainWindow
    from dslb.ui.music_player_dialog import MusicPlayerDialog

    _add_track(vault, "mus_embed_route", name="01 a.flac", title="一", track="1/2", duration=180.0)
    _add_track(vault, "mus_embed_route", name="02 b.flac", title="二", track="2/2", duration=190.0)
    assets = vault.catalog.list_assets("mus_embed_route")
    win = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    fake = FakeEngine()
    win.music_controller._engine_factory = lambda: fake
    win.show()
    _pump(qapp)
    try:
        assert MainWindow._item_builtin_mode(win, "mus_embed_route", assets) == "music"
        before = len(fd._OPEN_MODELESS_DIALOGS)
        assert builtin_mod.open_builtin(
            vault.catalog, vault.root, "mus_embed_route", asset_id=assets[1]["id"], parent=win
        ) is True
        _pump(qapp)
        assert len(fd._OPEN_MODELESS_DIALOGS) == before
        assert not any(isinstance(d, MusicPlayerDialog) for d in fd._OPEN_MODELESS_DIALOGS)
        assert win.music_controller.current_index == 1
        assert win.music_controller.current_track.title == "二"
        assert win.music_controller.is_playing
        assert win.music_bar.lbl_title.full_text() == "二"
        assert not win._music_expanded and win.music_bar.isVisible()
        # 通过 MainWindow 的默认打开入口同样进底栏
        win.music_controller.pause()
        assert win._open_item_builtin("mus_embed_route") is True
        _pump(qapp)
        assert win.music_controller.current_index == 0 and win.music_controller.is_playing
        assert win.music_bar.lbl_title.full_text() == "一"
        assert not win._music_expanded
    finally:
        win.close()
        _pump(qapp)
    assert fake.terminated


# --------------------------------------------------------------------------- custom playlists
def test_music_playlist_store_crud_order_persistence_and_corruption(tmp_path):
    from dslb.ui.music_dock import MusicPlaylistStore

    root = tmp_path / "vault"
    store = MusicPlaylistStore(root)
    initial = store.list_playlists()
    assert [p["name"] for p in initial] == ["红心歌单"]
    assert initial[0]["id"] == "favorites" and initial[0]["favorite"] is True
    assert store.path == root / ".vault" / "music_playlists.json" and store.path.exists()
    assert store.is_favorites("favorites")
    assert not store.rename_playlist("favorites", "改名红心")
    assert not store.delete_playlist("favorites")
    assert store.get_playlist("favorites")["name"] == "红心歌单"
    p1 = store.create_playlist()
    assert p1["name"] == "新建歌单 1" and p1["asset_ids"] == [] and p1["favorite"] is False
    p2 = store.create_playlist()
    assert p2["name"] == "新建歌单 2"
    p3 = store.create_playlist("自定义名字")
    assert p3["name"] == "自定义名字"
    assert [p["name"] for p in store.list_playlists()] == ["红心歌单", "新建歌单 1", "新建歌单 2", "自定义名字"]

    pid = p1["id"]
    assert store.rename_playlist(pid, "夜间通勤") is True
    assert store.rename_playlist(pid, "   ") is False
    assert store.rename_playlist(pid, "夜间通勤") is False
    assert store.add_assets(pid, [11, 22, 22, 33, "x"]) == 3
    assert store.add_assets(pid, [22, 33]) == 0
    assert store.add_assets(pid, [44]) == 1
    assert store.add_assets("missing", [55]) == 0
    assert store.get_playlist(pid)["asset_ids"] == [11, 22, 33, 44]
    # 上移/下移与边界
    assert store.move_asset(pid, 33, -1) is True
    assert store.get_playlist(pid)["asset_ids"] == [11, 33, 22, 44]
    assert store.move_asset(pid, 11, -1) is False
    assert store.move_asset(pid, 44, 1) is False
    assert store.move_asset(pid, 999, -1) is False
    assert store.remove_asset(pid, 22) is True
    assert store.remove_asset(pid, 22) is False
    assert store.get_playlist(pid)["asset_ids"] == [11, 33, 44]

    # 重新打开从文件载入一致
    reloaded = MusicPlaylistStore(root)
    assert [p["name"] for p in reloaded.list_playlists()] == ["红心歌单", "夜间通勤", "新建歌单 2", "自定义名字"]
    assert reloaded.get_playlist(pid)["asset_ids"] == [11, 33, 44]
    # 默认红心歌单：toggle/顺序/保护/持久化
    assert reloaded.is_favorite(11) is False
    assert reloaded.toggle_favorite(11) is True and reloaded.is_favorite(11) is True
    assert reloaded.toggle_favorite(11) is False and reloaded.is_favorite(11) is False
    assert reloaded.toggle_favorite(12) is True and reloaded.toggle_favorite(13) is True
    assert reloaded.get_playlist("favorites")["asset_ids"] == [12, 13]
    assert reloaded.set_asset_order("favorites", [13, 12]) is True
    assert reloaded.get_playlist("favorites")["asset_ids"] == [13, 12]
    assert reloaded.set_asset_order("favorites", [13, 12]) is False
    assert reloaded.set_asset_order("favorites", [999, 12]) is True
    assert reloaded.get_playlist("favorites")["asset_ids"] == [12, 13]
    assert reloaded.rename_playlist("favorites", "新名字") is False
    assert reloaded.delete_playlist("favorites") is False
    fav_reload = MusicPlaylistStore(root)
    assert fav_reload.get_playlist("favorites")["favorite"] is True
    assert fav_reload.get_playlist("favorites")["asset_ids"] == [12, 13]
    assert fav_reload.toggle_favorite(999) is True and fav_reload.is_favorite(999)
    # 返回副本，外部修改不影响存储
    copy_pl = reloaded.get_playlist(pid)
    copy_pl["asset_ids"].append(998)
    assert reloaded.get_playlist(pid)["asset_ids"] == [11, 33, 44]
    assert reloaded.delete_playlist(p2["id"]) is True
    assert reloaded.delete_playlist(p2["id"]) is False
    assert MusicPlaylistStore(root).get_playlist(p2["id"]) is None

    # 损坏 JSON / 非法条目安全降级（红心歌单始终自动存在）
    store.path.write_text("{not-json", encoding="utf-8")
    corrupt = MusicPlaylistStore(root)
    assert [p["name"] for p in corrupt.list_playlists()] == ["红心歌单"]
    store.path.write_text(
        '{"playlists": [{"id": "a", "name": "有效", "asset_ids": [1, 2, 2, "x"]},'
        ' {"id": "", "name": "无id", "asset_ids": [1]}, {"id": "b", "name": "", "asset_ids": []},'
        ' {"id": "a", "name": "重复id", "asset_ids": []}, {"id": "c", "name": "类型错", "asset_ids": "bad"}]}',
        encoding="utf-8",
    )
    cleaned = MusicPlaylistStore(root)
    pls = cleaned.list_playlists()
    assert [p["name"] for p in pls] == ["红心歌单", "有效"]
    valid = next(p for p in pls if p["id"] == "a")
    assert valid["asset_ids"] == [1, 2]
    # 旧数据里已有同名「红心歌单」→ 收编为默认喜爱歌单，不重复创建
    store.path.write_text('{"playlists": [{"id": "x1", "name": "红心歌单", "asset_ids": [7, 8]}, {"id": "p9", "name": "普通歌单", "asset_ids": [9]}]}', encoding="utf-8")
    adopted = MusicPlaylistStore(root)
    names = [p["name"] for p in adopted.list_playlists()]
    assert names == ["红心歌单", "普通歌单"]
    assert adopted.is_favorites("favorites") and adopted.is_favorite(7) and adopted.get_playlist("favorites")["asset_ids"] == [7, 8]


def test_playlists_ui_create_rename_multi_add_reorder_play_delete(qapp, vault, tmp_path, monkeypatch):
    ids = _seed_album(vault)  # [夜航, 海风与霓虹, 凌晨三点的便利店]
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ctrl = win.music_controller
    ov = win.music_overlay
    try:
        win.expand_music_overlay()
        _pump(qapp)
        ov.show_page("playlists")
        _pump(qapp)
        assert ov._page == ov.PAGE_PLAYLISTS and ov.lbl_page_title.text() == "我的歌单"
        # 默认始终存在受保护的「红心歌单」，进入歌单页默认选中它
        store = ov.playlist_store
        assert ov.playlist_list.count() == 1
        assert "红心歌单" in ov.playlist_list.item(0).text() and "♥" in ov.playlist_list.item(0).text()
        assert ov._current_playlist_id == "favorites"
        assert ov.lbl_playlist_count.text() == "1 个歌单"
        assert ov.playlist_stack.currentWidget() is ov.playlist_empty
        assert "红心歌单还没有歌曲" in ov.playlist_empty.text()
        assert not ov.playlist_name_edit.isEnabled() and not ov.btn_delete_playlist.isEnabled()
        assert ov.btn_add_songs.isEnabled() and not ov.btn_play_playlist.isEnabled()

        # 新建默认命名歌单 → 直接编辑名称
        ov.btn_new_playlist.click()
        _pump(qapp)
        pls = store.list_playlists()
        assert len(pls) == 2 and pls[0]["id"] == "favorites"
        user_pl = next(p for p in pls if p["id"] != "favorites")
        assert user_pl["name"] == "新建歌单 1"
        pid1 = user_pl["id"]
        assert ov.playlist_list.count() == 2 and ov._current_playlist_id == pid1
        assert ov.playlist_name_edit.text() == "新建歌单 1" and ov.playlist_name_edit.isEnabled()
        assert ov.btn_delete_playlist.isEnabled()
        assert store.path.exists() and "新建歌单 1" in store.path.read_text(encoding="utf-8")
        assert ov.playlist_stack.currentWidget() is ov.playlist_empty
        assert "还没有歌曲" in ov.playlist_empty.text()
        ov.playlist_name_edit.setText("通勤歌单")
        ov.playlist_name_edit.editingFinished.emit()
        _pump(qapp)
        assert store.get_playlist(pid1)["name"] == "通勤歌单"
        assert "通勤歌单" in ov.playlist_list.item(1).text()
        # 空名称不保存并恢复原名
        ov.playlist_name_edit.setText("   ")
        ov.playlist_name_edit.editingFinished.emit()
        _pump(qapp)
        assert store.get_playlist(pid1)["name"] == "通勤歌单"
        assert ov.playlist_name_edit.text() == "通勤歌单"
        assert "不能为空" in ov.lbl_status.text()

        # 音乐库多选（第 1、3 首）→ 右键「添加歌曲到歌单…」→ 二级窗口可多选目标歌单
        ov.show_page("library")
        _pump(qapp)
        table = ov.library_table
        table.clearSelection()
        sm = table.selectionModel()
        for r in (0, 2):
            sm.select(table.model().index(r, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        _pump(qapp)
        selected = ov._selected_library_asset_ids()
        assert selected == [ids[0], ids[2]]
        menu = ov._build_library_context_menu(selected)
        actions = [a for a in menu.actions() if not a.isSeparator()]
        assert [a.text() for a in actions] == ["添加歌曲到歌单…"]
        # 二级窗口返回多个目标歌单（这里模拟在窗口中勾选「通勤歌单」与默认「红心歌单」）
        monkeypatch.setattr(ov, "_open_choose_playlists_dialog", lambda aids: [pid1, "favorites"])
        actions[0].trigger()
        _pump(qapp)
        assert store.get_playlist(pid1)["asset_ids"] == [ids[0], ids[2]]
        assert store.get_playlist("favorites")["asset_ids"] == [ids[0], ids[2]]
        assert "已添加到 2 个歌单（共 4 首）" in ov.lbl_status.text()
        assert "通勤歌单" in ov.lbl_status.text() and "红心歌单" in ov.lbl_status.text()
        assert "通勤歌单  ·  2" in ov.playlist_list.item(1).text()
        assert "红心歌单  ·  2" in ov.playlist_list.item(0).text()
        # 重复添加到多个歌单不产生重复条目
        assert ov._add_assets_to_playlists([ids[0], ids[2]], [pid1, "favorites"]) == {pid1: 0, "favorites": 0}
        assert store.get_playlist(pid1)["asset_ids"] == [ids[0], ids[2]]
        assert "所选歌曲已在所选歌单中" in ov.lbl_status.text()

        # 新建第二个歌单并同时添加当前未在其中的歌曲
        p2 = ov._create_playlist_with_assets([ids[1]])
        _pump(qapp)
        assert p2 is not None and p2["asset_ids"] == [ids[1]] and p2["name"] == "新建歌单 1"
        pid2 = p2["id"]
        assert len(store.list_playlists()) == 3 and ov._current_playlist_id == pid2

        # 回到歌单页：选中「通勤歌单」，展示两首并播放全部
        ov.show_page("playlists")
        _pump(qapp)
        ov._refresh_playlist_list(select_id=pid1)
        _pump(qapp)
        assert ov._current_playlist_id == pid1
        assert ov.playlist_table.rowCount() == 2
        assert ov.playlist_table.item(0, 1).text().endswith("夜航")
        assert ov.playlist_table.item(1, 1).text().endswith("凌晨三点的便利店")
        assert ov.lbl_playlist_detail_meta.text().startswith("2 首")
        assert ov.playlist_stack.currentWidget() is ov.playlist_table
        ov.btn_play_playlist.click()
        _pump(qapp)
        assert [t.title for t in ctrl.tracks] == ["夜航", "凌晨三点的便利店"]
        assert ctrl.current_index == 0 and ctrl.is_playing and not fake.paused
        assert ctrl.queue_name == "通勤歌单"
        assert "通勤歌单" in ov.lbl_queue_title.text()
        # 双击歌单第二首 → 从该曲播放，队列仍是歌单顺序
        ov.playlist_table.cellDoubleClicked.emit(1, 1)
        _pump(qapp)
        assert ctrl.current_index == 1 and ctrl.current_track.title == "凌晨三点的便利店"
        assert len(ctrl.tracks) == 2 and ctrl.is_playing

        # 「添加当前播放」到第二个歌单
        ov._refresh_playlist_list(select_id=pid2)
        _pump(qapp)
        assert ov.playlist_table.rowCount() == 1
        assert ov.btn_add_current.isEnabled()
        ov.btn_add_current.click()
        _pump(qapp)
        assert store.get_playlist(pid2)["asset_ids"] == [ids[1], ids[2]]
        assert ov.playlist_table.rowCount() == 2

        # 歌单按条件排序：按标题升序/降序 → 重排保存；手动上移下移回到自定义顺序
        ov._refresh_playlist_list(select_id=pid1)
        _pump(qapp)
        assert ov.playlist_sort_combo.currentData() == "custom"
        ov.playlist_sort_combo.setCurrentIndex(ov.playlist_sort_combo.findData("title"))
        _pump(qapp)
        assert store.get_playlist(pid1)["asset_ids"] == [ids[2], ids[0]]
        assert ov.playlist_table.item(0, 1).text().endswith("凌晨三点的便利店")
        assert "按标题升序" in ov.lbl_status.text()
        ov.btn_playlist_sort_order.click()
        _pump(qapp)
        assert store.get_playlist(pid1)["asset_ids"] == [ids[0], ids[2]]
        assert ov.playlist_table.item(0, 1).text().endswith("夜航")
        assert ov.btn_playlist_sort_order.text() == "↓"
        # 按标题降序后的顺序播放，队列即新顺序
        ov.btn_play_playlist.click()
        _pump(qapp)
        assert [t.title for t in ctrl.tracks] == ["夜航", "凌晨三点的便利店"]
        assert ctrl.current_index == 0 and ctrl.is_playing
        ov._reset_playlist_sort_controls()
        _pump(qapp)

        # 手动排序：下移/上移选中曲目并持久化（手动操作会把排序方式复位为自定义）
        ov.playlist_table.selectRow(0)
        _pump(qapp)
        assert ov.btn_playlist_up.isEnabled() is False and ov.btn_playlist_down.isEnabled() is True
        ov.btn_playlist_down.click()
        _pump(qapp)
        assert store.get_playlist(pid1)["asset_ids"] == [ids[2], ids[0]]
        assert ov.playlist_table.item(0, 1).text().endswith("凌晨三点的便利店")
        assert ov.playlist_table.currentRow() == 1
        assert ov.btn_playlist_up.isEnabled() is True and ov.btn_playlist_down.isEnabled() is False
        ov.btn_playlist_up.click()
        _pump(qapp)
        assert store.get_playlist(pid1)["asset_ids"] == [ids[0], ids[2]]
        assert ov.playlist_table.item(0, 1).text().endswith("夜航")
        assert ov.playlist_sort_combo.currentData() == "custom"

        # 从歌单移除选中歌曲（资料库仍在）
        ov.playlist_table.selectRow(0)
        _pump(qapp)
        ov.btn_playlist_remove.click()
        _pump(qapp)
        assert store.get_playlist(pid1)["asset_ids"] == [ids[2]]
        assert ov.playlist_table.rowCount() == 1
        assert len(ov._library_tracks) == 3

        # 文件重新载入验证持久化
        from dslb.ui.music_dock import MusicPlaylistStore

        fresh = MusicPlaylistStore(vault.root)
        assert fresh.get_playlist(pid1)["asset_ids"] == [ids[2]]
        assert fresh.get_playlist(pid2)["asset_ids"] == [ids[1], ids[2]]

        # 删除歌单（确认后），不删资料库歌曲，不影响当前播放
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
        playing_before = ctrl.current_track.title
        ov._refresh_playlist_list(select_id=pid2)
        _pump(qapp)
        ov.btn_delete_playlist.click()
        _pump(qapp)
        assert store.get_playlist(pid2) is None and len(store.list_playlists()) == 2
        ov._refresh_playlist_list(select_id=pid1)
        _pump(qapp)
        ov.btn_delete_playlist.click()
        _pump(qapp)
        assert [p["id"] for p in store.list_playlists()] == ["favorites"]
        assert ov.playlist_list.count() == 1
        # 之前经多歌单添加到红心歌单的两首仍在，默认红心歌单不会被删除
        assert store.get_playlist("favorites")["asset_ids"] == [ids[0], ids[2]]
        assert ov.playlist_stack.currentWidget() is ov.playlist_table
        assert ov.playlist_table.item(0, 1).text().endswith("夜航")
        assert ov.playlist_table.item(1, 1).text().endswith("凌晨三点的便利店")
        assert len(ov._library_tracks) == 3
        assert ctrl.is_playing and ctrl.current_track.title == playing_before
        assert not ov.btn_delete_playlist.isEnabled() and not ov.playlist_name_edit.isEnabled()
        assert ov.btn_add_songs.isEnabled() and ov.btn_play_playlist.isEnabled()
    finally:
        win.close()
        _pump(qapp)
    assert fake.terminated


def test_playlists_ui_cancel_delete_keeps_playlist(qapp, vault, tmp_path, monkeypatch):
    _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ov = win.music_overlay
    try:
        win.expand_music_overlay()
        _pump(qapp)
        ov.show_page("playlists")
        _pump(qapp)
        ov.btn_new_playlist.click()
        _pump(qapp)
        pid = ov._current_playlist_id
        # 回归：名称编辑框尚未提交时切到别的歌单，延迟的 editingFinished 不得把旧文本写到新歌单
        ov.btn_new_playlist.click()
        _pump(qapp)
        pid2 = ov._current_playlist_id
        assert pid2 != pid
        ov.playlist_name_edit.setText("误写的名字")
        ov._refresh_playlist_list(select_id=pid)
        _pump(qapp)
        assert ov.playlist_name_edit.text() == "新建歌单 1"
        ov.playlist_name_edit.editingFinished.emit()
        _pump(qapp)
        names = [p["name"] for p in ov.playlist_store.list_playlists()]
        assert names == ["红心歌单", "新建歌单 1", "新建歌单 2"]
        assert ov._current_playlist_id == pid
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
        ov.btn_delete_playlist.click()
        _pump(qapp)
        assert ov.playlist_store.get_playlist(pid) is not None
        assert ov.playlist_list.count() == 3
        # 默认红心歌单禁止重命名/删除（按钮禁用，数据层也拒绝）
        assert ov.playlist_store.get_playlist("favorites")["name"] == "红心歌单"
        assert ov.playlist_store.delete_playlist("favorites") is False
    finally:
        win.close()
        _pump(qapp)


# --------------------------------------------------------------------------- 0.27 additions
def test_startup_restores_last_closed_node_and_other_play_starts_from_zero(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.ui.main_window import MainWindow
    from dslb.ui.music_dock import PLAY_MODE_REPEAT_ALL

    ids = _seed_album(vault)
    # 旧的逐曲进度（目录里）不应再让歌曲从非零位置开始
    vault.catalog.save_progress("mus_dock", ids[2], position=33.0, total=221.0, finished=False)

    win1, fake1 = _window(qapp, vault, tmp_path, monkeypatch)
    try:
        win1.play_music_item("mus_dock", ids[1])
        _pump(qapp)
        c1 = win1.music_controller
        c1.seek_to(84000)
        c1.set_play_mode(PLAY_MODE_REPEAT_ALL)
        _pump(qapp)
        assert win1.music_bar.lbl_now.text() == "01:24"
        c1.pause()
        _pump(qapp)
    finally:
        win1.close()
        _pump(qapp)
    assert c1._closed and fake1.terminated
    session_file = vault.root / ".vault" / "music_session.json"
    assert session_file.exists() and '"position_ms": 84000' in session_file.read_text(encoding="utf-8")

    # 重新打开软件（同库同一配置目录）：自动恢复上次关闭节点为暂停态，不自动出声
    win2 = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    fake2 = FakeEngine()
    win2.music_controller._engine_factory = lambda: fake2
    win2.show()
    _pump(qapp)
    c2 = win2.music_controller
    bar = win2.music_bar
    try:
        assert [t.title for t in c2.tracks] == ["夜航", "海风与霓虹", "凌晨三点的便利店"]
        assert c2.current_index == 1 and c2.queue_name == "夜航电台"
        assert c2.position_ms == 84000 and c2.duration_ms == 252000
        assert c2.play_mode == PLAY_MODE_REPEAT_ALL
        assert not c2.is_playing and c2._engine is None and c2._qt_player is None and fake2.loaded == []
        assert bar.lbl_title.full_text() == "海风与霓虹" and bar.lbl_now.text() == "01:24"
        assert bar.btn_play.isEnabled() and "已恢复上次播放" in win2.statusBar().currentMessage()
        # 点底栏播放：从 84s 继续
        bar.btn_play.click()
        _pump(qapp)
        assert c2.is_playing and not fake2.paused
        assert fake2.loaded[-1]["path"].name == "02 neon.flac"
        assert abs(fake2.loaded[-1]["start_sec"] - 84.0) < 0.05
        # 手动/歌单/资料库重新点歌一律从 0 开始（即使目录有旧进度或曾恢复过 84s）
        c2.pause()
        _pump(qapp)
        assert c2.load_queue(c2.tracks, 2, autoplay=True, queue_name="音乐库") is True
        _pump(qapp)
        assert c2.current_index == 2 and c2.current_track.title == "凌晨三点的便利店"
        assert fake2.loaded[-1]["start_sec"] == 0.0 and c2.position_ms == 0
        assert c2.load_queue(c2.tracks, 0, autoplay=True, queue_name="音乐库") is True
        _pump(qapp)
        assert fake2.loaded[-1]["start_sec"] == 0.0
        c2.next_track()
        _pump(qapp)
        assert c2.current_index == 1 and fake2.loaded[-1]["start_sec"] == 0.0
    finally:
        win2.close()
        _pump(qapp)
    assert c2._closed and fake2.terminated


def test_favorites_heart_button_and_default_heart_playlist(qapp, vault, tmp_path, monkeypatch):
    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ctrl = win.music_controller
    bar = win.music_bar
    ov = win.music_overlay
    store = ov.playlist_store
    try:
        assert not bar.btn_favorite.isEnabled() and not ov.btn_favorite.isEnabled()
        win.play_music_item("mus_dock", ids[0])
        _pump(qapp)
        assert bar.btn_favorite.isEnabled() and ov.btn_favorite.isEnabled()
        assert not ctrl.is_current_favorite()
        assert "喜爱" in bar.btn_favorite.toolTip() and "加入红心歌单" in bar.btn_favorite.toolTip()
        # 底栏红心 → 添加到默认「红心歌单」，底栏/面板同步
        bar.btn_favorite.click()
        _pump(qapp)
        assert ctrl.is_current_favorite() and store.is_favorite(ids[0])
        assert store.get_playlist("favorites")["asset_ids"] == [ids[0]]
        assert "已喜爱" in bar.btn_favorite.toolTip() and "已喜爱" in ov.btn_favorite.toolTip()
        assert "已加入红心歌单" in ov.lbl_status.text()
        ov.show_page("playlists")
        _pump(qapp)
        assert ov._current_playlist_id == "favorites"
        assert ov.playlist_list.item(0).text().startswith("♥") and "红心歌单  ·  1" in ov.playlist_list.item(0).text()
        assert ov.playlist_table.rowCount() == 1 and ov.playlist_table.item(0, 1).text().endswith("夜航")
        assert not ov.playlist_name_edit.isEnabled() and not ov.btn_delete_playlist.isEnabled()
        assert ov.btn_play_playlist.isEnabled() and ov.btn_add_songs.isEnabled()
        # 面板红心再点一次 → 取消喜爱、从红心歌单移除
        ov.btn_favorite.click()
        _pump(qapp)
        assert not ctrl.is_current_favorite() and not store.is_favorite(ids[0])
        assert ov.playlist_list.item(0).text().startswith("♥") and "红心歌单  ·  0" in ov.playlist_list.item(0).text()
        assert ov.playlist_stack.currentWidget() is ov.playlist_empty and "红心歌单还没有歌曲" in ov.playlist_empty.text()
        assert "喜爱这首歌" in bar.btn_favorite.toolTip() and "喜爱这首歌" in ov.btn_favorite.toolTip()
        # 切到下一首未喜爱的歌：底栏/面板红心都变为未点亮的提示；从面板点亮
        bar.btn_favorite.click()
        _pump(qapp)
        ctrl.next_track()
        _pump(qapp)
        assert ctrl.current_track.title == "海风与霓虹" and not ctrl.is_current_favorite()
        assert "喜爱这首歌" in bar.btn_favorite.toolTip() and "喜爱这首歌" in ov.btn_favorite.toolTip()
        ov.btn_favorite.click()
        _pump(qapp)
        assert ctrl.is_current_favorite() and store.get_playlist("favorites")["asset_ids"] == [ids[0], ids[1]]
        assert "已喜爱" in bar.btn_favorite.toolTip()
        from dslb.ui.music_dock import MusicPlaylistStore
        fresh = MusicPlaylistStore(vault.root)
        assert fresh.get_playlist("favorites")["asset_ids"] == [ids[0], ids[1]]
        # 播放红心歌单 → 队列=红心歌单顺序，队列来源名正确
        ov.btn_play_playlist.click()
        _pump(qapp)
        assert [t.title for t in ctrl.tracks] == ["夜航", "海风与霓虹"]
        assert ctrl.queue_name == "红心歌单" and ctrl.current_index == 0 and ctrl.is_playing
        # 在红心歌单页移除当前曲：底栏/面板红心同步熄灭
        ov.playlist_table.selectRow(0)
        _pump(qapp)
        assert ov.btn_playlist_remove.isEnabled() and ov.btn_playlist_up.isEnabled() is False
        ov.btn_playlist_remove.click()
        _pump(qapp)
        assert store.get_playlist("favorites")["asset_ids"] == [ids[1]]
        assert ov.playlist_table.rowCount() == 1
        assert not ctrl.is_current_favorite()
        assert "喜爱这首歌" in bar.btn_favorite.toolTip() and "喜爱这首歌" in ov.btn_favorite.toolTip()
    finally:
        win.close()
        _pump(qapp)
    assert fake.terminated


def test_library_sort_and_playlist_sort_controls(qapp, vault, tmp_path, monkeypatch):
    ids = _seed_album(vault)  # 夜航(232s/flac) 海风与霓虹(252s/flac) 凌晨三点的便利店(221s/mp3)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ctrl = win.music_controller
    ov = win.music_overlay
    store = ov.playlist_store
    try:
        win.expand_music_overlay()
        _pump(qapp)
        ov.show_page("library")
        _pump(qapp)
        table = ov.library_table

        def lib_titles():
            return [table.item(r, 0).text().replace("▶  ", "") for r in range(table.rowCount())]

        assert ov.library_sort_combo.currentData() == "default"
        assert lib_titles() == ["夜航", "海风与霓虹", "凌晨三点的便利店"]
        # 时长升序 / 降序
        ov.library_sort_combo.setCurrentIndex(ov.library_sort_combo.findData("duration"))
        _pump(qapp)
        assert ov.library_sort_combo.currentData() == "duration" and ov.btn_library_sort_order.text() == "↑"
        assert lib_titles() == ["凌晨三点的便利店", "夜航", "海风与霓虹"]
        assert [t.title for t in ov._filtered_tracks] == ["凌晨三点的便利店", "夜航", "海风与霓虹"]
        ov.btn_library_sort_order.click()
        _pump(qapp)
        assert ov.btn_library_sort_order.text() == "↓"
        assert lib_titles() == ["海风与霓虹", "夜航", "凌晨三点的便利店"]
        # 搜索过滤 + 当前排序保持
        ov.library_search.setText("林深")
        _pump(qapp)
        assert lib_titles() == ["海风与霓虹", "夜航"]
        ov.library_search.setText("")
        _pump(qapp)
        assert lib_titles() == ["海风与霓虹", "夜航", "凌晨三点的便利店"]
        # 切回升序，双击第一首 → 以当前排序结果作为队列
        ov.btn_library_sort_order.click()
        _pump(qapp)
        assert lib_titles() == ["凌晨三点的便利店", "夜航", "海风与霓虹"]
        table.cellDoubleClicked.emit(0, 0)
        _pump(qapp)
        assert [t.title for t in ctrl.tracks] == ["凌晨三点的便利店", "夜航", "海风与霓虹"]
        assert ctrl.current_index == 0 and ctrl.is_playing and not fake.paused
        # 格式排序：flac 两首在前、mp3 在后
        ov.library_sort_combo.setCurrentIndex(ov.library_sort_combo.findData("format"))
        _pump(qapp)
        assert lib_titles() == ["夜航", "海风与霓虹", "凌晨三点的便利店"]
        ov.btn_library_sort_order.click()
        _pump(qapp)
        assert lib_titles() == ["凌晨三点的便利店", "海风与霓虹", "夜航"]

        # 歌单排序：按条件真正重排并持久化（不只改显示）
        pl = store.create_playlist("排序歌单")
        store.add_assets(pl["id"], [ids[0], ids[1], ids[2]])
        ov.show_page("playlists")
        _pump(qapp)
        ov._refresh_playlist_list(select_id=pl["id"])
        _pump(qapp)
        pt = ov.playlist_table

        def pl_titles():
            return [pt.item(r, 1).text().replace("▶  ", "") for r in range(pt.rowCount())]

        assert ov.playlist_sort_combo.currentData() == "custom"
        assert pl_titles() == ["夜航", "海风与霓虹", "凌晨三点的便利店"]
        ov.playlist_sort_combo.setCurrentIndex(ov.playlist_sort_combo.findData("duration"))
        _pump(qapp)
        assert store.get_playlist(pl["id"])["asset_ids"] == [ids[2], ids[0], ids[1]]
        assert pl_titles() == ["凌晨三点的便利店", "夜航", "海风与霓虹"]
        assert "按时长升序排序" in ov.lbl_status.text()
        ov.btn_playlist_sort_order.click()
        _pump(qapp)
        assert store.get_playlist(pl["id"])["asset_ids"] == [ids[1], ids[0], ids[2]]
        assert pl_titles() == ["海风与霓虹", "夜航", "凌晨三点的便利店"]
        assert "按时长降序排序" in ov.lbl_status.text() and ov.btn_playlist_sort_order.text() == "↓"
        # 排序持久化到文件
        from dslb.ui.music_dock import MusicPlaylistStore
        assert MusicPlaylistStore(vault.root).get_playlist(pl["id"])["asset_ids"] == [ids[1], ids[0], ids[2]]
        # 播放全部 → 队列为排序后的新顺序
        ov.btn_play_playlist.click()
        _pump(qapp)
        assert [t.title for t in ctrl.tracks] == ["海风与霓虹", "夜航", "凌晨三点的便利店"]
        assert ctrl.current_index == 0 and ctrl.is_playing
    finally:
        win.close()
        _pump(qapp)
    assert fake.terminated


def test_add_songs_and_choose_playlists_dialogs_and_right_click(qapp, vault, tmp_path, monkeypatch):
    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ov = win.music_overlay
    store = ov.playlist_store
    try:
        win.expand_music_overlay()
        _pump(qapp)
        ov.show_page("playlists")
        _pump(qapp)
        ov.btn_new_playlist.click()
        _pump(qapp)
        target_pid = ov._current_playlist_id
        assert target_pid and target_pid != "favorites"
        other = store.create_playlist("来源歌单")
        store.add_assets(other["id"], [ids[0]])
        store.toggle_favorite(ids[1])  # 红心歌单里有「海风与霓虹」
        ov._refresh_playlist_list(select_id=target_pid)
        _pump(qapp)

        from PySide6.QtWidgets import QDialog
        from dslb.ui.music_dock import AddSongsDialog, PlaylistTargetDialog

        # ---- 歌单页「添加歌曲」二级窗口：来源选择 + 搜索 + 勾选 ----
        dlg = AddSongsDialog(ov, target_pid, ov)
        labels = [dlg.source_combo.itemText(i) for i in range(dlg.source_combo.count())]
        assert labels[0].startswith("音乐库（全部歌曲）")
        assert any("来源歌单" in s for s in labels) and any("红心歌单" in s for s in labels)
        # 来源=其他歌单：只列出该歌单的歌曲
        idx = next(i for i in range(dlg.source_combo.count()) if dlg.source_combo.itemData(i) == ("playlist", other["id"]))
        dlg.source_combo.setCurrentIndex(idx)
        _pump(qapp)
        assert dlg.song_list.count() == 1 and dlg.song_list.item(0).text().startswith("夜航")
        assert dlg.selected_asset_ids() == [] and not dlg.btn_add.isEnabled()
        dlg.song_list.item(0).setCheckState(Qt.CheckState.Checked)
        _pump(qapp)
        assert dlg.selected_asset_ids() == [ids[0]] and dlg.btn_add.isEnabled()
        assert "已选 1 首" in dlg.lbl_selection.text() and "添加选中歌曲（1）" in dlg.btn_add.text()
        dlg.btn_clear.click()
        _pump(qapp)
        assert dlg.selected_asset_ids() == [] and not dlg.btn_add.isEnabled()
        # 来源=红心歌单
        idx = next(i for i in range(dlg.source_combo.count()) if dlg.source_combo.itemData(i) == ("playlist", "favorites"))
        dlg.source_combo.setCurrentIndex(idx)
        _pump(qapp)
        assert dlg.song_list.count() == 1 and dlg.song_list.item(0).text().startswith("海风与霓虹")
        # 来源=音乐库 + 搜索 + 全选
        dlg.source_combo.setCurrentIndex(0)
        _pump(qapp)
        assert dlg.song_list.count() == 3
        dlg.song_search.setText("凌晨")
        _pump(qapp)
        assert dlg.song_list.count() == 1 and dlg.song_list.item(0).text().startswith("凌晨三点的便利店")
        dlg.btn_select_all.click()
        _pump(qapp)
        assert dlg.selected_asset_ids() == [ids[2]]
        dlg.song_search.setText("不存在")
        _pump(qapp)
        assert dlg.song_list.count() == 0 and not dlg.lbl_empty.isHidden() and not dlg.btn_add.isEnabled()
        dlg.song_search.setText("")
        _pump(qapp)
        dlg.btn_select_all.click()
        _pump(qapp)
        assert sorted(dlg.selected_asset_ids()) == sorted(ids)
        dlg._on_confirm()
        assert dlg.result() == QDialog.DialogCode.Accepted
        dlg.deleteLater()

        # ---- 歌单页「添加歌曲」按钮接线（替换对话框返回勾选结果）----
        import dslb.ui.music_dock as dock

        class _StubAddSongs:
            def __init__(self, overlay, playlist_id, parent=None):
                self.overlay = overlay
                self.playlist_id = playlist_id

            def exec(self):
                return QDialog.DialogCode.Accepted

            def selected_asset_ids(self):
                return [ids[1]]

        monkeypatch.setattr(dock, "AddSongsDialog", _StubAddSongs)
        ov._refresh_playlist_list(select_id=target_pid)
        _pump(qapp)
        assert ov.btn_add_songs.isEnabled()
        ov.btn_add_songs.click()
        _pump(qapp)
        assert store.get_playlist(target_pid)["asset_ids"] == [ids[1]]
        assert "已添加 1 首到歌单" in ov.lbl_status.text()

        # ---- 多选歌单二级窗口：勾选多个歌单 + 新建歌单 ----
        td = PlaylistTargetDialog(store, [ids[0]], ov._theme, ov)
        assert td.playlist_list.count() == len(store.list_playlists())
        assert td.selected_playlist_ids() == [] and not td.btn_ok.isEnabled()
        for i in range(td.playlist_list.count()):
            it = td.playlist_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) in (target_pid, "favorites"):
                it.setCheckState(Qt.CheckState.Checked)
        _pump(qapp)
        assert set(td.selected_playlist_ids()) == {target_pid, "favorites"} and td.btn_ok.isEnabled()
        before = len(store.list_playlists())
        td.btn_new.click()
        _pump(qapp)
        after = store.list_playlists()
        assert len(after) == before + 1 and after[-1]["id"] in td.selected_playlist_ids()
        assert after[-1]["name"] == "新建歌单 2"
        td._on_ok()
        assert td.result() == QDialog.DialogCode.Accepted and td.selected_playlist_ids()
        td.deleteLater()

        # ---- 音乐库右键菜单：添加歌曲到歌单… → 可多选目标歌单 ----
        ov.show_page("library")
        _pump(qapp)
        menu = ov._build_library_context_menu([ids[0]])
        acts = [a for a in menu.actions() if not a.isSeparator()]
        assert [a.text() for a in acts] == ["添加歌曲到歌单…"]
        monkeypatch.setattr(ov, "_open_choose_playlists_dialog", lambda aids: [target_pid, "favorites"])
        acts[0].trigger()
        _pump(qapp)
        assert ids[0] in store.get_playlist(target_pid)["asset_ids"]
        assert store.is_favorite(ids[0])
        assert "已添加到 2 个歌单" in ov.lbl_status.text()
        # 工具栏「添加到歌单」同样走多选窗口路径（选一首尚未在目标歌单中的歌）
        ov.library_table.selectRow(2)
        _pump(qapp)
        monkeypatch.setattr(ov, "_open_choose_playlists_dialog", lambda aids: [target_pid])
        ov.btn_add_to_playlist.click()
        _pump(qapp)
        assert ids[2] in store.get_playlist(target_pid)["asset_ids"]
        assert "已添加到 1 个歌单（共 1 首）" in ov.lbl_status.text()
        ov.library_table.clearSelection()
        _pump(qapp)
        ov.btn_add_to_playlist.click()
        _pump(qapp)
        assert "请先在音乐库选中歌曲" in ov.lbl_status.text()
    finally:
        win.close()
        _pump(qapp)
    assert win.music_controller._closed


def test_playlists_sidebar_arrow_and_fullwidth_page(qapp, vault, tmp_path, monkeypatch):
    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ctrl = win.music_controller
    ov = win.music_overlay
    store = ov.playlist_store
    try:
        from PySide6.QtWidgets import QFrame

        win.expand_music_overlay()
        _pump(qapp)
        # 0.28：歌单列表不再作为歌单页中间的独立框，而是挂在左侧「我的歌单」导航项下
        side = ov.findChild(QFrame, "musicOverlaySide")
        assert side is not None and ov.playlist_list.parent() is side
        assert ov.findChild(QFrame, "musicPlaylistSide") is None
        assert ov.btn_playlists_toggle.parent().objectName() == "musicSidePlaylistRow"
        assert ov._playlists_sidebar_expanded is True
        assert not ov.playlist_list.isHidden() and ov.playlist_list.count() == 1
        assert "收起我的歌单列表" == ov.btn_playlists_toggle.toolTip()

        # 侧栏箭头收纳/展开
        ov.btn_playlists_toggle.click()
        _pump(qapp)
        assert ov._playlists_sidebar_expanded is False and ov.playlist_list.isHidden()
        assert "展开我的歌单列表" == ov.btn_playlists_toggle.toolTip()
        assert "已收起我的歌单列表" in ov.lbl_status.text()
        ov.btn_playlists_toggle.click()
        _pump(qapp)
        assert ov._playlists_sidebar_expanded is True and not ov.playlist_list.isHidden()
        assert "收起我的歌单列表" == ov.btn_playlists_toggle.toolTip()

        # 在歌单页：不再有中间歌单框，歌单表格占满右侧内容区
        ov.show_page("playlists")
        _pump(qapp)
        assert ov._page == ov.PAGE_PLAYLISTS
        assert ov.playlist_stack.currentWidget() is ov.playlist_empty
        stack_width = ov.playlist_stack.width()
        assert stack_width > 650
        assert ov.playlist_table.parent() is ov.playlist_stack

        # 创建两个自定义歌单；列表仍在侧栏，数量更新、高度受限可滚动
        p1 = store.create_playlist("通勤歌单"); store.add_assets(p1["id"], [ids[0], ids[1]])
        p2 = store.create_playlist("深夜放空"); store.add_assets(p2["id"], [ids[2]])
        ov._refresh_playlist_list(select_id=p1["id"])
        _pump(qapp)
        assert ov.playlist_list.count() == 3
        assert ov.playlist_list.height() == ov._playlists_sidebar_height() == 95
        assert ov.playlist_list.height() <= 154
        assert ov.playlist_list.item(1).text().startswith("通勤歌单")
        assert ov.playlist_list.item(2).text().startswith("深夜放空")
        assert ov.playlist_table.item(0, 1).text().endswith("夜航")

        # 在别页（正在播放）点侧栏歌单 → 自动切到我的歌单页并选中该歌单
        ov.show_page("now")
        _pump(qapp)
        ov.playlist_list.setCurrentRow(2)
        _pump(qapp)
        assert ov._page == ov.PAGE_PLAYLISTS
        assert ov._current_playlist_id == p2["id"]
        assert ov.playlist_name_edit.text() == "深夜放空"
        assert ov.playlist_table.rowCount() == 1 and ov.playlist_table.item(0, 1).text().endswith("凌晨三点的便利店")

        # 收起列表后仍可点「我的歌单」导航按钮进入页面（列表保持用户选择的收起状态）
        ov.btn_playlists_toggle.click()
        _pump(qapp)
        assert ov.playlist_list.isHidden()
        ov._nav_buttons[ov.PAGE_NOW].click()
        _pump(qapp)
        assert ov._page == ov.PAGE_NOW
        ov._nav_buttons[ov.PAGE_PLAYLISTS].click()
        _pump(qapp)
        assert ov._page == ov.PAGE_PLAYLISTS and ov.playlist_list.isHidden()
        ov.btn_playlists_toggle.click()
        _pump(qapp)
        assert not ov.playlist_list.isHidden()
        # 在侧栏选中另一张歌单（列表展开状态下）
        ov.playlist_list.setCurrentRow(1)
        _pump(qapp)
        assert ov._current_playlist_id == p1["id"] and ov.playlist_name_edit.text() == "通勤歌单"
        # 多歌单时高度不超过上限；切换到其他页侧栏歌单列表仍收纳可见
        for i in range(7):
            store.create_playlist(f"批量歌单 {i + 1}")
        ov._refresh_playlist_list(select_id=p1["id"])
        _pump(qapp)
        assert ov.playlist_list.count() == 10
        assert ov.playlist_list.height() == 154
        ov.show_page("library")
        _pump(qapp)
        assert not ov.playlist_list.isHidden() and ov.playlist_list.count() == 10
    finally:
        win.close()
        _pump(qapp)
    assert win.music_controller._closed


def test_music_preferences_persist_across_restart_and_keep_video_fields(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui.main_window import MainWindow
    from dslb.ui.music_dock import PLAY_MODE_REPEAT_ALL

    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    ctrl = win.music_controller
    ov = win.music_overlay
    bar = win.music_bar
    try:
        # 模拟用户在视频播放器里保存过设置（嵌入式控制器启动时持有的是旧快照）
        save_player_prefs(PlayerPrefs(
            volume=41, aspect="fill", player_theme="light", hdr_force=True,
            sub_font_size=68.0, sub_border_size=5.0, sub_pos=94,
            auto_next=True, resume_progress=True,
        ))
        assert ctrl.volume == 80 and ctrl.muted is False
        assert win.play_music_item("mus_dock", ids[0]) is True
        _pump(qapp)
        bar.volume.setValue(35)
        _pump(qapp)
        assert ctrl.volume == 35 and abs(fake.volume - 35.0) < 0.01
        bar.btn_mode.click()
        _pump(qapp)
        assert ctrl.play_mode == PLAY_MODE_REPEAT_ALL
        win.expand_music_overlay()
        _pump(qapp)
        ov.show_page("library")
        _pump(qapp)
        ov.library_sort_combo.setCurrentIndex(ov.library_sort_combo.findData("duration"))
        _pump(qapp)
        ov.btn_library_sort_order.click()
        _pump(qapp)
        assert ov._library_sort_key == "duration" and ov._library_sort_desc is True
        ov.show_page("playlists")
        _pump(qapp)
        ov.btn_playlists_toggle.click()
        _pump(qapp)
        assert ov._playlists_sidebar_expanded is False
        # 静音只是临时状态，不写入偏好；关闭时仍要 flush 防抖中的音量/模式/排序
        bar.btn_mute.click()
        _pump(qapp)
        assert ctrl.muted is True
    finally:
        win.close()
        _pump(qapp)
    saved = load_player_prefs()
    assert saved.music_volume == 35 and saved.music_play_mode == PLAY_MODE_REPEAT_ALL
    assert saved.music_library_sort == "duration" and saved.music_library_sort_desc is True
    assert saved.music_playlists_sidebar_expanded is False
    assert saved.volume == 41 and saved.aspect == "fill" and saved.player_theme == "light"
    assert saved.hdr_force is True and saved.sub_font_size == 68.0
    assert saved.sub_border_size == 5.0 and saved.sub_pos == 94
    assert saved.auto_next is True and saved.resume_progress is True

    # 删除会话快照：没有“上次播放节点”时，音量/模式/排序/收纳仍凭偏好恢复
    session = vault.root / ".vault" / "music_session.json"
    if session.exists():
        session.unlink()
    win2 = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    fake2 = FakeEngine()
    win2.music_controller._engine_factory = lambda: fake2
    win2.show()
    _pump(qapp)
    try:
        ctrl2 = win2.music_controller
        ov2 = win2.music_overlay
        bar2 = win2.music_bar
        assert ctrl2.volume == 35 and ctrl2.muted is False
        assert ctrl2.play_mode == PLAY_MODE_REPEAT_ALL
        assert ov2._library_sort_key == "duration" and ov2._library_sort_desc is True
        assert ov2.library_sort_combo.currentData() == "duration" and ov2.btn_library_sort_order.text() == "↓"
        assert ov2._playlists_sidebar_expanded is False and ov2.playlist_list.isHidden()
        assert ov2.btn_playlists_toggle.toolTip() == "展开我的歌单列表"
        assert win2.play_music_item("mus_dock", ids[0]) is True
        _pump(qapp)
        assert fake2.loaded and abs(fake2.volume - 35.0) < 0.01 and fake2.muted is False
        bar2.btn_mute.click()  # 临时静音
        _pump(qapp)
        assert ctrl2.muted is True
    finally:
        win2.close()
        _pump(qapp)
    win3 = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    fake3 = FakeEngine()
    win3.music_controller._engine_factory = lambda: fake3
    win3.show()
    _pump(qapp)
    try:
        assert win3.music_controller.volume == 35 and not win3.music_controller.muted
        assert win3.play_music_item("mus_dock", ids[0]) is True
        _pump(qapp)
        assert abs(fake3.volume - 35.0) < 0.01 and fake3.muted is False
    finally:
        win3.close()
        _pump(qapp)


def test_playlist_context_menu_and_drag_reorder_local_and_online(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QAbstractItemView

    ids = _seed_album(vault)
    win, fake = _window(qapp, vault, tmp_path, monkeypatch)
    try:
        win.expand_music_overlay()
        _pump(qapp)
        ov = win.music_overlay
        ctrl = win.music_controller
        store = ov.playlist_store
        pl = store.create_playlist("通勤歌单")
        store.add_assets(pl["id"], [ids[0], ids[1], ids[2]])
        ov.show_page("playlists")
        ov._refresh_playlist_list(select_id=pl["id"])
        _pump(qapp)
        # 操作按钮已从工具栏隐藏/移到右键菜单；拖拽配置开启
        for btn in (
            ov.btn_play_playlist, ov.btn_add_songs, ov.btn_add_current,
            ov.btn_playlist_up, ov.btn_playlist_down, ov.btn_playlist_remove,
        ):
            assert not btn.isVisible()
        assert ov.lbl_playlist_hint.isVisible()
        assert "右键" in ov.lbl_playlist_hint.text() and "拖动" in ov.lbl_playlist_hint.text()
        table = ov.playlist_table
        assert table.dragEnabled() and table.acceptDrops()
        assert table.dragDropMode() == QAbstractItemView.DragDropMode.InternalMove
        assert table.showDropIndicator()
        table.selectRow(0)
        _pump(qapp)
        menu = ov._build_playlist_track_menu([0])
        labels = [a.text() for a in menu.actions() if not a.isSeparator()]
        assert labels == ["▶ 播放全部", "播放所选", "添加歌曲…", "添加当前播放", "从歌单移除"]
        acts = {a.text(): a for a in menu.actions() if not a.isSeparator()}
        acts["▶ 播放全部"].trigger()
        _pump(qapp)
        assert [t.title for t in ctrl.tracks] == ["夜航", "海风与霓虹", "凌晨三点的便利店"]
        # 右键「播放所选」
        table.selectRow(1)
        _pump(qapp)
        menu_sel = ov._build_playlist_track_menu([1])
        next(a for a in menu_sel.actions() if a.text() == "播放所选").trigger()
        _pump(qapp)
        assert len(ctrl.tracks) == 1 and ctrl.current_track.title == "海风与霓虹"
        # 右键「从歌单移除」只移除歌单，不删资料库
        table.selectRow(1)
        _pump(qapp)
        menu_rm = ov._build_playlist_track_menu([1])
        next(a for a in menu_rm.actions() if a.text() == "从歌单移除").trigger()
        _pump(qapp)
        assert store.get_playlist(pl["id"])["asset_ids"] == [ids[0], ids[2]]
        assert len(vault.catalog.list_items()) >= 1 and ov.playlist_table.rowCount() == 2
        # 拖拽重排本地歌单（把第 1 行拖到最后）
        table = ov.playlist_table
        table.selectRow(0)
        _pump(qapp)
        class _DropStub:
            def __init__(self, y: float):
                self.y = y

            def source(self):
                return table

            def position(self):
                return QPointF(20, self.y)

            def ignore(self):
                pass

        # 落点：最后一行下半部分 → 插入到末尾（真正走 dropEvent 位置计算）
        last_y = table.rowViewportPosition(1) + table.rowHeight(1) - 2
        table.dropEvent(_DropStub(float(last_y)))
        _pump(qapp)
        assert store.get_playlist(pl["id"])["asset_ids"] == [ids[2], ids[0]]
        assert table.item(0, 1).text().endswith("凌晨三点的便利店")
        assert "拖拽" in ov.lbl_status.text()
        # 再拖回顶部
        table.rows_reordered.emit([1], 0)
        _pump(qapp)
        assert store.get_playlist(pl["id"])["asset_ids"] == [ids[0], ids[2]]
        # 右键「添加当前播放」到新建空歌单
        current_title = ctrl.current_track.title
        p2 = store.create_playlist("当前播放收藏")
        ov._refresh_playlist_list(select_id=p2["id"])
        _pump(qapp)
        menu_add = ov._build_playlist_track_menu([])
        add_act = next(a for a in menu_add.actions() if a.text() == "添加当前播放")
        assert add_act.isEnabled()
        add_act.trigger()
        _pump(qapp)
        assert current_title == ctrl.current_track.title
        assert len(store.get_playlist(p2["id"])["asset_ids"]) == 1
        # 右键「添加歌曲…」保留（触发按钮/对话框入口存在且启用）
        add_songs = next(a for a in ov._build_playlist_track_menu([]).actions() if a.text() == "添加歌曲…")
        assert add_songs.isEnabled()
        # 在线导入歌单也支持拖拽重排 online_tracks
        online, _ = store.import_online_playlist(
            name="在线歌单", platform="netease", source_playlist_id="555",
            tracks=[
                {"platform": "netease", "id": "o1", "title": "在线一"},
                {"platform": "netease", "id": "o2", "title": "在线二"},
                {"platform": "netease", "id": "o3", "title": "在线三"},
            ],
        )
        ov._refresh_playlist_list(select_id=online["id"])
        _pump(qapp)
        assert ov.playlist_table.rowCount() == 3
        ov.playlist_table.rows_reordered.emit([0], 3)
        _pump(qapp)
        saved = store.find_online_playlist("netease", "555")
        assert [e["id"] for e in saved["online_tracks"]] == ["o2", "o3", "o1"]
        assert [ov.playlist_table.item(r, 1).text() for r in range(3)] == ["在线二", "在线三", "在线一"]
        assert "拖拽" in ov.lbl_status.text()
    finally:
        win.close()
        _pump(qapp)
