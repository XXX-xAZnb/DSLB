"""UI 运行时：持有数据库、来源、下载队列与内置下载引擎。

- 所有写库/网络操作走 core 层（DownloaderService / TaskQueue / 原生后端）；
- 内置引擎懒启动（首次下载/开始队列时），全部进程内完成，不再启动 aria2c / yt-dlp.exe / Bili23；
- QTimer 只负责派发/轮询并广播 state_changed，页面据此刷新。
"""
from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
import time
import uuid
import warnings
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from PySide6.QtCore import QObject, QTimer, Signal

from ..adapters.backends import (
    BilibiliNativeBackend,
    BrowserDownloadBackend,
    NativeDownloadBackend,
    bilibili_engine_status,
    native_engine_status,
    prepare_bilibili_tasks,
)
from ..adapters.backends.bilibili_engine import (
    episodes_from_pgc,
    fetch_pgc_season,
    safe_filename,
    season_meta_from_pgc,
)
from ..adapters.sources.bilibili import fetch_video_detail
from ..adapters.sources.anime_meta import fetch_acgrip_detail, search_bangumi_anime
from ..adapters.sources import build_default_sources
from ..core.artifacts import SIDECAR_SUFFIXES
from ..core.bilibili_auth import (
    BilibiliAuthError,
    BilibiliQrLogin,
    dump_cookies_for_store,
    load_cookies_from_store,
    read_cookie_file,
    write_cookie_file,
)
from ..core.credentials import CredentialStore
from ..core.db import Database
from ..core.handoff_store import HandoffService
from ..core.http import HttpClient
from ..core.models import CheckReport, DownloadTask, SearchHit, SearchReport, SourceAdapter, TaskStatus
from ..core.network import detect_network_settings, normalize_proxy
from ..core.netdisk import (
    NETDISK_PROVIDERS,
    NetdiskError,
    cookie_dict,
    make_netdisk_provider,
    normalize_cookie_text,
)
from ..core.netdisk_qr import make_qr_login
from ..core.paths import AppPaths
from ..core.queue import TaskQueue
from ..core.redact import redact_text
from ..core.resource_sites import (
    RESOURCE_SITES_SETTING,
    classify_browser_download,
    normalize_site_name,
    normalize_site_note,
    normalize_site_url,
)
from ..core.rules import RuleError, RuleSet
from ..core.search import search_anime
from ..core.service import DownloaderService
from ..core.scheduler import Scheduler, SchedulerTick
from .workers import run_async

NETWORK_RECHECK_INTERVAL_MS = 10000
SUBSCRIPTION_AUTO_INTERVAL_MS = 30000

DEFAULT_UI_SETTINGS: dict[str, Any] = {
    "theme": "light",
    "proxy": "",
    "network_mode": "auto",
    "max_concurrent": 2,
    "default_backend": "native",
    "cookies_file": "",
    "bilibili_cookies_file": "",
    "default_rules": {
        "include_keywords": [],
        "exclude_keywords": [],
        "max_items_per_check": 10,
    },
}


def classify_files(files: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把任务目录里的文件分成主产物与辅助文件（.torrent/.part 等）。"""
    primary: list[dict[str, Any]] = []
    sidecar: list[dict[str, Any]] = []
    for row in files:
        name = str(row.get("name") or "").casefold()
        (sidecar if name.endswith(SIDECAR_SUFFIXES) else primary).append(row)
    return primary, sidecar


class Runtime(QObject):
    state_changed = Signal()
    backend_changed = Signal()
    toast_requested = Signal(str, str)

    def __init__(
        self,
        paths: AppPaths | None = None,
        *,
        sources: Mapping[str, SourceAdapter] | None = None,
        http: HttpClient | None = None,
        start_timer: bool = True,
    ):
        super().__init__()
        self.paths = (paths or AppPaths.default()).ensure()
        self.db = Database(self.paths.db_path)
        # 0.9.0 起默认且唯一的外部下载入口是内置引擎；旧设置值迁移为 native。
        if str(self.db.get_setting("default_backend", "") or "") != "native":
            self.db.set_setting("default_backend", "native")
        self.theme = self._theme_setting()
        stored_mode = str(self.db.get_setting("network_mode", "auto") or "auto").strip().lower()
        self.network_mode = stored_mode if stored_mode in ("auto", "manual") else "auto"
        if self.network_mode == "auto":
            detected = detect_network_settings()
            self.proxy = str(detected.get("proxy") or "")
            self.proxy_source = str(detected.get("proxy_source") or "")
            auto_concurrency = int(detected.get("max_concurrent") or 2)
            self.concurrency_source = str(detected.get("max_concurrent_source") or "")
            self.db.set_setting("network_mode", "auto")
            self.db.set_setting("proxy", self.proxy)
            self.db.set_setting("max_concurrent", max(1, min(16, auto_concurrency)))
        else:
            self.proxy = normalize_proxy(self.db.get_setting("proxy", DEFAULT_UI_SETTINGS["proxy"]))
            self.proxy_source = "手动配置"
            self.concurrency_source = "手动配置"
        self.http = http or HttpClient(proxy=self.proxy, timeout=45)
        self._http_injected = http is not None
        self._sources_injected = sources is not None
        self.sources: dict[str, SourceAdapter] = (
            dict(sources) if sources is not None else build_default_sources(self.http)
        )
        self.service = self._make_service({})
        self.backend: NativeDownloadBackend | None = None
        self.bilibili_backend: BilibiliNativeBackend | None = None
        self._bilibili_cookie_dir = ""
        self._repair_bilibili_cookie_file()
        self.backend_active = False
        self.backend_message = "未启动"
        self.backend_port: int | None = None
        self.backend_mode = "builtin"
        self._bilibili_login: BilibiliQrLogin | None = None
        self._work_meta_cache: dict[str, list[dict[str, Any]]] = {}
        self._session_prepared = False
        self._shutdown_done = False
        self._background_paused = False
        self._last_tick_error = ""
        self._task_delete_guard: Callable[[str], None] | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(800)
        self._timer.timeout.connect(self._tick)
        self._start_timers = bool(start_timer)
        self._network_timer = QTimer(self)
        self._network_timer.setInterval(NETWORK_RECHECK_INTERVAL_MS)
        self._network_timer.timeout.connect(self._on_network_probe_timer)
        self._network_probe_inflight = False
        self._network_probe_worker: Any = None
        self._network_probe_callbacks: list[Callable[[], None]] = []
        self._subscription_timer = QTimer(self)
        self._subscription_timer.setInterval(SUBSCRIPTION_AUTO_INTERVAL_MS)
        self._subscription_timer.timeout.connect(self._on_subscription_timer)
        self._subscription_check_inflight = False
        self._subscription_worker: Any = None
        self._netdisk_shares: dict[str, Any] = {}
        self._netdisk_share_seq = 0
        self._netdisk_qr_login: Any = None
        self.browser_backend = BrowserDownloadBackend()
        self._browser_profiles: dict[str, Any] = {}
        self._browser_handoff_attempted: set[str] = set()
        if start_timer:
            self._timer.start()
            if self.network_mode == "auto":
                self._network_timer.start()
            self._subscription_timer.start()

    # ------------------------------------------------------------------ 设置读取

    def _theme_setting(self) -> str:
        value = str(self.db.get_setting("theme", DEFAULT_UI_SETTINGS["theme"]) or "light")
        try:
            from .theme import THEMES
        except Exception:
            THEMES = {}
        return value if value in THEMES else "light"

    def max_concurrent(self) -> int:
        try:
            return max(1, int(self.db.get_setting("max_concurrent", DEFAULT_UI_SETTINGS["max_concurrent"])))
        except (TypeError, ValueError):
            return int(DEFAULT_UI_SETTINGS["max_concurrent"])

    def default_backend(self) -> str:
        return "native"

    def _make_service(self, backends: Mapping[str, Any]) -> DownloaderService:
        return DownloaderService(
            self.db,
            self.paths,
            sources=self.sources,
            backends=backends,
            max_concurrent=self.max_concurrent(),
        )

    def default_rules(self) -> dict[str, Any]:
        raw = self.db.get_setting("default_rules", DEFAULT_UI_SETTINGS["default_rules"])
        try:
            return RuleSet.from_dict(raw if isinstance(raw, dict) else {}).to_dict()
        except RuleError:
            return RuleSet.from_dict({}).to_dict()

    def default_rules_for_form(self) -> dict[str, Any]:
        rules = self.default_rules()
        return {
            "include_keywords": list(rules.get("include_keywords") or []),
            "exclude_keywords": list(rules.get("exclude_keywords") or []),
            "max_items_per_check": rules.get("max_items_per_check") or 10,
        }

    def save_theme(self, mode: str) -> None:
        try:
            from .theme import THEMES
        except Exception:
            THEMES = {}
        mode = mode if mode in THEMES else "light"
        self.theme = mode
        self.db.set_setting("theme", mode)
        self.state_changed.emit()

    def network_info(self) -> dict[str, Any]:
        """当前生效网络/队列设置与自动检测说明（读缓存状态，不阻塞重检）。"""
        info: dict[str, Any] = {}
        if self.network_mode == "auto":
            info = {
                "proxy": self.proxy,
                "proxy_source": self.proxy_source,
                "max_concurrent": self.max_concurrent(),
                "max_concurrent_source": self.concurrency_source,
            }
        return {
            "mode": self.network_mode,
            "proxy": self.proxy,
            "proxy_source": self.proxy_source,
            "max_concurrent": self.max_concurrent(),
            "concurrency_source": self.concurrency_source,
            "detected": info,
        }

    def preview_network_detection(self) -> dict[str, Any]:
        return detect_network_settings()

    def save_network_settings(
        self,
        *,
        proxy: str,
        max_concurrent: int,
        bilibili_cookies_file: str | None = None,
        cookies_file: str | None = None,
        network_mode: str | None = None,
    ) -> None:
        mode = str(network_mode if network_mode is not None else "manual").strip().lower()
        if mode not in ("auto", "manual"):
            raise ValueError("网络配置模式只能是 auto / manual")
        if mode == "auto":
            detected = detect_network_settings()
            proxy = str(detected.get("proxy") or "")
            proxy_source = str(detected.get("proxy_source") or "自动检测")
            concurrency = max(1, min(16, int(detected.get("max_concurrent") or 2)))
            concurrency_source = str(detected.get("max_concurrent_source") or "自动检测")
        else:
            proxy = normalize_proxy(proxy)
            proxy_source = "手动配置"
            concurrency_source = "手动配置"
            try:
                concurrency = max(1, min(16, int(max_concurrent)))
            except (TypeError, ValueError) as exc:
                raise ValueError("并发上限必须是 1–16 的整数") from exc
        proxy_changed = proxy != self.proxy
        self.network_mode = mode
        self.proxy_source = proxy_source
        self.concurrency_source = concurrency_source
        self.proxy = proxy
        self.db.set_setting("network_mode", mode)
        self.db.set_setting("proxy", proxy)
        self.db.set_setting("max_concurrent", concurrency)
        if bilibili_cookies_file is not None:
            cookies = str(bilibili_cookies_file or "").strip()
            self.db.set_setting("bilibili_cookies_file", cookies)
            if self.bilibili_backend is not None:
                self.bilibili_backend.cookies_file = cookies
        if cookies_file is not None:
            cookies = str(cookies_file or "").strip()
            self.db.set_setting("cookies_file", cookies)
            if self.backend is not None:
                self.backend.cookies_file = cookies
        if proxy_changed and not self._http_injected:
            self.http = HttpClient(proxy=proxy, timeout=45)
            if not self._sources_injected:
                self.sources = build_default_sources(self.http)
        if self.backend is not None:
            self.backend.proxy = proxy
            self.backend.http = self.http
        if self.bilibili_backend is not None:
            self.bilibili_backend.proxy = proxy
            self.bilibili_backend.http = self.http
        # 重建 service 让新并发/来源生效；已运行后端保持同一实例
        self.service = self._make_service(self._active_backends())
        if mode == "auto" and self._start_timers and not self._shutdown_done:
            if not self._network_timer.isActive():
                self._network_timer.start()
        else:
            self._network_timer.stop()
        self.state_changed.emit()
        self.backend_changed.emit()

    # ------------------------------------------------------------------ 网络自动重检

    def _on_network_probe_timer(self) -> None:
        """auto 模式低频兜底探测（10s；真实变化由打开搜索/检索/开始下载触发即时探测）。"""
        if self._shutdown_done or self.network_mode != "auto":
            return
        self._ensure_network_probe()

    def _ensure_network_probe(self) -> None:
        if self._shutdown_done or self.network_mode != "auto" or self._network_probe_inflight:
            return
        self._network_probe_inflight = True

        def cleanup() -> None:
            self._network_probe_inflight = False
            self._network_probe_worker = None
            # 回调里若又请求了刷新（探测仍在途而未启动），清理后补起一次
            if (
                self._network_probe_callbacks
                and not self._shutdown_done
                and self.network_mode == "auto"
            ):
                self._ensure_network_probe()

        worker = run_async(
            detect_network_settings,
            on_success=self._finish_network_probe,
            on_error=self._finish_network_probe_error,
            on_finished=cleanup,
        )
        self._network_probe_worker = worker

    def request_network_refresh(self, callback: Callable[[], None] | None = None) -> None:
        """在关键操作（打开搜索/执行检索/开始下载）前刷新一次自动网络配置。

        - auto 且启用周期（生产 Runtime）时后台探测，完成并应用后调用 callback；探测在途则合并。
        - manual 或未启用 timer（测试/离线工具）直接执行 callback，不触网。
        """
        if self._shutdown_done:
            return
        if self.network_mode != "auto" or not self._start_timers:
            if callback is not None:
                callback()
            return
        if callback is not None:
            self._network_probe_callbacks.append(callback)
        self._ensure_network_probe()

    def _drain_network_callbacks(self) -> None:
        pending = list(self._network_probe_callbacks)
        self._network_probe_callbacks.clear()
        for callback in pending:
            try:
                callback()
            except Exception:  # noqa: BLE001 - 回调失败不阻塞后续刷新
                continue

    def _finish_network_probe(self, detected: Any) -> None:
        if self._shutdown_done:
            self._network_probe_callbacks.clear()
            return
        if not self._shutdown_done and self.network_mode == "auto" and isinstance(detected, Mapping):
            self._apply_auto_detected(detected)
        self._drain_network_callbacks()

    def _finish_network_probe_error(self, _message: str) -> None:
        if self._shutdown_done:
            self._network_probe_callbacks.clear()
            return
        self._drain_network_callbacks()

    def refresh_network_if_auto(self, detected: Mapping[str, Any] | None = None) -> bool:
        """同步重检一次并应用（auto 模式）；返回是否发生了配置变更。测试/内部复用。"""
        if self._shutdown_done or self.network_mode != "auto":
            return False
        data = dict(detected) if isinstance(detected, Mapping) else detect_network_settings()
        return self._apply_auto_detected(data)

    def _apply_auto_detected(self, detected: Mapping[str, Any]) -> bool:
        proxy = str(detected.get("proxy") or "")
        proxy_source = str(detected.get("proxy_source") or "自动检测")
        try:
            concurrency = max(1, min(16, int(detected.get("max_concurrent") or 2)))
        except (TypeError, ValueError):
            concurrency = 2
        concurrency_source = str(detected.get("max_concurrent_source") or "自动检测")
        if (
            proxy == self.proxy
            and proxy_source == self.proxy_source
            and concurrency == self.max_concurrent()
            and concurrency_source == self.concurrency_source
        ):
            return False
        proxy_changed = proxy != self.proxy
        self.proxy = proxy
        self.proxy_source = proxy_source
        self.concurrency_source = concurrency_source
        self.db.set_setting("proxy", proxy)
        self.db.set_setting("max_concurrent", concurrency)
        if proxy_changed and not self._http_injected:
            self.http = HttpClient(proxy=proxy, timeout=45)
            if not self._sources_injected:
                self.sources = build_default_sources(self.http)
        if self.backend is not None:
            self.backend.proxy = proxy
            self.backend.http = self.http
        if self.bilibili_backend is not None:
            self.bilibili_backend.proxy = proxy
            self.bilibili_backend.http = self.http
        # 重建 service 让新并发生效；已运行后端/队列状态保留在同一 DB 与后端实例
        self.service = self._make_service(self._active_backends())
        self.state_changed.emit()
        self.backend_changed.emit()
        return True

    # ------------------------------------------------------------------ 订阅自动检查

    def _on_subscription_timer(self) -> None:
        """低频轮询到期订阅（默认 30s 检查一次到期列表；真正抓取走后台 worker）。"""
        self.check_due_subscriptions_now()

    def check_due_subscriptions_now(self) -> bool:
        """把所有已启用且到期的订阅交给后台 worker 检查；有到期项返回 True。"""
        if self._shutdown_done or self._subscription_check_inflight:
            return False
        try:
            due = Scheduler(self.db, self.service).due_subscriptions()
        except Exception:
            return False
        if not due:
            return False
        ids = [sub.id for sub in due]
        service = self.service
        self._subscription_check_inflight = True

        def work() -> SchedulerTick:
            return self._run_due_subscription_checks(ids, service)

        worker = run_async(
            work,
            on_success=self._finish_auto_subscription_checks,
            on_error=self._finish_auto_subscription_checks_error,
            on_finished=self._reset_auto_subscription_check,
        )
        self._subscription_worker = worker
        return True

    @staticmethod
    def _run_due_subscription_checks(ids: list[str], service: DownloaderService) -> SchedulerTick:
        tick = SchedulerTick()
        for subscription_id in ids:
            try:
                tick.checked.append(service.check_subscription(subscription_id))
            except Exception as exc:  # noqa: BLE001 - 单订阅失败不拖垮其他订阅
                tick.errors.append(redact_text(f"检查订阅 {subscription_id} 失败: {exc}")[:300])
        return tick

    def _reset_auto_subscription_check(self) -> None:
        self._subscription_check_inflight = False
        self._subscription_worker = None

    def _finish_auto_subscription_checks_error(self, message: str) -> None:
        if self._shutdown_done:
            return
        self.toast_requested.emit(f"自动检查订阅失败：{redact_text(str(message))[:200]}", "danger")

    def _finish_auto_subscription_checks(self, tick: Any) -> None:
        if self._shutdown_done or not isinstance(tick, SchedulerTick):
            return
        reports = list(tick.checked)
        errors = list(tick.errors)
        accepted = sum(int(r.accepted or 0) for r in reports if getattr(r, "status", "") == "ok")
        baseline = sum(
            int(r.skipped_baseline or 0) for r in reports if getattr(r, "status", "") == "ok"
        )
        failed = sum(1 for r in reports if getattr(r, "status", "") != "ok") + len(errors)
        started = False
        if accepted and bool(self.db.get_setting("auto_enqueue", True)):
            try:
                self.start_queue()
                started = True
            except Exception as exc:  # noqa: BLE001
                errors.append(redact_text(f"启动下载队列失败: {exc}")[:200])
                failed += 1
        if reports or errors:
            if not reports:
                message = f"自动检查订阅：{failed} 个异常"
            else:
                parts = [f"自动检查 {len(reports)} 个订阅"]
                if accepted:
                    parts.append(f"新增 {accepted} 个任务" + ("，已开始下载" if started else ""))
                elif baseline:
                    parts.append(f"记录 {baseline} 条首次基线")
                else:
                    parts.append("没有新内容")
                if failed:
                    parts.append(f"{failed} 个异常")
                message = "：".join([parts[0], " · ".join(parts[1:])]) if len(parts) > 1 else parts[0]
            tone = "success" if accepted and not failed else ("danger" if failed and not accepted else ("warning" if failed else "info"))
            self.toast_requested.emit(message, tone)
        self.state_changed.emit()

    def save_default_rules(self, rules: dict[str, Any]) -> dict[str, Any]:
        rule_set = RuleSet.from_dict(rules)
        data = rule_set.to_dict()
        self.db.set_setting("default_rules", data)
        return data

    # ------------------------------------------------------------------ 搜索 / 订阅

    def search(self, keyword: str, sources: list[str] | None = None, limit: int = 12) -> SearchReport:
        # Mikan 搜索页一次返回该关键词的全部发布行（按字幕组聚合需要完整列表）；其余源保持轻量 limit。
        return search_anime(
            keyword,
            self.sources,
            sources=sources,
            limit_per_source=limit,
            source_limits={"mikan": 500},
        )

    def resolve_search_download_url(self, hit: Any) -> str:
        """公开书源等需要二次解析（如 Standard Ebooks 下载令牌）时返回最终文件 URL。"""
        url = str(getattr(hit, "url", "") or "")
        adapter = self.sources.get(str(getattr(hit, "source", "") or ""))
        resolver = getattr(adapter, "resolve_download_url", None)
        if callable(resolver):
            return str(resolver(hit) or url)
        return url

    def list_subscriptions(self):
        return self.db.list_subscriptions()

    def get_subscription(self, subscription_id: str):
        return self.db.get_subscription(subscription_id)

    def save_subscription(self, fields: dict[str, Any], subscription_id: str | None = None):
        data = dict(fields)
        if subscription_id:
            return self.service.update_subscription(subscription_id, **data)
        return self.service.create_subscription(**data)

    def preview_new_subscription(self, fields: dict[str, Any]) -> CheckReport:
        return self.service.preview_new_subscription(**dict(fields))

    def preview_subscription(self, subscription_id: str) -> CheckReport:
        return self.service.check_subscription(subscription_id, preview=True)

    def check_subscription(self, subscription_id: str) -> CheckReport:
        return self.service.check_subscription(subscription_id)

    def toggle_subscription(self, subscription_id: str, enabled: bool) -> None:
        self.service.update_subscription(subscription_id, enabled=bool(enabled))
        self.state_changed.emit()

    def delete_subscription(self, subscription_id: str) -> None:
        self.db.delete_subscription(subscription_id)
        self.state_changed.emit()

    # ------------------------------------------------------------------ 网盘分享下载

    def _netdisk_store(self) -> CredentialStore:
        return CredentialStore(self.paths.secrets_path)

    @staticmethod
    def _netdisk_key(provider: str) -> str:
        key = str(provider or "").strip().lower()
        if key not in NETDISK_PROVIDERS:
            raise ValueError(f"不支持的网盘类型：{provider}")
        return f"netdisk_{key}_cookie"

    def netdisk_account_status(self) -> dict[str, dict[str, Any]]:
        store = self._netdisk_store()
        result: dict[str, dict[str, Any]] = {}
        for key, label in NETDISK_PROVIDERS.items():
            cookie = store.get(self._netdisk_key(key)) or ""
            result[key] = {"provider": key, "label": label, "logged_in": bool(cookie.strip())}
        return result

    def save_netdisk_cookie(self, provider: str, cookie: str) -> None:
        key = self._netdisk_key(provider)
        text = normalize_cookie_text(cookie)
        if not text:
            raise ValueError("Cookie 不能为空")
        if len(text) > 20000:
            raise ValueError("Cookie 内容过长")
        if key == "netdisk_quark_cookie":
            values = cookie_dict(text)
            if not (values.get("__puus") or values.get("__pus")):
                raise ValueError("夸克 Cookie 缺少 __puus/__pus，请复制 pan.quark.cn 登录后的完整 Cookie")
        if key == "netdisk_baidu_cookie" and "BDUSS=" not in text:
            raise ValueError("百度 Cookie 缺少 BDUSS，请复制 pan.baidu.com 登录后的完整 Cookie")
        self._netdisk_store().set(key, text)
        self.state_changed.emit()

    def clear_netdisk_cookie(self, provider: str) -> None:
        key = self._netdisk_key(provider)
        try:
            self._netdisk_store().delete(key)
        except Exception:
            pass
        self._netdisk_shares.clear()
        self.state_changed.emit()

    def _netdisk_cookie(self, provider: str) -> str:
        return self._netdisk_store().get(self._netdisk_key(provider)) or ""

    def _persist_netdisk_cookie(self, provider: str, client: Any) -> None:
        """写回 provider 刷新过的 Cookie。

        夸克接口响应会轮换 __puus；不写回的话，随后原生下载器重新按旧 Cookie
        构造 provider 去请求直链会被 CDN 返回 412。只在确实变化时写 DPAPI。
        """
        cookie = str(getattr(client, "cookie", "") or "").strip()
        if not cookie:
            return
        key = self._netdisk_key(provider)
        store = self._netdisk_store()
        if (store.get(key) or "") == cookie:
            return
        store.set(key, cookie)

    def _netdisk_provider(self, provider: str, session: Any = None) -> Any:
        cookie = self._netdisk_cookie(provider)
        if not cookie.strip():
            label = NETDISK_PROVIDERS.get(str(provider or "").lower(), str(provider))
            raise NetdiskError(f"请先登录{label}（粘贴 Cookie）")
        return make_netdisk_provider(provider, cookie, proxy=self.proxy, timeout=30.0, session=session)

    def _netdisk_download_headers(self, task: Any) -> dict[str, str]:
        meta = getattr(task, "meta", None)
        if not isinstance(meta, dict):
            return {}
        headers: dict[str, str] = {}
        source_headers = meta.get("source_headers")
        if isinstance(source_headers, dict):
            headers.update(
                {
                    str(key): str(value)
                    for key, value in source_headers.items()
                    if str(key or "").strip() and value is not None
                }
            )
        provider = str(meta.get("netdisk_provider") or "")
        if provider in NETDISK_PROVIDERS:
            try:
                headers.update(dict(self._netdisk_provider(provider).download_headers()))
            except Exception:
                pass
        return headers

    def netdisk_open_share(self, provider: str, url: str, passcode: str = "") -> dict[str, Any]:
        client = self._netdisk_provider(provider)
        try:
            share = client.open_share(url, passcode)
        finally:
            # 即使接口报错，响应的 Set-Cookie 也可能已经换过 __puus；能写则写。
            try:
                self._persist_netdisk_cookie(provider, client)
            except Exception:
                pass
        self._netdisk_share_seq += 1
        share_id = f"nd_{self._netdisk_share_seq}_{id(share):x}"
        self._netdisk_shares[share_id] = share
        return {
            "share_id": share_id,
            "provider": share.provider,
            "title": share.title,
            "files": [
                {"fid": f.fid, "name": f.name, "size": f.size, "path": f.path}
                for f in share.files
            ],
        }

    def netdisk_resolve_downloads(self, provider: str, share_id: str, fids: list[str]) -> list[dict[str, Any]]:
        share = self._netdisk_shares.get(str(share_id))
        if share is None or getattr(share, "provider", "") != str(provider):
            raise NetdiskError("网盘分享会话已过期，请重新打开分享")
        client = self._netdisk_provider(provider)
        try:
            return client.resolve_downloads(share, [str(fid) for fid in fids])
        finally:
            try:
                self._persist_netdisk_cookie(provider, client)
            except Exception:
                pass

    def netdisk_qr_start(self, provider: str) -> dict[str, Any]:
        self.netdisk_qr_cancel()
        login = make_qr_login(provider, proxy=self.proxy, timeout=15.0)
        info = login.start()
        self._netdisk_qr_login = login
        return dict(info or {})

    def netdisk_qr_poll(self) -> dict[str, Any]:
        login = self._netdisk_qr_login
        if login is None:
            return {"status": "error", "message": "尚未开始扫码登录"}
        result = dict(login.poll() or {})
        state = str(result.get("status") or "")
        if state == "success":
            provider = getattr(login, "provider", "")
            cookie = str(result.pop("cookie", "") or "")
            try:
                self.save_netdisk_cookie(provider, cookie)
            except Exception as exc:  # noqa: BLE001
                self._netdisk_qr_login = None
                return {"status": "error", "message": redact_text(str(exc))[:180]}
            self._netdisk_qr_login = None
            return {"status": "success", "provider": provider}
        if state in ("expired", "error"):
            self._netdisk_qr_login = None
        return result

    def netdisk_qr_cancel(self) -> None:
        self._netdisk_qr_login = None

    # ------------------------------------------------------------------ 资源站入口

    def list_resource_sites(self) -> list[dict[str, Any]]:
        raw = self.db.get_setting(RESOURCE_SITES_SETTING, [])
        if not isinstance(raw, list):
            return []
        result: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            site_id = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            url = str(item.get("url") or "").strip()
            if not site_id or not name or not url:
                continue
            result.append(
                {
                    "id": site_id,
                    "name": name,
                    "url": url,
                    "note": str(item.get("note") or ""),
                    "created_at_ms": int(item.get("created_at_ms") or 0),
                    "updated_at_ms": int(item.get("updated_at_ms") or 0),
                    "last_opened_at_ms": int(item.get("last_opened_at_ms") or 0),
                }
            )
        result.sort(key=lambda item: (item["created_at_ms"], item["id"]))
        return result

    def save_resource_site(
        self,
        name: str,
        url: str,
        note: str = "",
        *,
        site_id: str | None = None,
    ) -> dict[str, Any]:
        clean_name = normalize_site_name(name)
        clean_url = normalize_site_url(url)
        clean_note = normalize_site_note(note)
        sites = self.list_resource_sites()
        now = int(time.time() * 1000)
        target: dict[str, Any] | None = None
        if site_id:
            target = next((item for item in sites if item["id"] == str(site_id)), None)
            if target is None:
                raise ValueError("资源站不存在或已被删除")
        for item in sites:
            if item["url"].strip().rstrip("/") == clean_url.rstrip("/") and (
                target is None or item["id"] != target["id"]
            ):
                raise ValueError("这个网址已经添加过了")
        if target is None:
            site = {
                "id": f"rs_{uuid.uuid4().hex[:12]}",
                "name": clean_name,
                "url": clean_url,
                "note": clean_note,
                "created_at_ms": now,
                "updated_at_ms": now,
                "last_opened_at_ms": 0,
            }
            sites.append(site)
        else:
            target["name"] = clean_name
            target["url"] = clean_url
            target["note"] = clean_note
            target["updated_at_ms"] = now
            site = target
        self.db.set_setting(RESOURCE_SITES_SETTING, sites)
        self.state_changed.emit()
        return dict(site)

    def touch_resource_site(self, site_id: str) -> None:
        sites = self.list_resource_sites()
        for item in sites:
            if item["id"] == str(site_id):
                item["last_opened_at_ms"] = int(time.time() * 1000)
                self.db.set_setting(RESOURCE_SITES_SETTING, sites)
                return

    def _resource_site_dir(self, site_id: str, *, ensure: bool = False) -> Path:
        clean = str(site_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", clean):
            raise ValueError("资源站 ID 不合法")
        base = (self.paths.home / "resource_sites").resolve()
        target = (base / clean).resolve()
        if base not in target.parents:
            raise ValueError("资源站目录不合法")
        if ensure:
            target.mkdir(parents=True, exist_ok=True)
        return target

    def resource_site_profile_dir(self, site_id: str) -> Path:
        target = self._resource_site_dir(site_id, ensure=True)
        (target / "profile").mkdir(parents=True, exist_ok=True)
        (target / "cache").mkdir(parents=True, exist_ok=True)
        return target

    def resource_site_cookie_info(self, site_id: str) -> dict[str, Any]:
        """只读统计资源站内置浏览器的 Cookie 数量（复制 Cookies 数据库到临时目录查询，不碰原文件）。"""
        try:
            base = self._resource_site_dir(site_id, ensure=False)
        except ValueError:
            return {"count": 0, "found": False}
        for db_path in (base / "profile" / "Cookies", base / "profile" / "Network" / "Cookies"):
            if not db_path.is_file():
                continue
            try:
                with tempfile.TemporaryDirectory(prefix="dslb_cookie_stats_") as tmpdir:
                    target = Path(tmpdir) / "Cookies"
                    shutil.copy2(db_path, target)
                    journal = Path(str(db_path) + "-journal")
                    if journal.is_file():
                        shutil.copy2(journal, Path(tmpdir) / "Cookies-journal")
                    conn = sqlite3.connect(str(target))
                    try:
                        row = conn.execute("SELECT COUNT(*) FROM cookies").fetchone()
                        count = int(row[0] if row else 0)
                    finally:
                        conn.close()
                return {"count": count, "found": True}
            except Exception:
                continue
        return {"count": 0, "found": False}

    def browser_profile(self, site_id: str) -> Any:
        """返回该资源站的独立持久 QtWebEngine Profile（懒加载 QtWebEngine）。"""
        sid = str(site_id or "")
        profile = self._browser_profiles.get(sid)
        if profile is not None:
            return profile
        from PySide6.QtWebEngineCore import QWebEngineProfile

        base = self.resource_site_profile_dir(sid)
        profile = QWebEngineProfile(f"dslb_{sid}_{uuid.uuid4().hex[:8]}", self)
        profile.setPersistentStoragePath(str(base / "profile"))
        profile.setCachePath(str(base / "cache"))
        profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies
        )
        self._browser_profiles[sid] = profile
        return profile

    def clear_resource_site_session(self, site_id: str) -> None:
        sid = str(site_id or "")
        profile = self._browser_profiles.pop(sid, None)
        if profile is not None:
            try:
                profile.cookieStore().deleteAllCookies()
            except Exception:
                pass
            try:
                profile.clearHttpCache()
            except Exception:
                pass
            try:
                profile.deleteLater()
            except Exception:
                pass
        try:
            target = self._resource_site_dir(sid, ensure=False)
        except ValueError:
            return
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)

    def delete_resource_site(self, site_id: str) -> None:
        sid = str(site_id or "")
        sites = self.list_resource_sites()
        kept = [item for item in sites if item["id"] != sid]
        if len(kept) == len(sites):
            return
        self.db.set_setting(RESOURCE_SITES_SETTING, kept)
        self.clear_resource_site_session(sid)
        self.state_changed.emit()

    def accept_browser_download(self, site: dict[str, Any], request: Any) -> DownloadTask:
        """接管资源站内置浏览器的下载请求：让 QtWebEngine 直接下载到任务目录。"""
        self._ensure_backend()
        site_id = str(site.get("id") or "")
        if not site_id:
            raise ValueError("资源站缺少 ID")
        current = next((item for item in self.list_resource_sites() if item["id"] == site_id), None)
        info = current or dict(site)
        raw_name = str(request.suggestedFileName() or "").strip()
        if not raw_name:
            raw_name = "download"
        raw_name = Path(raw_name).name or "download"
        file_name = safe_filename(raw_name, fallback="download")
        mime = str(request.mimeType() or "")
        url_obj = request.url()
        try:
            url_text = str(url_obj.toString())
        except Exception:
            url_text = str(url_obj or "")
        source_url = url_text or str(info.get("url") or "")
        if not source_url:
            raise ValueError("下载地址为空")
        media_type, target_kind = classify_browser_download(file_name, mime)
        now = int(time.time() * 1000)
        task_id = f"job_{uuid.uuid4().hex}"
        task_dir = self.paths.staging_dir / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        try:
            request.setDownloadDirectory(str(task_dir))
            request.setDownloadFileName(file_name)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"设置浏览器下载目录失败：{exc}") from exc
        title = Path(file_name).stem or file_name
        meta: dict[str, Any] = {
            "origin": "browser",
            "resource_site_id": site_id,
            "resource_site_name": str(info.get("name") or ""),
            "resource_site_url": str(info.get("url") or ""),
            "suggested_filename": raw_name,
            "mime_type": mime,
        }
        self.db.create_task(
            id=task_id,
            source_url=source_url,
            backend="browser",
            title=title,
            media_type=media_type,
            target_kind=target_kind,
            status=TaskStatus.QUEUED,
            meta=meta,
            now_ms=now,
        )
        task = self.db.transition_task(
            task_id,
            TaskStatus.DOWNLOADING,
            message="浏览器下载",
            now_ms=now,
            remote_id=task_id,
            staging_dir=str(task_dir),
            attempts=1,
            started_at_ms=now,
            progress=0.0,
            error="",
        )
        self.browser_backend.register(task_id, request, task_dir, file_name, mime_type=mime)
        try:
            request.accept()
        except Exception as exc:  # noqa: BLE001
            self.browser_backend.unregister(task_id)
            self.db.transition_task(
                task_id,
                TaskStatus.FAILED,
                message="浏览器下载启动失败",
                error=redact_text(str(exc))[:300],
                now_ms=int(time.time() * 1000),
            )
            raise ValueError(f"浏览器下载启动失败：{exc}") from exc
        self.state_changed.emit()
        return self.db.get_task(task_id) or task

    def _auto_export_browser_handoffs(self) -> int:
        if getattr(self, "_embed_mode", False):
            return 0
        try:
            tasks = self.db.list_tasks(status=TaskStatus.COMPLETED, limit=1000)
        except Exception:
            return 0
        exported = 0
        for task in tasks:
            if task.backend != "browser" or task.handoff_state != "none":
                continue
            if task.id in self._browser_handoff_attempted:
                continue
            self._browser_handoff_attempted.add(task.id)
            try:
                HandoffService(self.db, self.paths).export_task(task.id)
                exported += 1
            except Exception:
                continue
        return exported

    # ------------------------------------------------------------------ 交接

    def export_handoff(self, task_id: str) -> dict[str, Any]:
        """把已完成任务整理成 handoff 清单写入 outbox（任务进入待入库 import_ready）。"""
        result = HandoffService(self.db, self.paths).export_task(task_id)
        self.state_changed.emit()
        return result

    # ------------------------------------------------------------------ 下载后端

    def _native_backend(self) -> NativeDownloadBackend:
        if self.backend is None:
            self.backend = NativeDownloadBackend(
                download_dir=self.paths.staging_dir,
                http=self.http,
                proxy=self.proxy,
                cookies_file=str(self.db.get_setting("cookies_file", "") or ""),
                headers_provider=self._netdisk_download_headers,
            )
        return self.backend

    def _bilibili_backend(self) -> BilibiliNativeBackend:
        if self.bilibili_backend is None:
            self.bilibili_backend = BilibiliNativeBackend(
                download_dir=self.paths.staging_dir,
                http=self.http,
                proxy=self.proxy,
                cookies_file=self._repair_bilibili_cookie_file(),
            )
        return self.bilibili_backend

    def _repair_bilibili_cookie_file(self) -> str:
        """把旧版明文 Cookie 迁入 DPAPI；运行期只在用户私有临时目录生成会话 Cookie 文件。

        不再把 cookie 明文持久化到 Vault/.vault/downloader/cookies；每次启动从 DPAPI
        解密生成临时文件供 yt-dlp/bilibili 引擎读取，Runtime.shutdown 时删除。
        """
        cookies_dir = self.paths.home / "cookies"
        cookies: list[dict[str, Any]] = []
        try:
            store = CredentialStore(self.paths.secrets_path)
            raw = store.get("bilibili_cookies") if store.has("bilibili_cookies") else ""
            cookies = load_cookies_from_store(str(raw or ""))
        except Exception:
            cookies = []
        if not cookies:
            # 读取旧版/手工 Netscape Cookie 文件：转存 DPAPI 后删除库内残留明文。
            current = str(self.db.get_setting("bilibili_cookies_file", "") or "").strip()
            qr_value = str(self.db.get_setting("bilibili_qr_cookie_file", "") or "").strip()
            candidates: list[Path] = [Path(p) for p in (current, qr_value) if p]
            candidates.append(cookies_dir / "bilibili.net.web.cookies.txt")
            try:
                candidates.extend(sorted(cookies_dir.glob("bilibili*.cookies.txt")))
            except OSError:
                pass
            seen: set[str] = set()
            legacy_path: Path | None = None
            for candidate in candidates:
                try:
                    key = str(candidate.resolve())
                except OSError:
                    key = str(candidate)
                if key in seen:
                    continue
                seen.add(key)
                if candidate.is_file():
                    parsed = read_cookie_file(candidate)
                    if parsed:
                        cookies = parsed
                        legacy_path = candidate
                        break
            if cookies:
                try:
                    CredentialStore(self.paths.secrets_path).set(
                        "bilibili_cookies", dump_cookies_for_store(cookies)
                    )
                except Exception:
                    pass
                if legacy_path is not None:
                    try:
                        if legacy_path.resolve().parent == cookies_dir.resolve():
                            legacy_path.unlink(missing_ok=True)
                    except OSError:
                        pass
        resolved = ""
        if cookies:
            try:
                resolved = self._write_ephemeral_bilibili_cookies(cookies)
            except Exception:
                resolved = ""
        # 不再持久化明文路径；旧设置清空，避免下次启动再指向 cookies.txt。
        for key in ("bilibili_cookies_file", "bilibili_qr_cookie_file"):
            if str(self.db.get_setting(key, "") or "") != "":
                self.db.set_setting(key, "")
        backend = getattr(self, "bilibili_backend", None)
        if backend is not None:
            backend.cookies_file = resolved
        return resolved

    def _write_ephemeral_bilibili_cookies(self, cookies: list[dict[str, Any]]) -> str:
        """会话级 Cookie 文件写到当前用户私有临时目录（重启/退出即删），不落 Vault。"""
        if not cookies:
            return ""
        if not self._bilibili_cookie_dir:
            self._bilibili_cookie_dir = tempfile.mkdtemp(prefix="dslb_bili_cookie_")
        target = Path(self._bilibili_cookie_dir) / "bilibili.net.web.cookies.txt"
        write_cookie_file(target, cookies)
        return str(target)

    def _clear_ephemeral_bilibili_cookies(self) -> None:
        folder = getattr(self, "_bilibili_cookie_dir", "")
        self._bilibili_cookie_dir = ""
        if folder:
            shutil.rmtree(folder, ignore_errors=True)

    def has_bilibili_cookies(self) -> bool:
        """账号管理页状态用：DPAPI 里有 Cookie 或仍指向可读 Cookie 文件时为真。"""
        try:
            store = CredentialStore(self.paths.secrets_path)
            if store.has("bilibili_cookies"):
                if load_cookies_from_store(str(store.get("bilibili_cookies") or "")):
                    return True
        except Exception:
            pass
        current = str(self.db.get_setting("bilibili_cookies_file", "") or "")
        try:
            return bool(current) and Path(current).is_file()
        except OSError:
            return False

    def _active_backends(self) -> dict[str, Any]:
        if not self.backend_active or self.backend is None:
            return {}
        out: dict[str, Any] = {
            "native": self.backend,
            "aria2": self.backend,
            "ytdlp": self.backend,
            "browser": self.browser_backend,
        }
        if self.bilibili_backend is not None:
            out["bilibili"] = self.bilibili_backend
            out["bili23"] = self.bilibili_backend
        return out

    # ------------------------------------------------------------------ 搜索详情/封面/二维码登录

    def fetch_image_bytes(self, url: str, max_bytes: int = 3 * 1024 * 1024) -> bytes:
        target = str(url or "").strip()
        if not target.startswith(("http://", "https://")):
            raise ValueError("不支持的图片地址")
        if "hdslb.com" in target:
            headers = {"Referer": "https://www.bilibili.com/"}
        elif "bgm.tv" in target:
            headers = {"Referer": "https://bgm.tv/"}
        else:
            headers = {}
        response = self.http.get(target, headers=headers, timeout=20, max_bytes=max_bytes)
        return response.body

    def fetch_work_metadata(
        self,
        keyword: str,
        source: str = "",
        sample_hit: SearchHit | None = None,
    ) -> dict[str, Any]:
        """搜索页非 B站源的『作品名/封面/简介』：Bangumi.tv 优先，失败时按来源详情回退。"""
        term = str(keyword or "").strip()
        if not term:
            return {"works": [], "error": "关键词为空", "note": ""}
        cache_key = term.casefold()
        cached = self._work_meta_cache.get(cache_key)
        works: list[dict[str, Any]] = []
        error = ""
        if cached is not None:
            works = [dict(item) for item in cached]
        else:
            try:
                works = search_bangumi_anime(self.http, term)
            except Exception as exc:  # noqa: BLE001
                works = []
                error = f"Bangumi.tv 连接失败：{redact_text(str(exc))[:180]}"
            else:
                if works:
                    self._work_meta_cache[cache_key] = [dict(item) for item in works]
                else:
                    error = "Bangumi.tv 未找到匹配作品"
        fallback: dict[str, Any] | None = None
        fallback_error = ""
        if not works:
            # 1) 来源条目自带封面/简介（如 Mikan 番剧海报）
            if sample_hit is not None:
                extra = sample_hit.extra if isinstance(sample_hit.extra, dict) else {}
                meta = extra.get("suggested_meta") if isinstance(extra.get("suggested_meta"), dict) else {}
                cover = str(extra.get("cover_url") or "").strip()
                if cover.startswith("//"):
                    cover = "https:" + cover
                summary = str(extra.get("description") or meta.get("description") or "").strip()
                if cover or summary:
                    fallback = {
                        "id": "",
                        "title": term,
                        "original_title": "",
                        "cover_url": cover,
                        "summary": summary[:1200],
                        "episodes": None,
                        "air_date": "",
                        "score": None,
                        "source": source or "source",
                        "fallback": True,
                    }
            # 2) ACG.RIP 自身发布详情里的封面/文字
            if fallback is None and source == "acgrip" and sample_hit is not None:
                try:
                    detail = fetch_acgrip_detail(self.http, sample_hit)
                    if detail.get("cover_url") or detail.get("summary") or detail.get("title"):
                        detail["title"] = detail.get("title") or term
                        fallback = detail
                except Exception as exc:  # noqa: BLE001
                    fallback_error = f"ACG.RIP 详情也获取失败：{redact_text(str(exc))[:140]}"
        note = ""
        if fallback is not None:
            works = [fallback]
            note = "Bangumi.tv 暂不可用，已使用来源页自带的封面/简介" if error else "已使用来源页自带的封面/简介"
            error = ""
        elif error and fallback_error:
            error = f"{error}；{fallback_error}"
        return {"works": works, "error": error, "note": note}

    def enrich_search_hit(self, hit: SearchHit) -> dict[str, Any]:
        """按来源真实能力补全单条命中（目前只有 B站有公开详情接口）。"""
        extra = hit.extra if isinstance(hit.extra, dict) else {}
        info = extra.get("video_info") if isinstance(extra.get("video_info"), dict) else {}
        bili_type = str(extra.get("bili_type") or info.get("bili_type") or "")
        if hit.source != "bilibili" and extra.get("provider") != "bilibili":
            return {"kind": "none", "message": ""}
        if bili_type == "bangumi":
            season_id = info.get("season_id")
            ep_id = ""
            if season_id in (None, ""):
                m = re.search(r"/(?:bangumi/play/)?ss(\d+)", hit.url)
                if m:
                    season_id = m.group(1)
                else:
                    m_ep = re.search(r"/ep(\d+)", hit.url)
                    ep_id = m_ep.group(1) if m_ep else ""
            result = fetch_pgc_season(
                self.http, season_id=str(season_id or ""), ep_id=str(ep_id or "")
            )
            episodes = episodes_from_pgc(result)
            season = season_meta_from_pgc(result, episodes)
            return {
                "kind": "bilibili_bangumi",
                "season": season,
                "episodes": episodes,
                "detail_error": "",
            }
        bvid = str(info.get("bvid") or "").strip()
        if not bvid:
            m = re.search(r"/video/(BV[0-9A-Za-z]+)", hit.url)
            bvid = m.group(1) if m else ""
        if not bvid:
            return {"kind": "none", "message": "未找到视频 BV 号"}
        detail = fetch_video_detail(self.http, bvid)
        return {"kind": "bilibili_video", "detail": detail, "detail_error": ""}

    def inspect_search_hit(self, hit: SearchHit) -> dict[str, Any]:
        """按需查看非 B站 release 的种子文件列表；磁力/网页只返回说明，不预抓全量。"""
        extra = hit.extra if isinstance(hit.extra, dict) else {}
        url = str(hit.url or "").strip()
        if url.lower().startswith("magnet:"):
            return {
                "kind": "magnet",
                "files": [],
                "total_size": 0,
                "message": "磁力链接：文件列表需下载时从 BT 网络获取",
            }
        try:
            path = urlparse(url).path.lower()
        except Exception:
            path = ""
        if not path.endswith(".torrent"):
            meta = extra.get("suggested_meta") if isinstance(extra.get("suggested_meta"), dict) else {}
            desc = str(meta.get("description") or "").strip()
            return {
                "kind": "page",
                "files": [],
                "total_size": 0,
                "description": desc,
                "message": "该来源为网页/番剧条目，暂无种子文件列表" if not desc else "该来源未提供种子文件列表",
            }
        try:
            response = self.http.get(
                url,
                headers={"Referer": f"https://{urlparse(url).netloc}/"},
                timeout=25,
                max_bytes=20 * 1024 * 1024,
            )
        except Exception as exc:  # noqa: BLE001
            return {"kind": "error", "files": [], "total_size": 0, "message": f"读取种子失败：{exc}"}
        try:
            import libtorrent as lt  # 本地导入，避免无 libtorrent 时影响 Runtime 导入
        except Exception as exc:  # noqa: BLE001
            return {"kind": "error", "files": [], "total_size": 0, "message": f"缺少 libtorrent：{exc}"}
        try:
            info = lt.torrent_info(response.body)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                files_obj = info.files()
            files: list[dict[str, Any]] = []
            total = 0
            for index in range(info.num_files()):
                size = int(files_obj.file_size(index))
                files.append({"path": str(files_obj.file_path(index)), "size": size})
                total += size
            return {
                "kind": "torrent",
                "name": str(info.name()),
                "files": files,
                "total_size": total,
                "message": f"{len(files)} 个文件",
            }
        except Exception as exc:  # noqa: BLE001
            return {"kind": "error", "files": [], "total_size": 0, "message": f"解析种子失败：{exc}"}

    def bilibili_account(self) -> dict[str, Any] | None:
        raw = self.db.get_setting("bilibili_account", None)
        if isinstance(raw, dict) and raw.get("mid"):
            return dict(raw)
        return None

    def bilibili_login_start(self) -> dict[str, Any]:
        self.bilibili_login_cancel()
        login = BilibiliQrLogin(proxy=self.proxy, timeout=15)
        try:
            info = login.generate()
        except Exception:
            login.close()
            raise
        self._bilibili_login = login
        return {"url": str(info.get("url") or ""), "qrcode_key": str(info.get("qrcode_key") or "")}

    def bilibili_login_poll(self) -> dict[str, Any]:
        login = self._bilibili_login
        if login is None:
            raise BilibiliAuthError("尚未生成登录二维码")
        result = login.poll()
        if result.get("status") == "success":
            cookies = login.take_cookies()
            try:
                CredentialStore(self.paths.secrets_path).set(
                    "bilibili_cookies", dump_cookies_for_store(cookies)
                )
                cookie_path = self._write_ephemeral_bilibili_cookies(cookies)
            except Exception:
                self.bilibili_login_cancel()
                raise
            account = result.get("account") if isinstance(result.get("account"), dict) else {}
            self.db.set_setting("bilibili_account", account)
            self.db.set_setting("bilibili_cookies_file", "")
            self.db.set_setting("bilibili_qr_cookie_file", "")
            if self.bilibili_backend is not None:
                self.bilibili_backend.cookies_file = cookie_path
            self.bilibili_login_cancel()
            self.state_changed.emit()
            return {
                "status": "success",
                "message": str(result.get("message") or "登录成功"),
                "account": account,
            }
        if result.get("status") == "expired":
            self.bilibili_login_cancel()
        return result

    def bilibili_login_cancel(self) -> None:
        login = self._bilibili_login
        self._bilibili_login = None
        if login is not None:
            try:
                login.close()
            except Exception:
                pass

    def bilibili_logout(self) -> None:
        self.bilibili_login_cancel()
        cookies_dir = self.paths.home / "cookies"
        qr_path = str(self.db.get_setting("bilibili_qr_cookie_file", "") or "")
        current = str(self.db.get_setting("bilibili_cookies_file", "") or "")
        allowed_root = cookies_dir.resolve()
        for raw in {qr_path, current}:
            if not raw:
                continue
            try:
                target = Path(raw).resolve()
                target.relative_to(allowed_root)
                if target.is_file():
                    target.unlink()
            except (ValueError, OSError):
                pass
        try:
            for legacy in cookies_dir.glob("bilibili*.cookies.txt"):
                try:
                    legacy.unlink()
                except OSError:
                    pass
        except OSError:
            pass
        self._clear_ephemeral_bilibili_cookies()
        self.db.set_setting("bilibili_cookies_file", "")
        if self.bilibili_backend is not None:
            self.bilibili_backend.cookies_file = ""
        try:
            store = CredentialStore(self.paths.secrets_path)
            if store.has("bilibili_cookies"):
                store.delete("bilibili_cookies")
        except Exception:
            pass
        self.db.set_setting("bilibili_account", "")
        self.db.set_setting("bilibili_qr_cookie_file", "")
        self.state_changed.emit()

    def _ensure_backend(self) -> None:
        if self.backend_active and self.backend is not None:
            return
        native = self._native_backend()
        bilibili = self._bilibili_backend()
        try:
            if not self._session_prepared:
                TaskQueue(self.db, {}, staging_root=self.paths.staging_dir).prepare_session(
                    reset_downloading=True, retry_failed=False
                )
                self._session_prepared = True
        except Exception:
            try:
                native.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                bilibili.close()
            except Exception:  # noqa: BLE001
                pass
            self.backend = None
            self.bilibili_backend = None
            raise
        self.backend_active = True
        _avail, version, _msg = native_engine_status()
        self.backend_message = "内置引擎就绪" + (f" · {version}" if version else "")
        self.backend_port = None
        self.backend_mode = "builtin"
        self.service = self._make_service(self._active_backends())
        self.backend_changed.emit()

    def start_queue(self) -> None:
        """确保后端可用：pending 入队 → 派发。"""
        self._ensure_backend()
        TaskQueue(self.db, {}, staging_root=self.paths.staging_dir).prepare_session(
            reset_downloading=False, retry_failed=False
        )
        self.service.dispatch()
        self.state_changed.emit()

    def download_url(
        self,
        url: str,
        *,
        title: str = "",
        media_type: str = "anime",
        tags: list[str] | tuple[str, ...] = (),
        target_kind: str | None = None,
        backend: str | None = None,
        extra_meta: dict[str, Any] | None = None,
    ) -> DownloadTask:
        self._ensure_backend()
        raw = str(backend or "native").strip().lower()
        if raw in ("bilibili", "bili23"):
            backend_name = "bilibili"
        elif raw in ("native", "aria2", "ytdlp"):
            backend_name = "native"
        else:
            backend_name = "native"
        task = self.service.manual_add(
            url,
            title=title,
            media_type=media_type,
            tags=tags,
            target_kind=target_kind,
            backend=backend_name,
            extra_meta=extra_meta,
        )
        if task.status == TaskStatus.PENDING:
            task = self.service.queue.enqueue(task.id)
        self.service.dispatch()
        self.state_changed.emit()
        return self.db.get_task(task.id) or task

    def download_bilibili_hit(
        self,
        hit: SearchHit,
        *,
        title_override: str = "",
        episode_id: str | None = None,
        audio_only: bool = False,
        max_height: int | None = None,
        audio_quality: str = "",
    ) -> list[DownloadTask]:
        """B 站搜索结果 → 进程内 yt-dlp/PGC 解析选集并补全视频信息 → 建一条或多条 bilibili 任务。"""
        backend = self._bilibili_backend()
        specs = prepare_bilibili_tasks(
            hit.url,
            backend=backend,
            http=self.http,
            hit_extra=dict(hit.extra or {}),
            title_override=title_override,
            only_episode=episode_id,
            audio_only=bool(audio_only),
            max_height=max_height,
            audio_quality=str(audio_quality or ""),
        )
        self._ensure_backend()
        tasks: list[DownloadTask] = []
        for spec in specs:
            task = self.service.manual_add(
                spec["url"],
                title=spec["title"],
                media_type=spec["media_type"],
                tags=spec["tags"],
                target_kind=spec["target_kind"],
                backend="bilibili",
                extra_meta=spec["meta"],
            )
            if task.status == TaskStatus.PENDING:
                task = self.service.queue.enqueue(task.id)
            tasks.append(task)
        self.service.dispatch()
        self.state_changed.emit()
        return tasks

    def _tick(self) -> None:
        if not self.backend_active or self.backend is None:
            return
        try:
            self.service.dispatch()
            self.service.poll()
            self._auto_export_browser_handoffs()
            self._last_tick_error = ""
        except Exception as exc:
            self._last_tick_error = redact_text(str(exc))
        self.state_changed.emit()

    def stop_backend(self) -> None:
        if self.backend is not None:
            try:
                self.backend.close()
            except Exception:  # noqa: BLE001
                pass
        self.backend = None
        if self.bilibili_backend is not None:
            try:
                self.bilibili_backend.close()
            except Exception:  # noqa: BLE001
                pass
            self.bilibili_backend = None
        if getattr(self, "browser_backend", None) is not None:
            try:
                self.browser_backend.close()
            except Exception:  # noqa: BLE001
                pass
        self.backend_active = False
        self.backend_port = None
        self.backend_message = "未启动"
        self._session_prepared = False
        self.service = self._make_service({})
        self.backend_changed.emit()

    def shutdown(self) -> None:
        """幂等关闭：窗口 closeEvent 与 app.main 的 finally 都会调用。"""
        if getattr(self, "_shutdown_done", False):
            return
        self._shutdown_done = True
        self._timer.stop()
        self._network_timer.stop()
        self._subscription_timer.stop()
        self.bilibili_login_cancel()
        self._clear_ephemeral_bilibili_cookies()
        self.stop_backend()
        try:
            self.db.close()
        except Exception:
            pass

    def pause_background(self) -> None:
        """库导出/转移期间临时停掉派发/轮询/订阅/网络检查计时器。

        只停计时器，不打断已经在跑的下载线程；调用方应先确认 active_download_count()==0。
        这样导出/转移窗口期间不会再有新任务开始写暂存或完成入库。
        """
        if getattr(self, "_shutdown_done", False):
            return
        self._timer.stop()
        self._network_timer.stop()
        self._subscription_timer.stop()
        self._background_paused = True

    def resume_background(self) -> None:
        if getattr(self, "_shutdown_done", False) or not getattr(self, "_start_timers", False):
            return
        if not getattr(self, "_background_paused", False):
            return
        self._background_paused = False
        self._timer.start()
        if self.network_mode == "auto":
            self._network_timer.start()
        self._subscription_timer.start()

    def active_download_count(self) -> int:
        """正在进行中的下载任务数；迁移前用来确认暂存目录不会再被写入。"""
        try:
            from ..core.models import TaskStatus

            return int(self.db.count_tasks(status=TaskStatus.DOWNLOADING) or 0)
        except Exception:
            return 0

    def refresh_backend(self, *, apply_network: bool = True) -> None:
        """设置保存后重建 HTTP/来源/服务（不自动启动引擎）。"""
        if apply_network and not self._http_injected:
            self.proxy = str(self.db.get_setting("proxy", "") or "").strip()
            self.http = HttpClient(proxy=self.proxy, timeout=45)
            if not self._sources_injected:
                self.sources = build_default_sources(self.http)
        self.service = self._make_service(self._active_backends())
        self.state_changed.emit()
        self.backend_changed.emit()

    # ------------------------------------------------------------------ 任务控制

    def _run_queue(self, fn: Callable[..., Any], task_id: str, *args: Any, **kwargs: Any):
        if not self.backend_active:
            self._ensure_backend()
        result = fn(task_id, *args, **kwargs)
        if self.backend_active:
            self.service.dispatch()
        self.state_changed.emit()
        return result

    def pause_task(self, task_id: str) -> DownloadTask:
        task = self.db.get_task(task_id)
        if task is None:
            raise ValueError("任务不存在")
        if task.status in (TaskStatus.PENDING, TaskStatus.QUEUED):
            result = self.service.queue.pause(task_id)
            self.state_changed.emit()
            return result
        return self._run_queue(self.service.queue.pause, task_id)

    def resume_task(self, task_id: str) -> DownloadTask:
        return self._run_queue(self.service.queue.resume, task_id)

    def cancel_task(self, task_id: str) -> DownloadTask:
        return self._run_queue(self.service.queue.cancel, task_id)

    def retry_task(self, task_id: str) -> DownloadTask:
        self._ensure_backend()
        result = self.service.queue.retry(task_id)
        self.service.dispatch()
        self.state_changed.emit()
        return result

    def delete_task(self, task_id: str, *, delete_files: bool = False) -> None:
        task = self.db.get_task(task_id)
        if task is None:
            return
        guard = self._task_delete_guard
        if guard is not None:
            # 自动入库是后台 QThread；删除记录/暂存/库文件必须等该任务导入结束，避免互相删写。
            guard(str(task_id))
        try:
            self.service.queue.delete(task_id, delete_files=delete_files)
        finally:
            self.state_changed.emit()

    def set_task_delete_guard(self, guard: Callable[[str], None] | None) -> None:
        self._task_delete_guard = guard

    # ------------------------------------------------------------------ 系统自检

    def backend_inventory(self) -> list[dict[str, Any]]:
        """内置引擎自检数据（只读查依赖版本，不启动外部程序）。"""
        rows: list[dict[str, Any]] = []
        native_available, native_version, native_message = native_engine_status()
        rows.append(
            {
                "name": "内置下载引擎",
                "integrated": True,
                "available": bool(native_available),
                "version": native_version,
                "detail": native_message or "进程内 HTTP / BT / yt-dlp / PyAV（无需 aria2c 或外部程序）",
                "mode": "内嵌引擎",
            }
        )
        bili_available, bili_version, bili_message = bilibili_engine_status()
        rows.append(
            {
                "name": "B站原生引擎",
                "integrated": True,
                "available": bool(bili_available),
                "version": bili_version,
                "detail": bili_message or "进程内 yt-dlp + PyAV（无需 Bili23 或外部 ffmpeg）",
                "mode": "内嵌引擎",
            }
        )
        return rows


__all__ = [
    "DEFAULT_UI_SETTINGS",
    "Runtime",
    "SIDECAR_SUFFIXES",
    "classify_files",
]
