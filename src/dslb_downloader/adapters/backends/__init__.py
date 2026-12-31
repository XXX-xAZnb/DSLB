"""下载后端适配器。"""
from __future__ import annotations

from .aria2 import Aria2Backend
from .aria2_local import LocalAria2, resolve_aria2c_path, start_local_aria2
from .bili23 import Bili23Backend, Bili23McpClient, prepare_bilibili_tasks, resolve_bili23_path
from .bilibili import BilibiliNativeBackend
from .bilibili_engine import engine_status as bilibili_engine_status
from .browser import BrowserDownloadBackend
from .native import NativeDownloadBackend, native_engine_status
from .ytdlp import YtDlpBackend, resolve_ytdlp_path

__all__ = [
    "Aria2Backend",
    "LocalAria2",
    "resolve_aria2c_path",
    "start_local_aria2",
    "Bili23Backend",
    "Bili23McpClient",
    "BilibiliNativeBackend",
    "BrowserDownloadBackend",
    "bilibili_engine_status",
    "NativeDownloadBackend",
    "native_engine_status",
    "prepare_bilibili_tasks",
    "resolve_bili23_path",
    "YtDlpBackend",
    "resolve_ytdlp_path",
]
