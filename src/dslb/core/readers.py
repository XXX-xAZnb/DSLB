"""内置阅读/播放的内容抽取：TXT、FB2/FBZ、EPUB（OPF spine + XHTML 清洗）、漫画归档、PDF。

内核原则：解析/渲染优先复用成熟组件（Qt 原生文本/富文本、Pillow/QImage、pypdfium2）；
这里只做内容源读取与最小清洗，不重写排版引擎。EPUB 进阶排版（foliate-js + QtWebEngine）留作后续增强。
"""
from __future__ import annotations

import base64
import gzip
import io
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import shell as shell_ops

TEXT_EXTS = {".txt", ".md", ".markdown", ".log", ".rst", ".text", ".csv", ".srt", ".fb2", ".fbz"}
COMIC_EXTS = {".cbz", ".zip", ".cbr", ".rar", ".cb7", ".7z", ".cbt", ".tar"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".avif"}

MODE_MEDIA = "media"
MODE_MUSIC = "music"
MODE_TEXT = "text"
MODE_EPUB = "epub"
MODE_PDF = "pdf"
MODE_MANGA = "manga"


def natural_key(text: str):
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", str(text or ""))]


def builtin_kind_for_asset(asset: dict | None, item_kind: str | None = None) -> str | None:
    """返回该资产可用的内置打开方式；None 表示仍按系统默认程序外部打开。"""
    if not asset:
        return None
    kind = str(asset.get("kind") or "").lower()
    suffix = Path(str(asset.get("original_name") or asset.get("rel_path") or "")).suffix.lower()
    if kind == "audio":
        return MODE_MUSIC
    if kind == "video":
        return MODE_MEDIA
    if kind == "epub" or suffix == ".epub":
        return MODE_EPUB
    if kind == "pdf" or suffix == ".pdf":
        return MODE_PDF
    if kind == "comic" or suffix in COMIC_EXTS:
        return MODE_MANGA
    if kind == "image" and str(item_kind or "") in ("manga", "comic"):
        return MODE_MANGA
    if kind == "text" or suffix in TEXT_EXTS:
        return MODE_TEXT
    return None


def can_open_builtin_asset(asset: dict | None, item_kind: str | None = None) -> bool:
    return builtin_kind_for_asset(asset, item_kind) is not None


# --------------------------------------------------------------------- text
_CHAPTER_PATTERNS = [
    re.compile(r"^\s*(第\s*[0-9零〇一二三四五六七八九十百千万两]+\s*[章节回卷集部篇话].*)$"),
    re.compile(r"^\s*(卷\s*[0-9零〇一二三四五六七八九十百千万两].*)$"),
    re.compile(r"^\s*((?:Chapter|CHAPTER|Ch\.?)\s*[0-9IVXLC]+.*)$"),
    re.compile(r"^\s*(序章|楔子|引子|前言|后记|尾声|番外).*$"),
]


def _decode_text_bytes(raw: bytes) -> tuple[str, str]:
    """按 BOM/常见中文编码探测字节文本。

    ``utf-16`` 在没有 BOM 时会把任意偶数长度字节按本机端序“成功”解码；
    GBK/GB18030 中文正文通常正好是偶数长度，若排在 utf-16 前会整段变成乱码。
    因此只有明确带 UTF-16 BOM 时才按 utf-16 解，其余情况先试 utf-8 再试中文编码。
    """
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "gb18030", "big5", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8?"


def read_text_auto(path: str | Path) -> tuple[str, str]:
    return _decode_text_bytes(Path(path).read_bytes())


@dataclass
class TextBook:
    text: str
    encoding: str
    chapters: list[tuple[str, int]] = field(default_factory=list)  # (title, line_no 0-based)

    def chapter_index_for_line(self, line: int) -> int:
        idx = 0
        for i, (_title, start) in enumerate(self.chapters):
            if line >= start:
                idx = i
            else:
                break
        return idx


def load_text_book(path: str | Path) -> TextBook:
    if Path(path).suffix.lower() in (".fb2", ".fbz"):
        return load_fb2_book(path)
    text, enc = read_text_auto(path)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    chapters: list[tuple[str, int]] = []
    for lineno, line in enumerate(text.split("\n")):
        stripped = line.strip()
        if not stripped or len(stripped) > 60:
            continue
        for pat in _CHAPTER_PATTERNS:
            m = pat.match(stripped)
            if m:
                title = " ".join(m.group(1).split())[:60]
                if not chapters or chapters[-1][1] != lineno:
                    chapters.append((title or f"第 {len(chapters) + 1} 章", lineno))
                break
    if not chapters:
        chapters = [("全文", 0)]
    return TextBook(text=text, encoding=enc, chapters=chapters)


def _fb2_local(tag: str) -> str:
    return str(tag).rsplit("}", 1)[-1].lower()


def _fb2_text(node: ET.Element) -> str:
    return " ".join("".join(node.itertext()).split())


def _fb2_child(node: ET.Element, name: str) -> ET.Element | None:
    for child in list(node):
        if _fb2_local(child.tag) == name:
            return child
    return None


def _fb2_xml_with_prefixes(raw: bytes) -> bytes:
    """兼容现实 FB2 的一个常见毛病：正文用了 l:href，根节点却只声明了 xlink 或未声明 l 前缀。"""
    root_start = raw.find(b"<FictionBook")
    if root_start < 0:
        return raw
    root_end = raw.find(b">", root_start)
    if root_end < 0:
        return raw
    root_tag = raw[root_start:root_end]
    additions = b""
    for prefix in (b"l", b"xlink"):
        used = re.search(rb"(?:<|\s)" + prefix + rb":[A-Za-z_]", raw) is not None
        declared = (b"xmlns:" + prefix + b"=") in root_tag
        if used and not declared:
            additions += b' xmlns:' + prefix + b'="http://www.w3.org/1999/xlink"'
    if not additions:
        return raw
    return raw[:root_end] + additions + raw[root_end:]


def load_fb2_book(path: str | Path) -> TextBook:
    """FB2/FBZ（FictionBook 2.0，gzip 可选）转成本地纯文本章节。

    支持 section/title/poem/table 等文本结构；嵌入的 base64 图片本版不渲染。
    """
    p = Path(path)
    try:
        raw = p.read_bytes()
        if p.suffix.lower() == ".fbz" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        root = ET.fromstring(_fb2_xml_with_prefixes(raw))
    except (OSError, EOFError, ET.ParseError) as exc:
        raise ValueError(f"FB2 文件损坏或无法解析：{p.name}（{exc}）") from exc
    if _fb2_local(root.tag) != "fictionbook":
        raise ValueError(f"不是有效的 FB2 文件：{p.name}")
    lines: list[str] = []
    chapters: list[tuple[str, int]] = []

    def add_line(text: str = "") -> None:
        lines.append(text)

    def add_para(text: str) -> None:
        if text:
            lines.append(text)
            add_line("")

    def walk_section(sec: ET.Element) -> None:
        title_el = _fb2_child(sec, "title")
        if title_el is not None:
            title = _fb2_text(title_el)
            if title:
                chapters.append((title[:80], len(lines)))
                add_para(title)
        for child in list(sec):
            if child is title_el:
                continue
            walk_node(child)

    def walk_node(node: ET.Element) -> None:
        tag = _fb2_local(node.tag)
        if tag in ("description", "binary", "image"):
            return
        if tag in ("p", "subtitle", "text-author", "date", "v", "a"):
            add_para(_fb2_text(node))
        elif tag == "empty-line":
            add_line("")
        elif tag == "section":
            walk_section(node)
        elif tag == "title":
            add_para(_fb2_text(node))
        elif tag == "table":
            for row in list(node):
                cells = [_fb2_text(cell) for cell in list(row) if _fb2_text(cell)]
                if cells:
                    add_para(" | ".join(cells))
        else:
            for child in list(node):
                walk_node(child)

    bodies = [c for c in list(root) if _fb2_local(c.tag) == "body"]
    for body in bodies:
        body_title_el = _fb2_child(body, "title")
        if body_title_el is not None:
            body_title = _fb2_text(body_title_el)
            if body_title:
                chapters.append((body_title[:80], len(lines)))
                add_para(body_title)
        for child in list(body):
            if child is body_title_el:
                continue
            walk_node(child)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        raise ValueError("FB2 没有可显示的正文")
    if not chapters:
        chapters.append(("正文", 0))
    return TextBook(text="\n".join(lines) + "\n", encoding="utf-8", chapters=chapters)


# --------------------------------------------------------------------- epub
def _decode_html(data: bytes) -> str:
    return _decode_text_bytes(data)[0]


def _strip_tags(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html or "")
    text = re.sub(r"&nbsp;", " ", text)
    return " ".join(text.split())


def _mime_for(name: str) -> str:
    ext = Path(name).suffix.lower()
    return {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
        ".webp": "image/webp", ".svg": "image/svg+xml", ".bmp": "image/bmp",
    }.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream"


def _epub_chapter_html(zf: zipfile.ZipFile, href: str, base_dir: str) -> str:
    target = posixpath.normpath(posixpath.join(base_dir, href))
    try:
        raw = zf.read(target)
    except KeyError:
        try:
            raw = zf.read(href)
            target = href
        except KeyError:
            return ""
    html = _decode_html(raw)
    html = re.sub(r"<\?xml[^>]*\?>", "", html, flags=re.I)
    html = re.sub(r"<!DOCTYPE[^>]*>", "", html, flags=re.I)
    html = re.sub(r"<script\b.*?</script>", "", html, flags=re.I | re.S)
    html = re.sub(r"<style\b.*?</style>", "", html, flags=re.I | re.S)
    html = re.sub(r"<head\b.*?</head>", "", html, flags=re.I | re.S)
    html = re.sub(r"\s+on\w+\s*=\s*(['\"]).*?\1", "", html, flags=re.I | re.S)
    chapter_dir = posixpath.dirname(target)

    def replace_img(match: re.Match) -> str:
        tag = match.group(0)
        src_m = re.search(r"""src\s*=\s*["']([^"']+)["']""", tag, flags=re.I)
        if not src_m:
            return ""
        src = src_m.group(1).strip()
        if src.startswith("data:"):
            return tag
        img_path = posixpath.normpath(posixpath.join(chapter_dir, src.split("#")[0].split("?")[0]))
        try:
            blob = zf.read(img_path)
        except KeyError:
            return ""
        ext = Path(img_path).suffix.lower()
        if ext == ".svg":
            # QTextDocument 不渲染内嵌 SVG：跳过（保持正文可读）
            return ""
        b64 = base64.b64encode(blob).decode("ascii")
        return f'<img src="data:{_mime_for(img_path)};base64,{b64}" />'

    html = re.sub(r"<img\b[^>]*>", replace_img, html, flags=re.I | re.S)
    return html.strip()


@dataclass
class EpubChapter:
    title: str
    href: str
    html: str
    text_len: int = 0


@dataclass
class EpubBook:
    title: str = ""
    creator: str = ""
    chapters: list[EpubChapter] = field(default_factory=list)


def _epub_opf_path(zf: zipfile.ZipFile) -> str:
    names = set(zf.namelist())
    opf_path = ""
    if "META-INF/container.xml" in names:
        try:
            croot = ET.fromstring(zf.read("META-INF/container.xml"))
            for elem in croot.iter():
                if elem.tag.rsplit("}", 1)[-1].lower() == "rootfile" and elem.attrib.get("full-path"):
                    opf_path = elem.attrib["full-path"].replace("\\", "/")
                    break
        except ET.ParseError:
            opf_path = ""
    if not opf_path or opf_path not in names:
        opf_path = next((n for n in zf.namelist() if n.lower().endswith(".opf")), "")
    return opf_path


def _epub_toc_titles(zf: zipfile.ZipFile, opf_path: str, base_dir: str,
                     manifest: dict[str, tuple[str, str]]) -> dict[str, str]:
    """优先读 EPUB2 NCX / EPUB3 nav，把目录标题映射到归一化后的 spine 文件路径。"""
    titles: dict[str, str] = {}

    def add(src: str, label: str, relative_to: str) -> None:
        src = (src or "").split("#")[0].split("?")[0].strip()
        label = " ".join((label or "").split())
        if not src or not label:
            return
        key = posixpath.normpath(posixpath.join(relative_to, src))
        titles.setdefault(key, label)

    ncx_candidates: list[str] = []
    for href, mtype in manifest.values():
        if "dtbncx" in (mtype or "").lower() or href.lower().endswith(".ncx"):
            ncx_candidates.append(posixpath.normpath(posixpath.join(base_dir, href)))
    for n in zf.namelist():
        if n.lower().endswith(".ncx") and n not in ncx_candidates:
            ncx_candidates.append(n)
    for ncx_path in ncx_candidates:
        try:
            nroot = ET.fromstring(zf.read(ncx_path))
        except Exception:
            continue
        ncx_dir = posixpath.dirname(ncx_path)
        for node in nroot.iter():
            if node.tag.rsplit("}", 1)[-1].lower() != "navpoint":
                continue
            label = ""
            src = ""
            for child in node.iter():
                lname = child.tag.rsplit("}", 1)[-1].lower()
                if lname == "text" and not label:
                    label = (child.text or "").strip()
                elif lname == "content" and not src:
                    src = child.attrib.get("src", "")
            if label and src:
                add(src, label, ncx_dir)
        if titles:
            return titles

    # EPUB3 nav（可选）：只在 NCX 没有给出标题时兜底
    nav_candidates = [
        posixpath.normpath(posixpath.join(base_dir, href))
        for href, mtype in manifest.values()
        if "xhtml" in (mtype or "").lower() and "nav" in href.lower()
    ]
    for nav_path in nav_candidates:
        try:
            text = _decode_html(zf.read(nav_path))
        except KeyError:
            continue
        nav_dir = posixpath.dirname(nav_path)
        for m in re.finditer(r'<a\b[^>]*\bhref\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>', text, flags=re.I | re.S):
            add(m.group(1), _strip_tags(m.group(2)), nav_dir)
    return titles


def load_epub_book(path: str | Path) -> EpubBook:
    """按 OPF container → manifest → spine 读取章节 HTML（图片转 data URI，移除脚本/样式）。"""
    zf = zipfile.ZipFile(path)
    try:
        names = set(zf.namelist())
        opf_path = ""
        if "META-INF/container.xml" in names:
            try:
                croot = ET.fromstring(zf.read("META-INF/container.xml"))
                for elem in croot.iter():
                    if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                        opf_path = elem.attrib["full-path"].replace("\\", "/")
                        break
            except ET.ParseError:
                opf_path = ""
        if not opf_path or opf_path not in names:
            opf_path = next((n for n in zf.namelist() if n.lower().endswith(".opf")), "")
        if not opf_path:
            raise ValueError("EPUB 内没有找到 OPF 包文件")
        oroot = ET.fromstring(zf.read(opf_path))
        base_dir = posixpath.dirname(opf_path)
        # namespace-insensitive local-name helpers
        def local(tag: str) -> str:
            return tag.rsplit("}", 1)[-1].lower()

        manifest: dict[str, tuple[str, str]] = {}
        title = creator = ""
        for elem in oroot.iter():
            lname = local(elem.tag)
            if lname == "title" and not title:
                title = (elem.text or "").strip()
            elif lname == "creator" and not creator:
                creator = (elem.text or "").strip()
            elif lname == "item" and elem.attrib.get("id") and elem.attrib.get("href"):
                manifest[elem.attrib["id"]] = (elem.attrib["href"], elem.attrib.get("media-type", ""))
        spine_hrefs: list[str] = []
        for elem in oroot.iter():
            if local(elem.tag) == "itemref" and elem.attrib.get("idref"):
                item = manifest.get(elem.attrib["idref"])
                if item:
                    spine_hrefs.append(item[0])
        if not spine_hrefs:
            spine_hrefs = [href for href, mtype in manifest.values() if "html" in mtype or href.lower().endswith((".xhtml", ".html", ".htm"))]
        toc_titles = _epub_toc_titles(zf, opf_path, base_dir, manifest)
        chapters: list[EpubChapter] = []
        for idx, href in enumerate(spine_hrefs):
            raw_target = posixpath.normpath(posixpath.join(base_dir, href))
            try:
                raw = zf.read(raw_target)
            except KeyError:
                raw = zf.read(href) if href in names else b""
            if not raw:
                continue
            decoded = _decode_html(raw)
            t_m = re.search(r"<title[^>]*>(.*?)</title>", decoded, flags=re.I | re.S)
            h_m = re.search(r"<h[1-3][^>]*>(.*?)</h[1-3]>", decoded, flags=re.I | re.S)
            chap_title = _strip_tags((t_m and t_m.group(1)) or (h_m and h_m.group(1)) or "")
            toc_title = toc_titles.get(raw_target) or toc_titles.get(posixpath.normpath(posixpath.join(base_dir, href)))
            if toc_title:
                chap_title = toc_title
            if not chap_title:
                chap_title = f"第 {idx + 1} 章"
            html = _epub_chapter_html(zf, href, base_dir)
            if not html or not _strip_tags(html):
                continue
            chapters.append(EpubChapter(title=chap_title[:80], href=href, html=html, text_len=len(_strip_tags(html))))
        if not chapters:
            raise ValueError("EPUB 没有可显示的章节")
        return EpubBook(title=title, creator=creator, chapters=chapters)
    finally:
        zf.close()


def epub_is_fixed_layout(path: str | Path) -> bool:
    """识别固定版式/漫画 EPUB（OPF meta rendition:layout = pre-paginated）。"""
    try:
        with zipfile.ZipFile(path) as zf:
            opf_path = _epub_opf_path(zf)
            if not opf_path:
                return False
            oroot = ET.fromstring(zf.read(opf_path))
        for elem in oroot.iter():
            if elem.tag.rsplit("}", 1)[-1].lower() != "meta":
                continue
            prop = (elem.attrib.get("property") or "").lower()
            value = (elem.text or "").strip().lower()
            if prop == "rendition:layout" and value == "pre-paginated":
                return True
            if prop.endswith("layout-pre-paginated"):
                return True
        return False
    except Exception:
        return False


class EpubComicBook:
    """固定版式画册/漫画 EPUB：按 spine 顺序取出每个 XHTML 页的首张图片，按需解码。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.display_name = self.path.name
        self._zip: zipfile.ZipFile | None = zipfile.ZipFile(self.path)
        self._names: list[str] = []
        self.page_count = 0
        try:
            zf = self._zip
            names = set(zf.namelist())
            opf_path = _epub_opf_path(zf)
            if not opf_path:
                raise ValueError("EPUB 内没有找到 OPF 包文件")
            base_dir = posixpath.dirname(opf_path)
            oroot = ET.fromstring(zf.read(opf_path))
            manifest: dict[str, str] = {}
            spine: list[str] = []
            for elem in oroot.iter():
                lname = elem.tag.rsplit("}", 1)[-1].lower()
                if lname == "item" and elem.attrib.get("id") and elem.attrib.get("href"):
                    manifest[elem.attrib["id"]] = elem.attrib["href"]
                elif lname == "itemref" and elem.attrib.get("idref"):
                    href = manifest.get(elem.attrib["idref"])
                    if href:
                        spine.append(href)
            if not spine:
                spine = [h for h in manifest.values() if h.lower().endswith((".xhtml", ".html", ".htm"))]
            for href in spine:
                page_path = posixpath.normpath(posixpath.join(base_dir, href))
                try:
                    raw = zf.read(page_path)
                except KeyError:
                    continue
                html = _decode_html(raw)
                m = re.search(r'<img\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', html, flags=re.I | re.S)
                if not m:
                    m = re.search(r'<image\b[^>]*(?:xlink:href|href|src)\s*=\s*["\']([^"\']+)["\']', html, flags=re.I | re.S)
                if not m:
                    continue
                src = m.group(1).strip().split("#")[0].split("?")[0]
                if not src or src.startswith("data:"):
                    continue
                img_path = posixpath.normpath(posixpath.join(posixpath.dirname(page_path), src))
                if img_path in names:
                    self._names.append(img_path)
            self.page_count = len(self._names)
            if self.page_count == 0:
                raise ValueError("EPUB 中没有可显示的图片页")
        except Exception:
            self.close()
            raise

    def page_names(self) -> list[str]:
        return list(self._names)

    def page_bytes(self, index: int) -> bytes:
        if self._zip is None:
            raise RuntimeError("漫画 EPUB 已关闭")
        return self._zip.read(self._names[index])

    def page_image(self, index: int):
        return _decode_image_bytes(self.page_bytes(index))

    def close(self) -> None:
        if self._zip is not None:
            try:
                self._zip.close()
            except Exception:
                pass
            self._zip = None
        self.page_count = 0


# -------------------------------------------------------------------- comic
def _decode_image_bytes(data: bytes):
    from PySide6.QtGui import QImage

    img = QImage()
    if img.loadFromData(data) and not img.isNull():
        return img
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as pil:
            if pil.mode not in ("RGB", "RGBA"):
                pil = pil.convert("RGBA" if "A" in pil.getbands() else "RGB")
            out = io.BytesIO()
            pil.save(out, format="PNG")
        img2 = QImage()
        if img2.loadFromData(out.getvalue()) and not img2.isNull():
            return img2
    except Exception:
        pass
    return None


class ComicBook:
    """漫画页源：CBZ/ZIP、CB7/7Z、CBT/TAR、文件夹/多 image 资产；按需解码页面。"""

    def __init__(self, vault_root: str | Path, assets: list[dict], *, item_id: str = ""):
        self.root = Path(vault_root)
        self.item_id = item_id
        self._zip: zipfile.ZipFile | None = None
        self._tar: tarfile.TarFile | None = None
        self._tar_members: list[tarfile.TarInfo] = []
        self._seven_tmp: str = ""
        self._rar_tmp: str = ""
        self._names: list[str] = []
        self._paths: list[Path] = []
        self._archive_kind = ""
        self.display_name = ""
        comic_assets = [a for a in assets if str(a.get("kind") or "").lower() == "comic"]
        image_assets = [a for a in assets if str(a.get("kind") or "").lower() == "image"]
        if len(comic_assets) == 1 and (not image_assets or len(assets) == 1):
            asset = comic_assets[0]
            path = shell_ops.asset_path(self.root, asset)
            self.display_name = path.name
            suffix = path.suffix.lower()
            try:
                with open(path, "rb") as fh:
                    magic = fh.read(8)
            except OSError:
                magic = b""
            is_rar_magic = magic.startswith(b"Rar!\x1a\x07")
            is_zip_magic = magic.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))
            is_7z_magic = magic.startswith(b"7z\xbc\xaf\x27\x1c")
            is_7z = suffix in (".cb7", ".7z") or is_7z_magic
            is_tar = suffix in (".cbt", ".tar") or (not is_zip_magic and not is_7z_magic and not is_rar_magic and tarfile.is_tarfile(path))
            is_zip = suffix in (".cbz", ".zip") or is_zip_magic
            is_rar = suffix in (".cbr", ".rar") or is_rar_magic
            if is_zip and zipfile.is_zipfile(path):
                self._archive_kind = "zip"
                self._zip = zipfile.ZipFile(path)
                names = [
                    n for n in self._zip.namelist()
                    if not n.endswith("/") and Path(n).suffix.lower() in IMAGE_EXTS
                    and not n.startswith("__MACOSX/") and not Path(n).name.startswith("._")
                ]
                self._names = sorted(names, key=natural_key)
            elif is_7z:
                self._load_7z(path)
            elif is_tar and tarfile.is_tarfile(path):
                self._archive_kind = "tar"
                self._tar = tarfile.open(path, "r:*")
                members = [
                    m for m in self._tar.getmembers()
                    if m.isfile() and Path(m.name).suffix.lower() in IMAGE_EXTS
                    and not m.name.startswith("__MACOSX/") and not Path(m.name).name.startswith("._")
                ]
                members.sort(key=lambda m: natural_key(m.name))
                self._tar_members = members
                self._names = [m.name for m in members]
            elif is_rar:
                self._load_rar(path)
            elif suffix in (".cbz", ".zip", ".cb7", ".7z", ".cbt", ".tar"):
                raise RuntimeError(f"漫画归档损坏或无法识别：{path.name}")
            else:
                # 单一图片类 comic 或已解开的目录
                if path.is_dir():
                    self._archive_kind = "images"
                    self._paths = sorted(
                        [p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS],
                        key=lambda p: natural_key(p.relative_to(path).as_posix()),
                    )
                elif path.is_file():
                    self._archive_kind = "image"
                    self._paths = [path]
            if (self._zip is None and self._tar is None and not self._paths
                    and suffix in (".cbz", ".zip", ".cb7", ".7z", ".cbt", ".tar")):
                raise RuntimeError(f"漫画归档损坏或无法识别：{path.name}")
        else:
            self._archive_kind = "images"
            self._paths = [shell_ops.asset_path(self.root, a) for a in image_assets]
            self._paths = [p for p in self._paths if p.exists()]
            self._paths.sort(key=lambda p: natural_key(str(p.name)))
            self.display_name = self._paths[0].name if self._paths else ""
        if self._zip is not None or self._tar is not None:
            self.page_count = len(self._names)
        else:
            self.page_count = len(self._paths)
        if self.page_count == 0:
            self.close()
            raise RuntimeError("漫画归档中没有找到可显示的图片页（支持 jpg/png/webp/gif/bmp）")

    def _load_7z(self, path: Path) -> None:
        try:
            import py7zr
        except Exception as exc:  # pragma: no cover - optional dependency
            raise RuntimeError("读取 CB7/7Z 需要已经安装的 py7zr") from exc
        if not py7zr.is_7zfile(path):
            raise RuntimeError(f"CB7/7Z 归档损坏或无法识别：{path.name}")
        self._archive_kind = "7z"
        with py7zr.SevenZipFile(path, "r") as zf:
            names = [
                n for n in zf.getnames()
                if Path(n).suffix.lower() in IMAGE_EXTS
                and not n.startswith("__MACOSX/") and not Path(n).name.startswith("._")
            ]
        names.sort(key=natural_key)
        if not names:
            raise RuntimeError("CB7/7Z 漫画归档中没有找到可显示的图片页")
        tmp = tempfile.mkdtemp(prefix="dslb_cb7_")
        self._seven_tmp = tmp
        try:
            with py7zr.SevenZipFile(path, "r") as zf:
                zf.extract(path=tmp, targets=names)
            root = Path(tmp).resolve()
            paths: list[Path] = []
            for name in names:
                p = (root / name).resolve()
                if root in p.parents and p.is_file():
                    paths.append(p)
            self._paths = paths
        except Exception:
            self.close()
            raise

    @staticmethod
    def _7zip_exe() -> Path:
        return Path(__file__).resolve().parent.parent / "vendor" / "7zip" / "7z.exe"

    @classmethod
    def _run_7zip(cls, args: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
        exe = cls._7zip_exe()
        if not exe.is_file():
            raise RuntimeError("缺少内置 7-Zip 解压组件（vendor/7zip/7z.exe），无法读取 CBR/RAR")
        kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "stdin": subprocess.DEVNULL,
            "timeout": timeout,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            return subprocess.run([str(exe), *args], **kwargs)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("RAR 解压超时，归档可能损坏或过大") from exc
        except OSError as exc:
            raise RuntimeError(f"无法启动内置 7-Zip：{exc}") from exc

    @staticmethod
    def _7z_error_text(proc: subprocess.CompletedProcess) -> str:
        out = (proc.stderr or b"").decode("utf-8", "replace").strip()
        if not out:
            out = (proc.stdout or b"").decode("utf-8", "replace").strip()
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        return " / ".join(lines[-3:])[:240] or f"7z 退出码 {proc.returncode}"

    def _load_rar(self, path: Path) -> None:
        """CBR/RAR：调用随附的官方 7-Zip 命令行将图片解到临时目录，关闭时清理。"""
        self._archive_kind = "rar"
        proc = self._run_7zip(["l", "-slt", "-ba", "-sccUTF-8", "--", str(path)])
        if proc.returncode != 0:
            raise RuntimeError(f"无法打开 RAR/CBR 归档（损坏或格式不支持）：{path.name}；{self._7z_error_text(proc)}")
        raw_names: list[str] = []
        for line in (proc.stdout or b"").decode("utf-8", "replace").splitlines():
            if line.startswith("Path = "):
                name = line[7:].strip()
                if (name and Path(name).suffix.lower() in IMAGE_EXTS
                        and not name.startswith("__MACOSX/")
                        and not Path(name).name.startswith("._")):
                    raw_names.append(name)
        if not raw_names:
            raise RuntimeError("CBR/RAR 漫画归档中没有找到可显示的图片页")
        tmp = tempfile.mkdtemp(prefix="dslb_rar_")
        self._rar_tmp = tmp
        try:
            patterns = [f"*.{ext.lstrip('.')}" for ext in sorted(IMAGE_EXTS)]
            proc = self._run_7zip(
                ["x", "-y", "-r", "-sccUTF-8", f"-o{tmp}", "--", str(path), *patterns],
                timeout=300,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"RAR/CBR 解压失败（可能需要密码或归档损坏）：{path.name}；{self._7z_error_text(proc)}"
                )
            root = Path(tmp).resolve()
            paths: list[Path] = []
            for p in root.rglob("*"):
                if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
                    continue
                rp = p.resolve()
                if root in rp.parents:
                    paths.append(rp)
            paths.sort(key=lambda p: natural_key(p.relative_to(root).as_posix()))
            if not paths:
                raise RuntimeError("RAR/CBR 归档中没有找到可显示的图片页")
            self._paths = paths
        except Exception:
            self.close()
            raise

    def page_names(self) -> list[str]:
        if self._zip is not None or self._tar is not None:
            return list(self._names)
        return [p.name for p in self._paths]

    def page_bytes(self, index: int) -> bytes:
        if self._zip is not None:
            return self._zip.read(self._names[index])
        if self._tar is not None:
            member = self._tar_members[index]
            fh = self._tar.extractfile(member)
            if fh is None:
                return b""
            try:
                return fh.read()
            finally:
                fh.close()
        return self._paths[index].read_bytes()

    def page_image(self, index: int):
        return _decode_image_bytes(self.page_bytes(index))

    def close(self) -> None:
        if self._zip is not None:
            try:
                self._zip.close()
            except Exception:
                pass
            self._zip = None
        if self._tar is not None:
            try:
                self._tar.close()
            except Exception:
                pass
            self._tar = None
        self._tar_members = []
        if self._seven_tmp:
            shutil.rmtree(self._seven_tmp, ignore_errors=True)
            self._seven_tmp = ""
        if self._rar_tmp:
            shutil.rmtree(self._rar_tmp, ignore_errors=True)
            self._rar_tmp = ""
        self.page_count = 0


class PdfBook:
    """PDF 页源：pypdfium2 + Pillow 渲染成 QImage。"""

    def __init__(self, path: str | Path):
        import pypdfium2 as pdfium

        self.path = Path(path)
        self._doc = pdfium.PdfDocument(str(self.path))
        self.page_count = len(self._doc)
        if self.page_count == 0:
            raise RuntimeError("PDF 没有页面")
        self.display_name = self.path.name

    def page_image(self, index: int, target_width: int = 900):
        from PySide6.QtGui import QImage

        page = self._doc[index]
        width_pt, _height_pt = page.get_size()
        scale = max(0.3, float(max(200, target_width)) / max(72.0, float(width_pt)))
        pil = page.render(scale=scale).to_pil()
        if pil.mode != "RGB":
            pil = pil.convert("RGB")
        data = pil.tobytes("raw", "RGB")
        img = QImage(data, pil.width, pil.height, pil.width * 3, QImage.Format.Format_RGB888).copy()
        page.close()
        return img

    def page_size_pt(self, index: int) -> tuple[float, float]:
        """返回指定页的 PDF 点尺寸（宽, 高），用于适应页面计算。"""
        page = self._doc[index]
        try:
            width_pt, height_pt = page.get_size()
            return float(width_pt), float(height_pt)
        finally:
            page.close()

    def close(self) -> None:
        try:
            self._doc.close()
        except Exception:
            pass
