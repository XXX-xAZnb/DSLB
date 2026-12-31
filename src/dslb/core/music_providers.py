"""多平台在线音乐公共客户端（QQ音乐 / 酷狗音乐 / 酷我音乐公开接口）。

网易云音乐由 ``netease_music.NeteaseClient`` 提供完整账号能力；这里实现其余三家的
公开搜索、歌单（QQ）与取流/歌词能力，账号登录与个人歌单留待后续平台适配。
所有接口只读取平台公开返回，试听/无权限/需登录时抛出平台不可用错误，不保存试听片段。
"""
from __future__ import annotations

import ast
import base64
import hashlib
import html
import io
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date
from http.cookiejar import Cookie, CookieJar
from pathlib import Path

from .. import config as app_config
from .netease_music import (
    NeteaseAccount, NeteaseClient, NeteaseError, NeteaseLyric, NeteasePlaylist,
    NeteaseStream, NeteaseTrack, NeteaseUnavailableError, QrLoginSession, _DEFAULT_UA,
)
from .secret_store import ProtectedJSONStore, SecretStoreError
from .qrc import decode_qq_lyric_fields


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _web_fetch(
    url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None,
    jar: CookieJar | None = None, follow: bool = True, timeout: float = 12.0,
) -> tuple[int, dict, bytes]:
    """带 CookieJar 的网页请求；返回 (status, headers, body)，3xx 不抛异常。"""
    handlers: list = [urllib.request.HTTPCookieProcessor(jar if jar is not None else CookieJar())]
    if not follow:
        handlers.append(_NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(
        url, data=data, method="POST" if data is not None else "GET",
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36", **(headers or {})},
    )
    try:
        with opener.open(request, timeout=timeout) as resp:
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return int(exc.code), {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}, body
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise NeteaseError(f"平台网络请求失败：{exc}") from exc

PLATFORM_LABELS = {
    "netease": "网易云音乐",
    "qqmusic": "QQ音乐",
    "kugou": "酷狗音乐",
    "kuwo": "酷我音乐",
}
PUBLIC_PLATFORMS = ("qqmusic", "kugou", "kuwo")


def platform_label(platform: str) -> str:
    return PLATFORM_LABELS.get(str(platform or ""), str(platform or "在线音乐"))


def _http_bytes(url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None, timeout: float = 12.0) -> bytes:
    request = urllib.request.Request(
        url, data=data, method="POST" if data is not None else "GET",
        headers={"User-Agent": _DEFAULT_UA, **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise NeteaseError(f"{platform_label('')}请求 HTTP {exc.code}".replace("在线音乐", "平台")) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise NeteaseError(f"平台网络请求失败：{exc}") from exc


def _json_get(url: str, *, headers: dict[str, str] | None = None, timeout: float = 12.0):
    raw = _http_bytes(url, headers=headers, timeout=timeout)
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise NeteaseError("平台响应不是有效 JSON") from exc


def _json_post(url: str, payload: dict, *, headers: dict[str, str] | None = None, timeout: float = 12.0):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    raw = _http_bytes(
        url, data=body, timeout=timeout,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError as exc:
        raise NeteaseError("平台响应不是有效 JSON") from exc


class _PublicClient:
    platform = ""
    supports_account = False

    def fetch_user_playlists(self) -> list[NeteasePlaylist]:
        return []

    def saved_account(self) -> NeteaseAccount:
        return NeteaseAccount()

    def refresh_account(self) -> NeteaseAccount:
        return NeteaseAccount()

    def logout(self) -> None:
        return None

    def fetch_recommended_playlists(self, *, limit: int = 12) -> list[NeteasePlaylist]:
        return []

    def fetch_hot_search(self, *, limit: int = 12) -> list[str]:
        return []

    def fetch_lyric(self, song_id: str) -> NeteaseLyric:
        return NeteaseLyric()


# --------------------------------------------------------------------------- QQ
_QQ_P1 = [23, 14, 6, 36, 16, 7, 19]
_QQ_P2 = [16, 1, 32, 12, 19, 27, 8, 5]
_QQ_MASK = [89, 39, 179, 150, 218, 82, 58, 252, 177, 52, 186, 123, 120, 64, 242, 133, 143, 161, 121, 179]
_QQ_COMM = {
    "_channelid": "0", "_os_version": "6.2.9200-2", "ct": "19", "cv": "2151",
    "guid": "1F70E520B2EAA7D25E11760783C53CA9", "patch": "118",
    "tmeAppID": "qqmusic", "tmeLoginType": 0, "uin": "0",
    "wid": "7223299733393904640",
}
_QQ_UA = "QQMusic 14090508(android 12)"


def _qq_sign(payload: str) -> str:
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()
    prefix = "".join(digest[i] for i in _QQ_P1)
    suffix = "".join(digest[i] for i in _QQ_P2)
    middle_raw = bytes(_QQ_MASK[i] ^ int(digest[i * 2:i * 2 + 2], 16) for i in range(20))
    middle = base64.b64encode(middle_raw).decode("ascii").replace("/", "").replace("+", "").replace("=", "")
    return ("zzc" + prefix + middle + suffix).lower()


def _qq_qualities(size128=0, size320=0, size_flac=0, size_ape=0) -> list[dict]:
    out: list[dict] = []
    for raw, level, quality, ext in (
        (size_ape, "lossless", "APE 无损", "ape"),
        (size_flac, "lossless", "无损 FLAC", "flac"),
        (size320, "exhigh", "极高 320K", "mp3"),
        (size128, "standard", "标准 128K", "mp3"),
    ):
        try:
            size = int(raw or 0)
        except (TypeError, ValueError):
            size = 0
        if size > 0:
            out.append({"level": level, "quality": quality, "ext": ext, "size": size})
    return out


class QQMusicClient(_PublicClient):
    platform = "qqmusic"
    supports_account = True
    _UA_WEB = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    _UA_APP = "QQMusic 14090008(android 15)"

    def __init__(self, store: ProtectedJSONStore | None = None):
        self._store = store or ProtectedJSONStore(
            Path(app_config.app_home()) / "accounts" / "qqmusic.bin"
        )
        self._cookies_cache: dict | None = None
        self._qr_jars: dict[str, CookieJar] = {}

    def _cookies(self) -> dict:
        if self._cookies_cache is None:
            try:
                loaded = self._store.load()
                self._cookies_cache = loaded if isinstance(loaded, dict) else {}
            except SecretStoreError:
                self._cookies_cache = {}
        return self._cookies_cache

    def _save_cookies(self, data: dict) -> None:
        self._store.save(data)
        self._cookies_cache = dict(data)

    def _cookie_header(self) -> str:
        return "; ".join(
            f"{k}={v}" for k, v in self._cookies().items()
            if isinstance(v, (str, int)) and str(v)
        )

    def saved_account(self) -> NeteaseAccount:
        c = self._cookies()
        musicid = str(c.get("qm_str_musicid") or c.get("uin") or c.get("wxuin") or "").lstrip("o")
        musickey = str(c.get("qm_keyst") or c.get("qqmusic_key") or "")
        if musicid and musickey:
            return NeteaseAccount(
                True, musicid, str(c.get("nickname") or f"QQ音乐用户 {musicid}"),
                str(c.get("avatar") or f"https://q.qlogo.cn/headimg_dl?dst_uin={musicid}&spec=100"),
            )
        return NeteaseAccount()

    def refresh_account(self) -> NeteaseAccount:
        return self.saved_account()

    def logout(self) -> None:
        try:
            self._store.clear()
        except SecretStoreError as exc:
            raise NeteaseError(f"清除QQ音乐凭据失败：{exc}") from exc
        self._cookies_cache = {}
        self._qr_jars.clear()

    @staticmethod
    def _hash33(text: str, seed: int = 0) -> int:
        h = seed
        for ch in str(text):
            h = (((h << 5) + h + ord(ch)) & 0xFFFFFFFF) & 0x7FFFFFFF
        return h

    @staticmethod
    def _jar_with_qrsig(key: str) -> CookieJar:
        jar = CookieJar()
        jar.set_cookie(Cookie(
            0, "qrsig", key, None, False, ".qq.com", False, False, "/", True,
            False, None, True, None, None, {},
        ))
        return jar

    def qr_start(self) -> QrLoginSession:
        jar = CookieJar()
        url = (
            "https://ssl.ptlogin2.qq.com/ptqrshow?appid=716027609&e=2&l=M&s=3&d=72&v=4"
            f"&t={random.random()}&daid=383&pt_3rd_aid=100497308"
        )
        status, _headers, body = _web_fetch(
            url, jar=jar, headers={"Referer": "https://xui.ptlogin2.qq.com/", "User-Agent": self._UA_WEB},
        )
        if status != 200:
            raise NeteaseError(f"获取QQ登录二维码失败：HTTP {status}")
        qrsig = next((c.value for c in jar if c.name == "qrsig"), "")
        if not qrsig:
            raise NeteaseError("获取QQ登录 qrsig 失败")
        if not body.startswith(b"\x89PNG"):
            raise NeteaseError("QQ登录二维码图片无效")
        self._qr_jars[qrsig] = jar
        return QrLoginSession(key=qrsig, image_png=body, expires_at=time.monotonic() + 180)

    def qr_cancel(self, key: str | None = None) -> None:
        if key:
            self._qr_jars.pop(str(key), None)

    def qr_poll(self, key: str) -> tuple[str, NeteaseAccount | None]:
        if not key:
            return "expired", None
        jar = self._qr_jars.get(key) or self._jar_with_qrsig(key)
        self._qr_jars[key] = jar
        query = urllib.parse.urlencode({
            "u1": "https://graph.qq.com/oauth2.0/login_jump",
            "ptqrtoken": str(self._hash33(key, 0)),
            "ptredirect": "0", "h": "1", "t": "1", "g": "1", "from_ui": "1",
            "ptlang": "2052", "action": f"0-0-{int(time.time() * 1000)}",
            "js_ver": "20102616", "js_type": "1", "pt_uistyle": "40",
            "aid": "716027609", "daid": "383", "pt_3rd_aid": "100497308", "has_onekey": "1",
        })
        status, _headers, body = _web_fetch(
            "https://ssl.ptlogin2.qq.com/ptqrlogin?" + query, jar=jar,
            headers={"Referer": "https://xui.ptlogin2.qq.com/", "User-Agent": self._UA_WEB},
        )
        text = body.decode("utf-8", errors="replace")
        m = re.search(r"ptuiCB\((.*?)\)", text)
        if not m:
            return "waiting", None
        args = re.findall(r"'((?:\\.|[^'])*)'", m.group(1))
        if not args:
            return "waiting", None
        code = args[0]
        nickname = html.unescape(args[5]) if len(args) > 5 else ""
        if code == "65":
            self._qr_jars.pop(key, None)
            return "expired", None
        if code == "67":
            return "scanned", None
        if code == "0":
            jump_url = args[2] if len(args) > 2 else ""
            if not jump_url.startswith("http"):
                raise NeteaseError("QQ登录未返回跳转链接")
            self._complete_login(jump_url, jar, nickname)
            acct = self.saved_account()
            self._qr_jars.pop(key, None)
            return "confirmed", acct
        return "waiting", None

    def _complete_login(self, jump_url: str, jar: CookieJar, nickname_hint: str = "") -> None:
        status, _headers, _body = _web_fetch(
            jump_url, jar=jar, follow=False,
            headers={"Referer": "https://xui.ptlogin2.qq.com/", "User-Agent": self._UA_WEB},
        )
        p_skey = next(
            (c.value for c in jar if c.name in {"p_skey", "p_sKey", "skey", "pskey"} and c.value),
            "",
        )
        if not p_skey:
            raise NeteaseError(f"获取QQ登录 p_skey 失败（HTTP {status}）")
        form = urllib.parse.urlencode({
            "response_type": "code", "client_id": "100497308",
            "redirect_uri": "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com/",
            "scope": "get_user_info,get_app_friends", "state": "state", "switch": "",
            "from_ptlogin": "1", "src": "1", "update_auth": "1", "openapi": "1010_1030",
            "g_tk": str(self._hash33(p_skey, 5381)), "auth_time": str(int(time.time() * 1000)),
            "ui": str(uuid.uuid4()),
        }).encode("utf-8")
        status, headers, _body = _web_fetch(
            "https://graph.qq.com/oauth2.0/authorize", jar=jar, data=form, follow=False,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": "https://xui.ptlogin2.qq.com/", "User-Agent": self._UA_WEB,
            },
        )
        location = headers.get("location") or ""
        cm = re.search(r"(?<=code=)([^&]+)", location)
        if not cm:
            raise NeteaseError(f"获取QQ授权 code 失败（HTTP {status}）")
        code = urllib.parse.unquote(cm.group(1))
        data = self._music_request(
            "QQConnectLogin.LoginServer", "QQLogin", {"code": code},
            auth=False, comm_extra={"tmeLoginType": 2}, wrapper="request",
        )
        musicid = str(data.get("str_musicid") or data.get("musicid") or "").lstrip("o")
        musickey = str(data.get("musickey") or "")
        if not musicid or not musickey:
            raise NeteaseError("QQ音乐登录响应缺少有效凭据")
        login_type = int(data.get("loginType") or 2)
        session: dict[str, str] = {
            "uin": musicid, "qm_str_musicid": musicid,
            "qm_keyst": musickey, "qqmusic_key": musickey,
            "tmeLoginType": str(login_type),
            "nickname": str(data.get("nick") or data.get("nickname") or nickname_hint or f"QQ音乐用户 {musicid}"),
            "avatar": str(data.get("logo") or data.get("avatarUrl") or f"https://q.qlogo.cn/headimg_dl?dst_uin={musicid}&spec=100"),
            "login_at": str(int(time.time())),
        }
        if login_type == 1:
            session["wxuin"] = musicid
        if data.get("encryptUin"):
            session["euin"] = str(data["encryptUin"])
        if data.get("openid"):
            session["wxopenid" if login_type == 1 else "psrf_qqopenid"] = str(data["openid"])
        if data.get("unionid"):
            session["psrf_qqunionid"] = str(data["unionid"])
        if data.get("refresh_token"):
            session["wxrefresh_token" if login_type == 1 else "psrf_qqrefresh_token"] = str(data["refresh_token"])
        if data.get("access_token"):
            session["psrf_qqaccess_token"] = str(data["access_token"])
        if data.get("refresh_key"):
            session["qm_refresh_key"] = str(data["refresh_key"])
        if data.get("expired_at"):
            session["psrf_access_token_expiresAt"] = str(data["expired_at"])
        if data.get("musickeyCreateTime"):
            session["psrf_musickey_createtime"] = str(data["musickeyCreateTime"])
        if data.get("keyExpiresIn"):
            session["qm_key_expires_in"] = str(data["keyExpiresIn"])
        self._save_cookies(session)

    def _refresh_credentials(self) -> bool:
        """musickey 过期时用 refresh_key/refresh_token 换取新 key 并写回 DPAPI；不打印凭据。"""
        c = self._cookies()
        uin = str(c.get("qm_str_musicid") or c.get("uin") or c.get("wxuin") or "").lstrip("o")
        musickey = str(c.get("qm_keyst") or c.get("qqmusic_key") or "")
        if not uin or not musickey or uin == "0":
            return False
        login_type = int(c.get("tmeLoginType") or (1 if musickey.startswith("W_X") else 2))
        if login_type == 1:
            param = {
                "openid": c.get("wxopenid") or c.get("psrf_qqopenid") or "",
                "refresh_token": c.get("wxrefresh_token") or c.get("psrf_qqrefresh_token") or "",
                "str_musicid": str(c.get("qm_str_musicid") or uin), "musickey": musickey,
                "unionid": c.get("psrf_qqunionid") or "", "refresh_key": c.get("qm_refresh_key") or "",
                "loginMode": 2,
            }
        else:
            param = {
                "openid": c.get("psrf_qqopenid") or c.get("wxopenid") or "",
                "access_token": c.get("psrf_qqaccess_token") or "",
                "refresh_token": c.get("psrf_qqrefresh_token") or c.get("wxrefresh_token") or "",
                "expired_in": int(c.get("psrf_access_token_expiresAt") or 0),
                "musicid": int(uin) if uin.isdigit() else 0, "musickey": musickey,
                "refresh_key": c.get("qm_refresh_key") or "", "loginMode": 2,
            }
        comm = {
            "ct": 11, "cv": 14090008, "v": 14090008, "chid": "10003505", "os_ver": "15",
            "phonetype": "24122RKC7C", "tmeAppID": "qqmusic", "nettype": "NETWORK_WIFI",
            "udid": "0", "OpenUDID": "0", "QIMEI36": "0", "uin": uin, "qq": uin,
            "authst": musickey, "tmeLoginType": login_type,
            "format": "json", "inCharset": "utf-8", "outCharset": "utf-8",
        }
        body = {"comm": comm, "request": {"module": "music.login.LoginServer", "method": "Login", "param": param}}
        headers = {
            "Referer": "https://y.qq.com/", "Origin": "https://y.qq.com",
            "User-Agent": self._UA_APP, "Cookie": self._cookie_header(),
        }
        try:
            resp = _json_post("https://u.y.qq.com/cgi-bin/musicu.fcg", body, headers=headers)
        except Exception:
            return False
        node = resp.get("request") if isinstance(resp.get("request"), dict) else {}
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        new_key = str(data.get("musickey") or "")
        if int(resp.get("code") or 0) != 0 or int(node.get("code") or 0) != 0 or not new_key:
            return False
        refreshed = dict(c)
        refreshed.update({
            "qm_keyst": new_key, "qqmusic_key": new_key,
            "tmeLoginType": str(data.get("loginType") or login_type),
        })
        if data.get("str_musicid") or data.get("musicid"):
            music_id = str(data.get("str_musicid") or data.get("musicid")).lstrip("o")
            refreshed["qm_str_musicid"] = music_id
            refreshed["uin"] = music_id
            if login_type == 1:
                refreshed["wxuin"] = music_id
        if data.get("encryptUin"):
            refreshed["euin"] = str(data["encryptUin"])
        if data.get("openid"):
            refreshed["wxopenid" if login_type == 1 else "psrf_qqopenid"] = str(data["openid"])
        if data.get("unionid"):
            refreshed["psrf_qqunionid"] = str(data["unionid"])
        if data.get("refresh_token"):
            refreshed["wxrefresh_token" if login_type == 1 else "psrf_qqrefresh_token"] = str(data["refresh_token"])
        if data.get("access_token"):
            refreshed["psrf_qqaccess_token"] = str(data["access_token"])
        if data.get("expired_at"):
            refreshed["psrf_access_token_expiresAt"] = str(data["expired_at"])
        if data.get("musickeyCreateTime"):
            refreshed["psrf_musickey_createtime"] = str(data["musickeyCreateTime"])
        if data.get("refresh_key"):
            refreshed["qm_refresh_key"] = str(data["refresh_key"])
        self._save_cookies(refreshed)
        return True

    def _music_request(
        self, module: str, method: str, param: dict, *, auth: bool = True,
        comm_extra: dict | None = None, wrapper: str = "request", _retried: bool = False,
    ) -> dict:
        comm: dict = {
            "ct": 11, "cv": 14090008, "v": 14090008, "chid": "10003505", "os_ver": "15",
            "phonetype": "24122RKC7C", "tmeAppID": "qqmusic", "nettype": "NETWORK_WIFI",
            "udid": "0", "OpenUDID": "0", "QIMEI36": "0", "uin": "0",
            "format": "json", "inCharset": "utf-8", "outCharset": "utf-8",
        }
        cookies = self._cookies() if auth else {}
        if auth and cookies:
            musicid = str(cookies.get("qm_str_musicid") or cookies.get("uin") or "").lstrip("o")
            musickey = str(cookies.get("qm_keyst") or cookies.get("qqmusic_key") or "")
            if musicid:
                comm["uin"] = musicid
                comm["qq"] = musicid
            if musickey:
                comm["authst"] = musickey
                comm["tmeLoginType"] = int(cookies.get("tmeLoginType") or 2)
        comm.update(comm_extra or {})
        body: dict = {"comm": comm}
        if wrapper == "request":
            body["request"] = {"module": module, "method": method, "param": param}
        else:
            body[f"{module}.{method}"] = {"module": module, "method": method, "param": param}
        headers = {
            "Referer": "https://y.qq.com/", "Origin": "https://y.qq.com",
            "User-Agent": self._UA_APP,
        }
        if auth and cookies:
            headers["Cookie"] = self._cookie_header()
        resp = _json_post("https://u.y.qq.com/cgi-bin/musicu.fcg", body, headers=headers)
        node = resp.get("request") if wrapper == "request" else resp.get(f"{module}.{method}")
        if not isinstance(node, dict):
            raise NeteaseError("QQ音乐接口响应缺少数据段")
        if int(resp.get("code") or 0) != 0 or int(node.get("code") or 0) != 0:
            code = int(node.get("code") or 0)
            if auth and not _retried and code in (1000, 1005, 10006, 2001) and self._refresh_credentials():
                return self._music_request(
                    module, method, param, auth=auth, comm_extra=comm_extra,
                    wrapper=wrapper, _retried=True,
                )
            raise NeteaseError(str(node.get("msg") or resp.get("msg") or f"QQ音乐接口错误（{code}）"))
        data = node.get("data")
        if not isinstance(data, dict):
            raise NeteaseError("QQ音乐接口未返回数据")
        if data.get("code") not in (None, 0) or data.get("subcode") not in (None, 0):
            raise NeteaseError(str(data.get("msg") or f"QQ音乐业务错误（{data.get('subcode') or data.get('code')}）"))
        return data

    def fetch_user_playlists(self) -> list[NeteasePlaylist]:
        if not self.saved_account().logged_in:
            return []
        userid = str(self._cookies().get("qm_str_musicid") or self._cookies().get("uin") or "").lstrip("o")
        data = self._music_request(
            "music.musicasset.PlaylistBaseRead", "GetPlaylistByUin", {"uin": str(userid)},
            wrapper="key",
        )
        rows = data.get("v_playlist") or []
        out: list[NeteasePlaylist] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("invalid") in (True, 1, "1"):
                continue
            tid = str(row.get("tid") or row.get("id") or "").strip()
            if not tid:
                continue
            dirid = str(row.get("dirid") or row.get("dirId") or "0")
            pid = f"{tid}|{dirid}"
            cover = str(row.get("picUrl") or row.get("picurl") or "").replace("http://", "https://")
            out.append(NeteasePlaylist(
                id=pid, name=html.unescape(str(row.get("dirName") or row.get("title") or row.get("dissname") or f"QQ歌单 {tid}")),
                track_count=int(row.get("songNum") or row.get("songnum") or 0),
                cover_url=cover, creator=str(row.get("nick") or ""),
                platform="qqmusic", play_count=int(row.get("play_cnt") or 0),
            ))
        return out

    @staticmethod
    def _track_from_personal(raw: dict) -> NeteaseTrack | None:
        mid = str(raw.get("mid") or "").strip()
        if not mid:
            return None
        file_info = raw.get("file") if isinstance(raw.get("file"), dict) else {}
        album = raw.get("album") if isinstance(raw.get("album"), dict) else {}
        singers = [str(a.get("name") or "").strip() for a in (raw.get("singer") or []) if isinstance(a, dict) and a.get("name")]
        album_mid = str(album.get("mid") or "")
        release = str(raw.get("time_public") or album.get("time_public") or "")
        return NeteaseTrack(
            id=mid, platform="qqmusic",
            title=html.unescape(str(raw.get("title") or raw.get("name") or mid)),
            artist=" / ".join(singers), album=html.unescape(str(album.get("name") or "")),
            album_id=album_mid,
            cover_url=f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{album_mid}.jpg" if album_mid else "",
            duration_ms=max(0, int(raw.get("interval") or 0)) * 1000,
            qualities=_qq_qualities(
                file_info.get("size_128mp3"), file_info.get("size_320mp3"),
                file_info.get("size_flac"), file_info.get("size_ape"),
            ),
            track_no=int(raw.get("index_album") or 0) or None,
            disc_no=(int(raw.get("index_cd") or 0) + 1) if raw.get("index_cd") is not None else None,
            year=release[:4] if release[:4].isdigit() else "",
            media_mid=str(file_info.get("media_mid") or ""),
        )

    def _fetch_personal_tracks(self, tid: str, dirid: str) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        data = self._music_request(
            "music.srfDissInfo.DissInfo", "CgiGetDiss", {
                "disstid": int(tid), "dirid": int(dirid), "tag": True,
                "song_begin": 0, "song_num": 100, "userinfo": True,
                "orderlist": True, "onlysonglist": False,
            }, wrapper="key",
        )
        info = data.get("dirinfo") if isinstance(data.get("dirinfo"), dict) else {}
        cover = str(info.get("picurl") or info.get("logo") or "").replace("http://", "https://")
        playlist = NeteasePlaylist(
            id=f"{tid}|{dirid}", name=html.unescape(str(info.get("dirName") or info.get("title") or info.get("dissname") or f"QQ歌单 {tid}")),
            track_count=int(data.get("total_song_num") or info.get("songNum") or 0),
            cover_url=cover, creator=str(info.get("creator", {}).get("nick") if isinstance(info.get("creator"), dict) else ""),
            platform="qqmusic", play_count=int(info.get("listennum") or 0),
        )
        tracks = [
            t for t in (self._track_from_personal(s) for s in (data.get("songlist") or []) if isinstance(s, dict))
            if t is not None
        ]
        return playlist, tracks

    def _signed_search(self, query: str, search_type: int, limit: int, offset: int) -> dict:
        lim = max(1, min(50, int(limit)))
        page = offset // lim + 1
        body = {
            "comm": dict(_QQ_COMM),
            "music.search.SearchCgiService": {
                "module": "music.search.SearchCgiService",
                "method": "DoSearchForQQMusicDesktop",
                "param": {
                    "grp": 1, "num_per_page": lim, "page_num": page,
                    "query": query, "remoteplace": "txt.newclient.top",
                    "search_type": int(search_type),
                    "searchid": "".join(random.choice("0123456789ABCDEF") for _ in range(32)) + f"{random.randint(0, 99999):05d}",
                },
            },
        }
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        url = "https://u.y.qq.com/cgi-bin/musics.fcg?sign=" + _qq_sign(payload)
        raw = _http_bytes(
            url, data=payload.encode("utf-8"), timeout=12,
            headers={"Content-Type": "application/json", "User-Agent": _QQ_UA},
        )
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise NeteaseError("QQ音乐搜索响应无效") from exc
        module = data.get("music.search.SearchCgiService") or {}
        if int(data.get("code") or 0) != 0 or int(module.get("code") or 0) != 0:
            raise NeteaseError(f"QQ音乐搜索失败（code={module.get('code') or data.get('code')}）")
        return module.get("data") or {}

    def search_songs(self, query: str, *, limit: int = 30, offset: int = 0) -> tuple[list[NeteaseTrack], bool]:
        keyword = str(query or "").strip()
        if not keyword:
            raise NeteaseError("请输入搜索关键词")
        data = self._signed_search(keyword, 0, limit, offset)
        rows = (((data.get("body") or {}).get("song") or {}).get("list") or [])
        tracks: list[NeteaseTrack] = []
        for s in rows:
            if not isinstance(s, dict):
                continue
            mid = str(s.get("mid") or "").strip()
            if not mid:
                continue
            album = s.get("album") if isinstance(s.get("album"), dict) else {}
            file_info = s.get("file") if isinstance(s.get("file"), dict) else {}
            album_mid = str(album.get("mid") or "")
            singers = [str(a.get("name") or "").strip() for a in (s.get("singer") or []) if isinstance(a, dict)]
            release = str(s.get("time_public") or album.get("time_public") or "")
            tracks.append(NeteaseTrack(
                id=mid, platform="qqmusic",
                title=str(s.get("title") or s.get("name") or mid),
                artist=" / ".join(x for x in singers if x),
                album=str(album.get("name") or album.get("title") or ""),
                album_id=album_mid,
                cover_url=f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{album_mid}.jpg" if album_mid else "",
                duration_ms=max(0, int(s.get("interval") or 0)) * 1000,
                qualities=_qq_qualities(
                    file_info.get("size_128mp3"), file_info.get("size_320mp3"),
                    file_info.get("size_flac"), file_info.get("size_ape"),
                ),
                track_no=int(s.get("index_album") or 0) or None,
                disc_no=(int(s.get("index_cd") or 0) + 1) if s.get("index_cd") is not None else None,
                year=release[:4] if release[:4].isdigit() else "",
                media_mid=str(file_info.get("media_mid") or ""),
            ))
        try:
            total = int(((data.get("meta") or {}).get("sum")) or 0)
        except (TypeError, ValueError):
            total = 0
        return tracks, bool(total and offset + len(rows) < total)

    def _search_playlists(self, keyword: str, limit: int = 12) -> tuple[list[NeteasePlaylist], bool]:
        data = self._signed_search(keyword, 3, limit, 0)
        rows = (((data.get("body") or {}).get("songlist") or {}).get("list") or [])
        out: list[NeteasePlaylist] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            pid = str(row.get("dissid") or "").strip()
            if not pid:
                continue
            creator = row.get("creator") if isinstance(row.get("creator"), dict) else {}
            cover = str(row.get("imgurl") or "").replace("http://", "https://")
            out.append(NeteasePlaylist(
                id=pid, name=html.unescape(str(row.get("dissname") or f"歌单 {pid}")),
                track_count=int(row.get("song_count") or 0), cover_url=cover,
                creator=str(creator.get("name") or ""), platform="qqmusic",
                play_count=int(row.get("listennum") or 0),
                description=str(row.get("introduction") or ""),
            ))
        try:
            total = int(((data.get("meta") or {}).get("sum")) or 0)
        except (TypeError, ValueError):
            total = 0
        return out, bool(total and len(rows) < total)

    def fetch_recommended_playlists(self, *, limit: int = 12) -> list[NeteasePlaylist]:
        lim = max(1, min(30, int(limit)))
        try:
            payload = {
                "comm": {"cv": 1602, "ct": 20},
                "playlist": {
                    "module": "music.playlist.PlaylistSquare",
                    "method": "GetRecommendWhole",
                    "param": {"IsReqFeed": True, "FeedReq": {"From": 0, "Size": lim}},
                },
            }
            url = "https://u.y.qq.com/cgi-bin/musicu.fcg?" + urllib.parse.urlencode({
                "loginUin": "0", "hostUin": "0", "format": "json", "inCharset": "utf-8",
                "outCharset": "utf-8", "notice": "0", "platform": "wk_v15.json", "needNewCode": "0",
                "data": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            })
            resp = _json_get(url, headers={"Referer": "https://y.qq.com/", "User-Agent": "Mozilla/5.0"})
            if int(resp.get("code") or 0) != 0:
                raise NeteaseError(f"QQ音乐推荐歌单接口错误（{resp.get('code')}）")
            pl = resp.get("playlist") if isinstance(resp.get("playlist"), dict) else {}
            if int(pl.get("code") or 0) != 0:
                raise NeteaseError(f"QQ音乐推荐歌单模块错误（{pl.get('code')}）")
            rows = ((((pl.get("data") or {}).get("FeedRsp") or {}).get("List")) or [])
            out: list[NeteasePlaylist] = []
            for item in rows:
                if not isinstance(item, dict):
                    continue
                p = item.get("Playlist") if isinstance(item.get("Playlist"), dict) else {}
                basic = p.get("basic") if isinstance(p.get("basic"), dict) else {}
                tid = str(basic.get("tid") or "").strip()
                if not tid:
                    continue
                cover = basic.get("cover") if isinstance(basic.get("cover"), dict) else {}
                img = str(cover.get("medium_url") or cover.get("default_url") or cover.get("small_url") or "")
                creator = basic.get("creator") if isinstance(basic.get("creator"), dict) else {}
                out.append(NeteasePlaylist(
                    id=tid, name=html.unescape(str(basic.get("title") or f"QQ歌单 {tid}")),
                    track_count=int(basic.get("song_cnt") or basic.get("song_num") or 0),
                    cover_url=img.replace("http://", "https://"),
                    creator=str(creator.get("nick") or ""), platform="qqmusic",
                    play_count=int(basic.get("play_cnt") or 0),
                    description=str(basic.get("desc") or ""),
                ))
            if out:
                return out[:lim]
        except Exception:
            pass
        # 旧公开搜索兜底；过滤搜索聚合虚拟歌单。
        playlists, _ = self._search_playlists("热门", max(13, lim + 1))
        valid = [p for p in playlists if p.name.strip() not in {"热门搜索", "热搜"}]
        return valid[:lim]

    def fetch_daily_playlist(self) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        """每日推荐：QQ 每日雷达（公开可用，按日更新）；首页只取前 10 首以便快速打开。"""
        tracks: list[NeteaseTrack] = []
        seen: set[str] = set()
        for page in (1, 2):
            try:
                data = self._music_request(
                    "music.recommend.TrackRelationServer", "GetRadarSong",
                    {"Page": page, "ReqType": 0, "FavSongs": [], "EntranceSongs": []},
                    auth=True,
                )
            except NeteaseError:
                break
            rows = data.get("VecSongs") if isinstance(data.get("VecSongs"), list) else []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                raw = row.get("Track") if isinstance(row.get("Track"), dict) else row.get("track")
                track = self._track_from_personal(raw) if isinstance(raw, dict) else None
                if track is not None and track.id not in seen:
                    seen.add(track.id)
                    tracks.append(track)
            if len(tracks) >= 10:
                break
        if not tracks:
            try:
                data = self._music_request(
                    "music.radioProxy.MbTrackRadioSvr", "get_radio_track",
                    {"id": 99, "num": 30, "from": 0, "scene": 0, "song_ids": []},
                    auth=True,
                )
                for raw in (data.get("tracks") or [])[:10]:
                    track = self._track_from_personal(raw) if isinstance(raw, dict) else None
                    if track is not None and track.id not in seen:
                        seen.add(track.id)
                        tracks.append(track)
            except NeteaseError:
                pass
        if not tracks:
            raise NeteaseError("QQ音乐每日推荐暂时不可用")
        tracks = tracks[:10]
        daily = NeteasePlaylist(
            id="daily:qqmusic", name="每日推荐", track_count=len(tracks),
            cover_url=tracks[0].cover_url, creator="QQ音乐 · 每日雷达",
            description="每日雷达推荐", platform="qqmusic",
        )
        return daily, tracks

    def fetch_playlist_tracks(self, playlist_id: str) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        pid = str(playlist_id or "").strip()
        if not pid:
            raise NeteaseError("QQ音乐歌单 ID 不能为空")
        if "|" in pid:
            tid, _, dirid = pid.partition("|")
            if tid.isdigit() and dirid.isdigit():
                return self._fetch_personal_tracks(tid, dirid)
            raise NeteaseError("QQ音乐个人歌单 ID 无效")
        url = (
            "https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg"
            "?type=1&json=1&utf8=1&onlysonglist=0&platform=yqq&needNewCode=0&disstid="
            + urllib.parse.quote(pid)
        )
        raw = _http_bytes(url, headers={"Referer": "https://y.qq.com/", "User-Agent": _QQ_UA})
        text = raw.decode("utf-8", errors="replace").strip()
        if text.startswith("jsonCallback("):
            text = text[len("jsonCallback("):]
        if text.endswith(")"):
            text = text[:-1]
        if text.endswith(";"):
            text = text[:-1]
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise NeteaseError("QQ音乐歌单响应无效") from exc
        cd_rows = data.get("cdlist") or []
        if not cd_rows:
            raise NeteaseError("QQ音乐歌单不存在或无权访问")
        cd = cd_rows[0] if isinstance(cd_rows[0], dict) else {}
        playlist = NeteasePlaylist(
            id=pid, name=html.unescape(str(cd.get("dissname") or f"歌单 {pid}")),
            track_count=int(cd.get("songnum") or 0),
            cover_url=str(cd.get("logo") or "").replace("http://", "https://"),
            creator=str(cd.get("nickname") or ""), platform="qqmusic",
            play_count=int(cd.get("visitnum") or 0), description=str(cd.get("desc") or ""),
        )
        tracks: list[NeteaseTrack] = []
        for item in cd.get("songlist") or []:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("songmid") or "").strip()
            if not mid:
                continue
            album_mid = str(item.get("albummid") or "")
            singers = [str(a.get("name") or "").strip() for a in (item.get("singer") or []) if isinstance(a, dict)]
            tracks.append(NeteaseTrack(
                id=mid, platform="qqmusic",
                title=html.unescape(str(item.get("songname") or mid)),
                artist=" / ".join(x for x in singers if x),
                album=html.unescape(str(item.get("albumname") or "")),
                album_id=album_mid,
                cover_url=f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{album_mid}.jpg" if album_mid else "",
                duration_ms=max(0, int(item.get("interval") or 0)) * 1000,
                qualities=_qq_qualities(
                    item.get("size128"), item.get("size320"),
                    item.get("sizeflac"), item.get("sizeape"),
                ),
                media_mid=str(item.get("strMediaMid") or ""),
            ))
        return playlist, tracks

    def resolve_best_stream(self, track_id: str, *, levels: list[str] | None = None, media_mid: str = "") -> NeteaseStream:
        mid = str(track_id or "").strip()
        if not mid:
            raise NeteaseError("QQ音乐歌曲缺少 mid")
        base = str(media_mid or "").strip() or mid + mid
        candidates = [
            ("M800", ".mp3", "exhigh", "极高 320K"),
            ("M500", ".mp3", "standard", "标准 128K"),
            ("C400", ".m4a", "standard", "标准 AAC"),
        ]
        filenames = [f"{prefix}{base}{ext}" for prefix, ext, _, _ in candidates]
        body = {
            "comm": {
                "uin": "", "format": "json", "ct": 24, "cv": 4747474,
                "platform": "yqq.json", "chid": "0", "g_tk": 0, "g_tk_new_20200303": 0,
                "inCharset": "utf-8", "outCharset": "utf-8", "notice": 0, "needNewCode": 1,
            },
            "req_0": {
                "module": "music.vkey.GetVkey", "method": "UrlGetVkey",
                "param": {
                    "guid": uuid.uuid4().hex, "songmid": [mid] * len(filenames),
                    "filename": filenames, "songtype": [0] * len(filenames), "uin": "", "ctx": 0,
                },
            },
        }
        resp = _json_post(
            "https://u.y.qq.com/cgi-bin/musicu.fcg", body,
            headers={"Referer": "https://y.qq.com/", "User-Agent": "Mozilla/5.0"},
        )
        req0 = resp.get("req_0") or {}
        data = req0.get("data") or {}
        if int(resp.get("code") or 0) != 0 or int(req0.get("code") or 0) != 0:
            raise NeteaseError("QQ音乐取链接口返回错误")
        infos = {str(x.get("filename") or ""): x for x in (data.get("midurlinfo") or []) if isinstance(x, dict)}
        sip = next((s for s in (data.get("sip") or []) if str(s).startswith("http")), "https://isure.stream.qqmusic.qq.com/")
        for prefix, ext, level, label in candidates:
            info = infos.get(f"{prefix}{base}{ext}")
            purl = str((info or {}).get("purl") or "")
            if not purl:
                continue
            url = purl if purl.startswith("http") else sip + purl.lstrip("/")
            return NeteaseStream(
                url=url, level=level, quality=label, fmt=ext.lstrip("."), size=0, platform="qqmusic",
            )
        raise NeteaseUnavailableError("QQ音乐未返回可用播放直链（该歌曲可能需要登录/VIP或无版权）")

    def fetch_lyric(self, song_id: str) -> NeteaseLyric:
        """QQ QRC 歌词解码（0.44.0）：songmid → 数值 songID → GetPlayLyricInfo → QRC 解密 → 标准 LRC/译文/罗马音。"""
        mid = str(song_id or "").strip()
        if not mid:
            return NeteaseLyric()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/86.0.4240.198 Safari/537.36",
            "Referer": "https://y.qq.com",
        }
        comm = {"ct": "19", "cv": "1859", "uin": "0"}
        try:
            detail = _json_post(
                "https://u.y.qq.com/cgi-bin/musicu.fcg",
                {"comm": comm, "req": {"method": "get_song_detail_yqq", "module": "music.pf_song_detail_svr",
                                       "param": {"song_type": 0, "song_mid": mid}}},
                headers=headers,
            )
            info = (((detail.get("req") or {}).get("data") or {}).get("track_info") or {})
            numeric_id = int(info.get("id") or 0)
            if numeric_id <= 0:
                return NeteaseLyric()
            resp = _json_post(
                "https://u.y.qq.com/cgi-bin/musicu.fcg",
                {"comm": comm, "req": {"method": "GetPlayLyricInfo", "module": "music.musichallSong.PlayLyricInfo",
                                       "param": {"format": "json", "crypt": 1, "ct": 19, "cv": 1873, "interval": 0,
                                                 "lrc_t": 0, "qrc": 1, "qrc_t": 0, "roma": 1, "roma_t": 0,
                                                 "songID": numeric_id, "trans": 1, "trans_t": 0, "type": -1}}},
                headers=headers,
            )
            req = resp.get("req") or {}
            if int(resp.get("code") or 0) != 0 or int(req.get("code") or 0) != 0:
                return NeteaseLyric()
            data = req.get("data") or {}
            decoded = decode_qq_lyric_fields(
                str(data.get("lyric") or ""), str(data.get("trans") or ""), str(data.get("roma") or ""),
            )
            return NeteaseLyric(
                lrc=decoded["lrc"], translation=decoded["translation"], romalrc=decoded["romalrc"],
            )
        except Exception:
            return NeteaseLyric()


# ------------------------------------------------------------------------ Kugou
class KugouClient(_PublicClient):
    platform = "kugou"
    supports_account = True

    _ANDROID_SALT = "OIlwieks28dk2k092lksi2UIkp"
    _WEB_SALT = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"
    _DEVICE_MID = str(int(hashlib.md5(b"splayer-next-kugou-device-mid").hexdigest(), 16))
    _GATEWAY_UA = "Android15-1070-11083-46-0-DiscoveryDRADProtocol-wifi"

    def __init__(self, store: ProtectedJSONStore | None = None):
        self._store = store or ProtectedJSONStore(
            Path(app_config.app_home()) / "accounts" / "kugou.bin"
        )
        self._session_cache: dict | None = None

    def _session(self) -> dict:
        if self._session_cache is None:
            try:
                loaded = self._store.load()
                self._session_cache = loaded if isinstance(loaded, dict) else {}
            except SecretStoreError:
                self._session_cache = {}
        return self._session_cache

    def _save_session(self, data: dict) -> None:
        self._store.save(data)
        self._session_cache = dict(data)

    def saved_account(self) -> NeteaseAccount:
        sess = self._session()
        token = str(sess.get("token") or "").strip()
        userid = str(sess.get("userid") or "").strip()
        if token and userid:
            return NeteaseAccount(
                True, userid, str(sess.get("nickname") or f"酷狗用户 {userid}"),
                str(sess.get("avatar") or ""),
            )
        return NeteaseAccount()

    def refresh_account(self) -> NeteaseAccount:
        return self.saved_account()

    def logout(self) -> None:
        try:
            self._store.clear()
        except SecretStoreError as exc:
            raise NeteaseError(f"清除酷狗凭据失败：{exc}") from exc
        self._session_cache = {}

    @staticmethod
    def _signed_params(params: dict, body_text: str, salt: str) -> str:
        joined = "".join(f"{key}={params[key]}" for key in sorted(params))
        return hashlib.md5(f"{salt}{joined}{body_text}{salt}".encode("utf-8")).hexdigest()

    def _login_request(self, path: str, input_params: dict) -> dict:
        params: dict[str, str] = {
            "dfid": "-", "mid": self._DEVICE_MID, "uuid": "-",
            "appid": "1001", "clientver": "20489",
            "clienttime": str(int(time.time())),
        }
        params.update({k: str(v) for k, v in (input_params or {}).items() if v is not None})
        params["signature"] = self._signed_params(params, "", self._WEB_SALT)
        url = "https://login-user.kugou.com" + path + "?" + urllib.parse.urlencode(params)
        data = _json_get(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36",
            "Referer": "https://login-user.kugou.com/",
        })
        code = int(data.get("error_code") or data.get("errcode") or 0)
        if code != 0:
            raise NeteaseError(str(data.get("error") or data.get("errmsg") or f"酷狗登录接口错误（{code}）"))
        return data

    def qr_start(self) -> QrLoginSession:
        data = self._login_request("/v2/qrcode", {
            "type": 1, "plat": 4,
            "qrcode_txt": "https://h5.kugou.com/apps/loginQRCode/html/index.html?appid=1005&",
            "srcappid": 2919,
        })
        qrcode = str(((data.get("data") or {}).get("qrcode")) or "")
        if not qrcode:
            raise NeteaseError("酷狗未返回登录二维码")
        png = NeteaseClient.qr_image_png(
            "https://h5.kugou.com/apps/loginQRCode/html/index.html?qrcode=" + qrcode
        )
        return QrLoginSession(key=qrcode, image_png=png, expires_at=time.monotonic() + 180)

    def qr_poll(self, key: str) -> tuple[str, NeteaseAccount | None]:
        if not key:
            return "expired", None
        data = self._login_request("/v2/get_userinfo_qrcode", {
            "plat": 4, "appid": 1005, "srcappid": 2919, "qrcode": key,
        })
        payload = data.get("data") if isinstance(data.get("data"), dict) else data
        try:
            status = int(payload.get("status") if payload.get("status") is not None else -1)
        except (TypeError, ValueError):
            status = -1
        if status == 0:
            return "expired", None
        if status == 1:
            return "waiting", None
        if status == 2:
            return "scanned", None
        if status != 4:
            raise NeteaseError("酷狗登录状态无效")
        token = str(payload.get("token") or data.get("token") or "").strip()
        userid = str(payload.get("userid") or data.get("userid") or "").strip()
        if not token or not userid.isdigit():
            raise NeteaseError("酷狗登录响应缺少凭据")
        nickname = str(
            payload.get("username") or payload.get("nickname") or payload.get("nick_name")
            or payload.get("user_name") or f"酷狗用户 {userid}"
        )
        avatar = str(
            payload.get("userpic") or payload.get("user_pic") or payload.get("avatar")
            or payload.get("avatar_url") or payload.get("pic") or payload.get("user_img") or ""
        ).replace("http://", "https://")
        session = {
            "token": token, "userid": userid,
            "t1": str(payload.get("t1") or data.get("t1") or ""),
            "vip_token": str(payload.get("vip_token") or data.get("vip_token") or ""),
            "vip_type": str(payload.get("vip_type") or data.get("vip_type") or 0),
            "nickname": nickname, "avatar": avatar,
            "mid": self._DEVICE_MID, "login_at": str(int(time.time())),
        }
        self._save_session(session)
        return "confirmed", self.saved_account()

    def qr_cancel(self, key: str | None = None) -> None:
        return None

    def _gateway(self, path: str, params: dict, body: dict | None = None, *, router: str = "") -> dict:
        query: dict[str, str] = {
            "dfid": "-", "mid": self._DEVICE_MID, "uuid": "-",
            "appid": "1005", "clientver": "20489", "clienttime": str(int(time.time())),
        }
        query.update({k: str(v) for k, v in (params or {}).items() if v is not None})
        body_text = ""
        if body is not None:
            body_text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        query["signature"] = self._signed_params(query, body_text, self._ANDROID_SALT)
        headers = {
            "User-Agent": self._GATEWAY_UA, "dfid": "-", "mid": self._DEVICE_MID,
            "clienttime": query["clienttime"], "kg-rc": "1", "kg-thash": "5d816a0",
            "kg-rec": "1", "kg-rf": "B9EDA08A64250DEFFBCADDEE00F8F25F", "kg-tid": "255",
        }
        if router:
            headers["x-router"] = router
        if body is not None:
            headers["Content-Type"] = "application/json"
        url = "https://gateway.kugou.com" + path + "?" + urllib.parse.urlencode(query)
        raw = _http_bytes(
            url, headers=headers, data=body_text.encode("utf-8") if body is not None else None,
        ).decode("utf-8", errors="replace")
        # 去掉酷狗偶发的标签包裹再解析
        raw = raw.replace("<!--KG_TAG_RES_START-->", "").replace("<!--KG_TAG_RES_END-->", "").strip()
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise NeteaseError("酷狗网关响应无效") from exc
        code = int(data.get("error_code") or data.get("errcode") or data.get("err_code") or 0)
        if code not in (0, 200):
            raise NeteaseError(str(data.get("errmsg") or data.get("error") or data.get("msg") or f"酷狗网关错误（{code}）"))
        return data

    def fetch_user_playlists(self) -> list[NeteasePlaylist]:
        sess = self._session()
        token, userid = str(sess.get("token") or ""), str(sess.get("userid") or "")
        if not token or not userid.isdigit():
            return []
        data = self._gateway(
            "/v7/get_all_list",
            {"userid": userid, "token": token, "plat": 1},
            {"userid": int(userid), "token": token, "total_ver": 979, "type": 2, "page": 1, "pagesize": 30},
            router="cloudlist.service.kugou.com",
        )
        rows = ((data.get("data") or {}).get("info") or [])
        out: list[NeteasePlaylist] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            pid = str(row.get("list_create_gid") or row.get("gid") or row.get("global_specialid") or row.get("id") or "").strip()
            if not pid:
                continue
            name = html.unescape(str(row.get("listname") or row.get("name") or row.get("specialname") or f"酷狗歌单 {pid}"))
            cover = str(row.get("pic") or row.get("img") or row.get("cover") or "")
            if cover and "{size}" in cover:
                cover = cover.replace("{size}", "300")
            try:
                count = int(row.get("songcount") or row.get("song_count") or row.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            out.append(NeteasePlaylist(
                id=pid, name=name, track_count=count, cover_url=cover.replace("http://", "https://"),
                creator=str(sess.get("nickname") or ""), platform="kugou",
            ))
        return out

    def fetch_playlist_tracks(self, playlist_id: str) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        pid = str(playlist_id or "").strip()
        if not pid:
            raise NeteaseError("酷狗歌单 ID 不能为空")
        if pid.isdigit():
            info = _json_get(
                f"http://mobilecdn.kugou.com/api/v3/special/info?specialid={pid}&format=json"
            )
            global_id = str((info.get("data") or {}).get("global_specialid") or "")
            if not global_id:
                raise NeteaseError("酷狗歌单不存在或不可访问")
            pid = global_id
        data = self._gateway(
            "/pubsongs/v2/get_other_list_file_nofilt",
            {
                "global_collection_id": pid, "begin_idx": 0, "pagesize": 300,
                "area_code": 1, "plat": 1, "type": 1, "mode": 1, "personal_switch": 1,
            },
        )
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        info = payload.get("list_info") if isinstance(payload.get("list_info"), dict) else {}
        cover = str(info.get("pic") or "")
        if "{size}" in cover:
            cover = cover.replace("{size}", "300")
        playlist = NeteasePlaylist(
            id=pid, name=html.unescape(str(info.get("name") or f"酷狗歌单 {pid}")),
            track_count=int(payload.get("count") or 0),
            cover_url=cover.replace("http://", "https://"),
            creator=html.unescape(str(info.get("list_create_username") or "")),
            description=str(info.get("intro") or ""), platform="kugou",
        )
        tracks: list[NeteaseTrack] = []
        for raw in payload.get("songs") or []:
            if not isinstance(raw, dict):
                continue
            h = str(raw.get("hash") or "").strip()
            if not h:
                continue
            name = html.unescape(str(raw.get("name") or raw.get("filename") or h))
            title, artist = name, ""
            if " - " in name:
                artist, title = name.split(" - ", 1)
            singers = raw.get("singerinfo") if isinstance(raw.get("singerinfo"), list) else []
            if singers:
                artist = " / ".join(str(s.get("name") or "").strip() for s in singers if isinstance(s, dict) and s.get("name")) or artist
            albuminfo = raw.get("albuminfo") if isinstance(raw.get("albuminfo"), dict) else {}
            album = albuminfo.get("name") or raw.get("album_name") or ""
            album_id = str(albuminfo.get("id") or raw.get("album_id") or "")
            song_cover = raw.get("cover") or raw.get("img") or (
                f"https://imge.kugou.com/stdmusic/240/{album_id}.jpg" if album_id else ""
            )
            if isinstance(song_cover, str) and "{size}" in song_cover:
                song_cover = song_cover.replace("{size}", "240")
            try:
                dur = int(raw.get("timelen") or 0)
            except (TypeError, ValueError):
                dur = 0
            size = int(raw.get("size") or 0) if str(raw.get("size") or "0").isdigit() else 0
            tracks.append(NeteaseTrack(
                id=h, platform="kugou", title=title or h, artist=artist, album=html.unescape(str(album)),
                album_id=album_id, cover_url=str(song_cover or "").replace("http://", "https://"),
                duration_ms=max(0, dur), qualities=[
                    {"level": "standard", "quality": "标准 128K", "ext": "mp3", "size": size},
                ],
            ))
        return playlist, tracks

    def search_songs(self, query: str, *, limit: int = 30, offset: int = 0) -> tuple[list[NeteaseTrack], bool]:
        keyword = str(query or "").strip()
        if not keyword:
            raise NeteaseError("请输入搜索关键词")
        lim = max(1, min(50, int(limit)))
        page = offset // lim + 1
        url = (
            "http://mobilecdn.kugou.com/api/v3/search/song?format=json&keyword="
            + urllib.parse.quote(keyword) + f"&page={page}&pagesize={lim}&showtype=1"
        )
        data = _json_get(url, headers={"Referer": "https://www.kugou.com/"})
        info = (data.get("data") or {}).get("info") or []
        tracks: list[NeteaseTrack] = []
        for it in info:
            if not isinstance(it, dict):
                continue
            h = str(it.get("hash") or "").strip()
            if not h:
                continue
            filename = str(it.get("filename") or "")
            title = str(it.get("songname") or "").strip()
            if not title and " - " in filename:
                title = filename.split(" - ", 1)[1]
            artist = str(it.get("singername") or "").strip()
            if not artist and " - " in filename:
                artist = filename.split(" - ", 1)[0]
            try:
                duration = int(it.get("duration") or 0) * 1000
            except (TypeError, ValueError):
                duration = 0
            size = int(it.get("filesize") or 0)
            tracks.append(NeteaseTrack(
                id=h, platform="kugou", title=title or h, artist=artist,
                album=str(it.get("album_name") or ""),
                album_id=str(it.get("album_id") or ""),
                cover_url=str(it.get("img") or ""),
                duration_ms=max(0, duration),
                qualities=[{"level": "standard", "quality": "标准 128K", "ext": "mp3", "size": size}],
            ))
        try:
            total = int((data.get("data") or {}).get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        return tracks, bool(total and offset + len(info) < total)

    def fetch_hot_search(self, *, limit: int = 12) -> list[str]:
        url = (
            "http://gateway.kugou.com/api/v3/search/hot_tab"
            "?signature=ee44edb9d7155821412d220bcaf509dd&appid=1005&clientver=10026&plat=0"
        )
        data = _json_get(url, headers={
            "dfid": "1ssiv93oVqMp27cirf2CvoF1",
            "mid": "156798703528610303473757548878786007104",
            "clienttime": "1584257267",
            "x-router": "msearch.kugou.com",
            "user-agent": "Android9-AndroidPhone-10020-130-0-searchrecommendprotocol-wifi",
            "kg-rc": "1",
        })
        if int(data.get("errcode") or 0) != 0:
            raise NeteaseError("酷狗热搜获取失败")
        out: list[str] = []
        for group in (((data.get("data") or {}).get("list")) or []):
            if not isinstance(group, dict):
                continue
            for item in (group.get("keywords") or []):
                if not isinstance(item, dict):
                    continue
                kw = html.unescape(str(item.get("keyword") or "")).strip()
                if kw and kw not in out:
                    out.append(kw)
                if len(out) >= int(limit):
                    return out
        return out

    def fetch_recommended_playlists(self, *, limit: int = 12) -> list[NeteasePlaylist]:
        lim = max(1, min(15, int(limit)))
        body = {
            "appid": 1001, "clienttime": 1566798337219, "clientver": 8275,
            "key": "f1f93580115bb106680d2375f8032d96",
            "mid": "21511157a05844bd085308bc76ef3343", "platform": "pc",
            "userid": "262643156", "return_min": 6, "return_max": 15,
        }
        raw = _http_bytes(
            "http://everydayrec.service.kugou.com/guess_special_recommend",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "User-Agent": "KuGou2012-8275-web_browser_event_handler",
                "Content-Type": "application/json",
            },
        )
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise NeteaseError("酷狗推荐歌单响应无效") from exc
        if int(data.get("status") or 0) != 1:
            raise NeteaseError("酷狗推荐歌单获取失败")
        rows = ((data.get("data") or {}).get("special_list") or [])
        out: list[NeteasePlaylist] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("specialid") or "").strip()
            if not sid:
                continue
            cover = str(row.get("flexible_cover") or row.get("img") or row.get("imgurl") or "")
            if "{size}" in cover:
                cover = cover.replace("{size}", "300")
            out.append(NeteasePlaylist(
                id=sid, name=html.unescape(str(row.get("specialname") or f"酷狗歌单 {sid}")),
                track_count=int(row.get("songcount") or 0),
                cover_url=cover.replace("http://", "https://"),
                creator=html.unescape(str(row.get("nickname") or "")),
                description=str(row.get("intro") or ""), platform="kugou",
                play_count=int(row.get("total_play_count") or row.get("playcount") or 0),
            ))
            if len(out) >= lim:
                break
        if not out:
            raise NeteaseError("酷狗推荐歌单为空")
        return out

    def fetch_daily_playlist(self) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        recs = self.fetch_recommended_playlists(limit=12)
        if not recs:
            raise NeteaseError("酷狗每日推荐暂时不可用")
        pick = recs[date.today().toordinal() % len(recs)]
        detail, tracks = self.fetch_playlist_tracks(pick.id)
        if not tracks:
            raise NeteaseError("酷狗每日推荐歌单为空")
        tracks = tracks[:30]
        daily = NeteasePlaylist(
            id=f"daily:kugou:{pick.id}", name="每日推荐", track_count=len(tracks),
            cover_url=detail.cover_url or pick.cover_url,
            creator="酷狗音乐 · 今日精选", description=f"今日精选 · {pick.name} · {pick.creator}",
            platform="kugou",
        )
        return daily, tracks

    def resolve_best_stream(self, track_id: str, *, levels: list[str] | None = None, media_mid: str = "") -> NeteaseStream:
        h = str(track_id or "").strip()
        if not h:
            raise NeteaseError("酷狗歌曲缺少 hash")
        data = _json_post(
            "http://m.kugou.com/app/i/getSongInfo.php",
            {"cmd": "playInfo", "hash": h, "from": "mkugou"},
            headers={"Host": "m.kugou.com", "User-Agent": "Mozilla/5.0 (Linux; Android 10)"},
        )
        if int(data.get("errcode") or 0) != 0 or int(data.get("status") or 0) not in (0, 1):
            raise NeteaseUnavailableError(str(data.get("error") or "酷狗未返回可用音源"))
        url = str(data.get("url") or "")
        if not url:
            backup = data.get("backup_url")
            if isinstance(backup, list):
                url = next((str(x) for x in backup if x), "")
            elif isinstance(backup, str):
                url = backup
        if not url:
            raise NeteaseUnavailableError(str(data.get("error") or "酷狗未返回可用音源（可能需付费/版权限制）"))
        if not url.lower().startswith(("http://", "https://")):
            raise NeteaseError("酷狗返回了无效音源地址")
        if int(data.get("fileHead") or 0) != 0:
            raise NeteaseUnavailableError("酷狗仅返回了不完整试听片段")
        ext = str(data.get("extName") or "mp3").lower()
        if ext not in {"mp3", "flac", "m4a", "aac", "ogg"}:
            raise NeteaseError(f"酷狗返回了不支持的音频格式：{ext}")
        bitrate = int(data.get("bitRate") or 128)
        return NeteaseStream(
            url=url, level="standard" if bitrate <= 128 else "exhigh",
            quality=f"标准 {bitrate}K" if bitrate <= 128 else f"极高 {bitrate}K",
            fmt=ext, size=int(data.get("fileSize") or 0), platform="kugou",
        )

    def fetch_lyric(self, song_id: str) -> NeteaseLyric:
        return NeteaseLyric()


# ------------------------------------------------------------------------- Kuwo
class KuwoClient(_PublicClient):
    platform = "kuwo"
    supports_account = True
    _KUWO_WX_APPID = "wx41c1275bb3e28427"
    _UA_APP = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"

    def __init__(self, store: ProtectedJSONStore | None = None):
        self._store = store or ProtectedJSONStore(
            Path(app_config.app_home()) / "accounts" / "kuwo.bin"
        )
        self._cookies_cache: dict | None = None
        self._kuwo_jars: dict[str, CookieJar] = {}

    def _cookies(self) -> dict:
        if self._cookies_cache is None:
            try:
                loaded = self._store.load()
                self._cookies_cache = loaded if isinstance(loaded, dict) else {}
            except SecretStoreError:
                self._cookies_cache = {}
        return self._cookies_cache

    def saved_account(self) -> NeteaseAccount:
        c = self._cookies()
        userid = str(c.get("userid") or c.get("kw_userid") or c.get("uid") or "").strip()
        token = str(c.get("token") or c.get("kw_token") or c.get("websid") or c.get("sid") or "").strip()
        if userid and token:
            return NeteaseAccount(
                True, userid, str(c.get("nickname") or c.get("username") or f"酷我用户 {userid}"),
                str(c.get("pic3") or c.get("avatar") or ""),
            )
        return NeteaseAccount()

    def refresh_account(self) -> NeteaseAccount:
        return self.saved_account()

    def logout(self) -> None:
        try:
            self._store.clear()
        except SecretStoreError as exc:
            raise NeteaseError(f"清除酷我凭据失败：{exc}") from exc
        self._cookies_cache = {}
        self._kuwo_jars.clear()

    def qr_start(self) -> QrLoginSession:
        """使用酷我 App 原生扫码。返回的 uid/sid 才能读取 PC 端账号歌单/收藏。"""
        dev_id = uuid.uuid4().hex[:16]
        query = urllib.parse.urlencode({
            "devId": dev_id, "devName": "PC", "src": "mbox", "from": "pc",
            "devType": "pc", "version": "1.0.0",
        })
        data = _json_get(
            "https://i.kuwo.cn/qrlogin/token?" + query,
            headers={"User-Agent": self._UA_APP},
        )
        key = str(data.get("token") or "").strip()
        if int(data.get("ret", -1)) != 0 or not key:
            raise NeteaseError(f"获取酷我扫码登录二维码失败：{data.get('msg') or data.get('ret')}")
        raw = _http_bytes(
            "https://i.kuwo.cn/qrlogin/qrcode/unionPC/" + urllib.parse.quote(key, safe=""),
            headers={"User-Agent": self._UA_APP, "Referer": "https://i.kuwo.cn/"},
        )
        if not raw:
            raise NeteaseError("获取酷我扫码登录二维码图片失败")
        if raw.startswith(b"\x89PNG"):
            png = raw
        else:
            try:
                from PIL import Image
                out = io.BytesIO()
                Image.open(io.BytesIO(raw)).save(out, format="PNG")
                png = out.getvalue()
            except Exception as exc:
                raise NeteaseError("酷我扫码登录二维码图片无效") from exc
        return QrLoginSession(key=key, image_png=png, expires_at=time.monotonic() + 180)

    def qr_poll(self, key: str) -> tuple[str, NeteaseAccount | None]:
        if not key:
            return "expired", None
        try:
            data = _json_get(
                "https://i.kuwo.cn/qrlogin/check/" + urllib.parse.quote(str(key), safe=""),
                headers={"User-Agent": self._UA_APP, "Referer": "https://i.kuwo.cn/"},
            )
        except NeteaseError:
            return "waiting", None
        ret = int(data.get("ret", -1)) if str(data.get("ret", "")).lstrip("-").isdigit() else -1
        if ret == 1001:
            return "waiting", None
        if ret == 1002:
            return "scanned", None
        if ret in (1003, 1004):
            return "expired", None
        # 成功返回可能为 1000/0，uid/sid 可能在 data 或其嵌套 data 中。
        def find_fields(value, wanted: set[str]) -> str:
            if isinstance(value, dict):
                for k, v in value.items():
                    if str(k) in wanted and isinstance(v, (str, int)) and str(v).strip():
                        return str(v).strip()
                for v in value.values():
                    if isinstance(v, dict):
                        found = find_fields(v, wanted)
                        if found:
                            return found
            return ""

        uid = find_fields(data, {"uid", "userid", "userId", "netid", "netId", "kuwoId"})
        sid = find_fields(data, {"sid", "sessionid", "sessionId", "session", "ssid"})
        if not uid or not sid:
            raise NeteaseError(
                f"酷我扫码登录未返回账号凭据（ret={ret}，{data.get('msg') or ''}）"
            )
        nick = find_fields(data, {"nickname", "nickName", "username", "userName", "name"})
        cookies = {
            "userid": uid, "uid": uid, "sid": sid, "t3": "kuwo",
            "nickname": nick or f"酷我用户 {uid}",
        }
        self._store.save(cookies)
        self._cookies_cache = dict(cookies)
        acct = self.saved_account()
        return ("confirmed", acct) if acct.logged_in else ("waiting", None)

    def qr_cancel(self, key: str | None = None) -> None:
        if key:
            self._kuwo_jars.pop(str(key), None)

    def _complete_weixin_login(self, key: str, wx_code: str) -> None:
        jar = self._kuwo_jars.get(key) or CookieJar()
        state = getattr(self, "_kuwo_states", {}).get(key, "")
        callback = "http://i.kuwo.cn/US/platform/WeixinCallback.jsp?f=web&" + urllib.parse.urlencode({
            "code": wx_code, "state": state,
            "callbackUrl": "https://www.kuwo.cn/callback",
        })
        status, headers, body = _web_fetch(
            callback, jar=jar, follow=True,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36"},
        )
        if status != 200:
            raise NeteaseError(f"酷我微信授权回调失败：HTTP {status}")
        # 用授权后的 Cookie 再访问网页版，读取服务端渲染的用户信息探测字段。
        html_text = ""
        try:
            _st, _h, _body = _web_fetch(
                "https://www.kuwo.cn/", jar=jar,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0 Safari/537.36"},
            )
            html_text = _body.decode("utf-8", errors="replace")
        except NeteaseError:
            html_text = body.decode("utf-8", errors="replace")
        cookies: dict[str, str] = {}
        for c in jar:
            if "kuwo.cn" in (c.domain or "") and c.name and c.value:
                cookies[c.name] = c.value
        uid_match = re.search(r'userid:"?(\d+)"?', html_text)
        nick_match = re.search(r'nickname:"([^"]+)"', html_text) or re.search(r'uname3:"([^"]+)"', html_text)
        if uid_match:
            cookies.setdefault("userid", uid_match.group(1))
        if nick_match:
            cookies.setdefault("nickname", nick_match.group(1))
        uid = str(cookies.get("userid") or cookies.get("kw_userid") or cookies.get("uid") or "")
        tok = str(cookies.get("token") or cookies.get("kw_token") or cookies.get("websid") or cookies.get("sid") or "")
        if not uid or not tok:
            raise NeteaseError("酷我微信授权未返回可用登录凭据（授权接口可能已变更）")
        cookies.setdefault("nickname", f"酷我用户 {uid}")
        self._store.save(cookies)
        self._cookies_cache = dict(cookies)

    @staticmethod
    def _parse_formats(text: str) -> list[dict]:
        out: list[dict] = []
        flags = {x.strip().upper() for x in str(text or "").split("|")}
        if "MP3H" in flags:
            out.append({"level": "exhigh", "quality": "极高 320K", "ext": "mp3", "size": 0})
        if "MP3128" in flags or not out:
            out.append({"level": "standard", "quality": "标准 128K", "ext": "mp3", "size": 0})
        return out

    def search_songs(self, query: str, *, limit: int = 30, offset: int = 0) -> tuple[list[NeteaseTrack], bool]:
        keyword = str(query or "").strip()
        if not keyword:
            raise NeteaseError("请输入搜索关键词")
        lim = max(1, min(50, int(limit)))
        page = offset // lim
        params = urllib.parse.urlencode({
            "client": "kt", "all": keyword, "pn": page, "rn": lim, "uid": 0,
            "ver": "kwplayer_ar_9.2.2.1", "vipver": 1, "show_copyright_off": 1,
            "newver": 1, "ft": "music", "cluster": 0, "strategy": 2012,
            "encoding": "utf8", "rformat": "json", "ver2": "kwplayer_ar_9.2.2.1",
        })
        raw = _http_bytes("http://search.kuwo.cn/r.s?" + params, headers={"Referer": "http://www.kuwo.cn/"})
        try:
            data = ast.literal_eval(raw.decode("utf-8", errors="replace"))
        except (ValueError, SyntaxError) as exc:
            raise NeteaseError("酷我搜索响应无法解析") from exc
        rows = data.get("abslist") or []
        tracks: list[NeteaseTrack] = []
        for it in rows:
            if not isinstance(it, dict):
                continue
            rid = str(it.get("DC_TARGETID") or "").strip()
            if not rid:
                rid = str(it.get("MUSICRID") or "").replace("MUSIC_", "").strip()
            if not rid:
                continue
            try:
                duration = int(float(it.get("DURATION") or 0) * 1000)
            except (TypeError, ValueError):
                duration = 0
            pic = str(it.get("web_albumpic_short") or "").strip().lstrip("/")
            cover = f"https://img1.kuwo.cn/star/albumcover/{pic}" if pic else ""
            tracks.append(NeteaseTrack(
                id=rid, platform="kuwo",
                title=html.unescape(str(it.get("NAME") or it.get("SONGNAME") or rid)),
                artist=html.unescape(str(it.get("ARTIST") or "")),
                album=html.unescape(str(it.get("ALBUM") or "")),
                album_id=str(it.get("ALBUMID") or ""),
                cover_url=cover, duration_ms=max(0, duration),
                qualities=self._parse_formats(str(it.get("FORMATS") or "")),
            ))
        try:
            total = int(data.get("TOTAL") or 0)
        except (TypeError, ValueError):
            total = 0
        return tracks, bool(total and offset + len(rows) < total)

    def fetch_hot_search(self, *, limit: int = 12) -> list[str]:
        url = (
            "http://hotword.kuwo.cn/hotword.s?prod=kwplayer_ar_9.3.0.1&corp=kuwo"
            "&newver=2&vipver=9.3.0.1&source=kwplayer_ar_9.3.0.1_40.apk&p2p=1"
            "&notrace=0&uid=0&plat=kwplayer_ar&rformat=json&encoding=utf8&tabid=1"
        )
        raw = _http_bytes(url, headers={"User-Agent": "Dalvik/2.1.0 (Linux; U; Android 9;)"})
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise NeteaseError("酷我热搜响应无效") from exc
        if str(data.get("status") or "") != "ok":
            raise NeteaseError("酷我热搜获取失败")
        out: list[str] = []
        for item in (data.get("tagvalue") or []):
            if not isinstance(item, dict):
                continue
            kw = html.unescape(str(item.get("key") or "")).strip()
            if kw and kw not in out:
                out.append(kw)
            if len(out) >= int(limit):
                break
        return out

    def _kuwo_user_auth(self) -> tuple[str, str]:
        """PC 歌单接口所需 uid/sid；网页微信登录保存的是 websid，同样可作为 sid 使用。"""
        c = self._cookies()
        uid = str(c.get("userid") or c.get("t3kwid") or c.get("kw_userid") or c.get("uid") or "").strip()
        sid = str(c.get("sid") or "").strip()
        if not sid:
            sid = str(c.get("websid") or "").strip()
        return uid, sid

    def _kuwo_pls_get(self, op: str, extra: str = "") -> dict:
        uid, sid = self._kuwo_user_auth()
        if not uid or not sid:
            raise NeteaseError("酷我登录状态缺少账号凭据，请重新登录酷我音乐")
        ts = str(int(time.time() * 1000))
        q = (
            f"op={op}" + (f"&{extra}" if extra else "") +
            "&encode=utf-8&plat=pc&corp=kuwo"
            f"&uid={urllib.parse.quote(uid)}&sid={urllib.parse.quote(sid)}"
            f"&devid=0&prod=MUSIC_9.6.0.0_UG1&ttime={ts}&source=%20"
        )
        return _json_get(
            "http://nplserver.kuwo.cn/pl.svc?" + q,
            headers={"User-Agent": "kwmusic/9.6.0.0"},
        )

    def _kuwo_track_from_row(self, row: dict) -> NeteaseTrack | None:
        if not isinstance(row, dict):
            return None
        rid = str(row.get("id") or row.get("rid") or row.get("DC_TARGETID") or "").strip()
        if not rid:
            return None
        try:
            duration = int(float(row.get("duration") or 0) * 1000)
        except (TypeError, ValueError):
            duration = 0
        cover = str(row.get("albumpic") or row.get("musicPic") or "").replace("http://", "https://")
        if not cover:
            pic_short = str(row.get("web_albumpic_short") or "").strip().lstrip("/")
            cover = f"https://img1.kuwo.cn/star/albumcover/{pic_short}" if pic_short else ""
        return NeteaseTrack(
            id=rid, platform="kuwo",
            title=html.unescape(str(row.get("name") or row.get("SONGNAME") or rid)),
            artist=html.unescape(str(row.get("artist") or row.get("ARTIST") or row.get("AARTIST") or "")),
            album=html.unescape(str(row.get("album") or row.get("ALBUM") or "")),
            album_id=str(row.get("albumid") or row.get("ALBUMID") or ""),
            cover_url=cover, duration_ms=max(0, duration),
            qualities=self._parse_formats(str(row.get("formats") or row.get("FORMATS") or "")),
        )

    def fetch_user_playlists(self) -> list[NeteasePlaylist]:
        if not self.saved_account().logged_in:
            return []
        data = self._kuwo_pls_get("pl3_getuserlists")
        errcode = data.get("errcode")
        if errcode not in (None, 0, "0"):
            raise NeteaseError(f"酷我账号歌单读取失败（errcode={errcode}）")
        rows = data.get("plist") if isinstance(data.get("plist"), list) else []
        account = self.saved_account()
        nick = account.nickname or "酷我用户"
        out: list[NeteasePlaylist] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            typ = str(row.get("type") or "").upper()
            pid = str(row.get("id") or "").strip()
            if not pid or pid in seen:
                continue
            if row.get("hidden") in (1, "1", True):
                continue
            title = html.unescape(str(row.get("title") or "").strip())
            try:
                count = int(row.get("musicnum") or 0)
            except (TypeError, ValueError):
                count = 0
            cover = str(row.get("pic") or "").replace("http://", "https://")
            desc = html.unescape(str(row.get("info") or "").strip())
            try:
                play_count = int(row.get("playnum") or 0)
            except (TypeError, ValueError):
                play_count = 0
            if typ == "MYFAVORITE":
                # 酷我“我的收藏/我喜欢听”是账号内置歌曲收藏列表。
                seen.add(pid)
                out.append(NeteasePlaylist(
                    id=pid, name="我的收藏", track_count=count, cover_url=cover,
                    creator=nick, special_type=5, play_count=play_count,
                    description=title or "我喜欢听", platform="kuwo",
                ))
            elif typ == "GENERAL":
                # GENERAL 同时承载账号保存的自建/收藏歌单。
                if not title and count <= 0:
                    continue
                seen.add(pid)
                out.append(NeteasePlaylist(
                    id=pid, name=title or "自建歌单", track_count=count, cover_url=cover,
                    creator=nick, play_count=play_count, description=desc, platform="kuwo",
                ))
            elif typ in ("PC_DEFAULT", "MOBI_DEFAULT") and count > 0:
                seen.add(pid)
                out.append(NeteasePlaylist(
                    id=pid, name=title or ("默认收藏" if typ == "PC_DEFAULT" else "手机收藏"),
                    track_count=count, cover_url=cover, creator=nick,
                    play_count=play_count, description=desc, platform="kuwo",
                ))
            # RADIO/ORDER/TAG/ARTIST/ALBUM/USER/PLAYLIST 是电台或订阅文件夹，不是歌曲列表。
        out.sort(key=lambda p: 0 if p.is_favorite else 1)
        return out

    def fetch_recommended_playlists(self, *, limit: int = 12) -> list[NeteasePlaylist]:
        lim = max(1, min(36, int(limit)))
        url = (
            "http://wapi.kuwo.cn/api/pc/classify/playlist/getRcmPlayList"
            f"?loginUid=0&loginSid=0&appUid=76039576&pn=1&rn={lim}&order=hot"
        )
        data = _json_get(url, headers={"Referer": "http://www.kuwo.cn/", "User-Agent": "Mozilla/5.0"})
        if int(data.get("code") or 0) != 200:
            raise NeteaseError("酷我推荐歌单获取失败")
        rows = (data.get("data") or {}).get("data") or []
        out: list[NeteasePlaylist] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            pid = str(row.get("id") or "").strip()
            if not pid:
                continue
            img = str(row.get("img") or "").replace("http://", "https://")
            try:
                count = int(row.get("total") or 0)
            except (TypeError, ValueError):
                count = 0
            try:
                listen = int(row.get("listencnt") or 0)
            except (TypeError, ValueError):
                listen = 0
            out.append(NeteasePlaylist(
                id=pid, name=html.unescape(str(row.get("name") or f"酷我歌单 {pid}")),
                track_count=count, cover_url=img, creator=html.unescape(str(row.get("uname") or "")),
                platform="kuwo", play_count=listen, description=str(row.get("desc") or ""),
            ))
        if not out:
            raise NeteaseError("酷我推荐歌单为空")
        return out[:lim]

    def _fetch_kuwo_legacy_playlist_tracks(self, pid: str) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        url = (
            "http://nplserver.kuwo.cn/pl.svc?op=getlistinfo"
            f"&pid={pid}&pn=0&rn=300&encode=utf8&keyset=pl2012&identity=kuwo"
            "&pcmp4=1&vipver=MUSIC_9.0.5.0_W1&newver=1"
        )
        data = _json_get(url, headers={"Referer": "http://www.kuwo.cn/", "User-Agent": "Mozilla/5.0"})
        rows = data.get("musiclist") if isinstance(data.get("musiclist"), list) else []
        if not rows and str(data.get("result") or "") != "ok":
            raise NeteaseError("酷我歌单不存在或不可访问")
        pic = str(data.get("pic") or "").replace("http://", "https://")
        playlist = NeteasePlaylist(
            id=pid, name=html.unescape(str(data.get("title") or f"酷我歌单 {pid}")),
            track_count=int(data.get("total") or len(rows)), cover_url=pic,
            creator=html.unescape(str(data.get("uname") or "")),
            description=str(data.get("info") or ""), platform="kuwo",
            play_count=int(data.get("playnum") or 0),
        )
        tracks = [t for t in (self._kuwo_track_from_row(row) for row in rows) if t is not None]
        return playlist, tracks

    def _fetch_kuwo_user_playlist_tracks(self, pid: str) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        match: NeteasePlaylist | None = None
        try:
            match = next((p for p in self.fetch_user_playlists() if str(p.id) == str(pid)), None)
        except NeteaseError:
            match = None
        data = self._kuwo_pls_get("pl3_getlist", f"pid={urllib.parse.quote(pid)}&sig=0&pn=0&rn=1000")
        errcode = data.get("errcode")
        if errcode not in (None, 0, "0"):
            raise NeteaseError(f"酷我账号歌单读取失败（errcode={errcode}）")
        info = data.get("info") if isinstance(data.get("info"), dict) else {}
        if not info:
            if match is not None:
                return match, []
            raise NeteaseError("酷我歌单为空或不存在")
        rows = info.get("musiclist") if isinstance(info.get("musiclist"), list) else []
        tracks = [t for t in (self._kuwo_track_from_row(row) for row in rows) if t is not None]
        cover = str(info.get("pic") or "").replace("http://", "https://")
        name = html.unescape(str(info.get("title") or "").strip())
        if not name and match is not None:
            name = match.name
        playlist = NeteasePlaylist(
            id=pid, name=name or f"酷我歌单 {pid}",
            track_count=int(info.get("total") or len(tracks)), cover_url=cover,
            creator=html.unescape(str(info.get("uname") or "")) or (match.creator if match else ""),
            special_type=5 if (match is not None and match.is_favorite) else 0,
            play_count=int(info.get("playnum") or 0),
            description=html.unescape(str(info.get("info") or "")), platform="kuwo",
        )
        return playlist, tracks

    def fetch_playlist_tracks(self, playlist_id: str) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        pid = str(playlist_id or "").strip()
        if pid.startswith("daily:kuwo:"):
            pid = pid.split(":")[-1]
        if pid.startswith("digest-") and "__" in pid:
            pid = pid.split("__", 1)[1]
        if not pid.isdigit():
            raise NeteaseError("酷我歌单 ID 无效")
        legacy_playlist: NeteasePlaylist | None = None
        legacy_tracks: list[NeteaseTrack] = []
        legacy_error: Exception | None = None
        try:
            legacy_playlist, legacy_tracks = self._fetch_kuwo_legacy_playlist_tracks(pid)
            if legacy_tracks:
                return legacy_playlist, legacy_tracks
        except Exception as exc:  # noqa: BLE001 - 旧接口失败时尝试 PC 账号接口
            legacy_error = exc
        if self.saved_account().logged_in:
            try:
                return self._fetch_kuwo_user_playlist_tracks(pid)
            except NeteaseError:
                if legacy_playlist is not None:
                    return legacy_playlist, legacy_tracks
                raise
        if legacy_playlist is not None:
            return legacy_playlist, legacy_tracks
        if legacy_error is not None:
            raise legacy_error
        raise NeteaseError("酷我歌单不存在或不可访问")

    def fetch_daily_playlist(self) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        recs = self.fetch_recommended_playlists(limit=12)
        if not recs:
            raise NeteaseError("酷我每日推荐暂时不可用")
        pick = recs[date.today().toordinal() % len(recs)]
        detail, tracks = self.fetch_playlist_tracks(pick.id)
        if not tracks:
            raise NeteaseError("酷我每日推荐歌单为空")
        tracks = tracks[:30]
        daily = NeteasePlaylist(
            id=f"daily:kuwo:{pick.id}", name="每日推荐", track_count=len(tracks),
            cover_url=detail.cover_url or pick.cover_url,
            creator="酷我音乐 · 今日精选", description=f"今日精选 · {pick.name} · {pick.creator}",
            platform="kuwo",
        )
        return daily, tracks

    def _mobi_url(self, rid: str, bitrate: int) -> NeteaseStream | None:
        params = urllib.parse.urlencode({
            "f": "web", "user": str(random.randint(1, 2**32 - 1)),
            "android_id": uuid.uuid4().hex[:16],
            "source": "kwplayer_ar_5.1.0.0_B_jiakong_vh.apk",
            "type": "convert_url_with_sign", "from": "PC", "rid": rid,
            "br": f"{bitrate}kmp3", "format": "mp3",
        })
        raw = _http_bytes(
            "http://mobi.kuwo.cn/mobi.s?" + params,
            headers={"Referer": "http://www.kuwo.cn/", "User-Agent": "okhttp/4.10.0"},
        )
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            return None
        if int(data.get("code") or -1) != 200:
            return None
        payload = data.get("data") or {}
        if int(payload.get("bitrate") or 0) != bitrate or str(payload.get("format") or "") != "mp3":
            return None
        url = str(payload.get("url") or "")
        if not url.lower().startswith(("http://", "https://")):
            return None
        return NeteaseStream(
            url=url, level="exhigh" if bitrate >= 320 else "standard",
            quality=f"极高 {bitrate}K" if bitrate >= 320 else f"标准 {bitrate}K",
            fmt="mp3", size=0, platform="kuwo",
        )

    def resolve_best_stream(self, track_id: str, *, levels: list[str] | None = None, media_mid: str = "") -> NeteaseStream:
        rid = str(track_id or "").strip()
        if not rid.isdigit():
            raise NeteaseError("酷我歌曲 ID 无效")
        want_320 = not levels or any(str(x).lower() in {"exhigh", "lossless", "hires"} for x in levels)
        for bitrate in ([320, 128] if want_320 else [128]):
            stream = self._mobi_url(rid, bitrate)
            if stream is not None:
                return stream
        raise NeteaseUnavailableError("酷我未返回可用播放直链（可能需 VIP/版权限制）")

    def fetch_lyric(self, song_id: str) -> NeteaseLyric:
        rid = str(song_id or "").strip()
        if not rid.isdigit():
            return NeteaseLyric()
        try:
            data = _json_get(
                f"https://m.kuwo.cn/newh5/singles/songinfoandlrc?musicId={rid}&httpsStatus=1",
                headers={"Referer": "https://m.kuwo.cn/"},
            )
        except NeteaseError:
            return NeteaseLyric()
        rows = ((data.get("data") or {}).get("lrclist") or [])
        lines: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                t = float(row.get("time") or 0)
            except (TypeError, ValueError):
                t = 0.0
            text = str(row.get("lineLyric") or "")
            if text:
                mm, ss = divmod(t, 60)
                lines.append(f"[{int(mm):02d}:{ss:05.2f}]{text}")
        return NeteaseLyric(lrc="\n".join(lines))


def make_music_client(platform: str):
    """按平台创建客户端；netease 返回完整账号客户端，其余返回公开客户端。"""
    key = str(platform or "netease").strip().lower()
    if key == "netease":
        from .netease_music import NeteaseClient
        return NeteaseClient()
    if key == "qqmusic":
        return QQMusicClient()
    if key == "kugou":
        return KugouClient()
    if key == "kuwo":
        return KuwoClient()
    raise NeteaseError(f"未知音乐平台：{platform}")
