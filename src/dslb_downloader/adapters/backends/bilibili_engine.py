"""B站进程内下载引擎的纯函数层（0.8.0 阶段 1）。

只使用宽松许可的开源库：
- yt-dlp（Unlicense）：B站视频/番剧提取与单流下载，进程内 Python 库调用，不启动子进程；
- PyAV（BSD-3-Clause 绑定）：用 FFmpeg 库做流复制封装，把视频流与音频流合并为 mp4；
- Bilibili 公开 HTTP 接口：番剧季/分P/视频元数据（由 adapter 注入 HttpClient）。
本模块不依赖 Bili23，也不复制任何 GPL 项目源码。
"""
from __future__ import annotations

import contextlib
import heapq
import re
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlencode

from ...core.http import HttpClient
from ..sources.bilibili import _to_int, normalize_cover, strip_html

try:  # pragma: no cover - 依赖缺失由 engine_status/health 报告
    import yt_dlp
except Exception:  # noqa: BLE001
    yt_dlp = None  # type: ignore[assignment]
try:  # pragma: no cover
    import av
except Exception:  # noqa: BLE001
    av = None  # type: ignore[assignment]

PGC_SEASON_URL = "https://api.bilibili.com/pgc/view/web/season"
VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
BILI_REFERER = "https://www.bilibili.com/"

_AUDIO_LABELS_BY_FORMAT = {"30216": "64K", "30232": "132K", "30280": "192K"}
_CODEC_ORDER = ("AVC/H.264", "HEVC/H.265", "AV1")
_ILLEGAL_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def engine_status() -> tuple[bool, str, str]:
    """返回 (available, version, message)；不联网、不启动任何外部进程。"""
    missing: list[str] = []
    if yt_dlp is None:
        missing.append("yt-dlp")
    if av is None:
        missing.append("PyAV")
    if missing:
        return False, "", "缺少内嵌引擎依赖: " + ", ".join(missing)
    ytdlp_version = str(getattr(getattr(yt_dlp, "version", None), "__version__", "") or "")
    av_version = str(getattr(av, "__version__", "") or "")
    return True, f"yt-dlp {ytdlp_version} / PyAV {av_version}", ""


def _cookie_opts(cookies_file: str = "") -> dict[str, Any]:
    path = str(cookies_file or "").strip()
    if not path:
        return {}
    if not Path(path).is_file():
        raise RuntimeError(f"B站 Cookie 文件不存在: {path}")
    return {"cookiefile": path}


def _base_opts(proxy: str = "", cookies_file: str = "") -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
    }
    if str(proxy or "").strip():
        opts["proxy"] = str(proxy).strip()
    opts.update(_cookie_opts(cookies_file))
    return opts


def extract_with_ytdlp(
    url: str,
    *,
    proxy: str = "",
    cookies_file: str = "",
    download: bool = False,
    format_id: str = "",
    outtmpl: str = "",
    progress_hooks: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """进程内调用 yt-dlp 提取信息；download=True 时只下载单个格式（不触发合并）。"""
    if yt_dlp is None:
        raise RuntimeError("缺少 yt-dlp（请安装项目依赖）")
    opts = _base_opts(proxy, cookies_file)
    opts["skip_download"] = not download
    if format_id:
        opts["format"] = str(format_id)
    if outtmpl:
        opts["outtmpl"] = str(outtmpl)
    if progress_hooks:
        opts["progress_hooks"] = list(progress_hooks)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(str(url), download=bool(download))
    if not isinstance(info, dict):
        raise RuntimeError("yt-dlp 未返回视频信息")
    if info.get("_type") == "playlist":
        raise RuntimeError("B站链接解析到了播放列表而非单个视频/分P")
    return info


def download_stream_with_ytdlp(
    url: str,
    format_id: str,
    outtmpl: str,
    *,
    proxy: str = "",
    cookies_file: str = "",
    progress_hooks: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """下载单个视频流或音频流；不做多格式合并（由 PyAV 负责）。"""
    return extract_with_ytdlp(
        url,
        proxy=proxy,
        cookies_file=cookies_file,
        download=True,
        format_id=format_id,
        outtmpl=outtmpl,
        progress_hooks=progress_hooks,
    )


def fetch_pgc_season(http: HttpClient, *, season_id: str = "", ep_id: str = "") -> dict[str, Any]:
    """通过 Bilibili PGC 公开接口取番剧季与分集信息（返回 API result）。"""
    params: dict[str, str] = {}
    if str(season_id or "").strip():
        params["season_id"] = str(season_id).strip()
    elif str(ep_id or "").strip():
        params["ep_id"] = str(ep_id).strip()
    else:
        raise ValueError("season_id 与 ep_id 至少给一个")
    url = f"{PGC_SEASON_URL}?{urlencode(params)}"
    try:
        payload = http.get(url, headers={"Referer": BILI_REFERER}).json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"获取 B站番剧信息失败: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("code") != 0:
        code = payload.get("code") if isinstance(payload, dict) else "?"
        msg = payload.get("message") if isinstance(payload, dict) else "响应格式错误"
        raise RuntimeError(f"B站番剧接口错误（code={code}）: {msg}")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("B站番剧接口未返回 result")
    return result


def _join_text(value: Any) -> str:
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict):
                item = item.get("name") or item.get("title") or ""
            text = str(item or "").strip()
            if text:
                parts.append(text)
        return "/".join(parts)
    return str(value or "").strip()


def season_meta_from_pgc(result: dict[str, Any], episodes: list[dict[str, Any]]) -> dict[str, Any]:
    season_id = _to_int(result.get("season_id"))
    media_id = _to_int(result.get("media_id"))
    title = strip_html(str(result.get("season_title") or result.get("title") or ""))
    description = strip_html(str(result.get("evaluate") or ""), collapse=True)
    styles = result.get("styles") or []
    if isinstance(styles, str):
        tags = [part.strip() for part in re.split(r"[/,，、]", styles) if part.strip()]
    elif isinstance(styles, list):
        tags = [str(x or "").strip() for x in styles if str(x or "").strip()]
    else:
        tags = []
    rating = result.get("rating") if isinstance(result.get("rating"), dict) else {}
    score = rating.get("score") if isinstance(rating, dict) else None
    new_ep = result.get("new_ep") if isinstance(result.get("new_ep"), dict) else {}
    publish = result.get("publish") if isinstance(result.get("publish"), dict) else {}
    pub_ts = _to_int(result.get("pub_time") or publish.get("time"))
    return {
        "provider": "bilibili",
        "bili_type": "bangumi",
        "season_id": season_id or None,
        "media_id": media_id or None,
        "season_title": title,
        "title": title,
        "description": description,
        "cover_url": normalize_cover(str(result.get("cover") or result.get("square_cover") or "")),
        "tags": tags,
        "styles": _join_text(styles),
        "areas": _join_text(result.get("areas")),
        "category": str(result.get("show_season_type") or "番剧"),
        "score": score,
        "index_show": str(new_ep.get("desc") or result.get("index_show") or ""),
        "episode_count": len(episodes),
        "published_at_ms": pub_ts * 1000 if pub_ts else None,
    }


def episodes_from_pgc(result: dict[str, Any]) -> list[dict[str, Any]]:
    raw_episodes = result.get("episodes")
    if not isinstance(raw_episodes, list):
        return []
    episodes: list[dict[str, Any]] = []
    for index, item in enumerate(raw_episodes):
        if not isinstance(item, dict):
            continue
        ep_id = str(item.get("ep_id") or item.get("id") or "").strip()
        if not ep_id:
            continue
        long_title = str(item.get("long_title") or "").strip()
        raw_title = str(item.get("title") or "").strip()
        number = _to_int(raw_title)
        if number and long_title:
            title = f"第{number}话 {long_title}"
        elif number:
            title = f"第{number}话"
        else:
            title = long_title or raw_title or str(item.get("share_copy") or f"第{index + 1}集")
        raw_duration = _to_int(item.get("duration"))
        duration = raw_duration // 1000 if raw_duration >= 10_000 else raw_duration
        link = str(item.get("link") or f"https://www.bilibili.com/bangumi/play/ep{ep_id}")
        episodes.append(
            {
                "episode_id": ep_id,
                "title": title,
                "number": number or index + 1,
                "duration": duration,
                "bvid": str(item.get("bvid") or ""),
                "badge": str(item.get("badge") or ""),
                "url": link,
                "cover_url": normalize_cover(str(item.get("cover") or "")),
                "long_title": long_title,
                "cid": item.get("cid"),
                "aid": item.get("aid"),
            }
        )
    return episodes


def _codec_label(vcodec: Any) -> str:
    text = str(vcodec or "").lower()
    if not text or text == "none":
        return ""
    if text.startswith(("avc", "h264", "h.264")):
        return "AVC/H.264"
    if text.startswith(("hev", "hvc", "hevc", "h265")):
        return "HEVC/H.265"
    if text.startswith(("av01", "av1")):
        return "AV1"
    return str(vcodec).split(".")[0]


def _codec_group(vcodec: Any) -> str:
    label = _codec_label(vcodec)
    return {"AVC/H.264": "avc", "HEVC/H.265": "hevc", "AV1": "av1"}.get(label, "other")


def _audio_quality_label(fmt: dict[str, Any]) -> str:
    fid = str(fmt.get("format_id") or "")
    if fid in _AUDIO_LABELS_BY_FORMAT:
        return _AUDIO_LABELS_BY_FORMAT[fid]
    tbr = float(fmt.get("tbr") or fmt.get("abr") or 0)
    if tbr >= 150:
        return "192K"
    if tbr >= 80:
        return "132K"
    return "64K" if tbr > 0 else ""


def _has_video(fmt: dict[str, Any]) -> bool:
    vcodec = str(fmt.get("vcodec") or "").strip().lower()
    return bool(vcodec and vcodec != "none")


def _has_audio(fmt: dict[str, Any]) -> bool:
    acodec = str(fmt.get("acodec") or "").strip().lower()
    return bool(acodec and acodec != "none")


def _fmt_size(fmt: dict[str, Any] | None) -> int:
    if not isinstance(fmt, dict):
        return 0
    return _to_int(fmt.get("filesize")) or _to_int(fmt.get("filesize_approx")) or 0


def available_from_info(info: dict[str, Any]) -> dict[str, list[str]]:
    """从 yt-dlp 的 formats 推导可用画质/音质/编码（去重、稳定顺序）。"""
    formats = [f for f in (info.get("formats") or []) if isinstance(f, dict)]
    heights: set[int] = set()
    audio: set[str] = set()
    codecs: set[str] = set()
    for fmt in formats:
        if _has_video(fmt):
            height = _to_int(fmt.get("height"))
            if height:
                heights.add(height)
            label = _codec_label(fmt.get("vcodec"))
            if label:
                codecs.add(label)
        if _has_audio(fmt):
            label = _audio_quality_label(fmt)
            if label:
                audio.add(label)
    video_quality = [f"{height}P" for height in sorted(heights, reverse=True)]
    audio_order = {"192K": 0, "132K": 1, "64K": 2}
    audio_quality = sorted(audio, key=lambda label: (audio_order.get(label, 99), label), reverse=False)
    codec_order = {label: index for index, label in enumerate(_CODEC_ORDER)}
    video_codec = sorted(codecs, key=lambda label: codec_order.get(label, 99))
    return {
        "video_quality": video_quality,
        "audio_quality": audio_quality,
        "video_codec": video_codec,
    }


def _codec_pref_rank(group: str, prefer_codec: str) -> int:
    pref = str(prefer_codec or "avc1").strip().lower()
    if pref.startswith(("av1", "av01")):
        preferred = "av1"
    elif pref.startswith(("hev", "hvc", "h265", "hevc")):
        preferred = "hevc"
    elif pref.startswith(("avc", "h264", "h.264")):
        preferred = "avc"
    else:
        preferred = "avc"
    if group == preferred:
        return 0
    if preferred == "avc":
        rest = {"hevc": 1, "av1": 2}
    elif preferred == "hevc":
        rest = {"avc": 1, "av1": 2}
    else:
        rest = {"avc": 1, "hevc": 2}
    return rest.get(group, 5)


def select_formats(
    info: dict[str, Any],
    *,
    max_height: int = 1080,
    prefer_codec: str = "avc1",
    audio_only: bool = False,
    audio_quality: str = "",
) -> dict[str, Any]:
    """从信息中选出可下载的视频流与音频流（单流/分离流）。

    - 默认高度上限 1080P（若没有 <= 上限的流则选最低可用流）；
    - 同一高度优先 prefer_codec（默认 AVC/H.264，兼容性最好），其次 tbr 高者；
    - 分离流优先 m4a/mp4，音频优先最高 tbr（常见 30280=192K）。
    - audio_only=True 只取音源（必要时退回音视频混合流再提取音频）；
      audio_quality 可按 192K/132K/64K 标签优先选择音轨，不可用时回退到最佳可用。
    """
    formats = [f for f in (info.get("formats") or []) if isinstance(f, dict)]
    video_only = [f for f in formats if _has_video(f) and not _has_audio(f)]
    combined = [f for f in formats if _has_video(f) and _has_audio(f)]
    audio_streams = [f for f in formats if _has_audio(f) and not _has_video(f)]

    def video_key(fmt: dict[str, Any]) -> tuple[int, int, float]:
        height = _to_int(fmt.get("height")) or 0
        return (-height, _codec_pref_rank(_codec_group(fmt.get("vcodec")), prefer_codec), -(float(fmt.get("tbr") or 0)))

    def choose_video(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not candidates:
            return None
        under = [f for f in candidates if not _to_int(f.get("height")) or (_to_int(f.get("height")) or 0) <= max_height]
        pool = under or candidates
        return sorted(pool, key=video_key)[0]

    def choose_audio(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not candidates:
            return None
        pool = candidates
        wanted = str(audio_quality or "").strip().upper()
        if wanted:
            matched = [f for f in candidates if _audio_quality_label(f).upper() == wanted]
            if matched:
                pool = matched
        return sorted(
            pool,
            key=lambda fmt: (
                -(float(fmt.get("tbr") or fmt.get("abr") or 0)),
                0 if str(fmt.get("ext") or "") in ("m4a", "mp4") else 1,
                str(fmt.get("format_id") or ""),
            ),
        )[0]

    if audio_only:
        audio_fmt = choose_audio(audio_streams)
        if audio_fmt is not None:
            return {
                "kind": "audio_only",
                "video": None,
                "audio": audio_fmt,
                "height": None,
                "quality": "",
                "audio_quality": _audio_quality_label(audio_fmt),
                "video_codec": "",
                "estimated_bytes": _fmt_size(audio_fmt) or None,
                "format_selector": str(audio_fmt.get("format_id") or ""),
                "audio_only": True,
            }
        combined_fmt = choose_video(combined)
        if combined_fmt is None:
            raise RuntimeError("未找到可下载的 B站音源（可能需要登录 Cookie 或该内容受限）")
        return {
            "kind": "audio_from_combined",
            "video": combined_fmt,
            "audio": None,
            "height": None,
            "quality": "",
            "audio_quality": _audio_quality_label(combined_fmt),
            "video_codec": "",
            "estimated_bytes": _fmt_size(combined_fmt) or None,
            "format_selector": str(combined_fmt.get("format_id") or ""),
            "audio_only": True,
        }

    video_fmt = choose_video(video_only)
    audio_fmt = choose_audio(audio_streams)
    kind = "separate"
    if video_fmt is None:
        combined_fmt = choose_video(combined)
        if combined_fmt is None:
            raise RuntimeError("未找到可下载的 B站视频流（可能需要登录 Cookie 或该内容受限）")
        video_fmt = combined_fmt
        audio_fmt = None
        kind = "combined"
    height = _to_int(video_fmt.get("height"))
    quality = f"{height}P" if height else str(video_fmt.get("resolution") or video_fmt.get("format_note") or "未知画质")
    codec = _codec_label(video_fmt.get("vcodec"))
    audio_quality = _audio_quality_label(audio_fmt) if audio_fmt else ""
    estimated = _fmt_size(video_fmt) + (_fmt_size(audio_fmt) if audio_fmt else 0)
    format_selector = str(video_fmt.get("format_id") or "")
    if kind == "separate" and audio_fmt is not None:
        format_selector = f"{format_selector}+{audio_fmt.get('format_id')}"
    return {
        "kind": kind,
        "video": video_fmt,
        "audio": audio_fmt,
        "height": height or None,
        "quality": quality,
        "audio_quality": audio_quality,
        "video_codec": codec,
        "estimated_bytes": estimated or None,
        "format_selector": format_selector,
        "audio_only": False,
    }


def _packets(container: Any, stream: Any, out_stream: Any, origin: int):
    for index, packet in enumerate(container.demux(stream)):
        if packet.dts is None:
            continue
        packet.stream = out_stream
        yield (int(packet.dts), origin, index, packet)


def mux_media(video_path: str | Path, audio_path: str | Path | None, output_path: str | Path) -> Path:
    """用 PyAV（FFmpeg 库）流复制封装：视频流 + 可选音频流 → mp4，不重编码。"""
    if av is None:
        raise RuntimeError("缺少 PyAV（请安装项目依赖 av）")
    video = Path(video_path)
    output = Path(output_path)
    if not video.is_file():
        raise RuntimeError(f"待合并的视频流不存在: {video}")
    if audio_path is not None and not Path(audio_path).is_file():
        raise RuntimeError(f"待合并的音频流不存在: {audio_path}")
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.name + ".partial")
    try:
        if tmp.exists():
            tmp.unlink()
        with contextlib.ExitStack() as stack:
            vin = stack.enter_context(av.open(str(video)))
            if not vin.streams.video:
                raise RuntimeError("视频流文件没有可用的视频轨")
            out = stack.enter_context(av.open(str(tmp), "w", format="mp4"))
            vstream = vin.streams.video[0]
            ovstream = out.add_stream_from_template(vstream, opaque=True)
            generators = [_packets(vin, vstream, ovstream, 0)]
            if audio_path is not None:
                ain = stack.enter_context(av.open(str(audio_path)))
                if not ain.streams.audio:
                    raise RuntimeError("音频流文件没有可用的音频轨")
                astream = ain.streams.audio[0]
                oastream = out.add_stream_from_template(astream, opaque=True)
                generators.append(_packets(ain, astream, oastream, 1))
            elif vin.streams.audio:
                astream = vin.streams.audio[0]
                oastream = out.add_stream_from_template(astream, opaque=True)
                generators.append(_packets(vin, astream, oastream, 1))
            merged = heapq.merge(*generators, key=lambda item: (item[0], item[1], item[2]))
            for _dts, _origin, _index, packet in merged:
                out.mux(packet)
        tmp.replace(output)
        return output
    except Exception:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
        raise


def remux_audio(source_path: str | Path, output_path: str | Path) -> Path:
    """只提取第一条音频轨封装为 m4a（流复制不重编码）；源可为纯音频流或含视频的混合流。"""
    if av is None:
        raise RuntimeError("缺少 PyAV（请安装项目依赖 av）")
    source = Path(source_path)
    output = Path(output_path)
    if not source.is_file():
        raise RuntimeError(f"待整理的音源不存在: {source}")
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.name + ".partial")
    try:
        if tmp.exists():
            tmp.unlink()
        with contextlib.ExitStack() as stack:
            src = stack.enter_context(av.open(str(source)))
            if not src.streams.audio:
                raise RuntimeError("下载的音源文件没有可用的音频轨")
            out = stack.enter_context(av.open(str(tmp), "w", format="mp4"))
            astream = src.streams.audio[0]
            oastream = out.add_stream_from_template(astream, opaque=True)
            for packet in src.demux(astream):
                if packet.dts is None:
                    continue
                packet.stream = oastream
                out.mux(packet)
        tmp.replace(output)
        return output
    except Exception:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
        raise


def safe_filename(title: str, *, fallback: str = "video", max_length: int = 120) -> str:
    text = str(title or "").strip()
    text = _ILLEGAL_FILENAME_RE.sub("_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        text = fallback
    if len(text) > max_length:
        text = text[:max_length].rstrip(" .")
    return text or fallback


def unique_dest(target_dir: Path, filename: str) -> Path:
    candidate = target_dir / filename
    if not candidate.exists():
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    for index in range(2, 1000):
        alt = target_dir / f"{stem} ({index}){suffix}"
        if not alt.exists():
            return alt
    raise RuntimeError(f"无法为文件生成不冲突的名称: {filename}")
