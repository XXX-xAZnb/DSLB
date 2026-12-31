"""0.38/0.39 在线音乐（网易云音乐）：协议、DPAPI、扫码、歌单磁贴/导入、封面歌词打包、入库播放与 UI。"""
from __future__ import annotations

import hashlib
import io
import json
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dslb.core.importer import ImportService
from dslb.core.music_download import (
    DownloadError, download_stream_to_file, download_track, sanitize_filename, write_audio_tags,
)
from dslb.core.netease_music import (
    EAPI_KEY, NeteaseAccount, NeteaseAuthError, NeteaseClient, NeteasePlaylist,
    HttpResponse, NeteaseNetworkError, NeteaseStream, NeteaseTrack, NeteaseTrialError, NeteaseUnavailableError,
    QrLoginSession, cookie_value, decode_netease_response, eapi_params,
    merge_cookie, normalize_cookie_input, normalize_lyric_text, parse_set_cookies, weapi_payload,
)
from dslb.core.secret_store import ProtectedJSONStore, WindowsDPAPI


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _pump(qapp, ms: int = 120) -> None:
    end = time.time() + ms / 1000.0
    while time.time() < end:
        qapp.processEvents()
        time.sleep(0.006)


class MemoryStore:
    def __init__(self):
        self.data: dict = {}

    def load(self):
        return dict(self.data)

    def save(self, data):
        self.data = dict(data)

    def clear(self):
        self.data = {}


def _json_response(obj, set_cookies=None):
    from dslb.core.netease_music import HttpResponse

    return HttpResponse(200, json.dumps(obj, ensure_ascii=False).encode("utf-8"), list(set_cookies or []))


class FakeTransport:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, dict, dict]] = []

    def post_form(self, url, form, headers):
        self.calls.append((url, dict(form), dict(headers)))
        return self.handler(url, form, headers)


def _decode_eapi_form(hex_params: str) -> dict:
    from Crypto.Cipher import AES

    raw = bytes.fromhex(hex_params)
    plain = AES.new(EAPI_KEY, AES.MODE_ECB).decrypt(raw)
    pad = int(plain[-1])
    text = plain[:-pad].decode("utf-8")
    parts = text.split("-36cd479b6b5-")
    return json.loads(parts[1])


def test_netease_crypto_cookie_dpapi_and_qr_image(tmp_path):
    # WEAPI 表单结构与 EAPI 可逆格式
    form = weapi_payload({"a": "中文", "n": 1})
    assert set(form) == {"params", "encSecKey"}
    assert len(form["encSecKey"]) == 256 and all(c in "0123456789abcdef" for c in form["encSecKey"])
    assert form["params"]
    params = eapi_params("/api/test", {"a": "中文", "id": 1, "header": {"os": "android"}})
    assert len(params) % 32 == 0
    decoded = _decode_eapi_form(params)
    assert decoded["a"] == "中文" and decoded["header"]["os"] == "android"
    assert b"nobody" not in params.encode("ascii")
    # 明文 JSON 与 EAPI AES-ECB 加密响应都可解码
    from Crypto.Cipher import AES
    plain = json.dumps({"code": 200, "x": "网易云"}, ensure_ascii=False).encode("utf-8")
    assert decode_netease_response(plain)["x"] == "网易云"
    pad = 16 - len(plain) % 16
    encrypted = AES.new(EAPI_KEY, AES.MODE_ECB).encrypt(plain + bytes([pad]) * pad)
    assert decode_netease_response(encrypted)["x"] == "网易云"
    with pytest.raises(Exception):
        decode_netease_response(b"not-json")

    # Cookie 校验/合并
    normalized = normalize_cookie_input("Cookie: MUSIC_U=abc==; __csrf=xyz")
    assert cookie_value(normalized, "MUSIC_U") == "abc=="
    assert merge_cookie("A=1; B=2", {"B": "3", "C": "4"}) == "A=1; B=3; C=4"
    assert parse_set_cookies(["MUSIC_U=abc==; Path=/; HttpOnly", "NMTID=n1; Max-Age=10"]) == {"MUSIC_U": "abc==", "NMTID": "n1"}
    for bad in ("", "__csrf=x", "MUSIC_U=x\r\nBad: y", "MUSIC_U="):
        with pytest.raises(NeteaseAuthError):
            normalize_cookie_input(bad)
    png = NeteaseClient.qr_image_png("https://music.163.com/login?codekey=test")
    assert png.startswith(b"\x89PNG\r\n\x1a\n")

    if sys.platform == "win32":
        path = tmp_path / "home" / "accounts" / "netease.bin"
        store = ProtectedJSONStore(path)
        store.save({"cookie": "MUSIC_U=secret-token", "nickname": "测试"})
        raw = path.read_bytes()
        assert raw.startswith(ProtectedJSONStore.MAGIC)
        assert b"secret-token" not in raw and "测试".encode("utf-8") not in raw
        assert store.load()["cookie"] == "MUSIC_U=secret-token"
        store.clear()
        assert not path.exists()


def test_qr_login_three_states_manual_cookie_refresh_and_logout(tmp_path):
    account = {"code": 200, "profile": {"userId": 42, "nickname": "云村测试用户", "avatarUrl": "http://img/avatar.jpg"}}
    qr_states = iter([801, 802, 803])

    def handler(url, form, headers):
        if url.endswith("/login/qrcode/unikey"):
            return _json_response({"code": 200, "unikey": "KEY-1"}, ["NMTID=n1; Path=/"])
        if url.endswith("/login/qrcode/client/login"):
            code = next(qr_states)
            return _json_response({"code": code}, ["MUSIC_U=token==", "__csrf=csrf1"] if code == 803 else [])
        if url.endswith("/nuser/account/get") or url.endswith("/w/nuser/account/get"):
            return _json_response(account)
        raise AssertionError(url)

    transport = FakeTransport(handler)
    store = MemoryStore()
    client = NeteaseClient(store=store, transport=transport)
    session = client.qr_start()
    assert session.key == "KEY-1" and session.image_png.startswith(b"\x89PNG")
    assert store.load() == {}
    assert client.qr_poll(session.key) == ("waiting", None)
    assert any("/eapi/login/qrcode/unikey" in u for u, _, _ in transport.calls)
    poll_calls = [(f, h) for u, f, h in transport.calls if "/eapi/login/qrcode/client/login" in u]
    assert poll_calls and "NMTID=n1" in poll_calls[0][1].get("Cookie", "")
    assert "deviceId=" in poll_calls[0][1].get("Cookie", "")
    assert "NeteaseMusicDesktop" in poll_calls[0][1].get("User-Agent", "")
    assert client.qr_poll(session.key) == ("scanned", None)
    status, acc = client.qr_poll(session.key)
    assert status == "confirmed" and acc is not None and acc.userid == "42" and acc.nickname == "云村测试用户"
    assert "MUSIC_U=token==" in store.load()["cookie"]
    restored = NeteaseClient(store=store, transport=FakeTransport(handler))
    saved = restored.saved_account()
    assert saved.logged_in and saved.userid == "42" and saved.nickname == "云村测试用户"
    # 刷新只重新验证并更新保存资料
    assert restored.refresh_account().nickname == "云村测试用户"
    restored.logout()
    assert not restored.saved_account().logged_in and store.load() == {}

    # 手动 Cookie
    store2 = MemoryStore()
    calls = []
    transport2 = FakeTransport(lambda url, form, headers: (calls.append(headers.get("Cookie", "")), _json_response(account))[1])
    client2 = NeteaseClient(store=store2, transport=transport2)
    acc2 = client2.import_cookie("Cookie: MUSIC_U=manual==; __csrf=c2")
    assert acc2.userid == "42" and "MUSIC_U=manual==" in store2.load()["cookie"]
    assert any("MUSIC_U=manual==" in c for c in calls)
    with pytest.raises(NeteaseAuthError):
        NeteaseClient(store=MemoryStore(), transport=transport2).import_cookie("__csrf=only")


def test_qr_confirmed_persists_cookie_even_if_account_status_fails_and_transient_poll_retries(tmp_path, qapp):
    # 1) 803 已确认但账号资料接口临时失败：仍保存 MUSIC_U 并返回 confirmed
    polls = iter([801, 803])

    def handler(url, form, headers):
        if url.endswith("/login/qrcode/unikey"):
            return _json_response({"code": 200, "unikey": "KEY-2"}, ["NMTID=n2; Path=/"])
        if url.endswith("/login/qrcode/client/login"):
            code = next(polls)
            return _json_response({"code": code}, ["MUSIC_U=keep-me==; __csrf=c2"] if code == 803 else [])
        if "account/get" in url:
            return HttpResponse(500, b"temporary upstream error", [])
        raise AssertionError(url)

    store = MemoryStore()
    transport = FakeTransport(handler)
    client = NeteaseClient(store=store, transport=transport)
    session = client.qr_start()
    assert client.qr_poll(session.key) == ("waiting", None)
    status, account = client.qr_poll(session.key)
    assert status == "confirmed" and account is not None and account.logged_in
    assert "MUSIC_U=keep-me==" in store.load()["cookie"]
    saved = NeteaseClient(store=store, transport=FakeTransport(handler)).saved_account()
    assert saved.logged_in and saved.userid == ""

    # 2) 对话框轮询遇到临时网络错误不停止计时器，后续 803 仍可完成
    from dslb.ui.online_music_dock import NeteaseLoginDialog

    class FlakyQrClient:
        def __init__(self):
            self.calls = 0
            self.account = NeteaseAccount(True, "42", "重试成功用户")

        def qr_start(self):
            return QrLoginSession("K-RETRY", NeteaseClient.qr_image_png("https://music.163.com/login?codekey=K-RETRY"), time.monotonic() + 180)

        def qr_poll(self, key):
            self.calls += 1
            if self.calls == 1:
                raise NeteaseNetworkError("网易云网络请求失败: timeout")
            if self.calls == 2:
                return "scanned", None
            return "confirmed", self.account

        def qr_cancel(self, key):
            pass

    flaky = FlakyQrClient()
    dlg = NeteaseLoginDialog(flaky, poll_interval_ms=5000)
    try:
        dlg._poll()
        assert dlg._timer.isActive() and "重试" in dlg.status_label.text()
        dlg._poll()
        assert "已扫码" in dlg.status_label.text() and dlg._timer.isActive()
        dlg._poll()
        assert dlg.account is not None and dlg.account.nickname == "重试成功用户"
        assert dlg.result() == int(dlg.DialogCode.Accepted)
    finally:
        dlg.close()
        qapp.processEvents()


def test_playlists_liked_songs_search_and_quality_fallback(tmp_path):
    def song(sid, name, *, l=100, h=200, sq=300, hr=400):
        return {
            "id": sid, "name": name, "ar": [{"name": "歌手甲"}, {"name": "歌手乙"}],
            "al": {"id": 9, "name": f"专辑{sid}", "picUrl": f"http://img/{sid}.jpg"},
            "dt": 180000, "l": {"size": l}, "h": {"size": h}, "sq": {"size": sq}, "hr": {"size": hr},
        }

    songs = {101: song(101, "第一首"), 102: song(102, "第二首"), 103: song(103, "第三首"), 201: song(201, "搜索一"), 202: song(202, "搜索二")}

    def handler(url, form, headers):
        if url.endswith("/register/anonimous"):
            return _json_response({"code": 200}, ["MUSIC_A=anon-cookie; Path=/"])
        if url.endswith("/user/playlist"):
            return _json_response({"code": 200, "more": False, "playlist": [
                {"id": 111, "name": "我喜欢的音乐", "specialType": 5, "trackCount": 3, "creator": {"userId": 42, "nickname": "我"}},
                {"id": 222, "name": "自己的歌单", "trackCount": 1, "creator": {"userId": 42, "nickname": "我"}},
                {"id": 333, "name": "别人收藏的歌单", "trackCount": 9, "creator": {"userId": 99, "nickname": "别人"}},
            ]})
        if url.endswith("/v6/playlist/detail"):
            return _json_response({"code": 200, "playlist": {
                "id": 111, "name": "我喜欢的音乐", "specialType": 5, "trackCount": 3,
                "creator": {"userId": 42, "nickname": "我"},
                "trackIds": [{"id": 101}, {"id": 102}, {"id": 103}],
            }})
        if url.endswith("/v3/song/detail"):
            return _json_response({"code": 200, "songs": [songs[103], songs[101], songs[202], songs[102], songs[201]]})
        if "/eapi/cloudsearch/pc" in url:
            data = _decode_eapi_form(form["params"])
            assert data["s"] == "晴天" and data["type"] == 1 and data["limit"] == 2
            return _json_response({"code": 200, "result": {"songCount": 5, "songs": [{"id": 201}, {"id": 202}]}})
        raise AssertionError(url)

    store = MemoryStore()
    store.save({"cookie": "MUSIC_U=token==; __csrf=csrf1", "userid": "42", "nickname": "我"})
    transport = FakeTransport(handler)
    client = NeteaseClient(store=store, transport=transport)
    playlists = client.fetch_user_playlists()
    assert [p.id for p in playlists] == ["111", "222"] and playlists[0].is_favorite
    detail, tracks = client.fetch_playlist_tracks("111")
    assert detail.name == "我喜欢的音乐"
    assert [t.id for t in tracks] == ["101", "102", "103"]
    assert tracks[0].artist == "歌手甲 / 歌手乙" and tracks[0].album_id == "9"
    assert [q["level"] for q in tracks[0].qualities] == ["hires", "lossless", "exhigh", "standard"]
    assert tracks[0].qualities[0]["size"] == 400

    # 无登录搜索走匿名游客会话，且不保存任何游客 Cookie 到 store
    guest_store = MemoryStore()
    guest_calls = []
    def guest_handler(url, form, headers):
        guest_calls.append((url, headers.get("Cookie", "")))
        return handler(url, form, headers)
    guest = NeteaseClient(store=guest_store, transport=FakeTransport(guest_handler))
    found, has_more = guest.search_songs("晴天", limit=2)
    assert [t.id for t in found] == ["201", "202"] and has_more is True
    assert any("/register/anonimous" in u for u, _ in guest_calls)
    assert any("MUSIC_A=anon-cookie" in c for u, c in guest_calls if "/eapi/cloudsearch/pc" in u)
    assert guest_store.load() == {}

    # 最高可用音质：高音质空链接/试听/坏协议/坏格式均跳过，最终返回 lossless
    levels_seen = []

    def stream_handler(url, form, headers):
        if "/eapi/song/enhance/player/url/v1" in url:
            data = _decode_eapi_form(form["params"])
            level = data["level"]
            levels_seen.append(level)
            if level == "jymaster":
                item = {"id": 101, "url": "", "level": level}
            elif level == "sky":
                item = {"id": 101, "url": "https://cdn.example/sky.flac", "level": level, "type": "flac", "freeTrialInfo": {"start": 0, "end": 30}}
            elif level == "jyeffect":
                item = {"id": 101, "url": "javascript:alert(1)", "level": level, "type": "flac"}
            elif level == "hires":
                item = {"id": 101, "url": "https://cdn.example/hires.html", "level": level, "type": "html"}
            elif level == "lossless":
                item = {"id": 101, "url": "https://cdn.example/101.flac", "level": "lossless", "type": "flac", "size": 9999}
            else:
                item = {"id": 101, "url": "", "level": level}
            return _json_response({"code": 200, "data": [item]})
        if url.endswith("/register/anonimous"):
            return _json_response({"code": 200}, ["MUSIC_A=anon; Path=/"])
        raise AssertionError(url)

    stream_client = NeteaseClient(store=MemoryStore(), transport=FakeTransport(stream_handler))
    stream = stream_client.resolve_best_stream("101")
    assert stream.level == "lossless" and stream.quality == "无损 FLAC" and stream.fmt == "flac" and stream.size == 9999
    assert levels_seen == ["jymaster", "sky", "jyeffect", "hires", "lossless"]

    def trial_handler(url, form, headers):
        if "/eapi/song/enhance/player/url/v1" in url:
            data = _decode_eapi_form(form["params"])
            return _json_response({"code": 200, "data": [{"id": 101, "url": "https://cdn.example/trial.mp3", "level": data["level"], "type": "mp3", "freeTrialInfo": {"start": 0, "end": 30}}]})
        if url.endswith("/register/anonimous"):
            return _json_response({"code": 200}, ["MUSIC_A=anon; Path=/"])
        raise AssertionError(url)

    tclient = NeteaseClient(store=MemoryStore(), transport=FakeTransport(trial_handler))
    with pytest.raises(NeteaseTrialError):
        tclient.resolve_best_stream("101", levels=["sky", "lossless"])
    with pytest.raises(NeteaseUnavailableError):
        NeteaseClient(store=MemoryStore(), transport=FakeTransport(
            lambda url, form, headers: _json_response({"code": 200, "data": [{"id": 101, "url": "", "level": "lossless"}]})
            if "/eapi/song/enhance/player/url/v1" in url else _json_response({"code": 200}, ["MUSIC_A=anon; Path=/"]))).resolve_best_stream("101", levels=["lossless"])


def _make_flac_bytes(tmp_path: Path) -> bytes:
    import av
    import numpy as np

    path = tmp_path / "fixture.flac"
    container = av.open(str(path), "w", format="flac")
    stream = container.add_stream("flac", rate=22050, layout="mono")
    frame_size = 1024
    for i in range(3):
        t = np.arange(frame_size, dtype=np.float32) / 22050.0
        samples = (np.sin(2 * np.pi * 440 * t) * 0.2 * 32767).astype(np.int16).reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        frame.sample_rate = 22050
        frame.pts = i * frame_size
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode(None):
        container.mux(packet)
    container.close()
    return path.read_bytes()


@pytest.fixture(scope="module")
def flac_http_server(tmp_path_factory):
    base = tmp_path_factory.mktemp("flac037")
    flac = _make_flac_bytes(base)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            if self.path == "/audio.flac":
                body, ctype, length = flac, "audio/flac", len(flac)
            elif self.path == "/error.html":
                body, ctype, length = b"<html><body>login required</body></html>", "text/html; charset=utf-8", None
            elif self.path == "/fake.flac":
                body, ctype, length = b"<html>not audio</html>", "audio/flac", None
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length if length is not None else len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", flac
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_download_validation_tags_and_auto_import(qapp, vault, tmp_path, flac_http_server):
    base_url, flac_bytes = flac_http_server
    track = NeteaseTrack(id="101", title="测试曲目", artist="测试歌手", album="测试专辑", duration_ms=1000)
    stream = NeteaseStream(url=f"{base_url}/audio.flac", level="lossless", quality="无损 FLAC", fmt="flac", size=len(flac_bytes))
    staging = tmp_path / "staging"
    progress = []
    path = download_stream_to_file(stream, track, staging, progress=lambda done, total: progress.append((done, total)))
    assert path.exists() and path.suffix == ".flac" and path.stat().st_size == len(flac_bytes)
    assert not list(staging.glob("*.part"))
    assert progress and progress[-1][0] == len(flac_bytes) and progress[-1][1] == len(flac_bytes)
    assert write_audio_tags(path, title=track.title, artist=track.artist, album=track.album) is True
    import mutagen
    flac = mutagen.File(str(path), easy=True)
    assert flac["title"] == ["测试曲目"] and flac["artist"] == ["测试歌手"] and flac["album"] == ["测试专辑"]
    # 自动导入音乐库，标签进入 metadata
    report = ImportService(vault.catalog, vault.root).import_paths([path], kind="music", title="测试曲目")
    assert len(report.copied) == 1 and not report.errors
    item = vault.catalog.get_item(report.item_ids[0])
    assert item["kind"] == "music" and item["title"] == "测试曲目" and item["creator"] == "测试歌手"
    asset = vault.catalog.list_assets(report.item_ids[0])[0]
    assert asset["kind"] == "audio" and (vault.root / asset["rel_path"]).exists()
    # HTML 错误页 / 假音频 / 404 均拒绝且不残留 .part/.flac
    for url_path, fmt in (("/error.html", "flac"), ("/fake.flac", "flac"), ("/missing.flac", "flac")):
        bad = NeteaseStream(url=f"{base_url}{url_path}", level="lossless", quality="无损 FLAC", fmt=fmt, size=0)
        bad_dir = tmp_path / f"bad_{url_path.replace('/', '_')}"
        with pytest.raises(DownloadError):
            download_stream_to_file(bad, track, bad_dir)
        assert not list(bad_dir.glob("*")) if bad_dir.exists() else True

    class FakeDownloadClient:
        def resolve_best_stream(self, song_id, *, levels=None):
            return stream

    tagged, actual = download_track(FakeDownloadClient(), track, tmp_path / "via_client")
    assert actual.level == "lossless" and tagged.exists()
    assert sanitize_filename('a/b:c*?"<>|') == "a_b_c______"


class _UrlFakeEngine:
    def __init__(self):
        self.loaded: list[dict] = []
        self.paused = True
        self.pos = 0
        self.volume = 80.0
        self.muted = False

    def load(self, path, *, start_sec=0.0, autoplay=True):
        self.loaded.append({"path": path, "start_sec": start_sec, "autoplay": autoplay})
        self.paused = not autoplay

    def play(self): self.paused = False
    def pause(self): self.paused = True
    def is_paused(self): return self.paused
    def eof_reached(self): return False
    def position_ms(self): return self.pos
    def duration_ms(self): return 180000
    def seek_ms(self, ms): self.pos = ms
    def set_volume(self, v): self.volume = float(v)
    def set_muted(self, m): self.muted = bool(m)
    def set_equalizer(self, gains): pass
    def terminate(self): pass


class FakeOnlineClient:
    def __init__(self, *, logged_in=True, stream_base=None, account=None):
        self.account = account or (NeteaseAccount(True, "42", "云村测试用户") if logged_in else NeteaseAccount())
        self.stream_base = stream_base
        self.playlists = [
            NeteasePlaylist("111", "我喜欢的音乐", 2, special_type=5, creator="我", creator_id="42"),
            NeteasePlaylist("222", "自己的歌单", 1, creator="我", creator_id="42"),
        ]
        self.recommended = [
            NeteasePlaylist("901", "每日推荐", 3, creator="网易云推荐"),
        ]
        self.tracks = [
            NeteaseTrack("101", "第一首", "歌手甲", "专辑一", duration_ms=210000,
                         album_id="9001", cover_url="https://img.example/cover.jpg", track_no=1,
                         disc_no=1, year="2023", publish_time=1700000000000,
                         qualities=[{"level": "lossless", "quality": "无损 FLAC", "ext": "flac", "size": 1000}]),
            NeteaseTrack("102", "第二首", "歌手乙", "专辑二", duration_ms=90000,
                         qualities=[{"level": "exhigh", "quality": "极高 320K", "ext": "mp3", "size": 800}]),
        ]
        self.resolved: list[str] = []
        self.logout_called = False

    def saved_account(self): return self.account
    def refresh_account(self): return self.account
    def fetch_user_playlists(self): return list(self.playlists)
    def fetch_recommended_playlists(self, *, limit=12): return list(self.recommended)[:limit]
    def fetch_daily_playlist(self):
        return (
            NeteasePlaylist("daily:netease", "每日推荐", 1, creator="网易云音乐 · 每日推荐"),
            [self.tracks[1]],
        )
    def fetch_playlist_tracks(self, pid):
        return next((p for p in self.playlists if p.id == pid), self.playlists[0]), list(self.tracks)
    def search_songs(self, query, *, limit=30, offset=0):
        if offset > 0:
            return [], False
        return [NeteaseTrack("201", f"搜索 · {query}", "搜索歌手", "搜索专辑", duration_ms=120000,
                             qualities=[{"level": "exhigh", "quality": "极高 320K", "ext": "mp3", "size": 500}])], False
    def resolve_best_stream(self, song_id, *, levels=None):
        self.resolved.append(str(song_id))
        if self.stream_base:
            return NeteaseStream(url=f"{self.stream_base}/audio.flac", level="lossless", quality="无损 FLAC", fmt="flac", size=1)
        return NeteaseStream(url=f"https://cdn.example/{song_id}.mp3", level="exhigh", quality="极高 320K", fmt="mp3", size=500)
    def fetch_lyric(self, song_id):
        from dslb.core.netease_music import NeteaseLyric
        return NeteaseLyric(lrc="[00:00.00]测试歌词\n[00:10.00]测试歌手", translation="[00:00.00]test lyric")
    def fetch_album_detail(self, album_id):
        return {
            "id": str(album_id), "name": "专辑一", "pic_url": "https://img.example/cover.jpg",
            "publish_time": 1700000000000, "company": "测试唱片", "description": "专辑简介", "track_count": 2,
        }
    def fetch_cover_bytes(self, url):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (32, 32), (200, 80, 40)).save(buf, format="JPEG")
        return buf.getvalue()
    def logout(self):
        self.logout_called = True
        self.account = NeteaseAccount()


def test_online_music_page_and_overlay_nav_playback_download(qapp, vault, tmp_path, flac_http_server):
    from PySide6.QtCore import Qt
    from dslb.core.player_prefs import PlayerPrefs
    from dslb.ui.music_dock import MusicOverlay, MusicPlaybackController
    from dslb.ui.online_music_dock import OnlineMusicPage

    engine = _UrlFakeEngine()
    ctrl = MusicPlaybackController(vault.catalog, vault.root, prefs=PlayerPrefs(), engine_factory=lambda: engine)
    base_url, _flac = flac_http_server
    fake = FakeOnlineClient(stream_base=base_url)
    page = OnlineMusicPage(ctrl, vault.catalog, vault.root, "light", client=fake)
    page.resize(900, 620)
    page.show()
    _pump(qapp, 150)
    try:
        assert "云村测试用户" in page.lbl_account.text()
        page._refresh_playlists()
        _pump(qapp, 80)
        # 首页为平台歌单磁贴（账号歌单 + 平台推荐），不再有重复的左栏我的歌单
        assert not hasattr(page, "playlist_list")
        daily_tiles = [t for t in page._recommend_tiles if str(t.playlist.id).startswith("daily:")]
        recommended_tiles = [t for t in page._recommend_tiles if not str(t.playlist.id).startswith("daily:")]
        assert len(page._account_tiles) == 2 and len(recommended_tiles) == 1 and len(daily_tiles) == 1
        assert page._account_tiles[0].title_label.text() == "我喜欢的音乐"
        assert "网易云音乐" in page._account_tiles[0].badge_label.text()
        assert "每日推荐" in daily_tiles[0].badge_label.text()
        assert "平台推荐" in recommended_tiles[0].badge_label.text()
        assert page._account_tiles[0].btn_import.text() == "加入我的歌单"
        assert page.content_stack.currentWidget() is page.home_page
        # 点封面/查看 → 在线歌单详情，曲目表带云/下载状态标记
        page._account_tiles[0].btn_view.click()
        _pump(qapp, 80)
        assert page.content_stack.currentWidget() is page.detail_page
        assert page.lbl_source.text().startswith("歌单 · 我喜欢的音乐")
        assert page.track_table.rowCount() == 2
        assert page.track_table.item(0, 0).text() == "第一首"
        assert page.track_table.item(0, 4).text() == "无损 FLAC"
        from PySide6.QtWidgets import QToolButton
        status_cell = page.track_table.cellWidget(0, 5)
        assert status_cell is not None
        download_btn = status_cell.findChild(QToolButton, "musicOnlineRowDownload")
        assert download_btn is not None and download_btn.text() == "↓"
        assert any(lbl.text() == "☁ 在线" for lbl in status_cell.findChildren(type(page.lbl_account)))
        # 一键加入本地「我的歌单」：写入音轨来源/完整在线条目，支持重复导入去重
        changed = []
        ctrl.playlists_changed.connect(lambda: changed.append(True))
        page.btn_import_current.click()
        _pump(qapp, 40)
        local_pl = ctrl.playlist_store.find_online_playlist("netease", "111")
        assert local_pl is not None and len(local_pl["online_tracks"]) == 2
        assert local_pl["source_platform"] == "netease" and local_pl["name"] == "我喜欢的音乐"
        assert page._account_tiles[0].imported and page._account_tiles[0].btn_import.text() == "已加入"
        assert page.btn_import_current.text() == "已在我的歌单" and not page.btn_import_current.isEnabled()
        assert changed
        dup = page._import_playlist(page._account_tiles[0].playlist)
        assert dup is not None and dup["id"] == local_pl["id"] and len(ctrl.playlist_store.list_playlists()) == 2
        # 下载所选 → 最高音质 + 专辑/封面/歌词打包 + 自动入库 + 歌单条目标记已下载
        page.track_table.selectRow(0)
        _pump(qapp, 40)
        assert page.btn_download_selected.isEnabled()
        page._on_download_clicked(all_tracks=False)
        worker = page._download_thread
        assert worker is not None
        deadline = time.time() + 12
        while time.time() < deadline and (worker.isRunning() or page._download_thread is not None):
            qapp.processEvents()
            time.sleep(0.02)
        assert not worker.isRunning()
        qapp.processEvents()
        assert page._download_thread is None
        assert "入库 1 首" in page.lbl_progress.text(), page.lbl_progress.text()
        assert "专辑/封面/歌词" in page.lbl_progress.text()
        assert page.track_table.item(0, 5).text() == "✓ 已下载"
        status_cell2 = page.track_table.cellWidget(1, 5)
        assert status_cell2 is not None and status_cell2.findChild(QToolButton, "musicOnlineRowDownload") is not None
        local_pl = ctrl.playlist_store.find_online_playlist("netease", "111")
        assert local_pl["online_tracks"][0]["asset_id"]
        assert local_pl["online_tracks"][1].get("asset_id") is None
        music_items = [i for i in vault.catalog.list_items(kind="music") if i["title"] == "第一首"]
        assert music_items
        item = music_items[0]
        item_meta = json.loads(item.get("meta_json") or "{}")
        assert item_meta.get("source") == "netease" and str(item_meta.get("source_id")) == "101"
        assert "测试歌词" in item_meta.get("lyrics", "") and item_meta.get("cover_embedded")
        assert item_meta.get("album_info", {}).get("company") == "测试唱片"
        asset = vault.catalog.list_assets(item["id"])[0]
        asset_meta = json.loads(asset.get("meta_json") or "{}")
        assert str(asset_meta.get("source_id")) == "101" and "测试歌词" in asset_meta.get("lyrics", "")
        audio_path = vault.root / asset["rel_path"]
        import mutagen
        tagged = mutagen.File(str(audio_path))
        assert tagged.get("lyrics") == ["[00:00.00]测试歌词\n[00:10.00]测试歌手"]
        assert len(getattr(tagged, "pictures", []) or []) == 1
        # 搜索入口在首页/详情共用，搜索替换曲目表，更多按钮关闭；云标记仍生效
        page.search_edit.setText("晴天")
        page._on_search()
        _pump(qapp, 80)
        assert page.track_table.rowCount() == 1 and "搜索 · 晴天" == page.track_table.item(0, 0).text()
        assert "晴天" in page.lbl_source.text()
        assert page.track_table.cellWidget(0, 5) is not None
        # 播放全部：远程队列项走解析器，mpv 收到 URL
        page._on_play_clicked(all_tracks=True)
        _pump(qapp, 120)
        assert len(ctrl.tracks) == 1 and ctrl.tracks[0].online and ctrl.tracks[0].online["id"] == "201"
        assert engine.loaded and engine.loaded[-1]["path"] == f"{base_url}/audio.flac"
        assert ctrl.current_track.title == "搜索 · 晴天"
        # 退出登录清空账号与曲目
        page._on_logout_clicked()
        assert fake.logout_called and len(page._account_tiles) == 0 and page.track_table.rowCount() == 0
        assert page.content_stack.currentWidget() is page.home_page
    finally:
        page.close()
        ctrl.shutdown()
        _pump(qapp, 80)

    # MusicOverlay 导航页与 show_page 接线
    ctrl2 = MusicPlaybackController(vault.catalog, vault.root, prefs=PlayerPrefs(), engine_factory=lambda: _UrlFakeEngine())
    ov = MusicOverlay(ctrl2, vault.catalog, vault.root, "light")
    try:
        assert ov._nav_buttons[ov.PAGE_ONLINE].text() == "在线音乐"
        # 本地「我的歌单」可直接显示导入的平台歌单：已下载项本地可播，未下载项仍带在线云标记并可在线解析
        ov._refresh_playlist_list(select_id=local_pl["id"])
        _pump(qapp, 60)
        assert "☁" in ov.playlist_list.currentItem().text()
        assert ov.playlist_table.rowCount() == 2
        assert ov.playlist_table.item(0, 6).text() == "✓ 本地"
        from PySide6.QtWidgets import QToolButton
        status_cell_local = ov.playlist_table.cellWidget(1, 6)
        assert status_cell_local is not None
        local_dl_btn = status_cell_local.findChild(QToolButton, "musicPlaylistRowDownload")
        assert local_dl_btn is not None and local_dl_btn.text() == "↓"
        assert ov.playlist_table.item(1, 2).text() == "歌手乙"
        # 本地「我的歌单」中的未下载在线曲目双击/播放歌单时仍由在线解析器取流
        fake2 = FakeOnlineClient(stream_base=base_url)
        ov.online_page.client = fake2
        ov.playlist_table.selectRow(1)
        ov._on_playlist_track_double_clicked(1, 1)
        _pump(qapp, 120)
        assert "102" in fake2.resolved
        assert ctrl2.current_track is not None and ctrl2.current_track.online["id"] == "102"
        # 导入的在线歌单出现「刷新/更新」按钮；刷新同步平台增删，保留已下载 asset_id
        assert not ov.btn_refresh_online_playlist.isHidden()
        ov.online_page._clients["netease"] = fake2
        ov.online_page.client = fake2
        fake2.tracks = [
            fake2.tracks[0],
            NeteaseTrack("103", "第三首", "歌手丙", "专辑三", duration_ms=60000,
                         qualities=[{"level": "exhigh", "quality": "极高 320K", "ext": "mp3", "size": 300}]),
        ]
        ov._on_refresh_online_playlist()
        _pump(qapp, 80)
        refreshed = ctrl2.playlist_store.find_online_playlist("netease", "111")
        assert [e["id"] for e in refreshed["online_tracks"]] == ["101", "103"]
        assert refreshed["online_tracks"][0].get("asset_id")
        assert refreshed["online_tracks"][1].get("asset_id") is None
        assert ov.playlist_table.rowCount() == 2
        assert "新增 1 首" in ov.lbl_status.text() and "移除 1 首" in ov.lbl_status.text()
        # 本地「我的歌单」中在线曲目直接点 ↓ 下载：下载后自动入库并变为 ✓ 本地
        dl_cell = ov.playlist_table.cellWidget(1, 6)
        dl_btn = dl_cell.findChild(QToolButton, "musicPlaylistRowDownload") if dl_cell is not None else None
        assert dl_btn is not None
        ov.show_page("playlists")
        _pump(qapp, 40)
        dl_btn.click()
        deadline = time.time() + 12
        while time.time() < deadline:
            qapp.processEvents()
            if ov.online_page._download_thread is None:
                break
            time.sleep(0.02)
        _pump(qapp, 120)
        refreshed2 = ctrl2.playlist_store.find_online_playlist("netease", "111")
        assert refreshed2["online_tracks"][1]["id"] == "103" and refreshed2["online_tracks"][1].get("asset_id")
        assert ov.playlist_table.item(1, 6).text() == "✓ 本地"
        # 普通本地歌单不显示刷新按钮
        normal = ctrl2.playlist_store.create_playlist("纯本地")
        ctrl2.playlist_store.add_assets(normal["id"], [])
        ov._refresh_playlist_list(select_id=normal["id"])
        _pump(qapp, 40)
        assert ov.btn_refresh_online_playlist.isHidden()
        ov.show_page("online")
        assert ov._page == ov.PAGE_ONLINE and ov.lbl_page_title.text() == "在线音乐"
        # 在在线页点击侧栏“当前已选中的歌单”也必须切到歌单页（不能因 currentRowChanged 不触发而无反应）
        local_row = -1
        for i in range(ov.playlist_list.count()):
            it = ov.playlist_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == local_pl["id"]:
                local_row = i
                break
        assert local_row >= 0
        ov.playlist_list.setCurrentRow(local_row)
        _pump(qapp, 60)
        ov.show_page("online")
        _pump(qapp, 60)
        assert ov._page == ov.PAGE_ONLINE
        ov.playlist_list.itemClicked.emit(ov.playlist_list.item(local_row))
        _pump(qapp, 60)
        assert ov._page == ov.PAGE_PLAYLISTS
        assert ov.stack.currentWidget() is not ov.online_page
        ov.show_page("online")
        _pump(qapp, 40)
        assert ov.stack.currentWidget() is ov.online_page
        ov.show_page("eq")
        assert ov._page == ov.PAGE_EQ and ov.lbl_page_title.text() == "均衡器"
    finally:
        ov.close()
        ctrl2.shutdown()
        _pump(qapp, 80)


def test_local_online_playlist_keeps_scroll_and_three_digit_index(qapp, vault):
    from dslb.core.player_prefs import PlayerPrefs
    from dslb.ui.music_dock import MusicOverlay, MusicPlaybackController

    engine = _UrlFakeEngine()
    ctrl = MusicPlaybackController(
        vault.catalog, vault.root, prefs=PlayerPrefs(), engine_factory=lambda: engine,
    )
    ov = MusicOverlay(ctrl, vault.catalog, vault.root, "dark")
    ov.resize(1200, 800)
    ov.show()
    _pump(qapp, 60)
    try:
        rows = [
            {"platform": "netease", "id": str(1000 + i), "title": f"歌曲 {i + 1}", "artist": "歌手",
             "album": "专辑", "duration_ms": 120000,
             "qualities": [{"level": "standard", "quality": "标准 128K", "ext": "mp3", "size": 1}]}
            for i in range(120)
        ]
        pl, _ = ctrl.playlist_store.import_online_playlist(
            name="大歌单", platform="netease", source_playlist_id="999", cover_url="", tracks=rows,
        )
        fake = FakeOnlineClient()
        ov.online_page._clients["netease"] = fake
        ov.online_page.client = fake
        ov.show_page("playlists")
        ov._refresh_playlist_list(select_id=pl["id"])
        _pump(qapp, 80)
        assert ov.playlist_table.rowCount() == 120
        # 三位数序号不省略
        assert ov.playlist_table.columnWidth(0) >= 43
        assert ov.playlist_table.item(99, 0).text() == "100"
        ov.playlist_table.selectRow(3)
        ov.playlist_table.scrollToTop()
        _pump(qapp, 40)
        bar = ov.playlist_table.verticalScrollBar()
        assert bar.value() == 0 and bar.maximum() > 0
        # 双击未下载在线曲开始播放：重建表不能把滚动位置甩到底部，选中行保持
        ov._on_playlist_track_double_clicked(3, 0)
        _pump(qapp, 100)
        assert ctrl.current_track is not None and ctrl.current_track.online["id"] == "1003"
        assert bar.value() == 0, bar.value()
        assert ov.playlist_table.currentRow() == 3
        # 播放列表变更（下载完成等）刷新后仍保持滚动与选中
        bar.setValue(160)
        _pump(qapp, 20)
        before = bar.value()
        ctrl.playlists_changed.emit()
        _pump(qapp, 60)
        assert bar.value() == before
        assert ov.playlist_table.currentRow() == 3
    finally:
        ov.close()
        ctrl.shutdown()
        _pump(qapp, 60)


def test_login_and_cookie_dialogs(qapp):
    from PySide6.QtCore import Qt
    from dslb.ui.online_music_dock import NeteaseCookieDialog, NeteaseLoginDialog

    account = NeteaseAccount(True, "42", "云村测试用户")
    qr_png = NeteaseClient.qr_image_png("https://music.163.com/login?codekey=DIALOG")

    class FakeQrClient:
        def __init__(self):
            self.statuses = ["waiting", "scanned", "confirmed"]
            self.cancelled = []

        def qr_start(self):
            return QrLoginSession("K-DLG", qr_png, time.monotonic() + 180)

        def qr_poll(self, key):
            st = self.statuses.pop(0) if self.statuses else "expired"
            return st, account if st == "confirmed" else None

        def qr_cancel(self, key): self.cancelled.append(key)

    qr = FakeQrClient()
    dlg = NeteaseLoginDialog(qr)
    try:
        assert dlg.qr_label.pixmap() is not None and not dlg.qr_label.pixmap().isNull()
        dlg._poll()
        assert "等待扫码" in dlg.status_label.text()
        dlg._poll()
        assert "已扫码" in dlg.status_label.text()
        dlg._poll()
        assert dlg.account is not None and dlg.result() == int(dlg.DialogCode.Accepted)
        assert not dlg._timer.isActive()
    finally:
        dlg.close()
        _pump(qapp, 60)

    class FakeCookieClient:
        def __init__(self): self.fail = False

        def import_cookie(self, text):
            if self.fail or "MUSIC_U=" not in text:
                raise NeteaseAuthError("Cookie 无效")
            return account

    client = FakeCookieClient()
    cd = NeteaseCookieDialog(client)
    try:
        cd.edit.setPlainText("MUSIC_U=abc==; __csrf=x")
        cd._submit()
        assert cd.account is not None and cd.result() == int(cd.DialogCode.Accepted)
        cd2 = NeteaseCookieDialog(client)
        cd2.fail = True
        cd2.edit.setPlainText("bad")
        cd2._submit()
        assert cd2.account is None and "无效" in cd2.error_label.text()
        cd2.close()
    finally:
        cd.close()
        _pump(qapp, 60)


def test_online_playlist_store_import_dedupe_download_move_remove_persist(tmp_path):
    from dslb.ui.music_dock import MusicPlaylistStore

    root = tmp_path / "vault"
    store = MusicPlaylistStore(root)
    entries = [
        {"platform": "netease", "id": "t1", "title": "曲一", "artist": "歌手",
         "album": "专辑", "duration_ms": 1000, "qualities": [{"level": "lossless", "quality": "无损 FLAC"}]},
        {"platform": "netease", "id": "t2", "title": "曲二", "artist": "歌手", "duration_ms": 2000},
        {"platform": "netease", "id": "t3", "title": "曲三", "artist": "歌手", "duration_ms": 3000},
    ]
    local, created = store.import_online_playlist(
        name="每日推荐", platform="netease", source_playlist_id="77",
        cover_url="https://img.example/p.jpg", tracks=entries,
    )
    assert created and local["asset_ids"] == [] and store.track_count(local) == 3
    assert [e["id"] for e in local["online_tracks"]] == ["t1", "t2", "t3"]
    again, created2 = store.import_online_playlist(
        name="另一名字", platform="netease", source_playlist_id="77", tracks=entries,
    )
    assert not created2 and again["id"] == local["id"] and len(store.list_playlists()) == 2
    assert store.mark_online_downloaded("netease", "t2", 42) == 1
    assert store.mark_online_downloaded("netease", "t2", 42) == 0
    assert store.move_online_track(local["id"], "netease", "t3", -1) is True
    assert store.move_online_track(local["id"], "netease", "t1", -1) is False
    assert store.remove_online_track(local["id"], "netease", "t1") is True
    reloaded = MusicPlaylistStore(root)
    saved = reloaded.find_online_playlist("netease", "77")
    assert saved is not None
    assert [e["id"] for e in saved["online_tracks"]] == ["t3", "t2"]
    assert saved["online_tracks"][1]["asset_id"] == 42
    assert saved["source_platform"] == "netease" and saved["source_cover_url"].endswith("p.jpg")
    stats = reloaded.update_online_playlist(
        local["id"],
        tracks=[
            {"platform": "netease", "id": "t2", "title": "曲二更新", "artist": "歌手"},
            {"platform": "netease", "id": "t4", "title": "新增曲四", "artist": "歌手"},
        ],
        cover_url="https://img.example/new.jpg",
    )
    assert stats == {"added": 1, "removed": 1, "total": 2, "downloaded": 1, "name": "每日推荐"}
    updated = reloaded.find_online_playlist("netease", "77")
    assert [e["id"] for e in updated["online_tracks"]] == ["t2", "t4"]
    assert updated["online_tracks"][0]["asset_id"] == 42
    assert "asset_id" not in updated["online_tracks"][1]
    assert updated["source_cover_url"].endswith("new.jpg")
    # 本地普通歌单格式保持兼容（没有多余在线字段/资产 id 不受影响）
    normal = reloaded.create_playlist("本地歌单")
    assert reloaded.add_assets(normal["id"], [1, 2]) == 2
    assert reloaded.track_count(reloaded.get_playlist(normal["id"])) == 2


def test_mixed_lyric_normalization_preserves_timed_lrc():
    raw = (
        '{"t":0,"c":[{"tx":"作词: "},{"tx":"周杰伦"}]}\n'
        '{"t":2000,"c":[{"tx":"作曲: "},{"tx":"周杰伦"}]}\n'
        "[00:10.00]故事的小黄花\n[00:12.50]从出生那年就飘着"
    )
    out = normalize_lyric_text(raw)
    lines = out.splitlines()
    assert lines[0] == "[00:00.00]作词: 周杰伦"
    assert lines[1] == "[00:02.00]作曲: 周杰伦"
    assert lines[2] == "[00:10.00]故事的小黄花"
    assert "[00:12.50]从出生那年就飘着" in out
