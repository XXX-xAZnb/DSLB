"""Bilibili 扫码登录（0.10.0）：公开 passport 二维码接口 + 加密 Cookie 存储。

- 只使用 requests.Session 与 Bilibili 公开 Web 接口；二维码 URL/轮询状态来自官方 passport 接口；
- Cookie 仅保存在内存与 Runtime 写入的 DPAPI 凭据 / Netscape cookies.txt 文件；
  本模块不在日志、异常或返回值里输出 Cookie 值。
- UI 二维码由 segno 生成（在 ui 层渲染）；本模块不依赖 Qt。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore[assignment]

QR_GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
QR_POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
BILIBILI_REFERER = "https://www.bilibili.com/"
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 DSLB-Downloader/0.10"
)
_QR_STATUS = {
    0: ("success", "登录成功"),
    86101: ("pending", "等待扫码"),
    86090: ("scanned", "已扫码，请在手机端确认登录"),
    86038: ("expired", "二维码已过期，请刷新"),
}


class BilibiliAuthError(RuntimeError):
    pass


def _headers() -> dict[str, str]:
    return {
        "User-Agent": _UA,
        "Referer": BILIBILI_REFERER,
        "Origin": "https://www.bilibili.com",
        "Accept": "application/json, text/plain, */*",
    }


class BilibiliQrLogin:
    """一次扫码登录会话：generate → poll* → 成功后 export cookies。"""

    def __init__(
        self,
        *,
        proxy: str = "",
        timeout: float = 15.0,
        session: Any = None,
    ):
        self.proxy = str(proxy or "").strip()
        self.timeout = float(timeout)
        if session is not None:
            self._session = session
        else:
            if requests is None:
                raise BilibiliAuthError("缺少 requests（请安装项目依赖）")
            self._session = requests.Session()
        self.qrcode_key = ""
        self.qr_url = ""
        self._closed = False
        self._cookies: list[dict[str, Any]] | None = None
        self._account: dict[str, Any] | None = None

    def _proxies(self) -> dict[str, str] | None:
        if not self.proxy:
            return None
        return {"http": self.proxy, "https": self.proxy}

    def _json_get(self, url: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if self._closed:
            raise BilibiliAuthError("登录会话已关闭")
        try:
            response = self._session.get(
                url,
                params=dict(params or {}),
                headers=_headers(),
                proxies=self._proxies(),
                timeout=self.timeout,
            )
        except Exception as exc:  # noqa: BLE001
            raise BilibiliAuthError(f"请求 B 站登录接口失败：{exc}") from exc
        try:
            status = int(getattr(response, "status_code", 200) or 200)
            if status >= 400:
                raise BilibiliAuthError(f"B 站登录接口 HTTP {status}")
            payload = response.json()
        except BilibiliAuthError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BilibiliAuthError("B 站登录接口返回无法解析") from exc
        if not isinstance(payload, dict):
            raise BilibiliAuthError("B 站登录接口返回格式异常")
        return payload

    def generate(self) -> dict[str, Any]:
        payload = self._json_get(QR_GENERATE_URL)
        if int(payload.get("code", -1)) != 0:
            raise BilibiliAuthError(str(payload.get("message") or "生成登录二维码失败"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        url = str(data.get("url") or "").strip()
        key = str(data.get("qrcode_key") or "").strip()
        if not url or not key:
            raise BilibiliAuthError("B 站登录接口未返回二维码")
        self.qr_url = url
        self.qrcode_key = key
        self._cookies = None
        self._account = None
        return {"url": url, "qrcode_key": key}

    def poll(self) -> dict[str, Any]:
        if not self.qrcode_key:
            raise BilibiliAuthError("尚未生成登录二维码")
        payload = self._json_get(QR_POLL_URL, {"qrcode_key": self.qrcode_key})
        if int(payload.get("code", -1)) != 0:
            raise BilibiliAuthError(str(payload.get("message") or "轮询登录状态失败"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        try:
            code = int(data.get("code", -1))
        except (TypeError, ValueError):
            code = -1
        status, message = _QR_STATUS.get(code, ("error", str(data.get("message") or f"未知状态({code})")))
        if status != "success":
            return {"status": status, "code": code, "message": message}
        cookies = self.export_cookies()
        if not any(c["name"] == "SESSDATA" for c in cookies):
            # 有些极简响应/测试 session 不维护 CookieJar；真实环境必带 SESSDATA
            raise BilibiliAuthError("扫码成功但未取得登录 Cookie，请刷新二维码重试")
        self._cookies = cookies
        account = self._fetch_account()
        self._account = account
        return {
            "status": "success",
            "code": 0,
            "message": "登录成功",
            "account": account,
            "cookie_count": len(cookies),
        }

    def _fetch_account(self) -> dict[str, Any]:
        payload = self._json_get(NAV_URL)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if not data.get("isLogin"):
            raise BilibiliAuthError("已取得 Cookie 但账号未登录（可能登录已过期）")
        level_info = data.get("level_info") if isinstance(data.get("level_info"), dict) else {}
        vip = data.get("vipStatus") in (1, "1", True)
        name = str(data.get("uname") or "").strip() or "B站用户"
        try:
            mid = int(data.get("mid") or 0)
        except (TypeError, ValueError):
            mid = 0
        return {
            "mid": mid,
            "uname": name,
            "face": str(data.get("face") or "").strip(),
            "level": int(level_info.get("current_level") or 0),
            "vip": bool(vip),
            "vip_label": "大会员" if vip else "",
            "logged_in_at": int(time.time()),
        }

    def export_cookies(self) -> list[dict[str, Any]]:
        """返回 Cookie 记录（含明文值，仅内存交接给 Runtime 加密存储，勿打印/写日志）。"""
        records: list[dict[str, Any]] = []
        jar = getattr(self._session, "cookies", None)
        if jar is None:
            return records
        try:
            items = list(jar)
        except TypeError:
            items = []
        for cookie in items:
            name = str(getattr(cookie, "name", "") or "")
            if not name:
                continue
            try:
                expires = int(cookie.expires) if getattr(cookie, "expires", None) else 0
            except (TypeError, ValueError):
                expires = 0
            records.append(
                {
                    "name": name,
                    "value": str(getattr(cookie, "value", "") or ""),
                    "domain": str(getattr(cookie, "domain", "") or ".bilibili.com"),
                    "path": str(getattr(cookie, "path", "") or "/"),
                    "secure": bool(getattr(cookie, "secure", False)),
                    "expires": expires,
                }
            )
        return records

    @property
    def account(self) -> dict[str, Any] | None:
        return dict(self._account) if self._account else None

    def take_cookies(self) -> list[dict[str, Any]]:
        cookies = list(self._cookies) if self._cookies is not None else self.export_cookies()
        self._cookies = []
        return cookies

    def close(self) -> None:
        self._closed = True
        try:
            self._session.close()
        except Exception:
            pass

    def __enter__(self) -> "BilibiliQrLogin":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def cookies_to_netscape(cookies: list[dict[str, Any]]) -> str:
    """生成 Netscape cookies.txt 文本（文件头 + 每条 cookie）。"""
    lines = [
        "# Netscape HTTP Cookie File",
        "# Generated by DSLB-Downloader (Bilibili QR login)",
        "",
    ]
    for c in cookies or []:
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        domain = str(c.get("domain") or ".bilibili.com").strip()
        if not domain.startswith("."):
            domain = "." + domain.lstrip(".")
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        path = str(c.get("path") or "/")
        secure = "TRUE" if c.get("secure") else "FALSE"
        try:
            expires = int(c.get("expires") or 0)
        except (TypeError, ValueError):
            expires = 0
        value = str(c.get("value") or "").replace("\n", "").replace("\r", "")
        lines.append("\t".join([domain, include_sub, path, secure, str(expires), name, value]))
    lines.append("")
    return "\n".join(lines)


def write_cookie_file(path: str | Path, cookies: list[dict[str, Any]]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(cookies_to_netscape(cookies), encoding="utf-8", newline="\n")
    tmp.replace(target)
    return target


def read_cookie_file(path: str | Path) -> list[dict[str, Any]]:
    """读取 Netscape cookies.txt；用于把旧版明文 Cookie 迁移进 DPAPI 后删除库内文件。"""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    cookies: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _include, cpath, secure, expires, name, value = parts[:7]
        if not name:
            continue
        try:
            expires_value = int(expires or 0)
        except ValueError:
            expires_value = 0
        cookies.append({
            "domain": domain, "path": cpath or "/", "secure": secure.upper() == "TRUE",
            "expires": expires_value, "name": name, "value": value,
        })
    return cookies


def dump_cookies_for_store(cookies: list[dict[str, Any]]) -> str:
    return json.dumps(list(cookies or []), ensure_ascii=False, separators=(",", ":"))


def load_cookies_from_store(text: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(text or "[]")
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [c for c in data if isinstance(c, dict) and c.get("name")]


__all__ = [
    "BilibiliAuthError",
    "BilibiliQrLogin",
    "cookies_to_netscape",
    "dump_cookies_for_store",
    "load_cookies_from_store",
    "read_cookie_file",
    "write_cookie_file",
]
