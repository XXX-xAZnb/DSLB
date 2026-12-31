"""Bili23 Downloader 后端（通过其内置 MCP 服务器的 stdio 桥接，0.7.0）。

- 只调用外部已安装的 `Bili23.exe --mcp-stdio`（GPL-3.0 独立进程），不复制/内嵌其源码，不读取其令牌或登录 Cookie；
  Bili23 主程序需已登录并在「设置 → 高级 → MCP 服务器」中启用 MCP（默认端口 23330）。
- 任务由 Bili23 下载完成（其 MCP 无法覆盖输出目录/命名），本后端把完成后的主视频文件搬入
  `<download_dir>/<task_id>/`，之后走本项目的 ArtifactBuilder → handoff。
- `prepare_bilibili_tasks`：用 MCP `parse_url/get_episodes` 拿选集/分P，用 Bilibili 公开 `view/detail`
  补全视频信息，生成一条或多条待建任务规格。
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from ... import __version__
from ...core.http import HttpClient
from ...core.models import BackendHealth, DownloadTask, RemoteStatus, RemoteTask
from ...core.redact import redact_text
from ..sources.bilibili import _to_int, fetch_video_detail
from .bilibili import prepare_bilibili_tasks

ENV_BILI23 = "DSLB_BILI23"
KNOWN_BILI23_PATHS: tuple[str, ...] = (
    r"D:\tool\b站下载\Bili23 Downloader\Bili23.exe",
)
REQUIRED_MCP_TOOLS: tuple[str, ...] = (
    "parse_url",
    "get_episodes",
    "create_download",
    "get_task_status",
    "pause_task",
    "resume_task",
    "cancel_task",
)

_DEFAULT_OPTIONS: dict[str, Any] = {
    "media": "video+audio",
    "container": "mp4",
    "danmaku": False,
    "subtitle": False,
    "cover": False,
    "metadata": False,
    "chapter": False,
    "embed_danmaku": False,
    "embed_subtitle": False,
    "attach_cover": False,
}
_ACTIVE_STATUSES = {
    "queued",
    "parsing",
    "downloading",
    "ffmpeg_queued",
    "merging",
    "converting",
    "additional_processing",
}


def resolve_bili23_path(explicit: str | None = None, setting: str = "") -> str | None:
    """按 显式参数 → DSLB_BILI23 → 设置 bili23_path → 已知路径 → PATH 找 Bili23.exe；找不到返回 None。"""
    if explicit is not None and str(explicit).strip():
        candidate = Path(str(explicit).strip()).expanduser()
        return str(candidate) if candidate.is_file() else None
    candidates: list[str] = []
    env = os.environ.get(ENV_BILI23, "").strip()
    if env:
        candidates.append(env)
    if setting and str(setting).strip():
        candidates.append(str(setting).strip())
    candidates.extend(KNOWN_BILI23_PATHS)
    which = shutil.which("Bili23.exe") or shutil.which("Bili23")
    if which:
        candidates.append(which)
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file():
            return str(path)
    return None


def _content_text(result: dict[str, Any]) -> str:
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                return str(item["text"])
    return ""


def _extract_structured(result: dict[str, Any]) -> dict[str, Any]:
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    text = _content_text(result)
    if text.strip().startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


class Bili23McpClient:
    """最小 MCP stdio 客户端：启动 `Bili23.exe --mcp-stdio`，行分隔 JSON-RPC。"""

    def __init__(self, executable: str, *, start_timeout: float = 40.0, default_timeout: float = 60.0):
        self.executable = str(executable)
        self.start_timeout = float(start_timeout)
        self.default_timeout = float(default_timeout)
        self._proc: subprocess.Popen[str] | None = None
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=30)
        self._lock = threading.RLock()
        self._next_id = 0
        self._initialized = False
        self._eof = False
        self._closed = False
        self._server_info: dict[str, Any] = {}

    def _stderr_tail(self) -> str:
        text = " | ".join(list(self._stderr)[-3:])
        return redact_text(text)[:300] if text else ""

    def _stop_process(self) -> None:
        proc = self._proc
        self._proc = None
        self._initialized = False
        self._eof = False
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:  # noqa: BLE001
                    pass

    def start(self) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("Bili23 MCP 客户端已关闭")
            if self._proc is not None and self._proc.poll() is None and self._initialized and not self._eof:
                return
            self._stop_process()
            if not Path(self.executable).is_file():
                raise RuntimeError(f"Bili23 可执行文件不存在: {self.executable}")
            self._queue = queue.Queue()
            self._stderr.clear()
            self._eof = False
            proc = subprocess.Popen(
                [self.executable, "--mcp-stdio"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._proc = proc
            threading.Thread(target=self._reader, args=(proc, self._queue), daemon=True).start()
            threading.Thread(target=self._stderr_reader, args=(proc,), daemon=True).start()
            try:
                response = self._request_raw(
                    "initialize",
                    {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "dslb-downloader", "version": __version__},
                    },
                    timeout=self.start_timeout,
                )
                if "error" in response:
                    raise RuntimeError(f"initialize 失败: {response['error']}")
                self._server_info = dict((response.get("result") or {}).get("serverInfo") or {})
                self._send_notification("notifications/initialized", {})
                self._initialized = True
            except Exception:
                self._stop_process()
                raise

    def _reader(self, proc: subprocess.Popen[str], q: queue.Queue[str | None]) -> None:
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    q.put(line)
        except Exception:  # noqa: BLE001
            pass
        finally:
            if self._proc is proc:
                self._eof = True
            q.put(None)

    def _stderr_reader(self, proc: subprocess.Popen[str]) -> None:
        try:
            if proc.stderr is not None:
                for line in proc.stderr:
                    if line.strip():
                        self._stderr.append(line.rstrip())
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop_process()

    def _send_notification(self, method: str, params: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("Bili23 MCP 桥接未运行")
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        try:
            self._proc.stdin.write(json.dumps(message, ensure_ascii=True) + "\n")
            self._proc.stdin.flush()
        except OSError as exc:
            raise RuntimeError(f"Bili23 MCP 通道写入失败: {exc}") from exc

    def _request_raw(self, method: str, params: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise RuntimeError("Bili23 MCP 桥接未运行")
        self._next_id += 1
        request_id = self._next_id
        message = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        try:
            proc.stdin.write(json.dumps(message, ensure_ascii=True) + "\n")
            proc.stdin.flush()
        except OSError as exc:
            tail = self._stderr_tail()
            raise RuntimeError(f"Bili23 MCP 通道已关闭: {exc}{('; ' + tail) if tail else ''}") from exc
        deadline = time.monotonic() + max(0.1, float(timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                tail = self._stderr_tail()
                raise RuntimeError(
                    f"Bili23 MCP 请求超时（{method}，{timeout:.0f}s）"
                    + (f": {tail}" if tail else "；请确认 Bili23 正在运行且已开启 MCP 服务器")
                )
            try:
                line = self._queue.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                if self._proc is proc and (self._eof or proc.poll() is not None):
                    tail = self._stderr_tail()
                    raise RuntimeError(
                        f"Bili23 MCP 通道已断开（{method}）" + (f": {tail}" if tail else "")
                    )
                continue
            if line is None:
                tail = self._stderr_tail()
                raise RuntimeError(f"Bili23 MCP 通道已断开（{method}）" + (f": {tail}" if tail else ""))
            text = line.strip()
            if not text:
                continue
            try:
                obj = json.loads(text)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("id") == request_id:
                return obj

    def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise RuntimeError("Bili23 MCP 客户端已关闭")
            self.start()
            return self._request_raw(method, dict(params or {}), timeout=timeout or self.default_timeout)

    def tools_list(self) -> list[dict[str, Any]]:
        response = self.request("tools/list", {}, timeout=15.0)
        if "error" in response:
            raise RuntimeError(f"Bili23 MCP tools/list 失败: {response['error']}")
        tools = (response.get("result") or {}).get("tools") or []
        return [tool for tool in tools if isinstance(tool, dict)]

    @property
    def server_info(self) -> dict[str, Any]:
        return dict(self._server_info)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
        response = self.request(
            "tools/call", {"name": name, "arguments": dict(arguments or {})}, timeout=timeout
        )
        if "error" in response:
            error = response.get("error") or {}
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise RuntimeError(f"Bili23 MCP 协议错误（{name}）: {message}")
        result = response.get("result") or {}
        if result.get("isError"):
            message = redact_text(_content_text(result) or f"Bili23 工具 {name} 执行失败")[:400]
            raise RuntimeError(message)
        return result


class Bili23Backend:
    name = "bili23"

    def __init__(
        self,
        *,
        download_dir: str | Path,
        bili23_path: str | None = None,
        setting_path: str = "",
        http: HttpClient | None = None,
        client: Any = None,
        move_files: bool = True,
        now_ms: Callable[[], int] | None = None,
        request_timeout: float = 90.0,
    ):
        self.download_dir = Path(download_dir)
        self._explicit_path = bili23_path
        self._setting_path = str(setting_path or "")
        self.http = http or HttpClient(proxy="", timeout=30)
        self._client = client
        self._client_injected = client is not None
        self.move_files = bool(move_files)
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self._request_timeout = float(request_timeout)
        self._tasks: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._resolved_path: str | None = None
        self._resolved = False

    def resolve_path(self) -> str | None:
        if not self._resolved:
            self._resolved = True
            self._resolved_path = resolve_bili23_path(self._explicit_path, self._setting_path)
        return self._resolved_path

    def _get_client(self) -> Any:
        if self._client is None:
            path = self.resolve_path()
            if not path:
                raise RuntimeError(
                    "找不到 Bili23：请安装 Bili23 Downloader 或设置 DSLB_BILI23 / bili23_path"
                )
            self._client = Bili23McpClient(path, default_timeout=self._request_timeout)
        return self._client

    def health(self) -> BackendHealth:
        now = int(self._now())
        try:
            client = self._get_client()
            tools = client.tools_list()
            names = {str(tool.get("name") or "") for tool in tools if isinstance(tool, dict)}
            missing = [name for name in REQUIRED_MCP_TOOLS if name not in names]
            if missing:
                raise RuntimeError("Bili23 MCP 缺少工具: " + ", ".join(missing))
            info = getattr(client, "server_info", {}) or {}
            return BackendHealth(
                backend=self.name,
                available=True,
                version=str(info.get("version") or ""),
                message="",
                checked_at_ms=now,
            )
        except Exception as exc:  # noqa: BLE001
            return BackendHealth(
                backend=self.name,
                available=False,
                version="",
                message=redact_text(str(exc))[:300],
                checked_at_ms=now,
            )

    def _call_structured(self, name: str, arguments: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        result = self._get_client().call_tool(name, arguments, timeout=timeout or self._request_timeout)
        structured = _extract_structured(result)
        if not structured:
            raise RuntimeError(f"Bili23 {name} 返回缺少结构化内容")
        return structured

    def parse_url(self, url: str, limit: int = 100) -> dict[str, Any]:
        return self._call_structured("parse_url", {"url": str(url), "limit": max(1, int(limit))})

    def get_episodes(self, limit: int = 100) -> dict[str, Any]:
        return self._call_structured("get_episodes", {"limit": max(1, int(limit))})

    @staticmethod
    def _select_episode(
        episodes: list[dict[str, Any]], sc: dict[str, Any], target_episode_id: str, target_bvid: str
    ) -> dict[str, Any]:
        if target_episode_id:
            found = next(
                (ep for ep in episodes if str(ep.get("episode_id")) == target_episode_id), None
            )
            if found is not None:
                found_bvid = str(found.get("bvid") or "")
                if not target_bvid or not found_bvid or found_bvid == target_bvid:
                    return found
        if target_bvid:
            matches = [ep for ep in episodes if str(ep.get("bvid") or "") == target_bvid]
            if len(matches) == 1:
                return matches[0]
        link_target = str(sc.get("link_target_episode_id") or "").strip()
        if link_target:
            found = next(
                (ep for ep in episodes if str(ep.get("episode_id")) == link_target), None
            )
            if found is not None:
                return found
        if len(episodes) == 1:
            return episodes[0]
        raise RuntimeError(
            f"无法确定要下载的剧集/分P（Bili23 解析到 {len(episodes)} 项）；请从搜索结果选择具体视频或剧集"
        )

    def add(self, task: DownloadTask, source_payload: Any = None) -> RemoteTask:
        url = str(task.source_url or "").strip()
        if not url:
            raise RuntimeError("任务没有下载地址")
        meta = task.meta if isinstance(task.meta, dict) else {}
        video_info = meta.get("video_info") if isinstance(meta.get("video_info"), dict) else {}
        target_episode_id = str(meta.get("bili_episode_id") or "").strip()
        target_bvid = str(meta.get("bili_bvid") or video_info.get("bvid") or "").strip()

        sc = self.parse_url(url, limit=100)
        episodes = [ep for ep in (sc.get("episodes") or []) if isinstance(ep, dict)]
        total = _to_int(sc.get("total")) or len(episodes)
        if total > len(episodes) and total <= 500:
            more = self.get_episodes(limit=min(total, 500))
            more_eps = [ep for ep in (more.get("episodes") or []) if isinstance(ep, dict)]
            if len(more_eps) >= len(episodes):
                episodes = more_eps
                sc = {**sc, **more}
        if not episodes:
            raise RuntimeError("Bili23 未解析到可下载的剧集")
        episode = self._select_episode(episodes, sc, target_episode_id, target_bvid)

        # 重复下载也强制重新生成（避免 Bili23 历史记录导致 created=0 而本任务拿不到文件）；
        # 画质/音质/编码跟随用户在 Bili23 的偏好，容器固定 mp4，附加文件一律关闭，保证搬入的是主视频。
        created = self._call_structured(
            "create_download",
            {
                "episode_ids": [str(episode.get("episode_id"))],
                "options": dict(_DEFAULT_OPTIONS),
                "redownload": True,
            },
            timeout=max(self._request_timeout, 120.0),
        )
        tasks = [item for item in (created.get("tasks") or []) if isinstance(item, dict)]
        if not tasks or not str(tasks[0].get("task_id") or "").strip():
            raise RuntimeError(
                "Bili23 未创建下载任务: "
                + redact_text(str(created.get("notes") or created.get("duplicates") or created))[:200]
            )
        remote_id = str(tasks[0]["task_id"])
        with self._lock:
            self._tasks[remote_id] = {
                "task_dir": self.download_dir / str(task.id),
                "completed": False,
                "save_path": "",
                "result": None,
                "bvid": str(episode.get("bvid") or target_bvid),
                "episode_id": str(episode.get("episode_id") or ""),
            }
        return RemoteTask(
            remote_id=remote_id,
            raw={"backend": self.name, "episode": episode, "bili_task": tasks[0]},
        )

    def _unique_dest(self, target_dir: Path, source_name: str) -> Path:
        dest = target_dir / source_name
        if not dest.exists():
            return dest
        stem = Path(source_name).stem
        suffix = Path(source_name).suffix
        for index in range(2, 1000):
            candidate = target_dir / f"{stem} ({index}){suffix}"
            if not candidate.exists():
                return candidate
        raise RuntimeError(f"无法为 Bili23 产物生成不冲突的文件名: {source_name}")

    def _ingest_completed(self, remote_id: str, sc: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            state = self._tasks.get(remote_id)
        task_dir = Path(state["task_dir"]) if state and state.get("task_dir") else self.download_dir / remote_id
        file_path_text = str(sc.get("file_path") or "").strip()
        source = Path(file_path_text) if file_path_text else None
        if source is None or not source.is_file():
            existing = [p for p in task_dir.iterdir() if p.is_file()] if task_dir.is_dir() else []
            if existing:
                save_path = str(task_dir)
                result = {
                    "bili23_task_id": remote_id,
                    "file_name": existing[0].name,
                    "video_quality": str(sc.get("video_quality") or ""),
                    "audio_quality": str(sc.get("audio_quality") or ""),
                    "total_size": sc.get("total_size"),
                    "downloaded_size": sc.get("downloaded_size"),
                    "completed_time": sc.get("completed_time"),
                }
                return {"save_path": save_path, "result": result}
            raise RuntimeError(f"Bili23 报告完成但文件不存在: {file_path_text or '(空路径)'}")
        task_dir.mkdir(parents=True, exist_ok=True)
        source_resolved = source.resolve()
        try:
            dest = self._unique_dest(task_dir, source.name)
            if dest.resolve() != source_resolved:
                if self.move_files:
                    shutil.move(str(source), str(dest))
                else:
                    shutil.copy2(str(source), str(dest))
        except OSError as exc:
            raise RuntimeError(f"搬入 Bili23 产物失败: {redact_text(str(exc))[:200]}") from exc
        result = {
            "bili23_task_id": remote_id,
            "file_name": dest.name,
            "video_quality": str(sc.get("video_quality") or ""),
            "audio_quality": str(sc.get("audio_quality") or ""),
            "total_size": sc.get("total_size"),
            "downloaded_size": sc.get("downloaded_size"),
            "completed_time": sc.get("completed_time"),
        }
        return {"save_path": str(task_dir), "result": result}

    def poll(self, remote_ids: list[str]) -> list[RemoteStatus]:
        results: list[RemoteStatus] = []
        for raw_id in remote_ids:
            remote_id = str(raw_id)
            with self._lock:
                state = self._tasks.get(remote_id)
                if state and state.get("completed"):
                    result = dict(state.get("result") or {})
                    results.append(
                        RemoteStatus(
                            remote_id=remote_id,
                            state="completed",
                            progress=1.0,
                            speed_bps=0,
                            remaining_ms=0,
                            save_path=str(state.get("save_path") or ""),
                            message="下载完成",
                            extra=result,
                        )
                    )
                    continue
            try:
                sc = self._call_structured(
                    "get_task_status", {"task_id": remote_id}, timeout=max(20.0, self._request_timeout)
                )
            except Exception as exc:  # noqa: BLE001
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="unknown",
                        message=redact_text(str(exc))[:300],
                    )
                )
                continue
            status = str(sc.get("status") or "").lower()
            try:
                progress = min(max(float(sc.get("progress") or 0.0) / 100.0, 0.0), 1.0)
            except (TypeError, ValueError):
                progress = 0.0
            speed = _to_int(sc.get("speed")) or 0
            downloaded = _to_int(sc.get("downloaded_size"))
            total = _to_int(sc.get("total_size"))
            if status in _ACTIVE_STATUSES:
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="downloading",
                        progress=progress,
                        speed_bps=speed,
                        remaining_ms=None,
                        downloaded_bytes=downloaded,
                        total_bytes=total,
                        message=status,
                    )
                )
                continue
            if status == "paused":
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="paused",
                        progress=progress,
                        speed_bps=0,
                        remaining_ms=None,
                        downloaded_bytes=downloaded,
                        total_bytes=total,
                        message="已暂停",
                    )
                )
                continue
            if status == "completed":
                try:
                    ingested = self._ingest_completed(remote_id, sc)
                except Exception as exc:  # noqa: BLE001
                    results.append(
                        RemoteStatus(
                            remote_id=remote_id,
                            state="failed",
                            progress=progress,
                            downloaded_bytes=downloaded,
                            total_bytes=total,
                            error=redact_text(str(exc))[:400],
                            message=redact_text(str(exc))[:400],
                        )
                    )
                    continue
                with self._lock:
                    state = self._tasks.setdefault(remote_id, {})
                    state.update(
                        {"completed": True, "save_path": ingested["save_path"], "result": ingested["result"]}
                    )
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="completed",
                        progress=1.0,
                        speed_bps=0,
                        remaining_ms=0,
                        downloaded_bytes=downloaded,
                        total_bytes=total,
                        save_path=str(ingested["save_path"]),
                        message="下载完成",
                        extra=ingested["result"],
                    )
                )
                continue
            if status in ("failed", "ffmpeg_failed", "invalid"):
                message = f"Bili23 任务失败（{status}）"
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="failed",
                        progress=progress,
                        speed_bps=0,
                        remaining_ms=None,
                        error=message,
                        message=message,
                    )
                )
                continue
            results.append(
                RemoteStatus(
                    remote_id=remote_id,
                    state="unknown",
                    progress=progress,
                    message=f"Bili23 未知任务状态: {status or '(空)'}",
                )
            )
        return results

    def _control(self, tool: str, remote_id: str) -> None:
        try:
            self._get_client().call_tool(tool, {"task_id": str(remote_id)}, timeout=25.0)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(redact_text(str(exc))[:300]) from exc

    def pause(self, remote_id: str) -> None:
        self._control("pause_task", remote_id)

    def resume(self, remote_id: str) -> None:
        self._control("resume_task", remote_id)

    def remove(self, remote_id: str, *, delete_files: bool = False) -> None:
        remote_id = str(remote_id)
        with self._lock:
            state = self._tasks.pop(remote_id, None)
        completed = bool(state and state.get("completed"))
        if not completed and remote_id:
            try:
                self._get_client().call_tool("cancel_task", {"task_id": remote_id}, timeout=25.0)
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                if "No active task" not in message and "cannot be cancelled" not in message:
                    raise RuntimeError(redact_text(message)[:300]) from exc
        if delete_files and state and state.get("task_dir"):
            target = Path(state["task_dir"])
            root = self.download_dir.resolve()
            try:
                resolved = target.resolve()
            except OSError:
                resolved = target
            if resolved != root and root in resolved.parents and resolved.is_dir():
                shutil.rmtree(resolved, ignore_errors=True)

    def close(self) -> None:
        with self._lock:
            client = self._client
            self._client = None if not self._client_injected else self._client
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass


# 0.7.0 的旧实现只留作迁移对照；当前对外导出的 prepare_bilibili_tasks 来自 .bilibili。
def _prepare_bilibili_tasks_legacy(
    url: str,
    *,
    mcp_backend: Bili23Backend,
    http: HttpClient,
    hit_extra: dict[str, Any] | None = None,
    title_override: str = "",
) -> list[dict[str, Any]]:
    """解析 B 站链接成一条或多条待建任务规格（带完整 video_info）。"""
    source_url = str(url or "").strip()
    if not source_url:
        raise ValueError("URL 不能为空")
    extra = dict(hit_extra or {})
    hint_info = extra.get("video_info") if isinstance(extra.get("video_info"), dict) else {}

    sc = mcp_backend.parse_url(source_url, limit=100)
    episodes = [ep for ep in (sc.get("episodes") or []) if isinstance(ep, dict)]
    total = _to_int(sc.get("total")) or len(episodes)
    if total > len(episodes) and total <= 500:
        more = mcp_backend.get_episodes(limit=min(total, 500))
        more_eps = [ep for ep in (more.get("episodes") or []) if isinstance(ep, dict)]
        if len(more_eps) >= len(episodes):
            episodes = more_eps
            sc = {**sc, **more}
    if not episodes:
        raise RuntimeError("Bili23 未解析到可下载的剧集")

    category = str(sc.get("category") or "").upper()
    is_bangumi = (
        str(extra.get("bili_type") or "").lower() == "bangumi"
        or category in ("ANIME", "BANGUMI")
        or "/bangumi/" in source_url
    )
    available = sc.get("available") if isinstance(sc.get("available"), dict) else {}
    available_block = {
        "video_quality": [str(x) for x in (available.get("video_quality") or [])],
        "audio_quality": [str(x) for x in (available.get("audio_quality") or [])],
        "video_codec": [str(x) for x in (available.get("video_codec") or [])],
    }
    season_title_hint = str(hint_info.get("season_title") or extra.get("season_title") or "").strip()
    season_desc_hint = str(hint_info.get("description") or "").strip()
    season_cover = str(hint_info.get("cover_url") or "").strip()
    specs: list[dict[str, Any]] = []
    for index, ep in enumerate(episodes):
        ep_id = str(ep.get("episode_id") or (index + 1))
        bvid = str(ep.get("bvid") or hint_info.get("bvid") or "").strip()
        detail: dict[str, Any] | None = None
        detail_error = ""
        if bvid:
            try:
                detail = fetch_video_detail(http, bvid)
            except Exception as exc:  # noqa: BLE001
                detail_error = redact_text(str(exc))[:200]
        info: dict[str, Any] = dict(hint_info)
        if detail:
            info.update(detail)
        info.setdefault("author", "")
        info.setdefault("description", "")
        info.setdefault("tags", [])
        info.setdefault("stats", {})
        info.setdefault("duration_seconds", None)
        info.setdefault("published_at_ms", None)
        info.setdefault("pages", [])
        info["provider"] = "bilibili"
        info["bili_type"] = "bangumi" if is_bangumi else "video"
        info["bvid"] = str(info.get("bvid") or bvid)
        info["episode_id"] = ep_id
        info["episode_title"] = str(ep.get("title") or "")
        info["episode_number"] = _to_int(ep.get("number"))
        info["episode_badge"] = str(ep.get("badge") or "")
        info["episode_duration_seconds"] = _to_int(ep.get("duration")) or info.get("duration_seconds")
        info["available_video_quality"] = list(available_block["video_quality"])
        info["available_audio_quality"] = list(available_block["audio_quality"])
        info["available_video_codec"] = list(available_block["video_codec"])
        if detail_error:
            info["detail_fetch_error"] = detail_error
        if not info.get("cover_url") and season_cover:
            info["cover_url"] = season_cover

        if is_bangumi:
            season_title = season_title_hint or str(info.get("season_title") or "").strip()
            if not season_title:
                season_title = str(info.get("title") or "").strip()
            info["season_title"] = season_title
            if season_desc_hint:
                info["season_description"] = season_desc_hint
                info["description"] = season_desc_hint
            if len(episodes) == 1:
                title = title_override or season_title or str(info.get("title") or "") or info["episode_title"] or source_url
            else:
                ep_title = info["episode_title"] or str(info.get("title") or "") or f"第{ep_id}集"
                title = title_override or (
                    f"{season_title} · {ep_title}" if season_title and season_title not in ep_title else ep_title
                )
            media_type = "anime"
            target_kind = "anime"
        else:
            pages = info.get("pages") if isinstance(info.get("pages"), list) else []
            base_title = str(info.get("title") or "").strip()
            if len(episodes) == 1:
                page = pages[0] if pages and isinstance(pages[0], dict) else {}
                info["page"] = _to_int(page.get("page")) or 1
                info["part_title"] = str(page.get("part") or info.get("episode_title") or "")
                if page.get("cid"):
                    info["cid"] = page.get("cid")
                title = title_override or base_title or info["episode_title"] or source_url
            else:
                page = pages[index] if index < len(pages) and isinstance(pages[index], dict) else {}
                page_no = _to_int(page.get("page")) or (index + 1)
                part = str(page.get("part") or info.get("episode_title") or "").strip()
                info["page"] = page_no
                info["part_title"] = part
                if page.get("cid"):
                    info["cid"] = page.get("cid")
                base = base_title or source_url
                title = title_override or (f"{base} · P{page_no}" + (f" {part}" if part else ""))
            media_type = "movie"
            target_kind = "home_video"
        info["source_url"] = source_url
        specs.append(
            {
                "url": source_url,
                "title": title,
                "media_type": media_type,
                "target_kind": target_kind,
                "tags": [],
                "meta": {
                    "video_info": info,
                    "bili_episode_id": ep_id,
                    "bili_bvid": str(info.get("bvid") or bvid),
                    "bili_type": "bangumi" if is_bangumi else "video",
                    "bili_category": category,
                    "bili_url": source_url,
                },
            }
        )
    return specs


__all__ = [
    "ENV_BILI23",
    "KNOWN_BILI23_PATHS",
    "REQUIRED_MCP_TOOLS",
    "Bili23McpClient",
    "Bili23Backend",
    "prepare_bilibili_tasks",
    "resolve_bili23_path",
]
