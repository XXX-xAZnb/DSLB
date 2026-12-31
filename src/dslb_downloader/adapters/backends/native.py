"""内置下载引擎：HTTP/HTTPS 直链、torrent/magnet、网页视频，全部进程内完成。

- 直链：requests 流式下载，Range 续传、Content-Disposition/URL 文件名、进度/速度、暂停/继续/取消。
- 种子/磁力：libtorrent 内嵌会话；完成后立即移除种子，不保种；默认关闭 LSD/UPnP/NAT-PMP。
- 网页视频/音频：进程内 yt-dlp 库提取信息 + 单流下载，PyAV 对分离的音频/视频流做流复制合流；
  不调用外部 aria2c / yt-dlp.exe / ffmpeg.exe。
"""

from __future__ import annotations

import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import unquote, urlparse

try:  # pragma: no cover - 依赖缺失由 engine_status/health 报告
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore[assignment]

try:  # pragma: no cover - 依赖缺失由 engine_status/health 报告
    import libtorrent as lt
except Exception:  # pragma: no cover
    lt = None  # type: ignore[assignment]

try:  # pragma: no cover
    import yt_dlp as _yt_dlp
except Exception:  # pragma: no cover
    _yt_dlp = None  # type: ignore[assignment]

try:  # pragma: no cover
    import av as _av
except Exception:  # pragma: no cover
    _av = None  # type: ignore[assignment]

from ...core.models import BackendHealth, DownloadTask, RemoteStatus, RemoteTask
from ...core.redact import redact_text
from . import bilibili_engine as media_engine

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 DSLB-Downloader/0.9"
)
_TORRENT_EXT = ".torrent"
MAX_TORRENT_BYTES = 20 * 1024 * 1024


def _read_capped_response(resp: Any, cap: int, label: str = "响应") -> bytes:
    """分块读取响应并限制总字节数，避免异常 .torrent/错误页整包撑爆内存。"""
    raw_length = str((getattr(resp, "headers", {}) or {}).get("Content-Length") or "").strip()
    if raw_length:
        try:
            length = int(raw_length)
        except ValueError:
            length = 0
        if length > cap:
            raise RuntimeError(f"{label}超过大小上限 {cap} 字节")
    chunks: list[bytes] = []
    total = 0
    iter_content = getattr(resp, "iter_content", None)
    if callable(iter_content):
        iterator = iter_content(chunk_size=64 * 1024)
    else:  # 极简替身响应没有 iter_content 时退回 read 分块
        iterator = iter(lambda: resp.read(64 * 1024), b"")
    for chunk in iterator:
        if not chunk:
            continue
        total += len(chunk)
        if total > cap:
            raise RuntimeError(f"{label}超过大小上限 {cap} 字节")
        chunks.append(chunk)
    return b"".join(chunks)


_HTML_TYPES = ("text/html", "application/xhtml+xml")
_MEDIA_EXTS = {
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".flv", ".ts", ".wmv",
    ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav",
}
_MIME_EXT = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-7z-compressed": ".7z",
    "application/x-rar-compressed": ".rar",
    "application/epub+zip": ".epub",
}


class _PauseRequested(Exception):
    pass


class _CancelRequested(Exception):
    pass


def native_engine_status() -> tuple[bool, str, str]:
    """返回内置引擎可用性、版本串与缺失原因。"""
    missing: list[str] = []
    if requests is None:
        missing.append("requests")
    if lt is None:
        missing.append("libtorrent")
    if _yt_dlp is None:
        missing.append("yt-dlp")
    if _av is None:
        missing.append("PyAV")
    if missing:
        return False, "", "缺少内置下载依赖：" + "、".join(missing)
    ytdlp_version = getattr(getattr(_yt_dlp, "version", None), "__version__", "unknown")
    av_version = getattr(_av, "__version__", "unknown")
    libtorrent_version = str(getattr(lt, "__version__", "unknown"))
    requests_version = str(getattr(requests, "__version__", "unknown"))
    return (
        True,
        f"requests {requests_version} / libtorrent {libtorrent_version} / yt-dlp {ytdlp_version} / PyAV {av_version}",
        "",
    )


# --------------------------------------------------------------------------- 纯函数


def parse_content_disposition(header: str | None) -> str:
    """从 Content-Disposition 解析文件名（优先 RFC 5987 filename*）。"""
    if not header:
        return ""
    m = re.search(r"filename\*\s*=\s*([^;]+)", header, re.I)
    if m:
        raw = m.group(1).strip().strip('"')
        parts = raw.split("'", 2)
        if len(parts) == 3:
            charset = parts[0] or "utf-8"
            try:
                return unquote(parts[2], encoding=charset, errors="replace").strip()
            except LookupError:
                return unquote(parts[2]).strip()
        return unquote(raw).strip()
    m = re.search(r'filename\s*=\s*"([^"]*)"', header, re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r"filename\s*=\s*([^;]+)", header, re.I)
    if m:
        return m.group(1).strip().strip('"')
    return ""


def filename_from_url(url: str) -> str:
    try:
        parsed = urlparse(str(url or ""))
        name = Path(unquote(parsed.path)).name
    except Exception:
        return ""
    return name.strip()


def finalize_download_filename(name: str, content_type: str) -> str:
    """按 Content-Type 修正下载文件名：EPUB 强制 .epub，缺后缀的已知 MIME 补后缀。"""
    clean = str(name or "")
    mime = str(content_type or "").split(";")[0].strip().lower()
    if mime == "application/epub+zip":
        base = re.sub(
            r"(?i)\.(?:epub3?|kf8|kindle)?\.?images?$", "", clean
        ).rstrip(".")
        base = base or "download"
        if not base.lower().endswith(".epub"):
            base += ".epub"
        return base
    if not Path(clean).suffix and mime in _MIME_EXT:
        return clean + _MIME_EXT[mime]
    return clean


def _looks_media_url(url: str) -> bool:
    try:
        path = urlparse(str(url or "")).path.lower()
    except Exception:
        return False
    return Path(path).suffix in _MEDIA_EXTS


def _is_magnet(url: str) -> bool:
    return str(url or "").strip().lower().startswith("magnet:")


def _is_torrent_source(url: str) -> bool:
    text = str(url or "").strip()
    if not text:
        return False
    if _is_magnet(text):
        return True
    try:
        parsed = urlparse(text)
    except Exception:
        return False
    if parsed.scheme in ("http", "https", "file"):
        return parsed.path.lower().endswith(_TORRENT_EXT)
    return Path(text).suffix.lower() == _TORRENT_EXT and Path(text).is_file()


def _torrent_runtime_detail(status: Any, started_monotonic: float) -> tuple[str, dict[str, Any]]:
    """把 libtorrent 状态转成下载页可读的 BT 说明与结构化细节（做种/对端/等待）。"""
    state_value = str(getattr(status, "state", "") or "")
    seeds = max(0, _to_int(getattr(status, "num_seeds", 0)) or 0)
    peers = max(0, _to_int(getattr(status, "num_peers", 0)) or 0)
    swarm_seeds = _to_int(getattr(status, "num_complete", None))
    swarm_peers = _to_int(getattr(status, "num_incomplete", None))
    total = _to_int(getattr(status, "total_wanted", 0)) or 0
    done = _to_int(getattr(status, "total_wanted_done", 0)) or 0
    speed = max(0, _to_int(getattr(status, "download_rate", 0)) or 0)
    waited = max(0, int(time.monotonic() - float(started_monotonic)))
    if "metadata" in state_value:
        message, waiting = "获取 BT 元数据…", True
    elif "check" in state_value or "allocat" in state_value:
        message, waiting = "校验/分配文件…", False
    elif total > 0 and done == 0 and speed == 0:
        message, waiting = "等待做种/连接对端", True
    elif done > 0 or speed > 0:
        message, waiting = "BT 下载中", False
    else:
        message, waiting = "连接 BT 网络…", True
    detail: dict[str, Any] = {
        "protocol": "bt",
        "state": state_value,
        "seeders": seeds,
        "peers": peers,
        "waiting": waiting,
        "waited_seconds": waited,
    }
    if swarm_seeds is not None and swarm_seeds >= 0:
        detail["swarm_seeders"] = swarm_seeds
    if swarm_peers is not None and swarm_peers >= 0:
        detail["swarm_peers"] = swarm_peers
    return message, detail


def _is_html_type(content_type: str) -> bool:
    return str(content_type or "").split(";")[0].strip().lower() in _HTML_TYPES


def _to_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _content_range_total(value: str | None) -> int | None:
    # bytes 100-199/1000
    m = re.search(r"/\s*(\d+)\s*$", str(value or ""))
    if not m:
        return None
    return _to_int(m.group(1))


def _content_range_start(value: str | None) -> int | None:
    m = re.match(r"\s*bytes\s+(\d+)-", str(value or ""), re.I)
    return _to_int(m.group(1)) if m else None


def _format_ext(fmt: dict[str, Any], default: str = "bin") -> str:
    ext = str(fmt.get("ext") or "").strip().lstrip(".").lower()
    return ext or default


def _fmt_size(fmt: dict[str, Any] | None, duration: float = 0.0) -> int:
    if not fmt:
        return 0
    for key in ("filesize", "filesize_approx"):
        value = _to_int(fmt.get(key))
        if value and value > 0:
            return value
    abr = fmt.get("tbr")
    if abr in (None, ""):
        abr = fmt.get("abr")
    try:
        rate = float(abr)
    except (TypeError, ValueError):
        rate = 0.0
    if rate > 0 and duration > 0:
        return int(rate * 1000 / 8 * duration)
    return 0


def _audio_label(fmt: dict[str, Any]) -> str:
    abr = fmt.get("abr")
    if abr in (None, ""):
        abr = fmt.get("tbr")
    try:
        value = float(abr)
    except (TypeError, ValueError):
        value = 0.0
    return f"{value:.0f}K" if value > 0 else ""


def select_media_formats(
    info: dict[str, Any],
    *,
    max_height: int = 1080,
    prefer_codec: str = "avc1",
) -> dict[str, Any]:
    """通用网页媒体格式选择：优先复用 B站 engine 的视频选择；无视频则降级选音频。"""
    formats = [f for f in (info.get("formats") or []) if isinstance(f, dict)]
    duration = float(info.get("duration") or 0.0)
    video_formats = [f for f in formats if media_engine._has_video(f)]
    audio_formats = [f for f in formats if media_engine._has_audio(f)]
    if video_formats:
        try:
            selected = media_engine.select_formats(
                info, max_height=max_height, prefer_codec=prefer_codec
            )
            if selected.get("audio"):
                selected["audio_quality"] = _audio_label(selected["audio"])
            selected["media_kind"] = "video"
            return selected
        except RuntimeError:
            pass
    if audio_formats:
        def key(fmt: dict[str, Any]):
            abr = fmt.get("abr") or fmt.get("tbr") or 0
            try:
                rate = float(abr)
            except (TypeError, ValueError):
                rate = 0.0
            ext = _format_ext(fmt, "")
            prefer_ext = 1 if ext in ("m4a", "mp3", "aac") else 0
            return (prefer_ext, rate, _fmt_size(fmt, duration))

        best = max(audio_formats, key=key)
        return {
            "media_kind": "audio",
            "kind": "audio",
            "video": None,
            "audio": best,
            "height": 0,
            "quality": "",
            "audio_quality": _audio_label(best),
            "video_codec": "",
            "estimated_bytes": _fmt_size(best, duration),
            "format_selector": str(best.get("format_id") or ""),
        }
    raise RuntimeError("未找到可下载的媒体流（视频或音频）")


def _read_expected_size(fmt: dict[str, Any], duration: float = 0.0) -> int:
    return _fmt_size(fmt, duration)


# --------------------------------------------------------------------------- 后端


class NativeDownloadBackend:
    name = "native"

    def __init__(
        self,
        *,
        download_dir: str | Path,
        http: Any = None,
        proxy: str = "",
        cookies_file: str = "",
        max_height: int = 1080,
        prefer_codec: str = "avc1",
        chunk_size: int = 128 * 1024,
        http_timeout: tuple[float, float] = (15.0, 45.0),
        torrent_session: Any = None,
        torrent_settings: dict[str, Any] | None = None,
        torrent_peers: list[tuple[str, int]] | None = None,
        headers_provider: Callable[[Any], Mapping[str, str]] | None = None,
    ):
        self.download_dir = Path(download_dir)
        self.http = http
        self.proxy = str(proxy or "").strip()
        self.cookies_file = str(cookies_file or "").strip()
        self.max_height = int(max_height)
        self.prefer_codec = str(prefer_codec or "avc1")
        self.chunk_size = max(1024, int(chunk_size))
        self.http_timeout = http_timeout
        self._torrent_session = torrent_session
        self._torrent_settings = dict(torrent_settings or {})
        self._torrent_peers = list(torrent_peers or [])
        self._headers_provider = headers_provider
        self._tasks: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._closed = False
        self._last_parse: dict[str, Any] | None = None

    # ------------------------------------------------------------------ health

    def health(self) -> BackendHealth:
        available, version, message = native_engine_status()
        return BackendHealth(
            backend=self.name,
            available=available,
            version=version,
            message=message,
            checked_at_ms=int(time.time() * 1000),
        )

    def _proxies(self) -> dict[str, str] | None:
        if not self.proxy:
            return None
        return {"http": self.proxy, "https": self.proxy}

    # ------------------------------------------------------------------ 状态辅助

    def _update(self, remote_id: str, state: dict[str, Any], **fields: Any) -> bool:
        with self._lock:
            if self._tasks.get(remote_id) is not state:
                return False
            state.update(fields)
            return True

    def _progress(
        self,
        remote_id: str,
        state: dict[str, Any],
        *,
        downloaded: int,
        total: int,
        speed: int = 0,
        message: str = "",
    ) -> None:
        progress = (downloaded / total) if total and total > 0 else 0.0
        progress = max(0.0, min(0.995, progress))
        self._update(
            remote_id,
            state,
            status="downloading",
            progress=progress,
            downloaded_bytes=int(downloaded),
            total_bytes=int(total or 0),
            speed_bps=int(speed or 0),
            message=message or "下载中",
        )

    # ------------------------------------------------------------------ add

    def _initial_route(self, url: str) -> str:
        if _is_magnet(url):
            return "torrent"
        if _is_torrent_source(url):
            parsed = urlparse(url)
            return "torrent_file" if parsed.scheme == "file" or Path(url).suffix.lower() == _TORRENT_EXT and Path(url).is_file() else "torrent_remote"
        return "auto"

    def add(self, task: DownloadTask, source_payload: dict[str, Any] | None = None) -> RemoteTask:
        remote_id = str(task.id)
        url = str(task.source_url or "").strip()
        if not url:
            raise ValueError("缺少下载链接")
        with self._lock:
            if self._closed:
                raise RuntimeError("下载引擎已关闭")
            existing = self._tasks.get(remote_id)
            if existing is not None and existing.get("thread") is not None and existing["thread"].is_alive():
                raise RuntimeError(f"任务 {remote_id} 已在内置引擎中运行")
            route = self._initial_route(url)
            state: dict[str, Any] = {
                "url": url,
                "title": str(task.title or "").strip(),
                "task_dir": str(self.download_dir / remote_id),
                "route": route,
                "status": "queued",
                "progress": 0.0,
                "speed_bps": 0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "error": "",
                "message": "排队中",
                "save_path": "",
                "result": None,
                "cancel_event": threading.Event(),
                "pause_requested": False,
                "thread": None,
            }
            if self._headers_provider is not None:
                try:
                    supplied = self._headers_provider(task) or {}
                    if isinstance(supplied, Mapping):
                        state["headers"] = {
                            str(k): str(v) for k, v in supplied.items() if v is not None
                        }
                except Exception:
                    state["headers"] = {}
            thread = threading.Thread(
                target=self._run, args=(remote_id, state), daemon=True, name=f"native-{remote_id}"
            )
            state["thread"] = thread
            self._tasks[remote_id] = state
            thread.start()
        return RemoteTask(remote_id=remote_id, raw={"backend": self.name, "url": url, "route": route})

    # ------------------------------------------------------------------ worker

    def _run(self, remote_id: str, state: dict[str, Any]) -> None:
        self._update(remote_id, state, status="parsing", message="准备下载…")
        try:
            route = state.get("route") or "auto"
            if route == "torrent":
                self._run_torrent(remote_id, state, state["url"])
            elif route == "torrent_file":
                source = state["url"]
                if source.startswith("file://"):
                    parsed = urlparse(source)
                    source = unquote(parsed.path)
                self._run_torrent(remote_id, state, source)
            elif route == "torrent_remote":
                self._run_torrent_remote(remote_id, state, state["url"])
            else:
                self._run_http_auto(remote_id, state)
        except _PauseRequested:
            self._update(remote_id, state, status="paused", speed_bps=0, message="已暂停")
        except _CancelRequested:
            self._update(remote_id, state, status="cancelled", speed_bps=0, message="已取消")
        except Exception as exc:  # noqa: BLE001 - 状态机要把异常转成 failed
            message = redact_text(str(exc) or exc.__class__.__name__)[:400]
            self._update(
                remote_id,
                state,
                status="failed",
                speed_bps=0,
                error=message,
                message=f"下载失败：{message}",
            )
        finally:
            # remove(delete_files=True) 对运行中的任务只登记删除，等线程离开写文件路径后再清目录。
            if state.get("delete_on_exit"):
                try:
                    self._delete_task_dir(remote_id)
                except Exception:
                    pass

    def _check_control(self, state: dict[str, Any]) -> None:
        if state.get("cancel_event") is not None and state["cancel_event"].is_set():
            raise _CancelRequested()
        if state.get("pause_requested"):
            raise _PauseRequested()

    # ------------------------------------------------------------------ HTTP

    def _run_http_auto(self, remote_id: str, state: dict[str, Any]) -> None:
        if requests is None:
            raise RuntimeError("缺少 requests（请安装项目依赖）")
        url = state["url"]
        task_dir = Path(state["task_dir"])
        task_dir.mkdir(parents=True, exist_ok=True)
        session = requests.Session()
        try:
            headers = {"User-Agent": _USER_AGENT, "Accept": "*/*"}
            custom_headers = state.get("headers")
            if isinstance(custom_headers, Mapping):
                headers.update({str(k): str(v) for k, v in custom_headers.items() if v is not None})
            part_path = state.get("part_path")
            resume_from = 0
            if part_path and Path(part_path).is_file():
                resume_from = Path(part_path).stat().st_size
            if resume_from > 0:
                headers["Range"] = f"bytes={resume_from}-"
            self._update(remote_id, state, route="auto", message="连接中…")
            resp = session.get(
                url,
                headers=headers,
                stream=True,
                proxies=self._proxies(),
                timeout=self.http_timeout,
                allow_redirects=True,
            )
            try:
                if resp.status_code == 416 and resume_from > 0 and not state.get("_range_retry"):
                    resp.close()
                    state["_range_retry"] = True
                    if part_path and Path(part_path).exists():
                        Path(part_path).unlink()
                    state["part_path"] = None
                    return self._run_http_auto(remote_id, state)
                resp.raise_for_status()
                content_type = str(resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if _is_html_type(content_type) and not _looks_media_url(resp.url or url):
                    resp.close()
                    return self._run_media(remote_id, state)
                cd_name = parse_content_disposition(resp.headers.get("Content-Disposition"))
                if content_type in ("application/x-bittorrent", "application/x-bt") or cd_name.lower().endswith(_TORRENT_EXT):
                    data = _read_capped_response(resp, MAX_TORRENT_BYTES, "种子文件")
                    resp.close()
                    torrent_path = task_dir / "source.torrent"
                    torrent_path.write_bytes(data)
                    return self._run_torrent(remote_id, state, str(torrent_path), cleanup_source=True)
                self._stream_http_response(remote_id, state, resp, resume_from)
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
        finally:
            session.close()

    def _stream_http_response(
        self, remote_id: str, state: dict[str, Any], resp: Any, resume_from: int
    ) -> None:
        task_dir = Path(state["task_dir"])
        content_type = str(resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        final_path_raw = state.get("final_path")
        if final_path_raw:
            final_path = Path(final_path_raw)
        else:
            name = parse_content_disposition(resp.headers.get("Content-Disposition"))
            name = name or filename_from_url(resp.url or state["url"])
            name = name or state.get("title") or "download"
            name = media_engine.safe_filename(name, fallback="download")
            name = finalize_download_filename(name, content_type)
            final_path = media_engine.unique_dest(task_dir, name)
            state["final_path"] = str(final_path)
        part_path = Path(str(final_path) + ".part")
        state["part_path"] = str(part_path)
        existing = part_path.stat().st_size if part_path.is_file() else 0
        if resp.status_code == 206:
            start = _content_range_start(resp.headers.get("Content-Range"))
            if start is not None and start != existing:
                if start == 0:
                    existing = 0
                    mode = "wb"
                else:
                    # 服务端返回了非预期区间，从头下载
                    existing = 0
                    state.pop("part_path", None)
                    mode = "wb"
            else:
                mode = "ab" if existing > 0 else "wb"
        else:
            # 200：服务端忽略 Range，只能从头写
            existing = 0
            mode = "wb"
        content_length = _to_int(resp.headers.get("Content-Length"))
        total = 0
        if resp.status_code == 206:
            cr_total = _content_range_total(resp.headers.get("Content-Range"))
            if cr_total:
                total = cr_total
            elif content_length is not None:
                total = existing + content_length
        elif content_length is not None:
            total = content_length
        self._progress(remote_id, state, downloaded=existing, total=total, speed=0, message="下载中")
        downloaded = existing
        last_time = time.monotonic()
        last_bytes = downloaded
        speed = 0
        with open(part_path, mode) as fh:
            for chunk in resp.iter_content(chunk_size=self.chunk_size):
                self._check_control(state)
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                elapsed = now - last_time
                if elapsed >= 0.2:
                    speed = int(max(0, (downloaded - last_bytes) / elapsed))
                    last_time = now
                    last_bytes = downloaded
                    self._progress(
                        remote_id, state, downloaded=downloaded, total=total, speed=speed, message="下载中"
                    )
        self._check_control(state)
        if not part_path.is_file():
            raise RuntimeError("下载未生成临时文件")
        final_size = part_path.stat().st_size
        if total and final_size < total:
            raise RuntimeError(f"HTTP 连接提前结束：已下载 {final_size}/{total} 字节")
        if final_path.exists():
            try:
                final_path.unlink()
            except OSError:
                pass
        part_path.replace(final_path)
        result = {
            "native_task_id": remote_id,
            "file_name": final_path.name,
            "total_size": final_size,
            "downloaded_size": final_size,
            "completed_time": int(time.time()),
            "backend": self.name,
            "route": "http",
            "mime_type": content_type,
        }
        self._update(
            remote_id,
            state,
            status="completed",
            progress=1.0,
            speed_bps=0,
            downloaded_bytes=final_size,
            total_bytes=final_size,
            error="",
            message="下载完成",
            save_path=str(task_dir),
            result=result,
        )

    # ------------------------------------------------------------------ 通用网页媒体

    def _stream_hook(
        self,
        remote_id: str,
        state: dict[str, Any],
        stream_name: str,
        weights: dict[str, int],
        collected: dict[str, int],
    ):
        def hook(data: dict[str, Any]) -> None:
            self._check_control(state)
            status = str(data.get("status") or "")
            if status == "downloading":
                total = _to_int(data.get("total_bytes")) or _to_int(data.get("total_bytes_estimate"))
                if total and total > 0:
                    weights[stream_name] = max(weights.get(stream_name, 0), total)
                got = _to_int(data.get("downloaded_bytes")) or 0
                collected[stream_name] = max(collected.get(stream_name, 0), got)
                total_weight = max(1, sum(weights.values()))
                progress = sum(min(collected.get(k, 0), weights.get(k, 0) or collected.get(k, 0)) for k in weights)
                self._progress(
                    remote_id,
                    state,
                    downloaded=progress,
                    total=total_weight,
                    speed=_to_int(data.get("speed")) or 0,
                    message="下载中",
                )
            elif status == "finished":
                downloaded = _to_int(data.get("downloaded_bytes")) or 0
                collected[stream_name] = max(collected.get(stream_name, 0), weights.get(stream_name, 0) or downloaded)
        return hook

    def _run_media(self, remote_id: str, state: dict[str, Any]) -> None:
        if _yt_dlp is None or _av is None:
            raise RuntimeError("缺少 yt-dlp / PyAV（请安装项目依赖）")
        url = state["url"]
        task_dir = Path(state["task_dir"])
        task_dir.mkdir(parents=True, exist_ok=True)
        self._update(remote_id, state, route="media", status="parsing", message="解析媒体信息…")
        info = media_engine.extract_with_ytdlp(
            url, proxy=self.proxy, cookies_file=self.cookies_file
        )
        duration = float(info.get("duration") or 0.0)
        selected = select_media_formats(
            info, max_height=self.max_height, prefer_codec=self.prefer_codec
        )
        info_title = str(info.get("title") or "").strip()
        title = state.get("title") or ""
        if not title or title == url:
            title = info_title or "video"
        safe_title = media_engine.safe_filename(title, fallback="video")
        media_kind = selected.get("media_kind") or "video"
        kind = selected.get("kind")
        weights: dict[str, int] = {}
        collected: dict[str, int] = {}

        if media_kind == "audio" or kind == "audio":
            fmt = selected["audio"]
            weights["audio"] = _read_expected_size(fmt, duration) or 1
            self._update(remote_id, state, status="downloading", message="下载音频中")
            media_engine.download_stream_with_ytdlp(
                url,
                str(fmt.get("format_id")),
                str(task_dir / "audio.%(ext)s"),
                proxy=self.proxy,
                cookies_file=self.cookies_file,
                progress_hooks=[self._stream_hook(remote_id, state, "audio", weights, collected)],
            )
            files = [p for p in task_dir.glob("audio.*") if p.is_file() and not p.name.endswith(".part")]
            if not files:
                raise RuntimeError("音频下载完成但未找到输出文件")
            source = files[0]
            ext = source.suffix or (".m4a")
            final = media_engine.unique_dest(task_dir, safe_title + ext)
            source.replace(final)
            size = final.stat().st_size
            result = {
                "native_task_id": remote_id,
                "file_name": final.name,
                "total_size": size,
                "downloaded_size": size,
                "completed_time": int(time.time()),
                "backend": self.name,
                "route": "media",
                "video_quality": "",
                "audio_quality": selected.get("audio_quality", ""),
                "video_codec": "",
            }
            self._update(
                remote_id,
                state,
                status="completed",
                progress=1.0,
                speed_bps=0,
                downloaded_bytes=size,
                total_bytes=size,
                error="",
                message="下载完成",
                save_path=str(task_dir),
                result=result,
            )
            return

        if kind == "separate":
            video_fmt = selected["video"]
            audio_fmt = selected["audio"]
            weights["video"] = _read_expected_size(video_fmt, duration) or 1
            weights["audio"] = _read_expected_size(audio_fmt, duration) or 1
            self._update(remote_id, state, status="downloading", message="下载视频流…")
            media_engine.download_stream_with_ytdlp(
                url,
                str(video_fmt.get("format_id")),
                str(task_dir / "video.%(ext)s"),
                proxy=self.proxy,
                cookies_file=self.cookies_file,
                progress_hooks=[self._stream_hook(remote_id, state, "video", weights, collected)],
            )
            self._update(remote_id, state, status="downloading", message="下载音频流…")
            media_engine.download_stream_with_ytdlp(
                url,
                str(audio_fmt.get("format_id")),
                str(task_dir / "audio.%(ext)s"),
                proxy=self.proxy,
                cookies_file=self.cookies_file,
                progress_hooks=[self._stream_hook(remote_id, state, "audio", weights, collected)],
            )
            videos = [p for p in task_dir.glob("video.*") if p.is_file() and not p.name.endswith(".part")]
            audios = [p for p in task_dir.glob("audio.*") if p.is_file() and not p.name.endswith(".part")]
            if not videos or not audios:
                raise RuntimeError("流下载完成但未找到视频/音频临时文件")
            self._update(remote_id, state, status="merging", message="合并音视频…")
            final = media_engine.unique_dest(task_dir, safe_title + ".mp4")
            media_engine.mux_media(videos[0], audios[0], final)
            for temp in (videos[0], audios[0]):
                try:
                    temp.unlink()
                except OSError:
                    pass
            size = final.stat().st_size
            result = {
                "native_task_id": remote_id,
                "file_name": final.name,
                "total_size": size,
                "downloaded_size": size,
                "completed_time": int(time.time()),
                "backend": self.name,
                "route": "media",
                "video_quality": selected.get("quality", ""),
                "audio_quality": selected.get("audio_quality", ""),
                "video_codec": selected.get("video_codec", ""),
            }
            self._update(
                remote_id,
                state,
                status="completed",
                progress=1.0,
                speed_bps=0,
                downloaded_bytes=size,
                total_bytes=size,
                error="",
                message="下载完成",
                save_path=str(task_dir),
                result=result,
            )
            return

        # combined：单文件已包含音视频，保留原扩展名，转封装交给原始文件
        fmt = selected["video"]
        ext = _format_ext(fmt, "mp4")
        weights["video"] = _read_expected_size(fmt, duration) or 1
        self._update(remote_id, state, status="downloading", message="下载媒体…")
        media_engine.download_stream_with_ytdlp(
            url,
            str(fmt.get("format_id")),
            str(task_dir / "combined.%(ext)s"),
            proxy=self.proxy,
            cookies_file=self.cookies_file,
            progress_hooks=[self._stream_hook(remote_id, state, "video", weights, collected)],
        )
        files = [p for p in task_dir.glob("combined.*") if p.is_file() and not p.name.endswith(".part")]
        if not files:
            raise RuntimeError("媒体下载完成但未找到输出文件")
        source = files[0]
        final = media_engine.unique_dest(task_dir, safe_title + (source.suffix or f".{ext}"))
        source.replace(final)
        size = final.stat().st_size
        result = {
            "native_task_id": remote_id,
            "file_name": final.name,
            "total_size": size,
            "downloaded_size": size,
            "completed_time": int(time.time()),
            "backend": self.name,
            "route": "media",
            "video_quality": selected.get("quality", ""),
            "audio_quality": selected.get("audio_quality", ""),
            "video_codec": selected.get("video_codec", ""),
        }
        self._update(
            remote_id,
            state,
            status="completed",
            progress=1.0,
            speed_bps=0,
            downloaded_bytes=size,
            total_bytes=size,
            error="",
            message="下载完成",
            save_path=str(task_dir),
            result=result,
        )

    # ------------------------------------------------------------------ Torrent

    def _ensure_torrent_session(self) -> Any:
        if lt is None:
            raise RuntimeError("缺少 libtorrent（请安装项目依赖）")
        if self._torrent_session is not None:
            return self._torrent_session
        settings: dict[str, Any] = {
            "listen_interfaces": "0.0.0.0:0",
            "enable_dht": True,
            "enable_lsd": False,
            "enable_upnp": False,
            "enable_natpmp": False,
            "allow_multiple_connections_per_ip": True,
            "user_agent": _USER_AGENT,
        }
        settings.update(self._torrent_settings)
        try:
            session = lt.session(settings)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"创建内嵌 BT 会话失败：{exc}") from exc
        if settings.get("enable_dht", True):
            for host, port in (
                ("router.bittorrent.com", 6881),
                ("router.utorrent.com", 6881),
                ("dht.transmissionbt.com", 6881),
            ):
                try:
                    session.add_dht_router(host, port)
                except Exception:
                    pass
        self._torrent_session = session
        return session

    def _make_torrent_params(self, source: str, task_dir: Path) -> Any:
        if lt is None:  # pragma: no cover
            raise RuntimeError("缺少 libtorrent（请安装项目依赖）")
        text = str(source or "").strip()
        if text.lower().startswith("magnet:"):
            params = lt.parse_magnet_uri(text)
        else:
            params = lt.add_torrent_params()
            params.ti = lt.torrent_info(text)
        params.save_path = str(task_dir)
        flags = getattr(params, "flags", None)
        if flags is not None and hasattr(lt, "torrent_flags"):
            try:
                params.flags = flags & ~lt.torrent_flags.auto_managed
                params.flags = params.flags & ~lt.torrent_flags.paused
            except Exception:
                pass
        if self._torrent_peers:
            params.peers = list(self._torrent_peers)
        return params

    def _run_torrent_remote(self, remote_id: str, state: dict[str, Any], url: str) -> None:
        if requests is None:
            raise RuntimeError("缺少 requests（请安装项目依赖）")
        task_dir = Path(state["task_dir"])
        task_dir.mkdir(parents=True, exist_ok=True)
        self._update(remote_id, state, route="torrent", status="downloading", message="下载种子文件…")
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": _USER_AGENT},
                proxies=self._proxies(),
                timeout=self.http_timeout,
                allow_redirects=True,
                stream=True,
            )
            try:
                resp.raise_for_status()
                data = _read_capped_response(resp, MAX_TORRENT_BYTES, "种子文件")
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"下载种子文件失败：{exc}") from exc
        if not data:
            raise RuntimeError("种子文件为空")
        torrent_path = task_dir / "source.torrent"
        torrent_path.write_bytes(data)
        self._run_torrent(remote_id, state, str(torrent_path), cleanup_source=True)

    def _run_torrent(
        self,
        remote_id: str,
        state: dict[str, Any],
        source: str,
        *,
        cleanup_source: bool = False,
    ) -> None:
        if lt is None:
            raise RuntimeError("缺少 libtorrent（请安装项目依赖）")
        task_dir = Path(state["task_dir"])
        task_dir.mkdir(parents=True, exist_ok=True)
        session = self._ensure_torrent_session()
        handle = None
        try:
            self._update(remote_id, state, route="torrent", status="downloading", message="连接 BT 网络…")
            params = self._make_torrent_params(source, task_dir)
            handle = session.add_torrent(params)
            try:
                session.resume_torrent(handle)
            except Exception:
                pass
            run_started = time.monotonic()
            last_dht_announce = -1.0e9
            dht_enabled = bool(self._torrent_settings.get("enable_dht", True))
            while True:
                self._check_control(state)
                status = handle.status()
                progress = float(getattr(status, "progress", 0.0) or 0.0)
                total = _to_int(getattr(status, "total_wanted", 0)) or 0
                done = _to_int(getattr(status, "total_wanted_done", 0)) or 0
                speed = _to_int(getattr(status, "download_rate", 0)) or 0
                state_value = str(getattr(status, "state", "") or "")
                is_seeding = bool(getattr(status, "is_seeding", False))
                # 必须等 libtorrent 进入 seeding（所有 piece 已校验且写盘），
                # 仅 progress≈1.0 时文件仍可能处于落盘/校验阶段。
                if is_seeding:
                    break
                # DHT 未就绪时 add_torrent 不会立刻为种子执行 DHT 查找/宣告（实测 dht_torrents 保持 0，
                # magnet 永远停在“获取 BT 元数据”、0 对端）；等 DHT 节点 bootstrap 后周期性主动宣告，
                # 直到拿到元数据/找到对端。tracker 被墙/不可达时这是 magnet 能启动的关键。
                now_mono = time.monotonic()
                if dht_enabled and now_mono - last_dht_announce >= 4.0:
                    no_peers = int(getattr(status, "num_peers", 0) or 0) == 0 and int(
                        getattr(status, "num_seeds", 0) or 0
                    ) == 0
                    if not bool(getattr(status, "has_metadata", True)) or no_peers:
                        last_dht_announce = now_mono
                        try:
                            handle.force_dht_announce()
                        except Exception:
                            pass
                message, detail = _torrent_runtime_detail(status, run_started)
                if total > 0:
                    self._progress(
                        remote_id,
                        state,
                        downloaded=done,
                        total=total,
                        speed=speed,
                        message=message,
                    )
                    self._update(remote_id, state, bt_status=detail)
                    if progress > 0:
                        self._update(remote_id, state, progress=min(0.995, max(progress, 0.0)))
                else:
                    self._update(
                        remote_id,
                        state,
                        status="downloading",
                        progress=min(0.995, max(progress, 0.0)),
                        speed_bps=speed,
                        message=message,
                        bt_status=detail,
                    )
                time.sleep(0.15)
            try:
                handle.flush_cache()
            except Exception:
                pass
            time.sleep(0.15)
            # 完成：先移除种子停止做种，再整理结果
            try:
                session.remove_torrent(handle)
            except Exception:
                pass
            handle = None
            if cleanup_source:
                src = Path(source)
                try:
                    if src.is_file() and src.parent == task_dir:
                        src.unlink()
                except OSError:
                    pass
            files = [
                p for p in task_dir.rglob("*")
                if p.is_file() and not p.name.endswith(".part") and p.name != "source.torrent"
            ]
            if not files:
                raise RuntimeError("BT 下载完成但未找到输出文件")
            largest = max(files, key=lambda p: p.stat().st_size)
            total_size = sum(p.stat().st_size for p in files)
            rel_name = largest.relative_to(task_dir).as_posix()
            result = {
                "native_task_id": remote_id,
                "file_name": rel_name,
                "total_size": total_size,
                "downloaded_size": total_size,
                "completed_time": int(time.time()),
                "backend": self.name,
                "route": "torrent",
                "video_quality": "",
                "audio_quality": "",
                "video_codec": "",
            }
            self._update(
                remote_id,
                state,
                status="completed",
                progress=1.0,
                speed_bps=0,
                downloaded_bytes=total_size,
                total_bytes=total_size,
                error="",
                message="下载完成",
                save_path=str(task_dir),
                result=result,
                bt_status={},
            )
        finally:
            if handle is not None:
                try:
                    session.remove_torrent(handle)
                except Exception:
                    pass

    # ------------------------------------------------------------------ 控制面

    def poll(self, remote_ids: list[str]) -> list[RemoteStatus]:
        out: list[RemoteStatus] = []
        with self._lock:
            for rid in remote_ids:
                state = self._tasks.get(rid)
                if state is None:
                    out.append(RemoteStatus(remote_id=rid, state="unknown", message="任务不存在"))
                    continue
                status = str(state.get("status") or "queued")
                if status in ("queued", "parsing", "downloading", "merging"):
                    mapped = "downloading"
                else:
                    mapped = status
                extra: dict[str, Any] = {}
                if status == "completed" and isinstance(state.get("result"), dict):
                    extra = dict(state["result"])
                out.append(
                    RemoteStatus(
                        remote_id=rid,
                        state=mapped,
                        progress=float(state.get("progress") or 0.0),
                        speed_bps=int(state.get("speed_bps") or 0),
                        downloaded_bytes=int(state.get("downloaded_bytes") or 0),
                        total_bytes=int(state.get("total_bytes") or 0),
                        save_path=str(state.get("save_path") or ""),
                        message=str(state.get("message") or ""),
                        error=str(state.get("error") or ""),
                        extra=extra,
                        detail=dict(state.get("bt_status") or {})
                        if isinstance(state.get("bt_status"), dict)
                        else {},
                    )
                )
        return out

    def pause(self, remote_id: str) -> None:
        with self._lock:
            state = self._tasks.get(remote_id)
            if state is None:
                raise RuntimeError(f"未知任务：{remote_id}")
            if state.get("status") in ("completed", "failed", "cancelled", "paused"):
                return
            state["pause_requested"] = True

    def resume(self, remote_id: str) -> None:
        with self._lock:
            state = self._tasks.get(remote_id)
            if state is None:
                raise RuntimeError(f"未知任务：{remote_id}")
            if state.get("status") != "paused":
                return
            state["pause_requested"] = False
            state["cancel_event"] = threading.Event()
            state["status"] = "queued"
            state["error"] = ""
            state["message"] = "继续下载…"
            thread = threading.Thread(
                target=self._run, args=(remote_id, state), daemon=True, name=f"native-{remote_id}"
            )
            state["thread"] = thread
            thread.start()

    def remove(self, remote_id: str, *, delete_files: bool = False) -> bool:
        """请求取消并立即返回；运行中的线程退出后再删除暂存目录。

        返回 True 表示 delete_files 的清理已交给 worker 线程收尾（调用方不要再删 staging）。
        旧实现在这里 join(5s) 会卡住 UI，也会在删除记录时与写入线程抢同一目录。
        """
        with self._lock:
            state = self._tasks.pop(remote_id, None)
        if state is None:
            return False
        try:
            state["cancel_event"].set()
        except Exception:
            pass
        state["pause_requested"] = False
        thread = state.get("thread")
        if delete_files:
            if thread is not None and thread.is_alive():
                state["delete_on_exit"] = True
                return True
            try:
                self._delete_task_dir(remote_id)
            except Exception:
                pass
        return False

    def _delete_task_dir(self, remote_id: str) -> None:
        root = self.download_dir.resolve()
        target = (root / str(remote_id)).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return
        if target == root or target.parent != root:
            return
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            items = list(self._tasks.items())
            self._tasks.clear()
        for _rid, state in items:
            try:
                state["cancel_event"].set()
            except Exception:
                pass
            state["pause_requested"] = False
        # 不 join：退出路径在 UI 线程，阻塞等待会卡窗口；下载线程是 daemon，
        # 收到取消后自行退出，半成品 .part 保留供下次续传。
        session = self._torrent_session
        self._torrent_session = None
        if session is not None and lt is not None:
            try:
                for handle in session.get_torrents():
                    try:
                        session.remove_torrent(handle)
                    except Exception:
                        pass
            except Exception:
                pass

    def __enter__(self) -> "NativeDownloadBackend":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
