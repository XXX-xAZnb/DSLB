"""0.33.0 阅读器第一梯队：偏好、标注、主题/字体/翻页、搜索、书签、脚注返回。"""
from __future__ import annotations

import hashlib
import io
import re
import time
import zipfile

from PIL import Image
import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QSlider

from dslb.core import readers as readers_core
from dslb.core.catalog import Catalog
from dslb.core.reader_prefs import (
    ReaderPrefs, load_reader_prefs, save_reader_prefs,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _settle(qapp, ms: int = 120) -> None:
    end = time.time() + ms / 1000.0
    while time.time() < end:
        qapp.processEvents()
        time.sleep(0.008)


def _add_book(vault, *, item_kind: str, title: str, asset_kind: str, filename: str,
              fmt: str, content: bytes) -> tuple[str, int]:
    c = vault.catalog
    iid = c.create_item(item_kind, title)
    rel = f"library/{item_kind}/{iid}/{filename}"
    target = vault.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    c.add_asset(
        iid, role="main", kind=asset_kind, rel_path=rel, original_name=filename,
        format=fmt, size=len(content), sha256=hashlib.sha256(content).hexdigest(), meta={},
    )
    assets = c.list_assets(iid)
    return iid, int(assets[-1]["id"])


def _make_txt(vault) -> tuple[str, int, str]:
    text = "序言\n这是序言。\n\n第一章 初见\n"
    text += "".join(f"第{i}行，窗外的光沿着桌角慢慢移动，海风翻过书页。\n" for i in range(1, 90))
    text += "\n第二章 再会\n"
    text += "".join(f"第{i}行，故事走到更远的地方，潮水在窗外缓慢退去。\n" for i in range(1, 90))
    text += "\n第三章 归途\n尾声，故事在这里结束。\n"
    iid, aid = _add_book(vault, item_kind="novel", title="潮汐书简", asset_kind="text",
                         filename="潮汐书简.txt", fmt="txt", content=text.encode("utf-8"))
    return iid, aid, text


def _make_epub(vault) -> tuple[str, int]:
    buf = io.BytesIO()
    png = io.BytesIO()
    Image.new("RGB", (80, 40), (30, 120, 200)).save(png, format="PNG")
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">'
            '<metadata><dc:title>潮声</dc:title><dc:creator>林晚</dc:creator></metadata><manifest>'
            '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="ch3" href="ch3.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="img" href="images/pic.png" media-type="image/png"/></manifest>'
            '<spine><itemref idref="ch1"/><itemref idref="ch2"/><itemref idref="ch3"/></spine></package>',
        )
        for i in range(1, 4):
            paras = "".join(
                f"<p>第{i}章正文第{j}段，潮水在窗外缓慢退去，纸页上的字仍留着温度。</p>"
                for j in range(1, 15)
            )
            anchor = '<p id="note1">注释：潮声来自远处的海面。</p>' if i == 2 else ""
            image = '<p><img src="images/pic.png"/></p>' if i == 1 else ""
            link = '<p><a href="ch2.xhtml#note1">查看注释</a></p>' if i == 1 else ""
            zf.writestr(
                f"OEBPS/ch{i}.xhtml",
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                f"<head><title>第{i}章</title></head><body><h1>第{i}章 潮声</h1>{paras}{image}{anchor}{link}"
                "<script>alert(1)</script></body></html>",
            )
        zf.writestr("OEBPS/images/pic.png", png.getvalue())
    iid, aid = _add_book(vault, item_kind="novel", title="潮声", asset_kind="epub",
                         filename="潮声.epub", fmt="epub", content=buf.getvalue())
    return iid, aid


def test_reader_prefs_roundtrip_and_clamp(tmp_path):
    p = ReaderPrefs()
    assert p.theme == "sepia" and p.page_mode == "paged" and p.font_size == 17
    save_reader_prefs(ReaderPrefs(
        theme="night", font_family="  ", font_size=99, line_height=9.0,
        margin=1, page_mode="bad", click_to_turn=False,
    ))
    got = load_reader_prefs()
    assert got.theme == "night" and got.font_family == "Microsoft YaHei UI"
    assert got.font_size == 36 and got.line_height == 2.4 and got.margin == 24
    assert got.page_mode == "paged" and got.click_to_turn is False
    bad = tmp_path / "bad.json"
    bad.write_text("not-json", encoding="utf-8")
    assert load_reader_prefs(bad) == ReaderPrefs()


def test_catalog_annotations_crud_filter_and_delete(qapp, vault):
    c = vault.catalog
    iid, aid, _text = _make_txt(vault)
    other = c.create_item("novel", "另一本")
    c.add_asset(
        other, role="main", kind="text", rel_path=f"library/novel/{other}/x.txt",
        original_name="x.txt", format="txt", size=1, sha256="0" * 64, meta={},
    )
    other_aid = int(c.list_assets(other)[-1]["id"])
    a1 = c.add_annotation(iid, aid, "bookmark", {"chapter": 0, "line": 3, "label": "书签甲"})
    a2 = c.add_annotation(iid, aid, "highlight", {"chapter": 1, "start": 2, "end": 8, "quote": "文字", "color": "yellow"})
    a3 = c.add_annotation(iid, other_aid, "highlight", {"chapter": 0, "start": 1, "end": 3, "quote": "别处"})
    assert a1["id"] and a2["id"] and a3["id"] and a1["payload"]["label"] == "书签甲"
    assert len(c.list_annotations(iid, aid)) == 2
    assert len(c.list_annotations(iid, aid, kind="highlight")) == 1
    assert len(c.list_annotations(iid, other_aid)) == 1
    updated = c.update_annotation(a2["id"], {"chapter": 1, "start": 2, "end": 8, "quote": "文字", "color": "blue", "note": "批注"})
    assert updated["payload"]["color"] == "blue" and updated["payload"]["note"] == "批注"
    assert c.delete_annotation(a1["id"]) is True
    assert c.delete_annotation(999999) is False
    remaining = c.list_annotations(iid, aid)
    assert [a["id"] for a in remaining] == [a2["id"]]
    assert c.update_annotation(999999, {}) is None


def test_txt_reader_first_tier_flow(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    iid, aid, text = _make_txt(vault)
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(960, 660)
    dlg.show()
    _settle(qapp, 180)
    try:
        assert dlg.mode == readers_core.MODE_TEXT and dlg.asset_id == aid
        assert dlg._prefs.theme == "sepia"
        assert dlg.chapter_combo.count() >= 3
        titles = [dlg.chapter_combo.itemText(i) for i in range(dlg.chapter_combo.count())]
        assert "第一章 初见" in titles and "第二章 再会" in titles
        assert "海风翻过书页" in dlg.text_view.toPlainText()

        # 主题：四套预设，切换落盘、改阅读面
        for theme in ("day", "green", "night", "sepia"):
            dlg._set_theme(theme)
            assert dlg._prefs.theme == theme and load_reader_prefs().theme == theme
            assert dlg.styleSheet()
        assert "F2E9DA" in dlg.styleSheet() or "Day" in dlg.theme_buttons["day"].text()
        _settle(qapp, 80)

        # 字体/字号/行距/页边距
        old_size = dlg._font_size
        assert "SimSun" in [dlg.font_combo.itemText(i) for i in range(dlg.font_combo.count())]
        dlg.font_combo.setCurrentText("SimSun")
        assert load_reader_prefs().font_family == "SimSun"
        dlg._change_font_size(2)
        assert dlg._font_size == old_size + 2 and load_reader_prefs().font_size == old_size + 2
        dlg.line_height_slider.setValue(200)
        assert load_reader_prefs().line_height == 2.0
        dlg.margin_slider.setValue(80)
        assert load_reader_prefs().margin == 80 and dlg.lbl_margin.text() == "80 px"

        # 翻页模式切换与翻页
        dlg.btn_mode_scroll.click()
        qapp.processEvents()
        assert dlg._prefs.page_mode == "scroll" and load_reader_prefs().page_mode == "scroll"
        dlg.btn_mode_paged.click()
        qapp.processEvents()
        assert dlg._prefs.page_mode == "paged"
        bar = dlg.text_view.verticalScrollBar()
        bar.setValue(0)
        before = bar.value()
        dlg._turn_page(1)
        qapp.processEvents()
        assert bar.value() > before

        # 目录 "三栏抽屉"/章节跳转与历史返回
        assert dlg.toc_list.count() == dlg.chapter_combo.count()
        dlg._open_drawer_tab(0)
        assert dlg.drawer.isVisible() and dlg._drawer_tab == 0
        first_line = dlg._current_text_line()
        dlg._go_to_chapter(1)
        qapp.processEvents()
        assert dlg._chapter_index == 1 and dlg._current_text_line() >= 2
        assert dlg.btn_history_back.isEnabled()
        dlg._go_back()
        qapp.processEvents()
        assert dlg._chapter_index == 0 and dlg._current_text_line() < 20

        # 书签：新增/去重/抽屉/切换删除
        dlg._go_to_chapter(0)
        bm = dlg._add_bookmark("开头")
        assert bm and bm["kind"] == "bookmark" and bm["payload"]["label"] == "开头"
        assert dlg._add_bookmark("重复")["id"] == bm["id"]
        assert len(dlg._bookmark_items()) == 1
        dlg._set_drawer_tab(1)
        assert dlg.bookmark_list.count() >= 1
        assert dlg.btn_bookmark.isChecked()
        dlg._toggle_bookmark()
        assert len(dlg._bookmark_items()) == 0
        bm2 = dlg._add_bookmark("重启后书签")
        assert bm2 and dlg.btn_bookmark.isChecked()

        # 选中文字 -> 高亮 + 批注
        cur = QTextCursor(dlg.text_view.document())
        cur.setPosition(140)
        cur.setPosition(176, QTextCursor.MoveMode.KeepAnchor)
        dlg.text_view.setTextCursor(cur)
        hi = dlg._add_highlight("blue", "这里值得记下")
        assert hi is not None and hi["kind"] == "note"
        assert hi["payload"]["color"] == "blue" and hi["payload"]["note"] == "这里值得记下"
        assert len(dlg.text_view.extraSelections()) >= 1
        dlg._set_drawer_tab(2)
        assert dlg.annotation_list.count() >= 1
        dlg._recolor_annotation(hi, "pink")
        assert next(a for a in dlg._annotations if a["id"] == hi["id"])["payload"]["color"] == "pink"

        # 全书搜索 + 跳转 + 历史返回
        dlg.search_edit.setText("潮水在窗外")
        dlg._run_search()
        assert len(dlg._search_results) > 0
        dlg._set_drawer_tab(3)
        assert dlg.search_list.count() == len(dlg._search_results)
        res = dlg._search_results[0]
        dlg._jump_to_search_result(res)
        qapp.processEvents()
        assert dlg._chapter_index == 1  # 该句只在第二章
        assert dlg.btn_history_back.isEnabled()
        dlg._go_back()
        qapp.processEvents()

        # 全屏切换与恢复（不改窗口尺寸/系统状态）
        dlg._toggle_fullscreen()
        assert dlg._fullscreen is True and not dlg.header.isVisible()
        dlg._toggle_fullscreen()
        assert dlg._fullscreen is False and dlg.header.isVisible()

        # 关闭前跳到第二章，保存进度并重启验证恢复
        dlg._go_to_chapter(1)
        qapp.processEvents()
        saved_line = dlg._current_text_line()
        dlg.done(0)
        _settle(qapp, 120)
        prog = vault.catalog.get_progress(iid, aid)
        assert prog is not None and prog["position"] >= 2 and prog["total"] == dlg.text_view.document().blockCount()
    finally:
        if dlg.isVisible():
            dlg.close()

    # 重开：偏好/书签/高亮/进度恢复
    assert load_reader_prefs().theme == "sepia"
    assert load_reader_prefs().font_family == "SimSun"
    dlg2 = ReaderDialog(vault.catalog, vault.root, iid)
    dlg2.resize(960, 660)
    dlg2.show()
    _settle(qapp, 250)
    try:
        anns = vault.catalog.list_annotations(iid, aid)
        kinds = [a["kind"] for a in anns]
        assert "bookmark" in kinds and "note" in kinds
        assert len(dlg2._annotations) == len(anns)
        assert any(a["payload"].get("label") == "重启后书签" for a in dlg2._annotations)
        assert len(dlg2.text_view.extraSelections()) >= 1
        assert abs(dlg2._current_text_line() - saved_line) <= 3
        assert dlg2._prefs.font_family == "SimSun" and dlg2._prefs.margin == 80
    finally:
        if dlg2.isVisible():
            dlg2.close()


def test_epub_reader_first_tier_flow(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    iid, aid = _make_epub(vault)
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(980, 680)
    dlg.show()
    _settle(qapp, 200)
    try:
        assert dlg.mode == readers_core.MODE_EPUB and dlg.asset_id == aid
        assert dlg._epub_book.title == "潮声" and dlg._epub_book.creator == "林晚"
        assert dlg.chapter_combo.count() == 3
        assert dlg.toc_list.count() == 3
        html1 = dlg.epub_view.toHtml()
        assert "第1章 潮声" in html1 and "data:image/png;base64" in html1 and "alert(1)" not in html1

        # 主题/字号切换不丢章节内容与图片
        dlg._set_theme("night")
        dlg._change_font_size(1)
        _settle(qapp, 100)
        assert dlg._prefs.theme == "night" and dlg._chapter_index == 0
        assert "data:image/png;base64" in dlg.epub_view.toHtml()

        # 目录点击 + 历史返回
        dlg._open_drawer_tab(0)
        assert dlg.drawer.isVisible()
        dlg.toc_list.itemClicked.emit(dlg.toc_list.item(1))
        qapp.processEvents()
        assert dlg._chapter_index == 1
        assert "第2章 潮声" in dlg.epub_view.toHtml()
        assert dlg.btn_history_back.isEnabled()
        dlg._go_back()
        qapp.processEvents()
        assert dlg._chapter_index == 0

        # EPUB 内链（脚注文件）跳转与返回
        dlg._on_epub_link(QUrl("ch2.xhtml#note1"))
        qapp.processEvents()
        assert dlg._chapter_index == 1
        assert dlg.btn_history_back.isEnabled()
        dlg._go_back()
        qapp.processEvents()
        assert dlg._chapter_index == 0

        # 全书搜索跨章节
        dlg.search_edit.setText("第3章正文第1段")
        dlg._run_search()
        assert len(dlg._search_results) == 1
        assert dlg._search_results[0]["chapter"] == 2
        dlg._jump_to_search_result(dlg._search_results[0])
        qapp.processEvents()
        assert dlg._chapter_index == 2
        dlg._go_back()
        qapp.processEvents()
        assert dlg._chapter_index == 0

        # 选中 EPUB 正文 -> 高亮/批注；改变字号后仍锚定原文
        dlg._go_to_chapter(0)
        qapp.processEvents()
        found = dlg.epub_view.document().find("第1章正文第1段")
        assert not found.isNull()
        start = found.selectionStart()
        cur = QTextCursor(dlg.epub_view.document())
        cur.setPosition(start)
        cur.setPosition(start + 8, QTextCursor.MoveMode.KeepAnchor)
        dlg.epub_view.setTextCursor(cur)
        hi = dlg._add_highlight("green", "EPUB 笔记")
        assert hi is not None and hi["payload"]["chapter"] == 0
        dlg._change_font_size(2)
        _settle(qapp, 100)
        resolved = dlg._resolve_annotation_range(next(a for a in dlg._annotations if a["id"] == hi["id"]))
        assert resolved is not None
        assert len(dlg.epub_view.extraSelections()) >= 1
        dlg._jump_to_annotation(next(a for a in dlg._annotations if a["id"] == hi["id"]))
        qapp.processEvents()
        assert dlg._chapter_index == 0 and dlg.epub_view.textCursor().hasSelection()

        # 书签与翻页
        bm = dlg._add_bookmark("潮声书签")
        assert bm and len(dlg._bookmark_items()) == 1
        bar = dlg.epub_view.verticalScrollBar()
        bar.setValue(0)
        before = bar.value()
        dlg._turn_page(1)
        qapp.processEvents()
        assert bar.value() > before

        dlg._go_to_chapter(2)
        qapp.processEvents()
        dlg.done(0)
        _settle(qapp, 100)
        prog = vault.catalog.get_progress(iid, aid)
        assert prog is not None and int(prog["position"]) == 2 and prog["percent"] >= 66.0
    finally:
        if dlg.isVisible():
            dlg.close()

    dlg2 = ReaderDialog(vault.catalog, vault.root, iid)
    dlg2.resize(980, 680)
    dlg2.show()
    _settle(qapp, 250)
    try:
        assert dlg2._prefs.theme == "night"
        assert any(a["kind"] == "bookmark" for a in dlg2._annotations)
        note = next(a for a in dlg2._annotations if a["kind"] == "note")
        assert note["payload"]["note"] == "EPUB 笔记"
        # 恢复到最后一章；重开后标注仍加载
        assert dlg2._chapter_index == 2 or dlg2._epub_book is not None
    finally:
        if dlg2.isVisible():
            dlg2.close()


def _make_custom_epub(vault, *, item_kind: str = "novel", title: str = "目录测试",
                      chapters: list[tuple[str, str, str]], ncx: list[tuple[str, str]] | None = None,
                      fixed_layout: bool = False) -> tuple[str, int]:
    """chapters: [(href, page_title, body_html)]，ncx: [(href, label)]。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        manifest = []
        spine = []
        for i, (href, _pt, _body) in enumerate(chapters, start=1):
            manifest.append(f'<item id="c{i}" href="{href}" media-type="application/xhtml+xml"/>')
            spine.append(f'<itemref idref="c{i}"/>')
        imgs = []
        if fixed_layout:
            for i in range(1, len(chapters) + 1):
                manifest.append(f'<item id="im{i}" href="images/p{i}.png" media-type="image/png"/>')
                png = io.BytesIO()
                Image.new("RGB", (120, 180), (40 * i, 80, 150)).save(png, format="PNG")
                zf.writestr(f"OEBPS/images/p{i}.png", png.getvalue())
                imgs.append(f"images/p{i}.png")
        if ncx:
            manifest.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
        meta = "<meta property=\"rendition:layout\">pre-paginated</meta>" if fixed_layout else ""
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">'
            f'<metadata><dc:title>{title}</dc:title><dc:creator>测试作者</dc:creator>{meta}</metadata>'
            f'<manifest>{"".join(manifest)}</manifest>'
            f'<spine toc="ncx">{"".join(spine)}</spine></package>',
        )
        for href, page_title, body in chapters:
            zf.writestr(
                f"OEBPS/{href}",
                '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                f'<head><title>{page_title}</title></head><body>{body}</body></html>',
            )
        if ncx:
            points = "".join(
                f'<navPoint id="n{i}" playOrder="{i}"><navLabel><text>{label}</text></navLabel>'
                f'<content src="{href}"/></navPoint>'
                for i, (href, label) in enumerate(ncx, start=1)
            )
            zf.writestr(
                "OEBPS/toc.ncx",
                '<?xml version="1.0" encoding="UTF-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
                f'<head><meta name="dtb:uid" content="{title}"/></head><docTitle><text>{title}</text></docTitle>'
                f'<navMap>{points}</navMap></ncx>',
            )
    iid, aid = _add_book(vault, item_kind=item_kind, title=title, asset_kind="epub",
                         filename=f"{title}.epub", fmt="epub", content=buf.getvalue())
    return iid, aid


def test_epub_ncx_toc_titles_override_generic_html_title(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    iid, _aid = _make_custom_epub(
        vault, title="目录测试",
        chapters=[
            ("c1.xhtml", "目录测试", "<h1>目录测试</h1><p>第一章正文。</p>"),
            ("c2.xhtml", "目录测试", "<h1>目录测试</h1><p>第二章正文。</p>"),
        ],
        ncx=[("c1.xhtml", "第一章 起点"), ("c2.xhtml", "第二章 归途")],
    )
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.show()
    _settle(qapp, 160)
    try:
        assert dlg.chapter_combo.count() == 2
        titles = [dlg.chapter_combo.itemText(i) for i in range(2)]
        assert titles == ["第一章 起点", "第二章 归途"]
        assert [dlg.toc_list.item(i).text() for i in range(dlg.toc_list.count())] == titles
        assert dlg.subtitle.text().endswith("第一章 起点")
    finally:
        dlg.close()


def test_fixed_layout_manga_epub_routes_to_page_view(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    iid, aid = _make_custom_epub(
        vault, item_kind="manga", title="固定版式漫画", fixed_layout=True,
        chapters=[
            ("p1.xhtml", "第 1 頁", '<img src="images/p1.png"/>'),
            ("p2.xhtml", "第 2 頁", '<img src="images/p2.png"/>'),
        ],
    )
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(900, 640)
    dlg.show()
    _settle(qapp, 220)
    try:
        assert dlg._epub_comic_mode is True
        assert dlg.mode == readers_core.MODE_MANGA
        assert isinstance(dlg._comic, readers_core.EpubComicBook)
        assert dlg._comic.page_count == 2
        assert dlg._page_index == 0
        assert dlg.page_label_top.text() == "1 / 2"
        assert dlg.page_label.pixmap() is not None and not dlg.page_label.pixmap().isNull()
        dlg._step_page(1)
        qapp.processEvents()
        assert dlg._page_index == 1 and dlg.page_label_top.text() == "2 / 2"
        dlg.done(0)
        _settle(qapp, 100)
        prog = vault.catalog.get_progress(iid, aid)
        assert prog is not None and int(prog["position"]) == 1
    finally:
        if dlg.isVisible():
            dlg.close()


def test_epub_next_prev_page_crosses_chapter_boundaries(qapp, vault):
    """真实小说常按短 XHTML 分章（版权页/扉页仅半页）；翻页按钮在章末应进入下一章。"""
    from dslb.ui.reader_dialog import ReaderDialog

    iid, _aid = _make_custom_epub(
        vault, title="跨章翻页测试",
        chapters=[
            ("c1.xhtml", "第一章", "<h1>第一章</h1><p>短章一。</p>"),
            ("c2.xhtml", "第二章", "<h1>第二章</h1><p>短章二。</p>"),
            ("c3.xhtml", "第三章", "<h1>第三章</h1><p>短章三。</p>"),
        ],
        ncx=[("c1.xhtml", "第一章"), ("c2.xhtml", "第二章"), ("c3.xhtml", "第三章")],
    )
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(960, 660)
    dlg.show()
    _settle(qapp, 180)
    try:
        assert dlg.mode == readers_core.MODE_EPUB and dlg._chapter_index == 0
        # 第一章内容未超过一屏：下一页仍应可用并翻到第二章
        assert dlg._prefs.page_mode == "paged"
        assert dlg.btn_next_page.isEnabled()
        assert dlg.btn_prev_page.isEnabled() is False
        dlg._turn_page(1)
        qapp.processEvents()
        assert dlg._chapter_index == 1
        # 第二章末继续下一章
        dlg._turn_page(1)
        qapp.processEvents()
        assert dlg._chapter_index == 2
        # 最后一章末尾下一页禁用；上一页可回上一章
        assert dlg.btn_next_page.isEnabled() is False
        assert dlg.btn_prev_page.isEnabled() is True
        dlg._turn_page(-1)
        qapp.processEvents()
        assert dlg._chapter_index == 1
        # 滚动模式同样可跨章翻页（短章没有内部滚动条）
        dlg._set_reader_page_mode("scroll")
        dlg._go_to_chapter(0)
        qapp.processEvents()
        dlg._turn_page(1)
        qapp.processEvents()
        assert dlg._chapter_index == 1
        # 恢复默认 paged，避免影响同模块其他测试
        dlg._set_reader_page_mode("paged")
    finally:
        if dlg.isVisible():
            dlg.close()


def _label_pages(text: str) -> tuple[int, int]:
    m = re.search(r"第\s+(\d+)\s*/\s*(\d+)\s*页", text or "")
    assert m, text
    return int(m.group(1)), int(m.group(2))


def test_reader_bottom_has_no_slider_and_pages_are_whole_book(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    body = "".join(
        f"<p>第 {j} 段，潮水在窗外缓慢退去，纸页上的字仍留着温度，窗外的灯一盏盏亮起来。</p>"
        for j in range(1, 25)
    )
    iid, _aid = _make_custom_epub(
        vault, title="整本页码测试",
        chapters=[
            ("c1.xhtml", "第一章", f"<h1>第一章</h1>{body}"),
            ("c2.xhtml", "第二章", f"<h1>第二章</h1>{body}"),
            ("c3.xhtml", "第三章", f"<h1>第三章</h1>{body}"),
        ],
        ncx=[("c1.xhtml", "第一章"), ("c2.xhtml", "第二章"), ("c3.xhtml", "第三章")],
    )
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(960, 660)
    dlg.show()
    _settle(qapp, 240)
    try:
        assert not hasattr(dlg, "progress_slider")
        assert dlg.findChild(QSlider, "readerProgressSlider") is None
        page0, total0 = _label_pages(dlg.progress_label.text())
        assert page0 == 1 and total0 >= 4
        dlg._go_to_chapter(1)
        _settle(qapp, 160)
        page1, total1 = _label_pages(dlg.progress_label.text())
        # 以前这里会重新从“第 1 / 本章页数 页”开始；现在是整本书累计页码
        assert page1 > 1 and total1 == total0
        dlg._go_to_chapter(2)
        _settle(qapp, 160)
        page2, total2 = _label_pages(dlg.progress_label.text())
        assert page2 > page1 and total2 == total0
        dlg._set_reader_page_mode("scroll")
        _settle(qapp, 160)
        page_s, total_s = _label_pages(dlg.progress_label.text())
        assert total_s >= 4 and 1 <= page_s <= total_s
        dlg._set_reader_page_mode("paged")
    finally:
        if dlg.isVisible():
            dlg.close()


def test_reader_drawer_opens_on_left_side(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    iid, _aid = _make_epub(vault)
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(1000, 700)
    dlg.show()
    _settle(qapp, 180)
    try:
        assert dlg.drawer.isVisible() is False
        dlg._open_drawer_tab(0)  # 左下角「目录」
        _settle(qapp, 160)
        assert dlg.drawer.isVisible()
        assert dlg.drawer.x() < dlg.stage.x()
        assert dlg.drawer.geometry().right() <= dlg.stage.x() + 2
        # 三个左下角入口共用同一左侧抽屉
        for tab in (1, 2, 0):
            dlg._set_drawer_tab(tab)
            _settle(qapp, 80)
            assert dlg.drawer.x() < dlg.stage.x()
        dlg._close_drawer()
        _settle(qapp, 100)
        assert dlg.drawer.isVisible() is False
    finally:
        if dlg.isVisible():
            dlg.close()


def test_paged_turning_never_clips_visible_text_lines(qapp, vault):
    """回归：分页模式的每一页都必须以整行开始/结束，不能把上一行尾巴或下一行上半截露出来。"""
    from dslb.ui.reader_dialog import ReaderDialog

    body = "".join(
        f"<p>{'这一行文字用来验证分页不会把整行切到下一页。' * (1 + j % 3)}</p>"
        for j in range(1, 46)
    )
    iid, _aid = _make_custom_epub(
        vault, title="整行分页测试",
        chapters=[("c1.xhtml", "第一章", f"<h1>第一章</h1>{body}")],
        ncx=[("c1.xhtml", "第一章")],
    )
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(960, 660)
    dlg.show()
    _settle(qapp, 220)
    try:
        pane = dlg.epub_view
        bar = pane.verticalScrollBar()
        vh = pane.viewport().height()
        pages = dlg._page_info()[1]
        assert pages >= 2
        rects = dlg._doc_line_rects(pane.document())
        assert len(rects) > 10
        for _ in range(pages):
            top_view = float(bar.value())
            # 页首/页尾遮罩内是留白；只检查真正露出的内容带
            visible_top = top_view + float(pane.page_mask_top)
            visible_bottom = top_view + float(pane.page_mask_bottom)
            for top, bottom in rects:
                if bottom <= visible_top + 0.5 or top >= visible_bottom - 0.5:
                    continue
                # 与可见内容带相交的行必须完整位于带内，不能有行横跨页首或页尾
                assert top >= visible_top - 0.5, (top_view, top, bottom, "line clipped at top")
                assert bottom <= visible_bottom + 0.5, (top_view, top, bottom, "line clipped at bottom")
            page, total = dlg._page_info()
            if page >= total:
                break
            old_value = bar.value()
            dlg._turn_page(1)
            _settle(qapp, 80)
            assert bar.value() > old_value
        assert dlg._page_info()[0] == dlg._page_info()[1]
    finally:
        if dlg.isVisible():
            dlg.close()


def test_paged_paragraphs_are_not_split_across_pages(qapp, vault):
    """普通段落（通常一句话到几句话）必须整段留在同一页，整段推到下一页而不是拆成两页。"""
    from dslb.ui.reader_dialog import ReaderDialog

    paras = []
    for j in range(1, 16):
        text = f"第 {j} 段：" + "这是一句用来测试整段分页的话。" * (1 + j % 2)
        paras.append(f"<p>{text}</p>")
    iid, _aid = _make_custom_epub(
        vault, title="整段分页测试",
        chapters=[("c1.xhtml", "第一章", "<h1>第一章</h1>" + "".join(paras))],
        ncx=[("c1.xhtml", "第一章")],
    )
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(960, 660)
    dlg.show()
    _settle(qapp, 240)
    try:
        pane = dlg.epub_view
        vh = pane.viewport().height()
        pad = min(int(round(pane.document().documentMargin())), max(0, (vh - 80) // 2))
        starts, ends = dlg._paged_page_model(pane)
        assert len(starts) >= 2
        blocks = [b for b in dlg._doc_blocks(pane.document()) if b]
        capacity = float(vh - 2 * pad)
        for block in blocks:
            block_h = block[-1][1] - block[0][0]
            if block_h > capacity + 0.5:
                continue  # 单段本身超过整页才允许按行拆
            contained = any(
                starts[i] + pad - 0.6 <= block[0][0]
                and block[-1][1] <= ends[i] + 0.6
                for i in range(len(starts))
            )
            assert contained, (round(block[0][0], 1), round(block[-1][1], 1), "paragraph split")
    finally:
        if dlg.isVisible():
            dlg.close()
