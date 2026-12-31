"""内容类型、媒体形态、扩展名规则与内置分类定义。

媒体形态（media family）是文件本身被探测出的物理形态；内容分类（category）是用户确认的归属分区。
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

# 内容分类（顺序即侧栏顺序）：key -> 中文显示名
KINDS: dict[str, str] = {
    "anime": "番剧",
    "movie": "电影",
    "series": "剧集",
    "home_video": "个人视频",
    "photo": "照片",
    "manga": "漫画",
    "novel": "小说",
    "book": "书籍",
    "music": "音乐",
    "docs": "资料",
}
KIND_ORDER: tuple[str, ...] = tuple(KINDS)
KIND_PREFIX: dict[str, str] = {
    "anime": "ani",
    "movie": "mov",
    "series": "ser",
    "home_video": "hvd",
    "photo": "pho",
    "manga": "mng",
    "novel": "nov",
    "book": "bok",
    "music": "mus",
    "docs": "doc",
}

FAMILY_LABELS: dict[str, str] = {
    "video": "视频",
    "image": "图片",
    "audio": "音频",
    "comic": "漫画归档",
    "ebook": "电子书",
    "text": "文本",
    "document": "文档",
    "other": "未知",
}

# 某分类可接受/预期的媒体形态（用于导入弹窗的"形态不符"提示，不强制阻止）
ALLOWED_FAMILIES: dict[str, set[str]] = {
    "anime": {"video"},
    "movie": {"video"},
    "series": {"video"},
    "home_video": {"video"},
    "photo": {"image"},
    "manga": {"comic", "image"},
    "novel": {"text", "ebook"},
    "book": {"ebook", "document"},
    "music": {"audio"},
    "docs": {"document", "text", "image", "ebook", "other"},
}

# 自定义分类按 categories.family 决定可接受的媒体形态；
# 内置分类仍优先使用上面更细的 ALLOWED_FAMILIES（例如 docs 可收多形态）。
FAMILY_ALLOWED: dict[str, set[str]] = {
    "video": {"video"},
    "image": {"image"},
    "audio": {"audio"},
    "comic": {"comic", "image"},
    "ebook": {"ebook", "document"},
    "text": {"text", "ebook"},
    "document": {"document", "text", "image", "ebook", "other"},
    "other": set(FAMILY_LABELS),
}

VIDEO_EXT = {
    ".mp4", ".m4v", ".mkv", ".webm", ".avi", ".mov", ".ts", ".m2ts", ".mts", ".flv",
    ".wmv", ".mpg", ".mpeg", ".mpe", ".mpv", ".vob", ".ogv", ".ogm", ".3gp", ".3g2",
    ".asf", ".rmvb", ".rm", ".f4v", ".mxf", ".divx", ".xvid", ".dv", ".m2v", ".m1v",
    ".m2t", ".wtv", ".dvr-ms", ".amv",
}
AUDIO_EXT = {
    ".mp3", ".flac", ".m4a", ".m4b", ".wav", ".ogg", ".opus", ".aac", ".ape", ".wma",
    ".alac", ".aiff", ".aif", ".aifc", ".mka", ".amr", ".3ga", ".ac3", ".eac3", ".dts",
    ".wv", ".dsf", ".dff", ".tta", ".tak", ".mpc", ".mp2", ".mp1", ".caf", ".au", ".oga",
    ".spx", ".w64", ".bwf",
}
COMIC_EXT = {".cbz", ".cbr", ".cb7", ".cbt", ".cba"}
EPUB_EXT = {".epub"}
EBOOK_EXT = {
    ".epub", ".mobi", ".azw", ".azw3", ".azw4", ".prc", ".pdb", ".fb2", ".fbz", ".djvu",
    ".djv", ".lit", ".lrf", ".lrx", ".pml", ".rb", ".snb", ".tcr", ".umd", ".kfx", ".ibooks",
}
# 相机 RAW / 手机 RAW：统一按照片（image）识别，用 rawpy/LibRaw 读尺寸
RAW_EXT = {
    ".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".orf",
    ".rw2", ".raf", ".pef", ".srw", ".x3f", ".3fr", ".erf", ".mrw", ".kdc", ".dcr",
    ".mef", ".mos", ".rwl", ".iiq", ".rwz", ".bay", ".raw",
}
TEXT_EXT = {".txt", ".md", ".markdown", ".rst", ".org", ".adoc", ".asciidoc"}
DOC_EXT = {
    ".pdf", ".doc", ".docx", ".docm", ".dot", ".dotx", ".xls", ".xlsx", ".xlsm", ".xlsb",
    ".xlt", ".xltx", ".ppt", ".pptx", ".pptm", ".pps", ".ppsx", ".pot", ".potx", ".rtf",
    ".odt", ".ods", ".odp", ".odg", ".tex", ".latex", ".wps", ".wpt", ".et", ".ett",
    ".dps", ".dpt", ".pages", ".numbers", ".key", ".vsd", ".vsdx", ".pub", ".xps", ".oxps",
    ".chm", ".hlp", ".html", ".htm", ".xhtml", ".mht", ".mhtml", ".eml", ".msg", ".csv",
    ".tsv", ".json", ".xml", ".yaml", ".yml", ".toml", ".ipynb", ".fodt", ".fods", ".fodp",
    ".typ",
}
SUBTITLE_EXT = {
    ".ass", ".ssa", ".srt", ".vtt", ".sub", ".idx", ".sup", ".smi", ".sami", ".lrc",
    ".ttml", ".dfxp", ".sbv", ".usf", ".pjs", ".mpl", ".mpl2", ".scc",
}
IMAGE_EXT = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".apng", ".webp", ".gif", ".bmp", ".dib",
    ".avif", ".heic", ".heif", ".hif", ".jxl", ".jp2", ".j2k", ".jpf", ".jpx", ".jpm",
    ".mj2", ".tif", ".tiff", ".svg", ".ico", ".cur", ".tga", ".exr", ".hdr", ".pic",
    ".psd", ".psb", ".dds", ".qoi", ".pcx", ".ppm", ".pgm", ".pbm", ".pnm", ".xbm", ".xpm",
} | RAW_EXT

# 资产（文件）类型：给 assets.kind、探测与后续播放器判断用
_ASSET_EXT: dict[str, set[str]] = {
    "video": VIDEO_EXT,
    "audio": AUDIO_EXT,
    "comic": COMIC_EXT,
    "epub": EPUB_EXT,
    "ebook": EBOOK_EXT - EPUB_EXT,
    "text": TEXT_EXT,
    "document": DOC_EXT,
    "subtitle": SUBTITLE_EXT,
    "image": IMAGE_EXT,
}
EXT_TO_ASSET: dict[str, str] = {ext: kind for kind, exts in _ASSET_EXT.items() for ext in exts}
SUPPORTED_EXT: frozenset[str] = frozenset(EXT_TO_ASSET)

# 判断主导内容时不计入的伴随文件
SIDECAR_ASSET_KINDS = {"subtitle"}

_SERIES_RE = re.compile(r"(?i)(?:s\d{1,2}\s*e\d{1,2}|season\s*\d+|第\s*\d+\s*[集话話季]|ep?\s*\d{1,3}\b)")
_HOME_RE = re.compile(r"(?i)^(?:vid|pxl|mvimg|img|mov|mvi|dji|gopr|gx\d{2}|gh\d{2})[_\- ]?\d")


def asset_kind_for_name(name: str) -> str:
    """按扩展名给出资产类型；未知扩展名返回 'other'。"""
    suffix = PurePosixPath(name).suffix.lower()
    return EXT_TO_ASSET.get(suffix, "other")


def family_for_asset_kind(asset_kind: str, name: str = "") -> str:
    """资产类型 -> 媒体形态（text 细分：.txt 归文本，.md/.rst 归文档）。"""
    if asset_kind == "text":
        suffix = PurePosixPath(name).suffix.lower() if name else ".txt"
        return "text" if suffix == ".txt" else "document"
    if asset_kind in {"video", "image", "audio", "comic", "ebook", "document", "subtitle"}:
        return asset_kind if asset_kind != "subtitle" else "other"
    return "other"


def quick_family_for_name(name: str) -> str:
    return family_for_asset_kind(asset_kind_for_name(name), name)


def allowed_families_for(kind: str, category_family: str | None = None) -> set[str]:
    """分类允许的媒体形态集合；自定义分类回退到 categories.family 对应集合。"""
    allowed = ALLOWED_FAMILIES.get(kind)
    if allowed is not None:
        return allowed
    return FAMILY_ALLOWED.get(str(category_family or "other"), set(FAMILY_LABELS))


def kind_accepts(kind: str, family: str, *, category_family: str | None = None) -> bool:
    allowed = allowed_families_for(kind, category_family)
    if not allowed:
        return True
    return family in allowed


def _classify_video_names(names: list[str]) -> str:
    if names and all(_HOME_RE.search(PurePosixPath(n).name) for n in names):
        return "home_video"
    if any(_SERIES_RE.search(PurePosixPath(n).name) for n in names):
        return "series"
    return "movie"


def guess_kind_for_paths(names: list[str]) -> str | None:
    """按文件名列表猜测建议的内容分类（UI 的默认建议，用户可改）。"""
    counts: dict[str, int] = {}
    video_names: list[str] = []
    for name in names:
        suffix = PurePosixPath(name).suffix.lower()
        ak = asset_kind_for_name(name)
        if ak in SIDECAR_ASSET_KINDS or ak == "other":
            continue
        if ak == "video":
            video_names.append(name)
            continue
        if ak == "image":
            hint = "photo"
        elif ak == "audio":
            hint = "music"
        elif ak == "comic":
            hint = "manga"
        elif ak in ("epub", "ebook"):
            hint = "book"
        elif ak == "text":
            hint = "novel" if suffix == ".txt" else "docs"
        elif ak == "document":
            hint = "docs"
        else:
            hint = "docs"
        counts[hint] = counts.get(hint, 0) + 1
    non_image = {k: v for k, v in counts.items() if k != "photo"}
    if non_image:
        order = {k: i for i, k in enumerate(KIND_ORDER)}
        return max(non_image, key=lambda k: (non_image[k], -order.get(k, 99)))
    if video_names:
        return _classify_video_names(video_names)
    if counts.get("photo"):
        return "photo"
    return None


def guess_kind_for_name(name: str) -> str | None:
    return guess_kind_for_paths([name])


def suggest_video_kind(name: str) -> str:
    """视频文件名启发式：个人拍摄 > 剧集模式 > 电影。"""
    if _HOME_RE.search(PurePosixPath(name).name):
        return "home_video"
    if _SERIES_RE.search(PurePosixPath(name).name):
        return "series"
    return "movie"
