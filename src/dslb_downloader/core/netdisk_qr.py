"""夸克 / 百度网盘扫码登录协议（公开网页二维码登录接口）。

仅用于用户本人用手机 App 扫码确认；Cookie 只在内存短暂处理后交 Runtime DPAPI 保存。
接口来自公开网页登录流程（参考公开实现的调用顺序），平台改版可能导致失效。
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any
from urllib.parse import urlencode

import requests

from .netdisk import BROWSER_UA, NetdiskError, normalize_cookie_text
from .redact import redact_text


def _safe(message: Any) -> str:
    return redact_text(str(message or "").replace("\n", " "))[:240]


class _QrSessionBase:
    provider = ""

    def __init__(self, *, proxy: str = "", timeout: float = 15.0, session: Any = None):
        self.proxy = str(proxy or "").strip()
        self.timeout = float(timeout)
        self.http = session if session is not None else requests.Session()
        try:
            self.http.trust_env = False
            self.http.proxies = {"http": self.proxy, "https": self.proxy} if self.proxy else {}
        except Exception:
            pass
        self._started = False
        self._done = False

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": BROWSER_UA, "Accept": "application/json, text/plain, */*"}

    def _get(self, url: str, **kwargs: Any) -> requests.Response:
        headers = self._headers()
        supplied = kwargs.pop("headers", None)
        if isinstance(supplied, dict):
            headers.update({str(k): str(v) for k, v in supplied.items()})
        timeout = kwargs.pop("timeout", self.timeout)
        try:
            return self.http.get(url, headers=headers, timeout=timeout, **kwargs)
        except Exception as exc:  # noqa: BLE001
            raise NetdiskError(_safe(f"{self.provider} 扫码服务连接失败：{type(exc).__name__}")) from exc

    def _cookies_header(self, domain_priority: tuple[str, ...] = ()) -> str:
        data: dict[str, Any] = {}
        jar = getattr(self.http, "cookies", None)
        try:
            generic = jar.get_dict()
            if isinstance(generic, dict):
                data.update(generic)
        except Exception:
            pass
        for domain in domain_priority:
            try:
                part = jar.get_dict(domain=domain)
            except Exception:
                part = None
            if isinstance(part, dict):
                data.update(part)
        if not data:
            try:
                data.update(dict(jar))
            except Exception:
                pass
        parts = [f"{k}={v}" for k, v in data.items() if k and v is not None and str(v) != ""]
        return normalize_cookie_text("; ".join(parts)) if parts else ""

    def start(self) -> dict[str, Any]:
        raise NotImplementedError

    def poll(self) -> dict[str, Any]:
        raise NotImplementedError


class QuarkQrLogin(_QrSessionBase):
    provider = "quark"

    def __init__(self, *, proxy: str = "", timeout: float = 15.0, session: Any = None):
        super().__init__(proxy=proxy, timeout=timeout, session=session)
        self._token = ""
        self._qr_url = ""

    def start(self) -> dict[str, Any]:
        url = (
            "https://uop.quark.cn/cas/ajax/getTokenForQrcodeLogin"
            f"?client_id=532&v=1.2&request_id={uuid.uuid4()}"
        )
        resp = self._get(url)
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise NetdiskError("夸克扫码登录返回格式异常") from exc
        if not isinstance(data, dict) or data.get("status") not in (200, 2000000):
            raise NetdiskError(_safe(f"夸克获取登录二维码失败：{data.get('message') if isinstance(data, dict) else ''}"))
        members = ((data.get("data") or {}).get("members") or {}) if isinstance(data.get("data"), dict) else {}
        token = str(members.get("token") or "")
        if not token:
            raise NetdiskError("夸克扫码登录未返回 token")
        self._token = token
        query = urlencode(
            {
                "token": token,
                "client_id": "532",
                "ssb": "weblogin",
                "uc_param_str": "",
                "uc_biz_str": "S:custom|OPT:SAREA@0|OPT:IMMERSIVE@1|OPT:BACK_BTN_STYLE@0",
            }
        )
        self._qr_url = f"https://su.quark.cn/4_eMHBJ?{query}"
        self._started = True
        return {"url": self._qr_url, "status": "pending"}

    def poll(self) -> dict[str, Any]:
        if not self._started or not self._token:
            raise NetdiskError("夸克扫码登录尚未开始")
        url = (
            "https://uop.quark.cn/cas/ajax/getServiceTicketByQrcodeToken"
            f"?client_id=532&v=1.2&token={self._token}&request_id={uuid.uuid4()}"
        )
        resp = self._get(url)
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise NetdiskError("夸克扫码状态返回格式异常") from exc
        if not isinstance(data, dict):
            raise NetdiskError("夸克扫码状态格式异常")
        data_obj = data.get("data") if isinstance(data.get("data"), dict) else None
        if data_obj is None:
            # 未扫码时夸克返回 status=50004001 / message="Query result is empty"，视为等待
            msg = str(data.get("message") or "")
            if "empty" in msg.casefold() or str(data.get("status")) == "50004001":
                return {"status": "pending", "message": ""}
            if str(data.get("status")) == "50004002" or "expire" in msg.casefold():
                return {"status": "expired", "message": ""}
            raise NetdiskError(_safe(f"夸克扫码轮询失败：{msg}"))
        if data.get("status") not in (200, 2000000):
            message = data.get("message") if isinstance(data, dict) else ""
            code = data.get("status") if isinstance(data, dict) else ""
            if str(code) in ("400", "401", "404"):
                return {"status": "expired", "message": ""}
            raise NetdiskError(_safe(f"夸克扫码轮询失败：{message}"))
        members = (data_obj.get("members") or {}) if isinstance(data_obj.get("members"), dict) else {}
        ticket = str(members.get("service_ticket") or "")
        if ticket:
            # 公开实现按顶层成功状态 + 非空 service_ticket 判定；members.status 在不同接口版本里可能省略
            return self._exchange_ticket(ticket)
        state = str(members.get("status") or "").upper()
        if state in ("SCANED", "SCANNED", "SCAN"):
            return {"status": "scanned", "message": ""}
        if state in ("EXPIRED", "EXPIRE"):
            return {"status": "expired", "message": ""}
        if state == "CONFIRMED":
            return {"status": "error", "message": "夸克登录未返回 service_ticket"}
        return {"status": "pending", "message": ""}

    def _exchange_ticket(self, ticket: str) -> dict[str, Any]:
        """用 service_ticket 换取网盘 Cookie，并 bootstrap 补齐 drive-pc Cookie。"""
        try:
            login_resp = self._get(
                "https://pan.quark.cn/account/info?"
                + urlencode({"st": ticket, "lw": "scan"}),
                headers={
                    "Accept": "application/json, text/plain, */*",
                    "Referer": "https://pan.quark.cn/",
                    "Origin": "https://pan.quark.cn",
                },
                allow_redirects=True,
            )
            payload: Any = None
            try:
                payload = login_resp.json()
            except Exception:
                payload = None
            if isinstance(payload, dict):
                code = str(payload.get("code") or "")
                if payload.get("success") is False or code.upper().startswith("AUTH_ERROR"):
                    message = payload.get("msg") or payload.get("message") or "service_ticket 无效或已过期"
                    return {"status": "error", "message": _safe(f"夸克登录 Cookie 换取失败：{message}")}
            # 访问网盘首页并 bootstrap 一次列表请求，补齐 drive-pc/.quark.cn 的实际 API Cookie
            try:
                self._get(
                    "https://pan.quark.cn/",
                    headers={
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Upgrade-Insecure-Requests": "1",
                        "Referer": "https://pan.quark.cn/",
                    },
                )
            except Exception:
                pass
            try:
                self._get(
                    "https://drive-pc.quark.cn/1/clouddrive/file/sort?"
                    + urlencode(
                        {
                            "pr": "ucpro", "fr": "pc", "pdir_fid": "0",
                            "_page": "1", "_size": "1", "_fetch_total": "1",
                        }
                    ),
                    headers={
                        "Accept": "application/json, text/plain, */*",
                        "Referer": "https://pan.quark.cn/",
                        "Origin": "https://pan.quark.cn",
                    },
                )
            except Exception:
                pass
            cookie = self._cookies_header(
                domain_priority=("uop.quark.cn", "pan.quark.cn", ".quark.cn", "drive-pc.quark.cn")
            )
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "message": _safe(f"夸克登录 Cookie 换取失败：{type(exc).__name__}")}
        values: dict[str, str] = {}
        for part in cookie.split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                values[key.strip()] = value.strip()
        if not (values.get("__puus") or values.get("__pus")):
            return {
                "status": "error",
                "message": "夸克登录未获得有效 Cookie（缺少 __puus/__pus），请点击刷新二维码重试",
            }
        self._done = True
        return {"status": "success", "cookie": cookie, "message": ""}


class BaiduQrLogin(_QrSessionBase):
    provider = "baidu"

    def __init__(self, *, proxy: str = "", timeout: float = 15.0, session: Any = None):
        super().__init__(proxy=proxy, timeout=timeout, session=session)
        self._sign = ""
        self._gid = ""
        self._qr_url = ""
        self._image_bytes = b""

    @staticmethod
    def _new_gid() -> str:
        # 与网页一致的 UUID 大写形式
        return str(uuid.uuid4()).upper()

    def start(self) -> dict[str, Any]:
        self._gid = self._new_gid()
        resp = self._get(
            "https://passport.baidu.com/v2/api/getqrcode?lp=pc&qrloginfrom=pc&gid=" + self._gid
        )
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise NetdiskError("百度扫码登录返回格式异常") from exc
        if not isinstance(data, dict) or not data.get("sign") or not data.get("imgurl"):
            raise NetdiskError(_safe("百度获取登录二维码失败"))
        self._sign = str(data.get("sign") or "")
        imgurl = str(data.get("imgurl") or "")
        self._qr_url = imgurl if imgurl.lower().startswith(("http://", "https://")) else "https://" + imgurl
        # 百度 getqrcode 返回的 imgurl 是二维码图片地址（不是二维码内容），需下载图片本身展示
        try:
            image_resp = self.http.get(
                f"https://passport.baidu.com/v2/api/qrcode?sign={self._sign}&lp=pc",
                headers=self._headers(), timeout=self.timeout,
            )
            status = int(getattr(image_resp, "status_code", 200) or 200)
            if status >= 400:
                raise NetdiskError(f"百度二维码图片 HTTP {status}")
            self._image_bytes = bytes(getattr(image_resp, "content", b"") or b"")
        except NetdiskError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NetdiskError(_safe(f"百度获取二维码图片失败：{type(exc).__name__}")) from exc
        if not self._image_bytes:
            raise NetdiskError("百度二维码图片为空")
        self._started = True
        return {"url": self._qr_url, "image_bytes": self._image_bytes, "status": "pending"}

    def poll(self) -> dict[str, Any]:
        if not self._started or not self._sign:
            raise NetdiskError("百度扫码登录尚未开始")
        now_ms = int(time.time() * 1000)
        url = (
            "https://passport.baidu.com/channel/unicast?channel_id=" + self._sign
            + "&tpl=netdisk&gid=" + self._gid
            + f"&apiver=v3&callback=&tt={now_ms}&_={now_ms}"
        )
        try:
            # unicast 是长轮询：实测未扫码时约 30s 才返回 {"errno":1}，超时必须大于 30s，
            # 否则连接被提前断开，手机确认事件也会丢失（表现为手机已登录、电脑仍等待）。
            resp = self.http.get(url, headers=self._headers(), timeout=max(45.0, self.timeout))
        except requests.exceptions.Timeout:
            # unicast 是长轮询；未扫码时服务器保持连接，超时按等待处理
            return {"status": "pending", "message": ""}
        except Exception as exc:  # noqa: BLE001
            raise NetdiskError(_safe(f"百度扫码状态连接失败：{type(exc).__name__}")) from exc
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise NetdiskError("百度扫码状态返回格式异常") from exc
        if not isinstance(data, dict):
            raise NetdiskError("百度扫码状态格式异常")
        errno = data.get("errno")
        if errno == -1:
            return {"status": "expired", "message": ""}
        if errno == 1:
            return {"status": "pending", "message": ""}
        if errno == 0 and data.get("channel_v"):
            channel_raw = data.get("channel_v")
            try:
                channel = json.loads(channel_raw) if isinstance(channel_raw, str) else channel_raw
            except Exception:
                return {"status": "pending", "message": ""}
            if not isinstance(channel, dict):
                return {"status": "pending", "message": ""}
            ch_status = channel.get("status")
            if ch_status == 1:
                return {"status": "scanned", "message": ""}
            if ch_status == 0:
                bduss = str(channel.get("v") or "")
                if not bduss:
                    return {"status": "error", "message": "百度扫码登录未返回 BDUSS"}
                try:
                    now = int(time.time() * 1000)
                    self._get(
                        "https://passport.baidu.com/v3/login/main/qrbdusslogin"
                        f"?v={now}&bduss={bduss}&loginVersion=v5&qrcode=1&tpl=netdisk&apiver=v3&tt={now}",
                        allow_redirects=True,
                    )
                    cookie = self._cookies_header()
                except Exception as exc:  # noqa: BLE001
                    return {"status": "error", "message": _safe(f"百度登录 Cookie 换取失败：{type(exc).__name__}")}
                if "BDUSS=" not in cookie:
                    cookie = normalize_cookie_text("BDUSS=" + bduss + ("; " + cookie if cookie else ""))
                if "STOKEN=" not in cookie:
                    # 百度部分账号换取后不一定在本次响应里给全 STOKEN；保存已有 Cookie，分享/下载时再提示
                    pass
                if not cookie.strip():
                    return {"status": "error", "message": "百度登录未获得 Cookie"}
                self._done = True
                return {"status": "success", "cookie": cookie, "message": ""}
        return {"status": "pending", "message": ""}


def make_qr_login(
    provider: str, *, proxy: str = "", timeout: float = 15.0, session: Any = None
) -> _QrSessionBase:
    key = str(provider or "").strip().lower()
    if key == "quark":
        return QuarkQrLogin(proxy=proxy, timeout=timeout, session=session)
    if key == "baidu":
        return BaiduQrLogin(proxy=proxy, timeout=timeout, session=session)
    raise NetdiskError(f"不支持扫码登录的网盘类型：{provider}")


__all__ = ["QuarkQrLogin", "BaiduQrLogin", "make_qr_login"]
