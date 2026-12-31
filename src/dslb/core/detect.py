"""媒体探测：用真实解码器/容器信息识别格式、分辨率、时长、帧率、编码等基础信息。

- 视频/音频：PyAV（FFmpeg 绑定）
- 图片：Pillow（含 EXIF 拍摄时间/相机型号）
- EPUB / 漫画归档：标准库 zipfile + xml
- 其他文档：格式与大小
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .kinds import (
    EXT_TO_ASSET,
    RAW_EXT,
    asset_kind_for_name,
    family_for_asset_kind,
    guess_kind_for_name,
    kind_accepts,
    suggest_video_kind,
)
from .metadata import extract_epub_metadata
from .tag_presets import match_preset, normalize_tag_list, preset_names_for, preset_name_set

try:  # 允许缺少可选依赖时退化为基础识别
    import av as _av
except Exception:  # pragma: no cover - 依赖缺失时的兜底
    _av = None

try:
    from PIL import ExifTags, Image
except Exception:  # pragma: no cover
    ExifTags = None
    Image = None

try:  # HEIC/HEIF 让 Pillow 能直接打开（注册 opener）
    import pillow_heif as _pillow_heif

    _pillow_heif.register_heif_opener()
except Exception:  # pragma: no cover
    _pillow_heif = None

try:  # RAW（DNG/CR2/CR3/NEF/ARW/RAF/ORF/RW2/…）用 LibRaw 读真实尺寸
    import rawpy as _rawpy
except Exception:  # pragma: no cover
    _rawpy = None


_FORMAT_NAMES = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".jpe": "JPEG",
    ".jfif": "JPEG",
    ".tif": "TIFF",
    ".tiff": "TIFF",
    ".htm": "HTML",
    ".m2ts": "M2TS",
    ".heif": "HEIF",
    ".hif": "HEIF",
}
_CODEC_LABELS = {
    "h264": "H.264",
    "hevc": "H.265/HEVC",
    "vp8": "VP8",
    "vp9": "VP9",
    "av1": "AV1",
    "mpeg4": "MPEG-4",
    "mpeg2video": "MPEG-2",
    "aac": "AAC",
    "mp3": "MP3",
    "flac": "FLAC",
    "opus": "Opus",
    "vorbis": "Vorbis",
    "alac": "ALAC",
    "ac3": "AC-3",
    "eac3": "E-AC-3",
    "dts": "DTS",
}
_SCREENSHOT_RE = re.compile(r"(?i)screenshot|截屏|截图|屏幕截图|snipaste")
_BILINGUAL_RE = re.compile(r"双语|双字|中英")
_CN_SUB_RE = re.compile(r"中字|中文字幕|简中|繁中")
_4K_RE = re.compile(r"(?i)(?:^|[^a-z0-9])(?:2160p|4k)(?:$|[^a-z0-9])")


@dataclass
class MediaProbe:
    family: str = "other"
    asset_kind: str = "other"
    format: str = ""
    ext: str = ""
    summary: str = "基础信息不可用"
    meta: dict[str, Any] = field(default_factory=dict)
    suggested_kind: str | None = None
    suggested_tags: list[str] = field(default_factory=list)
    warning: str = ""

    @property
    def family_label(self) -> str:
        from .kinds import FAMILY_LABELS

        return FAMILY_LABELS.get(self.family, self.family)


def format_bytes(n: int | float) -> str:
    value = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ""
    if total < 0:
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _format_fps(rate: Any) -> str:
    if not rate:
        return ""
    try:
        value = float(rate)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    if abs(value - round(value)) < 0.01:
        return str(int(round(value)))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _codec_label(name: str | None) -> str:
    if not name:
        return ""
    low = name.lower()
    return _CODEC_LABELS.get(low, name.upper())


def _canonical_format(ext: str, fallback: str = "") -> str:
    return _FORMAT_NAMES.get(ext, (ext.lstrip(".") or fallback).upper())


def filename_tag_hints(name: str, kind: str) -> list[str]:
    """按文件名给少量高置信度标签建议（只返回该分类预设里存在的标签）。"""
    low = name.lower()
    raw: list[str] = []
    if kind == "photo" and _SCREENSHOT_RE.search(name):
        raw.append("截图")
    if kind in {"anime", "movie", "series", "home_video"}:
        if _BILINGUAL_RE.search(name):
            raw.append("双语")
        elif _CN_SUB_RE.search(name):
            raw.append("中字")
        if _4K_RE.search(name):
            raw.append("4K")
        elif "1080p" in low or "fhd" in low:
            raw.append("1080P")
    names = preset_names_for(kind)
    mapped: list[str] = []
    for tag in raw:
        matched = match_preset(tag, names)
        if matched:
            mapped.append(matched)
    return normalize_tag_list(mapped)


def _apply_filename_hints(probe: MediaProbe, path: Path) -> MediaProbe:
    if probe.suggested_kind:
        probe.suggested_tags = filename_tag_hints(path.name, probe.suggested_kind)
    return probe


def _is_attached_pic(stream: Any) -> bool:
    """PyAV 的 disposition 是位掩码：attached_pic 属性是标志位常量（如 1024），要按位与判断。"""
    disp = getattr(stream, "disposition", 0)
    flag = getattr(disp, "attached_pic", None)
    if flag is None:
        return False
    try:
        return bool(int(disp) & int(flag))
    except (TypeError, ValueError):
        return False


def _probe_av(path: Path, ext: str, asset_kind: str) -> MediaProbe:
    fmt = _canonical_format(ext)
    if _av is None:
        family = "video" if asset_kind == "video" else "audio"
        kind = guess_kind_for_name(path.name) or ("movie" if family == "video" else "music")
        return MediaProbe(
            family=family,
            asset_kind=asset_kind,
            format=fmt,
            ext=ext,
            summary=f"{fmt} · 缺少媒体探测组件，无法读取详情",
            suggested_kind=kind,
            warning="未安装 av，无法读取分辨率/时长等详情",
        )
    try:
        with _av.open(str(path)) as container:
            duration: float | None = None
            if container.duration:
                duration = float(container.duration) / float(_av.time_base)
            vstream = next(
                (s for s in container.streams.video if not _is_attached_pic(s)),
                None,
            )
            astream = next(iter(container.streams.audio), None)
            container_format = container.format.name or ""
            if vstream is not None:
                ctx = getattr(vstream, "cctx", None) or vstream.codec_context
                width = int(getattr(ctx, "width", 0) or 0)
                height = int(getattr(ctx, "height", 0) or 0)
                codec_name = str(getattr(ctx, "name", "") or "")
                if duration is None and vstream.duration:
                    duration = float(vstream.duration * vstream.time_base)
                rate = vstream.average_rate or vstream.guessed_rate
                meta: dict[str, Any] = {
                    "width": width,
                    "height": height,
                    "duration": duration,
                    "video_codec": codec_name,
                    "fps": float(rate) if rate else None,
                    "container": container_format,
                }
                if astream is not None:
                    actx = getattr(astream, "cctx", None) or astream.codec_context
                    meta["audio_codec"] = str(getattr(actx, "name", "") or "")
                bit_rate = getattr(container, "bit_rate", None)
                if bit_rate:
                    meta["bit_rate"] = int(bit_rate)
                parts = [fmt, f"{width}×{height}"]
                fps_txt = _format_fps(rate)
                if fps_txt:
                    parts.append(f"{fps_txt} fps")
                codec_txt = _codec_label(codec_name)
                if codec_txt:
                    parts.append(codec_txt)
                if duration is not None:
                    parts.append(format_duration(duration))
                kind = suggest_video_kind(path.name)
                return MediaProbe(
                    family="video",
                    asset_kind="video",
                    format=fmt,
                    ext=ext,
                    summary=" · ".join(parts),
                    meta=meta,
                    suggested_kind=kind,
                )
            if astream is not None:
                ctx = getattr(astream, "cctx", None) or astream.codec_context
                codec_name = str(getattr(ctx, "name", "") or "")
                if duration is None and astream.duration:
                    duration = float(astream.duration * astream.time_base)
                meta = {
                    "duration": duration,
                    "audio_codec": codec_name,
                    "container": container_format,
                }
                sample_rate = getattr(ctx, "sample_rate", None)
                if sample_rate:
                    meta["sample_rate"] = int(sample_rate)
                channels = getattr(ctx, "channels", None)
                if channels is not None:
                    meta["channels"] = int(channels)
                bit_rate = getattr(container, "bit_rate", None) or getattr(astream, "bit_rate", None)
                if bit_rate:
                    meta["bit_rate"] = int(bit_rate)
                parts = [fmt]
                codec_txt = _codec_label(codec_name)
                if codec_txt and codec_txt.upper() != fmt:
                    parts.append(codec_txt)
                if duration is not None:
                    parts.append(format_duration(duration))
                if bit_rate:
                    parts.append(f"{int(bit_rate) / 1000:.0f} kbps")
                return MediaProbe(
                    family="audio",
                    asset_kind="audio",
                    format=fmt,
                    ext=ext,
                    summary=" · ".join(parts),
                    meta=meta,
                    suggested_kind="music",
                )
            raise ValueError("容器里没有可识别的音视频流")
    except Exception as exc:
        family = "video" if asset_kind == "video" else "audio"
        kind = guess_kind_for_name(path.name) or ("movie" if family == "video" else "music")
        return MediaProbe(
            family=family,
            asset_kind=asset_kind,
            format=fmt,
            ext=ext,
            summary=f"{fmt} · 无法读取媒体信息",
            meta={"probe_error": str(exc)},
            suggested_kind=kind,
            warning="无法读取详细媒体信息（文件可能损坏或编码不受支持）",
        )


def _decode_exif_text(value: Any) -> str:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8", errors="ignore").strip("\x00 ")
        except Exception:
            return ""
    return str(value).strip("\x00 ")


def _probe_image(path: Path, ext: str) -> MediaProbe:
    fmt = _canonical_format(ext)
    if Image is None:
        return MediaProbe(
            family="image",
            asset_kind="image",
            format=fmt,
            ext=ext,
            summary=f"{fmt} · 缺少图片探测组件",
            suggested_kind="photo",
            warning="未安装 Pillow，无法读取图片尺寸",
        )
    try:
        with Image.open(path) as im:
            width, height = im.size
            fmt = (im.format or fmt).upper()
            meta: dict[str, Any] = {"width": width, "height": height, "format": fmt}
            frames = int(getattr(im, "n_frames", 1) or 1)
            if frames > 1:
                meta["frames"] = frames
            taken_at = ""
            camera = ""
            try:
                exif = im.getexif()
                if exif:
                    tags: dict[Any, Any] = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
                    sub_ifd = None
                    try:
                        sub_ifd = exif.get_ifd(ExifTags.IFD.Exif)
                    except Exception:
                        sub_ifd = None
                    if sub_ifd:
                        for k, v in sub_ifd.items():
                            tags[ExifTags.TAGS.get(k, k)] = v
                    taken_at = _decode_exif_text(tags.get("DateTimeOriginal") or tags.get("DateTime") or "")
                    make = _decode_exif_text(tags.get("Make") or "")
                    model = _decode_exif_text(tags.get("Model") or "")
                    camera = " ".join(p for p in (make, model) if p)
                    if taken_at:
                        meta["taken_at"] = taken_at
                    if camera:
                        meta["camera"] = camera
            except Exception:
                pass
            parts = [fmt, f"{width}×{height}"]
            if frames > 1:
                parts.append(f"{frames} 帧")
            if taken_at:
                parts.append(taken_at[:10])
            return MediaProbe(
                family="image",
                asset_kind="image",
                format=fmt,
                ext=ext,
                summary=" · ".join(parts),
                meta=meta,
                suggested_kind="photo",
            )
    except Exception as exc:
        return MediaProbe(
            family="image",
            asset_kind="image",
            format=fmt,
            ext=ext,
            summary=f"{fmt} · 无法读取图片信息",
            meta={"probe_error": str(exc)},
            suggested_kind="photo",
            warning="无法读取图片尺寸/EXIF（文件可能损坏）",
        )


def _format_num(value: float) -> str:
    if abs(value - round(value)) < 0.01:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _probe_svg(path: Path, ext: str) -> MediaProbe:
    """SVG 不需要像素解码：从 XML 根元素取 width/height 或 viewBox，只解析真实 XML。"""
    fmt = "SVG"
    try:
        import xml.etree.ElementTree as ET

        root = ET.parse(str(path)).getroot()
        tag = root.tag.split("}")[-1].lower()
        if tag != "svg":
            raise ValueError("根元素不是 svg")
        meta: dict[str, Any] = {"format": fmt, "vector": True}
        dims = ""
        width_attr = (root.attrib.get("width") or "").strip()
        height_attr = (root.attrib.get("height") or "").strip()
        mw = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)", width_attr)
        mh = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)", height_attr)
        if mw and mh:
            w, h = float(mw.group(1)), float(mh.group(1))
            meta["width"], meta["height"] = w, h
            dims = f"{_format_num(w)}×{_format_num(h)}"
        else:
            vb = (root.attrib.get("viewBox") or root.attrib.get("viewbox") or "").strip()
            parts = re.split(r"[\s,]+", vb) if vb else []
            if len(parts) == 4:
                try:
                    w, h = float(parts[2]), float(parts[3])
                    meta["width"], meta["height"] = w, h
                    dims = f"{_format_num(w)}×{_format_num(h)}"
                except ValueError:
                    dims = ""
        summary = f"{fmt} · 矢量图" + (f" · {dims}" if dims else "")
        return MediaProbe(
            family="image",
            asset_kind="image",
            format=fmt,
            ext=ext,
            summary=summary,
            meta=meta,
            suggested_kind="photo",
        )
    except Exception as exc:
        return MediaProbe(
            family="image",
            asset_kind="image",
            format=fmt,
            ext=ext,
            summary=f"{fmt} · 矢量图 · 无法读取尺寸",
            meta={"format": fmt, "vector": True, "probe_error": str(exc)},
            suggested_kind="photo",
            warning="无法解析 SVG 尺寸（文件可能损坏）",
        )


def _probe_raw(path: Path, ext: str) -> MediaProbe:
    """相机/手机 RAW（DNG、CR2/CR3、NEF、ARW、RAF、ORF、RW2、X3F 等）用 LibRaw 读真实尺寸。"""
    fmt = _canonical_format(ext)
    if _rawpy is None:
        return MediaProbe(
            family="image",
            asset_kind="image",
            format=fmt,
            ext=ext,
            summary=f"{fmt} · RAW · 缺少 rawpy 无法读取尺寸",
            meta={"format": fmt, "raw": True},
            suggested_kind="photo",
            warning="未安装 rawpy（LibRaw），无法读取 RAW 尺寸",
        )
    try:
        with _rawpy.imread(str(path)) as raw:
            sizes = raw.sizes
            width = int(sizes.width)
            height = int(sizes.height)
            meta: dict[str, Any] = {"width": width, "height": height, "format": fmt, "raw": True}
            raw_w = int(getattr(sizes, "raw_width", width) or width)
            raw_h = int(getattr(sizes, "raw_height", height) or height)
            if (raw_w, raw_h) != (width, height):
                meta["raw_width"], meta["raw_height"] = raw_w, raw_h
            flip = int(getattr(sizes, "flip", 0) or 0)
            if flip:
                meta["orientation_flip"] = flip
            return MediaProbe(
                family="image",
                asset_kind="image",
                format=fmt,
                ext=ext,
                summary=f"{fmt} · {width}×{height} · RAW",
                meta=meta,
                suggested_kind="photo",
            )
    except Exception as exc:
        return MediaProbe(
            family="image",
            asset_kind="image",
            format=fmt,
            ext=ext,
            summary=f"{fmt} · RAW · 无法读取尺寸",
            meta={"format": fmt, "raw": True, "probe_error": str(exc)},
            suggested_kind="photo",
            warning="无法读取 RAW 信息（文件可能损坏，或该 RAW 格式暂不被 LibRaw 支持）",
        )


def _probe_epub(path: Path, ext: str) -> MediaProbe:
    fmt = "EPUB"
    meta = extract_epub_metadata(path)
    size = path.stat().st_size
    warning = ""
    if not zipfile.is_zipfile(path):
        warning = "文件不是有效的 EPUB 压缩包"
    parts = [fmt, format_bytes(size)]
    if meta.get("title"):
        parts.append(f"《{meta['title']}》")
    return MediaProbe(
        family="ebook",
        asset_kind="epub",
        format=fmt,
        ext=ext,
        summary=" · ".join(parts),
        meta=meta,
        suggested_kind="book",
        warning=warning,
    )


def _probe_comic(path: Path, ext: str) -> MediaProbe:
    fmt = _canonical_format(ext)
    size = path.stat().st_size
    meta: dict[str, Any] = {}
    warning = ""
    parts = [fmt]
    if ext in {".cbz", ".cbt"} or zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as zf:
                pages = sum(
                    1
                    for n in zf.namelist()
                    if Path(n).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"}
                )
            if pages:
                meta["pages"] = pages
                parts.append(f"{pages} 页")
        except Exception as exc:
            warning = f"无法读取漫画归档（{exc}）"
    parts.append(format_bytes(size))
    return MediaProbe(
        family="comic",
        asset_kind="comic",
        format=fmt,
        ext=ext,
        summary=" · ".join(parts),
        meta=meta,
        suggested_kind="manga",
        warning=warning,
    )


def probe_file(path: str | Path) -> MediaProbe:
    """探测单个文件的基础信息与分类/标签建议。不会抛异常，错误写在 warning/error 中。"""
    p = Path(path)
    ext = p.suffix.lower()
    if not p.exists():
        return MediaProbe(
            family="other",
            asset_kind="other",
            format="",
            ext=ext,
            summary="文件不存在",
            suggested_kind="docs",
            warning="文件不存在或无法访问",
        )
    asset_kind = EXT_TO_ASSET.get(ext, "other")
    probe: MediaProbe
    try:
        if asset_kind in {"video", "audio"}:
            probe = _probe_av(p, ext, asset_kind)
        elif asset_kind == "image":
            if ext in RAW_EXT:
                probe = _probe_raw(p, ext)
            elif ext == ".svg":
                probe = _probe_svg(p, ext)
            else:
                probe = _probe_image(p, ext)
        elif asset_kind == "epub":
            probe = _probe_epub(p, ext)
        elif asset_kind == "comic":
            probe = _probe_comic(p, ext)
        elif asset_kind == "ebook":
            kind = "book"
            probe = MediaProbe(
                family="ebook",
                asset_kind="ebook",
                format=_canonical_format(ext),
                ext=ext,
                summary=f"{_canonical_format(ext)} · 电子书 · {format_bytes(p.stat().st_size)}",
                suggested_kind=kind,
            )
        elif asset_kind == "text":
            family = family_for_asset_kind("text", p.name)
            kind = "novel" if ext == ".txt" else "docs"
            probe = MediaProbe(
                family=family,
                asset_kind="text",
                format=_canonical_format(ext),
                ext=ext,
                summary=f"{_canonical_format(ext)} · 文本 · {format_bytes(p.stat().st_size)}",
                suggested_kind=kind,
            )
        elif asset_kind == "subtitle":
            probe = MediaProbe(
                family="other",
                asset_kind="subtitle",
                format=_canonical_format(ext),
                ext=ext,
                summary=f"{_canonical_format(ext)} · 字幕 · {format_bytes(p.stat().st_size)}",
                suggested_kind=None,
            )
        elif asset_kind == "document":
            fmt = _canonical_format(ext)
            extra = ""
            if ext == ".pdf":
                extra = " 文档"
            probe = MediaProbe(
                family="document",
                asset_kind="document",
                format=fmt,
                ext=ext,
                summary=f"{fmt}{extra} · {format_bytes(p.stat().st_size)}",
                suggested_kind="docs",
            )
        else:
            fmt = _canonical_format(ext) or "未知"
            probe = MediaProbe(
                family="other",
                asset_kind="other",
                format=fmt,
                ext=ext,
                summary=f"{fmt} · 未识别文件类型 · {format_bytes(p.stat().st_size)}",
                suggested_kind="docs",
                warning="未识别文件类型，默认按资料收纳；可更换分类或移除",
            )
    except Exception as exc:  # 最后一层兜底
        probe = MediaProbe(
            family=family_for_asset_kind(asset_kind, p.name),
            asset_kind=asset_kind,
            format=_canonical_format(ext, "未知"),
            ext=ext,
            summary=f"{_canonical_format(ext, '未知')} · 无法读取信息",
            meta={"probe_error": str(exc)},
            suggested_kind=guess_kind_for_name(p.name) or "docs",
            warning="读取文件信息失败",
        )
    if probe.suggested_kind and not kind_accepts(probe.suggested_kind, probe.family):
        # 例如音频容器放在 .mp4 里：按实际流改成 music
        probe.suggested_kind = "music" if probe.family == "audio" else "docs"
    _apply_filename_hints(probe, p)
    return probe
