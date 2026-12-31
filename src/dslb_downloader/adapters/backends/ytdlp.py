"""yt-dlp 后端（外部子进程，Unlicense）— 0.6.0。

- 每个任务一个 yt-dlp 进程：
  yt-dlp --no-playlist --newline --progress --no-colors -c -P <task_dir> -o "<template>" [--proxy URL] <url>
- 不依赖 ffmpeg 做测试：使用 yt-dlp 默认格式选择（单文件最佳）；需要合并音视频时由 yt-dlp 调用系统 ffmpeg，
  缺少时错误会经 poll 透出。
- 进度解析 stdout 的 `[download]  12.3% of 10.00MiB at 2.00MiB/s ETA 00:05` 行。
- 控制：pause 终止进程并标记 paused；resume 重新启动进程续传（-c）；remove 终止进程并（delete_files=True）删任务目录。
- 只管理自己启动的进程；状态 unknown 不误判完成。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ...core.models import BackendHealth, DownloadTask, RemoteStatus, RemoteTask
from ...core.redact import redact_text

ENV_YTDLP = "DSLB_YTDLP"
KNOWN_YTDLP_PATHS: tuple[str, ...] = (r"D:\tool\yt-dlp\yt-dlp.exe",)
OUTTEMPLATE = "%(title).150B [%(id)s].%(ext)s"

_PROGRESS_PCT_RE = re.compile(r"^\[download\]\s+(\d+(?:\.\d+)?)%")
_OF_RE = re.compile(r"\bof\s+~?\s*([\d.]+)\s*([KMGTPE]?i?B)\b", re.IGNORECASE)
_AT_RE = re.compile(r"\bat\s+~?\s*([\d.]+)\s*([KMGTPE]?i?B)/s", re.IGNORECASE)
_ETA_RE = re.compile(r"\bETA\s+(\d+):(\d{1,2})(?::(\d{1,2}))?")
_UNIT_FACTORS: dict[str, int] = {
    "b": 1,
    "kb": 1000,
    "kib": 1024,
    "mb": 1000**2,
    "mib": 1024**2,
    "gb": 1000**3,
    "gib": 1024**3,
    "tb": 1000**4,
    "tib": 1024**4,
    "pb": 1000**5,
    "pib": 1024**5,
    "eb": 1000**6,
    "eib": 1024**6,
}


def resolve_ytdlp_path(explicit: str | None = None, setting: str = "") -> str | None:
    """按 显式参数 → DSLB_YTDLP → 设置 ytdlp_path → 当前 venv Scripts → 已知路径 → PATH 找 yt-dlp。

    显式给了不存在的路径时直接返回 None（不悄悄退回别的二进制）。
    """
    if explicit is not None and str(explicit).strip():
        candidate = Path(str(explicit).strip()).expanduser()
        return str(candidate) if candidate.is_file() else None
    candidates: list[str] = []
    env = os.environ.get(ENV_YTDLP, "").strip()
    if env:
        candidates.append(env)
    if setting and str(setting).strip():
        candidates.append(str(setting).strip())
    exe_dir = Path(sys.executable).resolve().parent
    candidates.extend(str(exe_dir / name) for name in ("yt-dlp.exe", "yt-dlp"))
    candidates.extend(KNOWN_YTDLP_PATHS)
    which = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
    if which:
        candidates.append(which)
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file():
            return str(path)
    return None


def _parse_size(number: str, unit: str) -> int:
    try:
        return int(float(number) * _UNIT_FACTORS.get(unit.casefold(), 1))
    except (TypeError, ValueError):
        return 0


@dataclass
class _YtState:
    remote_id: str
    task_id: str
    url: str
    task_dir: Path
    progress: float = 0.0
    speed_bps: int = 0
    remaining_ms: int | None = None
    total_bytes: int | None = None
    downloaded_bytes: int | None = None
    message: str = ""
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=30))
    process: Any = None
    paused: bool = False
    returncode: int | None = None
    finished_at_ms: int | None = None


class YtDlpBackend:
    name = "ytdlp"

    def __init__(
        self,
        *,
        download_dir: str | Path,
        ytdlp_path: str | None = None,
        setting_path: str = "",
        proxy: str = "",
        extra_args: list[str] | None = None,
        popen_factory: Callable[..., Any] | None = None,
        now_ms: Callable[[], int] | None = None,
    ):
        self.download_dir = Path(download_dir)
        self._explicit_path = ytdlp_path
        self._setting_path = str(setting_path or "")
        self.proxy = str(proxy or "").strip()
        self.extra_args = [str(item) for item in (extra_args or [])]
        self._popen = popen_factory or subprocess.Popen
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self._states: dict[str, _YtState] = {}
        self._lock = threading.RLock()
        self._resolved_path: str | None = None
        self._version: str | None = None

    # ------------------------------------------------------------------ 路径/健康

    def resolve_path(self) -> str | None:
        if self._resolved_path is None:
            self._resolved_path = resolve_ytdlp_path(self._explicit_path, self._setting_path)
        return self._resolved_path

    def health(self) -> BackendHealth:
        now = int(self._now())
        path = self.resolve_path()
        if not path:
            return BackendHealth(
                backend=self.name,
                available=False,
                version="",
                message="找不到 yt-dlp：请安装到当前虚拟环境 / PATH 或设置 yt-dlp 路径",
                checked_at_ms=now,
            )
        if self._version is None:
            try:
                completed = subprocess.run(
                    [path, "--version"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception as exc:  # noqa: BLE001
                return BackendHealth(
                    backend=self.name,
                    available=False,
                    version="",
                    message=redact_text(str(exc))[:300],
                    checked_at_ms=now,
                )
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "").strip()
                return BackendHealth(
                    backend=self.name,
                    available=False,
                    version="",
                    message=redact_text(detail)[:300] or f"yt-dlp --version 退出码 {completed.returncode}",
                    checked_at_ms=now,
                )
            lines = (completed.stdout or "").strip().splitlines()
            self._version = (lines[0].strip() if lines else "")[:120]
        return BackendHealth(
            backend=self.name,
            available=True,
            version=self._version or "",
            message="",
            checked_at_ms=now,
        )

    # ------------------------------------------------------------------ 进程管理

    @staticmethod
    def _proc_alive(process: Any) -> bool:
        return process is not None and process.poll() is None

    @staticmethod
    def _terminate(process: Any) -> None:
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=3.0)
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    def _build_args(self, path: str, state: _YtState) -> list[str]:
        args = [
            path,
            "--no-playlist",
            "--newline",
            "--progress",
            "--no-colors",
            "-c",
            "-P",
            str(state.task_dir),
            "-o",
            OUTTEMPLATE,
        ]
        if self.proxy:
            args.extend(["--proxy", self.proxy])
        args.extend(self.extra_args)
        args.append(state.url)
        return args

    def _spawn(self, state: _YtState, path: str) -> None:
        args = self._build_args(path, state)
        process = self._popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        state.process = process
        state.paused = False
        state.returncode = None
        state.finished_at_ms = None
        state.speed_bps = 0
        reader = threading.Thread(target=self._reader, args=(state, process), daemon=True)
        reader.start()

    def _reader(self, state: _YtState, process: Any) -> None:
        try:
            stream = getattr(process, "stdout", None)
            if stream is not None:
                for line in iter(stream.readline, ""):
                    if not line:
                        break
                    self._consume_line(state, str(line).rstrip("\r\n"))
        except Exception:  # noqa: BLE001
            pass
        try:
            returncode = process.wait()
        except Exception:  # noqa: BLE001
            returncode = process.poll()
        with self._lock:
            if state.process is process:
                state.returncode = returncode
                state.finished_at_ms = int(self._now())

    def _consume_line(self, state: _YtState, line: str) -> None:
        with self._lock:
            state.lines.append(line)
            match = _PROGRESS_PCT_RE.match(line)
            if match:
                try:
                    state.progress = max(0.0, min(1.0, float(match.group(1)) / 100.0))
                except ValueError:
                    pass
                of_match = _OF_RE.search(line)
                if of_match:
                    state.total_bytes = _parse_size(of_match.group(1), of_match.group(2))
                at_match = _AT_RE.search(line)
                state.speed_bps = _parse_size(at_match.group(1), at_match.group(2)) if at_match else 0
                eta_match = _ETA_RE.search(line)
                if eta_match:
                    g1, g2, g3 = eta_match.groups()
                    if g3 is not None:
                        hours, minutes, seconds = int(g1), int(g2), int(g3)
                    else:
                        hours, minutes, seconds = 0, int(g1), int(g2)
                    state.remaining_ms = (hours * 3600 + minutes * 60 + seconds) * 1000
                elif "Unknown" in line:
                    state.remaining_ms = None
                if state.total_bytes:
                    state.downloaded_bytes = int(state.total_bytes * state.progress)
                state.message = line[:300]
            elif "has already been downloaded" in line:
                state.progress = 1.0
                state.message = line[:300]
            elif line.strip():
                state.message = line[:300]

    # ------------------------------------------------------------------ DownloadBackend 协议

    def add(self, task: DownloadTask, source_payload: Any = None) -> RemoteTask:
        url = str(task.source_url or "").strip()
        if not url:
            raise RuntimeError("任务没有下载地址")
        path = self.resolve_path()
        if not path:
            raise RuntimeError("找不到 yt-dlp 可执行文件")
        task_dir = self.download_dir / str(task.id)
        task_dir.mkdir(parents=True, exist_ok=True)
        remote_id = f"ytdlp-{task.id}"
        with self._lock:
            existing = self._states.get(remote_id)
            if existing is not None and self._proc_alive(existing.process) and not existing.paused:
                raise RuntimeError(f"该任务的 yt-dlp 进程仍在运行: {remote_id}")
            state = _YtState(remote_id=remote_id, task_id=str(task.id), url=url, task_dir=task_dir)
            self._states[remote_id] = state
            self._spawn(state, path)
            command = self._build_args(path, state)
        return RemoteTask(remote_id=remote_id, raw={"backend": self.name, "args": command})

    def poll(self, remote_ids: list[str]) -> list[RemoteStatus]:
        results: list[RemoteStatus] = []
        for raw_id in remote_ids:
            remote_id = str(raw_id)
            with self._lock:
                state = self._states.get(remote_id)
                if state is None:
                    results.append(
                        RemoteStatus(remote_id=remote_id, state="unknown", message="未知的 yt-dlp 任务（可能来自已结束的会话）")
                    )
                    continue
                process = state.process
                alive = self._proc_alive(process)
                if state.paused:
                    results.append(
                        RemoteStatus(
                            remote_id=remote_id,
                            state="paused",
                            progress=state.progress,
                            speed_bps=0,
                            remaining_ms=state.remaining_ms,
                            downloaded_bytes=state.downloaded_bytes,
                            total_bytes=state.total_bytes,
                            message="已暂停",
                        )
                    )
                    continue
                if alive:
                    results.append(
                        RemoteStatus(
                            remote_id=remote_id,
                            state="downloading",
                            progress=state.progress,
                            speed_bps=state.speed_bps,
                            remaining_ms=state.remaining_ms,
                            downloaded_bytes=state.downloaded_bytes,
                            total_bytes=state.total_bytes,
                            message=state.message or "下载中",
                        )
                    )
                    continue
                returncode = state.returncode if state.returncode is not None else (
                    process.poll() if process is not None else None
                )
                if returncode == 0:
                    results.append(
                        RemoteStatus(
                            remote_id=remote_id,
                            state="completed",
                            progress=1.0,
                            speed_bps=0,
                            remaining_ms=0,
                            save_path=str(state.task_dir),
                            message="下载完成",
                        )
                    )
                elif returncode is None:
                    results.append(
                        RemoteStatus(
                            remote_id=remote_id,
                            state="unknown",
                            progress=state.progress,
                            message="yt-dlp 进程状态未知",
                        )
                    )
                else:
                    tail = " | ".join(str(item) for item in list(state.lines)[-3:] if str(item).strip())
                    error = redact_text(
                        f"yt-dlp 退出码 {returncode}: {tail or state.message or '未知错误'}"
                    )[:500]
                    results.append(
                        RemoteStatus(
                            remote_id=remote_id,
                            state="failed",
                            progress=state.progress,
                            speed_bps=0,
                            remaining_ms=None,
                            error=error,
                            message=error,
                        )
                    )
        return results

    def pause(self, remote_id: str) -> None:
        with self._lock:
            state = self._states.get(str(remote_id))
            if state is None:
                raise RuntimeError(f"未知的 yt-dlp 任务: {remote_id}")
            state.paused = True
            state.speed_bps = 0
            process = state.process
        self._terminate(process)

    def resume(self, remote_id: str) -> None:
        path = self.resolve_path()
        if not path:
            raise RuntimeError("找不到 yt-dlp 可执行文件")
        with self._lock:
            state = self._states.get(str(remote_id))
            if state is None:
                raise RuntimeError(f"未知的 yt-dlp 任务: {remote_id}")
            if not state.paused and self._proc_alive(state.process):
                return
            state.progress = 0.0
            state.speed_bps = 0
            state.remaining_ms = None
            self._spawn(state, path)

    def remove(self, remote_id: str, *, delete_files: bool = False) -> None:
        with self._lock:
            state = self._states.pop(str(remote_id), None)
        if state is None:
            return
        self._terminate(state.process)
        if delete_files:
            self._delete_task_dir(state.task_dir)

    def _delete_task_dir(self, task_dir: Path) -> None:
        root = self.download_dir.resolve()
        try:
            target = task_dir.resolve()
        except OSError:
            return
        if target != root and root in target.parents and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)

    def busy_count(self) -> int:
        with self._lock:
            return sum(1 for state in self._states.values() if self._proc_alive(state.process))

    def close(self) -> None:
        """终止所有仍在运行的 yt-dlp 子进程并清空状态。"""
        with self._lock:
            states = list(self._states.values())
            self._states.clear()
        for state in states:
            self._terminate(state.process)

    def __enter__(self) -> "YtDlpBackend":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


__all__ = [
    "ENV_YTDLP",
    "KNOWN_YTDLP_PATHS",
    "OUTTEMPLATE",
    "YtDlpBackend",
    "resolve_ytdlp_path",
]
