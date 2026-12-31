"""0.40.0 多平台在线音乐公开客户端 + 本地歌单刷新/更新。"""
from __future__ import annotations

import json
import time

import pytest

from dslb.core.music_providers import (
    KugouClient, KuwoClient, QQMusicClient, make_music_client, platform_label,
)
from dslb.core.netease_music import NeteaseAccount, NeteasePlaylist, NeteaseStream, NeteaseTrack


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_public_music_providers_parse_search_playlists_and_streams(monkeypatch):
    import dslb.core.music_providers as mp

    class Resp:
        pass

    def qq_search_response(body_key, rows):
        return json.dumps({
            "code": 0,
            "music.search.SearchCgiService": {
                "code": 0,
                "data": {"body": {body_key: {"list": rows}}, "meta": {"sum": len(rows)}},
            },
        }, ensure_ascii=False).encode("utf-8")

    qq_song = {
        "mid": "M123", "title": "晴天", "name": "晴天", "interval": 269,
        "singer": [{"name": "周杰伦"}],
        "album": {"mid": "ALB", "name": "叶惠美", "time_public": "2003-07-31"},
        "file": {"media_mid": "MM123", "size_128mp3": 100, "size_320mp3": 200,
                 "size_flac": 300, "size_ape": 0},
        "index_album": 3, "index_cd": 0,
    }
    qq_playlist = {
        "dissid": "P1", "dissname": "热门歌单", "song_count": 8,
        "imgurl": "http://img.example/p1.jpg", "listennum": 99,
        "creator": {"name": "官方"}, "introduction": "desc",
    }
    qq_calls = []

    def fake_http(url, *, headers=None, data=None, timeout=12):
        qq_calls.append(url)
        if "u.y.qq.com" in url:
            assert "sign=zzc" in url
            if data and b'"search_type":0' in data:
                return qq_search_response("song", [qq_song])
            if data and b'"search_type":3' in data:
                return qq_search_response("songlist", [qq_playlist])
            raise AssertionError(url)
        if "mobilecdn.kugou.com" in url:
            return json.dumps({
                "status": 1, "data": {"total": 1, "info": [{
                    "hash": "KG1", "filename": "歌手 - 酷狗歌", "songname": "酷狗歌",
                    "singername": "歌手", "album_name": "专辑", "album_id": "A1",
                    "duration": 120, "filesize": 1000,
                }]},
            }).encode()
        if "search.kuwo.cn" in url:
            return str({
                "TOTAL": "1", "abslist": [{
                    "DC_TARGETID": "12345", "NAME": "酷我歌", "ARTIST": "歌手",
                    "ALBUM": "专辑", "ALBUMID": "B1", "DURATION": "180",
                    "FORMATS": "MP3H|MP3128", "web_albumpic_short": "120/a.jpg",
                }],
            }).encode("utf-8")
        if "mobi.kuwo.cn/mobi.s" in url:
            return json.dumps({
                "code": 200,
                "data": {"bitrate": 320, "format": "mp3", "url": "http://cdn.example/kw.mp3"},
            }).encode()
        if "gateway.kugou.com/api/v3/search/hot_tab" in url:
            return json.dumps({
                "errcode": 0,
                "data": {"list": [{"name": "热搜榜", "keywords": [
                    {"keyword": "酷狗热搜一"}, {"keyword": "酷狗热搜二"},
                ]}]},
            }, ensure_ascii=False).encode()
        if "hotword.kuwo.cn/hotword.s" in url:
            return json.dumps({
                "status": "ok", "tagvalue": [{"key": "酷我热搜一"}, {"key": "酷我热搜二"}],
            }, ensure_ascii=False).encode()
        raise AssertionError(url)

    def fake_post(url, body, *, headers=None, timeout=12):
        if "musicu.fcg" in url:
            assert body["req_0"]["module"] == "music.vkey.GetVkey"
            return {
                "code": 0,
                "req_0": {"code": 0, "data": {
                    "sip": ["https://isure.stream.qqmusic.qq.com/"],
                    "midurlinfo": [
                        {"filename": "M800MM123.mp3", "purl": ""},
                        {"filename": "M500MM123.mp3", "purl": "/M500MM123.mp3?vkey=x"},
                    ],
                }},
            }
        if "getSongInfo.php" in url:
            assert body["cmd"] == "playInfo" and body["hash"] == "KG1"
            return {"errcode": 0, "status": 1, "url": "https://cdn.example/kg.mp3",
                    "backup_url": [], "fileHead": 0, "extName": "mp3", "bitRate": 128}
        raise AssertionError(url)

    monkeypatch.setattr(mp, "_http_bytes", fake_http)
    monkeypatch.setattr(mp, "_json_post", fake_post)

    qq = QQMusicClient()
    tracks, more = qq.search_songs("晴天", limit=5)
    assert not more and len(tracks) == 1
    t = tracks[0]
    assert (t.platform, t.id, t.media_mid, t.artist, t.album, t.year, t.track_no) == (
        "qqmusic", "M123", "MM123", "周杰伦", "叶惠美", "2003", 3,
    )
    assert [q["quality"] for q in t.qualities] == ["无损 FLAC", "极高 320K", "标准 128K"]
    stream = qq.resolve_best_stream("M123", media_mid="MM123")
    assert stream.platform == "qqmusic" and stream.fmt == "mp3"
    assert stream.url == "https://isure.stream.qqmusic.qq.com/M500MM123.mp3?vkey=x"
    hot = qq.fetch_recommended_playlists(limit=5)
    assert len(hot) == 1 and hot[0].platform == "qqmusic" and hot[0].name == "热门歌单"
    assert hot[0].cover_url.startswith("https://")

    kg = KugouClient()
    kg_tracks, _ = kg.search_songs("酷狗歌")
    assert len(kg_tracks) == 1 and kg_tracks[0].platform == "kugou"
    assert kg_tracks[0].id == "KG1" and kg_tracks[0].title == "酷狗歌"
    assert kg.resolve_best_stream("KG1").url == "https://cdn.example/kg.mp3"
    assert kg.fetch_hot_search(limit=2) == ["酷狗热搜一", "酷狗热搜二"]

    kw = KuwoClient()
    kw_tracks, _ = kw.search_songs("酷我歌")
    assert len(kw_tracks) == 1 and kw_tracks[0].platform == "kuwo"
    assert kw_tracks[0].id == "12345" and kw_tracks[0].title == "酷我歌"
    assert kw_tracks[0].cover_url == "https://img1.kuwo.cn/star/albumcover/120/a.jpg"
    kw_stream = kw.resolve_best_stream("12345")
    assert kw_stream.platform == "kuwo" and kw_stream.quality == "极高 320K"
    assert kw_stream.url == "http://cdn.example/kw.mp3"
    assert kw.fetch_hot_search(limit=2) == ["酷我热搜一", "酷我热搜二"]
    assert platform_label("qqmusic") == "QQ音乐" and platform_label("kugou") == "酷狗音乐"
    assert platform_label("kuwo") == "酷我音乐"


class _FakeNet:
    supports_account = True

    def saved_account(self):
        return NeteaseAccount()

    def fetch_user_playlists(self):
        return []

    def fetch_recommended_playlists(self, *, limit=12):
        return [NeteasePlaylist("n1", "网易云推荐", 1)]

    def fetch_daily_playlist(self):
        return (
            NeteasePlaylist("daily:netease", "每日推荐", 1),
            [NeteaseTrack("n-daily", "网易每日", "歌手", "专辑")],
        )


class _FakePublic:
    platform = "qqmusic"
    supports_account = False

    def __init__(self):
        self.playlists = [NeteasePlaylist("q1", "QQ热门歌单", 2, cover_url="", creator="QQ", platform="qqmusic")]
        self.tracks = [
            NeteaseTrack("m1", "QQ歌曲", "歌手", "专辑", platform="qqmusic", media_mid="mm1"),
            NeteaseTrack("m2", "QQ歌曲二", "歌手", "专辑", platform="qqmusic", media_mid="mm2"),
        ]
        self.account = NeteaseAccount()
        self.last_query = ""
        self.hot = ["QQ热搜一", "QQ热搜二"]

    def saved_account(self):
        return self.account

    def fetch_recommended_playlists(self, *, limit=12):
        return list(self.playlists)

    def fetch_daily_playlist(self):
        return (
            NeteasePlaylist("daily:qqmusic", "每日推荐", 1, platform="qqmusic"),
            [self.tracks[0]],
        )

    def fetch_hot_search(self, *, limit=12):
        return list(self.hot[:limit])

    def fetch_playlist_tracks(self, pid):
        return self.playlists[0], list(self.tracks)

    def search_songs(self, query, *, limit=30, offset=0):
        self.last_query = query
        return list(self.tracks), False

    def resolve_best_stream(self, track_id, *, levels=None, media_mid=""):
        return NeteaseStream("https://cdn.example/qq.mp3", "standard", "标准 128K", "mp3", platform="qqmusic")

    def logout(self):
        pass


def test_music_platform_switch_qq_public_tiles_import_and_hide_login(qapp, vault, monkeypatch):
    from dslb.core.player_prefs import PlayerPrefs
    from dslb.ui.music_dock import MusicPlaybackController
    from dslb.ui import online_music_dock as omd

    ctrl = MusicPlaybackController(vault.catalog, vault.root, prefs=PlayerPrefs())
    fake_public = _FakePublic()
    monkeypatch.setattr(omd, "make_music_client", lambda platform: fake_public if platform == "qqmusic" else _FakeNet())
    page = omd.OnlineMusicPage(ctrl, vault.catalog, vault.root, "light", client=_FakeNet())
    try:
        page.resize(900, 620)
        page.show()
        page._refresh_playlists()
        qapp.processEvents()
        assert len(page._recommend_tiles) == 2
        assert len([t for t in page._recommend_tiles if str(t.playlist.id).startswith("daily:")]) == 1
        page._switch_platform("qqmusic")
        for _ in range(4):
            qapp.processEvents()
            time.sleep(0.01)
        assert page._selected_platform == "qqmusic"
        assert page._platform_buttons["qqmusic"].isChecked()
        assert page.lbl_brand.text() == "QQ音乐"
        assert page.btn_scan_login.isHidden() and page.btn_cookie_login.isHidden()
        assert "公开搜索" in page.lbl_account.text()
        assert len(page._recommend_tiles) == 2
        daily_tile = next(t for t in page._recommend_tiles if str(t.playlist.id).startswith("daily:"))
        tile = next(t for t in page._recommend_tiles if not str(t.playlist.id).startswith("daily:"))
        assert "每日推荐" in daily_tile.badge_label.text() and "QQ音乐" in daily_tile.badge_label.text()
        assert all(t.playlist.platform == "qqmusic" for t in page._recommend_tiles)
        assert "QQ音乐" in tile.badge_label.text()
        assert not hasattr(page, "hot_host") and not hasattr(page, "_hot_search")
        daily_tile.btn_view.click()
        qapp.processEvents()
        assert page.content_stack.currentWidget() is page.detail_page
        assert page.track_table.rowCount() == 1 and page.track_table.item(0, 0).text() == "QQ歌曲"
        tile.btn_view.click()
        qapp.processEvents()
        assert page.track_table.rowCount() == 2 and page.track_table.item(0, 0).text() == "QQ歌曲"
        page.btn_import_current.click()
        qapp.processEvents()
        imported = ctrl.playlist_store.find_online_playlist("qqmusic", "q1")
        assert imported is not None and len(imported["online_tracks"]) == 2
        assert imported["online_tracks"][0]["media_mid"] == "mm1"
        assert tile.imported
        page._switch_platform("netease")
        for _ in range(3):
            qapp.processEvents()
            time.sleep(0.01)
        assert page.lbl_brand.text() == "网易云音乐"
        assert not page.btn_scan_login.isHidden()
    finally:
        page.close()
        ctrl.shutdown()
        qapp.processEvents()
