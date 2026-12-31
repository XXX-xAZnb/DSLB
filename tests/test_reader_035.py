"""0.35.0 阅读器增强：FB2/FBZ、自定义字体导入、标注导出。"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import time
from pathlib import Path

import pytest
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from dslb.core import readers as readers_core
from dslb.core.reader_export import write_annotations_export
from dslb.core.vault import Vault
from dslb.ui.reader_theme import custom_fonts_dir


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _settle(qapp, ms=160):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        qapp.processEvents()
        time.sleep(0.008)


def _add_text_asset(vault: Vault, item_id: str, title: str, filename: str, fmt: str,
                    content: bytes, *, kind: str = "text", creator: str = "测试作者"):
    vault.catalog.create_item("novel", title, item_id=item_id, creator=creator)
    rel = f"library/novel/{item_id}/{filename}"
    target = vault.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    vault.catalog.add_asset(
        item_id, role="main", kind=kind, rel_path=rel, original_name=filename,
        format=fmt, size=len(content), sha256=hashlib.sha256(content).hexdigest(), meta={},
    )
    return int(vault.catalog.list_assets(item_id)[-1]["id"])


FB2_XML = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <description><title-info><book-title>星辰之间的信</book-title>
    <author><first-name>测试</first-name><last-name>作者</last-name></author>
  </title-info></description>
  <body>
    <title><p>序章</p></title>
    <section>
      <title><p>第一章 初见</p></title>
      <p>第一段正文，主角在窗边读着一封信。</p>
      <empty-line/>
      <p>第二段正文，<emphasis>斜体</emphasis>与 <strong>强调</strong>都合并为文本。</p>
    </section>
    <section>
      <title><p>第二章 再会</p></title>
      <p>第二章内容，故事继续向前。</p>
    </section>
  </body>
</FictionBook>
"""


def test_fb2_and_fbz_open_as_text_with_chapters(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    iid = "nov_fb2_001"
    _add_text_asset(vault, iid, "星辰之间的信", "stars.fb2", "fb2", FB2_XML.encode("utf-8"), kind="ebook")
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(1000, 720)
    dlg.show()
    _settle(qapp, 260)
    try:
        assert dlg.mode == readers_core.MODE_TEXT
        assert dlg._text_book is not None
        text = dlg._text_book.text
        assert "第一章 初见" in text and "第二章 再会" in text
        assert "主角在窗边读着一封信" in text
        assert "斜体与 强调都合并为文本" in text or "斜体" in text and "强调" in text
        titles = [t for t, _ in dlg._text_book.chapters]
        assert "第一章 初见" in titles and "第二章 再会" in titles
        assert dlg.chapter_combo.count() >= 2
        assert "序章" in [dlg.chapter_combo.itemText(i) for i in range(dlg.chapter_combo.count())]
    finally:
        if dlg.isVisible():
            dlg.done(0)
        _settle(qapp, 100)

    fbz_id = "nov_fbz_001"
    _add_text_asset(vault, fbz_id, "星辰之间的信（压缩）", "stars.fbz", "fbz",
                    gzip.compress(FB2_XML.encode("utf-8")), kind="ebook")
    book = readers_core.load_text_book(vault.root / "library" / "novel" / fbz_id / "stars.fbz")
    assert "第二章内容，故事继续向前。" in book.text
    dlg2 = ReaderDialog(vault.catalog, vault.root, fbz_id)
    dlg2.resize(1000, 720)
    dlg2.show()
    _settle(qapp, 260)
    try:
        assert dlg2.mode == readers_core.MODE_TEXT
        assert "星辰之间的信" not in dlg2._text_book.text or "第一章 初见" in dlg2._text_book.text
        assert "第二章内容" in dlg2._text_book.text
    finally:
        if dlg2.isVisible():
            dlg2.done(0)


def test_custom_font_import_persists_and_updates_combo(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    source = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf"
    if not source.is_file():
        pytest.skip("系统没有 arial.ttf，跳过字体导入验证")
    iid = "nov_font_001"
    _add_text_asset(vault, iid, "字体测试", "font.txt", "txt", "这是一段用来预览导入字体的文字。\n".encode("utf-8"))
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(1000, 720)
    dlg.show()
    _settle(qapp, 220)
    try:
        assert hasattr(dlg, "btn_import_font")
        family = dlg._import_font_file(str(source))
        assert family
        assert any(p.name.startswith("arial") for p in custom_fonts_dir().iterdir())
        assert dlg._prefs.font_family == family
        assert dlg.font_combo.currentText() == family
        dlg.done(0)
        _settle(qapp, 120)
    finally:
        if dlg.isVisible():
            dlg.close()
    dlg2 = ReaderDialog(vault.catalog, vault.root, iid)
    dlg2.resize(1000, 720)
    dlg2.show()
    _settle(qapp, 220)
    try:
        assert dlg2._prefs.font_family == family
        assert any(dlg2.font_combo.itemText(i) == family for i in range(dlg2.font_combo.count()))
    finally:
        if dlg2.isVisible():
            dlg2.done(0)


def test_fb2_tolerates_undeclared_l_href_prefix(vault):
    xml = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:xlink="http://www.w3.org/1999/xlink">
  <body><section><title><p>链接章节</p></title>
    <p>外部链接：<a l:href="https://example.invalid/book">项目主页</a>。</p>
  </section></body>
</FictionBook>
"""
    iid = "nov_fb2_link_prefix_001"
    _add_text_asset(vault, iid, "链接测试", "links.fb2", "fb2", xml.encode("utf-8"))
    book = readers_core.load_text_book(vault.root / "library" / "novel" / iid / "links.fb2")
    assert "链接章节" in [t for t, _ in book.chapters]
    assert "外部链接：项目主页" in book.text


def test_font_size_change_affects_rendered_text_under_global_stylesheet(qapp, vault):
    """主程序 apply_theme 的 QTextEdit 全局字号不能把纯文本/FB2 阅读器的字号钉死。"""
    from dslb.ui.reader_dialog import ReaderDialog

    iid = "nov_font_size_css_001"
    text = "这是字号回归测试正文，用来检查真实渲染高度变化。\n" * 14
    _add_text_asset(vault, iid, "字号回归测试", "font-size.txt", "txt", text.encode("utf-8"), kind="text")
    old_stylesheet = qapp.styleSheet()
    # 与真实主程序 apply_theme 中的通用输入框规则一致：旧版会覆盖 QTextBrowser#readerPane 的 QFont
    qapp.setStyleSheet("QTextEdit, QPlainTextEdit { font-size: 13px; }")
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(1000, 720)
    dlg.show()
    _settle(qapp, 260)
    try:
        doc = dlg.text_view.document()
        before = doc.size().height()
        QTest.mouseClick(dlg.btn_appearance, Qt.MouseButton.LeftButton)
        _settle(qapp, 120)
        QTest.mouseClick(dlg.btn_font_plus, Qt.MouseButton.LeftButton)
        _settle(qapp, 260)
        after = doc.size().height()
        assert dlg._prefs.font_size == 18 and dlg.lbl_font_size.text() == "18"
        assert after > before + 10, f"字号变化未反映到渲染文档：{before:.1f} -> {after:.1f}"
    finally:
        if dlg.isVisible():
            dlg.done(0)
        _settle(qapp, 80)
        qapp.setStyleSheet(old_stylesheet)


def test_annotation_export_markdown_and_json(qapp, vault, tmp_path):
    from dslb.ui.reader_dialog import ReaderDialog

    iid = "nov_export_001"
    _add_text_asset(vault, iid, "导出测试书", "export.txt", "txt",
                    "第一段用来做高亮的文字。\n第二段用来写批注。\n".encode("utf-8"))
    assets = vault.catalog.list_assets(iid)
    aid = int(assets[-1]["id"])
    vault.catalog.add_annotation(iid, aid, "highlight", {
        "quote": "第一段用来做高亮的文字。", "note": "这段写得很好", "color": "yellow",
        "chapter_title": "第一章 测试", "percent": 12.5, "created_at": 1766800000000,
    })
    vault.catalog.add_annotation(iid, aid, "note", {
        "quote": "第二段用来写批注。", "note": "记住这里", "chapter_title": "第一章 测试",
        "percent": 33.0, "created_at": 1766800100000,
    })
    vault.catalog.add_annotation(iid, aid, "bookmark", {
        "chapter_title": "第二章 结束", "label": "重要位置", "percent": 80.0, "created_at": 1766800200000,
    })
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(1000, 720)
    dlg.show()
    _settle(qapp, 220)
    try:
        assert hasattr(dlg, "btn_export_annotations")
        md = tmp_path / "book-notes.md"
        js = tmp_path / "book-notes.json"
        dlg._export_annotations_to_path(md)
        dlg._export_annotations_to_path(js)
        md_text = md.read_text(encoding="utf-8")
        assert "# 导出测试书 · 阅读标注" in md_text
        assert "作者：测试作者" in md_text
        assert "高亮 · 第一章 测试" in md_text and "批注 · 第一章 测试" in md_text
        assert "书签 · 第二章 结束" in md_text
        assert "这段写得很好" in md_text and "记住这里" in md_text and "重要位置" in md_text
        assert "颜色：黄色" in md_text and "位置：13%" in md_text
        data = json.loads(js.read_text(encoding="utf-8"))
        assert data["title"] == "导出测试书" and data["creator"] == "测试作者"
        assert data["count"] == 3 and len(data["annotations"]) == 3
        kinds = {a["kind"] for a in data["annotations"]}
        assert kinds == {"highlight", "note", "bookmark"}
        hl = next(a for a in data["annotations"] if a["kind"] == "highlight")
        assert hl["note"] == "这段写得很好" and hl["color"] == "yellow" and hl["chapter"] == "第一章 测试"
    finally:
        if dlg.isVisible():
            dlg.done(0)
    direct = tmp_path / "direct.json"
    write_annotations_export(direct, "空书", "", [])
    assert json.loads(direct.read_text(encoding="utf-8"))["count"] == 0
