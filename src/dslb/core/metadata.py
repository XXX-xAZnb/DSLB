"""基础元数据抽取：EPUB(OPF)、音频内嵌标签(mutagen)、视频容器标签(PyAV)。"""
from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

try:  # 音频标签：复用成熟库 mutagen（MP3/FLAC/M4A/OGG/APE/WAV/ASF 等）
    import mutagen
except Exception:  # pragma: no cover
    mutagen = None

try:  # 视频容器标签/时长：复用 PyAV（FFmpeg 封装，MP4/MKV/AVI/MOV/WEBM 等）
    import av
except Exception:  # pragma: no cover
    av = None

from .kinds import asset_kind_for_name

_DC_NS = "http://purl.org/dc/elements/1.1/"
_CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"


def _dc_text(root: ET.Element, tag: str) -> str:
    node = root.find(f".//{{{_DC_NS}}}{tag}")
    if node is None or node.text is None:
        return ""
    return " ".join(node.text.split()).strip()


def extract_epub_metadata(path: str | Path) -> dict:
    """从 EPUB 的 container.xml -> OPF 读 dc:title / creator / description / language。"""
    try:
        with zipfile.ZipFile(path) as zf:
            opf_name = None
            if "META-INF/container.xml" in zf.namelist():
                croot = ET.fromstring(zf.read("META-INF/container.xml"))
                for elem in croot.iter():
                    if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                        opf_name = elem.attrib["full-path"]
                        break
            if not opf_name:
                opf_name = next((n for n in zf.namelist() if n.lower().endswith(".opf")), None)
            if not opf_name:
                return {}
            oroot = ET.fromstring(zf.read(opf_name))
    except (
        OSError, zipfile.BadZipFile, ET.ParseError, KeyError,
        RuntimeError, NotImplementedError,
    ):
        # 加密条目/不支持的压缩方式（RuntimeError/NotImplementedError）只让该文件无元数据，
        # 不能把整批导入/回填中断。
        return {}
    meta: dict = {}
    title = _dc_text(oroot, "title")
    creator = _dc_text(oroot, "creator")
    description = _dc_text(oroot, "description")
    language = _dc_text(oroot, "language")
    if title:
        meta["title"] = title
    if creator:
        meta["creator"] = creator
    if description:
        meta["description"] = description
    if language:
        meta["language"] = language
    return meta


def _clean(value) -> str:
    """把 mutagen 的值列表/ID3 帧/bytes/数字统一为可读文本。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts: list[str] = []
        for item in value:
            text = _clean(item)
            if text and text not in parts:
                parts.append(text)
        return " / ".join(parts)
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore").replace("\x00", "").strip()
    if hasattr(value, "text") and not isinstance(value, str):
        try:
            return _clean(value.text)
        except Exception:
            pass
    if isinstance(value, (int, float)):
        return str(value)
    return str(value).replace("\x00", "").strip()


# 不同容器/标签体系的常见字段别名（全部按小写匹配）
_AUDIO_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("title", "tit2", "\xa9nam", "wm/title", "dc:title", "entity"),
    "artist": ("artist", "tpe1", "\xa9art", "author", "wm/artist", "dc:creator"),
    "albumartist": ("albumartist", "album artist", "album_artist", "aart", "tpe2", "wm/albumartist"),
    "album": ("album", "talb", "\xa9alb", "wm/albumtitle"),
    "composer": ("composer", "tcom", "\xa9wrt", "wm/composer"),
    "genre": ("genre", "tcon", "\xa9gen", "wm/genre"),
    "date": ("date", "year", "tyer", "tdrc", "\xa9day", "wm/year", "originaldate"),
    "track": ("tracknumber", "track", "trck", "trkn", "wm/tracknumber"),
    "disc": ("discnumber", "disc", "tpos", "disk", "wm/partofset"),
    "comment": ("comment", "comm", "\xa9cmt", "wm/comments"),
    "description": ("description", "desc", "ldes", "wm/subtitle"),
}


def _norm_tags(tags_obj) -> dict[str, str]:
    out: dict[str, str] = {}
    if not tags_obj:
        return out
    try:
        keys = list(tags_obj.keys())
    except Exception:
        return out
    for key in keys:
        try:
            value = _clean(tags_obj[key])
        except Exception:
            continue
        if not value:
            continue
        low = str(key).strip().lower()
        out.setdefault(low, value)
    return out


def _pick(tags: dict[str, str], names: tuple[str, ...]) -> str:
    for name in names:
        val = tags.get(name)
        if val:
            return val
    return ""


def _audio_fields(tags: dict[str, str]) -> dict:
    values = {field: _pick(tags, aliases) for field, aliases in _AUDIO_ALIASES.items()}
    result: dict = {}
    if values["title"]:
        result["title"] = values["title"]
    creator = values["artist"] or values["albumartist"] or values["composer"]
    if creator:
        result["creator"] = creator
        result["artist"] = values["artist"] or creator
    if values["albumartist"]:
        result["albumartist"] = values["albumartist"]
    if values["album"]:
        result["album"] = values["album"]
    if values["composer"]:
        result["composer"] = values["composer"]
    if values["genre"]:
        result["genre"] = values["genre"]
    if values["date"]:
        result["date"] = values["date"]
    if values["track"]:
        result["track"] = values["track"]
    if values["disc"]:
        result["disc"] = values["disc"]
    comment = values["comment"] or values["description"]
    if comment:
        result["description"] = comment
        result["comment"] = comment
    return result


def extract_audio_metadata(path: str | Path) -> dict:
    """读取音频内嵌标签（标题/艺术家/专辑作者/专辑/流派/年份/曲号/注释）与音频参数。"""
    if mutagen is None:
        return {}
    easy = None
    try:
        easy = mutagen.File(str(path), easy=True)
    except Exception:
        easy = None
    tags = _norm_tags(getattr(easy, "tags", None) if easy is not None else None)
    result = _audio_fields(tags)
    # easy 模式没拿到的字段：尝试读取原始帧（ID3 TIT2/TPE1…、MP4 \xa9nam、Vorbis 等）补齐
    if not result.get("title") or not result.get("creator") or not result.get("album"):
        try:
            raw = mutagen.File(str(path))
            raw_tags = _norm_tags(getattr(raw, "tags", None) if raw is not None else None)
            merged = dict(raw_tags)
            merged.update({k: v for k, v in tags.items() if v})
            extra = _audio_fields(merged)
            for key, value in extra.items():
                result.setdefault(key, value)
            if easy is None:
                easy = raw
        except Exception:
            pass
    info = getattr(easy, "info", None) if easy is not None else None
    if info is not None:
        for key, attr in (
            ("duration", "length"), ("bitrate", "bitrate"), ("sample_rate", "sample_rate"), ("channels", "channels"),
        ):
            try:
                value = getattr(info, attr, None)
                if isinstance(value, (int, float)) and value > 0:
                    result.setdefault(key, float(value) if key == "duration" else int(value))
            except Exception:
                pass
    return result


# 视频容器常用通用标签别名（FFmpeg/PyAV 容器 metadata）
_VIDEO_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("title", "display_title", "displaytitle", "name", "movie_name", "showtitle"),
    "artist": ("artist", "author", "performer", "director", "album_artist", "albumartist"),
    "album": ("album", "set"),
    "composer": ("composer", "writer", "screenplay", "lyricist"),
    "genre": ("genre", "category"),
    "date": ("date", "year", "creation_time", "originaldate"),
    "track": ("track", "tracknumber", "episode_sort", "episode"),
    "disc": ("disc", "discnumber", "season", "season_number"),
    "comment": ("comment", "notes", "note"),
    "description": ("description", "synopsis", "summary", "plot", "long_description", "content_set"),
}


def extract_video_metadata(path: str | Path) -> dict:
    """读取视频容器内嵌标签（标题/作者/专辑/简介/年份/集号）与时长。"""
    if av is None:
        return {}
    try:
        with av.open(str(path)) as container:
            raw = dict(container.metadata or {})
            tags = {
                str(k).strip().lower(): _clean(v)
                for k, v in raw.items()
                if _clean(v)
            }
            values = {field: _pick(tags, aliases) for field, aliases in _VIDEO_ALIASES.items()}
            result: dict = {}
            if values["title"]:
                result["title"] = values["title"]
            creator = values["artist"] or values["composer"]
            if creator:
                result["creator"] = creator
                result["artist"] = values["artist"] or creator
            if values["album"]:
                result["album"] = values["album"]
            if values["composer"]:
                result["composer"] = values["composer"]
            if values["genre"]:
                result["genre"] = values["genre"]
            if values["date"]:
                result["date"] = values["date"]
            if values["track"]:
                result["track"] = values["track"]
            if values["disc"]:
                result["disc"] = values["disc"]
            desc = values["description"] or values["comment"]
            if desc:
                result["description"] = desc
            if values["comment"]:
                result["comment"] = values["comment"]
            try:
                dur = container.duration
                if dur:
                    result["duration"] = float(dur) / float(av.time_base)
            except Exception:
                pass
            return result
    except Exception:
        return {}


def extract_metadata(path: str | Path) -> dict:
    suffix = Path(path).suffix.lower()
    if suffix == ".epub":
        return extract_epub_metadata(path)
    try:
        kind = asset_kind_for_name(Path(path).name)
    except Exception:
        kind = ""
    if kind == "audio":
        return extract_audio_metadata(path)
    if kind == "video":
        return extract_video_metadata(path)
    return {}


def backfill_embedded_metadata(catalog, vault_root: str | Path) -> int:
    """给历史已导入但尚未带内嵌标签的音频/视频/EPUB 回填元数据（幂等；只补空字段）。

    - 资产 meta_json：合并内嵌字段 + embedded 原样保留；
    - 条目：单文件标题若等于原文件名 stem 则替换为内嵌标题；作者/简介为空才补；
    - 多文件合集保留条目名（文件夹名），只补作者/简介/媒体 meta。
    """
    import json as _json

    root = Path(vault_root)
    try:
        rows = catalog.conn.execute(
            "SELECT id, item_id, kind, rel_path, original_name, meta_json FROM assets "
            "WHERE kind IN ('audio', 'video', 'epub') ORDER BY id"
        ).fetchall()
    except Exception:
        return 0
    changed = 0
    for r in rows:
        try:
            meta = _json.loads(r["meta_json"] or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except (TypeError, ValueError):
            meta = {}
        if meta.get("embedded"):
            continue
        rel = str(r["rel_path"] or "")
        if not rel:
            continue
        try:
            from .shell import vault_path

            path = vault_path(root, rel)
        except ValueError:
            continue
        if not path.is_file():
            continue
        try:
            embedded = extract_metadata(path)
        except Exception:
            embedded = {}
        if not embedded:
            continue
        patch = {k: v for k, v in embedded.items() if not meta.get(k)}
        patch["embedded"] = embedded
        try:
            catalog.update_asset_meta(int(r["id"]), patch)
        except Exception:
            continue
        changed += 1
        item_id = str(r["item_id"])
        item = catalog.get_item(item_id)
        if not item:
            continue
        stem = Path(str(r["original_name"] or path.name)).stem
        updates: dict = {}
        emb_title = str(embedded.get("title") or "").strip()
        if emb_title and str(item.get("title") or "") in (stem, path.name, str(r["original_name"] or "")):
            updates["title"] = emb_title
        if embedded.get("creator") and not str(item.get("creator") or "").strip():
            updates["creator"] = str(embedded["creator"])
        if embedded.get("description") and not str(item.get("description") or "").strip():
            updates["description"] = str(embedded["description"])
        try:
            if updates:
                catalog.update_item(item_id, **updates)
            catalog.merge_item_meta(item_id, patch)
        except Exception:
            pass
    return changed
