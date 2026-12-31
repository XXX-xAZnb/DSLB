"""0.40.0 多平台账号：QQ/酷狗/酷我扫码流程与账号歌单（mock 网络）。"""
from __future__ import annotations

from http.cookiejar import Cookie

import pytest

from dslb.core.music_providers import KugouClient, KuwoClient, QQMusicClient
from dslb.core.secret_store import ProtectedJSONStore


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _cookie(name: str, value: str, domain: str = ".qq.com") -> Cookie:
    return Cookie(0, name, value, None, False, domain, False, False, "/", True, False, None, True, None, None, {})


def test_qq_scan_login_full_mock_and_logout(tmp_path, monkeypatch):
    import dslb.core.music_providers as mp

    store = ProtectedJSONStore(tmp_path / "qqmusic.bin")
    client = QQMusicClient(store=store)

    def fake_fetch(url, *, headers=None, data=None, jar=None, follow=True, timeout=12):
        if "ptqrshow" in url:
            jar.set_cookie(_cookie("qrsig", "QQKEY"))
            return 200, {}, b"\x89PNG\r\n\x1a\n" + b"qr"
        if "ptqrlogin" in url:
            assert "ptqrtoken=" in url
            return 200, {}, "ptuiCB('0','0','https://graph.qq.com/oauth2.0/show?x=1','0','ok','小Q')".encode("utf-8")
        if "oauth2.0/show" in url:
            jar.set_cookie(_cookie("p_skey", "PSK"))
            return 200, {}, b""
        if "oauth2.0/authorize" in url:
            return 302, {"location": "https://y.qq.com/portal/wx_redirect.html?code=AUTHCODE&x=1"}, b""
        raise AssertionError(url)

    def fake_post(url, body, *, headers=None, timeout=12):
        assert body["request"]["module"] == "QQConnectLogin.LoginServer"
        assert body["request"]["param"] == {"code": "AUTHCODE"}
        return {"code": 0, "request": {"code": 0, "data": {
            "musickey": "MKEY", "str_musicid": "12345", "loginType": 2, "nick": "小Q",
        }}}

    monkeypatch.setattr(mp, "_web_fetch", fake_fetch)
    monkeypatch.setattr(mp, "_json_post", fake_post)
    session = client.qr_start()
    assert session.key == "QQKEY" and session.image_png.startswith(b"\x89PNG")
    status, account = client.qr_poll("QQKEY")
    assert status == "confirmed" and account is not None and account.logged_in
    assert account.userid == "12345" and account.nickname == "小Q"
    loaded = QQMusicClient(store=ProtectedJSONStore(tmp_path / "qqmusic.bin"))
    assert loaded.saved_account().nickname == "小Q"
    assert store.path.read_bytes().startswith(b"DSLB-DPAPI-1\n")
    client.logout()
    assert not client.saved_account().logged_in


def test_kugou_scan_login_and_account_playlists_mock(tmp_path, monkeypatch):
    import dslb.core.music_providers as mp

    store = ProtectedJSONStore(tmp_path / "kugou.bin")
    client = KugouClient(store=store)
    responses = [
        {"errcode": 0, "data": {"qrcode": "KGQRKEY"}},
        {"errcode": 0, "data": {"status": 2}},
        {"errcode": 0, "data": {"status": 4, "token": "KGTOKEN", "userid": "4242", "nickname": "酷狗小K"}},
    ]
    calls = []

    def fake_json_get(url, *, headers=None, timeout=12):
        calls.append(url)
        return responses.pop(0)

    monkeypatch.setattr(mp, "_json_get", fake_json_get)
    session = client.qr_start()
    assert session.key == "KGQRKEY" and session.image_png.startswith(b"\x89PNG")
    assert client.qr_poll(session.key) == ("scanned", None)
    status, account = client.qr_poll(session.key)
    assert status == "confirmed" and account is not None and account.nickname == "酷狗小K"
    assert client.saved_account().userid == "4242"
    assert "get_userinfo_qrcode" in calls[-1]

    def fake_gateway(path, params, body=None, *, router=""):
        if path == "/v7/get_all_list":
            assert params["userid"] == "4242" and router == "cloudlist.service.kugou.com"
            return {"data": {"info": [{
                "list_create_gid": "collection_999", "listname": "酷狗收藏",
                "songcount": 1, "pic": "http://pic.example/{size}.jpg",
            }]}}
        if path.startswith("/pubsongs/"):
            assert params["global_collection_id"] == "collection_999"
            return {"data": {
                "count": 1,
                "list_info": {"name": "酷狗收藏", "list_create_username": "酷狗小K", "pic": "http://pic.example/{size}.jpg"},
                "songs": [{
                    "hash": "HASH1", "name": "歌手 - 歌名",
                    "singerinfo": [{"name": "歌手"}],
                    "albuminfo": {"id": 7, "name": "专辑"},
                    "timelen": 180000, "size": 1000,
                }],
            }}
        raise AssertionError(path)

    monkeypatch.setattr(client, "_gateway", fake_gateway)
    playlists = client.fetch_user_playlists()
    assert len(playlists) == 1 and playlists[0].id == "collection_999"
    assert playlists[0].name == "酷狗收藏" and playlists[0].platform == "kugou"
    assert playlists[0].cover_url == "https://pic.example/300.jpg"
    detail, tracks = client.fetch_playlist_tracks("collection_999")
    assert detail.name == "酷狗收藏" and len(tracks) == 1
    assert tracks[0].id == "HASH1" and tracks[0].title == "歌名"
    assert tracks[0].artist == "歌手" and tracks[0].album == "专辑"
    assert tracks[0].duration_ms == 180000 and tracks[0].platform == "kugou"
    client.logout()
    assert not client.saved_account().logged_in


def test_kuwo_native_qr_login_mock(tmp_path, monkeypatch):
    import dslb.core.music_providers as mp

    client = KuwoClient(store=ProtectedJSONStore(tmp_path / "kuwo.bin"))
    check = {"value": {"ret": 1001, "msg": "waiting"}}

    def fake_json_get(url, *, headers=None, timeout=12):
        if "qrlogin/token" in url:
            assert "devId=" in url and "devType=pc" in url
            return {"ret": 0, "msg": "请求成功", "token": "KWQR123"}
        if "qrlogin/check/KWQR123" in url:
            return check["value"]
        raise AssertionError(url)

    monkeypatch.setattr(mp, "_json_get", fake_json_get)
    monkeypatch.setattr(mp, "_http_bytes", lambda url, **kwargs: b"\x89PNG\r\n\x1a\n" + b"qr")
    session = client.qr_start()
    assert session.key == "KWQR123" and session.image_png.startswith(b"\x89PNG")
    assert client.qr_poll(session.key) == ("waiting", None)
    check["value"] = {"ret": 1002, "msg": "scanned"}
    assert client.qr_poll(session.key) == ("scanned", None)
    check["value"] = {"ret": 1004, "msg": "expired"}
    assert client.qr_poll(session.key) == ("expired", None)
    check["value"] = {"ret": 0, "data": {"uid": 888, "sid": "SID123", "nickname": "酷我小W"}}
    status, account = client.qr_poll(session.key)
    assert status == "confirmed" and account is not None and account.logged_in
    assert account.userid == "888" and account.nickname == "酷我小W"
    loaded = KuwoClient(store=ProtectedJSONStore(tmp_path / "kuwo.bin"))
    assert loaded.saved_account().nickname == "酷我小W"
    assert loaded._cookies()["sid"] == "SID123"
    client.logout()
    assert not client.saved_account().logged_in


def test_kuwo_user_playlists_and_tracks_mock(tmp_path, monkeypatch):
    import urllib.parse
    import dslb.core.music_providers as mp

    store = ProtectedJSONStore(tmp_path / "kuwo_playlists.bin")
    store.save({"userid": "888", "websid": "SID123", "nickname": "酷我小W"})
    client = KuwoClient(store=store)
    list_rows = [
        {"id": "100", "type": "PC_DEFAULT", "title": "", "musicnum": 0},
        {"id": "101", "type": "MYFAVORITE", "title": "我喜欢听", "musicnum": 2,
         "pic": "http://img.example/fav.jpg", "playnum": 5},
        {"id": "200", "type": "GENERAL", "title": "我的自建歌单", "musicnum": 2,
         "pic": "http://img.example/own.jpg", "info": "自建简介", "playnum": 9},
        {"id": "201", "type": "GENERAL", "title": "收藏的他人歌单", "musicnum": 1,
         "pic": "", "info": "收藏", "playnum": 3},
        {"id": "300", "type": "RADIO", "title": "", "musicnum": 0},
        {"id": "301", "type": "ORDER", "title": "", "musicnum": 0},
        {"id": "302", "type": "PLAYLIST", "title": "", "musicnum": 0},
        {"id": "303", "type": "ARTIST", "title": "", "musicnum": 0},
    ]
    tracks_by_pid = {
        "101": [{
            "id": "5001", "name": "收藏歌曲", "artist": "歌手甲", "album": "专辑甲",
            "albumid": "A1", "albumpic": "http://img.example/a.jpg", "duration": "180",
            "formats": "MP3H|MP3128",
        }],
        "200": [{
            "id": "5002", "name": "自建歌曲", "artist": "歌手乙", "album": "专辑乙",
            "albumid": "A2", "albumpic": "", "duration": "240", "formats": "MP3128",
        }],
        "201": [{
            "id": "5003", "name": "收藏歌单歌曲", "artist": "歌手丙", "album": "专辑丙",
            "duration": "90", "formats": "MP3H",
        }],
    }
    calls: list[str] = []

    def fake_json_get(url, *, headers=None, timeout=12):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        op = (q.get("op") or [""])[0]
        calls.append(op)
        if op == "pl3_getuserlists":
            assert q["uid"][0] == "888"
            assert (q["sid"][0] == "SID123")
            assert headers["User-Agent"] == "kwmusic/9.6.0.0"
            return {"errcode": 0, "plist": list_rows}
        if op == "pl3_getlist":
            assert q["sig"][0] == "0"
            pid = q["pid"][0]
            assert (q["uid"][0], q["sid"][0]) == ("888", "SID123")
            if pid in tracks_by_pid:
                rows = tracks_by_pid[pid]
                return {"errcode": 0, "info": {
                    "id": pid, "title": {"101": "", "200": "我的自建歌单", "201": "收藏的他人歌单"}.get(pid, ""),
                    "uname": "酷我小W", "pic": "", "playnum": 11, "total": len(rows),
                    "musiclist": rows,
                }}
            return {"errcode": 0, "info": None, "result": "ok"}
        if op == "getlistinfo":
            # 模拟私密账号歌单在旧接口失败，必须回落到 pl3_getlist
            return {"result": "fail"}
        raise AssertionError(url)

    monkeypatch.setattr(mp, "_json_get", fake_json_get)
    playlists = client.fetch_user_playlists()
    assert [p.id for p in playlists] == ["101", "200", "201"]
    assert playlists[0].name == "我的收藏" and playlists[0].is_favorite
    assert playlists[0].track_count == 2 and playlists[0].description == "我喜欢听"
    assert playlists[1].name == "我的自建歌单" and playlists[1].track_count == 2
    assert playlists[2].name == "收藏的他人歌单" and playlists[2].platform == "kuwo"

    detail, tracks = client.fetch_playlist_tracks("101")
    assert detail.name == "我的收藏" and detail.is_favorite and len(tracks) == 1
    assert tracks[0].id == "5001" and tracks[0].title == "收藏歌曲"
    assert tracks[0].duration_ms == 180000 and tracks[0].platform == "kuwo"
    assert [q["quality"] for q in tracks[0].qualities] == ["极高 320K", "标准 128K"]
    detail2, tracks2 = client.fetch_playlist_tracks("200")
    assert detail2.name == "我的自建歌单" and len(tracks2) == 1 and tracks2[0].id == "5002"
    detail3, tracks3 = client.fetch_playlist_tracks("201")
    assert detail3.name == "收藏的他人歌单" and len(tracks3) == 1 and tracks3[0].id == "5003"
    # 避免对旧公开歌单重复请求 pl3
    assert calls.count("pl3_getlist") >= 3


def test_qq_account_playlists_and_personal_tracks_mock(tmp_path, monkeypatch):
    store = ProtectedJSONStore(tmp_path / "qqmusic.bin")
    store.save({"qm_str_musicid": "100", "qm_keyst": "KEY", "tmeLoginType": "2", "nickname": "小Q"})
    client = QQMusicClient(store=store)

    def fake_music_request(module, method, param, *, auth=True, comm_extra=None, wrapper="request"):
        if module == "music.musicasset.PlaylistBaseRead":
            assert wrapper == "key" and param == {"uin": "100"}
            return {"v_playlist": [{
                "tid": "777", "dirid": "9", "dirName": "QQ收藏", "picUrl": "http://p.example/a.jpg",
                "songNum": 1, "play_cnt": 5,
            }]}
        if module == "music.srfDissInfo.DissInfo":
            assert param["disstid"] == 777 and param["dirid"] == 9
            return {
                "dirinfo": {"dirName": "QQ收藏", "picurl": "http://p.example/a.jpg"},
                "total_song_num": 1,
                "songlist": [{
                    "mid": "MID1", "name": "歌名", "interval": 200,
                    "singer": [{"name": "歌手"}],
                    "album": {"mid": "ALB", "name": "专辑"},
                    "file": {"media_mid": "MM1", "size_128mp3": 100, "size_320mp3": 200},
                }],
            }
        raise AssertionError(module)

    monkeypatch.setattr(client, "_music_request", fake_music_request)
    playlists = client.fetch_user_playlists()
    assert len(playlists) == 1 and playlists[0].id == "777|9"
    assert playlists[0].name == "QQ收藏" and playlists[0].platform == "qqmusic"
    detail, tracks = client.fetch_playlist_tracks("777|9")
    assert detail.id == "777|9" and detail.name == "QQ收藏"
    assert len(tracks) == 1 and tracks[0].id == "MID1" and tracks[0].media_mid == "MM1"
    assert tracks[0].title == "歌名" and tracks[0].artist == "歌手"
    assert [q["quality"] for q in tracks[0].qualities] == ["极高 320K", "标准 128K"]


def test_qq_kugou_kuwo_pages_expose_scan_login_without_cookie_import(qapp, vault, tmp_path):
    from dslb.core.player_prefs import PlayerPrefs
    from dslb.ui.music_dock import MusicPlaybackController
    from dslb.ui.online_music_dock import OnlineMusicPage

    ctrl = MusicPlaybackController(vault.catalog, vault.root, prefs=PlayerPrefs())
    pages = []
    try:
        for cls, label in ((QQMusicClient, "QQ音乐"), (KugouClient, "酷狗音乐"), (KuwoClient, "酷我音乐")):
            client = cls(store=ProtectedJSONStore(tmp_path / f"{cls.__name__}.bin"))
            page = OnlineMusicPage(ctrl, vault.catalog, vault.root, "light", client=client)
            pages.append(page)
            page.show()
            qapp.processEvents()
            assert not page.btn_scan_login.isHidden(), label
            assert page.btn_scan_login.isEnabled()
            assert page.btn_cookie_login.isHidden()
            assert page.btn_logout_online.isHidden()
            assert label in page.lbl_account.text() and "未登录" in page.lbl_account.text()
            assert page.lbl_brand.text() == label
            page.close()
    finally:
        ctrl.shutdown()
        qapp.processEvents()


def test_qq_auto_refresh_musickey_on_10006(tmp_path, monkeypatch):
    import dslb.core.music_providers as mp

    store = ProtectedJSONStore(tmp_path / "qq_refresh.bin")
    store.save({
        "qm_str_musicid": "100", "uin": "100", "qm_keyst": "OLDKEY", "qqmusic_key": "OLDKEY",
        "tmeLoginType": "2", "qm_refresh_key": "REFRESH", "psrf_qqrefresh_token": "RT",
    })
    client = QQMusicClient(store=store)
    calls = []

    def fake_post(url, body, *, headers=None, timeout=12):
        request = body.get("request") or body.get("music.musicasset.PlaylistBaseRead.GetPlaylistByUin") or {}
        module = request.get("module")
        calls.append(module)
        if module == "music.login.LoginServer":
            assert request["param"]["loginMode"] == 2 and request["param"]["musickey"] == "OLDKEY"
            return {"code": 0, "request": {"code": 0, "data": {
                "musickey": "NEWKEY", "str_musicid": "100", "loginType": 2,
            }}}
        if module == "music.musicasset.PlaylistBaseRead":
            # 首次用旧 key 被 10006 拒绝；刷新后第二次请求带上新 key
            if headers.get("Cookie", "").find("qm_keyst=NEWKEY") < 0:
                return {"code": 0, "music.musicasset.PlaylistBaseRead.GetPlaylistByUin": {"code": 10006, "data": {}}}
            return {"code": 0, "music.musicasset.PlaylistBaseRead.GetPlaylistByUin": {
                "code": 0, "data": {"v_playlist": [{
                    "tid": "77", "dirid": "2", "dirName": "刷新后的歌单", "songNum": 1,
                }]},
            }}
        raise AssertionError(module)

    monkeypatch.setattr(mp, "_json_post", fake_post)
    playlists = client.fetch_user_playlists()
    assert calls == [
        "music.musicasset.PlaylistBaseRead", "music.login.LoginServer",
        "music.musicasset.PlaylistBaseRead",
    ]
    assert len(playlists) == 1 and playlists[0].id == "77|2" and playlists[0].name == "刷新后的歌单"
    assert client._cookies()["qm_keyst"] == "NEWKEY"
    reloaded = QQMusicClient(store=ProtectedJSONStore(tmp_path / "qq_refresh.bin"))
    assert reloaded._cookies()["qm_keyst"] == "NEWKEY"
