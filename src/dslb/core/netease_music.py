"""网易云音乐 POC 客户端：扫码/手动 Cookie 登录、只读歌单与喜爱、搜索、取流。

设计参考 `references/HotDownloader/crates/hotdownloader-core/src/platforms/netease`（Apache-2.0/MIT 源码快照，
仅做协议与流程研究，未编译/未运行其 Rust 代码）；本模块为 DSLB 的 Python 原生实现。
账号 Cookie 只存 Windows DPAPI 加密文件，不写入 Vault/日志/任务记录。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import random
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from Crypto.Cipher import AES

from .. import config as app_config
from .secret_store import ProtectedJSONStore, SecretStoreError

# ---------------------------------------------------------------------------
# public data model
# ---------------------------------------------------------------------------


class NeteaseError(RuntimeError):
    """网易云客户端错误基类。"""


class NeteaseNetworkError(NeteaseError):
    pass


class NeteaseResponseError(NeteaseError):
    pass


class NeteaseAuthError(NeteaseError):
    pass


class NeteaseTrialError(NeteaseError):
    pass


class NeteaseUnavailableError(NeteaseError):
    pass


class NeteaseApiError(NeteaseError):
    def __init__(self, code: int, message: str):
        self.code = int(code)
        self.platform_message = str(message or "")
        super().__init__(f"网易云请求失败 ({self.code}): {self.platform_message or '平台拒绝请求'}")


@dataclass
class NeteaseAccount:
    logged_in: bool = False
    userid: str = ""
    nickname: str = ""
    avatar_url: str = ""


@dataclass
class NeteasePlaylist:
    id: str
    name: str
    track_count: int = 0
    cover_url: str = ""
    creator: str = ""
    special_type: int = 0
    play_count: int = 0
    description: str = ""
    creator_id: str = ""
    platform: str = "netease"

    @property
    def is_favorite(self) -> bool:
        return self.special_type == 5


@dataclass
class NeteaseTrack:
    id: str
    title: str
    artist: str = ""
    album: str = ""
    album_id: str = ""
    cover_url: str = ""
    duration_ms: int = 0
    qualities: list[dict[str, Any]] = field(default_factory=list)
    track_no: int | None = None
    disc_no: int | None = None
    year: str = ""
    publish_time: int = 0
    platform: str = "netease"
    media_mid: str = ""


@dataclass
class NeteaseStream:
    url: str
    level: str
    quality: str
    fmt: str
    size: int = 0
    requested_level: str = ""
    platform: str = "netease"


@dataclass
class NeteaseLyric:
    lrc: str = ""
    translation: str = ""
    romalrc: str = ""
    instrumental: bool = False


@dataclass
class QrLoginSession:
    key: str
    image_png: bytes
    expires_at: float


# ---------------------------------------------------------------------------
# crypto: WEAPI / EAPI (ported protocol helpers from HotDownloader, Apache/MIT)
# ---------------------------------------------------------------------------

API_BASE = "https://music.163.com"
EAPI_BASE = "https://interface.music.163.com/eapi"
EAPI_PC_BASE = "https://interfacepc.music.163.com/eapi"
_EAPI_PC_UA = (
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Safari/537.36 Chrome/91.0.4472.164 "
    "NeteaseMusicDesktop/3.1.29.205117"
)
WEAPI_IV = b"0102030405060708"
WEAPI_SECRET_KEY = b"0CoJUm6Qyw8W8jud"
EAPI_KEY = b"e82ckenh8dichen8"
_WEAPI_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_WEAPI_MODULUS = int(
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa76d2e4"
    "17629ec4ee341f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575"
    "cce10b424d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7",
    16,
)
_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 DSLB/0.38"
)


def _aes_cbc_encrypt(text: bytes, key: bytes, iv: bytes = WEAPI_IV) -> bytes:
    pad = 16 - (len(text) % 16)
    padded = text + bytes([pad]) * pad
    return AES.new(key, AES.MODE_CBC, iv).encrypt(padded)


def weapi_payload(data: dict[str, Any]) -> dict[str, str]:
    """生成 music.163.com/weapi 的 params/encSecKey 表单。"""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    first = base64.b64encode(_aes_cbc_encrypt(text, WEAPI_SECRET_KEY)).decode("ascii")
    secret = "".join(secrets.choice(_WEAPI_ALPHABET) for _ in range(16)).encode("ascii")
    params = base64.b64encode(_aes_cbc_encrypt(first.encode("ascii"), secret)).decode("ascii")
    reversed_secret = int.from_bytes(secret[::-1], "big")
    encrypted = pow(reversed_secret, 65537, _WEAPI_MODULUS)
    return {"params": params, "encSecKey": f"{encrypted:0256x}"}


def eapi_params(path: str, data: dict[str, Any]) -> str:
    """生成 interface.music.163.com/eapi 的 params（path 需保留 /api 前缀，与参考一致）。"""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.md5(f"nobody{path}use{text}md5forencrypt".encode("utf-8")).hexdigest()
    payload = f"{path}-36cd479b6b5-{text}-36cd479b6b5-{digest}".encode("utf-8")
    pad = 16 - (len(payload) % 16)
    payload += bytes([pad]) * pad
    return AES.new(EAPI_KEY, AES.MODE_ECB).encrypt(payload).hex().upper()


def decode_netease_response(raw: bytes) -> dict[str, Any]:
    """接受明文 JSON 或 EAPI 的 AES-ECB 加密响应，统一返回 dict。"""
    try:
        obj = json.loads(raw.decode("utf-8"))
        if isinstance(obj, dict):
            return obj
    except (UnicodeDecodeError, ValueError):
        pass
    if not raw or len(raw) % 16:
        raise NeteaseResponseError("网易云响应格式无效")
    try:
        plain = AES.new(EAPI_KEY, AES.MODE_ECB).decrypt(raw)
    except Exception as exc:
        raise NeteaseResponseError("网易云响应解密失败") from exc
    pad = int(plain[-1]) if plain else 0
    if pad <= 0 or pad > 16 or plain[-pad:] != bytes([pad]) * pad:
        raise NeteaseResponseError("网易云响应填充无效")
    try:
        obj = json.loads(plain[:-pad].decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise NeteaseResponseError("网易云响应不是有效 JSON") from exc
    if not isinstance(obj, dict):
        raise NeteaseResponseError("网易云响应格式无效")
    return obj


# ---------------------------------------------------------------------------
# cookie helpers
# ---------------------------------------------------------------------------


def cookie_value(cookie: str, name: str) -> str:
    for part in str(cookie or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key.strip() == name:
            return value.strip()
    return ""


def parse_set_cookies(headers: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for header in headers or []:
        first = str(header).split(";", 1)[0]
        if "=" not in first:
            continue
        name, value = first.split("=", 1)
        name = name.strip()
        if name:
            out[name] = value.strip()
    return out


def merge_cookie(left: str, right: str | dict[str, str]) -> str:
    merged: dict[str, str] = {}
    for part in str(left or "").split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            if key.strip():
                merged[key.strip()] = value.strip()
    if isinstance(right, dict):
        items = right.items()
    else:
        items = []
        for part in str(right or "").split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                items.append((key.strip(), value.strip()))
    for key, value in items:
        if key:
            merged[key] = value
    return "; ".join(f"{key}={value}" for key, value in merged.items())


def normalize_cookie_input(text: str) -> str:
    raw = str(text or "").strip()
    if raw[:7].lower() == "cookie:":
        raw = raw[7:].lstrip()
    if not raw:
        raise NeteaseAuthError("请粘贴网易云 Cookie（需包含 MUSIC_U）")
    if len(raw) > 16384 or any(ord(ch) < 32 or ord(ch) > 126 for ch in raw):
        raise NeteaseAuthError("Cookie 含非法字符或过长")
    cookie = merge_cookie(raw, "")
    if not cookie_value(cookie, "MUSIC_U"):
        raise NeteaseAuthError("请输入包含 MUSIC_U 的有效网易云 Cookie")
    return cookie


# ---------------------------------------------------------------------------
# HTTP transport
# ---------------------------------------------------------------------------


@dataclass
class HttpResponse:
    status: int
    body: bytes
    set_cookies: list[str] = field(default_factory=list)


class UrllibTransport:
    """真实网络传输；可用测试替身替换。"""

    def __init__(self, timeout: float = 12.0):
        self.timeout = float(timeout)

    def post_form(self, url: str, form: dict[str, str], headers: dict[str, str]) -> HttpResponse:
        body = urllib.parse.urlencode(form).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                return HttpResponse(resp.status, raw, list(resp.headers.get_all("Set-Cookie") or []))
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
            except Exception:
                raw = b""
            status = int(exc.code)
            raise NeteaseNetworkError(f"网易云 HTTP 请求失败 ({status})") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise NeteaseNetworkError(f"网易云网络请求失败: {exc}") from exc


# ---------------------------------------------------------------------------
# quality table
# ---------------------------------------------------------------------------

LEVEL_ORDER: tuple[str, ...] = (
    "jymaster", "sky", "jyeffect", "hires", "lossless", "exhigh", "standard",
)
LEVEL_INFO: dict[str, tuple[str, str, str]] = {
    # level: (human label, file ext, song detail field)
    "standard": ("标准 128K", "mp3", "l"),
    "exhigh": ("极高 320K", "mp3", "h"),
    "lossless": ("无损 FLAC", "flac", "sq"),
    "hires": ("Hi-Res FLAC", "flac", "hr"),
    "jyeffect": ("高清环绕声", "flac", "je"),
    "sky": ("沉浸环绕声", "flac", "sk"),
    "jymaster": ("超清母带", "flac", "jm"),
}
LEVEL_LABELS: dict[str, str] = {k: v[0] for k, v in LEVEL_INFO.items()}
_ALLOWED_FORMATS = {"mp3", "flac", "m4a", "aac", "ogg"}


def levels_from_qualities(qualities: list[dict[str, Any]] | None) -> list[str]:
    """把歌曲详情里的可用档位转为从高到低的请求顺序；无信息则返回全部档位。"""
    found: list[str] = []
    for q in qualities or []:
        level = str((q or {}).get("level") or "")
        if level in LEVEL_INFO and level not in found:
            found.append(level)
    if not found:
        return list(LEVEL_ORDER)
    return [level for level in LEVEL_ORDER if level in found] + [
        level for level in found if level not in LEVEL_ORDER
    ]


def quality_summary(track: NeteaseTrack) -> str:
    levels: list[str] = []
    for q in track.qualities:
        level = str((q or {}).get("level") or "")
        label = LEVEL_LABELS.get(level)
        if label and label not in levels:
            levels.append(label)
    return " / ".join(levels)


# ---------------------------------------------------------------------------
# parser helpers
# ---------------------------------------------------------------------------


def _artist_names(obj: dict[str, Any]) -> str:
    artists = obj.get("ar")
    if not isinstance(artists, list):
        artists = obj.get("artists") if isinstance(obj.get("artists"), list) else []
    names = [str(a.get("name") or "").strip() for a in artists if isinstance(a, dict)]
    return " / ".join(n for n in names if n)


def parse_track(obj: dict[str, Any]) -> NeteaseTrack | None:
    if not isinstance(obj, dict):
        return None
    sid = obj.get("id")
    if sid is None or str(sid).strip() == "":
        return None
    album = obj.get("al") if isinstance(obj.get("al"), dict) else (
        obj.get("album") if isinstance(obj.get("album"), dict) else {}
    )
    qualities: list[dict[str, Any]] = []
    for level in LEVEL_ORDER:
        label, ext, fieldname = LEVEL_INFO[level]
        size_obj = obj.get(fieldname) if isinstance(obj.get(fieldname), dict) else {}
        try:
            size = int(size_obj.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if size > 0:
            qualities.append({"level": level, "quality": label, "ext": ext, "size": size})
    # 保持由高到低的档位顺序，方便界面直接展示第一个
    qualities.sort(key=lambda q: LEVEL_ORDER.index(q["level"]))
    try:
        duration = int(obj.get("dt") or obj.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0
    track_no: int | None = None
    disc_no: int | None = None
    for attr, raw in (("track_no", obj.get("no")), ("disc_no", obj.get("cd"))):
        try:
            val = int(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            val = None
        if attr == "track_no":
            track_no = val if val and val > 0 else None
        else:
            disc_no = val if val and val > 0 else None
    try:
        publish_time = int(album.get("publishTime") or obj.get("publishTime") or 0)
    except (TypeError, ValueError):
        publish_time = 0
    year = time.strftime("%Y", time.localtime(publish_time / 1000)) if publish_time > 0 else ""
    return NeteaseTrack(
        id=str(sid),
        title=str(obj.get("name") or "").strip() or f"歌曲 {sid}",
        artist=_artist_names(obj),
        album=str(album.get("name") or "").strip(),
        album_id=str(album.get("id") or ""),
        cover_url=str(album.get("picUrl") or obj.get("picUrl") or ""),
        duration_ms=max(0, duration),
        qualities=qualities,
        track_no=track_no,
        disc_no=disc_no,
        year=year,
        publish_time=max(0, publish_time),
    )


def parse_playlist(obj: dict[str, Any]) -> NeteasePlaylist | None:
    if not isinstance(obj, dict) or obj.get("id") is None:
        return None
    creator = obj.get("creator") if isinstance(obj.get("creator"), dict) else {}
    try:
        special = int(obj.get("specialType") or 0)
    except (TypeError, ValueError):
        special = 0
    return NeteasePlaylist(
        id=str(obj.get("id")),
        name=str(obj.get("name") or "").strip() or f"歌单 {obj.get('id')}",
        track_count=int(obj.get("trackCount") or 0),
        cover_url=str(obj.get("coverImgUrl") or obj.get("picUrl") or ""),
        creator=str(creator.get("nickname") or ""),
        creator_id=str(creator.get("userId") or ""),
        special_type=special,
        play_count=int(obj.get("playCount") or 0),
        description=str(obj.get("description") or ""),
    )


def normalize_lyric_text(raw: str) -> str:
    """兼容网易云 lyric/v1 的混合格式：前段逐字 JSON 行 + 常规 LRC 行。"""
    lines: list[str] = []
    for line in str(raw or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                obj = json.loads(stripped)
            except ValueError:
                lines.append(line)
                continue
            chunk = obj.get("c")
            if isinstance(chunk, list):
                text = "".join(str(seg.get("tx") or "") for seg in chunk if isinstance(seg, dict))
                if text:
                    try:
                        t_ms = int(obj.get("t") or 0)
                    except (TypeError, ValueError):
                        t_ms = 0
                    if t_ms >= 0:
                        total_cs = t_ms // 10
                        mm, rem = divmod(total_cs, 6000)
                        ss, cs = divmod(rem, 100)
                        lines.append(f"[{mm:02d}:{ss:02d}.{cs:02d}]{text}")
                    else:
                        lines.append(text)
                    continue
        lines.append(line)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------


class NeteaseClient:
    def __init__(
        self,
        *,
        store: ProtectedJSONStore | None = None,
        transport: UrllibTransport | None = None,
        http_timeout: float = 12.0,
        qr_timeout: float = 180.0,
    ):
        self.store = store or ProtectedJSONStore(
            Path(app_config.app_home()) / "accounts" / "netease.bin"
        )
        self.transport = transport or UrllibTransport(timeout=http_timeout)
        self.qr_timeout = float(qr_timeout)
        self._qr: dict[str, Any] | None = None
        self._anonymous_cookie: str = ""
        self._anonymous_at: float = 0.0
        self._device_cache: dict[str, str] | None = None
        self._device_store: ProtectedJSONStore | None = None

    # ---------------------------------------------------------------- session
    def saved_account(self) -> NeteaseAccount:
        try:
            data = self.store.load()
        except SecretStoreError:
            return NeteaseAccount()
        if not data.get("cookie") or not cookie_value(str(data.get("cookie")), "MUSIC_U"):
            return NeteaseAccount()
        return NeteaseAccount(
            logged_in=True,
            userid=str(data.get("userid") or ""),
            nickname=str(data.get("nickname") or ""),
            avatar_url=str(data.get("avatar_url") or ""),
        )

    def _stored_cookie(self) -> str:
        try:
            data = self.store.load()
        except SecretStoreError:
            return ""
        cookie = str(data.get("cookie") or "")
        return cookie if cookie_value(cookie, "MUSIC_U") else ""

    def _save_account(self, cookie: str, account: NeteaseAccount) -> None:
        self.store.save({
            "cookie": cookie,
            "userid": account.userid,
            "nickname": account.nickname,
            "avatar_url": account.avatar_url,
            "updated_at": time.time(),
        })

    def logout(self) -> None:
        self._qr = None
        self._anonymous_cookie = ""
        self._anonymous_at = 0.0
        self.store.clear()

    # ------------------------------------------------------- device identity
    def _device_identity(self) -> dict[str, str]:
        """稳定的桌面客户端设备指纹（随机生成一次并持久化，非账号凭据）。"""
        if self._device_cache is not None:
            return self._device_cache
        path = getattr(self.store, "path", None)
        data: dict[str, Any] = {}
        self._device_store = None
        if path is not None:
            self._device_store = ProtectedJSONStore(Path(path).parent / "netease_device.bin")
            try:
                data = self._device_store.load()
            except SecretStoreError:
                data = {}
        changed = False
        now_ms = int(time.time() * 1000)
        if not data.get("deviceId"):
            # 与 SPlayer-Next 一致：52 位大写十六进制，进程/设备稳定。
            data["deviceId"] = secrets.token_hex(26).upper()
            changed = True
        nuid = str(data.get("_ntes_nuid") or "")
        if not nuid:
            nuid = secrets.token_hex(16)
            data["_ntes_nuid"] = nuid
            changed = True
        if not data.get("_ntes_nnid"):
            data["_ntes_nnid"] = f"{nuid},{now_ms}"
            changed = True
        if not data.get("WNMCID"):
            letters = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(6))
            data["WNMCID"] = f"{letters}.{now_ms}.01.0"
            changed = True
        defaults = {
            "WEVNSM": "1.0.0", "os": "pc", "appver": "3.1.29.205117",
            "osver": "Microsoft-Windows-10-Professional-build-19045-64bit",
            "channel": "netease", "versioncode": "140", "resolution": "1920x1080",
            "buildver": str(now_ms // 1000),
        }
        for key, value in defaults.items():
            if not data.get(key):
                data[key] = value
                changed = True
        if changed and self._device_store is not None:
            try:
                self._device_store.save(data)
            except SecretStoreError:
                pass
        self._device_cache = {str(k): str(v) for k, v in data.items()}
        return self._device_cache

    def _remember_device_nmtid(self, set_cookies: list[str]) -> None:
        cookies = parse_set_cookies(set_cookies or [])
        nmtid = cookies.get("NMTID", "")
        if not nmtid:
            return
        dev = self._device_identity()
        if dev.get("NMTID") == nmtid:
            return
        dev["NMTID"] = nmtid
        if self._device_store is not None:
            try:
                self._device_store.save(dev)
            except SecretStoreError:
                pass

    def account_status(self, cookie: str | None = None) -> NeteaseAccount:
        cookie = cookie if cookie is not None else self._stored_cookie()
        if not cookie:
            raise NeteaseAuthError("请先登录网易云音乐")
        last_error: NeteaseError | None = None
        for path in ("/api/nuser/account/get", "/api/w/nuser/account/get"):
            try:
                data, _ = self._weapi_request(path, {}, cookie=cookie)
            except NeteaseError as exc:
                last_error = exc
                continue
            account = self._account_from_data(data)
            if account is not None:
                return account
        if last_error is not None and not isinstance(last_error, NeteaseApiError):
            raise last_error
        raise NeteaseAuthError("网易云登录已失效，请重新扫码或导入 Cookie")

    @staticmethod
    def _account_from_data(data: dict[str, Any]) -> NeteaseAccount | None:
        profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
        account = data.get("account") if isinstance(data.get("account"), dict) else {}
        if account.get("anonimousUser") is True:
            return None
        uid = ""
        if profile.get("userId") is not None:
            uid = str(profile.get("userId"))
        elif account.get("id") is not None and account.get("anonimousUser") is False:
            uid = str(account.get("id"))
        if not uid or uid == "0":
            if data.get("profile") is None and not account:
                return None
            return None
        return NeteaseAccount(
            logged_in=True,
            userid=uid,
            nickname=str(profile.get("nickname") or ""),
            avatar_url=str(profile.get("avatarUrl") or ""),
        )

    def refresh_account(self) -> NeteaseAccount:
        saved = self.saved_account()
        if not saved.logged_in:
            raise NeteaseAuthError("请先登录网易云音乐")
        cookie = self._stored_cookie()
        account = self.account_status(cookie)
        self._save_account(cookie, account)
        return account

    def import_cookie(self, text: str) -> NeteaseAccount:
        cookie = normalize_cookie_input(text)
        account = self.account_status(cookie)
        self._save_account(cookie, account)
        return account

    # ------------------------------------------------------------- QR login
    @staticmethod
    def qr_image_png(url: str) -> bytes:
        try:
            import qrcode
        except Exception as exc:  # pragma: no cover - dependency missing
            raise NeteaseError("缺少二维码生成依赖 qrcode") from exc
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=7, border=2)
        qr.add_data(url)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()

    @staticmethod
    def _translate_qr_error(exc: NeteaseApiError) -> NeteaseError:
        if exc.code == 8821:
            return NeteaseAuthError(
                "当前账号的扫码登录受到网易云风控限制，请在网易云音乐网页版登录后导入 Cookie。"
            )
        return exc

    def qr_start(self) -> QrLoginSession:
        try:
            # EAPI 扫码必须带完整稳定的桌面客户端设备指纹（对齐 SPlayer-Next）；
            # 精简/临时指纹会被网易云判为设备环境异常或 8821 风控。
            data, set_cookies = self._eapi_request(
                "/api/login/qrcode/unikey", {"type": 3}, cookie="",
                allow_codes=(800, 801, 802, 803), full_device=True,
            )
        except NeteaseApiError as exc:
            raise self._translate_qr_error(exc) from exc
        key = str(data.get("unikey") or "").strip()
        if not key:
            raise NeteaseResponseError("网易云未返回二维码 key")
        cookie = merge_cookie("", parse_set_cookies(set_cookies))
        expires_at = time.monotonic() + self.qr_timeout
        self._qr = {"key": key, "cookie": cookie, "expires_at": expires_at}
        url = f"https://music.163.com/login?codekey={key}"
        return QrLoginSession(key=key, image_png=self.qr_image_png(url), expires_at=expires_at)

    def qr_cancel(self, key: str | None = None) -> None:
        if self._qr and (key is None or self._qr.get("key") == key):
            self._qr = None

    def qr_poll(self, key: str) -> tuple[str, NeteaseAccount | None]:
        """返回 (status, account)；status ∈ waiting/scanned/confirmed/expired。"""
        qr = self._qr
        if not qr or qr.get("key") != key or time.monotonic() > float(qr.get("expires_at") or 0):
            self._qr = None
            return "expired", None
        try:
            data, set_cookies = self._eapi_request(
                "/api/login/qrcode/client/login", {"key": key, "type": 3},
                cookie=str(qr.get("cookie") or ""), allow_codes=(800, 801, 802, 803),
                full_device=True,
            )
        except NeteaseApiError as exc:
            raise self._translate_qr_error(exc) from exc
        cookie = merge_cookie(str(qr.get("cookie") or ""), parse_set_cookies(set_cookies))
        if isinstance(data.get("cookie"), str) and data.get("cookie"):
            cookie = merge_cookie(cookie, data["cookie"])
        qr["cookie"] = cookie
        code = int(data.get("code") or 0)
        if code == 803:
            if not cookie_value(cookie, "MUSIC_U"):
                raise NeteaseAuthError("网易云登录未返回有效 MUSIC_U")
            # 803 已代表平台确认授权：先持久化 Cookie，再做账号资料校验；资料接口
            # 偶发网络错误不能把已成功的登录卡在二维码界面。
            account = NeteaseAccount(logged_in=True)
            try:
                account = self.account_status(cookie)
            except NeteaseError:
                pass
            self._save_account(cookie, account)
            self._qr = None
            return "confirmed", account
        if code == 800:
            self._qr = None
            return "expired", None
        if code == 802:
            return "scanned", None
        if code == 801:
            return "waiting", None
        raise NeteaseResponseError(f"网易云返回未知扫码状态 ({code})")

    # ---------------------------------------------------------------- HTTP
    def _headers(self, cookie: str = "") -> dict[str, str]:
        headers = {"User-Agent": _DEFAULT_UA, "Referer": "https://music.163.com/"}
        if cookie:
            headers["Cookie"] = cookie
        return headers

    def _post_form(
        self, url: str, form: dict[str, str], cookie: str = "",
        *, headers: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], list[str]]:
        try:
            resp = self.transport.post_form(url, form, dict(headers) if headers is not None else self._headers(cookie))
        except NeteaseError:
            raise
        except Exception as exc:
            raise NeteaseNetworkError(f"网易云网络请求失败: {exc}") from exc
        if int(resp.status) < 200 or int(resp.status) >= 300:
            raise NeteaseNetworkError(f"网易云 HTTP 请求失败 ({resp.status})")
        data = decode_netease_response(resp.body)
        return data, list(resp.set_cookies or [])

    @staticmethod
    def _check_code(data: dict[str, Any], allow_codes: tuple[int, ...] = ()) -> None:
        try:
            code = int(data.get("code", 200))
        except (TypeError, ValueError):
            code = 200
        if code != 200 and code not in allow_codes:
            message = str(data.get("message") or data.get("msg") or "平台拒绝请求")
            raise NeteaseApiError(code, message)

    def _weapi_request(
        self, path: str, data: dict[str, Any], *, cookie: str = "",
        allow_codes: tuple[int, ...] = (),
    ) -> tuple[dict[str, Any], list[str]]:
        if not path.startswith("/api"):
            raise ValueError("网易云 API 路径必须以 /api 开头")
        payload = dict(data)
        payload["csrf_token"] = cookie_value(cookie, "__csrf")
        url = API_BASE + "/weapi" + path[4:]
        raw, set_cookies = self._post_form(url, weapi_payload(payload), cookie)
        self._check_code(raw, allow_codes)
        return raw, set_cookies

    def _eapi_request(
        self, path: str, data: dict[str, Any], *, cookie: str = "",
        allow_codes: tuple[int, ...] = (), full_device: bool = False,
    ) -> tuple[dict[str, Any], list[str]]:
        if not path.startswith("/api"):
            raise ValueError("网易云 API 路径必须以 /api 开头")
        if full_device:
            dev = self._device_identity()
            device_cookie = "; ".join(
                f"{k}={v}" for k, v in (
                    ("_ntes_nuid", dev.get("_ntes_nuid", "")),
                    ("_ntes_nnid", dev.get("_ntes_nnid", "")),
                    ("WNMCID", dev.get("WNMCID", "")),
                    ("WEVNSM", dev.get("WEVNSM", "")),
                    ("NMTID", dev.get("NMTID", "")),
                ) if v
            )
            merged = merge_cookie(device_cookie, cookie)
            header: dict[str, Any] = {
                "osver": dev.get("osver", ""),
                "deviceId": dev.get("deviceId", ""),
                "os": dev.get("os", "pc"),
                "appver": dev.get("appver", ""),
                "versioncode": dev.get("versioncode", "140"),
                "mobilename": "",
                "buildver": dev.get("buildver", str(int(time.time()))),
                "resolution": dev.get("resolution", "1920x1080"),
                "__csrf": cookie_value(merged, "__csrf"),
                "channel": dev.get("channel", "netease"),
                "requestId": f"{int(time.time() * 1000)}_{random.randint(0, 999):04d}",
            }
            for key in ("MUSIC_U", "MUSIC_A", "NMTID"):
                value = cookie_value(merged, key)
                if value:
                    header[key] = value
            header_cookie = "; ".join(f"{k}={v}" for k, v in header.items())
            payload = dict(data)
            payload["header"] = header
            form = {"params": eapi_params(path, payload)}
            headers = self._headers("")
            headers["Cookie"] = header_cookie
            headers["User-Agent"] = _EAPI_PC_UA
            raw, set_cookies = self._post_form(EAPI_PC_BASE + path[4:], form, headers=headers)
            self._remember_device_nmtid(set_cookies)
            self._check_code(raw, allow_codes)
            return raw, set_cookies
        header: dict[str, Any] = {
            "os": "android", "appver": "8.10.05", "osver": "12",
            "versioncode": "140", "resolution": "1920x1080",
            "__csrf": cookie_value(cookie, "__csrf"),
            "requestId": f"{int(time.time() * 1000)}_{random.randint(0, 65535)}",
        }
        for key in ("MUSIC_U", "MUSIC_A"):
            value = cookie_value(cookie, key)
            if value:
                header[key] = value
        nmtid = cookie_value(cookie, "NMTID")
        if nmtid:
            header["NMTID"] = nmtid
        header_cookie = "; ".join(f"{k}={v}" for k, v in header.items())
        payload = dict(data)
        payload["header"] = header
        form = {"params": eapi_params(path, payload)}
        raw, set_cookies = self._post_form(EAPI_BASE + path[4:], form, header_cookie)
        self._check_code(raw, allow_codes)
        return raw, set_cookies

    def _anonymous_cookie_value(self) -> str:
        if self._anonymous_cookie and time.monotonic() - self._anonymous_at < 3600:
            return self._anonymous_cookie
        device = b"NMUSIC"
        salt = b"3go8&$833h0k(2)2"
        xored = bytes(b ^ salt[i % len(salt)] for i, b in enumerate(device))
        digest = base64.b64encode(hashlib.md5(xored).digest()).decode("ascii")
        username = base64.b64encode(f"NMUSIC {digest}".encode("ascii")).decode("ascii")
        data, set_cookies = self._weapi_request(
            "/api/register/anonimous", {"username": username}, cookie="os=iOS",
        )
        cookie = merge_cookie("os=iOS", parse_set_cookies(set_cookies))
        if not cookie_value(cookie, "MUSIC_A"):
            raise NeteaseAuthError("网易云未返回游客会话，请登录后重试")
        self._anonymous_cookie = cookie
        self._anonymous_at = time.monotonic()
        return cookie

    def _access_cookie(self) -> str:
        stored = self._stored_cookie()
        if stored:
            return stored
        return self._anonymous_cookie_value()

    # ------------------------------------------------------------ read APIs
    def fetch_user_playlists(self) -> list[NeteasePlaylist]:
        cookie = self._stored_cookie()
        if not cookie:
            raise NeteaseAuthError("请先登录网易云音乐")
        account = self.saved_account()
        uid = account.userid
        if not uid:
            account = self.account_status(cookie)
            self._save_account(cookie, account)
            uid = account.userid
        result: list[NeteasePlaylist] = []
        offset = 0
        for _page in range(50):
            data, _ = self._weapi_request(
                "/api/user/playlist",
                {"uid": int(uid), "limit": 100, "offset": offset, "includeVideo": True},
                cookie=cookie,
            )
            rows = data.get("playlist")
            if not isinstance(rows, list):
                raise NeteaseResponseError("网易云用户歌单列表缺失")
            for row in rows:
                parsed = parse_playlist(row)
                if parsed is None:
                    continue
                owner_ok = parsed.creator_id == str(uid)
                if owner_ok or parsed.is_favorite:
                    if parsed.id not in {p.id for p in result}:
                        result.append(parsed)
            if not bool(data.get("more")):
                break
            if not rows:
                raise NeteaseResponseError("网易云用户歌单分页未返回数据")
            offset += len(rows)
        result.sort(key=lambda p: (0 if p.is_favorite else 1))
        return result

    def _fetch_song_details(self, ids: list[str], cookie: str) -> list[NeteaseTrack]:
        clean_ids: list[int] = []
        for raw in ids:
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
            if value > 0 and value not in clean_ids:
                clean_ids.append(value)
        if not clean_ids:
            return []
        out: list[NeteaseTrack] = []
        for start in range(0, len(clean_ids), 500):
            chunk = clean_ids[start:start + 500]
            c = json.dumps([{"id": sid} for sid in chunk], separators=(",", ":"))
            data, _ = self._weapi_request("/api/v3/song/detail", {"c": c}, cookie=cookie)
            rows = data.get("songs")
            if not isinstance(rows, list):
                raise NeteaseResponseError("网易云歌曲详情缺少 songs")
            by_id: dict[int, dict[str, Any]] = {}
            for row in rows:
                if isinstance(row, dict):
                    try:
                        by_id[int(row.get("id"))] = row
                    except (TypeError, ValueError):
                        continue
            for sid in chunk:
                parsed = parse_track(by_id.get(sid, {}))
                if parsed is not None:
                    out.append(parsed)
        return out

    def fetch_playlist_tracks(self, playlist_id: str) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        try:
            pid = int(str(playlist_id).strip())
        except (TypeError, ValueError):
            raise NeteaseError("无效的网易云歌单 ID")
        if pid <= 0:
            raise NeteaseError("无效的网易云歌单 ID")
        cookie = self._access_cookie()
        data, _ = self._weapi_request(
            "/api/v6/playlist/detail", {"id": pid, "n": 100000, "s": 0}, cookie=cookie,
        )
        detail = data.get("playlist")
        if not isinstance(detail, dict):
            raise NeteaseResponseError("网易云歌单详情缺失，请检查登录或访问权限")
        playlist = parse_playlist(detail) or NeteasePlaylist(id=str(pid), name="歌单")
        raw_ids = detail.get("trackIds")
        ids: list[str] = []
        if isinstance(raw_ids, list):
            ids = [str(row.get("id")) for row in raw_ids if isinstance(row, dict) and row.get("id") is not None]
        elif isinstance(detail.get("tracks"), list):
            ids = [str(row.get("id")) for row in detail["tracks"] if isinstance(row, dict) and row.get("id") is not None]
        else:
            raise NeteaseResponseError("网易云歌单缺少完整歌曲 ID 列表，请检查登录或访问权限")
        tracks = self._fetch_song_details(ids, cookie)
        return playlist, tracks

    def fetch_recommended_playlists(self, *, limit: int = 12) -> list[NeteasePlaylist]:
        """平台算法推荐歌单（匿名/登录 Cookie 都可读取）；失败由调用方降级。"""
        lim = max(1, min(30, int(limit)))
        cookie = self._access_cookie()
        data, _ = self._weapi_request(
            "/api/personalized/playlist",
            {"limit": lim, "offset": 0, "total": True},
            cookie=cookie,
        )
        rows = data.get("result")
        if not isinstance(rows, list):
            raise NeteaseResponseError("网易云推荐歌单缺失")
        out: list[NeteasePlaylist] = []
        for row in rows:
            parsed = parse_playlist(row)
            if parsed is not None and parsed.id not in {p.id for p in out}:
                out.append(parsed)
        return out[:lim]

    def fetch_daily_playlist(self) -> tuple[NeteasePlaylist, list[NeteaseTrack]]:
        """每日推荐歌曲（30 首，需登录）；无权限/未登录时给出明确错误由页面降级。"""
        cookie = self._stored_cookie()
        if not cookie:
            raise NeteaseAuthError("登录网易云音乐后查看每日推荐")
        data, _ = self._weapi_request(
            "/api/v3/discovery/recommend/songs", {}, cookie=cookie,
        )
        block = data.get("data") if isinstance(data.get("data"), dict) else {}
        rows = block.get("dailySongs") if isinstance(block.get("dailySongs"), list) else []
        if not rows:
            rows = data.get("recommend") if isinstance(data.get("recommend"), list) else []
        ids = [str(row.get("id")) for row in rows if isinstance(row, dict) and row.get("id") is not None]
        if not ids:
            raise NeteaseResponseError("网易云每日推荐为空或暂不可用")
        tracks = self._fetch_song_details(ids, cookie)
        if not tracks:
            tracks = [t for t in (parse_track(row) for row in rows if isinstance(row, dict)) if t is not None]
        if not tracks:
            raise NeteaseResponseError("网易云每日推荐歌曲详情为空")
        daily = NeteasePlaylist(
            id="daily:netease", name="每日推荐", track_count=len(tracks),
            cover_url=tracks[0].cover_url, creator="网易云音乐 · 每日推荐",
            description="根据你的音乐口味生成，每天更新", platform="netease",
        )
        return daily, tracks

    def fetch_lyric(self, song_id: str) -> NeteaseLyric:
        """获取原始 LRC 与翻译歌词；纯音乐/无歌词返回空字符串不视为错误。"""
        try:
            numeric = int(str(song_id).strip())
        except (TypeError, ValueError):
            raise NeteaseError("无效的网易云歌曲 ID")
        if numeric <= 0:
            raise NeteaseError("无效的网易云歌曲 ID")
        data, _ = self._eapi_request(
            "/api/song/lyric/v1",
            {
                "id": numeric, "cp": False, "tv": 0, "lv": 0, "rv": 0,
                "kv": 0, "yv": 0, "ytv": 0, "yrv": 0,
            },
            cookie=self._access_cookie(),
        )

        def _text(key: str) -> str:
            block = data.get(key)
            if isinstance(block, dict):
                return str(block.get("lyric") or "")
            return ""

        lrc = normalize_lyric_text(_text("lrc"))
        translation = normalize_lyric_text(_text("tlyric"))
        romalrc = normalize_lyric_text(_text("romalrc"))
        instrumental = bool(data.get("nolyric") or "纯音乐，请欣赏" in lrc)
        return NeteaseLyric(lrc=lrc, translation=translation, romalrc=romalrc, instrumental=instrumental)

    def fetch_album_detail(self, album_id: str) -> dict[str, Any]:
        """获取专辑信息（名称/封面/发行时间/公司/简介），用于歌曲下载时一并打包。"""
        try:
            numeric = int(str(album_id).strip())
        except (TypeError, ValueError):
            raise NeteaseError("无效的网易云专辑 ID")
        if numeric <= 0:
            raise NeteaseError("无效的网易云专辑 ID")
        data, _ = self._weapi_request(
            f"/api/v1/album/{numeric}", {}, cookie=self._access_cookie(),
        )
        album = data.get("album")
        if not isinstance(album, dict):
            raise NeteaseResponseError("网易云专辑详情缺失")
        try:
            publish_time = int(album.get("publishTime") or 0)
        except (TypeError, ValueError):
            publish_time = 0
        return {
            "id": str(album.get("id") or numeric),
            "name": str(album.get("name") or ""),
            "pic_url": str(album.get("picUrl") or ""),
            "publish_time": max(0, publish_time),
            "company": str(album.get("company") or ""),
            "description": str(album.get("description") or album.get("briefDesc") or ""),
            "track_count": int(album.get("size") or 0) if str(album.get("size") or "").isdigit() else 0,
        }

    def search_songs(self, query: str, *, limit: int = 30, offset: int = 0) -> tuple[list[NeteaseTrack], bool]:
        keyword = str(query or "").strip()
        if not keyword:
            raise NeteaseError("请输入搜索关键词")
        lim = max(1, min(100, int(limit)))
        off = max(0, int(offset))
        cookie = self._access_cookie()
        data, _ = self._eapi_request(
            "/api/cloudsearch/pc",
            {"s": keyword, "type": 1, "limit": lim, "offset": off, "total": True},
            cookie=cookie,
        )
        result = data.get("result")
        if not isinstance(result, dict):
            raise NeteaseResponseError("网易云搜索响应缺少 result")
        rows = result.get("songs") if isinstance(result.get("songs"), list) else []
        ids = [str(row.get("id")) for row in rows if isinstance(row, dict) and row.get("id") is not None]
        tracks = self._fetch_song_details(ids, cookie) if ids else []
        if not tracks and rows:
            tracks = [t for t in (parse_track(row) for row in rows if isinstance(row, dict)) if t is not None]
        try:
            total = int(result.get("songCount") or 0)
        except (TypeError, ValueError):
            total = 0
        return tracks, (off + len(rows) < total)

    def resolve_best_stream(
        self, track_id: str, *, levels: list[str] | None = None,
    ) -> NeteaseStream:
        try:
            numeric = int(str(track_id).strip())
        except (TypeError, ValueError):
            raise NeteaseError("无效的网易云歌曲 ID")
        if numeric <= 0:
            raise NeteaseError("无效的网易云歌曲 ID")
        cookie = self._access_cookie()
        requested_levels = [lvl for lvl in (levels or []) if lvl in LEVEL_INFO]
        candidates = [lvl for lvl in LEVEL_ORDER if lvl in requested_levels] + [
            lvl for lvl in requested_levels if lvl not in LEVEL_ORDER
        ]
        # 歌曲详情没标出的低音质档位也要能作为最后兜底（账号/版权差异可能使高音质不可用）。
        candidates += [lvl for lvl in LEVEL_ORDER if lvl not in candidates]
        last_error = ""
        saw_trial = False
        for level in candidates:
            params: dict[str, Any] = {
                "ids": json.dumps([numeric], separators=(",", ":")),
                "level": level,
                "encodeType": "flac",
            }
            if level == "sky":
                params["immerseType"] = "c51"
            try:
                data, _ = self._eapi_request("/api/song/enhance/player/url/v1", params, cookie=cookie)
            except NeteaseApiError as exc:
                last_error = str(exc)
                continue
            rows = data.get("data") if isinstance(data.get("data"), list) else []
            item = next((row for row in rows if isinstance(row, dict) and str(row.get("id")) == str(numeric)), None)
            if not isinstance(item, dict) and rows and isinstance(rows[0], dict):
                item = rows[0]
            if not isinstance(item, dict):
                last_error = "网易云未返回该歌曲音源"
                continue
            privilege = item.get("freeTrialPrivilege") if isinstance(item.get("freeTrialPrivilege"), dict) else {}
            trial_info = item.get("freeTrialInfo")
            if (isinstance(trial_info, dict) and trial_info) or privilege.get("listenType") == 1:
                saw_trial = True
                last_error = "网易云仅返回试听片段，当前账号没有完整播放/下载权限"
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                last_error = "网易云歌曲不可用或当前账号无权限"
                continue
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                last_error = "网易云音源链接无效"
                continue
            fmt = str(item.get("type") or "").lower().strip()
            if fmt not in _ALLOWED_FORMATS:
                last_error = f"网易云返回了暂不支持的音频格式: {fmt or '未知'}"
                continue
            actual_level = str(item.get("level") or level).lower()
            label = LEVEL_LABELS.get(actual_level, actual_level or level)
            try:
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            return NeteaseStream(
                url=url, level=actual_level, quality=label, fmt=fmt, size=size,
                requested_level=level,
            )
        if saw_trial:
            raise NeteaseTrialError(last_error or "网易云仅返回试听片段，请使用有歌曲权限的账号")
        raise NeteaseUnavailableError(last_error or "网易云未返回可用音源")
