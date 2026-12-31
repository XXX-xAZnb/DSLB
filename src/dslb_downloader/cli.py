"""DSLB-Downloader 命令行入口（搜索 / 订阅预览 / 订阅管理）。

用法（不装包也可，在项目根）：
    python -m dslb_downloader.cli --help
搜索：
    python -m dslb_downloader.cli search "葬送的芙莉莲" --proxy http://127.0.0.1:7890
预览一个新订阅（不保存、不建任务）：
    python -m dslb_downloader.cli preview --source nyaa --url "葬送的芙莉莲" --rules-json '{"include_keywords":["喵萌奶茶屋"],"max_items_per_check":3}' --proxy http://127.0.0.1:7890
保存订阅 / 列表 / 立即检查（使用真实应用目录或 DSLB_DOWNLOADER_HOME）：
    python -m dslb_downloader.cli subscribe add --source nyaa --url "葬送的芙莉莲" --name "芙莉莲-Nyaa"
    python -m dslb_downloader.cli subscribe list
    python -m dslb_downloader.cli subscribe check <订阅id> [--preview]
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import json
import os
import re
import sys
import time
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .adapters.backends.bilibili import BilibiliNativeBackend, prepare_bilibili_tasks
from .adapters.backends.native import NativeDownloadBackend
from .adapters.sources import build_default_sources
from .core.db import Database
from .core.handoff import HandoffError
from .core.handoff_store import HandoffService
from .core.http import HttpClient
from .core.network import detect_network_settings, normalize_proxy
from .core.models import TaskStatus
from .core.paths import AppPaths
from .core.queue import TaskQueue
from .core.rules import RuleError
from .core.search import SEARCH_SOURCES, search_anime, select_release
from .core.service import DownloaderService

ENV_PROXY = "DSLB_DOWNLOADER_PROXY"


def _to_dict(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, (list, tuple)):
        return [_to_dict(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _to_dict(v) for k, v in value.items()}
    return value


def _print_json(value: Any) -> None:
    print(json.dumps(_to_dict(value), ensure_ascii=False, indent=2, default=str))


def _resolve_proxy(args: argparse.Namespace) -> str:
    proxy = getattr(args, "proxy", None)
    if proxy is not None:
        return normalize_proxy(proxy)
    if ENV_PROXY in os.environ:
        return normalize_proxy(os.environ.get(ENV_PROXY, ""))
    return str(detect_network_settings().get("proxy") or "")


def _make_http(args: argparse.Namespace) -> HttpClient:
    return HttpClient(proxy=_resolve_proxy(args), timeout=45)


def _format_size(size: int | None) -> str:
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{int(value)}{unit}" if unit == "B" else f"{value:.1f}{unit}"
        value /= 1024
    return "?"


def _format_time(ms: int | None) -> str:
    if ms is None:
        return ""
    try:
        return _dt.datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _parse_tags(text: str | None) -> list[str]:
    if not text:
        return []
    return [part.strip() for part in str(text).split(",") if part.strip()]


def _load_rules(args: argparse.Namespace) -> dict[str, Any] | None:
    json_text = getattr(args, "rules_json", None)
    file_path = getattr(args, "rules_file", None)
    if json_text and file_path:
        raise ValueError("--rules-json 与 --rules-file 只能二选一")
    text = None
    if file_path:
        text = open(file_path, encoding="utf-8-sig").read()
    elif json_text:
        text = json_text
    if text is None:
        return None
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("规则必须是 JSON 对象")
    return data


def _print_report(report: Any, *, show_items: bool) -> None:
    print(
        f"摘要：status={report.status} fetched={report.fetched} accepted={report.accepted} "
        f"skipped(duplicate={report.skipped_duplicate}, rule={report.skipped_rule}, "
        f"cross={report.skipped_cross_duplicate}, limit={report.skipped_limit}, "
        f"baseline={report.skipped_baseline})"
    )
    if report.reasons:
        print("跳过原因：" + json.dumps(report.reasons, ensure_ascii=False))
    if report.error:
        print("错误：" + report.error)
    if show_items and report.preview_items:
        print(f"本次预览会创建 {len(report.preview_items)} 个任务：")
        for index, item in enumerate(report.preview_items, 1):
            extra = []
            if item.get("size_bytes") is not None:
                extra.append(_format_size(item["size_bytes"]))
            if item.get("quality"):
                extra.append(str(item["quality"]))
            if item.get("episode") is not None:
                extra.append(f"第{float(item['episode']):g}话")
            if item.get("author"):
                extra.append(str(item["author"]))
            print(f"  {index}. {item.get('title', '')}" + (f"  [{' | '.join(extra)}]" if extra else ""))
            print(f"     {item.get('source_url', '')}")


# --------------------------------------------------------------------------- 命令实现


def cmd_search(args: argparse.Namespace) -> int:
    sources = [part.strip() for part in args.sources.split(",") if part.strip()] if args.sources else None
    unknown = [s for s in (sources or []) if s not in SEARCH_SOURCES]
    if unknown:
        print("未知来源: " + ", ".join(unknown) + f"（可选: {', '.join(SEARCH_SOURCES)}）", file=sys.stderr)
        return 2
    try:
        report = search_anime(
            args.keyword,
            build_default_sources(_make_http(args)),
            sources=sources,
            limit_per_source=args.limit,
        )
    except ValueError as exc:
        print(f"搜索参数错误: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _print_json(report)
        return 0 if report.hits else 1
    selected = sources or list(SEARCH_SOURCES)
    print(f"搜索「{report.keyword}」：共 {len(report.hits)} 条")
    for source in selected:
        hits = [hit for hit in report.hits if hit.source == source]
        error = report.errors.get(source)
        print(f"[{source}] {len(hits)} 条" + (f"（失败：{error}）" if error else ""))
        for index, hit in enumerate(hits, 1):
            kind_label = "番剧" if hit.kind == "bangumi" else "发布"
            line_bits = [f"{index}.", kind_label, hit.title[:90]]
            if hit.kind == "release":
                if hit.size_bytes is not None:
                    line_bits.append(_format_size(hit.size_bytes))
                if hit.episode is not None:
                    line_bits.append(f"第{hit.episode:g}话")
                if hit.season is not None:
                    line_bits.append(f"S{hit.season}")
                if hit.author:
                    line_bits.append(hit.author)
                if hit.seeders is not None:
                    line_bits.append(f"做种{hit.seeders}")
                if hit.quality:
                    line_bits.append(hit.quality)
            print("  " + " | ".join(line_bits))
            if hit.kind == "bangumi":
                print(f"     订阅 RSS: {hit.subscription_url}")
            else:
                print(f"     下载: {hit.url[:140]}")
                if hit.subscription_url:
                    print(
                        f"     关键词订阅: {hit.subscription_url}"
                        + (
                            "  建议规则: " + json.dumps(hit.suggested_rules, ensure_ascii=False)
                            if hit.suggested_rules
                            else ""
                        )
                    )
    return 0 if report.hits else 1


def _service_for_preview(args: argparse.Namespace) -> tuple[Database | None, DownloaderService | None, str]:
    http = _make_http(args)
    sources = build_default_sources(http)
    if args.id:
        paths = AppPaths.default()
        if not paths.db_path.exists():
            return None, None, f"订阅库不存在: {paths.db_path}"
        db = Database(paths.db_path)
        return db, DownloaderService(db, paths, sources=sources, backends={}), ""
    db = Database(":memory:")
    return db, DownloaderService(db, AppPaths.default(), sources=sources, backends={}), ""


def cmd_preview(args: argparse.Namespace) -> int:
    if not args.id and (not args.source or not args.url):
        print("需要 --id（已有订阅）或同时提供 --source 与 --url（新订阅预览）", file=sys.stderr)
        return 2
    if args.id and (args.source or args.url):
        print("--id 与 --source/--url 不能混用", file=sys.stderr)
        return 2
    try:
        rules = _load_rules(args)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"规则读取失败: {exc}", file=sys.stderr)
        return 2
    db, service, error = _service_for_preview(args)
    if error or db is None or service is None:
        print(error, file=sys.stderr)
        return 1
    try:
        if args.id:
            if db.get_subscription(args.id) is None:
                print(f"订阅不存在: {args.id}", file=sys.stderr)
                return 1
            report = service.check_subscription(args.id, preview=True)
        else:
            try:
                report = service.preview_new_subscription(
                    source_type=args.source,
                    source_url=args.url,
                    name=args.name or "预览",
                    media_type=args.media_type,
                    rules=rules,
                    tags=_parse_tags(args.tags),
                    interval_min=args.interval,
                )
            except (ValueError, RuleError) as exc:
                print(f"订阅参数错误: {exc}", file=sys.stderr)
                return 2
        if args.json:
            _print_json(report)
        else:
            print(f"预览「{args.id or args.url}」（dry-run，不保存、不建任务）")
            _print_report(report, show_items=True)
        return 0 if report.status == "ok" else 1
    finally:
        db.close()


def cmd_subscribe_add(args: argparse.Namespace) -> int:
    try:
        rules = _load_rules(args)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"规则读取失败: {exc}", file=sys.stderr)
        return 2
    paths = AppPaths.default().ensure()
    db = Database(paths.db_path)
    try:
        service = DownloaderService(db, paths, sources={}, backends={})
        try:
            extra = {"backend": args.backend} if getattr(args, "backend", None) else None
            sub = service.create_subscription(
                name=args.name,
                media_type=args.media_type,
                source_type=args.source,
                source_url=args.url,
                enabled=not args.disabled,
                target_kind=args.target_kind,
                interval_min=args.interval,
                rules=rules,
                tags=_parse_tags(args.tags),
                title_template=args.template or "",
                extra=extra,
            )
        except (ValueError, RuleError) as exc:
            print(f"订阅参数错误: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _print_json(sub)
        else:
            print(f"已保存订阅: {sub.id}")
            print(f"  {sub.name} | {sub.source_type} | {sub.source_url} | 间隔 {sub.interval_min} 分钟 | enabled={sub.enabled}")
        return 0
    finally:
        db.close()


def cmd_subscribe_list(args: argparse.Namespace) -> int:
    paths = AppPaths.default()
    if not paths.db_path.exists():
        if args.json:
            _print_json([])
        else:
            print("（暂无订阅）")
        return 0
    db = Database(paths.db_path)
    try:
        subs = db.list_subscriptions()
        if args.json:
            _print_json(subs)
            return 0
        if not subs:
            print("（暂无订阅）")
            return 0
        for sub in subs:
            print(
                f"{sub.id} | {sub.name} | {sub.source_type} | {sub.source_url} | "
                f"间隔{sub.interval_min}分 | {'启用' if sub.enabled else '停用'} | "
                f"上次={sub.last_status or '-'} {_format_time(sub.last_checked_at_ms)}"
            )
        return 0
    finally:
        db.close()


def cmd_subscribe_check(args: argparse.Namespace) -> int:
    paths = AppPaths.default()
    if not paths.db_path.exists():
        print(f"订阅库不存在: {paths.db_path}", file=sys.stderr)
        return 1
    db = Database(paths.db_path)
    try:
        if db.get_subscription(args.subscription_id) is None:
            print(f"订阅不存在: {args.subscription_id}", file=sys.stderr)
            return 1
        service = DownloaderService(
            db, paths, sources=build_default_sources(_make_http(args)), backends={}
        )
        report = service.check_subscription(args.subscription_id, preview=args.preview)
        if args.json:
            _print_json(report)
        else:
            print(
                f"{'预览（未保存）' if args.preview else '已检查'} 订阅 {args.subscription_id}"
            )
            _print_report(report, show_items=args.preview)
        return 0 if report.status == "ok" else 1
    finally:
        db.close()


# --------------------------------------------------------------------------- 下载

_TERMINAL_TASK_STATUSES = {
    TaskStatus.COMPLETED,
    TaskStatus.IMPORT_READY,
    TaskStatus.IMPORTED,
    TaskStatus.FAILED,
    TaskStatus.CANCELLED,
}


def _task_files(staging_dir: str) -> list[dict[str, Any]]:
    if not staging_dir:
        return []
    root = Path(staging_dir)
    if not root.exists():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            rows.append({"name": path.name, "path": str(path), "size_bytes": size})
    return rows


DOWNLOADS_BACKENDS: tuple[str, ...] = ("native", "bilibili")
LEGACY_BACKENDS: tuple[str, ...] = ("aria2", "ytdlp", "bili23")  # 旧任务兼容别名，实际走内置/B站原生引擎


def _canonical_backend(name: str) -> str:
    text = str(name or "").strip().lower()
    if text in ("native", "aria2", "ytdlp"):
        return "native"
    if text in ("bilibili", "bili23"):
        return "bilibili"
    raise RuntimeError(f"不支持的后端: {name}")


def _is_bilibili_url(url: str) -> bool:
    return bool(re.search(r"https?://(?:www\.|m\.)?bilibili\.com/(?:video|bangumi|list)", str(url or ""), re.I))


@contextlib.contextmanager
def _single_backend(
    name: str, args: argparse.Namespace, paths: AppPaths, http: HttpClient, db: Database
):
    """按名字提供单个下载后端的上下文；全部进程内，退出时回收线程/会话。旧名字自动映射。"""
    canonical = _canonical_backend(name)
    if canonical == "native":
        cookies_file = str(
            getattr(args, "cookies", None)
            or db.get_setting("cookies_file", "")
            or ""
        )
        backend = NativeDownloadBackend(
            download_dir=paths.staging_dir,
            http=http,
            proxy=_resolve_proxy(args),
            cookies_file=cookies_file,
        )
        try:
            yield backend
        finally:
            backend.close()
        return
    if canonical == "bilibili":
        cookies_file = str(
            getattr(args, "bilibili_cookies", None)
            or db.get_setting("bilibili_cookies_file", "")
            or ""
        )
        backend = BilibiliNativeBackend(
            download_dir=paths.staging_dir,
            http=http,
            proxy=_resolve_proxy(args),
            cookies_file=cookies_file,
        )
        try:
            yield backend
        finally:
            backend.close()
        return


def _wait_tasks(
    service: DownloaderService,
    task_ids: Iterable[str],
    *,
    timeout: int,
    json_mode: bool,
    interval: float = 10.0,
    poll_interval: float = 1.0,
) -> tuple[list[Any], bool]:
    """驱动队列直到这些任务全部到终态或超时；超时会把未完成任务取消（便于之后重试）。"""
    deadline = time.monotonic() + max(1, int(timeout))
    tracked = list(dict.fromkeys(str(tid) for tid in task_ids))
    last_print: dict[str, float] = {}
    last_status: dict[str, str] = {}
    timed_out = False
    while True:
        try:
            service.dispatch()
            service.poll()
        except Exception as exc:  # 记录后继续，直到超时或后端恢复
            if not json_mode:
                print(f"  队列错误: {exc}")
        tasks = [task for task in (service.db.get_task(tid) for tid in tracked) if task is not None]
        if not json_mode:
            now = time.monotonic()
            for task in tasks:
                if last_status.get(task.id) != task.status or now - last_print.get(task.id, 0.0) >= interval:
                    speed = f" {_format_size(task.speed_bps)}/s" if task.speed_bps else ""
                    print(f"  [{task.status}] {task.title[:60]} {task.progress * 100:.1f}%{speed}")
                    last_status[task.id] = task.status
                    last_print[task.id] = now
        if len(tasks) == len(tracked) and all(t.status in _TERMINAL_TASK_STATUSES for t in tasks):
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        time.sleep(min(poll_interval, remaining))
    if timed_out:
        for tid in tracked:
            task = service.db.get_task(tid)
            if task is not None and task.status in (
                TaskStatus.PENDING,
                TaskStatus.QUEUED,
                TaskStatus.DOWNLOADING,
                TaskStatus.PAUSED,
            ):
                try:
                    service.queue.cancel(tid)
                except Exception:
                    pass
    return [service.db.get_task(tid) for tid in tracked], timed_out


def cmd_download(args: argparse.Namespace) -> int:
    """下载一条番剧资源：直接给 URL，或用 --source/--keyword 搜索后按 --match/--pick 选中。"""
    if args.url and (args.source or args.keyword):
        print("URL 与 --source/--keyword 不能同时使用", file=sys.stderr)
        return 2
    if not args.url and not (args.source and args.keyword):
        print(
            "需要给出下载 URL，或同时给出 --source 与 --keyword（再用 --match/--pick 选结果）",
            file=sys.stderr,
        )
        return 2
    if args.source and args.source not in SEARCH_SOURCES:
        print(f"未知来源: {args.source}（可选: {', '.join(SEARCH_SOURCES)}）", file=sys.stderr)
        return 2
    if args.url and (args.match or args.pick != 1):
        print("--match/--pick 只能和 --source/--keyword 一起用", file=sys.stderr)
        return 2
    http = _make_http(args)
    url = str(args.url or "").strip()
    title = str(args.title or "").strip()
    title_override = title
    hit = None
    if not url:
        try:
            report = search_anime(
                args.keyword,
                build_default_sources(http),
                sources=[args.source],
                limit_per_source=50,
            )
        except ValueError as exc:
            print(f"搜索参数错误: {exc}", file=sys.stderr)
            return 2
        if report.errors.get(args.source):
            print(f"搜索失败: {report.errors[args.source]}", file=sys.stderr)
            return 1
        try:
            hit = select_release(report.hits, match=args.match, pick=args.pick)
        except (IndexError, ValueError) as exc:
            print(f"未选中下载项: {exc}", file=sys.stderr)
            return 2
        url = hit.url
        if not title:
            title = hit.title
        if not args.json:
            print(f"选中: [{hit.source}] {hit.title}")
            if hit.size_bytes is not None:
                print(f"  大小: {_format_size(hit.size_bytes)}")
            print(f"  下载地址: {url}")
    paths = AppPaths.default().ensure()
    db = Database(paths.db_path)
    try:
        requested_backend = getattr(args, "backend", None)
        if requested_backend:
            backend_name = str(requested_backend)
        elif (hit is not None and getattr(hit, "source", "") == "bilibili") or _is_bilibili_url(url):
            backend_name = "bilibili"
        else:
            backend_name = "native"
        if backend_name not in DOWNLOADS_BACKENDS:
            print(f"未知下载后端: {backend_name}（可选: {', '.join(DOWNLOADS_BACKENDS)}）", file=sys.stderr)
            return 2
        try:
            with _single_backend(backend_name, args, paths, http, db) as backend:
                service = DownloaderService(
                    db, paths, sources={}, backends={backend_name: backend}, max_concurrent=1
                )
                try:
                    if backend_name == "bilibili":
                        hit_extra = dict(hit.extra) if hit is not None and hit.source == "bilibili" else None
                        specs = prepare_bilibili_tasks(
                            url,
                            backend=backend,
                            http=http,
                            hit_extra=hit_extra,
                            title_override=title_override,
                        )
                        if len(specs) != 1:
                            print(
                                f"该链接解析到 {len(specs)} 个视频/剧集；CLI download 仅支持单条，多P/整季请在界面搜索下载或用分集链接",
                                file=sys.stderr,
                            )
                            return 2
                        spec = specs[0]
                        task = service.manual_add(
                            spec["url"],
                            title=spec["title"],
                            media_type=spec["media_type"],
                            tags=spec["tags"],
                            target_kind=spec["target_kind"],
                            backend="bilibili",
                            extra_meta=spec["meta"],
                        )
                    else:
                        task = service.manual_add(
                            url,
                            title=title,
                            media_type=args.media_type,
                            tags=_parse_tags(args.tags),
                            target_kind=args.target_kind,
                            backend=backend_name,
                        )
                except (ValueError, RuleError) as exc:
                    print(f"下载参数错误: {exc}", file=sys.stderr)
                    return 2
                if task.status == TaskStatus.PENDING:
                    task = service.queue.enqueue(task.id)
                if not args.json:
                    print(f"开始下载: {task.title} (task {task.id})")
                tasks, timed_out = _wait_tasks(
                    service,
                    [task.id],
                    timeout=args.timeout,
                    json_mode=args.json,
                    interval=args.interval,
                )
                finals = [t for t in tasks if t is not None]
                final = finals[0] if finals else service.db.get_task(task.id)
                if final is None:
                    print("任务记录丢失", file=sys.stderr)
                    return 1
                files = _task_files(final.staging_dir)
                if args.json:
                    _print_json({"task": final, "files": files, "timed_out": timed_out})
                else:
                    print(f"结果: {final.status} | {final.title}")
                    if timed_out:
                        print(f"  超时（{args.timeout}s）；未完成任务已取消，可用 dslb-dl run --retry-failed 重试")
                    if final.error:
                        print(f"  错误: {final.error}")
                    if final.status == TaskStatus.COMPLETED:
                        total = sum(f["size_bytes"] for f in files)
                        print(f"  暂存目录: {final.staging_dir}")
                        print(f"  文件 {len(files)} 个 / {_format_size(total)}")
                        for row in files:
                            print(f"    {_format_size(row['size_bytes']):>9}  {row['name']}")
                return 0 if final.status == TaskStatus.COMPLETED and not timed_out else 1
        except RuntimeError as exc:
            label = {"native": "内置引擎", "bilibili": "B站"}.get(
                backend_name, backend_name
            )
            print(f"{label} 错误: {exc}", file=sys.stderr)
            return 1
    finally:
        db.close()


def cmd_run(args: argparse.Namespace) -> int:
    """处理当前数据库里的待下载任务：pending 入队 → 派发/轮询 → 到终态/超时。"""
    paths = AppPaths.default()
    if not paths.db_path.exists():
        print(f"订阅/任务库不存在: {paths.db_path}", file=sys.stderr)
        return 1
    http = _make_http(args)
    db = Database(paths.db_path)
    try:
        try:
            prepared = TaskQueue(db, {}, staging_root=paths.staging_dir).prepare_session(
                reset_downloading=True, retry_failed=args.retry_failed
            )
        except Exception as exc:
            print(f"准备下载会话失败: {exc}", file=sys.stderr)
            return 1
        active_tasks = db.list_tasks(
            status=[TaskStatus.QUEUED, TaskStatus.DOWNLOADING], limit=100000
        )
        active_ids = [task.id for task in active_tasks]
        if not active_ids:
            if args.json:
                _print_json({"tasks": [], "prepared": prepared, "timed_out": False})
            else:
                print(
                    "没有待下载任务"
                    f"（新入队 {prepared['enqueued_pending']}，重试 {prepared['retried']}，"
                    f"旧会话置失败 {prepared['failed_stale']}）"
                )
            return 0
        try:
            known_aliases = set(DOWNLOADS_BACKENDS) | set(LEGACY_BACKENDS)
            needed = sorted({task.backend for task in active_tasks if task.backend in known_aliases})
            canonical_needed = sorted({_canonical_backend(name) for name in needed})
            with contextlib.ExitStack() as stack:
                canonical_backends = {
                    name: stack.enter_context(_single_backend(name, args, paths, http, db))
                    for name in canonical_needed
                }
                backends = {
                    alias: canonical_backends[_canonical_backend(alias)] for alias in needed
                }
                service = DownloaderService(
                    db,
                    paths,
                    sources={},
                    backends=backends,
                    max_concurrent=max(1, int(args.max_concurrent)),
                )
                if not args.json:
                    print(
                        f"开始处理 {len(active_ids)} 个任务（并发 {service.queue.max_concurrent}）"
                        f"；新入队 {prepared['enqueued_pending']}，重试 {prepared['retried']}，"
                        f"旧会话置失败 {prepared['failed_stale']}"
                    )
                tasks, timed_out = _wait_tasks(
                    service,
                    active_ids,
                    timeout=args.timeout,
                    json_mode=args.json,
                    interval=args.interval,
                )
                rows = []
                for task in tasks:
                    if task is None:
                        continue
                    rows.append({"task": task, "files": _task_files(task.staging_dir)})
                if args.json:
                    _print_json({"tasks": rows, "prepared": prepared, "timed_out": timed_out})
                else:
                    for row in rows:
                        task = row["task"]
                        print(f"[{task.status}] {task.title}")
                        if task.error:
                            print(f"   错误: {task.error}")
                        for file_row in row["files"]:
                            print(
                                f"   {_format_size(file_row['size_bytes']):>9}  {file_row['name']}"
                            )
                    if timed_out:
                        print(
                            f"超时（{args.timeout}s）：未完成任务已取消；"
                            "可再次运行 dslb-dl run --retry-failed"
                        )
                ok = (
                    bool(rows)
                    and not timed_out
                    and all(row["task"].status == TaskStatus.COMPLETED for row in rows)
                )
                return 0 if ok else 1
        except RuntimeError as exc:
            print(f"后端错误: {exc}", file=sys.stderr)
            return 1
    finally:
        db.close()


# --------------------------------------------------------------------------- 参数解析


def cmd_export_handoff(args: argparse.Namespace) -> int:
    """把一个已完成任务（或全部可导出任务）整理成 handoff 清单写入 outbox。"""
    if args.all and args.job_id:
        print("--job-id 与 --all 只能二选一", file=sys.stderr)
        return 2
    if not args.all and not args.job_id:
        print("需要 --job-id <任务id> 或 --all", file=sys.stderr)
        return 2
    paths = AppPaths.default().ensure()
    db = Database(paths.db_path)
    try:
        service = HandoffService(db, paths)
        if args.all:
            result = service.export_all()
            if args.json:
                _print_json(result)
            else:
                for row in result["exported"]:
                    print(
                        f"已导出: {row['job_id']} | {row['title']} | {row['file_count']} 个文件"
                        f" -> {row['manifest_path']}"
                    )
                for row in result["skipped"]:
                    print(
                        f"跳过: {row['task_id']} [{row['status']}/{row['handoff_state'] or 'none'}]"
                        f" {row['title']}"
                    )
                for row in result["errors"]:
                    print(f"失败: {row['task_id']} {row['title']}: {row['error']}", file=sys.stderr)
            return 0 if not result["errors"] else 1
        try:
            row = service.export_task(args.job_id)
        except (KeyError, ValueError, HandoffError) as exc:
            print(f"导出失败: {exc}", file=sys.stderr)
            return 1
        if args.json:
            _print_json(row)
        else:
            print(f"已导出交接清单: {row['job_id']} | {row['title']}")
            print(f"  清单: {row['manifest_path']}")
            print(f"  文件 {row['file_count']} 个（{row['task_status']} / {row['handoff_state']}）")
            for rel in row["files"]:
                print(f"    {rel}")
        return 0
    finally:
        db.close()


def cmd_import_result(args: argparse.Namespace) -> int:
    """回写 DSLB 侧导入结果：默认成功（任务→imported）；--failed 只记消息并保持待入库。"""
    paths = AppPaths.default().ensure()
    db = Database(paths.db_path)
    try:
        service = HandoffService(db, paths)
        try:
            row = service.record_import_result(
                args.job_id, ok=not args.failed, message=args.message
            )
        except (KeyError, ValueError, HandoffError) as exc:
            print(f"回写失败: {exc}", file=sys.stderr)
            return 1
        if args.json:
            _print_json(row)
        else:
            if row["ok"]:
                print(
                    f"已回写导入结果: {row['job_id']} -> {row['task_status']}"
                    f"（{row['handoff_state']}）"
                )
            else:
                print(
                    f"已回写导入失败: {row['job_id']}（任务保持 {row['task_status']}）: "
                    f"{row['message']}"
                )
            if row.get("imported_at_ms"):
                print(f"  导入时间: {_format_time(row['imported_at_ms'])}")
        return 0
    finally:
        db.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dslb-dl",
        description="DSLB-Downloader CLI：番剧搜索、订阅预览、下载（download/run）与订阅管理。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    search = subparsers.add_parser("search", help="在已接入的番剧来源中搜索关键词（不写库）")
    search.add_argument("keyword")
    search.add_argument("--sources", default="", help=f"逗号分隔的来源，默认全部：{','.join(SEARCH_SOURCES)}")
    search.add_argument("--limit", type=int, default=30, help="每个来源最多返回条数（默认 30）")
    search.add_argument("--proxy", default=None, help=f"HTTP 代理；不传读 {ENV_PROXY}，否则直连")
    search.add_argument("--json", action="store_true")
    search.set_defaults(func=cmd_search)

    preview = subparsers.add_parser("preview", help="订阅预览（dry-run）：显示会命中的候选，不写库、不建任务")
    preview.add_argument("--id", default="", help="已有订阅 id（预览该订阅现在检查会怎样）")
    preview.add_argument("--source", default="", help="来源类型：mikan/nyaa/dmhy/acgrip/bangumimoe")
    preview.add_argument("--url", default="", help="来源地址/关键词（与 --source 同用）")
    preview.add_argument("--name", default="预览")
    preview.add_argument("--media-type", default="anime")
    preview.add_argument("--rules-json", default="", help="规则 JSON 字符串")
    preview.add_argument("--rules-file", default="", help="规则 JSON 文件（UTF-8）")
    preview.add_argument("--tags", default="")
    preview.add_argument("--interval", type=int, default=60)
    preview.add_argument("--proxy", default=None)
    preview.add_argument("--json", action="store_true")
    preview.set_defaults(func=cmd_preview)

    download = subparsers.add_parser(
        "download", help="下载一条资源（URL 或搜索后挑选）；全部使用内置引擎，无需 aria2c/yt-dlp.exe"
    )
    download.add_argument("url", nargs="?", default="", help="磁力/.torrent/直链；与 --source/--keyword 二选一")
    download.add_argument("--source", default="", help=f"搜索来源：{','.join(SEARCH_SOURCES)}")
    download.add_argument("--keyword", default="", help="搜索关键词（与 --source 同用）")
    download.add_argument("--match", default="", help="标题包含该子串（只选 release 结果）")
    download.add_argument("--pick", type=int, default=1, help="过滤后的第几个 release 结果（1 起）")
    download.add_argument("--title", default="", help="任务标题（搜索时默认用结果标题）")
    download.add_argument("--media-type", default="anime")
    download.add_argument("--target-kind", default=None)
    download.add_argument("--tags", default="")
    download.add_argument("--proxy", default=None)
    download.add_argument(
        "--backend",
        default=None,
        choices=list(DOWNLOADS_BACKENDS),
        help="下载后端：native（默认，内置引擎：直链/种子磁力/网页视频）或 bilibili（B站原生引擎，B站 URL 自动选择）",
    )
    download.add_argument("--cookies", default=None, help="通用网页 Cookie（Netscape cookies.txt，可选；内置 yt-dlp 库用）")
    download.add_argument("--bilibili-cookies", default=None, help="B站 Cookie（Netscape cookies.txt，可选；用于登录高画质/会员内容）")
    download.add_argument("--timeout", type=int, default=1800, help="等待秒数，超时取消未完成任务")
    download.add_argument("--interval", type=float, default=10.0, help="进度打印间隔秒")
    download.add_argument("--json", action="store_true")
    download.set_defaults(func=cmd_download)

    run = subparsers.add_parser(
        "run", help="处理队列：pending 入队并下载所有 queued/downloading 任务，直到完成或超时"
    )
    run.add_argument("--retry-failed", action="store_true", help="把 failed/cancelled 任务也重试")
    run.add_argument("--max-concurrent", type=int, default=2)
    run.add_argument("--proxy", default=None)
    run.add_argument("--cookies", default=None, help="通用网页 Cookie（Netscape cookies.txt，可选；内置 yt-dlp 库用）")
    run.add_argument("--bilibili-cookies", default=None, help="B站 Cookie（Netscape cookies.txt，可选；有 bilibili 任务时用）")
    run.add_argument("--timeout", type=int, default=1800)
    run.add_argument("--interval", type=float, default=10.0)
    run.add_argument("--json", action="store_true")
    run.set_defaults(func=cmd_run)

    subscribe = subparsers.add_parser("subscribe", help="订阅管理（写真实应用数据库）")
    sub = subscribe.add_subparsers(dest="subscribe_command", required=True)

    add = sub.add_parser("add", help="保存一个新订阅")
    add.add_argument("--source", required=True)
    add.add_argument("--url", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--media-type", default="anime")
    add.add_argument("--target-kind", default=None)
    add.add_argument("--rules-json", default="")
    add.add_argument("--rules-file", default="")
    add.add_argument("--tags", default="")
    add.add_argument("--interval", type=int, default=60)
    add.add_argument("--template", default="")
    add.add_argument(
        "--backend",
        default=None,
        choices=["native"],
        help="该订阅新建任务的下载后端（内置统一引擎；不填默认 native）",
    )
    add.add_argument("--disabled", action="store_true")
    add.add_argument("--json", action="store_true")
    add.set_defaults(func=cmd_subscribe_add)

    listing = sub.add_parser("list", help="列出订阅")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_subscribe_list)

    check = sub.add_parser("check", help="立即检查一个订阅（真实建抓取记录/任务；--preview 则只预览）")
    check.add_argument("subscription_id")
    check.add_argument("--preview", action="store_true")
    check.add_argument("--proxy", default=None)
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=cmd_subscribe_check)

    export_handoff = subparsers.add_parser(
        "export-handoff",
        help="把已完成任务整理为 handoff v1 清单写入 outbox（任务进入待入库 import_ready）",
    )
    export_handoff.add_argument("--job-id", default="", help="任务 id（同时作为清单 job_id）")
    export_handoff.add_argument("--all", action="store_true", help="导出所有已完成与未导入的待入库任务")
    export_handoff.add_argument("--json", action="store_true")
    export_handoff.set_defaults(func=cmd_export_handoff)

    import_result = subparsers.add_parser(
        "import-result",
        help="回写 DSLB 侧导入结果（成功：任务 imported；--failed：只记消息、保持待入库）",
    )
    import_result.add_argument("--job-id", required=True)
    import_result.add_argument("--failed", action="store_true", help="导入失败（不置 imported_at、不迁 imported）")
    import_result.add_argument("--message", default="")
    import_result.add_argument("--json", action="store_true")
    import_result.set_defaults(func=cmd_import_result)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
