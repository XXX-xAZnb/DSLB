"""资源站内置浏览器的下载后端桥接。

真正的下载由 QtWebEngine 在 UI 线程完成（保留登录 Cookie/POST/blob/JS 行为），
本后端只把 QWebEngineDownloadRequest 的状态映射成现有队列的 RemoteStatus。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ...core.models import BackendHealth, DownloadTask, RemoteStatus, RemoteTask


class BrowserDownloadBackend:
    name = "browser"

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    def health(self) -> BackendHealth:
        return BackendHealth(backend=self.name, available=True, version="QtWebEngine")

    def add(self, task: DownloadTask, source_payload: dict[str, Any] | None = None) -> RemoteTask:
        raise RuntimeError("资源站浏览器下载不支持重试，请重新从资源站入口下载")

    def register(
        self,
        task_id: str,
        request: Any,
        task_dir: str | Path,
        file_name: str,
        *,
        mime_type: str = "",
    ) -> None:
        self._items[str(task_id)] = {
            "request": request,
            "task_dir": str(task_dir),
            "file_name": str(file_name),
            "mime_type": str(mime_type or ""),
            "last_time": time.monotonic(),
            "last_bytes": 0,
            "speed": 0,
        }

    def unregister(self, task_id: str) -> None:
        self._items.pop(str(task_id), None)

    @staticmethod
    def _state_name(request: Any) -> str:
        state = request.state()
        name = getattr(state, "name", None)
        if name:
            return str(name)
        return str(state).split(".")[-1]

    def poll(self, remote_ids: list[str]) -> list[RemoteStatus]:
        statuses: list[RemoteStatus] = []
        now = time.monotonic()
        for raw_id in remote_ids:
            rid = str(raw_id)
            item = self._items.get(rid)
            if item is None:
                statuses.append(
                    RemoteStatus(remote_id=rid, state="failed", error="浏览器下载会话已丢失，请重新下载")
                )
                continue
            request = item["request"]
            try:
                state_name = self._state_name(request)
                received = int(request.receivedBytes() or 0)
                total = int(request.totalBytes() or 0)
            except Exception as exc:  # noqa: BLE001
                statuses.append(
                    RemoteStatus(
                        remote_id=rid,
                        state="failed",
                        error=f"读取浏览器下载状态失败：{exc}",
                    )
                )
                continue
            if state_name in ("DownloadRequested", "DownloadInProgress"):
                elapsed = now - float(item["last_time"])
                if elapsed >= 0.25:
                    delta = max(0, received - int(item["last_bytes"]))
                    item["speed"] = int(delta / elapsed)
                    item["last_time"] = now
                    item["last_bytes"] = received
                progress = (received / total) if total > 0 else 0.0
                statuses.append(
                    RemoteStatus(
                        remote_id=rid,
                        state="downloading",
                        progress=min(max(progress, 0.0), 0.999),
                        speed_bps=int(item.get("speed") or 0),
                        downloaded_bytes=received,
                        total_bytes=total or None,
                        save_path=str(item["task_dir"]),
                        message="浏览器下载中",
                    )
                )
                continue
            if state_name == "DownloadCompleted":
                file_name = str(item["file_name"])
                extra = {
                    "native_task_id": rid,
                    "file_name": file_name,
                    "total_size": received,
                    "downloaded_size": received,
                    "completed_time": int(time.time()),
                    "backend": self.name,
                    "route": "browser",
                    "mime_type": str(item.get("mime_type") or ""),
                }
                statuses.append(
                    RemoteStatus(
                        remote_id=rid,
                        state="completed",
                        progress=1.0,
                        speed_bps=0,
                        downloaded_bytes=received,
                        total_bytes=received,
                        save_path=str(item["task_dir"]),
                        message="下载完成",
                        extra=extra,
                    )
                )
                continue
            if state_name == "DownloadCancelled":
                statuses.append(
                    RemoteStatus(remote_id=rid, state="cancelled", progress=0.0, message="已取消")
                )
                continue
            if state_name == "DownloadInterrupted":
                try:
                    reason = str(request.interruptReasonString() or request.interruptReason() or "浏览器下载中断")
                except Exception:  # noqa: BLE001
                    reason = "浏览器下载中断"
                statuses.append(
                    RemoteStatus(remote_id=rid, state="failed", error=reason, message=f"下载失败：{reason}")
                )
                continue
            statuses.append(
                RemoteStatus(remote_id=rid, state="failed", error=f"未知浏览器下载状态：{state_name}")
            )
        return statuses

    def pause(self, remote_id: str) -> None:
        item = self._items.get(str(remote_id))
        if item is not None:
            item["request"].pause()

    def resume(self, remote_id: str) -> None:
        item = self._items.get(str(remote_id))
        if item is not None:
            item["request"].resume()

    def remove(self, remote_id: str, delete_files: bool = False) -> None:
        rid = str(remote_id)
        item = self._items.pop(rid, None)
        if item is not None:
            try:
                item["request"].cancel()
            except Exception:  # noqa: BLE001
                pass
            if delete_files:
                try:
                    task_dir = Path(str(item["task_dir"]))
                    if task_dir.is_dir():
                        import shutil

                        shutil.rmtree(task_dir, ignore_errors=True)
                except Exception:  # noqa: BLE001
                    pass

    def close(self) -> None:
        for rid in list(self._items):
            self.remove(rid, delete_files=False)
        self._items.clear()


__all__ = ["BrowserDownloadBackend"]
