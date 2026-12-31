"""0.37.0：PDF/漫画页面级书签、彩色标记、文字批注与导出。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _settle(qapp, ms: int = 120) -> None:
    import time

    end = time.time() + ms / 1000.0
    while time.time() < end:
        qapp.processEvents()
        time.sleep(0.005)


def _add_pdf(vault, tmp_path: Path, iid: str = "doc_reader037", pages: int = 3):
    import pypdfium2 as pdfium

    raw = tmp_path / f"{iid}.pdf"
    pdf = pdfium.PdfDocument.new()
    for i in range(pages):
        page = pdf.new_page(300, 400)
        # 给每页一点可区分的底色
        page.close()
    pdf.save(str(raw))
    pdf.close()
    data = raw.read_bytes()
    vault.catalog.create_item("docs", "PDF 页面标注测试", item_id=iid, creator="测试作者")
    rel = f"library/docs/{iid}/{raw.name}"
    dest = vault.root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    vault.catalog.add_asset(
        iid, role="main", kind="pdf", rel_path=rel, original_name=raw.name,
        format="pdf", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={},
    )
    return iid


def _add_manga(vault, tmp_path: Path, iid: str = "mng_reader037", pages: int = 3):
    vault.catalog.create_item("manga", "漫画页面标注测试", item_id=iid, creator="测试作者")
    for i in range(pages):
        raw = tmp_path / f"page{i + 1}.png"
        Image.new("RGB", (160, 220), (40 + i * 60, 90, 160)).save(raw, format="PNG")
        data = raw.read_bytes()
        rel = f"library/manga/{iid}/{raw.name}"
        dest = vault.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        vault.catalog.add_asset(
            iid, role="main", kind="image", rel_path=rel, original_name=raw.name,
            format="png", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={},
        )
    return iid


def test_pdf_page_bookmarks_markers_notes_persist_and_export(qapp, vault, tmp_path):
    from dslb.ui.reader_dialog import ReaderDialog
    from dslb.core import readers as readers_core

    iid = _add_pdf(vault, tmp_path, "doc_reader037", 3)
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(1040, 760)
    dlg.show()
    _settle(qapp, 220)
    try:
        assert dlg.mode == readers_core.MODE_PDF
        assert hasattr(dlg, "btn_bookmark") and hasattr(dlg, "btn_bookmarks") and hasattr(dlg, "btn_annotations")
        assert dlg.drawer_tabs[0].isHidden() and dlg.drawer_tabs[3].isHidden()
        assert dlg._current_bookmark() is None
        # 第 1 页书签开关
        dlg._toggle_bookmark()
        assert dlg._current_bookmark() is not None
        assert dlg._current_bookmark()["payload"]["page"] == 0
        assert dlg.btn_bookmark.isChecked() and not dlg.btn_bookmark.icon().isNull() and dlg.btn_bookmark.text() == ""
        dlg._step_page(1)
        assert dlg._page_index == 1 and not dlg.btn_bookmark.isChecked()
        # 第 2 页：批注 + 两色切换的页标记
        note = dlg._add_page_note("这一段留到第二遍看")
        assert note and note["kind"] == "note" and note["payload"]["page"] == 1
        marker = dlg._set_page_marker("green")
        assert marker and marker["kind"] == "highlight" and marker["payload"]["page_marker"] is True
        marker_id = int(marker["id"])
        marker2 = dlg._set_page_marker("blue")
        assert int(marker2["id"]) == marker_id and marker2["payload"]["color"] == "blue"
        assert len([a for a in dlg._page_annotations_for(1) if a["kind"] == "highlight"]) == 1
        dlg._add_bookmark("第二页重点")
        assert dlg._current_bookmark()["payload"]["label"] == "第二页重点"
        dlg._add_page_note("第二页另一条批注")
        assert len([a for a in dlg._page_annotations_for(1) if a["kind"] == "note"]) == 2
        # 第 3 页书签
        dlg._step_page(1)
        dlg._add_bookmark("末页重点")
        # 抽屉只保留书签/标注
        dlg._open_drawer_tab(1)
        _settle(qapp, 80)
        assert dlg.drawer.isVisible() and dlg._drawer_tab == 1
        texts = [dlg.bookmark_list.item(i).text() for i in range(dlg.bookmark_list.count())]
        assert any("第二页重点" in t for t in texts) and any("末页重点" in t for t in texts)
        dlg._open_drawer_tab(2)
        _settle(qapp, 80)
        assert dlg._drawer_tab == 2
        ann_texts = [dlg.annotation_list.item(i).text() for i in range(dlg.annotation_list.count())]
        assert any("批注：这一段留到第二遍看" in t for t in ann_texts)
        assert any("页面标记" in t for t in ann_texts)
        # 从书签列表跳转回第 2 页
        dlg._show_page(2)
        target = None
        for i in range(dlg.bookmark_list.count()):
            if "第二页重点" in dlg.bookmark_list.item(i).text():
                target = dlg.bookmark_list.item(i)
                break
        assert target is not None
        dlg._on_bookmark_clicked(target)
        assert dlg._page_index == 1
        # 坏标记可单独删除，不动批注
        assert dlg._remove_page_marker() == 1
        assert dlg._page_marker_for_current() is None
        assert len([a for a in dlg._page_annotations_for(1) if a["kind"] == "note"]) == 2
        # 导出包含页面级数据
        md = tmp_path / "pdf-annotations.md"
        js = tmp_path / "pdf-annotations.json"
        dlg._export_annotations_to_path(md)
        dlg._export_annotations_to_path(js)
        md_text = md.read_text(encoding="utf-8")
        assert "书签 · 第 2 页" in md_text and "书签 · 第 3 页" in md_text
        assert "批注：这一段留到第二遍看" in md_text
        data = json.loads(js.read_text(encoding="utf-8"))
        assert data["count"] == len(dlg._annotations)
        assert any(a.get("page") == 1 and a.get("page_label") == "第 2 页" for a in data["annotations"])
        # 书签/批注都带 page 字段
        assert all(a.get("page") is not None for a in data["annotations"])
    finally:
        dlg.done(0)
        _settle(qapp, 80)
    # 重开：数据仍在、可跳到指定页
    dlg2 = ReaderDialog(vault.catalog, vault.root, iid)
    dlg2.resize(1040, 760)
    dlg2.show()
    _settle(qapp, 250)
    try:
        assert len(dlg2._annotations) >= 5
        assert len([a for a in dlg2._page_annotations_for(1) if a["kind"] in ("highlight", "note")]) == 2
        assert any(a["kind"] == "bookmark" for a in dlg2._page_annotations_for(1))
        assert any(a["kind"] == "bookmark" and a["payload"].get("page") == 2 for a in dlg2._annotations)
        bm = next(a for a in dlg2._annotations if a["kind"] == "bookmark" and a["payload"].get("page") == 1)
        dlg2._show_page(2)
        dlg2._jump_to_annotation(bm)
        assert dlg2._page_index == 1
        assert dlg2._current_bookmark() is not None
    finally:
        dlg2.done(0)
        _settle(qapp, 80)


def test_manga_page_annotations_drawer_buttons_and_persistence(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui.reader_dialog import ReaderDialog
    from dslb.core import readers as readers_core

    iid = _add_manga(vault, tmp_path, "mng_reader037", 3)
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(1040, 760)
    dlg.show()
    _settle(qapp, 250)
    try:
        assert dlg.mode == readers_core.MODE_MANGA and dlg._comic.page_count == 3
        # 真实点击抽屉入口
        QTest.mouseClick(dlg.btn_bookmarks, Qt.MouseButton.LeftButton)
        _settle(qapp, 80)
        assert dlg.drawer.isVisible() and dlg._drawer_tab == 1
        QTest.mouseClick(dlg.btn_annotations, Qt.MouseButton.LeftButton)
        _settle(qapp, 80)
        assert dlg._drawer_tab == 2
        # 真实点击书签按钮
        QTest.mouseClick(dlg.btn_bookmark, Qt.MouseButton.LeftButton)
        _settle(qapp, 80)
        assert dlg._current_bookmark() is not None and dlg.btn_bookmark.isChecked()
        # 真实点击批注按钮（仅替换输入框返回值）
        monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("漫画本页批注", True))
        QTest.mouseClick(dlg.btn_page_note, Qt.MouseButton.LeftButton)
        _settle(qapp, 100)
        notes = [a for a in dlg._page_annotations_for(0) if a["kind"] == "note"]
        assert len(notes) == 1 and notes[0]["payload"]["note"] == "漫画本页批注"
        marker = dlg._set_page_marker("pink")
        assert marker and marker["payload"]["page_marker"] is True
        # 翻页后书签按钮反映当前页状态
        dlg._step_page(1)
        _settle(qapp, 80)
        assert dlg._current_bookmark() is None and not dlg.btn_bookmark.isChecked()
        # 漫画快捷键 Ctrl+D 在当前页添加书签
        QTest.keyClick(dlg.page_scroll, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier)
        _settle(qapp, 80)
        assert dlg._current_bookmark() is not None
        assert dlg._current_bookmark()["payload"]["page"] == 1
        dlg._open_drawer_tab(1)
        _settle(qapp, 80)
        assert dlg.bookmark_list.count() == 2
        dlg._open_drawer_tab(2)
        _settle(qapp, 80)
        assert dlg.annotation_list.count() == 2
        ann_texts = [dlg.annotation_list.item(i).text() for i in range(2)]
        assert any("批注：漫画本页批注" in t for t in ann_texts)
        # 从批注列表跳回第 1 页
        dlg._show_page(2)
        note_item = next(dlg.annotation_list.item(i) for i in range(2) if "批注：" in dlg.annotation_list.item(i).text())
        dlg._on_annotation_clicked(note_item)
        assert dlg._page_index == 0
        # 双页显示下页状态/角标逻辑不崩溃
        dlg._set_page_mode(True)
        _settle(qapp, 80)
        assert dlg._double_page and not dlg.page_label.pixmap().isNull()
    finally:
        dlg.done(0)
        _settle(qapp, 80)
    # 重开：批注仍在，书签可跳
    dlg2 = ReaderDialog(vault.catalog, vault.root, iid)
    dlg2.resize(1040, 760)
    dlg2.show()
    _settle(qapp, 220)
    try:
        assert len(dlg2._annotations) >= 3
        assert any(a["kind"] == "note" and a["payload"]["page"] == 0 for a in dlg2._annotations)
        bm = next(a for a in dlg2._annotations if a["kind"] == "bookmark" and a["payload"].get("page") == 1)
        dlg2._show_page(0)
        dlg2._jump_to_annotation(bm)
        assert dlg2._page_index == 1
        assert dlg2._current_bookmark() is not None
    finally:
        dlg2.done(0)
        _settle(qapp, 80)


def test_page_annotation_edit_recolor_delete_and_export_roundtrip(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui.reader_dialog import ReaderDialog

    iid = _add_pdf(vault, tmp_path, "doc_reader037_edit", 2)
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(1000, 720)
    dlg.show()
    _settle(qapp, 200)
    try:
        # 点击批注按钮：首次新增，再次打开时预填旧批注并更新同一 id
        monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("第一稿批注", True))
        dlg._edit_or_add_page_note()
        note = dlg._page_note_for_current()
        assert note is not None and note["payload"]["note"] == "第一稿批注"
        nid = int(note["id"])
        monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *a, **k: ("第二稿批注", True))
        dlg._edit_or_add_page_note()
        note = dlg._page_note_for_current()
        assert int(note["id"]) == nid and note["payload"]["note"] == "第二稿批注"
        assert len([a for a in dlg._page_annotations_for(0) if a["kind"] == "note"]) == 1
        # 标记改色与列表一致
        marker = dlg._set_page_marker("yellow")
        mid = int(marker["id"])
        dlg._recolor_annotation(marker, "pink")
        marker = dlg._page_marker_for_current()
        assert int(marker["id"]) == mid and marker["payload"]["color"] == "pink"
        # 标注列表选中删除只删所选
        dlg._open_drawer_tab(2)
        _settle(qapp, 80)
        assert dlg.annotation_list.count() == 2
        selected = False
        for i in range(dlg.annotation_list.count()):
            if "页面标记" in dlg.annotation_list.item(i).text():
                dlg.annotation_list.setCurrentRow(i)
                selected = True
                break
        assert selected
        dlg._delete_selected_annotation(dlg.annotation_list, ("highlight", "note"))
        _settle(qapp, 80)
        assert dlg._page_marker_for_current() is None
        assert dlg._page_note_for_current() is not None
        assert dlg.annotation_list.count() == 1
        # 选中批注跳转并导出，页面/标注仍在
        dlg._on_annotation_clicked(dlg.annotation_list.item(0))
        assert dlg._page_index == 0
        md = tmp_path / "edit-notes.md"
        dlg._export_annotations_to_path(md)
        text = md.read_text(encoding="utf-8")
        assert "批注 · 第 1 页" in text and "第二稿批注" in text
    finally:
        dlg.done(0)
        _settle(qapp, 80)


def test_pdf_fit_page_ctrl_wheel_zoom_page_flip_and_click(qapp, vault, tmp_path):
    """PDF 默认适应整页；Ctrl+滚轮缩放；普通滚轮/左右点击区翻页；Ctrl+0 复位。"""
    import pypdfium2 as pdfium
    from dslb.ui.reader_dialog import ReaderDialog

    raw = tmp_path / "fit-zoom.pdf"
    pdf = pdfium.PdfDocument.new()
    for w, h in ((300, 420), (420, 260), (300, 420)):
        page = pdf.new_page(w, h)
        page.close()
    pdf.save(str(raw))
    pdf.close()
    iid = "doc_reader037_fit"
    vault.catalog.create_item("docs", "PDF 适页与缩放", item_id=iid)
    data = raw.read_bytes()
    rel = f"library/docs/{iid}/{raw.name}"
    dest = vault.root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    vault.catalog.add_asset(
        iid, role="main", kind="pdf", rel_path=rel, original_name=raw.name,
        format="pdf", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={},
    )
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(900, 660)
    dlg.show()
    _settle(qapp, 260)
    try:
        vp = dlg.page_scroll.viewport()
        pix0 = dlg.page_label.pixmap()
        assert not pix0.isNull()
        # 适应整页：宽高均不超过视口（留 16px 边距），且高度基本占满
        assert pix0.width() <= vp.width() and pix0.height() <= vp.height()
        assert pix0.height() >= vp.height() - 28, (pix0.height(), vp.height())
        assert dlg._pdf_zoom == 1.0 and dlg.pdf_zoom_label.text() == "适应页面"
        w0, h0 = pix0.width(), pix0.height()
        # Ctrl+滚轮向上：以 1.15 倍放大，角标与滚动条逻辑保持
        def wheel(widget, delta_y, mods=Qt.KeyboardModifier.NoModifier):
            ev = QWheelEvent(
                QPointF(20, 20), QPointF(20, 20), QPoint(0, 0), QPoint(0, delta_y),
                Qt.MouseButton.NoButton, mods, Qt.ScrollPhase.NoScrollPhase, False,
            )
            QApplication.sendEvent(widget, ev)
            _settle(qapp, 120)

        wheel(dlg.page_label, 120, Qt.KeyboardModifier.ControlModifier)
        assert dlg._pdf_zoom > 1.1
        assert dlg.page_label.pixmap().height() > h0
        assert dlg.pdf_zoom_label.text().endswith("%")
        # Ctrl+0 复位
        QTest.keyClick(dlg, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
        _settle(qapp, 140)
        assert dlg._pdf_zoom == 1.0 and dlg.pdf_zoom_label.text() == "适应页面"
        assert dlg.page_label.pixmap().height() == h0
        # 普通滚轮向下：适应整页时直接翻到下一页（不滚长页）
        wheel(dlg.page_label, -120)
        assert dlg._page_index == 1
        # 点击右边缘翻到第 3 页，再点左边缘回到第 2 页
        QTest.mouseClick(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(vp.width() - 6, vp.height() // 2))
        _settle(qapp, 100)
        assert dlg._page_index == 2
        QTest.mouseClick(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(6, vp.height() // 2))
        _settle(qapp, 100)
        assert dlg._page_index == 1
        # 放大之后页面允许超出视口（滚动条可平移），普通滚轮不越界
        wheel(dlg.page_label, 120, Qt.KeyboardModifier.ControlModifier)
        wheel(dlg.page_label, 120, Qt.KeyboardModifier.ControlModifier)
        wheel(dlg.page_label, 120, Qt.KeyboardModifier.ControlModifier)
        assert dlg.page_label.height() > vp.height()
        assert dlg.page_scroll.verticalScrollBar().maximum() > 0
        assert dlg._pdf_zoom > 1.5
        # 放大后普通滚轮先滚动页面，而不是立即翻页
        bar = dlg.page_scroll.verticalScrollBar()
        page_before = dlg._page_index
        wheel(dlg.page_label, -120)
        assert bar.value() > 0 and dlg._page_index == page_before
    finally:
        dlg.done(0)
        _settle(qapp, 80)
