"""播放器小设置：偏好持久化、设置面板信号、应用到播放器（续播/自动下一项/实时样式）。"""
from __future__ import annotations

import io
import hashlib
import wave
from pathlib import Path

import pytest
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication

from dslb.core import player_prefs as pp
from dslb.core.player_prefs import PlayerPrefs
from dslb.ui.player_settings_popup import PlayerSettingsPopup


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _add_wav(vault, item_id, title, name):
    vault.catalog.create_item("music", title, item_id=item_id)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x00\x00" * 1600)
    data = buf.getvalue()
    rel = f"library/music/{item_id}/{name}"
    p = vault.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    vault.catalog.add_asset(item_id, role="main", kind="audio", rel_path=rel, original_name=name,
                            format="wav", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={})


def test_player_prefs_roundtrip_and_invalid_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    path = pp.player_prefs_file()
    assert path == tmp_path / "home" / "player.json"
    assert pp.load_player_prefs() == PlayerPrefs()
    assert PlayerPrefs().player_theme == "dark"
    custom = PlayerPrefs(
        hdr_force=True, aspect="fill", sub_font_size=68.0, sub_border_size=5.0,
        sub_pos=94, auto_next=False, resume_progress=False, player_theme="light",
    )
    pp.save_player_prefs(custom)
    assert path.exists()
    assert pp.load_player_prefs() == custom
    # 损坏文件 → 安全回退默认
    path.write_text("{not json", encoding="utf-8")
    assert pp.load_player_prefs() == PlayerPrefs()
    # 字段非法只回退该字段，合法字段保留
    path.write_text('{"aspect":"stretch","sub_font_size":999,"sub_pos":50,"auto_next":false,"hdr_force":"yes","resume_progress":false,"player_theme":"neon"}', encoding="utf-8")
    loaded = pp.load_player_prefs()
    assert loaded.aspect == "fit" and loaded.sub_font_size == 55.0 and loaded.sub_pos == 100
    assert loaded.hdr_force is False and loaded.auto_next is False and loaded.resume_progress is False
    assert loaded.player_theme == "dark"  # 非法主题回退到默认深色


def test_player_settings_popup_emits_changes_and_reset(qapp):
    popup = PlayerSettingsPopup(PlayerPrefs(), mpv_supported=True)
    changes = []
    popup.prefs_changed.connect(lambda p: changes.append(p))
    try:
        assert popup.theme_mode == "dark" and popup.combo_theme.currentData() == "dark"
        assert popup.combo_theme.count() == 2
        popup.combo_theme.setCurrentIndex(popup.combo_theme.findData("light"))
        assert popup.theme_mode == "light" and changes[-1].player_theme == "light"
        assert "#FFFFFF" in popup.styleSheet() and "#0B1424" in popup.styleSheet()
        popup.combo_theme.setCurrentIndex(popup.combo_theme.findData("dark"))
        assert popup.theme_mode == "dark" and changes[-1].player_theme == "dark"
        popup.combo_sub_size.setCurrentIndex(popup.combo_sub_size.findData(68.0))
        assert changes[-1].sub_font_size == 68.0
        popup.combo_sub_border.setCurrentIndex(popup.combo_sub_border.findData(5.0))
        popup.combo_sub_pos.setCurrentIndex(popup.combo_sub_pos.findData(94))
        popup.combo_hdr.setCurrentIndex(popup.combo_hdr.findData(True))
        popup.combo_aspect.setCurrentIndex(popup.combo_aspect.findData("fill"))
        assert changes[-1].sub_border_size == 5.0 and changes[-1].sub_pos == 94
        assert changes[-1].hdr_force is True and changes[-1].aspect == "fill"
        popup.toggle_auto_next.setChecked(False)
        assert popup.toggle_auto_next.text() == "关" and changes[-1].auto_next is False
        popup.toggle_resume.setChecked(False)
        assert changes[-1].resume_progress is False
        popup.btn_reset.click()
        assert changes[-1] == PlayerPrefs()
        assert popup.combo_theme.currentData() == "dark" and popup.theme_mode == "dark"
        assert popup.combo_sub_size.currentData() == 55.0 and popup.toggle_auto_next.text() == "开"
        assert popup.combo_hdr.isEnabled() and popup.combo_sub_size.isEnabled()
        assert not popup.sub_hint.isVisible()
    finally:
        popup.close()

    fallback = PlayerSettingsPopup(PlayerPrefs(hdr_force=True, aspect="fill"), mpv_supported=False)
    try:
        assert not fallback.combo_hdr.isEnabled() and not fallback.combo_aspect.isEnabled()
        assert not fallback.combo_sub_size.isEnabled() and not fallback.combo_sub_border.isEnabled()
        assert fallback.toggle_auto_next.isEnabled() and fallback.toggle_resume.isEnabled()
        assert not fallback.sub_hint.isHidden() and "libmpv" in fallback.sub_hint.text()
    finally:
        fallback.close()


def test_dialog_applies_prefs_and_settings_button_persists(qapp, vault, monkeypatch, tmp_path):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.ui.media_player_dialog import MediaPlayerDialog

    _add_wav(vault, "mus_pref001", "偏好测试", "01.wav")
    aid = int(vault.catalog.list_assets("mus_pref001")[0]["id"])
    vault.catalog.save_progress("mus_pref001", aid, position=12.0, total=60.0, percent=20.0)
    prefs = PlayerPrefs(
        hdr_force=True, aspect="fill", sub_font_size=68.0, sub_border_size=5.0,
        sub_pos=94, auto_next=False, resume_progress=False, player_theme="light",
    )
    dlg = MediaPlayerDialog(vault.catalog, vault.root, "mus_pref001", auto_play=False, prefs=prefs)
    try:
        assert dlg.prefs == prefs
        assert dlg._player_theme == "light" and dlg._player_backdrop._mode == "light"
        assert "#FFFFFF" in dlg.styleSheet() and "#EDF2F9" in dlg.styleSheet()
        # 续播已关闭：即使库里有 12s 进度也不设置待恢复
        assert dlg._pending_resume_ms == 0
        assert dlg._aspect_mode == "fill" and not dlg.btn_aspect.isEnabled()
        assert dlg.btn_aspect.icon().isNull() is False
        # Qt 回退禁用 HDR 按钮且不显示选中
        assert not dlg.btn_hdr.isEnabled() and not dlg.btn_hdr.isChecked()
        # 自动下一项关闭：EndOfMedia 不切到下一项
        dlg._on_media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)
        assert dlg._index == 0 and "播放完成" in dlg.status.text()
        # 齿轮打开小设置面板，修改后即时保存到 player.json
        assert dlg.btn_settings.toolTip().startswith("播放器设置")
        dlg._open_settings()
        qapp.processEvents()
        popup = dlg._settings_popup
        assert popup is not None and popup.isVisible()
        assert popup.theme_mode == "light" and popup.combo_theme.currentData() == "light"
        popup.toggle_auto_next.setChecked(True)
        qapp.processEvents()
        assert dlg.prefs.auto_next is True
        saved = pp.load_player_prefs()
        assert saved.auto_next is True and saved.player_theme == "light"
        popup.toggle_resume.setChecked(True)
        qapp.processEvents()
        assert pp.load_player_prefs().resume_progress is True
        # 设置面板内切到深色：播放器窗口/等高线/OSD/设置面板即时同步，并写入 player.json
        popup.combo_theme.setCurrentIndex(popup.combo_theme.findData("dark"))
        qapp.processEvents()
        assert dlg.prefs.player_theme == "dark" and popup.theme_mode == "dark"
        assert dlg._player_theme == "dark" and dlg._player_backdrop._mode == "dark"
        assert dlg.osd._osd_theme["mode"] == "dark"
        assert "#0D0E10" in dlg.styleSheet() and "#0D0E10" in popup.styleSheet()
        assert pp.load_player_prefs().player_theme == "dark"
        popup.combo_theme.setCurrentIndex(popup.combo_theme.findData("light"))
        qapp.processEvents()
        assert dlg._player_theme == "light" and dlg._player_backdrop._mode == "light"
        assert popup.theme_mode == "light" and pp.load_player_prefs().player_theme == "light"
        popup.close()
        qapp.processEvents()
        assert dlg._settings_popup is None
        # 最小窗口宽度下，齿轮/全屏按钮仍在控制条内
        dlg.resize(860, 560)
        qapp.processEvents()
        assert dlg.btn_settings.geometry().right() <= dlg.controls.width()
        assert dlg.btn_fullscreen.geometry().right() <= dlg.controls.width()
    finally:
        dlg.done(0)
        qapp.processEvents()


def test_playback_comfort_prefs_roundtrip_merge_and_reset(tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    path = pp.player_prefs_file()
    pp.save_player_prefs(PlayerPrefs())
    assert pp.load_player_prefs().volume == 80 and pp.load_player_prefs().music_volume == 80
    custom = PlayerPrefs(
        volume=37, music_volume=62, video_speed=1.25, music_play_mode="repeat_one",
        music_playlists_sidebar_expanded=False, music_library_sort="duration",
        music_library_sort_desc=True, eq_enabled=True, eq_preset="rock",
        eq_gains=tuple(float(v) for v in pp.EQ_PRESETS["rock"]),
    )
    pp.save_player_prefs(custom)
    assert pp.load_player_prefs() == custom
    # 非法字段各自回退/归一化，不影响合法字段
    bad = pp.normalize_player_prefs({
        "volume": "loud", "music_volume": 250, "video_speed": -2, "music_play_mode": "loop",
        "music_playlists_sidebar_expanded": "no", "music_library_sort": "bitrate",
        "music_library_sort_desc": 1, "eq_preset": "rock",
    })
    assert bad.volume == 80 and bad.music_volume == 100 and bad.video_speed == 1.0
    assert bad.music_play_mode == "order" and bad.music_playlists_sidebar_expanded is True
    assert bad.music_library_sort == "default" and bad.music_library_sort_desc is False
    low = pp.normalize_player_prefs({"volume": -10, "music_volume": 0.4, "video_speed": 1.5})
    assert low.volume == 0 and low.music_volume == 0 and low.video_speed == 1.5

    # 字段级合并：旧快照/另一个窗口只更新自己负责的字段，不能把音乐 EQ 等其他设置写回默认
    pp.save_player_prefs(PlayerPrefs(
        aspect="fill", eq_enabled=True, eq_preset="vocal",
        eq_gains=tuple(float(v) for v in pp.EQ_PRESETS["vocal"]), music_volume=55,
    ))
    pp.update_player_prefs({"volume": 24})
    pp.update_player_prefs({"video_speed": 2.0, "player_theme": "light"})
    pp.update_player_prefs({"music_volume": 33})
    got = pp.load_player_prefs()
    assert got.volume == 24 and got.video_speed == 2.0 and got.player_theme == "light"
    assert got.music_volume == 33 and got.aspect == "fill"
    assert got.eq_enabled is True and got.eq_preset == "vocal" and got.eq_gains == pp.EQ_PRESETS["vocal"]
    # 视频设置面板恢复默认：只重置面板里的字段，保留音量/速度/音乐字段
    reset = pp.with_video_defaults_reset(got)
    assert reset.aspect == "fit" and reset.player_theme == "dark" and reset.hdr_force is False
    assert reset.volume == 24 and reset.video_speed == 2.0 and reset.music_volume == 33
    assert reset.eq_enabled is True and reset.eq_preset == "vocal"


def test_player_settings_popup_preserves_music_and_volume_prefs(qapp):
    base = PlayerPrefs(
        volume=24, music_volume=33, video_speed=1.5, music_play_mode="shuffle",
        music_playlists_sidebar_expanded=False, music_library_sort="title",
        music_library_sort_desc=True, eq_enabled=True, eq_preset="vocal",
        eq_gains=tuple(float(v) for v in pp.EQ_PRESETS["vocal"]),
        aspect="fill", player_theme="light", auto_next=False, sub_font_size=68.0,
    )
    popup = PlayerSettingsPopup(base, mpv_supported=True)
    changes = []
    popup.prefs_changed.connect(lambda p: changes.append(p))
    try:
        popup.toggle_resume.setChecked(False)
        changed = changes[-1]
        assert changed.resume_progress is False and changed.auto_next is False
        assert changed.eq_enabled is True and changed.eq_preset == "vocal"
        assert changed.volume == 24 and changed.music_volume == 33 and changed.video_speed == 1.5
        assert changed.music_play_mode == "shuffle" and changed.music_playlists_sidebar_expanded is False
        assert changed.music_library_sort == "title" and changed.music_library_sort_desc is True
        assert changed.aspect == "fill" and changed.player_theme == "light"
        popup.btn_reset.click()
        reset = changes[-1]
        assert reset == pp.with_video_defaults_reset(base)
        assert reset.auto_next is True and reset.resume_progress is True and reset.aspect == "fit"
        assert reset.player_theme == "dark" and reset.sub_font_size == 55.0
        assert reset.eq_enabled is True and reset.eq_gains == base.eq_gains
        assert reset.volume == 24 and reset.music_volume == 33 and reset.video_speed == 1.5
        assert reset.music_play_mode == "shuffle" and reset.music_playlists_sidebar_expanded is False
    finally:
        popup.close()


def test_video_volume_and_speed_persist_across_dialogs_and_keep_music_prefs(qapp, vault, tmp_path, monkeypatch):
    from dataclasses import replace

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    _add_wav(vault, "mus_volume001", "音量测试", "01.wav")
    from dslb.ui.media_player_dialog import MediaPlayerDialog

    base = PlayerPrefs(
        music_volume=55, eq_enabled=True, eq_preset="vocal",
        eq_gains=tuple(float(v) for v in pp.EQ_PRESETS["vocal"]),
        aspect="fill", player_theme="light", sub_font_size=68.0, auto_next=False,
    )
    pp.save_player_prefs(base)
    dlg = MediaPlayerDialog(vault.catalog, vault.root, "mus_volume001", auto_play=False, prefs=pp.load_player_prefs())
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.volume.value() == 80 and dlg.speed_combo.currentData() == 1.0
        dlg.volume.setValue(37)
        qapp.processEvents()
        dlg.btn_mute.setChecked(True)  # 静音临时状态：应原样落盘？不写 muted 字段，但音量必须保留
        dlg.speed_combo.setCurrentIndex(dlg.speed_combo.findData(1.5))
        qapp.processEvents()
        saved = pp.load_player_prefs()
        assert saved.volume == 37 and saved.video_speed == 1.5
        assert saved.music_volume == 55 and saved.eq_enabled is True and saved.eq_preset == "vocal"
        assert saved.eq_gains == base.eq_gains and saved.aspect == "fill" and saved.player_theme == "light"
        assert saved.sub_font_size == 68.0 and saved.auto_next is False
    finally:
        dlg.done(0)
        qapp.processEvents()
    saved = pp.load_player_prefs()
    assert saved.volume == 37 and saved.video_speed == 1.5

    dlg2 = MediaPlayerDialog(vault.catalog, vault.root, "mus_volume001", auto_play=False, prefs=pp.load_player_prefs())
    dlg2.show()
    qapp.processEvents()
    try:
        assert dlg2.volume.value() == 37 and dlg2.speed_combo.currentData() == 1.5
        assert not dlg2.btn_mute.isChecked()  # 新会话从取消静音开始，但沿用上次音量
        # 通过设置面板应用改动后，其他音乐/音量字段仍保留
        dlg2._apply_prefs(replace(dlg2.prefs, aspect="fit", auto_next=True, player_theme="dark"))
        qapp.processEvents()
        saved2 = pp.load_player_prefs()
        assert saved2.aspect == "fit" and saved2.auto_next is True and saved2.player_theme == "dark"
        assert saved2.volume == 37 and saved2.video_speed == 1.5
        assert saved2.music_volume == 55 and saved2.eq_enabled is True and saved2.eq_preset == "vocal"
        assert saved2.eq_gains == base.eq_gains
    finally:
        dlg2.done(0)
        qapp.processEvents()
