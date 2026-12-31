"""0.34.0 漫画阅读器：CBZ/CB7/CBT、专属界面选项、继续阅读恢复。"""
from __future__ import annotations

import hashlib
import io
import tarfile
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dslb.core import readers as readers_core
from dslb.core.vault import Vault


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _settle(qapp, ms: int = 160) -> None:
    end = time.time() + ms / 1000.0
    while time.time() < end:
        qapp.processEvents()
        time.sleep(0.008)


def _png_bytes(color: tuple[int, int, int], size: tuple[int, int] = (300, 480)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _add_archive(vault: Vault, item_id: str, filename: str, fmt: str, content: bytes) -> int:
    vault.catalog.create_item("manga", f"测试漫画-{fmt}", item_id=item_id)
    rel = f"library/manga/{item_id}/{filename}"
    target = vault.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    vault.catalog.add_asset(
        item_id, role="main", kind="comic", rel_path=rel, original_name=filename,
        format=fmt, size=len(content), sha256=hashlib.sha256(content).hexdigest(), meta={},
    )
    assets = vault.catalog.list_assets(item_id)
    return int(assets[-1]["id"])


def _make_cbz_bytes(colors=((190, 60, 60), (60, 170, 90), (60, 90, 200))) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i, color in enumerate(colors, start=1):
            zf.writestr(f"pages/{i:02d}.png", _png_bytes(color))
    return buf.getvalue()


def _make_cbt_bytes(colors=((190, 60, 60), (60, 170, 90), (60, 90, 200))) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for i, color in enumerate(colors, start=1):
            data = _png_bytes(color)
            info = tarfile.TarInfo(f"pages/{i:02d}.png")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _make_cb7_file(tmp_path: Path, filename: str = "vol.cb7") -> Path:
    import py7zr
    from PIL import Image as _Image
    src = tmp_path / "cb7_src"
    src.mkdir()
    for i, color in enumerate(((190, 60, 60), (60, 170, 90), (60, 90, 200)), start=1):
        _Image.new("RGB", (300, 480), color).save(src / f"{i:02d}.png", format="PNG")
    out = tmp_path / filename
    with py7zr.SevenZipFile(out, "w") as zf:
        for p in sorted(src.iterdir()):
            zf.write(p, arcname=f"pages/{p.name}")
    return out


def test_comic_archive_cb7_and_cbt_pages(qapp, vault, tmp_path):
    from dslb.ui.reader_dialog import ReaderDialog

    cb7_path = _make_cb7_file(tmp_path)
    cb7_id = "mng_cb7_001"
    aid = _add_archive(vault, cb7_id, "vol.cb7", "cb7", cb7_path.read_bytes())
    dlg = ReaderDialog(vault.catalog, vault.root, cb7_id)
    dlg.resize(900, 640)
    dlg.show()
    _settle(qapp, 240)
    try:
        assert dlg.mode == readers_core.MODE_MANGA and dlg._comic_ui
        assert dlg._comic.page_count == 3
        assert "1 / 3" in dlg.page_label_top.text()
        assert not dlg.page_label.pixmap().isNull()
        assert dlg.progress_label.text().startswith("第 1 / 3 页")
        tmp_extract = dlg._comic._seven_tmp
        assert tmp_extract and Path(tmp_extract).is_dir()
        dlg._step_page(1)
        qapp.processEvents()
        assert dlg._page_index == 1 and "2 / 3" in dlg.page_label_top.text()
        dlg.done(0)
        qapp.processEvents()
        assert not Path(tmp_extract).exists()
        prog = vault.catalog.get_progress(cb7_id, aid)
        assert prog is not None and int(prog["position"]) == 1
    finally:
        if dlg.isVisible():
            dlg.close()

    cbt_id = "mng_cbt_001"
    cbt_content = _make_cbt_bytes()
    cbt_aid = _add_archive(vault, cbt_id, "vol.cbt", "cbt", cbt_content)
    dlg2 = ReaderDialog(vault.catalog, vault.root, cbt_id)
    dlg2.resize(900, 640)
    dlg2.show()
    _settle(qapp, 220)
    try:
        assert dlg2.mode == readers_core.MODE_MANGA and dlg2._comic_ui
        assert dlg2._comic.page_count == 3
        assert not dlg2.page_label.pixmap().isNull()
        dlg2._show_page(2)
        qapp.processEvents()
        assert "3 / 3" in dlg2.page_label_top.text()
        dlg2.done(0)
        qapp.processEvents()
        prog = vault.catalog.get_progress(cbt_id, cbt_aid)
        assert prog is not None and int(prog["position"]) == 2 and prog["finished"] == 1
    finally:
        if dlg2.isVisible():
            dlg2.close()


def test_comic_archive_cbr_rar3_rar5_opens_and_cleans_temp(qapp, vault):
    """CBR/RAR（RAR3、RAR5）通过内置 7-Zip 解出图片页，临时目录关闭即清理。"""
    from dslb.ui.reader_dialog import ReaderDialog

    fx = Path(__file__).parent / "fixtures" / "rar"
    for iid, fname, fmt in (
        ("mng_cbr3_001", "testfile.rar3.cbr", "cbr"),
        ("mng_cbr5_001", "testfile.rar5.cbr", "rar"),
    ):
        content = (fx / fname).read_bytes()
        aid = _add_archive(vault, iid, fname, fmt, content)
        dlg = ReaderDialog(vault.catalog, vault.root, iid)
        dlg.resize(900, 640)
        dlg.show()
        _settle(qapp, 360)
        try:
            assert dlg.mode == readers_core.MODE_MANGA and dlg._comic_ui
            assert dlg._comic._archive_kind == "rar" and dlg._comic.page_count == 2
            assert not dlg.page_label.pixmap().isNull()
            assert "1 / 2" in dlg.page_label_top.text()
            tmp_extract = dlg._comic._rar_tmp
            assert tmp_extract and Path(tmp_extract).is_dir()
            dlg._step_page(1)
            _settle(qapp, 160)
            assert dlg._page_index == 1 and "2 / 2" in dlg.page_label_top.text()
            dlg.done(0)
            _settle(qapp, 140)
            assert not Path(tmp_extract).exists()
            prog = vault.catalog.get_progress(iid, aid)
            assert prog is not None and int(prog["position"]) == 1 and prog["finished"] == 1
        finally:
            if dlg.isVisible():
                dlg.close()


def test_comic_archive_bad_rar_reports_error(vault):
    iid = "mng_cbr_bad"
    _add_archive(vault, iid, "broken.cbr", "cbr", b"Rar!\x1a\x07\x00" + b"\x00" * 64)
    assets = vault.catalog.list_assets(iid)
    with pytest.raises(RuntimeError) as exc:
        readers_core.ComicBook(vault.root, assets, item_id=iid)
    assert "RAR/CBR" in str(exc.value)


def test_comic_reader_new_ui_options_fit_modes_and_keys(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    iid = "mng_ui_001"
    _add_archive(vault, iid, "vol.cbz", "cbz", _make_cbz_bytes())
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(900, 640)
    dlg.show()
    _settle(qapp, 240)
    try:
        assert dlg._comic_ui and dlg._fit_mode == "page"
        assert dlg.comic_mode_label.text() == "单页 · 从左向右 · 适应页面"
        assert not dlg.comic_options_panel.isVisible()
        QTest.mouseClick(dlg.btn_comic_options, Qt.MouseButton.LeftButton)
        _settle(qapp, 120)
        assert dlg.comic_options_panel.isVisible()
        # 默认适应页面：整页完整落在 viewport 内
        pix = dlg.page_label.pixmap()
        vp = dlg.page_scroll.viewport().size()
        assert not pix.isNull()
        assert pix.width() <= vp.width() and pix.height() <= vp.height()
        assert dlg.comic_mode_label.text().endswith("适应页面")
        QTest.mouseClick(dlg.btn_fit_height, Qt.MouseButton.LeftButton)
        _settle(qapp, 140)
        assert dlg._fit_mode == "height"
        pix_h = dlg.page_label.pixmap()
        assert pix_h.height() <= dlg.page_scroll.viewport().height()
        QTest.mouseClick(dlg.btn_fit_width, Qt.MouseButton.LeftButton)
        _settle(qapp, 140)
        assert dlg._fit_mode == "width"
        assert dlg.page_label.pixmap().width() == dlg.page_scroll.maximumViewportSize().width() - 8
        QTest.mouseClick(dlg.btn_fit_page, Qt.MouseButton.LeftButton)
        _settle(qapp, 140)
        assert dlg._fit_mode == "page"
        pix_page = dlg.page_label.pixmap()
        assert pix_page.width() <= dlg.page_scroll.viewport().width()
        assert pix_page.height() <= dlg.page_scroll.viewport().height()
        # 单/双页 + RTL 选项
        QTest.mouseClick(dlg.btn_double, Qt.MouseButton.LeftButton)
        _settle(qapp, 140)
        assert dlg._double_page and dlg.page_label_top.text().startswith("1-2")
        QTest.mouseClick(dlg.btn_rtl, Qt.MouseButton.LeftButton)
        _settle(qapp, 140)
        assert dlg._rtl and "从右向左" in dlg.comic_mode_label.text()
        QTest.mouseClick(dlg.btn_single, Qt.MouseButton.LeftButton)
        QTest.mouseClick(dlg.btn_ltr, Qt.MouseButton.LeftButton)
        _settle(qapp, 140)
        assert not dlg._double_page and not dlg._rtl
        # 键盘：LTR 右=下一页；RTL 左=下一页
        dlg._show_page(0)
        QTest.keyClick(dlg.page_scroll, Qt.Key.Key_Right)
        _settle(qapp, 120)
        assert dlg._page_index == 1
        dlg._show_page(0)
        dlg._set_comic_rtl(True)
        QTest.keyClick(dlg.page_scroll, Qt.Key.Key_Left)
        _settle(qapp, 120)
        assert dlg._page_index == 1
        # 点击右缘：LTR 下一页；RTL 回到上一页
        dlg._set_comic_rtl(False)
        dlg._show_page(0)
        QTest.mouseClick(dlg.page_scroll.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier,
                         QPoint(dlg.page_scroll.viewport().width() - 12, 60))
        _settle(qapp, 140)
        assert dlg._page_index == 1
        # 全屏标志 + 恢复（不改变桌面状态）
        dlg._toggle_fullscreen()
        assert dlg._fullscreen and not dlg.header.isVisible()
        dlg._toggle_fullscreen()
        assert not dlg._fullscreen and dlg.header.isVisible()
    finally:
        if dlg.isVisible():
            dlg.close()


def test_comic_reader_continues_from_last_page(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    iid = "mng_resume_001"
    _add_archive(vault, iid, "vol.cbz", "cbz", _make_cbz_bytes(tuple((40 + i * 40, 80, 120) for i in range(4))))
    dlg = ReaderDialog(vault.catalog, vault.root, iid)
    dlg.resize(900, 640)
    dlg.show()
    _settle(qapp, 240)
    try:
        assert "1 / 4" in dlg.page_label_top.text()
        dlg._show_page(2)
        _settle(qapp, 120)
        assert "3 / 4" in dlg.page_label_top.text() and "第 3 / 4 页" in dlg.progress_label.text()
        dlg.done(0)
        _settle(qapp, 120)
    finally:
        if dlg.isVisible():
            dlg.close()

    dlg2 = ReaderDialog(vault.catalog, vault.root, iid)
    dlg2.resize(900, 640)
    dlg2.show()
    _settle(qapp, 320)
    try:
        assert dlg2._page_index == 2
        assert "3 / 4" in dlg2.page_label_top.text()
        assert "第 3 / 4 页" in dlg2.progress_label.text()
        assert dlg2._comic.page_count == 4
    finally:
        if dlg2.isVisible():
            dlg2.close()
