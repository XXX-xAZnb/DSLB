"""内置播放/阅读（TXT/EPUB/CBZ/PDF 路由、播放器 UI、进度持久化）测试。"""
from __future__ import annotations

import hashlib
import io
import json
import wave
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QDialog

from dslb import __version__
from dslb.config import AppConfig
from dslb.core import readers as readers_core
from dslb.core import shell as shell_ops
from dslb.core.catalog import Catalog
from dslb.core.vault import Vault


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _add_asset(vault: Vault, item_id: str, *, kind: str, rel: str, original: str, fmt: str,
               content: bytes | None = None, item_kind: str, item_title: str, meta: dict | None = None) -> int:
    vault.catalog.create_item(item_kind, item_title, item_id=item_id)
    target = vault.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if content is not None:
        target.write_bytes(content)
    size = target.stat().st_size if target.exists() else 0
    sha = hashlib.sha256(content or target.read_bytes()).hexdigest()
    vault.catalog.add_asset(
        item_id, role="main", kind=kind, rel_path=rel, original_name=original, format=fmt,
        size=size, sha256=sha, meta=meta or {},
    )
    assets = vault.catalog.list_assets(item_id)
    return int(assets[-1]["id"])


def _make_txt(vault: Vault, text: str) -> tuple[str, str]:
    rel = f"library/novel/txt_book/book.txt"
    bid = _add_asset(vault, "nov_txt001", kind="text", rel=rel, original="book.txt", fmt="txt",
                     content=text.encode("utf-8"), item_kind="novel", item_title="测试小说")
    return "nov_txt001", rel


def _make_epub(vault: Vault) -> str:
    buf = io.BytesIO()
    png = io.BytesIO()
    Image.new("RGB", (20, 16), (30, 120, 200)).save(png, format="PNG")
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", (
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'
        ))
        zf.writestr("OEBPS/content.opf", (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0">'
            '<metadata><dc:title>测试EPUB</dc:title><dc:creator>作者甲</dc:creator></metadata>'
            '<manifest>'
            '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="ch2" href="ch2.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="img" href="images/pic.png" media-type="image/png"/>'
            '</manifest><spine><itemref idref="ch1"/><itemref idref="ch2"/></spine></package>'
        ))
        zf.writestr("OEBPS/ch1.xhtml", (
            '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>起点</title></head>'
            '<body><h1>第一章 起点</h1><p>这是第一章内容。</p><p><img src="images/pic.png"/></p><script>alert(1)</script></body></html>'
        ))
        zf.writestr("OEBPS/ch2.xhtml", (
            '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>终局</title></head>'
            '<body><h1>第二章 终局</h1><p>这是第二章内容。</p></body></html>'
        ))
        zf.writestr("OEBPS/images/pic.png", png.getvalue())
    rel = "library/novel/epub_book/book.epub"
    _add_asset(vault, "nov_epub001", kind="epub", rel=rel, original="book.epub", fmt="epub",
               content=buf.getvalue(), item_kind="novel", item_title="测试EPUB")
    return "nov_epub001"


def _make_cbz(vault: Vault) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i, color in enumerate([(200, 60, 60), (60, 180, 90), (60, 90, 200)], start=1):
            page = io.BytesIO()
            Image.new("RGB", (400, 600), color).save(page, format="JPEG")
            zf.writestr(f"pages/{i:02d}.jpg", page.getvalue())
    rel = "library/manga/mng_cbz001/vol1.cbz"
    _add_asset(vault, "mng_cbz001", kind="comic", rel=rel, original="vol1.cbz", fmt="cbz",
               content=buf.getvalue(), item_kind="manga", item_title="测试漫画")
    return "mng_cbz001"


def _make_wav(path: Path, seconds: float = 0.2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))
    data = buf.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def test_txt_reader_chapters_font_and_progress(qapp, vault, tmp_path):
    from dslb.ui.reader_dialog import ReaderDialog

    text = "序言\n第一章 初见\n第一章正文内容。\n" + "行内容\n" * 40 + "\n第二章 再会\n第二章正文内容。\n" + "更多内容\n" * 20
    item_id, _rel = _make_txt(vault, text)
    dlg = ReaderDialog(vault.catalog, vault.root, item_id)
    dlg.resize(900, 640)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.mode == readers_core.MODE_TEXT
        assert "第一章 初见" in dlg.chapter_combo.itemText(0) or "第一章 初见" in dlg.chapter_combo.itemText(1)
        titles = [dlg.chapter_combo.itemText(i) for i in range(dlg.chapter_combo.count())]
        assert "第一章 初见" in titles and "第二章 再会" in titles
        assert "第一章正文内容" in dlg.text_view.toPlainText()
        # 章节跳转
        idx2 = titles.index("第二章 再会")
        dlg.chapter_combo.setCurrentIndex(idx2)
        qapp.processEvents()
        line = dlg._text_book.chapters[idx2][1]
        assert dlg._current_text_line() >= line - 2
        # 字号
        old = dlg._font_size
        dlg._change_font_size(2)
        assert dlg._font_size == old + 2
        dlg._change_font_size(-1)
        assert dlg._font_size == old + 1
        dlg.done(0)
        qapp.processEvents()
        prog = vault.catalog.get_progress(item_id, dlg.asset_id)
        assert prog is not None
        assert prog["position"] >= line - 2
        assert prog["total"] == dlg.text_view.document().blockCount()
        assert 0 <= prog["percent"] <= 100
    finally:
        if dlg.isVisible():
            dlg.close()


def test_epub_reader_chapters_html_and_progress(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    item_id = _make_epub(vault)
    dlg = ReaderDialog(vault.catalog, vault.root, item_id)
    dlg.resize(900, 640)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.mode == readers_core.MODE_EPUB
        assert dlg._epub_book.title == "测试EPUB" and dlg._epub_book.creator == "作者甲"
        assert dlg.chapter_combo.count() == 2
        html = dlg.epub_view.toHtml()
        assert "第一章 起点" in html and "这是第一章内容" in html
        assert "alert(1)" not in html
        assert "data:image/png;base64" in html
        dlg._show_epub_chapter(1, by_user=True)
        qapp.processEvents()
        html2 = dlg.epub_view.toHtml()
        assert "第二章 终局" in html2 and "这是第二章内容" in html2
        dlg.done(0)
        qapp.processEvents()
        prog = vault.catalog.get_progress(item_id, dlg.asset_id)
        assert prog is not None and int(prog["position"]) == 1
        assert prog["percent"] >= 50
    finally:
        if dlg.isVisible():
            dlg.close()


def test_manga_cbz_reader_single_double_rtl_and_progress(qapp, vault):
    from dslb.ui.reader_dialog import ReaderDialog

    item_id = _make_cbz(vault)
    dlg = ReaderDialog(vault.catalog, vault.root, item_id)
    dlg.resize(900, 640)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.mode == readers_core.MODE_MANGA
        assert dlg._comic.page_count == 3
        # 旧断言基于“适应宽度”缩放；新漫画阅读器默认适应页面由 test_reader_034 覆盖
        dlg._set_comic_fit("width")
        dlg._rerender_page()
        qapp.processEvents()
        assert not dlg.page_label.pixmap().isNull()
        assert "1 / 3" in dlg.page_label_top.text()
        single_w = dlg.page_label.pixmap().width()
        single_h = dlg.page_label.pixmap().height()
        dlg._step_page(1)
        qapp.processEvents()
        assert dlg._page_index == 1 and "2 / 3" in dlg.page_label_top.text()
        # 双页 + 从右向左：页 2、3 并排；右页为先
        dlg._show_page(1)
        dlg._set_page_mode(True)
        qapp.processEvents()
        dlg._rerender_page()
        qapp.processEvents()
        assert dlg._double_page and dlg.page_label_top.text().startswith("2-3")
        double_pix = dlg.page_label.pixmap()
        assert double_pix.width() == single_w and double_pix.height() < single_h
        assert not double_pix.isNull()
        dlg.btn_rtl.setChecked(True)
        dlg._toggle_rtl()
        qapp.processEvents()
        assert dlg._rtl and not dlg.page_label.pixmap().isNull()
        dlg._show_page(2)
        qapp.processEvents()
        dlg.done(0)
        qapp.processEvents()
        prog = vault.catalog.get_progress(item_id, dlg.asset_id)
        assert prog is not None and int(prog["position"]) == 2
        assert prog["finished"] == 1
    finally:
        if dlg.isVisible():
            dlg.close()


def test_manga_multiple_image_assets_as_pages(qapp, vault, tmp_path):
    from dslb.ui.reader_dialog import ReaderDialog

    vault.catalog.create_item("manga", "图片漫画", item_id="mng_imgs001")
    for i in range(3):
        p = tmp_path / f"page{i+1}.png"
        Image.new("RGB", (120, 160), (i * 60, 100, 180)).save(p, format="PNG")
        rel = f"library/manga/mng_imgs001/{p.name}"
        target = vault.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(p.read_bytes())
        vault.catalog.add_asset(
            "mng_imgs001", role="main", kind="image", rel_path=rel, original_name=p.name,
            format="png", size=target.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest(), meta={},
        )
    assets = vault.catalog.list_assets("mng_imgs001")
    assert readers_core.builtin_kind_for_asset(assets[0], "manga") == readers_core.MODE_MANGA
    dlg = ReaderDialog(vault.catalog, vault.root, "mng_imgs001", assets=assets)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.mode == readers_core.MODE_MANGA and dlg._comic.page_count == 3
        assert [p.name for p in dlg._comic._paths] == ["page1.png", "page2.png", "page3.png"]
    finally:
        dlg.done(0)


def test_pdf_reader_renders_and_saves_progress(qapp, vault, tmp_path):
    import pypdfium2 as pdfium
    from dslb.ui.reader_dialog import ReaderDialog

    raw = tmp_path / "sample.pdf"
    pdf = pdfium.PdfDocument.new()
    for _ in range(2):
        pdf.new_page(300, 400)
    pdf.save(str(raw))
    pdf.close()
    rel = "library/docs/doc_pdf001/sample.pdf"
    _add_asset(vault, "doc_pdf001", kind="pdf", rel=rel, original="sample.pdf", fmt="pdf",
               content=raw.read_bytes(), item_kind="docs", item_title="样本 PDF")
    dlg = ReaderDialog(vault.catalog, vault.root, "doc_pdf001")
    dlg.resize(900, 640)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.mode == readers_core.MODE_PDF
        assert dlg._pdf.page_count == 2
        dlg._rerender_page()
        qapp.processEvents()
        assert not dlg.page_label.pixmap().isNull()
        assert "1 / 2" in dlg.page_label_top.text()
        dlg._step_page(1)
        qapp.processEvents()
        assert dlg._page_index == 1 and "2 / 2" in dlg.page_label_top.text()
        dlg.done(0)
        qapp.processEvents()
        prog = vault.catalog.get_progress("doc_pdf001", dlg.asset_id)
        assert prog is not None and int(prog["position"]) == 1 and prog["finished"] == 1
    finally:
        if dlg.isVisible():
            dlg.close()


def test_video_surface_renders_qvideo_frame_and_clear(qapp):
    """回归：QVideoWidget 不出画 → 自绘 VideoSurface 收到 QVideoFrame 必须绘出画面并处理清空。"""
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtMultimedia import QVideoFrame
    from dslb.ui.media_player_dialog import VideoSurface

    surf = VideoSurface()
    surf.resize(200, 150)
    surf.show()
    qapp.processEvents()
    img = QImage(64, 48, QImage.Format.Format_RGB32)
    img.fill(QColor(220, 40, 40))
    frame = QVideoFrame(img)
    assert frame.isValid()
    surf.set_frame(frame)
    qapp.processEvents()
    out = surf.grab().toImage()
    c = out.pixelColor(100, 75)
    # 画面按比例居中：红色应明显占主导，不能是舞台背景 #0B1424
    assert c.red() > 150 and c.red() > c.green() * 2 and c.red() > c.blue() * 2
    surf.clear_frame()
    qapp.processEvents()
    cleared = surf.grab().toImage().pixelColor(100, 75)
    assert cleared.red() < 40 and cleared.blue() < 60
    surf.close()


def test_media_player_dialog_playlist_controls_and_resume(qapp, vault, tmp_path):
    from PySide6.QtMultimedia import QMediaPlayer
    from dslb.ui.media_player_dialog import MediaPlayerDialog

    vault.catalog.create_item("music", "测试专辑", item_id="mus_test001")
    for i, (name, title, artist) in enumerate([
        ("track1.wav", "第一首", "歌手甲"), ("track2.wav", "第二首", "歌手乙"),
    ], start=1):
        rel = f"library/music/mus_test001/{name}"
        data = _make_wav(vault.root / rel, seconds=0.2 + i * 0.05)
        vault.catalog.add_asset(
            "mus_test001", role="main", kind="audio", rel_path=rel, original_name=name,
            format="wav", size=len(data), sha256=hashlib.sha256(data).hexdigest(),
            meta={"title": title, "artist": artist, "album": "测试专辑"},
        )
    assets = vault.catalog.list_assets("mus_test001")
    # 预置第二首进度，验证续播待恢复
    second_id = int(assets[1]["id"])
    vault.catalog.save_progress("mus_test001", second_id, position=12.0, total=60.0, percent=20.0)
    from dslb.core.player_prefs import PlayerPrefs
    dlg = MediaPlayerDialog(vault.catalog, vault.root, "mus_test001", auto_play=False, prefs=PlayerPrefs())
    dlg.resize(1000, 680)
    dlg.show()
    qapp.processEvents()
    try:
        assert isinstance(dlg.player, QMediaPlayer)
        from dslb.ui.media_player_dialog import VideoSurface
        from PySide6.QtMultimedia import QVideoSink
        assert isinstance(dlg.video_sink, QVideoSink) and isinstance(dlg.video_widget, VideoSurface)
        assert len(dlg.assets) == 2 and dlg.playlist.count() == 2
        assert dlg.stage.currentWidget() is dlg.audio_page
        assert "第一首" in dlg.audio_title.text() and "歌手甲" in dlg.audio_artist.text()
        assert dlg.playlist.currentRow() == 0
        dlg.audio_output.setVolume(0.8)
        dlg.volume.setValue(35)
        assert abs(dlg.audio_output.volume() - 0.35) < 0.02
        dlg.btn_mute.setChecked(True)
        assert dlg.audio_output.isMuted()
        dlg.btn_mute.setChecked(False)
        assert not dlg.audio_output.isMuted()
        dlg.speed_combo.setCurrentIndex(4)  # 1.5x
        qapp.processEvents()
        assert abs(dlg.player.playbackRate() - 1.5) < 0.01
        dlg.play_asset(1, autoplay=False)
        qapp.processEvents()
        assert dlg._index == 1 and dlg.playlist.currentRow() == 1
        assert "第二首" in dlg.audio_title.text() and "歌手乙" in dlg.audio_artist.text()
        # 续播：加载第二首时 durationChanged 会恢复 12s（若后端已异步加载）；至少待恢复值已计算或已应用
        assert dlg._pending_resume_ms in (0, 12000)
        dlg.done(0)
        qapp.processEvents()
        prog = vault.catalog.get_progress("mus_test001", second_id)
        assert prog is not None and int(prog["position"]) == 12
    finally:
        if dlg.isVisible():
            dlg.close()


def test_catalog_progress_roundtrip(vault):
    vault.catalog.create_item("novel", "进度测试", item_id="nov_prog001")
    a = vault.catalog.save_progress("nov_prog001", None, position=5, total=10, percent=50)
    b = vault.catalog.get_progress("nov_prog001", None)
    assert b["position"] == 5 and b["total"] == 10 and b["percent"] == 50 and b["finished"] == 0
    c = vault.catalog.save_progress("nov_prog001", None, position=10, total=10, finished=True)
    d = vault.catalog.get_progress("nov_prog001", None)
    assert d["finished"] == 1 and d["percent"] == 100.0 and d["id"] == c["id"]
    assert vault.catalog.get_progress("nov_prog001", 1234) is None


def test_main_window_routes_supported_builtin_and_preserves_photo_external(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui import main_window as mw_mod
    from dslb.ui.main_window import MainWindow

    item_id, _rel = _make_txt(vault, "第一章 开始\n正文\n")
    calls = []
    monkeypatch.setattr(mw_mod, "open_builtin", lambda catalog, root, iid, **kw: calls.append((iid, kw)) or True)
    opened = []
    monkeypatch.setattr(shell_ops, "open_default", lambda p: opened.append(Path(p)))
    w = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    w.show()
    qapp.processEvents()
    try:
        assert w.model.rowCount() == 1
        w.table.setCurrentIndex(w.model.index(0, 0))
        w._on_item_activated(w.model.index(0, 0))
        assert calls and calls[-1][0] == item_id and opened == []
        menu = w._build_item_context_menu(w._selected_rows())
        actions = [a for a in menu.actions() if not a.isSeparator()]
        assert [a.text() for a in actions][:3] == ["内置播放 / 阅读", "用系统程序打开", "打开方式"]
        assert menu.defaultAction() is actions[0] and actions[0].font().bold()
        actions[1].trigger()
        assert opened and opened[-1].name == "book.txt"
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_open_builtin_router_chooses_reader_or_player(qapp, vault, monkeypatch):
    from dslb.ui import builtin as builtin_mod
    from dslb.ui import reader_dialog as rd_mod
    from dslb.ui import media_player_dialog as mp_mod

    txt_id, _ = _make_txt(vault, "第一章\n内容\n")
    vault.catalog.create_item("music", "路由音频", item_id="mus_route001")
    rel = "library/music/mus_route001/a.wav"
    data = _make_wav(vault.root / rel)
    vault.catalog.add_asset(
        "mus_route001", role="main", kind="audio", rel_path=rel, original_name="a.wav",
        format="wav", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={},
    )
    seen = []
    class FakeReader:
        def __init__(self, *a, **k):
            seen.append(("reader", a[2], k.get("asset_id")))
        def show(self):
            return None
    class FakePlayer:
        def __init__(self, *a, **k):
            seen.append(("player", a[2], k.get("start_asset_id")))
        def show(self):
            return None
    class FakeMusicPlayer(FakePlayer):
        def __init__(self, *a, **k):
            seen.append(("music", a[2], k.get("start_asset_id")))
    monkeypatch.setattr(builtin_mod, "ReaderDialog", FakeReader)
    monkeypatch.setattr(builtin_mod, "MediaPlayerDialog", FakePlayer)
    monkeypatch.setattr(builtin_mod, "MusicPlayerDialog", FakeMusicPlayer)
    monkeypatch.setattr(builtin_mod, "show_modeless_dialog", lambda d: d.show())
    assert builtin_mod.open_builtin(vault.catalog, vault.root, txt_id) is True
    assert builtin_mod.open_builtin(vault.catalog, vault.root, "mus_route001") is True
    assert seen[0][0] == "reader" and seen[0][1] == txt_id
    assert seen[1][0] == "music" and seen[1][1] == "mus_route001"
    # 不支持的照片资产返回 False
    assert builtin_mod.open_builtin(vault.catalog, vault.root, "missing") is False
