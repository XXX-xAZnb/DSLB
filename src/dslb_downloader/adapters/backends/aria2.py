"""aria2 后端（aria2p / JSON-RPC）。

- 不管理 aria2c 进程生命周期；需要用户/启动器运行带 RPC 的 aria2c（--enable-rpc）。
- magnet → aria2.add_magnet；http(s) .torrent 链接 → 先用 HttpClient 取种子再 add_torrent；
  其余 http(s)/ftp 直链 → add_uris。
- 每任务独立下载目录 <download_dir>/<task_id>，完成后 RemoteStatus.save_path 即该目录。
- 解析（metadata）阶段的 gid 会沿 followed_by 追到真正下载的 gid；元数据未解析完不算完成。
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from ...core.http import HttpClient
from ...core.models import (
    BackendHealth,
    DownloadTask,
    RemoteStatus,
    RemoteTask,
)
from ...core.redact import redact_text

_TORRENT_MAX_BYTES = 16 * 1024 * 1024


class Aria2Backend:
    name = "aria2"

    def __init__(
        self,
        *,
        download_dir: str | Path,
        host: str = "http://127.0.0.1",
        port: int = 6800,
        secret: str = "",
        http: HttpClient | None = None,
        timeout: float = 10.0,
        api_factory: Callable[[], Any] | None = None,
        now_ms: Callable[[], int] | None = None,
    ):
        self.download_dir = Path(download_dir)
        self.host = host
        self.port = int(port)
        self.secret = secret
        self.http = http or HttpClient(proxy="", timeout=30)
        self.timeout = float(timeout)
        self._api_factory = api_factory
        self._api: Any | None = None
        self._now = now_ms or (lambda: int(time.time() * 1000))

    # ------------------------------------------------------------------ 连接

    def _create_default_api(self) -> Any:
        import aria2p  # 局部导入：未用 aria2 后端时不要求安装

        host = self.host
        if "://" not in host:
            host = "http://" + host
        client = aria2p.Client(
            host=host, port=self.port, secret=self.secret, timeout=self.timeout
        )
        return aria2p.API(client)

    def _get_api(self) -> Any:
        if self._api is None:
            factory = self._api_factory or self._create_default_api
            self._api = factory()
        return self._api

    def health(self) -> BackendHealth:
        now = int(self._now())
        try:
            api = self._get_api()
            version_info = api.client.get_version()
            version = ""
            if isinstance(version_info, dict):
                version = str(version_info.get("version") or "")
            return BackendHealth(
                backend=self.name,
                available=True,
                version=version,
                message="",
                checked_at_ms=now,
            )
        except Exception as exc:
            self._api = None
            return BackendHealth(
                backend=self.name,
                available=False,
                version="",
                message=redact_text(str(exc))[:300],
                checked_at_ms=now,
            )

    # ------------------------------------------------------------------ 添加任务

    @staticmethod
    def _looks_like_torrent(url: str) -> bool:
        try:
            path = urlsplit(url).path.lower()
        except ValueError:
            return False
        return path.endswith(".torrent")

    def _download_torrent(self, url: str) -> bytes:
        response = self.http.get(url, max_bytes=_TORRENT_MAX_BYTES)
        data = response.body
        # bencode 字典以 'd' 开头；再确认包含 announce/info 关键片段
        if len(data) < 32 or not data.startswith(b"d") or (
            b"announce" not in data and b"info" not in data
        ):
            raise RuntimeError(f"不是有效的 .torrent 文件: {urlsplit(url).path or '(无路径)'}")
        return data

    def _cache_torrent(self, task_id: str, data: bytes) -> Path:
        cache_dir = self.download_dir / ".torrent-cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        path = cache_dir / f"{task_id}.torrent"
        tmp = cache_dir / f".{task_id}.{os.getpid()}.tmp"
        try:
            with open(tmp, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return path

    def _task_dir(self, task: DownloadTask) -> Path:
        return self.download_dir / str(task.id)

    def add(self, task: DownloadTask, source_payload: Any = None) -> RemoteTask:
        api = self._get_api()
        url = str(task.source_url or "").strip()
        if not url:
            raise RuntimeError("任务没有下载地址")
        task_dir = self._task_dir(task)
        task_dir.mkdir(parents=True, exist_ok=True)
        options: dict[str, Any] = {
            "dir": str(task_dir),
            "seed-time": "0",
            "bt-save-metadata": "false",
        }
        if url.lower().startswith("magnet:"):
            download = api.add_magnet(url, options=options)
            kind = "magnet"
        elif self._looks_like_torrent(url):
            data = self._download_torrent(url)
            torrent_path = self._cache_torrent(str(task.id), data)
            download = api.add_torrent(torrent_path, options=options)
            kind = "torrent"
        else:
            download = api.add_uris([url], options=options)
            kind = "uri"
        remote_id = str(getattr(download, "gid", "") or "").strip()
        if not remote_id:
            raise RuntimeError("aria2 未返回 gid")
        return RemoteTask(remote_id=remote_id, raw={"kind": kind})

    # ------------------------------------------------------------------ 状态解析

    def _resolve(self, api: Any, gid: str) -> Any:
        """沿 followed_by 找到真正下载的条目（magnet 元数据阶段会先产生一个 gid）。"""
        download = api.get_download(gid)
        for _ in range(5):
            followed: list[Any] = []
            try:
                followed = list(getattr(download, "followed_by", []) or [])
            except Exception:
                followed = []
            if followed:
                download = followed[0]
                continue
            followed_ids = list(getattr(download, "followed_by_ids", []) or [])
            if followed_ids:
                download = api.get_download(str(followed_ids[0]))
                continue
            break
        return download

    def _status_from(self, remote_id: str, download: Any) -> RemoteStatus:
        status = str(getattr(download, "status", "") or "").lower()
        is_metadata = bool(getattr(download, "is_metadata", False))
        error = str(getattr(download, "error_message", "") or "")
        name = str(getattr(download, "name", "") or "")
        try:
            progress_percent = float(getattr(download, "progress", 0.0) or 0.0)
            progress = min(max(progress_percent / 100.0, 0.0), 1.0)
        except (TypeError, ValueError):
            progress = 0.0
        try:
            speed = max(int(getattr(download, "download_speed", 0) or 0), 0)
        except (TypeError, ValueError):
            speed = 0
        eta_ms: int | None = None
        try:
            eta = getattr(download, "eta", None)
            if (
                eta is not None
                and hasattr(eta, "total_seconds")
                and getattr(eta, "days", 0) < 9999
            ):
                eta_ms = int(eta.total_seconds() * 1000)
        except Exception:
            eta_ms = None
        downloaded = getattr(download, "completed_length", None)
        total = getattr(download, "total_length", None)
        base = dict(
            remote_id=remote_id,
            progress=progress,
            speed_bps=speed,
            remaining_ms=eta_ms,
            downloaded_bytes=downloaded if isinstance(downloaded, int) else None,
            total_bytes=total if isinstance(total, int) else None,
        )
        if is_metadata and status in ("active", "waiting", "paused", "complete"):
            # 元数据还在解析或刚完成但尚未 followed_by：不能算作任务完成
            state = "paused" if status == "paused" else "downloading"
            meta_base = {
                **base,
                "progress": 0.0,
                "speed_bps": 0 if state == "paused" else speed,
                "remaining_ms": None,
            }
            return RemoteStatus(**meta_base, state=state, message="元数据解析中")
        if status == "complete":
            save_path = str(getattr(download, "dir", "") or "")
            return RemoteStatus(
                remote_id=remote_id,
                state="completed",
                progress=1.0,
                speed_bps=0,
                remaining_ms=0,
                downloaded_bytes=base["downloaded_bytes"],
                total_bytes=base["total_bytes"],
                save_path=save_path,
                message=name or "下载完成",
            )
        if status == "error":
            return RemoteStatus(
                **{**base, "speed_bps": 0},
                state="failed",
                error=error or "aria2 下载失败",
                message=redact_text(error or "aria2 下载失败")[:500],
            )
        if status == "removed":
            return RemoteStatus(**{**base, "speed_bps": 0}, state="cancelled", message="已移除")
        if status == "paused":
            return RemoteStatus(**{**base, "speed_bps": 0}, state="paused", message="已暂停")
        if status == "waiting":
            return RemoteStatus(**{**base, "speed_bps": 0}, state="queued", message="等待中")
        if status == "active":
            return RemoteStatus(**base, state="downloading", message="下载中")
        return RemoteStatus(
            remote_id=remote_id, state="unknown", message=f"未知 aria2 状态: {status or '(空)'}"
        )

    def poll(self, remote_ids: list[str]) -> list[RemoteStatus]:
        api = self._get_api()
        results: list[RemoteStatus] = []
        for remote_id in remote_ids:
            try:
                download = self._resolve(api, str(remote_id))
                results.append(self._status_from(str(remote_id), download))
            except Exception as exc:
                results.append(
                    RemoteStatus(
                        remote_id=str(remote_id),
                        state="unknown",
                        message=f"远端任务不可用: {redact_text(str(exc))[:200]}",
                    )
                )
        return results

    # ------------------------------------------------------------------ 控制

    @staticmethod
    def _check_operations(results: Any, action: str) -> None:
        if results is None:
            return
        for item in results:
            if isinstance(item, Exception):
                raise RuntimeError(f"aria2 {action}失败: {redact_text(str(item))[:300]}")

    def pause(self, remote_id: str) -> None:
        api = self._get_api()
        download = self._resolve(api, remote_id)
        results = api.pause([download.gid])
        self._check_operations(results, "暂停")

    def resume(self, remote_id: str) -> None:
        api = self._get_api()
        download = self._resolve(api, remote_id)
        results = api.resume([download.gid])
        self._check_operations(results, "继续")

    def remove(self, remote_id: str, *, delete_files: bool = False) -> None:
        api = self._get_api()
        download = self._resolve(api, remote_id)
        results = api.remove([download.gid], force=True, files=bool(delete_files), clean=True)
        self._check_operations(results, "删除")


__all__ = ["Aria2Backend"]
