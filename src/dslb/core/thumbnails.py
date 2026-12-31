"""条目缩略图/封面：照片、视频帧、漫画封面、EPUB 封面、音频内嵌封面、RAW 内嵌预览。

缓存放在 <Vault>/.vault/thumbs/<item_id>.jpg；生成失败标记 items.cover_rel='-'（下次不再重复尝试重活）。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

from .catalog import Catalog
from .kinds import IMAGE_EXT, KINDS, RAW_EXT

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except Exception:  # pragma: no cover
    Image = None
    ImageDraw = None
    ImageFont = None
    ImageOps = None

try:
    import av as _av
except Exception:  # pragma: no cover
    _av = None

try:
    import rawpy as _rawpy
except Exception:  # pragma: no cover
    _rawpy = None

from .detect import _is_attached_pic

MAX_SIDE = 480
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif", ".heic", ".heif"}
# 占位封面色板（按分类）：0.31 起无内嵌封面/抽帧失败也有可辨识占位图，而非只剩分类小图标。
_COVER_ACCENTS: dict[str, tuple[str, str]] = {
    "anime": ("#123152", "#5CA3FF"),
    "movie": ("#2B203F", "#D59BFF"),
    "series": ("#2E2335", "#FFA27A"),
    "home_video": ("#123A3A", "#69E2D0"),
    "photo": ("#16324A", "#7EC8FF"),
    "manga": ("#3D2736", "#FF9DBB"),
    "novel": ("#3A2B1B", "#FFD18C"),
    "book": ("#26325A", "#B8C7FF"),
    "music": ("#242A58", "#9BB4FF"),
    "docs": ("#1D3540", "#8AD9EC"),
}
_DEFAULT_ACCENT = ("#21344A", "#9CC8FF")


def _to_rgb_limited(img, max_side: int):
    """转 RGB、白底合成透明、等比缩到 max_side 内。"""
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:
        pass
    try:
        if getattr(img, "is_animated", False):
            img.seek(0)
    except Exception:
        pass
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        img = bg
    else:
        img = img.convert("RGB")
    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return img


def _to_rgb_resized(img):
    """缩略图用：等比缩到 MAX_SIDE 内。"""
    return _to_rgb_limited(img, MAX_SIDE)


class ThumbnailService:
    def __init__(self, catalog: Catalog, vault_root: str | Path):
        self.catalog = catalog
        self.root = Path(vault_root).expanduser().resolve()
        self.thumbs_dir = self.root / ".vault" / "thumbs"

    def _full(self, rel: str) -> Path:
        from .shell import vault_path

        return vault_path(self.root, rel)

    def clear_cache(self) -> int:
        """清理缩略图缓存并重置 cover_rel（含失败标记），下次刷新按需重生成；返回删除图片数。"""
        removed = 0
        if self.thumbs_dir.exists():
            for p in sorted(self.thumbs_dir.glob("*.jpg")):
                try:
                    p.unlink()
                    removed += 1
                except OSError:
                    pass
            for p in sorted(self.thumbs_dir.glob("*.part")):
                try:
                    p.unlink()
                except OSError:
                    pass
        self.catalog.reset_cover_rels()
        return removed

    def ensure_thumbnail(self, item_id: str, *, force: bool = False) -> str | None:
        """返回相对 Vault 的缩略图路径（如 .vault/thumbs/xxx.jpg）；失败返回 None 并记 cover_rel='-'。

        手动封面存在时优先渲染手动封面；0.31 起无封面条目生成占位封面，
        旧失败标记 '-' 也会重试（不再永久停在分类图标）。
        """
        item = self.catalog.get_item(item_id)
        if item is None or Image is None:
            return None
        rel = item.get("cover_rel")
        if not force:
            if rel and rel != "-":
                if self._full(rel).exists():
                    return rel
                # 缓存文件被删：重新生成
        img = self._render_cover(item, self.catalog.list_assets(item_id))
        if img is None:
            self._set_cover(item_id, "-")
            return None
        try:
            self.thumbs_dir.mkdir(parents=True, exist_ok=True)
            target = self.thumbs_dir / f"{item_id}.jpg"
            tmp = target.with_name(target.name + ".part")
            img.save(tmp, format="JPEG", quality=84, optimize=True)
            os.replace(tmp, target)
            return self._set_cover(item_id, f".vault/thumbs/{target.name}")
        except Exception:
            return None

    def _set_cover(self, item_id: str, rel: str | None) -> str | None:
        try:
            self.catalog.set_cover_rel(item_id, rel)
        except Exception:
            pass
        return rel

    # --------------------------------------------------------------- selection
    @staticmethod
    def _meta(item: dict) -> dict:
        try:
            meta = json.loads(item.get("meta_json") or "{}")
            return meta if isinstance(meta, dict) else {}
        except (TypeError, ValueError):
            return {}

    def manual_cover_rel(self, item_id: str) -> str | None:
        item = self.catalog.get_item(item_id)
        if item is None:
            return None
        meta = self._meta(item)
        if meta.get("cover_mode") == "manual" and meta.get("cover_manual_rel"):
            return str(meta["cover_manual_rel"])
        return None

    def is_manual_cover(self, item_id: str) -> bool:
        return bool(self.manual_cover_rel(item_id))

    def scraped_cover_rel(self, item_id: str) -> str | None:
        item = self.catalog.get_item(item_id)
        if item is None:
            return None
        meta = self._meta(item)
        if meta.get("cover_mode") == "scraped" and meta.get("cover_scraped_rel"):
            return str(meta["cover_scraped_rel"])
        return None

    def has_explicit_cover(self, item_id: str) -> bool:
        """手动封面或刮削封面：都属于显式封面，自动封面不会覆盖。"""
        return bool(self.manual_cover_rel(item_id) or self.scraped_cover_rel(item_id))

    def invalidate_cache(self, item_id: str) -> None:
        """只清缓存缩略图与 cover_rel；保留手动封面原件和元数据。"""
        try:
            (self.thumbs_dir / f"{item_id}.jpg").unlink(missing_ok=True)
        except OSError:
            pass
        self._set_cover(item_id, None)

    def _covers_dir(self) -> Path:
        return self.root / ".vault" / "covers"

    def _remove_manual_cover_files(self, item_id: str) -> None:
        covers = self._covers_dir()
        if covers.exists():
            for p in covers.glob(f"{item_id}.*"):
                try:
                    p.unlink()
                except OSError:
                    pass

    def set_manual_cover(self, item_id: str, source: str | Path) -> str:
        """把手动选图复制入库内 .vault/covers/<id>.<ext> 并优先作为条目封面。"""
        item = self.catalog.get_item(item_id)
        if item is None:
            raise ValueError(f"条目不存在: {item_id}")
        src = Path(source)
        if not src.is_file():
            raise ValueError(f"封面文件不存在: {src}")
        if Image is None:
            raise RuntimeError("Pillow 不可用，无法设置封面")
        try:
            with Image.open(src) as im:
                im.load()
                fmt = (im.format or "").lower()
        except Exception as exc:
            raise ValueError(f"不是可识别的图片文件：{exc}") from exc
        suffix = src.suffix.lower()
        if suffix not in _IMAGE_SUFFIXES:
            suffix = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "gif": ".gif"}.get(fmt, ".jpg")
        covers = self._covers_dir()
        covers.mkdir(parents=True, exist_ok=True)
        self._remove_manual_cover_files(item_id)
        dest = covers / f"{item_id}{suffix}"
        shutil.copyfile(src, dest)
        rel = f".vault/covers/{dest.name}"
        self.catalog.set_item_meta_keys(
            item_id,
            {"cover_mode": "manual", "cover_manual_rel": rel},
            remove=("cover_scraped_rel", "cover_scraped_source"),
        )
        self.invalidate_cache(item_id)
        return rel

    def set_scraped_cover(self, item_id: str, data: bytes, *, source: dict | None = None) -> str:
        """保存刮削来源封面为库内副本并优先作为封面；不清除本地标签/字段。"""
        item = self.catalog.get_item(item_id)
        if item is None:
            raise ValueError(f"条目不存在: {item_id}")
        if Image is None:
            raise RuntimeError("Pillow 不可用，无法保存封面")
        if not data:
            raise ValueError("封面数据为空")
        try:
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                rgb = _to_rgb_limited(im, 1200)
        except Exception as exc:
            raise ValueError(f"不是可识别的封面图片：{exc}") from exc
        covers = self._covers_dir()
        covers.mkdir(parents=True, exist_ok=True)
        dest = covers / f"{item_id}.jpg"
        # 用隐藏临时名，避免被 _remove_manual_cover_files 的 `<item_id>.*` glob 误删。
        tmp = covers / f".{item_id}.jpg.part"
        try:
            rgb.save(tmp, format="JPEG", quality=90, optimize=True)
            self._remove_manual_cover_files(item_id)
            os.replace(tmp, dest)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        rel = f".vault/covers/{dest.name}"
        patch: dict[str, Any] = {"cover_mode": "scraped", "cover_scraped_rel": rel}
        if source:
            patch["cover_scraped_source"] = dict(source)
        self.catalog.set_item_meta_keys(item_id, patch, remove=("cover_manual_rel",))
        self.invalidate_cache(item_id)
        return rel

    def restore_auto_cover(self, item_id: str) -> None:
        """恢复自动封面：移除手动/刮削封面标记与库内封面副本，下次刷新重新抽取/生成占位。"""
        item = self.catalog.get_item(item_id)
        if item is None:
            raise ValueError(f"条目不存在: {item_id}")
        self.catalog.set_item_meta_keys(
            item_id,
            remove=("cover_mode", "cover_manual_rel", "cover_scraped_rel", "cover_scraped_source"),
        )
        self._remove_manual_cover_files(item_id)
        self.invalidate_cache(item_id)

    def _render_cover(self, item: dict, assets: list[dict]):
        meta = self._meta(item)
        mode = str(meta.get("cover_mode") or "")
        explicit_rel = ""
        if mode == "manual":
            explicit_rel = str(meta.get("cover_manual_rel") or "")
        elif mode == "scraped":
            explicit_rel = str(meta.get("cover_scraped_rel") or "")
        if explicit_rel:
            explicit = self._image_from_file(self._full(explicit_rel))
            if explicit is not None:
                return explicit
        ordered = sorted(assets, key=lambda a: (0 if a.get("role") in ("main", "cover") else 1, a["id"]))
        # 1) 图片资产（照片、海报/封面图、漫画页）优先
        for a in ordered:
            if a["kind"] == "image":
                img = self._image_from_file(self._full(a["rel_path"]))
                if img is not None:
                    return img
        # 2) 视频抽帧
        for a in ordered:
            if a["kind"] == "video":
                img = self._frame_from_video(self._full(a["rel_path"]))
                if img is not None:
                    return img
        # 3) 漫画归档封面
        for a in ordered:
            if a["kind"] == "comic":
                img = self._cover_from_zip(self._full(a["rel_path"]))
                if img is not None:
                    return img
        # 4) EPUB 内嵌封面
        for a in ordered:
            if a["kind"] == "epub":
                img = self._cover_from_zip(self._full(a["rel_path"]))
                if img is not None:
                    return img
        # 5) 音频内嵌封面
        for a in ordered:
            if a["kind"] == "audio":
                img = self._cover_from_audio(self._full(a["rel_path"]))
                if img is not None:
                    return img
        # 6) 无内嵌封面/抽取失败：按分类配色 + 标题/作者生成占位封面
        return self._render_placeholder(item)

    @staticmethod
    def _placeholder_font(size: int, bold: bool = False):
        if ImageFont is None:
            return None
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates = (
            ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "arialbd.ttf") if bold
            else ("msyh.ttc", "simhei.ttf", "simsun.ttc", "arial.ttf")
        )
        for name in candidates:
            p = fonts_dir / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    continue
        try:
            return ImageFont.load_default()
        except Exception:
            return None

    @staticmethod
    def _wrap_placeholder(draw, text: str, font, max_width: int, max_lines: int) -> list[str]:
        text = " ".join(str(text or "").split())
        if not text:
            return []
        lines: list[str] = []
        cur = ""
        for ch in text:
            candidate = cur + ch
            try:
                width = draw.textlength(candidate, font=font)
            except Exception:
                width = len(candidate) * 20
            if width <= max_width or not cur:
                cur = candidate
            else:
                lines.append(cur)
                cur = ch
                if len(lines) >= max_lines:
                    break
        if len(lines) < max_lines and cur:
            lines.append(cur)
        if len(lines) == max_lines and "".join(lines) != text:
            last = lines[-1]
            while last and draw.textlength(last + "…", font=font) > max_width:
                last = last[:-1]
            lines[-1] = last + "…"
        return lines

    def _render_placeholder(self, item: dict):
        """纯 Pillow 占位封面：分类配色渐变、几何纹理、分类标签、标题/作者。"""
        if Image is None or ImageDraw is None:
            return None
        try:
            w, h = 480, 360
            kind = str(item.get("kind") or "docs")
            bg, accent = _COVER_ACCENTS.get(kind, _DEFAULT_ACCENT)
            bg_rgb = tuple(int(bg[i:i + 2], 16) for i in (1, 3, 5))
            ac_rgb = tuple(int(accent[i:i + 2], 16) for i in (1, 3, 5))
            img = Image.new("RGB", (w, h), bg_rgb)
            d = ImageDraw.Draw(img, "RGBA")
            # 纵向渐变
            dark = tuple(max(0, int(c * 0.62)) for c in bg_rgb)
            for y in range(h):
                t = y / (h - 1)
                col = tuple(int(dark[k] * (1 - t) + bg_rgb[k] * t) for k in range(3))
                d.line((0, y, w, y), fill=col)
            # 轻纹理：斜线与半透明圆环，不遮挡标题
            for i in range(-4, 9):
                d.line((i * 76 - 60, h, i * 76 + 170, 0), fill=ac_rgb + (16,), width=2)
            d.ellipse((w - 210, -150, w + 90, 150), outline=ac_rgb + (60,), width=20)
            d.ellipse((w - 160, -100, w + 40, 100), outline=ac_rgb + (34,), width=10)
            d.ellipse((-120, h - 190, 170, h + 100), outline=ac_rgb + (30,), width=16)
            label = KINDS.get(kind, kind)
            # 分类胶囊
            badge_font = self._placeholder_font(20, bold=True)
            if badge_font is not None:
                bw = int(d.textlength(label, font=badge_font)) + 34
                d.rounded_rectangle((30, 30, 30 + bw, 68), radius=10, fill=(8, 14, 24, 165), outline=ac_rgb + (170,), width=2)
                d.text((47, 39), label, font=badge_font, fill=(236, 242, 252, 235))
            # 标题（最多 3 行）+ 作者
            title = str(item.get("title") or "未命名")
            creator = str(item.get("creator") or "").strip()
            title_font = self._placeholder_font(36, bold=True)
            if title_font is not None:
                lines = self._wrap_placeholder(d, title, title_font, 402, 3)
                line_h = 48
                block_h = max(1, len(lines)) * line_h
                start_y = 118 + max(0, (162 - block_h) // 2)
                for idx, line in enumerate(lines):
                    d.text((39, start_y + idx * line_h), line, font=title_font, fill=(245, 248, 255, 242))
            if creator:
                creator_font = self._placeholder_font(21, bold=False)
                if creator_font is not None:
                    c_lines = self._wrap_placeholder(d, creator, creator_font, 380, 1)
                    if c_lines:
                        d.text((40, 300), c_lines[0], font=creator_font, fill=(214, 226, 244, 210))
            # 底部强调线 + 小标记
            d.rectangle((0, h - 6, w, h), fill=ac_rgb + (225,))
            d.rectangle((40, 286, 78, 290), fill=ac_rgb + (230,))
            return img
        except Exception:
            return None

    # ------------------------------------------------------------------ loaders
    def _image_from_file(self, path: Path):
        if not path.exists():
            return None
        ext = path.suffix.lower()
        try:
            if ext in RAW_EXT:
                if _rawpy is None:
                    return None
                with _rawpy.imread(str(path)) as raw:
                    thumb = raw.extract_thumb()
                if thumb.format == _rawpy.ThumbFormat.JPEG:
                    img = Image.open(io.BytesIO(thumb.data))
                elif thumb.format == _rawpy.ThumbFormat.BITMAP:
                    img = thumb.data
                else:
                    return None
                img.load()
                return _to_rgb_resized(img)
            with Image.open(path) as im:
                im.load()
                return _to_rgb_resized(im)
        except Exception:
            return None

    def _frame_from_video(self, path: Path):
        if _av is None or not path.exists():
            return None
        try:
            with _av.open(str(path)) as container:
                stream = next(
                    (s for s in container.streams.video if not _is_attached_pic(s)), None
                )
                if stream is None:
                    return None
                frame = None
                try:
                    if container.duration:
                        container.seek(int(container.duration * 0.1), backward=True, any_frame=False)
                    frame = next(container.decode(stream), None)
                except Exception:
                    frame = None
                if frame is None:
                    try:
                        container.seek(0)
                        frame = next(container.decode(stream), None)
                    except Exception:
                        frame = None
                if frame is None:
                    return None
                img = frame.to_image()
                img.load()
                return _to_rgb_resized(img)
        except Exception:
            return None

    def _cover_from_zip(self, path: Path):
        if not path.exists():
            return None
        try:
            if not zipfile.is_zipfile(path):
                return None
            with zipfile.ZipFile(path) as zf:
                names = [
                    n
                    for n in zf.namelist()
                    if not n.endswith("/")
                    and "__MACOSX" not in n
                    and Path(n).suffix.lower() in _IMAGE_SUFFIXES
                ]
                if not names:
                    return None
                preferred = [n for n in names if "cover" in Path(n).name.lower() or "封面" in Path(n).name]
                ranked = preferred + [n for n in sorted(names) if n not in preferred]
                for name in ranked[:6]:
                    try:
                        with Image.open(io.BytesIO(zf.read(name))) as im:
                            im.load()
                            return _to_rgb_resized(im)
                    except Exception:
                        continue
        except Exception:
            return None
        return None

    def _cover_from_audio(self, path: Path):
        if not path.exists():
            return None
        try:
            import mutagen

            audio = mutagen.File(str(path))
            if audio is None:
                return None
            pictures = getattr(audio, "pictures", None)
            if pictures:
                with Image.open(io.BytesIO(pictures[0].data)) as im:
                    im.load()
                    return _to_rgb_resized(im)
            tags = getattr(audio, "tags", None)
            if tags:
                for key in tags.keys():
                    data = tags[key]
                    if str(key).startswith("APIC"):
                        with Image.open(io.BytesIO(data.data)) as im:
                            im.load()
                            return _to_rgb_resized(im)
                    if str(key) == "covr":
                        raw = data[0] if isinstance(data, (list, tuple)) else data
                        with Image.open(io.BytesIO(bytes(raw))) as im:
                            im.load()
                            return _to_rgb_resized(im)
        except Exception:
            return None
        return None
