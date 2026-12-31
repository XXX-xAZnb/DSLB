"""0.45.0 视频播放器：子控件焦点下快捷键仍归播放器（↑/↓ 音量不误改倍速）+ 全屏控制条自动隐藏。"""
from __future__ import annotations

import hashlib

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from dslb.core.player_prefs import PlayerPrefs


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class _FakeMpv:
    def __init__(self):
        self.duration = 100_000
        self.pos = 0
        self.paused = True
        self.speed = 1.0
        self.volume = 100.0
        self.muted = False
        self.loads = []
        self.seeks = []

    def position_ms(self): return self.pos
    def duration_ms(self): return self.duration
    def seek_ms(self, ms): self.seeks.append(int(ms)); self.pos = int(ms)
    def eof_reached(self): return False
    def core_idle(self): return self.paused
    def is_playing(self): return not self.paused
    def is_paused(self): return self.paused
    def toggle_pause(self): self.paused = not self.paused
    def play(self): self.paused = False
    def pause(self): self.paused = True
    def stop(self): self.paused = True
    def terminate(self): pass
    def get_prop(self, name, default=None): return default
    def set_prop(self, *a, **k): return None
    def command(self, *a): return None
    def track_list(self, kind=None): return []
    def current_track_id(self, kind): return None
    def video_info(self): return {}
    def hdr_passthrough(self): return False
    def set_speed(self, value): self.speed = float(value)
    def set_volume(self, value): self.volume = float(value)
    def set_muted(self, value): self.muted = bool(value)
    def apply_hdr_mode(self, value): pass
    def set_aspect_mode(self, value): pass
    def apply_subtitle_style(self, *a): pass
    def set_equalizer(self, *a): pass
    def load(self, path, autoplay=False):
        self.loads.append(str(path))
        if autoplay:
            self.paused = False


def _make_dialog(qapp, vault):
    from dslb.ui.media_player_dialog import MediaPlayerDialog

    c = vault.catalog
    iid = "ux_video_item"
    if c.get_item(iid) is None:
        c.create_item("anime", "UX 播放器测试", item_id=iid)
    for i, name in enumerate(("01.mp4", "02.mp4", "03.mp4")):
        rel = f"library/anime/{iid}/{name}"
        p = vault.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
        c.add_asset(
            iid, role="main" if i == 0 else "other", kind="video", rel_path=rel,
            original_name=name, format="mp4", size=p.stat().st_size,
            sha256=hashlib.sha256(rel.encode()).hexdigest(), meta={},
        )
    dlg = MediaPlayerDialog(c, vault.root, iid, auto_play=False, prefs=PlayerPrefs())
    fake = _FakeMpv()
    dlg._backend = "mpv"
    dlg._mpv = fake
    dlg._asset_loaded = True
    dlg.resize(1000, 680)
    dlg.show()
    qapp.processEvents()
    return dlg, fake


def _close_dialog(dlg, qapp):
    try:
        dlg._mpv = None
        dlg._quitting = True
        dlg.close()
        qapp.processEvents()
    except Exception:
        pass


def _mouse_move(widget, x=10, y=10):
    local = QPointF(float(x), float(y))
    glob = QPointF(widget.mapToGlobal(QPoint(int(x), int(y))))
    ev = QMouseEvent(
        QEvent.Type.MouseMove, local, glob, Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, ev)


def test_player_child_controls_never_take_keyboard_focus(qapp, vault):
    dlg, _fake = _make_dialog(qapp, vault)
    try:
        assert dlg.focusPolicy() == Qt.FocusPolicy.StrongFocus
        for w in (
            dlg.btn_prev, dlg.btn_play, dlg.btn_next, dlg.btn_mute, dlg.btn_playlist,
            dlg.speed_combo, dlg.btn_hdr, dlg.btn_sub, dlg.btn_audio, dlg.btn_aspect,
            dlg.btn_settings, dlg.btn_fullscreen, dlg.playlist, dlg.volume, dlg.seek,
            dlg.video_widget, dlg.stage,
        ):
            assert w.focusPolicy() == Qt.FocusPolicy.NoFocus, w
    finally:
        _close_dialog(dlg, qapp)


def test_arrow_and_other_shortcuts_work_when_child_widget_has_key_events(qapp, vault):
    from PySide6.QtTest import QTest

    dlg, fake = _make_dialog(qapp, vault)
    try:
        speed0 = dlg.speed_combo.currentIndex()
        assert dlg.speed_combo.currentData() == 1.0
        vol0 = dlg.volume.value()

        # 焦点/按键落在倍速下拉框：↑/↓ 必须调音量而不是切换倍速（用户反馈的核心场景）
        QTest.keyClick(dlg.speed_combo, Qt.Key.Key_Up)
        qapp.processEvents()
        assert dlg.volume.value() == min(100, vol0 + 5)
        assert fake.volume == float(dlg.volume.value())
        assert dlg.speed_combo.currentIndex() == speed0 and fake.speed == 1.0
        QTest.keyClick(dlg.speed_combo, Qt.Key.Key_Down)
        qapp.processEvents()
        assert dlg.volume.value() == vol0
        assert dlg.speed_combo.currentIndex() == speed0 and fake.speed == 1.0

        # 点下一项按钮获得焦点、切到下一集后，↑/↓ 仍是音量，倍速不变
        QTest.mouseClick(dlg.btn_next, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert dlg._index == 1
        assert len(fake.loads) == 1
        vol1 = dlg.volume.value()
        QTest.keyClick(dlg.btn_next, Qt.Key.Key_Up)
        QTest.keyClick(dlg.btn_next, Qt.Key.Key_Up)
        qapp.processEvents()
        assert dlg.volume.value() == min(100, vol1 + 10)
        assert dlg.speed_combo.currentIndex() == speed0 and fake.speed == 1.0

        # 焦点在播放列表行上：↑/↓ 不再移动列表选中行，只改音量
        row_before = dlg.playlist.currentRow()
        vol2 = dlg.volume.value()
        QTest.keyClick(dlg.playlist, Qt.Key.Key_Down)
        qapp.processEvents()
        assert dlg.volume.value() == max(0, vol2 - 5)
        assert dlg.playlist.currentRow() == row_before

        # [ / ] 仍是倍速控制（无论事件落到按钮还是速度框上），不改变音量
        vol3 = dlg.volume.value()
        QTest.keyClick(dlg.btn_next, Qt.Key.Key_BracketRight)
        qapp.processEvents()
        assert dlg.speed_combo.currentIndex() == speed0 + 1
        assert fake.speed == dlg.speed_combo.currentData() == 1.25
        QTest.keyClick(dlg.speed_combo, Qt.Key.Key_BracketLeft)
        qapp.processEvents()
        assert dlg.speed_combo.currentIndex() == speed0 and fake.speed == 1.0
        assert dlg.volume.value() == vol3

        # 空格/PageDown/左右方向键事件落在子控件上仍由播放器处理
        fake.paused = True
        QTest.keyClick(dlg.btn_prev, Qt.Key.Key_Space)
        qapp.processEvents()
        assert fake.paused is False
        QTest.keyClick(dlg.btn_prev, Qt.Key.Key_Right)
        qapp.processEvents()
        assert fake.pos == 5000 and fake.seeks == [5000]
        QTest.keyClick(dlg.speed_combo, Qt.Key.Key_PageDown)
        qapp.processEvents()
        assert dlg._index == 2
        assert dlg.speed_combo.currentIndex() == speed0 and fake.speed == 1.0

        # 带 Ctrl 的组合键不拦截（留给系统/控件默认行为），音量与倍速都不变
        vol4 = dlg.volume.value()
        QTest.keyClick(dlg.btn_next, Qt.Key.Key_Up, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert dlg.volume.value() == vol4 and dlg.speed_combo.currentIndex() == speed0
    finally:
        _close_dialog(dlg, qapp)


def test_popup_open_leaves_arrow_keys_to_combo(qapp, vault, monkeypatch):
    from PySide6.QtTest import QTest

    dlg, _fake = _make_dialog(qapp, vault)
    try:
        vol0 = dlg.volume.value()
        speed0 = dlg.speed_combo.currentIndex()
        # 模拟速度下拉列表/菜单已弹出：此时方向键应由弹出界面自己消费，不能抢去调音量
        monkeypatch.setattr(dlg, "_is_popup_open", lambda: True)
        QTest.keyClick(dlg.speed_combo, Qt.Key.Key_Up)
        qapp.processEvents()
        assert dlg.volume.value() == vol0
        assert dlg.speed_combo.currentIndex() != speed0
    finally:
        _close_dialog(dlg, qapp)


def test_fullscreen_hidden_by_default_revealed_only_at_bottom_edge_with_slide_animation(qapp, vault):
    from PySide6.QtTest import QTest
    from dslb.ui.player_theme import PLAYER_DARK, PLAYER_LIGHT, build_player_qss

    # 新主题 token/QSS：覆盖横条为上下渐变、内部原控件条透明化（更接近网页播放器底边条）
    assert "fullscreen_bar_top" in PLAYER_DARK and "fullscreen_bar_bottom" in PLAYER_DARK
    assert "fullscreen_bar_top" in PLAYER_LIGHT and "fullscreen_bar_bottom" in PLAYER_LIGHT
    qss = build_player_qss("dark")
    assert "QFrame#playerFullscreenBar" in qss and "qlineargradient" in qss

    dlg, fake = _make_dialog(qapp, vault)
    try:
        assert dlg._hide_timer.interval() == 500
        assert dlg._FULLSCREEN_BAR_ALPHA == 170
        assert "QSlider#playerSeek { min-height: 16px; }" in qss
        fake.paused = False
        dlg._set_play_visual(True)
        dlg._toggle_fullscreen()
        qapp.processEvents()
        QTest.qWait(80)
        qapp.processEvents()
        assert dlg.isFullScreen()
        bar = dlg._fullscreen_bar
        assert bar is not None and dlg.controls.parentWidget() is bar
        # 进入全屏默认隐藏横条；只有鼠标到达底边热区才显示
        assert dlg._fullscreen_controls_hidden is True
        assert bar.isVisible() is False and dlg.controls.isVisible() is False and dlg.status.isVisible() is False
        stage_size = dlg.stage.size()
        video_size = dlg.video_widget.size()
        # 鼠标在画面中部移动、暂停/继续：都不会唤出横条
        _mouse_move(dlg.video_widget, 100, 80)
        qapp.processEvents()
        QTest.qWait(120)
        qapp.processEvents()
        assert dlg._fullscreen_controls_hidden is True and bar.isVisible() is False
        fake.paused = True
        dlg._set_play_visual(False)
        qapp.processEvents()
        assert dlg._fullscreen_controls_hidden is True and bar.isVisible() is False
        fake.paused = False
        dlg._set_play_visual(True)
        qapp.processEvents()
        assert dlg._fullscreen_controls_hidden is True and bar.isVisible() is False
        # 键盘调音量只出 OSD，不拉出底部面板
        vol0 = dlg.volume.value()
        QTest.keyClick(dlg.speed_combo, Qt.Key.Key_Up)
        qapp.processEvents()
        assert dlg.volume.value() == min(100, vol0 + 5)
        assert dlg._fullscreen_controls_hidden is True and bar.isVisible() is False
        assert dlg.stage.size() == stage_size and dlg.video_widget.size() == video_size

        # 鼠标移到底边热区：横条上滑出现（有动画）
        _mouse_move(dlg.video_widget, 220, dlg.video_widget.height() - 8)
        qapp.processEvents()
        assert bar.isVisible() is True
        y_start = bar.y()
        QTest.qWait(230)
        qapp.processEvents()
        visible_y = dlg.stage.height() - bar.height()
        assert y_start > visible_y and bar.y() == visible_y
        assert dlg.controls.isVisible() and dlg.status.isVisible() is False  # 全屏条精简：状态行不参与
        assert bar.height() <= 62  # 更薄：隐藏次要按钮/状态行并压缩内边距后约为 55px
        for name in dlg._FULLSCREEN_HIDDEN_BUTTONS:
            assert getattr(dlg, name).isVisible() is False, name
        for w in (dlg.btn_prev, dlg.btn_play, dlg.btn_next, dlg.btn_mute, dlg.volume, dlg.seek, dlg.speed_combo, dlg.btn_fullscreen):
            assert w.isVisible() is True, w
        assert dlg._fullscreen_controls_hidden is False
        assert dlg._hide_timer.isActive() is False  # 指针停在横条/热区上，不启动隐藏计时
        geo = bar.geometry()
        assert geo.x() == 0 and geo.width() == dlg.stage.width() and geo.y() + geo.height() == dlg.stage.height()
        # 覆盖横条不占布局：尺寸始终不变
        assert dlg.stage.size() == stage_size and dlg.video_widget.size() == video_size
        # 指针停在横条上超过隐藏阈值：仍然保持显示
        QTest.qWait(750)
        qapp.processEvents()
        assert bar.isVisible() and dlg.controls.isVisible() and dlg.status.isVisible() is False
        # 鼠标离开横条回到画面中部：500ms 后开始下滑，动画结束隐藏横条并隐藏光标
        _mouse_move(dlg.video_widget, 220, 80)
        qapp.processEvents()
        assert dlg._hide_timer.isActive() is True and bar.isVisible() is True
        assert dlg._hide_timer.remainingTime() <= 500
        QTest.qWait(560)
        qapp.processEvents()
        assert dlg._fullscreen_controls_hidden is True
        QTest.qWait(230)
        qapp.processEvents()
        assert bar.isVisible() is False and dlg.controls.isVisible() is False and dlg.status.isVisible() is False
        assert dlg.cursor().shape() == Qt.CursorShape.BlankCursor
        assert dlg.stage.size() == stage_size and dlg.video_widget.size() == video_size
        # 鼠标再在中间动：只是恢复光标显示，不唤出横条，也不重新计时？保持隐藏即可
        _mouse_move(dlg.video_widget, 150, 90)
        qapp.processEvents()
        assert dlg._fullscreen_controls_hidden is True and bar.isVisible() is False
        # 退出全屏：删除覆盖横条、控件回原布局并恢复可见、停表
        dlg._toggle_fullscreen()
        qapp.processEvents()
        assert dlg.isFullScreen() is False
        assert dlg._fullscreen_bar is None and dlg.controls.parentWidget() is not dlg.stage
        assert dlg.controls.isVisible() and dlg.status.isVisible()
        for name in dlg._FULLSCREEN_HIDDEN_BUTTONS:
            assert getattr(dlg, name).isVisible() is True, name
        assert dlg.btn_prev.width() == 28 and dlg.btn_play.width() == 32 and dlg.seek.height() == 16
        assert dlg._hide_timer.isActive() is False
        assert dlg.cursor().shape() != Qt.CursorShape.BlankCursor
    finally:
        _close_dialog(dlg, qapp)


def test_fullscreen_bar_hover_pause_seek_popup_and_poll_do_not_break_edge_behavior(qapp, vault, monkeypatch):
    from PySide6.QtTest import QTest

    dlg, fake = _make_dialog(qapp, vault)
    try:
        fake.paused = False
        dlg._set_play_visual(True)
        dlg._toggle_fullscreen()
        qapp.processEvents()
        QTest.qWait(80)
        qapp.processEvents()
        bar = dlg._fullscreen_bar
        stage_size = dlg.stage.size()
        video_size = dlg.video_widget.size()

        def reveal():
            _mouse_move(dlg.video_widget, 200, dlg.video_widget.height() - 6)
            qapp.processEvents()
            QTest.qWait(230)
            qapp.processEvents()
            assert bar.isVisible() and dlg.controls.isVisible() and dlg._fullscreen_controls_hidden is False

        # 1) 指针在控制条内部（不是画面/舞台）：视为悬停，不启动隐藏计时，长时间保持显示
        reveal()
        _mouse_move(dlg.controls, 60, 20)
        qapp.processEvents()
        assert dlg._fullscreen_pointer_over_bar is True
        assert dlg._hide_timer.isActive() is False
        QTest.qWait(750)
        qapp.processEvents()
        assert bar.isVisible() and dlg.controls.isVisible()

        # 2) 模拟 mpv 100ms 轮询：状态不变时不能把显示/隐藏或计时弄坏
        for _ in range(6):
            dlg._poll_tick()
            qapp.processEvents()
            assert bar.isVisible() and dlg.controls.isVisible()
        assert dlg._hide_timer.isActive() is False

        # 3) 拖动进度条期间：即使鼠标指出横条、计时到点也不收起
        dlg._seeking = True
        _mouse_move(dlg.video_widget, 100, 80)
        qapp.processEvents()
        assert dlg._hide_timer.isActive() is False
        dlg._maybe_hide_fullscreen_controls()
        assert bar.isVisible() and dlg.controls.isVisible()
        QTest.qWait(650)
        qapp.processEvents()
        assert bar.isVisible() and dlg.controls.isVisible()
        dlg._seeking = False
        _mouse_move(dlg.video_widget, 100, 80)
        qapp.processEvents()
        assert dlg._hide_timer.isActive() is True

        # 4) 下拉/设置/右键菜单打开期间到点不隐藏，关闭后下一轮超时才收起
        QTest.qWait(560)
        qapp.processEvents()
        assert dlg._fullscreen_controls_hidden is True
        QTest.qWait(230)
        qapp.processEvents()
        assert bar.isVisible() is False
        reveal()
        monkeypatch.setattr(dlg, "_is_popup_open", lambda: True)
        _mouse_move(dlg.video_widget, 100, 80)
        qapp.processEvents()
        # popup 打开时鼠标离开横条不启动计时；直接触发超时回调也应重排计时且不隐藏
        dlg._maybe_hide_fullscreen_controls()
        assert bar.isVisible() and dlg._hide_timer.isActive() is True
        QTest.qWait(750)
        qapp.processEvents()
        assert bar.isVisible() and dlg.controls.isVisible()
        monkeypatch.setattr(dlg, "_is_popup_open", lambda: False)
        QTest.qWait(750)
        qapp.processEvents()
        assert dlg._fullscreen_controls_hidden is True and bar.isVisible() is False

        # 5) 暂停不自动唤出横条；显示中的横条在鼠标离开后（即使暂停）也会收起
        fake.paused = True
        dlg._set_play_visual(False)
        qapp.processEvents()
        QTest.qWait(220)
        qapp.processEvents()
        assert bar.isVisible() is False and dlg._fullscreen_controls_hidden is True
        reveal()
        _mouse_move(dlg.controls, 60, 20)
        qapp.processEvents()
        QTest.qWait(700)
        qapp.processEvents()
        assert bar.isVisible() and dlg.controls.isVisible()  # 鼠标还在横条上
        _mouse_move(dlg.video_widget, 100, 80)
        qapp.processEvents()
        assert dlg._hide_timer.isActive() is True
        QTest.qWait(850)
        qapp.processEvents()
        assert dlg._fullscreen_controls_hidden is True and bar.isVisible() is False
        # 播放/暂停状态切换本身不再自动显示横条（只由底边鼠标热区唤出）
        fake.paused = False
        dlg._set_play_visual(True)
        qapp.processEvents()
        assert bar.isVisible() is False and dlg._fullscreen_controls_hidden is True
        assert dlg.stage.size() == stage_size and dlg.video_widget.size() == video_size
    finally:
        _close_dialog(dlg, qapp)
