"""网盘分享解析与下载取链（夸克 / 百度），使用用户自己的登录 Cookie。

- Cookie 只由调用方（Runtime/DPAPI）传入内存，不写入任务 meta、日志或异常；
- 协议参考：Quark 取自 muyan556/gopeed-extension-quark (MIT)；Baidu 取自
  PeterDing/BaiduPCS-Py (MIT) 与公开网页分享接口；均为独立 Python 实现。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit, urlunsplit

import requests

from .redact import redact_text

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
BAIDU_PCS_UA = (
    "netdisk;P2SP;2.2.90.43;WindowsBaiduYunGuanJia;netdisk;11.4.5;"
    "android-android;11.0;JSbridge4.4.0;LogStatistic"
)
NETDISK_PROVIDERS: dict[str, str] = {"quark": "夸克网盘", "baidu": "百度网盘"}


def detect_netdisk_share_url(url: str) -> tuple[str, str, str] | None:
    """识别夸克/百度网盘分享链接，返回 (provider, canonical_url, passcode)。

    只做字符串识别，不发起网络请求；不是 share 链接（例如网盘首页/登录页）返回 None。
    提取码只从链接 query 读取，当前页面 URL 原样保留时由调用方负责复制。
    """
    raw = str(url or "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    query = parse_qs(parts.query)

    def _code() -> str:
        for key in ("pwd", "password", "pw"):
            vals = query.get(key)
            if vals and str(vals[0]).strip():
                return str(vals[0]).strip()
        return ""

    if host == "pan.quark.cn" or host.endswith(".pan.quark.cn"):
        match = re.match(r"^/s/([A-Za-z0-9_-]+)", parts.path)
        if not match:
            return None
        return "quark", f"https://pan.quark.cn/s/{match.group(1)}", _code()
    if host in ("pan.baidu.com", "yun.baidu.com") or host.endswith(".pan.baidu.com"):
        token = ""
        match = re.match(r"^/s/([A-Za-z0-9_-]+)", parts.path)
        if match:
            token = match.group(1)
        elif re.match(r"^/share/init/?$", parts.path) and query.get("surl"):
            surl = str(query["surl"][0]).strip()
            if surl:
                token = "1" + surl
        if not token:
            return None
        return "baidu", f"https://pan.baidu.com/s/{token}", _code()
    return None


class NetdiskError(RuntimeError):
    """网盘登录、分享解析、转存或取链失败（消息已脱敏，不含 Cookie）。"""


def _safe_error(message: Any, limit: int = 240) -> str:
    return redact_text(str(message or "").replace("\n", " ").replace("\r", " "))[:limit]


def _format_size(size: Any) -> str:
    try:
        value = float(max(0, int(size)))
    except (TypeError, ValueError):
        value = 0.0
    units = ("B", "KB", "MB", "GB", "TB")
    for index, unit in enumerate(units):
        if value < 1024 or index == len(units) - 1:
            return f"{int(value)} B" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.2f} TB"


def normalize_cookie_text(cookie: Any) -> str:
    text = str(cookie or "").strip()
    if text.casefold().startswith("cookie:"):
        text = text.split(":", 1)[1]
    lines = [line.strip() for line in text.replace("\r", "\n").replace(";", "\n").split("\n") if line.strip()]
    pairs: list[str] = []
    for line in lines:
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"')
        if not key or not re.fullmatch(r"[A-Za-z0-9_.\-]+", key):
            continue
        if any(ch in value for ch in ("\r", "\n", "\x00")):
            continue
        pairs.append(f"{key}={value}")
    # 去重（后者覆盖前者）保留原顺序
    ordered: dict[str, str] = {}
    for pair in pairs:
        key, value = pair.split("=", 1)
        ordered[key] = value
    return "; ".join(f"{k}={v}" for k, v in ordered.items())


def cookie_dict(cookie: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for part in str(cookie or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            if k:
                result[k] = v.strip()
    return result


@dataclass
class NetdiskFile:
    fid: str
    name: str
    size: int = 0
    path: str = ""
    token: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class NetdiskShare:
    provider: str
    url: str
    title: str
    files: list[NetdiskFile]
    state: dict[str, Any] = field(default_factory=dict)


class _ProviderBase:
    provider = ""

    def __init__(self, cookie: str, *, proxy: str = "", timeout: float = 30.0, session: Any = None):
        self.cookie = normalize_cookie_text(cookie)
        if not self.cookie:
            raise NetdiskError("Cookie 为空")
        self.proxy = str(proxy or "").strip()
        self.timeout = float(timeout)
        self.session = session if session is not None else requests.Session()
        try:
            self.session.trust_env = False
            if self.proxy:
                self.session.proxies = {"http": self.proxy, "https": self.proxy}
            else:
                self.session.proxies = {}
        except Exception:
            pass

    def download_headers(self) -> dict[str, str]:
        return {"Cookie": self.cookie, "User-Agent": BROWSER_UA}

    def open_share(self, url: str, passcode: str = "") -> NetdiskShare:
        raise NotImplementedError

    def resolve_downloads(self, share: NetdiskShare, fids: list[str]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _error(self, message: str) -> NetdiskError:
        return NetdiskError(_safe_error(message))


class QuarkNetdiskProvider(_ProviderBase):
    provider = "quark"
    API = "https://pan.quark.cn"
    DRIVE = "https://drive-pc.quark.cn"

    def __init__(self, cookie: str, **kwargs: Any):
        super().__init__(cookie, **kwargs)
        if not ("__puus" in self.cookie or "__pus" in self.cookie or "_uid" in self.cookie or "quark" in self.cookie.lower()):
            # 不强制拒绝（不同版本 Cookie 名称会变），但空值已经在上层拒绝
            pass

    def _headers(self) -> dict[str, str]:
        return {
            "Cookie": self.cookie,
            "User-Agent": BROWSER_UA,
            "Referer": f"{self.API}/",
            "Origin": self.API,
            "Accept": "application/json, text/plain, */*",
        }

    def _update_cookie_from_response(self, resp: Any) -> None:
        cookies = getattr(resp, "cookies", None)
        if cookies is None:
            return
        try:
            val = cookies.get("__puus") if hasattr(cookies, "get") else None
        except Exception:
            val = None
        if val:
            data = cookie_dict(self.cookie)
            data["__puus"] = str(val)
            self.cookie = "; ".join(f"{k}={v}" for k, v in data.items())

    def _request(self, method: str, url: str, *, params: dict[str, Any] | None = None,
                 json_body: dict[str, Any] | None = None,
                 allow_http_errors: bool = False) -> dict[str, Any]:
        try:
            resp = self.session.request(
                method, url, params=params, json=json_body, headers=self._headers(),
                timeout=self.timeout, allow_redirects=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise self._error(f"夸克网盘请求失败：{type(exc).__name__}") from exc
        self._update_cookie_from_response(resp)
        status = int(getattr(resp, "status_code", 200) or 200)
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            if status >= 400:
                raise self._error(f"夸克网盘接口 HTTP {status}") from exc
            raise self._error("夸克网盘接口返回非 JSON 数据") from exc
        if not isinstance(data, dict):
            raise self._error("夸克网盘接口返回格式异常")
        if status >= 400:
            if allow_http_errors:
                return data
            if data.get("code") not in (0, None):
                self._code_error(data, "请求")
            raise self._error(f"夸克网盘接口 HTTP {status}")
        return data

    @staticmethod
    def _parse_share(url: str, passcode: str = "") -> tuple[str, str, str]:
        raw = str(url or "").strip()
        if not raw:
            raise NetdiskError("请填写夸克分享链接")
        match = re.search(r"/s/([A-Za-z0-9_-]+)", raw)
        pwd_id = match.group(1) if match else ""
        if not pwd_id and re.fullmatch(r"[A-Za-z0-9_-]{8,}", raw):
            pwd_id = raw
        if not pwd_id:
            raise NetdiskError("无法从链接解析出夸克分享 ID")
        code = str(passcode or "").strip()
        if not code:
            m = re.search(r"[?&](?:pwd|password|pw)=([A-Za-z0-9]{4})", raw, re.I)
            if m:
                code = m.group(1)
        dir_match = re.search(r"#/list/share/([A-Za-z0-9_-]+)", raw)
        pdir_fid = dir_match.group(1) if dir_match else ""
        return pwd_id, code, pdir_fid

    def _code_error(self, data: dict[str, Any], action: str) -> None:
        code = data.get("code")
        message = data.get("message") or data.get("msg") or ""
        if code in (0, None):
            return
        if code == 401:
            raise self._error("夸克 Cookie 已失效或登录过期，请重新登录")
        if code == 31001:
            raise self._error("此分享需要提取码，请填写正确的提取码")
        if code == 31002:
            raise self._error("分享链接已失效或被取消")
        if code == 23018:
            raise self._error("触发夸克接口限制（23018），请稍后再试")
        if code == 32003:
            raise self._error("夸克网盘空间不足，无法转存分享文件；请清理网盘（含回收站）后重试")
        if code == 41017:
            raise self._error("这是你自己的分享，不能转存；文件已在你的网盘中，可直接获取下载链接")
        raise self._error(f"夸克{action}失败（{code}）：{message}")

    def _quota_error(self, remain_capacity: int, needed_bytes: int) -> NetdiskError:
        remain = int(remain_capacity)
        needed = max(0, int(needed_bytes))
        required = max(0, needed - remain)
        if remain < 0:
            message = (
                f"夸克网盘空间不足：当前已超出容量约 {_format_size(-remain)}，无法转存分享文件。"
                f"所选文件约 {_format_size(needed)}，至少需腾出约 {_format_size(required)}；"
                "请清理网盘（含回收站）后重试"
            )
        else:
            message = (
                f"夸克网盘空间不足：当前剩余约 {_format_size(remain)}，"
                f"所选文件约 {_format_size(needed)}，至少还需腾出约 {_format_size(required)}；"
                "请清理网盘（含回收站）后重试"
            )
        return self._error(message)

    def open_share(self, url: str, passcode: str = "") -> NetdiskShare:
        pwd_id, code, pdir_fid = self._parse_share(url, passcode)
        token_resp = self._request(
            "POST", f"{self.API}/1/clouddrive/share/sharepage/token",
            params={"pr": "ucpro", "fr": "pc", "__dt": int(time.time() * 1000)},
            json_body={"pwd_id": pwd_id, "passcode": code or ""},
        )
        self._code_error(token_resp, "获取分享 token")
        data = token_resp.get("data") or {}
        stoken = str(data.get("stoken") or "")
        if not stoken:
            raise self._error("夸克分享信息缺少 stoken")
        title = str(data.get("title") or "夸克分享")
        files: list[NetdiskFile] = []
        visited: set[str] = set()

        def list_dir(folder: str, parent_path: str) -> None:
            marker = folder or "__root__"
            if marker in visited or len(visited) > 80:
                return
            visited.add(marker)
            page = 1
            while page <= 200:
                detail = self._request(
                    "GET", f"{self.API}/1/clouddrive/share/sharepage/detail",
                    params={
                        "pr": "ucpro", "fr": "pc", "pwd_id": pwd_id, "stoken": stoken,
                        "pdir_fid": folder, "_page": page, "_size": 50,
                        "_sort": "file_type:asc,updated_at:desc", "__dt": int(time.time() * 1000),
                    },
                )
                self._code_error(detail, "获取文件列表")
                items = (detail.get("data") or {}).get("list") or []
                meta = detail.get("metadata") or {}
                for item in items:
                    name = str(item.get("file_name") or item.get("name") or item.get("fid") or "").strip()
                    fid = str(item.get("fid") or "").strip()
                    if not fid or not name:
                        continue
                    path = f"{parent_path}/{name}" if parent_path else name
                    if bool(item.get("dir")):
                        list_dir(fid, path)
                    else:
                        files.append(
                            NetdiskFile(
                                fid=fid,
                                name=name,
                                size=int(item.get("size") or 0),
                                path=path,
                                token=str(item.get("share_fid_token") or item.get("fid_token") or ""),
                            )
                        )
                try:
                    count = int(meta.get("_count") or 0)
                except (TypeError, ValueError):
                    count = 0
                if not items or count < 50:
                    break
                page += 1

        list_dir(pdir_fid, "")
        if not files:
            raise self._error("此夸克分享链接中没有找到可下载的文件")
        return NetdiskShare(
            provider="quark", url=str(url), title=title, files=files,
            state={"pwd_id": pwd_id, "stoken": stoken, "pdir_fid": pdir_fid},
        )

    def _poll_task(self, task_id: str, file_count: int) -> list[str]:
        attempts = min(60, 12 + file_count)
        for index in range(attempts):
            time.sleep(0.5 if index else 0.1)
            resp = self._request(
                "GET", f"{self.DRIVE}/1/clouddrive/task",
                params={"pr": "ucpro", "fr": "pc", "task_id": task_id, "__dt": int(time.time() * 1000)},
            )
            self._code_error(resp, "轮询转存任务")
            data = resp.get("data") or {}
            status = data.get("status")
            fids = data.get("save_as", {}).get("save_as_top_fids") or data.get("save_as", {}).get("save_as_select_top_fids") or []
            if status in (1, 2):
                if isinstance(fids, list) and fids:
                    return [str(x) for x in fids]
                if status == 2:
                    return []
            if status == 3:
                raise self._error("夸克分享转存失败（网盘空间不足或账号受限）")
        raise self._error("夸克分享转存超时")

    def resolve_downloads(self, share: NetdiskShare, fids: list[str]) -> list[dict[str, Any]]:
        wanted = [str(fid) for fid in fids]
        by_fid = {f.fid: f for f in share.files}
        selected = [by_fid[fid] for fid in wanted if fid in by_fid]
        if not selected:
            raise self._error("没有选择可下载的夸克文件")
        state = share.state or {}
        pwd_id = str(state.get("pwd_id") or "")
        stoken = str(state.get("stoken") or "")
        if not pwd_id or not stoken:
            raise self._error("夸克分享会话已过期，请重新打开分享")
        results: list[dict[str, Any]] = []
        for start in range(0, len(selected), 20):
            chunk = selected[start:start + 20]
            save_resp = self._request(
                "POST", f"{self.DRIVE}/1/clouddrive/share/sharepage/save",
                params={"pr": "ucpro", "fr": "pc"},
                json_body={
                    "fid_list": [f.fid for f in chunk],
                    "fid_token_list": [f.token for f in chunk],
                    "to_pdir_fid": "0", "pwd_id": pwd_id, "stoken": stoken,
                    "pdir_fid": "0", "scene": "link",
                },
                allow_http_errors=True,
            )
            if save_resp.get("code") == 41017:
                # 自己的分享不允许转存，但原文件本来就在自己的网盘里，可直接按原 fid 取直链
                saved = [f.fid for f in chunk]
                saved_by_orig = {f.fid: (index, f.fid) for index, f in enumerate(chunk)}
            else:
                self._code_error(save_resp, "转存文件")
                data = save_resp.get("data") or {}
                task_resp = data.get("task_resp") if isinstance(data.get("task_resp"), dict) else {}
                task_data = task_resp.get("data") if isinstance(task_resp.get("data"), dict) else {}
                save_as = task_data.get("save_as") if isinstance(task_data.get("save_as"), dict) else {}
                saved = [str(x) for x in (save_as.get("save_as_top_fids") or [])]
                remain_raw = save_as.get("remain_capacity")
                total_needed = sum(max(0, int(f.size or 0)) for f in chunk)
                if (
                    data.get("task_sync")
                    and not saved
                    and task_data.get("status") == 3
                    and isinstance(remain_raw, (int, float))
                    and int(remain_raw) < total_needed
                ):
                    raise self._quota_error(int(remain_raw), total_needed)
                if not (data.get("task_sync") and saved):
                    task_id = str(data.get("task_id") or "")
                    if not task_id:
                        raise self._error("夸克转存未返回任务 ID")
                    saved = self._poll_task(task_id, len(chunk))
                if not saved:
                    raise self._error("夸克转存未返回保存后的文件 ID")
                saved_by_orig = {}
                for index, saved_fid in enumerate(saved):
                    if index < len(chunk):
                        saved_by_orig[saved_fid] = (index, chunk[index].fid)
            link_resp = self._request(
                "POST", f"{self.DRIVE}/1/clouddrive/file/download",
                params={"pr": "ucpro", "fr": "pc"}, json_body={"fids": saved},
            )
            self._code_error(link_resp, "获取下载直链")
            links = link_resp.get("data") or []
            if not isinstance(links, list):
                raise self._error("夸克下载直链返回格式异常")
            for entry in links:
                if not isinstance(entry, dict):
                    continue
                url = str(entry.get("download_url") or "")
                if not url:
                    continue
                fid = str(entry.get("fid") or "")
                match = saved_by_orig.get(fid)
                if match is not None:
                    orig = chunk[match[0]]
                else:
                    # 某些返回不带 fid：按文件名/大小匹配
                    orig = next((f for f in chunk if str(entry.get("file_name") or "") == f.name), None)
                    if orig is None:
                        orig = next((f for f in chunk if int(entry.get("size") or -1) == f.size), None)
                if orig is None:
                    continue
                results.append(
                    {
                        "provider": "quark", "fid": orig.fid, "title": orig.name,
                        "path": orig.path, "size": int(entry.get("size") or orig.size),
                        "url": url,
                    }
                )
            if not results:
                raise self._error("夸克没有返回可用的下载直链")
        return results

    def download_headers(self) -> dict[str, str]:
        return {
            "Cookie": self.cookie,
            "User-Agent": BROWSER_UA,
            "Referer": f"{self.API}/",
            "Origin": self.API,
            "Accept": "*/*",
        }


class BaiduNetdiskProvider(_ProviderBase):
    provider = "baidu"
    PAN = "https://pan.baidu.com"

    def __init__(self, cookie: str, **kwargs: Any):
        super().__init__(cookie, **kwargs)
        cookies = cookie_dict(self.cookie)
        if "BDUSS" not in cookies:
            raise NetdiskError("百度 Cookie 缺少 BDUSS，请复制 pan.baidu.com 登录后的完整 Cookie")

    def _headers(self, referer: str = "https://pan.baidu.com/") -> dict[str, str]:
        return {
            "Cookie": self.cookie,
            "User-Agent": BROWSER_UA,
            "Referer": referer,
            "Accept": "application/json, text/plain, */*",
        }

    def _merge_cookies(self, resp: Any) -> None:
        cookies = getattr(resp, "cookies", None)
        if cookies is None:
            return
        try:
            updates = cookies.get_dict() if hasattr(cookies, "get_dict") else dict(cookies)
        except Exception:
            updates = {}
        if not updates:
            return
        data = cookie_dict(self.cookie)
        for key, value in updates.items():
            if key and value is not None:
                data[str(key)] = str(value)
        self.cookie = "; ".join(f"{k}={v}" for k, v in data.items())

    def _request(self, method: str, url: str, *, params: dict[str, Any] | None = None,
                 data: dict[str, Any] | None = None, json_body: dict[str, Any] | None = None,
                 headers: dict[str, str] | None = None, allow_redirects: bool = True) -> Any:
        try:
            resp = self.session.request(
                method, url, params=params, data=data, json=json_body,
                headers=headers or self._headers(), timeout=self.timeout, allow_redirects=allow_redirects,
            )
        except Exception as exc:  # noqa: BLE001
            raise self._error(f"百度网盘请求失败：{type(exc).__name__}") from exc
        self._merge_cookies(resp)
        status = int(getattr(resp, "status_code", 200) or 200)
        if status >= 400:
            raise self._error(f"百度网盘接口 HTTP {status}")
        return resp

    @staticmethod
    def _parse_share(url: str, passcode: str = "") -> tuple[str, str, str]:
        raw = str(url or "").strip()
        if not raw:
            raise NetdiskError("请填写百度分享链接")
        parts = urlsplit(raw)
        if "pan.baidu.com" not in (parts.hostname or "").lower() and not raw.startswith("/s/"):
            raise NetdiskError("百度分享链接需为 pan.baidu.com/s/... 形式")
        match = re.search(r"/s/([A-Za-z0-9_-]+)", parts.path if parts.path else raw)
        if not match:
            raise NetdiskError("无法从链接解析出百度分享 ID")
        token = match.group(1)
        surl = token[1:] if token.startswith("1") else token
        code = str(passcode or "").strip()
        if not code:
            query = parse_qs(parts.query)
            for key in ("pwd", "password"):
                if query.get(key):
                    code = str(query[key][0]).strip()
                    break
        canonical = f"https://pan.baidu.com/s/{token}"
        return surl, code, canonical

    def open_share(self, url: str, passcode: str = "") -> NetdiskShare:
        surl, code, canonical = self._parse_share(url, passcode)
        init_url = f"{self.PAN}/share/init?surl={surl}"
        if code:
            resp = self._request(
                "POST", f"{self.PAN}/share/verify",
                params={"surl": surl, "t": str(int(time.time() * 1000)), "channel": "chunlei",
                        "web": "1", "bdstoken": "null", "clienttype": "0"},
                data={"pwd": code, "vcode": "", "vcode_str": ""},
                headers={**self._headers(init_url), "X-Requested-With": "XMLHttpRequest"},
            )
            try:
                verify = resp.json()
            except Exception as exc:  # noqa: BLE001
                raise self._error("百度分享验证返回格式异常") from exc
            errno = int(verify.get("errno", 0) or 0)
            if errno in (-9, -62):
                raise self._error("该百度分享需要验证码，暂不支持自动识别验证码")
            if errno != 0:
                raise self._error(f"百度分享提取码校验失败（errno {errno}）：{verify.get('show_msg') or verify.get('err_msg') or ''}")
        resp = self._request("GET", canonical, headers=self._headers(canonical))
        html = str(getattr(resp, "text", "") or "")
        match = re.search(r"(?:yunData\.setData|locals\.mset)\((.+?)\);", html, re.S)
        if not match:
            if "需要提取码" in html or "输入提取码" in html:
                raise self._error("此百度分享需要提取码，请填写提取码")
            raise self._error("无法读取百度分享页面信息（链接可能失效或页面改版）")
        try:
            shared = json.loads(match.group(1))
        except Exception as exc:  # noqa: BLE001
            raise self._error("百度分享页面数据解析失败") from exc
        if not isinstance(shared, dict):
            raise self._error("百度分享页面数据格式异常")
        uk = shared.get("share_uk") or shared.get("uk")
        share_id = shared.get("shareid") or shared.get("share_id")
        if not uk or not share_id:
            raise self._error("百度分享页面缺少 uk/shareid")
        title = str(shared.get("title") or shared.get("share_title") or "百度分享")
        sign = str(shared.get("sign") or "")
        timestamp = str(shared.get("timestamp") or "")
        bdstoken = str(shared.get("bdstoken") or "")
        files: list[NetdiskFile] = []

        def add_items(items: Any, parent_path: str) -> None:
            if isinstance(items, dict):
                items = items.get("list") or []
            if not isinstance(items, list):
                return
            for it in items:
                if not isinstance(it, dict):
                    continue
                fid = str(it.get("fs_id") or it.get("fid") or it.get("fsid") or it.get("id") or "").strip()
                name = str(it.get("server_filename") or it.get("filename") or it.get("name") or fid).strip()
                if not fid or not name:
                    continue
                is_dir = bool(it.get("isdir") or it.get("is_dir") or it.get("dir"))
                remote_path = str(it.get("path") or "").strip()
                if not remote_path:
                    remote_path = f"/{parent_path}/{name}" if parent_path else f"/{name}"
                path = remote_path.lstrip("/")
                if is_dir:
                    list_sub(remote_path, path)
                else:
                    size_raw = it.get("size")
                    try:
                        size = int(size_raw or 0)
                    except (TypeError, ValueError):
                        size = 0
                    files.append(NetdiskFile(fid=fid, name=name, size=size, path=path, extra={"remote_path": remote_path}))

        def list_sub(dir_path: str, rel_path: str) -> None:
            page = 1
            while page <= 100:
                resp_list = self._request(
                    "GET", f"{self.PAN}/share/list",
                    params={"channel": "chunlei", "clienttype": "0", "web": "1", "page": str(page),
                            "num": "100", "dir": dir_path, "t": str(time.time()), "uk": str(uk),
                            "shareid": str(share_id), "desc": "1", "order": "other",
                            "bdstoken": "null", "showempty": "0"},
                    headers=self._headers(canonical),
                )
                try:
                    data = resp_list.json()
                except Exception as exc:  # noqa: BLE001
                    raise self._error("百度分享目录列表返回格式异常") from exc
                errno = int(data.get("errno", 0) or 0)
                if errno != 0:
                    raise self._error(f"百度分享目录列表失败（errno {errno}）")
                items = data.get("list") or []
                before = len(files)
                # 只处理文件，目录继续递归；避免把目录当文件
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    if bool(it.get("isdir") or it.get("is_dir") or it.get("dir")):
                        sub_fid = str(it.get("fs_id") or it.get("fid") or it.get("id") or "")
                        sub_name = str(it.get("server_filename") or it.get("filename") or it.get("name") or sub_fid)
                        sub_path = str(it.get("path") or (dir_path.rstrip("/") + "/" + sub_name))
                        list_sub(sub_path, (rel_path + "/" + sub_name).lstrip("/"))
                    else:
                        add_items([it], rel_path)
                if len(items) < 100 or len(files) == before and page > 1:
                    break
                page += 1

        add_items(shared.get("file_list"), "")
        if not files:
            raise self._error("此百度分享中没有找到可下载的文件")
        return NetdiskShare(
            provider="baidu", url=canonical, title=title, files=files,
            state={"uk": str(uk), "shareid": str(share_id), "bdstoken": bdstoken,
                   "sign": sign, "timestamp": timestamp, "surl": surl},
        )

    def resolve_downloads(self, share: NetdiskShare, fids: list[str]) -> list[dict[str, Any]]:
        wanted = {str(fid) for fid in fids}
        selected = [f for f in share.files if f.fid in wanted]
        if not selected:
            raise self._error("没有选择可下载的百度文件")
        state = share.state or {}
        sign = str(state.get("sign") or "")
        timestamp = str(state.get("timestamp") or "")
        if not sign or not timestamp:
            raise self._error("百度分享缺少下载签名（需要更新适配器或重新打开分享）")
        cookies = cookie_dict(self.cookie)
        if "STOKEN" not in cookies:
            raise self._error("百度 Cookie 缺少 STOKEN，请在浏览器登录 pan.baidu.com 后重新复制完整 Cookie")
        results: list[dict[str, Any]] = []
        for start in range(0, len(selected), 100):
            chunk = selected[start:start + 100]
            fid_list = []
            for f in chunk:
                try:
                    fid_list.append(int(f.fid))
                except ValueError:
                    fid_list.append(f.fid)
            resp = self._request(
                "POST", f"{self.PAN}/api/sharedownload",
                params={"sign": sign, "timestamp": timestamp, "channel": "chunlei",
                        "web": "1", "app_id": "250528", "clienttype": "0"},
                data={"encrypt": "0", "product": "share", "type": "dlink",
                      "uk": str(state.get("uk") or ""), "primaryid": str(state.get("shareid") or ""),
                      "fid_list": json.dumps(fid_list)},
                headers={**self._headers(share.url), "X-Requested-With": "XMLHttpRequest",
                         "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            )
            try:
                data = resp.json()
            except Exception as exc:  # noqa: BLE001
                raise self._error("百度下载直链接口返回格式异常") from exc
            errno = int(data.get("errno", 0) or 0)
            if errno != 0:
                raise self._error(f"百度获取下载直链失败（errno {errno}）：{data.get('errmsg') or data.get('show_msg') or ''}")
            links = data.get("list") or []
            by_fid = {f.fid: f for f in chunk}
            for entry in links:
                if not isinstance(entry, dict):
                    continue
                url = str(entry.get("dlink") or entry.get("url") or "")
                if not url:
                    continue
                fid = str(entry.get("fs_id") or entry.get("fsid") or "")
                orig = by_fid.get(fid)
                if orig is None:
                    name = str(entry.get("server_filename") or entry.get("filename") or "")
                    orig = next((f for f in chunk if f.name == name), None)
                if orig is None:
                    continue
                results.append(
                    {
                        "provider": "baidu", "fid": orig.fid, "title": orig.name,
                        "path": orig.path, "size": orig.size, "url": url,
                    }
                )
        if not results:
            raise self._error("百度没有返回可用的下载直链")
        return results

    def download_headers(self) -> dict[str, str]:
        return {
            "Cookie": self.cookie,
            "User-Agent": BAIDU_PCS_UA,
            "Referer": "https://pan.baidu.com/",
            "Accept": "*/*",
        }


def make_netdisk_provider(provider: str, cookie: str, *, proxy: str = "", timeout: float = 30.0, session: Any = None) -> _ProviderBase:
    key = str(provider or "").strip().lower()
    if key == "quark":
        return QuarkNetdiskProvider(cookie, proxy=proxy, timeout=timeout, session=session)
    if key == "baidu":
        return BaiduNetdiskProvider(cookie, proxy=proxy, timeout=timeout, session=session)
    raise NetdiskError(f"不支持的网盘类型：{provider}")


__all__ = [
    "NetdiskError",
    "NetdiskFile",
    "NetdiskShare",
    "QuarkNetdiskProvider",
    "BaiduNetdiskProvider",
    "NETDISK_PROVIDERS",
    "make_netdisk_provider",
    "normalize_cookie_text",
    "detect_netdisk_share_url",
]
