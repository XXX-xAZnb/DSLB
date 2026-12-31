"""0.42.0：播放失败保护、每日推荐/平台推荐、底栏歌词。"""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Signal

from dslb.core.lyrics import LyricLine, lyric_at, load_track_lyrics, parse_lrc
from dslb.core.music_providers import KugouClient, KuwoClient, QQMusicClient
from dslb.core.netease_music import (
    NeteaseAccount, NeteaseError, NeteasePlaylist, NeteaseTrack,
)
from dslb.core.player_prefs import PlayerPrefs
from dslb.core.secret_store import ProtectedJSONStore
from dslb.ui.music_player_dialog import MusicTrack


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    yield QApplication.instance() or QApplication([])


def _track(title, *, path="", online_id=None, asset_id=None, meta=None, duration=120000):
    return MusicTrack(
        asset={"id": asset_id, "item_id": "item", "title": title},
        path=Path(path) if path else Path(""), title=title, artist="歌手",
        album="专辑", track_no=None, disc_no=None, year="", duration_ms=duration,
        fmt="mp3", size=0, meta=dict(meta or {}),
        online=({"id": online_id, "platform": "netease"} if online_id else None),
    )


class _Engine:
    def __init__(self):
        self.loaded: list[dict] = []
        self.paused = True
        self.eof = False
        self.pos = 0
        self.volume = 80.0
        self.muted = False

    def load(self, path, *, start_sec=0.0, autoplay=True):
        self.loaded.append({"path": path})
        self.paused = not autoplay
        self.eof = False

    def play(self):
        self.paused = False
        self.eof = False

    def pause(self):
        self.paused = True

    def is_paused(self):
        return self.paused

    def eof_reached(self):
        return self.eof

    def position_ms(self):
        return self.pos

    def duration_ms(self):
        return 1000

    def seek_ms(self, ms):
        self.pos = int(ms)
        self.eof = False

    def set_volume(self, v):
        self.volume = float(v)

    def set_muted(self, m):
        self.muted = bool(m)

    def set_equalizer(self, gains):
        pass

    def terminate(self):
        pass


def test_unplayable_online_song_keeps_current_track_and_does_not_auto_loop(qapp, vault):
    from dslb.ui.music_dock import MusicPlaybackController

    engine = _Engine()
    ctrl = MusicPlaybackController(
        vault.catalog, vault.root, prefs=PlayerPrefs(auto_next=True), engine_factory=lambda: engine,
    )
    failed: list[tuple[str, str]] = []
    ctrl.online_play_failed.connect(lambda title, reason: failed.append((title, reason)))

    def resolver(track):
        sid = str((track.online or {}).get("id") or "")
        if sid == "bad":
            raise RuntimeError("该歌曲无版权或需要 VIP")
        return f"https://cdn.example/{sid or 'local'}.mp3"

    ctrl.set_online_resolver(resolver)
    good = _track("当前好歌", asset_id=1)
    bad = _track("无版权歌", online_id="bad")
    later = _track("后面的好歌", online_id="later")
    try:
        assert ctrl.load_queue([good], 0, autoplay=True, queue_name="测试")
        assert ctrl.current_track.title == "当前好歌"
        loads_before = len(engine.loaded)

        # 起始曲就无版权：队列/在播歌曲/引擎都不替换
        assert ctrl.load_queue([bad, later], 0, autoplay=True) is False
        assert ctrl.current_track.title == "当前好歌"
        assert ctrl.tracks == [good]
        assert len(engine.loaded) == loads_before
        assert failed and failed[-1][0] == "无版权歌" and "无版权" in failed[-1][1]

        # 播放中点下一首无版权：保持当前播放，不替换
        ctrl.next_track()
        assert ctrl.current_track.title == "当前好歌"
        assert len(engine.loaded) == loads_before

        # 队列自动下一首遇到无版权：停在当前，连续 poll 不跳到第二首好的，也不反复加载
        assert ctrl.load_queue([good, bad, later], 0, autoplay=True)
        loads_before = len(engine.loaded)
        failed_before = len(failed)
        engine.eof = True
        ctrl._poll_tick()
        for _ in range(4):
            qapp.processEvents()
            ctrl._poll_tick()
        qapp.processEvents()
        assert ctrl.current_track.title == "当前好歌"
        assert ctrl.tracks[ctrl.current_index].title == "当前好歌"
        assert len(engine.loaded) == loads_before, engine.loaded
        assert len(failed) == failed_before + 1
        assert failed[-1][0] == "无版权歌"
        assert not ctrl.is_playing
    finally:
        ctrl.shutdown()
        qapp.processEvents()


def test_parse_lrc_sidecar_meta_and_static_lyrics(tmp_path):
    lines = parse_lrc("[ti:测试]\n[offset:100]\n[00:00.00]第一句\n[00:05.50][00:10.20]重复句\n[00:12.00]")
    assert lines[0].time_ms == 0 and lines[0].text == "第一句"
    line_at = [line for line in lines if line.text == "重复句"]
    assert line_at
    assert [line.time_ms for line in line_at] == [5400, 10100]
    assert lyric_at(lines, 0) == "第一句"
    assert lyric_at(lines, 6000) == "重复句"
    assert lyric_at(lines, 11000) == "重复句"
    assert lyric_at(lines, 12500) == ""  # 间奏行为空

    static = parse_lrc("第一段\n第二段\n第三段")
    assert [line.text for line in static] == ["第一段", "第二段", "第三段"]
    assert lyric_at(static, 0, 9000) == "第一段"
    assert lyric_at(static, 4000, 9000) == "第二段"
    assert lyric_at(static, 8500, 9000) == "第三段"

    meta_track = _track("元数据歌词", meta={"lyrics": "[00:01.00]来自元数据"})
    assert lyric_at(load_track_lyrics(meta_track), 1500) == "来自元数据"
    audio = tmp_path / "song.mp3"
    audio.write_bytes(b"not-a-real-mp3")
    (tmp_path / "song.lrc").write_text("[00:02.00]来自LRC文件\n[00:04.00]第二句", encoding="utf-8")
    sidecar_track = _track("文件歌词", path=str(audio))
    parsed = load_track_lyrics(sidecar_track)
    assert lyric_at(parsed, 4500) == "第二句"


class _BarController(QObject):
    queue_changed = Signal()
    current_changed = Signal(int)
    duration_changed = Signal(int, int)
    state_changed = Signal(bool)
    position_changed = Signal(int, int)
    volume_changed = Signal(int)
    mute_changed = Signal(bool)
    play_mode_changed = Signal(str)
    favorite_changed = Signal(bool)
    status_message = Signal(str)

    def __init__(self):
        super().__init__()
        self.current_track = None
        self.position_ms = 0
        self.duration_ms = 0
        self.is_playing = False
        self.volume = 80
        self.muted = False
        self.play_mode = "order"

    def previous_track(self): pass
    def next_track(self): pass
    def toggle_play(self): pass
    def seek_to(self, ms): pass
    def set_volume(self, value): pass
    def toggle_mute(self): pass
    def cycle_play_mode(self): pass
    def toggle_current_favorite(self): pass
    def is_current_favorite(self): return False
    def can_go_prev(self): return False
    def can_go_next(self): return False


def test_music_bar_displays_current_lyric_line(qapp, tmp_path):
    from dslb.ui.music_dock import MusicBar

    ctrl = _BarController()
    bar = MusicBar(ctrl, "dark")
    bar.resize(1000, 86)
    bar.show()
    qapp.processEvents()
    try:
        track = _track("歌词歌", meta={"lyrics": "[00:00.00]第一句\n[00:05.00]第二句\n[00:10.00]第三句"})
        ctrl.current_track = track
        ctrl.duration_ms = 20000
        ctrl.position_ms = 6000
        bar._refresh_track()
        qapp.processEvents()
        assert "第二句" in bar.lbl_lyric.full_text()
        ctrl.position_ms = 11000
        ctrl.position_changed.emit(11000, 20000)
        qapp.processEvents()
        assert "第三句" in bar.lbl_lyric.full_text()
        # 同名 .lrc 文件
        audio = tmp_path / "lyric_file.mp3"
        audio.write_bytes(b"x")
        (tmp_path / "lyric_file.lrc").write_text("[00:01.00]文件第一句\n[00:04.00]文件第二句", encoding="utf-8")
        ctrl.current_track = _track("文件歌词", path=str(audio))
        ctrl.duration_ms = 10000
        ctrl.position_ms = 4500
        bar._refresh_track()
        qapp.processEvents()
        assert "文件第二句" in bar.lbl_lyric.full_text()
        ctrl.current_track = None
        bar._refresh_track()
        qapp.processEvents()
        assert bar.lbl_lyric.full_text() == ""
    finally:
        bar.close()
        qapp.processEvents()


def test_platform_recommendations_and_daily_parsing(tmp_path, monkeypatch):
    import dslb.core.music_providers as mp

    # QQ: 官方推荐歌单（GetRecommendWhole）+ 每日雷达（GetRadarSong）
    qq = QQMusicClient(store=ProtectedJSONStore(tmp_path / "qq.bin"))
    monkeypatch.setattr(qq, "_search_playlists", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应回退旧搜索")))
    monkeypatch.setattr(mp, "_json_get", lambda url, **k: {
        "code": 0, "playlist": {"code": 0, "data": {"FeedRsp": {"List": [
            {"Playlist": {"basic": {
                "tid": 8899, "title": "QQ推荐歌单", "song_cnt": 5, "play_cnt": 12,
                "cover": {"medium_url": "http://img.example/q.jpg"}, "creator": {"nick": "官方"},
            }}},
        ]}}},
    })
    recs = qq.fetch_recommended_playlists(limit=5)
    assert len(recs) == 1 and recs[0].id == "8899" and recs[0].name == "QQ推荐歌单"
    assert recs[0].cover_url == "https://img.example/q.jpg" and recs[0].track_count == 5
    radar = {"mid": "MIDR", "name": "雷达歌", "interval": 180, "singer": [{"name": "歌手"}],
             "album": {"mid": "ALB", "name": "专辑"},
             "file": {"media_mid": "MEDIA", "size_128mp3": 100, "size_320mp3": 200}}

    def fake_music(module, method, param, *, auth=True, comm_extra=None, wrapper="request"):
        assert module == "music.recommend.TrackRelationServer" and method == "GetRadarSong"
        assert param["Page"] in (1, 2)
        return {"VecSongs": [{"Track": radar}]} if param["Page"] == 1 else {"VecSongs": []}

    monkeypatch.setattr(qq, "_music_request", fake_music)
    daily, tracks = qq.fetch_daily_playlist()
    assert daily.id == "daily:qqmusic" and daily.name == "每日推荐" and daily.platform == "qqmusic"
    assert len(tracks) == 1 and tracks[0].title == "雷达歌" and tracks[0].media_mid == "MEDIA"

    # 酷狗：guess_special_recommend + 每日从推荐选一张
    kg = KugouClient(store=ProtectedJSONStore(tmp_path / "kg.bin"))
    monkeypatch.setattr(mp, "_http_bytes", lambda *a, **k: (
        '{"status":1,"data":{"special_list":[{"specialid":4152081,"specialname":"酷狗推荐歌单",'
        '"nickname":"酷狗官方","flexible_cover":"http://img.example/{size}.jpg"}]}}'
    ).encode("utf-8"))
    kg_recs = kg.fetch_recommended_playlists(limit=5)
    assert len(kg_recs) == 1 and kg_recs[0].id == "4152081" and kg_recs[0].name == "酷狗推荐歌单"
    assert kg_recs[0].cover_url == "https://img.example/300.jpg"
    monkeypatch.setattr(kg, "fetch_recommended_playlists", lambda *, limit=12: kg_recs)
    monkeypatch.setattr(kg, "fetch_playlist_tracks", lambda pid: (
        NeteasePlaylist(pid, "酷狗推荐歌单", 1, platform="kugou"),
        [NeteaseTrack("H1", "酷狗每日歌", "歌手", "专辑", platform="kugou")],
    ))
    kg_daily, kg_tracks = kg.fetch_daily_playlist()
    assert kg_daily.id == "daily:kugou:4152081" and kg_daily.name == "每日推荐"
    assert len(kg_tracks) == 1 and kg_tracks[0].title == "酷狗每日歌"

    # 酷我：getRcmPlayList + nplserver 歌单详情 + 每日从推荐选一张
    kw = KuwoClient(store=ProtectedJSONStore(tmp_path / "kw.bin"))

    def fake_kw_json(url, *, headers=None, timeout=12):
        if "getRcmPlayList" in url:
            return {"code": 200, "data": {"data": [{
                "id": "3721421551", "name": "酷我推荐歌单", "total": "2", "img": "http://img.example/k.jpg",
                "uname": "酷我官方", "listencnt": "88", "digest": "8",
            }]}}
        if "nplserver.kuwo.cn" in url:
            return {"result": "ok", "title": "酷我推荐歌单", "pic": "http://img.example/k.jpg",
                    "total": 1, "musiclist": [{
                        "id": "40176869", "name": "Power", "artist": "EXO", "album": "THE WAR",
                        "albumpic": "http://img.example/a.jpg", "duration": "222",
                        "formats": "MP3H|MP3128",
                    }]}
        raise AssertionError(url)

    monkeypatch.setattr(mp, "_json_get", fake_kw_json)
    kw_recs = kw.fetch_recommended_playlists(limit=5)
    assert len(kw_recs) == 1 and kw_recs[0].id == "3721421551" and kw_recs[0].name == "酷我推荐歌单"
    assert kw_recs[0].cover_url == "https://img.example/k.jpg"
    detail, kw_tracks = kw.fetch_playlist_tracks("3721421551")
    assert detail.name == "酷我推荐歌单" and len(kw_tracks) == 1
    assert kw_tracks[0].id == "40176869" and kw_tracks[0].title == "Power"
    assert kw_tracks[0].artist == "EXO" and kw_tracks[0].duration_ms == 222000
    monkeypatch.setattr(kw, "fetch_recommended_playlists", lambda *, limit=12: kw_recs)
    monkeypatch.setattr(kw, "fetch_playlist_tracks", lambda pid: (detail, kw_tracks))
    kw_daily, kw_daily_tracks = kw.fetch_daily_playlist()
    assert kw_daily.id == "daily:kuwo:3721421551" and kw_daily.name == "每日推荐"
    assert len(kw_daily_tracks) == 1


def test_account_playlist_error_does_not_block_recommended_and_daily(qapp, vault):
    from dslb.ui.music_dock import MusicPlaybackController
    from dslb.ui.online_music_dock import OnlineMusicPage
    from dslb.ui.music_player_dialog import MusicTrack

    class Client:
        platform = "qqmusic"
        supports_account = True

        def saved_account(self): return NeteaseAccount(True, "42", "小Q")
        def fetch_user_playlists(self): raise NeteaseError("账号歌单接口暂时失败")
        def fetch_recommended_playlists(self, *, limit=12):
            return [NeteasePlaylist("r1", "平台推荐歌单", 2, creator="平台", platform="qqmusic")]
        def fetch_daily_playlist(self):
            return (
                NeteasePlaylist("daily:qqmusic", "每日推荐", 1, creator="QQ音乐", platform="qqmusic"),
                [NeteaseTrack("d1", "每日一首", "歌手", "专辑", platform="qqmusic")],
            )

    ctrl = MusicPlaybackController(vault.catalog, vault.root, prefs=PlayerPrefs())
    page = OnlineMusicPage(ctrl, vault.catalog, vault.root, "light", client=Client())
    try:
        page.show()
        page._refresh_playlists()
        qapp.processEvents()
        assert page._account_error == "账号歌单接口暂时失败"
        assert len(page._recommended) == 1 and len(page._daily_tracks) == 1
        assert len(page._recommend_tiles) == 2
        assert "账号歌单接口暂时失败" in page.lbl_account_empty.text()
        daily_tile = next(t for t in page._recommend_tiles if str(t.playlist.id).startswith("daily:"))
        daily_tile.btn_view.click()
        qapp.processEvents()
        assert page.track_table.rowCount() == 1 and page.track_table.item(0, 0).text() == "每日一首"
        # 每日推荐可以直接加入本地我的歌单（来源 id 为 daily:qqmusic）
        page.btn_import_current.click()
        qapp.processEvents()
        imported = ctrl.playlist_store.find_online_playlist("qqmusic", "daily:qqmusic")
        assert imported is not None and len(imported["online_tracks"]) == 1
        # 刷新本地每日推荐走 fetch_daily_playlist 而不是普通歌单接口
        detail, tracks = page.fetch_playlist_for_refresh("qqmusic", "daily:qqmusic")
        assert detail.name == "每日推荐" and tracks[0].id == "d1"
    finally:
        page.close()
        ctrl.shutdown()
        qapp.processEvents()


def test_netease_daily_playlist_parses_songs_and_requires_login(tmp_path, monkeypatch):
    from dslb.core.netease_music import NeteaseClient

    client = NeteaseClient(store=ProtectedJSONStore(tmp_path / "netease.bin"))
    monkeypatch.setattr(client, "_stored_cookie", lambda: "MUSIC_U=x; __csrf=abc")

    def fake_weapi(path, data, *, cookie="", allow_codes=()):
        assert path == "/api/v3/discovery/recommend/songs" and cookie
        return {"code": 200, "data": {"dailySongs": [{"id": 1}, {"id": 2}]}}, []

    monkeypatch.setattr(client, "_weapi_request", fake_weapi)
    monkeypatch.setattr(
        client, "_fetch_song_details",
        lambda ids, cookie: [NeteaseTrack("1", "每日歌曲", "歌手", "专辑", platform="netease")] if ids == ["1", "2"] else [],
    )
    daily, tracks = client.fetch_daily_playlist()
    assert daily.id == "daily:netease" and daily.name == "每日推荐" and daily.platform == "netease"
    assert len(tracks) == 1 and tracks[0].title == "每日歌曲"
    anonymous = NeteaseClient(store=ProtectedJSONStore(tmp_path / "netease_anon.bin"))
    monkeypatch.setattr(anonymous, "_stored_cookie", lambda: "")
    with pytest.raises(NeteaseError, match="登录"):
        anonymous.fetch_daily_playlist()


def test_unplayable_notice_is_nonblocking_fading_toast(qapp, vault, monkeypatch):
    import time

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox
    from dslb.ui.music_dock import MusicOverlay, MusicPlaybackController

    def fail_modal(*args, **kwargs):
        raise AssertionError("不应弹出阻塞式 QMessageBox")

    monkeypatch.setattr(QMessageBox, "warning", fail_modal)
    ctrl = MusicPlaybackController(
        vault.catalog, vault.root, prefs=PlayerPrefs(), engine_factory=lambda: _Engine(),
    )
    ov = MusicOverlay(ctrl, vault.catalog, vault.root, "dark")
    ov.resize(1100, 760)
    ov.show()
    qapp.processEvents()
    try:
        ov._on_online_play_failed("无版权歌", "该歌曲暂无版权或需要 VIP")
        qapp.processEvents()
        toast = ov._playback_toast
        assert toast is not None and toast.isVisible()
        assert "无版权歌" in toast.text() and "暂无版权" in toast.text()
        assert toast.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert toast.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        assert toast is not ov and toast.parentWidget() is ov.window()

        # 淡入到半透明峰值（0.90），不是全不透明，也无需点击确认
        deadline = time.time() + 0.6
        while time.time() < deadline and toast._effect.opacity() < 0.85:
            qapp.processEvents()
            time.sleep(0.02)
        assert 0.80 <= toast._effect.opacity() <= 0.92

        # 再次触发只更新文字并重置，不弹窗/不叠出第二个提示
        ov._on_online_play_failed("另一首", "无版权")
        qapp.processEvents()
        assert ov._playback_toast is toast and "另一首" in toast.text()
        assert len(ov.findChildren(type(toast))) == 1

        # 直接验证淡出结束自动隐藏且不抢焦点
        toast._timer.stop()
        toast._fade_out()
        deadline = time.time() + 1.2
        while time.time() < deadline and toast.isVisible():
            qapp.processEvents()
            time.sleep(0.02)
        assert not toast.isVisible()
        assert toast._effect.opacity() <= 0.02
        assert not toast.hasFocus()
    finally:
        ov.close()
        ctrl.shutdown()
        qapp.processEvents()


def test_kuwo_account_tiles_show_favorites_created_and_collected(qapp, vault):
    from dslb.ui.music_dock import MusicPlaybackController
    from dslb.ui.online_music_dock import OnlineMusicPage

    class KuwoFake:
        platform = "kuwo"
        supports_account = True

        def saved_account(self): return NeteaseAccount(True, "888", "酷我小W")
        def fetch_user_playlists(self):
            return [
                NeteasePlaylist("101", "我的收藏", 2, creator="酷我小W", special_type=5, platform="kuwo"),
                NeteasePlaylist("200", "我的自建歌单", 2, creator="酷我小W", platform="kuwo"),
                NeteasePlaylist("201", "收藏的他人歌单", 1, creator="酷我小W", platform="kuwo"),
            ]
        def fetch_recommended_playlists(self, *, limit=12):
            return [NeteasePlaylist("r1", "酷我推荐", 2, platform="kuwo")]
        def fetch_daily_playlist(self):
            return (
                NeteasePlaylist("daily:kuwo:r1", "每日推荐", 1, platform="kuwo"),
                [NeteaseTrack("d1", "每日歌", "歌手", "专辑", platform="kuwo")],
            )
        def fetch_playlist_tracks(self, pid):
            detail = next(
                (p for p in self.fetch_user_playlists() if p.id == pid),
                NeteasePlaylist(pid, "歌单", 1, platform="kuwo"),
            )
            return detail, [NeteaseTrack("5001", "收藏歌曲", "歌手", "专辑", platform="kuwo")]

    ctrl = MusicPlaybackController(vault.catalog, vault.root, prefs=PlayerPrefs())
    page = OnlineMusicPage(ctrl, vault.catalog, vault.root, "light", client=KuwoFake())
    try:
        page.show()
        page._refresh_playlists()
        qapp.processEvents()
        assert page._selected_platform == "kuwo"
        assert page._account_error == ""
        names = [t.playlist.name for t in page._account_tiles]
        assert names == ["我的收藏", "我的自建歌单", "收藏的他人歌单"]
        assert "我的收藏" in page._account_tiles[0].badge_label.text()
        assert page._account_tiles[0].playlist.is_favorite
        assert not page._account_tiles[1].playlist.is_favorite
        page._account_tiles[1].btn_view.click()
        qapp.processEvents()
        assert page.track_table.rowCount() == 1 and page.track_table.item(0, 0).text() == "收藏歌曲"
        assert "我的自建歌单" in page.lbl_source.text()
    finally:
        page.close()
        ctrl.shutdown()
        qapp.processEvents()


def test_favorites_count_drops_deleted_music_asset(qapp, vault):
    from dslb.ui.music_dock import (
        FAVORITES_PLAYLIST_ID, MusicOverlay, MusicPlaybackController,
    )

    ctrl = MusicPlaybackController(vault.catalog, vault.root, prefs=PlayerPrefs())
    ov = MusicOverlay(ctrl, vault.catalog, vault.root, "dark")
    ov.resize(1200, 800)
    ov.show()
    ov.show_page("playlists")
    qapp.processEvents()
    try:
        store = ctrl.playlist_store
        assert store.add_assets(FAVORITES_PLAYLIST_ID, [101, 202]) == 2
        # 模拟资料库里资产 202 已被删除，只剩资产 101；歌单 JSON 仍残留 202。
        only_track = _track("还在的歌", asset_id=101)
        ov._library_loaded = True
        ov._library_tracks = [only_track]
        ov._tracks_by_asset_id = {101: only_track}
        ov._refresh_playlist_list(select_id=FAVORITES_PLAYLIST_ID)
        qapp.processEvents()
        assert store.get_playlist(FAVORITES_PLAYLIST_ID)["asset_ids"] == [101]
        item_text = ov.playlist_list.item(0).text()
        assert "红心歌单" in item_text and item_text.endswith("·  1"), item_text
        assert ov.lbl_playlist_detail_meta.text().startswith("1 首")
        assert "不在资料库" not in ov.lbl_playlist_detail_meta.text()
        assert ov.playlist_table.rowCount() == 1
        assert ov.playlist_table.item(0, 1).text() == "还在的歌"
    finally:
        ov.close()
        ctrl.shutdown()
        qapp.processEvents()
