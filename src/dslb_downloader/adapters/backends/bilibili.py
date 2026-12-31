"""B站进程内原生后端（0.8.0 阶段 1）：yt-dlp 库 + Bilibili 公开 API + PyAV。

- B站视频/番剧在同一个 Python 进程内完成解析、单流下载与音视频合流，不调用 Bili23、
  不启动 yt-dlp/ffmpeg 子进程，也不再依赖任何外部桌面程序；
- 保留与队列兼容的后端接口：health / parse_url / get_episodes / add / poll / pause /
  resume / remove / close；任务完成后产物位于 `<download_dir>/<task.id>/<标题>.mp4`，
  并把实际画质、音质、编码、大小回传为 `RemoteStatus.extra`（队列写入 download_result）；
- `prepare_bilibili_tasks` 生成带完整 `video_info` 的待建任务规格：番剧每集一条、视频多 P
  每 P 一条、单视频一条；核心字段与 0.7.0 保持兼容，额外提供 `bili_episode_url` 以便原生后端
  直接定位目标，不再重复调用 Bili23 的全局解析列表。
"""
from __future__ import annotations

import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from ...core.http import HttpClient
from ...core.models import BackendHealth, DownloadTask, RemoteStatus, RemoteTask
from ...core.redact import redact_text
from ..sources.bilibili import _to_int, fetch_video_detail
from .bilibili_engine import (
    BILI_REFERER,
    VIEW_URL,
    available_from_info,
    download_stream_with_ytdlp,
    engine_status,
    episodes_from_pgc,
    extract_with_ytdlp,
    fetch_pgc_season,
    mux_media,
    remux_audio,
    safe_filename,
    season_meta_from_pgc,
    select_formats,
)

_BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_EP_RE = re.compile(r"/bangumi/play/ep(\d+)", re.IGNORECASE)
_SS_RE = re.compile(r"/bangumi/play/ss(\d+)", re.IGNORECASE)
_AV_RE = re.compile(r"/video/av(\d+)", re.IGNORECASE)
_PAGE_RE = re.compile(r"[?&]p=(\d+)")
_ACTIVE_STATUSES = {"queued", "parsing", "downloading", "merging"}


class _PauseRequested(Exception):
    """内部：进度钩子收到暂停请求。"""


class _CancelRequested(Exception):
    """内部：进度钩子收到取消请求。"""


def _expected_size(fmt: dict[str, Any] | None, duration: float) -> int:
    if not isinstance(fmt, dict):
        return 0
    size = _to_int(fmt.get("filesize")) or _to_int(fmt.get("filesize_approx")) or 0
    if size:
        return size
    tbr = float(fmt.get("tbr") or 0)
    if tbr > 0 and duration > 0:
        return int(tbr * 1000.0 / 8.0 * duration)
    return 0


class BilibiliNativeBackend:
    """B站原生后端（backend id = "bilibili"）。"""

    name = "bilibili"

    def __init__(
        self,
        *,
        download_dir: str | Path,
        http: HttpClient | None = None,
        proxy: str = "",
        cookies_file: str = "",
        max_height: int = 1080,
        prefer_codec: str = "avc1",
        now_ms: Any = None,
    ):
        self.download_dir = Path(download_dir)
        self.proxy = str(proxy or "").strip()
        self.http = http or HttpClient(proxy=self.proxy, timeout=45)
        self.cookies_file = str(cookies_file or "").strip()
        self.max_height = max(1, int(max_height))
        self.prefer_codec = str(prefer_codec or "avc1")
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.RLock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._last_parse: dict[str, Any] | None = None
        self._closed = False

    # ------------------------------------------------------------------ 健康与解析

    def health(self) -> BackendHealth:
        available, version, message = engine_status()
        return BackendHealth(
            backend=self.name,
            available=available,
            version=version,
            message=message,
            checked_at_ms=int(self._now()),
        )

    def _extract(self, url: str) -> dict[str, Any]:
        return extract_with_ytdlp(url, proxy=self.proxy, cookies_file=self.cookies_file)

    def _download_stream(
        self,
        url: str,
        format_id: str,
        outtmpl: str,
        *,
        progress_hooks: list[Any] | None = None,
    ) -> dict[str, Any]:
        return download_stream_with_ytdlp(
            url,
            format_id,
            outtmpl,
            proxy=self.proxy,
            cookies_file=self.cookies_file,
            progress_hooks=progress_hooks,
        )

    def _probe_available(self, url: str) -> dict[str, list[str]]:
        try:
            info = self._extract(url)
            return available_from_info(info)
        except Exception:  # noqa: BLE001 - 可用清单探测失败不阻塞建任务
            return {"video_quality": [], "audio_quality": [], "video_codec": []}

    def parse_url(self, url: str, limit: int = 100) -> dict[str, Any]:
        source = str(url or "").strip()
        if not source:
            raise ValueError("URL 不能为空")
        if "/bangumi/play/" in source or "/bangumi/" in source:
            sc = self._parse_bangumi(source, limit)
        else:
            sc = self._parse_video(source, limit)
        with self._lock:
            self._last_parse = dict(sc)
        return sc

    def get_episodes(self, limit: int = 100) -> dict[str, Any]:
        with self._lock:
            last = dict(self._last_parse or {})
        episodes = list(last.get("episodes") or [])[: max(1, int(limit))]
        return {**last, "episodes": episodes, "returned": len(episodes)}

    def _parse_bangumi(self, source: str, limit: int) -> dict[str, Any]:
        ep_match = _EP_RE.search(source)
        ss_match = _SS_RE.search(source)
        if ep_match:
            result = fetch_pgc_season(self.http, ep_id=ep_match.group(1))
        elif ss_match:
            result = fetch_pgc_season(self.http, season_id=ss_match.group(1))
        else:
            raise RuntimeError("无法识别 B站番剧链接（支持 /bangumi/play/ss<id> 或 /ep<id>）")
        all_eps = episodes_from_pgc(result)
        if not all_eps:
            raise RuntimeError("B站番剧没有可下载的剧集（可能未开播、地区受限或需要登录）")
        season = season_meta_from_pgc(result, all_eps)
        target = ""
        if ep_match:
            target = ep_match.group(1)
            selected = [ep for ep in all_eps if str(ep.get("episode_id")) == target]
            if not selected:
                raise RuntimeError(f"B站番剧列表中未找到剧集 ep{target}")
            episodes = selected
        else:
            episodes = all_eps
        episodes = episodes[: max(1, int(limit))]
        available = self._probe_available(str(episodes[0].get("url") or source))
        return {
            "category": "ANIME",
            "total": len(episodes),
            "returned": len(episodes),
            "episodes": episodes,
            "link_target_episode_id": target or str(episodes[0].get("episode_id") or ""),
            "available": available,
            "season": season,
            "media_info_source": "bilibili-pgc+yt-dlp",
        }

    def _resolve_video_bvid(self, source: str) -> str:
        bv_match = _BV_RE.search(source)
        if bv_match:
            return bv_match.group(1)
        av_match = _AV_RE.search(source)
        if av_match:
            try:
                payload = self.http.get(
                    f"{VIEW_URL}?aid={av_match.group(1)}", headers={"Referer": BILI_REFERER}
                ).json()
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"获取 B站视频信息失败（av{av_match.group(1)}）: {exc}") from exc
            data = payload.get("data") if isinstance(payload, dict) else {}
            bvid = str((data or {}).get("bvid") or "") if isinstance(data, dict) else ""
            if bvid:
                return bvid
            raise RuntimeError(f"获取 B站视频信息失败（av{av_match.group(1)}）: 未返回 bvid")
        raise RuntimeError("无法识别 B站链接（支持 /video/BV…、/video/av…、/bangumi/play/ss… 或 ep…）")

    def _parse_video(self, source: str, limit: int) -> dict[str, Any]:
        bvid = self._resolve_video_bvid(source)
        detail = fetch_video_detail(self.http, bvid)
        pages = [p for p in (detail.get("pages") or []) if isinstance(p, dict)]
        if not pages:
            pages = [
                {
                    "page": 1,
                    "part": detail.get("title") or "",
                    "cid": detail.get("cid"),
                    "duration": detail.get("duration_seconds"),
                }
            ]
        episodes: list[dict[str, Any]] = []
        for index, page in enumerate(pages):
            page_no = _to_int(page.get("page")) or index + 1
            part = str(page.get("part") or detail.get("title") or "").strip()
            episodes.append(
                {
                    "episode_id": str(page_no),
                    "title": f"P{page_no} {part}" if len(pages) > 1 else part,
                    "number": page_no,
                    "duration": _to_int(page.get("duration")) or detail.get("duration_seconds"),
                    "bvid": bvid,
                    "badge": "",
                    "url": f"https://www.bilibili.com/video/{bvid}?p={page_no}",
                    "cid": page.get("cid"),
                    "cover_url": detail.get("cover_url", ""),
                }
            )
        episodes = episodes[: max(1, int(limit))]
        page_match = _PAGE_RE.search(source)
        target = str(_to_int(page_match.group(1)) or 1) if page_match else ""
        available = self._probe_available(str(episodes[0]["url"]))
        return {
            "category": "USER_UPLOADS",
            "total": len(episodes),
            "returned": len(episodes),
            "episodes": episodes,
            "link_target_episode_id": target or str(episodes[0]["episode_id"]),
            "available": available,
            "season": None,
            "media_info_source": "bilibili-view+yt-dlp",
        }

    # ------------------------------------------------------------------ 任务选择

    @staticmethod
    def _select_episode(
        episodes: list[dict[str, Any]],
        target_episode_id: str,
        target_bvid: str,
        link_target: str = "",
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
            if len(matches) > 1 and target_episode_id:
                found = next(
                    (ep for ep in matches if str(ep.get("episode_id")) == target_episode_id), None
                )
                if found is not None:
                    return found
        if link_target:
            found = next(
                (ep for ep in episodes if str(ep.get("episode_id")) == str(link_target)), None
            )
            if found is not None:
                return found
        if len(episodes) == 1:
            return episodes[0]
        raise RuntimeError(
            f"无法确定要下载的剧集/分P（B站解析到 {len(episodes)} 项）；请从搜索结果选择具体视频或剧集"
        )

    def _episode_url_for_task(self, task: DownloadTask) -> str:
        meta = task.meta if isinstance(task.meta, dict) else {}
        info = meta.get("video_info") if isinstance(meta.get("video_info"), dict) else {}
        direct = str(meta.get("bili_episode_url") or info.get("episode_url") or "").strip()
        if direct:
            return direct
        ep_id = str(meta.get("bili_episode_id") or info.get("episode_id") or "").strip()
        bvid = str(meta.get("bili_bvid") or info.get("bvid") or "").strip()
        btype = str(meta.get("bili_type") or info.get("bili_type") or "").strip().lower()
        # 新任务 meta 带 bili_episode_url；以下为迁移兼容（旧 0.7.0 任务/手工构造）
        if btype == "bangumi" and ep_id.isdigit() and int(ep_id) >= 1000:
            return f"https://www.bilibili.com/bangumi/play/ep{ep_id}"
        if btype == "video" and bvid:
            page = _to_int(info.get("page")) or _to_int(ep_id) or 1
            return f"https://www.bilibili.com/video/{bvid}?p={page}"
        if bvid and btype != "bangumi":
            return f"https://www.bilibili.com/video/{bvid}"
        source = str(task.source_url or "").strip()
        if not source:
            raise RuntimeError("任务没有 B站链接")
        sc = self.parse_url(source, limit=500)
        episodes = [ep for ep in (sc.get("episodes") or []) if isinstance(ep, dict)]
        if not episodes:
            raise RuntimeError("B站未解析到可下载的剧集")
        ep = self._select_episode(episodes, ep_id, bvid, str(sc.get("link_target_episode_id") or ""))
        url = str(ep.get("url") or "").strip()
        if not url:
            raise RuntimeError("B站选中剧集缺少下载地址")
        return url

    # ------------------------------------------------------------------ 状态与下载

    def _set_state(self, remote_id: str, state: dict[str, Any], **changes: Any) -> None:
        with self._lock:
            if self._tasks.get(remote_id) is state:
                state.update(changes)

    @staticmethod
    def _check_abort(state: dict[str, Any]) -> None:
        if state["cancel_event"].is_set():
            raise _CancelRequested()
        if state.get("pause_requested"):
            raise _PauseRequested()

    @staticmethod
    def _pick_stream_file(task_dir: Path, prefix: str) -> Path | None:
        files = [
            p
            for p in task_dir.glob(f"{prefix}.*")
            if p.is_file() and not p.name.endswith((".part", ".ytdl", ".partial"))
        ]
        if not files:
            return None
        return max(files, key=lambda p: p.stat().st_size)

    def add(self, task: DownloadTask, source_payload: Any = None) -> RemoteTask:
        if self._closed:
            raise RuntimeError("B站原生后端已关闭")
        remote_id = str(task.id)
        episode_url = self._episode_url_for_task(task)
        if not episode_url:
            raise RuntimeError("未找到可下载的 B站剧集地址")
        task_dir = self.download_dir / remote_id
        meta = task.meta if isinstance(task.meta, dict) else {}
        state: dict[str, Any] = {
            "remote_id": remote_id,
            "task_id": str(task.id),
            "task_dir": task_dir,
            "url": episode_url,
            "title": str(task.title or "video"),
            "status": "queued",
            "message": "排队中",
            "progress": 0.0,
            "speed_bps": 0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "error": "",
            "save_path": "",
            "result": None,
            "audio_only": bool(meta.get("bili_audio_only")),
            "max_height": _to_int(meta.get("bili_max_height")) or self.max_height,
            "audio_quality": str(meta.get("bili_audio_quality") or "").strip(),
            "cancel_event": threading.Event(),
            "pause_requested": False,
            "thread": None,
        }
        with self._lock:
            old = self._tasks.get(remote_id)
            if old is not None:
                old["cancel_event"].set()
            thread = threading.Thread(
                target=self._run,
                args=(remote_id, state),
                daemon=True,
                name=f"bilibili-{remote_id}",
            )
            state["thread"] = thread
            self._tasks[remote_id] = state
            thread.start()
        return RemoteTask(
            remote_id=remote_id,
            raw={"backend": self.name, "url": episode_url, "title": state["title"]},
        )

    def _run(self, remote_id: str, state: dict[str, Any]) -> None:
        def update(**changes: Any) -> None:
            self._set_state(remote_id, state, **changes)

        try:
            update(status="parsing", message="解析中", progress=0.0, speed_bps=0, error="")
            self._check_abort(state)
            info = self._extract(str(state["url"]))
            self._check_abort(state)
            selection = select_formats(
                info,
                max_height=int(state.get("max_height") or self.max_height),
                prefer_codec=self.prefer_codec,
                audio_only=bool(state.get("audio_only")),
                audio_quality=str(state.get("audio_quality") or ""),
            )
            task_dir = Path(state["task_dir"])
            task_dir.mkdir(parents=True, exist_ok=True)
            duration = float(info.get("duration") or 0)
            vfmt = selection.get("video") or {}
            afmt = selection.get("audio") or None
            kind = str(selection.get("kind") or "separate")
            audio_kind = kind in ("audio_only", "audio_from_combined")
            if kind == "separate" and afmt is not None:
                weights = [
                    _expected_size(vfmt, duration) or 1,
                    _expected_size(afmt, duration) or 1,
                ]
            elif kind == "audio_only":
                weights = [_expected_size(afmt, duration) or 1]
            else:
                weights = [_expected_size(vfmt, duration) or 1]
            total_weight = max(1, sum(weights))
            estimated_total = int(selection.get("estimated_bytes") or 0)
            update(
                status="downloading",
                message="下载中",
                progress=0.0,
                speed_bps=0,
                total_bytes=estimated_total,
            )

            def make_hook(weight: int, prior_weight: int):
                def hook(data: dict[str, Any]) -> None:
                    self._check_abort(state)
                    if data.get("status") == "downloading":
                        downloaded = _to_int(data.get("downloaded_bytes")) or 0
                        stream_total = (
                            _to_int(data.get("total_bytes") or data.get("total_bytes_estimate"))
                            or weight
                        )
                        frac = min(max(downloaded / max(1, stream_total), 0.0), 1.0)
                        overall = min(
                            max((prior_weight + frac * weight) / total_weight * 0.99, 0.0),
                            0.995,
                        )
                        update(
                            progress=overall,
                            speed_bps=_to_int(data.get("speed")) or 0,
                            message=f"下载中 {overall * 100:.0f}%",
                        )
                return hook

            prior_weight = 0
            if kind == "separate":
                self._download_stream(
                    str(state["url"]),
                    str(vfmt.get("format_id") or ""),
                    str(task_dir / "video.%(ext)s"),
                    progress_hooks=[make_hook(weights[0], prior_weight)],
                )
                prior_weight += weights[0]
                self._check_abort(state)
                if afmt is not None:
                    self._download_stream(
                        str(state["url"]),
                        str(afmt.get("format_id") or ""),
                        str(task_dir / "audio.%(ext)s"),
                        progress_hooks=[make_hook(weights[1], prior_weight)],
                    )
            elif kind == "audio_only":
                self._download_stream(
                    str(state["url"]),
                    str(afmt.get("format_id") or ""),
                    str(task_dir / "audio.%(ext)s"),
                    progress_hooks=[make_hook(weights[0], prior_weight)],
                )
            else:
                self._download_stream(
                    str(state["url"]),
                    str(vfmt.get("format_id") or ""),
                    str(task_dir / "combined.%(ext)s"),
                    progress_hooks=[make_hook(weights[0], prior_weight)],
                )
            self._check_abort(state)
            update(
                status="merging",
                message="整理音源" if audio_kind else "合并音视频",
                progress=0.99,
                speed_bps=0,
            )
            suffix = ".m4a" if audio_kind else ".mp4"
            final_name = f"{safe_filename(str(state.get('title') or 'video'))}{suffix}"
            final_path = task_dir / final_name
            if audio_kind:
                stream_prefix = "audio" if kind == "audio_only" else "combined"
                source_file = self._pick_stream_file(task_dir, stream_prefix)
                if source_file is None:
                    raise RuntimeError("音源下载完成但未找到临时文件")
                remux_audio(source_file, final_path)
            elif kind == "separate":
                video_file = self._pick_stream_file(task_dir, "video")
                audio_file = self._pick_stream_file(task_dir, "audio")
                if video_file is None:
                    raise RuntimeError("视频流下载完成但未找到视频临时文件")
                if afmt is not None and audio_file is None:
                    raise RuntimeError("音频流下载完成但未找到音频临时文件")
                mux_media(video_file, audio_file, final_path)
            else:
                combined_file = self._pick_stream_file(task_dir, "combined")
                if combined_file is None:
                    raise RuntimeError("视频下载完成但未找到临时文件")
                mux_media(combined_file, None, final_path)
            if not final_path.is_file() or final_path.stat().st_size <= 0:
                raise RuntimeError("生成的音源文件为空" if audio_kind else "合并后的视频文件为空")
            for prefix in ("video", "audio", "combined"):
                for extra_file in task_dir.glob(f"{prefix}.*"):
                    if extra_file.is_file() and extra_file.name != final_path.name:
                        try:
                            extra_file.unlink()
                        except OSError:
                            pass
            size = final_path.stat().st_size
            result = {
                "native_task_id": remote_id,
                "file_name": final_path.name,
                "video_quality": "" if audio_kind else str(selection.get("quality") or ""),
                "audio_quality": str(selection.get("audio_quality") or ""),
                "video_codec": "" if audio_kind else str(selection.get("video_codec") or ""),
                "audio_only": bool(audio_kind),
                "total_size": size,
                "downloaded_size": size,
                "completed_time": int(time.time()),
                "backend": self.name,
            }
            update(
                status="completed",
                message="下载完成",
                progress=1.0,
                speed_bps=0,
                downloaded_bytes=size,
                total_bytes=size,
                save_path=str(task_dir),
                result=result,
            )
        except _PauseRequested:
            update(status="paused", message="已暂停", speed_bps=0)
        except _CancelRequested:
            update(status="cancelled", message="已取消", speed_bps=0)
        except Exception as exc:  # noqa: BLE001
            message = redact_text(str(exc))[:400]
            update(status="failed", message=message, error=message, speed_bps=0)
        finally:
            if state.get("delete_on_exit"):
                target = Path(state.get("task_dir") or "")
                try:
                    resolved = target.resolve()
                    root = self.download_dir.resolve()
                    if resolved != root and root in resolved.parents and resolved.is_dir():
                        shutil.rmtree(resolved, ignore_errors=True)
                except OSError:
                    pass

    def poll(self, remote_ids: list[str]) -> list[RemoteStatus]:
        results: list[RemoteStatus] = []
        with self._lock:
            snapshot = [(str(rid), self._tasks.get(str(rid))) for rid in remote_ids]
        for remote_id, state in snapshot:
            if state is None:
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="unknown",
                        error="任务不存在",
                        message="任务不存在",
                    )
                )
                continue
            status = str(state.get("status") or "")
            try:
                progress = min(max(float(state.get("progress") or 0.0), 0.0), 1.0)
            except (TypeError, ValueError):
                progress = 0.0
            speed = _to_int(state.get("speed_bps")) or 0
            downloaded = _to_int(state.get("downloaded_bytes")) or 0
            total = _to_int(state.get("total_bytes")) or 0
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
                        message=str(state.get("message") or "下载中"),
                    )
                )
            elif status == "paused":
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
            elif status == "completed":
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="completed",
                        progress=1.0,
                        speed_bps=0,
                        remaining_ms=0,
                        downloaded_bytes=downloaded,
                        total_bytes=total,
                        save_path=str(state.get("save_path") or ""),
                        message="下载完成",
                        extra=dict(state.get("result") or {}),
                    )
                )
            elif status == "failed":
                message = str(state.get("error") or state.get("message") or "下载失败")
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
            elif status == "cancelled":
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="cancelled",
                        progress=progress,
                        speed_bps=0,
                        message="已取消",
                    )
                )
            else:
                results.append(
                    RemoteStatus(
                        remote_id=remote_id,
                        state="unknown",
                        progress=progress,
                        message=f"B站未知任务状态: {status or '(空)'}",
                    )
                )
        return results

    def pause(self, remote_id: str) -> None:
        remote_id = str(remote_id)
        with self._lock:
            state = self._tasks.get(remote_id)
            if state is None:
                raise RuntimeError("B站任务不存在")
            if state.get("status") in ("completed", "failed", "cancelled", "paused"):
                return
            state["pause_requested"] = True

    def resume(self, remote_id: str) -> None:
        remote_id = str(remote_id)
        with self._lock:
            state = self._tasks.get(remote_id)
            if state is None:
                raise RuntimeError("B站任务不存在")
            if state.get("status") != "paused":
                return
            state["pause_requested"] = False
            state["cancel_event"] = threading.Event()
            state["status"] = "queued"
            state["message"] = "继续中"
            state["error"] = ""
            state["speed_bps"] = 0
            thread = threading.Thread(
                target=self._run,
                args=(remote_id, state),
                daemon=True,
                name=f"bilibili-{remote_id}",
            )
            state["thread"] = thread
            thread.start()

    def remove(self, remote_id: str, delete_files: bool = False) -> bool:
        """请求取消并立即返回；运行中的线程退出后再删除任务目录（返回 True 表示已延后）。"""
        remote_id = str(remote_id)
        with self._lock:
            state = self._tasks.pop(remote_id, None)
        if state is None:
            return False
        state["cancel_event"].set()
        state["pause_requested"] = False
        thread = state.get("thread")
        if delete_files:
            if thread is not None and thread.is_alive():
                state["delete_on_exit"] = True
                return True
            target = Path(state.get("task_dir") or "")
            root = self.download_dir.resolve()
            try:
                resolved = target.resolve()
            except OSError:
                resolved = target
            if resolved != root and root in resolved.parents and resolved.is_dir():
                shutil.rmtree(resolved, ignore_errors=True)
        return False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            states = list(self._tasks.values())
            self._tasks.clear()
        for state in states:
            state["cancel_event"].set()
            state["pause_requested"] = False
        # 不 join：退出时不阻塞 UI 线程；daemon 线程收到取消后自行退出。


def prepare_bilibili_tasks(
    url: str,
    *,
    backend: Any = None,
    mcp_backend: Any = None,
    http: HttpClient,
    hit_extra: dict[str, Any] | None = None,
    title_override: str = "",
    only_episode: str | None = None,
    audio_only: bool = False,
    max_height: int | None = None,
    audio_quality: str = "",
) -> list[dict[str, Any]]:
    """解析 B 站链接成一条或多条待建任务规格（带完整 video_info）。

    `backend` 为 BilibiliNativeBackend（提供 parse_url/get_episodes）；`mcp_backend` 为
    0.7.0 旧调用兼容别名。返回规格额外带 `bili_episode_url`，原生 add 可直接定位目标。
    """
    resolver = backend if backend is not None else mcp_backend
    if resolver is None:
        raise TypeError("prepare_bilibili_tasks 需要 backend")
    source_url = str(url or "").strip()
    if not source_url:
        raise ValueError("URL 不能为空")
    extra = dict(hit_extra or {})
    raw_hint = extra.get("video_info") if isinstance(extra.get("video_info"), dict) else {}
    hint_info: dict[str, Any] = {}
    if raw_hint:
        hint_info.update(raw_hint)

    sc = resolver.parse_url(source_url, limit=100)
    episodes = [ep for ep in (sc.get("episodes") or []) if isinstance(ep, dict)]
    total = _to_int(sc.get("total")) or len(episodes)
    if total > len(episodes) and total <= 500:
        more = resolver.get_episodes(limit=min(total, 500))
        more_eps = [ep for ep in (more.get("episodes") or []) if isinstance(ep, dict)]
        if len(more_eps) >= len(episodes):
            episodes = more_eps
            sc = {**sc, **more}
    if not episodes:
        raise RuntimeError("B 站未解析到可下载的剧集")

    season_hint = sc.get("season") if isinstance(sc.get("season"), dict) else {}
    base_hint: dict[str, Any] = dict(season_hint)
    base_hint.update(hint_info)
    hint_info = base_hint

    category = str(sc.get("category") or "").upper()
    is_bangumi = (
        str(extra.get("bili_type") or "").lower() == "bangumi"
        or category in ("ANIME", "BANGUMI")
        or "/bangumi/" in source_url
    )
    effective_only = str(only_episode or "").strip()
    if not effective_only and not is_bangumi:
        explicit_page = _PAGE_RE.search(source_url)
        if explicit_page:
            effective_only = explicit_page.group(1)
    if effective_only:
        filtered = [
            ep for ep in episodes if str(ep.get("episode_id")) == effective_only
        ]
        if not filtered:
            raise RuntimeError(f"未找到指定剧集/分P：{effective_only}")
        episodes = filtered
    available = sc.get("available") if isinstance(sc.get("available"), dict) else {}
    available_block = {
        "video_quality": [str(x) for x in (available.get("video_quality") or [])],
        "audio_quality": [str(x) for x in (available.get("audio_quality") or [])],
        "video_codec": [str(x) for x in (available.get("video_codec") or [])],
    }
    season_title_hint = str(
        hint_info.get("season_title") or extra.get("season_title") or ""
    ).strip()
    season_desc_hint = str(hint_info.get("description") or "").strip()
    season_cover = str(hint_info.get("cover_url") or "").strip()
    specs: list[dict[str, Any]] = []
    for index, ep in enumerate(episodes):
        ep_id = str(ep.get("episode_id") or (index + 1))
        bvid = str(ep.get("bvid") or hint_info.get("bvid") or "").strip()
        episode_url = str(ep.get("url") or "").strip()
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
        info["episode_duration_seconds"] = _to_int(ep.get("duration")) or info.get(
            "duration_seconds"
        )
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
            ep_title = info["episode_title"] or str(info.get("title") or "") or f"第{ep_id}集"
            if title_override:
                title = title_override
            elif len(episodes) == 1:
                if season_title and ep_title and ep_title != season_title:
                    title = f"{season_title} · {ep_title}" if season_title not in ep_title else ep_title
                else:
                    title = season_title or str(info.get("title") or "") or ep_title or source_url
            else:
                title = (
                    f"{season_title} · {ep_title}"
                    if season_title and season_title not in ep_title
                    else ep_title
                )
            media_type = "anime"
            target_kind = "anime"
            if not episode_url:
                episode_url = (
                    f"https://www.bilibili.com/bangumi/play/ep{ep_id}"
                    if ep_id.isdigit()
                    else source_url
                )
        else:
            pages = info.get("pages") if isinstance(info.get("pages"), list) else []
            base_title = str(info.get("title") or "").strip()
            if len(episodes) == 1:
                page = pages[0] if pages and isinstance(pages[0], dict) else {}
                info["page"] = _to_int(page.get("page")) or _to_int(ep.get("episode_id")) or 1
                info["part_title"] = str(page.get("part") or info.get("episode_title") or "")
                if page.get("cid"):
                    info["cid"] = page.get("cid")
                title = title_override or base_title or info["episode_title"] or source_url
            else:
                page = pages[index] if index < len(pages) and isinstance(pages[index], dict) else {}
                page_no = _to_int(page.get("page")) or _to_int(ep.get("episode_id")) or (index + 1)
                part = str(page.get("part") or info.get("episode_title") or "").strip()
                info["page"] = page_no
                info["part_title"] = part
                if page.get("cid"):
                    info["cid"] = page.get("cid")
                base = base_title or source_url
                title = title_override or (f"{base} · P{page_no}" + (f" {part}" if part else ""))
            media_type = "movie"
            target_kind = "home_video"
            if not episode_url:
                page_no = _to_int(info.get("page")) or 1
                episode_url = (
                    f"https://www.bilibili.com/video/{bvid}?p={page_no}" if bvid else source_url
                )
        info["episode_url"] = episode_url
        info["source_url"] = source_url
        meta: dict[str, Any] = {
            "video_info": info,
            "bili_episode_id": ep_id,
            "bili_bvid": str(info.get("bvid") or bvid),
            "bili_episode_url": episode_url,
            "bili_type": "bangumi" if is_bangumi else "video",
            "bili_category": category,
            "bili_url": source_url,
        }
        if audio_only:
            meta["bili_audio_only"] = True
        if max_height:
            meta["bili_max_height"] = int(max_height)
        if str(audio_quality or "").strip():
            meta["bili_audio_quality"] = str(audio_quality).strip()
        specs.append(
            {
                "url": source_url,
                "title": title,
                "media_type": "music" if audio_only else media_type,
                "target_kind": "music" if audio_only else target_kind,
                "tags": [],
                "meta": meta,
            }
        )
    return specs


__all__ = [
    "BilibiliNativeBackend",
    "prepare_bilibili_tasks",
    "engine_status",
]
