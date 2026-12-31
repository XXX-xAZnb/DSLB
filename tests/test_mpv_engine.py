"""libmpv 内核接入（vendor DLL 加载、HDR/硬件解码选项、后端选择）测试。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from dslb.core import mpv_engine as me


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def test_vendor_libmpv_present_and_loads():
    dll = me.libmpv_path()
    assert dll.is_file() and dll.stat().st_size > 50_000_000
    assert me.mpv_available(), me.mpv_import_error()
    mod = me._load_mpv_module()
    assert mod is not None


def test_libmpv_core_options_and_hdr_properties():
    if not me.mpv_available():
        pytest.skip("libmpv not installed")
    mod = me._load_mpv_module()
    m = mod.MPV(config=False, terminal=False, input_default_bindings=False, input_vo_keyboard=False,
                osc=False, ytdl=False, vo="null", ao="null", hwdec="auto-safe")
    try:
        assert "mpv" in str(m.mpv_version)
        assert m._get_property("hwdec") in ("auto-safe", ["auto-safe"])
        # HDR 直通与自动映射相关选项均可设置（真实输出由 gpu-next/d3d11 在真窗口提供）
        for name, value in (
            ("target-colorspace-hint", "yes"), ("target-trc", "pq"), ("target-prim", "bt.2020"),
            ("target-peak", "10000"), ("tone-mapping", "bt.2390"), ("hdr-compute-peak", "no"),
            ("d3d11-output-format", "auto"), ("hwdec", "auto-safe"),
        ):
            m._set_property(name, value)
        assert str(m._get_property("target-trc")).lower() == "pq"
        assert str(m._get_property("target-prim")).lower() == "bt.2020"
        assert str(m._get_property("tone-mapping")).lower() == "bt.2390"
        assert bool(m._get_property("hdr-compute-peak")) is False
        m._set_property("target-trc", "auto")
        m._set_property("target-prim", "auto")
    finally:
        me.close_mpv_safely(m)


def test_mpv_engine_hdr_mode_switch_records_properties():
    calls = {}
    class FakeMpv:
        def __init__(self):
            self._hdr = None
        def _set_property(self, name, value):
            calls.setdefault(name, []).append(value)
    eng = me.MpvEngine.__new__(me.MpvEngine)
    eng._terminated = False
    eng._errors = []
    eng._hdr_passthrough = False
    eng._mpv = FakeMpv()
    eng.apply_hdr_mode(True)
    assert eng.hdr_passthrough() is True
    assert calls["target-colorspace-hint"][-1] == "yes"
    assert calls["target-trc"][-1] == "pq"
    assert calls["target-prim"][-1] == "bt.2020"
    assert calls["target-peak"][-1] == "10000"
    eng.apply_hdr_mode(False)
    assert eng.hdr_passthrough() is False
    assert calls["target-colorspace-hint"][-1] == "auto"
    assert calls["target-trc"][-1] == "auto"
    assert calls["tone-mapping"][-1] == "bt.2390"


def test_mpv_engine_track_subtitle_aspect_commands(tmp_path):
    """播放器核心命令：字幕/音轨切换、外挂字幕、画面比例（截图功能已按用户要求移除）。"""
    class FakeMpv:
        handle = object()
        def __init__(self):
            self.props = {}
            self.cmds = []
            self._vals = {"track-list": [
                {"id": 1, "type": "audio", "codec": "aac", "lang": "ja", "title": "日语", "selected": True},
                {"id": 2, "type": "audio", "codec": "flac", "lang": "zh", "title": "国语"},
                {"id": 1, "type": "sub", "codec": "ass", "lang": "zh", "title": "中文字幕", "external": False},
                {"id": 2, "type": "sub", "codec": "subrip", "title": "外挂字幕", "external": True},
            ], "sid": 1, "aid": 1}
        def _set_property(self, k, v):
            self.props[k] = v
            self._vals[k] = v
        def _get_property(self, k):
            return self._vals.get(k)
        def command(self, *args):
            self.cmds.append(args)

    eng = me.MpvEngine.__new__(me.MpvEngine)
    eng._terminated = False
    eng._errors = []
    eng._hdr_passthrough = False
    eng._mpv = FakeMpv()
    tracks = eng.track_list("audio")
    assert [t["id"] for t in tracks] == [1, 2]
    assert len(eng.track_list("sub")) == 2
    assert eng.current_track_id("sub") == 1 and eng.current_track_id("audio") == 1
    eng.set_subtitle_track(None)
    assert eng._mpv.props["sid"] == "no" and eng._mpv.props["sub-visibility"] is False
    assert eng.current_track_id("sub") is None
    eng.set_subtitle_track(2)
    assert eng._mpv.props["sid"] == 2 and eng._mpv.props["sub-visibility"] is True
    eng.set_audio_track(2)
    assert eng._mpv.props["aid"] == 2
    eng.add_subtitle(tmp_path / "a.srt")
    assert ("sub-add", str(tmp_path / "a.srt"), "select") in eng._mpv.cmds
    assert not hasattr(eng, "screenshot")
    eng.set_aspect_mode("fill")
    assert eng._mpv.props["panscan"] == 1.0 and eng._mpv.props["keepaspect"] is True
    eng.set_aspect_mode("fit")
    assert eng._mpv.props["panscan"] == 0.0
    eng.apply_subtitle_style(68, 5, 94)
    assert eng._mpv.props["sub-font-size"] == 68.0
    assert eng._mpv.props["sub-border-size"] == 5.0
    assert eng._mpv.props["sub-pos"] == 94


def test_player_backend_choice(monkeypatch):
    from dslb.ui.media_player_dialog import _choose_player_backend

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("DSLB_PLAYER_BACKEND", raising=False)
    assert _choose_player_backend() == "qt"
    monkeypatch.setenv("DSLB_PLAYER_BACKEND", "qt")
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    assert _choose_player_backend() == "qt"
    monkeypatch.setenv("DSLB_PLAYER_BACKEND", "mpv")
    if me.mpv_available():
        assert _choose_player_backend() == "mpv"


def test_media_player_defaults_to_qt_on_offscreen(qapp, vault, tmp_path):
    import hashlib, wave, io
    from dslb.ui.media_player_dialog import MediaPlayerDialog

    vault.catalog.create_item("music", "回退测试", item_id="mus_fallback")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x00\x00" * 800)
    data = buf.getvalue()
    rel = "library/music/mus_fallback/t.wav"
    target = vault.root / rel; target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(data)
    vault.catalog.add_asset("mus_fallback", role="main", kind="audio", rel_path=rel, original_name="t.wav",
                            format="wav", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={})
    from dslb.core.player_prefs import PlayerPrefs
    dlg = MediaPlayerDialog(vault.catalog, vault.root, "mus_fallback", auto_play=False, prefs=PlayerPrefs())
    try:
        assert dlg._backend == "qt"
        assert dlg.player is not None and dlg._mpv is None
        assert not dlg.btn_hdr.isEnabled()
    finally:
        dlg.done(0)
