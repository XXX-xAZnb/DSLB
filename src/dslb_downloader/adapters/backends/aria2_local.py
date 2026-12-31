"""本地 aria2c RPC 进程助手（CLI/未来 UI 共用）。

- 自动选空闲端口与随机 RPC 密钥；下载目录 = 应用 staging；日志写 <logs>/aria2c.log；
- `LocalAria2.stop()` 负责 terminate → wait → kill 并关闭日志文件；
- 只管理自己启动的子进程；连接外部已运行 aria2 的路径在 CLI 用 `--aria2-port` 分支。
"""
from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...core.http import HttpClient
from ...core.redact import redact_text
from .aria2 import Aria2Backend

ENV_ARIA2C = "DSLB_ARIA2C"
KNOWN_ARIA2C_PATHS: tuple[str, ...] = (
    r"D:\tool\aria2\aria2c.exe",
    r"D:\tool\aria2\aria2-1.37.0-win-64bit-build1\aria2c.exe",
)


def resolve_aria2c_path(explicit: str | None = None, setting: str = "") -> str | None:
    """按 显式参数 → DSLB_ARIA2C → 设置值 → 已知路径 → PATH 找 aria2c；找不到返回 None。

    显式给了不存在的路径时直接返回 None（不悄悄退回别的二进制）。
    """
    if explicit is not None and str(explicit).strip():
        candidate = Path(str(explicit).strip()).expanduser()
        return str(candidate) if candidate.is_file() else None
    candidates: list[str] = []
    env = os.environ.get(ENV_ARIA2C, "").strip()
    if env:
        candidates.append(env)
    if setting and str(setting).strip():
        candidates.append(str(setting).strip())
    candidates.extend(KNOWN_ARIA2C_PATHS)
    which = shutil.which("aria2c")
    if which:
        candidates.append(which)
    for candidate in candidates:
        if Path(candidate).expanduser().is_file():
            return str(Path(candidate).expanduser())
    return None


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass
class LocalAria2:
    backend: Aria2Backend
    process: subprocess.Popen
    port: int
    secret: str
    log_file: Any = None
    log_path: Path | None = None

    def stop(self, timeout: float = 5.0) -> None:
        process = self.process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                    process.wait(timeout=2.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            except OSError:
                pass
        if self.log_file is not None:
            try:
                self.log_file.close()
            except Exception:
                pass
            self.log_file = None

    def __enter__(self) -> "LocalAria2":
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def _log_tail(path: Path | None, *, limit: int = 500) -> str:
    if path is None or not path.exists():
        return ""
    try:
        raw = path.read_bytes()[-limit:]
        return redact_text(raw.decode("utf-8", errors="replace")).strip()
    except OSError:
        return ""


def start_local_aria2(
    aria2c_path: str,
    *,
    download_dir: str | Path,
    log_dir: str | Path,
    http: HttpClient | None = None,
    port: int | None = None,
    secret: str | None = None,
    startup_timeout: float = 12.0,
    extra_args: list[str] | None = None,
) -> LocalAria2:
    """启动独立 aria2c RPC 子进程并等到 health 可用；失败时清理子进程/日志句柄并抛 RuntimeError。"""
    binary = Path(aria2c_path)
    if not binary.is_file():
        raise RuntimeError(f"aria2c 不存在: {aria2c_path}")
    download_path = Path(download_dir)
    download_path.mkdir(parents=True, exist_ok=True)
    log_path_dir = Path(log_dir)
    log_path_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_path_dir / "aria2c.log"
    chosen_port = int(port) if port else _free_tcp_port()
    chosen_secret = str(secret) if secret else secrets.token_hex(8)
    args = [
        str(binary),
        "--enable-rpc=true",
        f"--rpc-listen-port={chosen_port}",
        "--rpc-listen-all=false",
        f"--rpc-secret={chosen_secret}",
        f"--dir={download_path}",
        "--continue=true",
        "--seed-time=0",
        "--bt-enable-lpd=false",
        "--follow-torrent=true",
        "--summary-interval=0",
        "--console-log-level=warn",
        "--bt-max-peers=80",
        *(extra_args or []),
    ]
    log_file = open(log_path, "wb")
    process: subprocess.Popen | None = None
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        process = subprocess.Popen(
            args, stdout=log_file, stderr=subprocess.STDOUT, creationflags=creationflags
        )
        backend = Aria2Backend(
            download_dir=download_path,
            port=chosen_port,
            secret=chosen_secret,
            http=http or HttpClient(proxy="", timeout=30),
            timeout=5.0,
        )
        deadline = time.monotonic() + max(1.0, float(startup_timeout))
        last_message = ""
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    f"aria2c 启动失败（退出码 {process.returncode}）: {_log_tail(log_path)}"
                )
            health = backend.health()
            if health.available:
                return LocalAria2(
                    backend=backend,
                    process=process,
                    port=chosen_port,
                    secret=chosen_secret,
                    log_file=log_file,
                    log_path=log_path,
                )
            last_message = health.message
            time.sleep(0.25)
        raise RuntimeError(
            f"aria2c RPC 启动超时（{startup_timeout}s）: {last_message}; {_log_tail(log_path)}"
        )
    except BaseException:
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
            except OSError:
                pass
        try:
            log_file.close()
        except Exception:
            pass
        raise


__all__ = [
    "ENV_ARIA2C",
    "KNOWN_ARIA2C_PATHS",
    "resolve_aria2c_path",
    "LocalAria2",
    "start_local_aria2",
]
