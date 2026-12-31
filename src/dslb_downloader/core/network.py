"""本机网络与队列自动配置（0.10.0）。

- 代理检测优先级：显式环境变量 DSLB_DOWNLOADER_PROXY（即使为空也视为显式直连）
  → HTTPS_PROXY/HTTP_PROXY/ALL_PROXY 等标准环境变量 → Windows 系统代理
  → 本机常见代理端口回环探测；均无则直连。
- 并发建议：按 CPU 线程自动取 2–4，可用环境变量 DSLB_DOWNLOADER_CONCURRENCY 覆盖。
- 手动覆盖在 Runtime.save_network_settings(network_mode="manual") 层处理；
  本模块只读探测、不写配置、不访问外网。
"""
from __future__ import annotations

import os
import socket
from typing import Any, Mapping
from urllib.parse import urlsplit

ENV_PROXY = "DSLB_DOWNLOADER_PROXY"
ENV_CONCURRENCY = "DSLB_DOWNLOADER_CONCURRENCY"
COMMON_PROXY_PORTS: tuple[int, ...] = (7890, 7897, 10809, 10808)
_PROXY_ENV_KEYS: tuple[str, ...] = (
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy",
)
_SYSTEM_PROXY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def normalize_proxy(value: Any) -> str:
    """把代理地址归一为 http(s)://host:port；空/不支持协议返回空串。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return ""
    # 去掉末尾 /；保留可能的账号密码（仅内存使用，不写日志）
    return text.rstrip("/")


def parse_system_proxy_server(raw: Any) -> str:
    """解析 Windows ProxyServer 值：'host:port' 或 'http=...;https=...;socks=...'。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    if "=" in text:
        mapping: dict[str, str] = {}
        for part in text.split(";"):
            if "=" in part:
                key, _, val = part.partition("=")
                mapping[key.strip().lower()] = val.strip()
        for scheme in ("https", "http"):
            candidate = mapping.get(scheme)
            if candidate:
                normalized = normalize_proxy(candidate)
                if normalized:
                    return normalized
        return ""  # 仅 socks 等暂不支持的协议，交由后续探测
    for part in text.split(";"):
        normalized = normalize_proxy(part)
        if normalized:
            return normalized
    return ""


def _read_windows_proxy() -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg  # type: ignore[import-not-found]
    except Exception:
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SYSTEM_PROXY_KEY) as key:
            try:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            except OSError:
                enabled = 0
            if not int(enabled or 0):
                return ""
            try:
                server, _ = winreg.QueryValueEx(key, "ProxyServer")
            except OSError:
                return ""
            return parse_system_proxy_server(server)
    except OSError:
        return ""


def _probe_port(port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=float(timeout)):
            return True
    except OSError:
        return False


def detect_system_proxy(
    env: Mapping[str, str] | None = None,
    *,
    probe_ports: tuple[int, ...] = COMMON_PROXY_PORTS,
    probe_timeout: float = 0.15,
) -> tuple[str, str]:
    """返回 (proxy_url, source_label)；只探测本机回环，不访问外网。"""
    env_map = os.environ if env is None else env
    if ENV_PROXY in env_map:
        raw = str(env_map.get(ENV_PROXY) or "").strip()
        if not raw:
            return "", f"环境变量 {ENV_PROXY}（直连）"
        normalized = normalize_proxy(raw)
        if normalized:
            return normalized, f"环境变量 {ENV_PROXY}"
    for key in _PROXY_ENV_KEYS:
        raw = str(env_map.get(key) or "").strip()
        if raw:
            normalized = normalize_proxy(raw)
            if normalized:
                return normalized, f"环境变量 {key}"
    system_proxy = _read_windows_proxy()
    if system_proxy:
        return system_proxy, "Windows 系统代理"
    for port in probe_ports:
        if _probe_port(port, probe_timeout):
            return f"http://127.0.0.1:{port}", f"本机代理端口 127.0.0.1:{port}"
    return "", "直连（未检测到系统/本机代理）"


def detect_concurrency(
    env: Mapping[str, str] | None = None,
    *,
    cpu_count: int | None = None,
) -> tuple[int, str]:
    """返回 (并发建议值 1–16, 说明)。环境变量可覆盖。"""
    env_map = os.environ if env is None else env
    raw = str(env_map.get(ENV_CONCURRENCY) or "").strip()
    if raw:
        try:
            value = max(1, min(16, int(raw)))
        except ValueError:
            pass
        else:
            return value, f"环境变量 {ENV_CONCURRENCY}"
    threads = int(cpu_count if cpu_count is not None else (os.cpu_count() or 4))
    threads = max(1, threads)
    value = max(2, min(4, int(round(threads / 4.0))))
    return value, f"自动（{threads} 线程 → {value} 并发）"


def detect_network_settings(
    env: Mapping[str, str] | None = None,
    *,
    cpu_count: int | None = None,
) -> dict[str, Any]:
    proxy, proxy_source = detect_system_proxy(env)
    concurrency, concurrency_source = detect_concurrency(env, cpu_count=cpu_count)
    return {
        "proxy": proxy,
        "proxy_source": proxy_source,
        "max_concurrent": concurrency,
        "max_concurrent_source": concurrency_source,
    }


__all__ = [
    "COMMON_PROXY_PORTS",
    "ENV_CONCURRENCY",
    "ENV_PROXY",
    "detect_concurrency",
    "detect_network_settings",
    "detect_system_proxy",
    "normalize_proxy",
    "parse_system_proxy_server",
]
