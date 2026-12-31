import pytest
from PySide6.QtWidgets import QApplication

from dslb.core.importer import ImportService
from dslb.core.drafts import ItemDraft
from dslb.core.vault import Vault
from dslb.ui.main_window import MainWindow
from dslb.ui.workers import ImportWorker


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_main_window_smoke(qapp, tmp_path, make_file):
    v = Vault.open(tmp_path / "vault")
    try:
        src = make_file("sample.txt", "hello gui")
        ImportService(v.catalog, v.root).import_paths([src])
        w = MainWindow(v)
        w.show()
        qapp.processEvents()
        assert w.sidebar.count() == 11
        assert w.sidebar.item(0).text() == "本地资源库（1）"
        assert w.sidebar.item(7).text() == "小说（1）"
        assert w.model.rowCount() == 1
        row = w.model.row_at(0)
        assert row["title"] == "sample" and row["asset_count"] == 1

        # 搜索：无结果 → 空态
        w.search_box.setText("找不到的词")
        w.refresh()
        qapp.processEvents()
        assert w.model.rowCount() == 0
        assert w.empty_label.isVisible()

        # 搜索命中
        w.search_box.setText("sample")
        w._search_timer.stop()
        w.refresh()
        qapp.processEvents()
        assert w.model.rowCount() == 1
        assert not w.empty_label.isVisible()

        # 侧栏按类型过滤
        w.search_box.setText("")
        w.sidebar.setCurrentRow(1)  # 番剧
        qapp.processEvents()
        assert w.model.rowCount() == 0
        from dslb.ui.sidebar import ROLE_TITLE
        assert w._current_kind() == "anime"
        assert w.sidebar.item(1).data(ROLE_TITLE) == "番剧"
        w.sidebar.setCurrentRow(7)  # 小说
        qapp.processEvents()
        assert w.model.rowCount() == 1

        w._quitting = True
        w.close()
        qapp.processEvents()
    finally:
        v.close()


def test_theme_menu_and_dialog_colors(qapp):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QMenu

    from dslb.ui.theme import APP_QSS, apply_theme, build_palette, build_qss

    pal = build_palette()
    assert pal.color(QPalette.ColorRole.Window).lightness() > 200
    assert pal.color(QPalette.ColorRole.WindowText).lightness() < 80
    assert pal.color(QPalette.ColorRole.Text).lightness() < 80
    assert "QMenu::item" in APP_QSS and "color: #0F172A" in APP_QSS
    assert "QMenu::item:selected { background-color: #C9DBF0; color: #0071E3; }" in APP_QSS
    # 白蓝强调色；旧黄色强调已移除
    assert "#0071E3" in APP_QSS and "#0E100C" not in APP_QSS and "#F2E500" not in APP_QSS
    assert "QFrame#appHeader" in APP_QSS and "appBrand" in APP_QSS

    # 深色主题：显式深色调色板 + 对应 QSS
    dark = build_palette("dark")
    assert dark.color(QPalette.ColorRole.Window).lightness() < 50
    assert dark.color(QPalette.ColorRole.WindowText).lightness() > 180
    assert dark.color(QPalette.ColorRole.Base).lightness() < 60
    dark_qss = build_qss("dark")
    # 0.51.0 黑曜石黑紫夜间配色
    assert "color: #F5F2FB" in dark_qss and "#A78BFA" in dark_qss and "#F4F7FB" not in dark_qss

    # 托盘右键菜单：显式浅底深字，渲染结果必须有深色文字像素
    apply_theme(qapp, "light")
    menu = QMenu()
    menu.addAction("显示主窗口")
    menu.addAction("退出 DSLB")
    menu.show()
    qapp.processEvents()
    img = menu.grab().toImage()
    dark_pixels = 0
    for y in range(img.height()):
        for x in range(img.width()):
            if img.pixelColor(x, y).lightness() < 90:
                dark_pixels += 1
    bg = img.pixelColor(img.width() - 3, 3).lightness()
    menu.close()
    assert dark_pixels > 10, "菜单文字不可见：没有深色像素"
    assert bg > 200, "菜单背景不是浅色"

    # 深色主题下菜单/弹窗也必须可读：深底浅字
    apply_theme(qapp, "dark")
    menu2 = QMenu()
    menu2.addAction("显示主窗口")
    menu2.addAction("退出 DSLB")
    menu2.show()
    qapp.processEvents()
    img2 = menu2.grab().toImage()
    light_pixels = 0
    for y in range(img2.height()):
        for x in range(img2.width()):
            if img2.pixelColor(x, y).lightness() > 160:
                light_pixels += 1
    bg2 = img2.pixelColor(img2.width() - 3, 3).lightness()
    menu2.close()
    assert light_pixels > 10, "深色菜单文字不可见：没有浅色像素"
    assert bg2 < 90, "深色菜单背景不是深色"
    apply_theme(qapp, "light")


def test_worker_imports_in_thread(qapp, tmp_path, make_file):
    v = Vault.open(tmp_path / "vault")
    try:
        src = make_file("ep1.mkv", b"fake-mkv")
        w = MainWindow(v)
        w.show()
        w._quitting = True
        draft = ItemDraft(title="ep1", kind="movie", files=[(src, src.name)])
        payload = {"drafts": [draft.to_dict()]}
        job_id = v.catalog.enqueue_job("import", payload)
        worker = ImportWorker(str(v.db_path), str(v.root), job_id, payload)
        got = []
        worker.succeeded.connect(lambda jid, data: got.append((jid, data)))
        worker.start()
        assert worker.wait(15000)
        qapp.processEvents()
        assert got and got[0][0] == job_id and got[0][1]["copied"] == 1
        job = v.catalog.get_job(job_id)
        assert job["status"] == "done"
        w.refresh()
        assert w.model.rowCount() == 1
        assert w.model.row_at(0)["title"] == "ep1"
        w.close()
        qapp.processEvents()
    finally:
        v.close()
