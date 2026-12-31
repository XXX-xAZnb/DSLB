"""优化第四批（Must 4）：刮削页/缩略图 QThread 生命周期保护。"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _new_window(vault):
    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail",
                         auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    return w


class _FakeWorker:
    def __init__(self):
        self.running = True
        self.stops = 0
        self.waits: list = []

    def isRunning(self):
        return self.running

    def stop(self):
        self.stops += 1

    def wait(self, timeout=None):
        self.waits.append(timeout)
        # 旧实现固定 wait(3000) 一次就放弃；模拟单次缩略图解码超过 3 秒仍在运行
        if timeout == 3000:
            return False
        self.running = False
        return True


class _FakeBusyMetaPage:
    def is_busy(self):
        return True


def test_busy_metadata_page_not_replaced_and_blocks_exit(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from dslb.ui import main_window as mw_mod

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    w = _new_window(vault)
    qapp.processEvents()
    fake = _FakeBusyMetaPage()
    w._metadata_page = fake
    w._show_from_tray = lambda: None
    try:
        page = w._ensure_metadata_page(item_ids=["x"])
        assert page is fake  # 忙时保留旧页，不 removeWidget/deleteLater
        assert w._metadata_scrape_busy() is True
        assert w._ensure_idle() is False
        w._quit_from_tray()
        assert w._quitting is False
    finally:
        w._metadata_page = None
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_thumbnail_stop_waits_until_worker_actually_finishes(qapp, vault, monkeypatch):
    from dslb.ui.asset_picker_dialog import AssetPickerDialog

    w = _new_window(vault)
    qapp.processEvents()
    try:
        fake = _FakeWorker()
        w._thumb_worker = fake
        w._stop_thumbnail_worker()
        assert fake.stops == 1
        assert fake.running is False
        assert w._thumb_worker is None
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()

    item_id = vault.catalog.create_item("docs", "空资料")
    monkeypatch.setattr(AssetPickerDialog, "_start_thumb_worker", lambda self: None)
    picker = AssetPickerDialog(vault.catalog, vault.root, item_id)
    picker.show()
    qapp.processEvents()
    try:
        fake2 = _FakeWorker()
        picker._thumb_worker = fake2
        picker._stop_thumb_worker()
        assert fake2.stops == 1
        assert fake2.running is False
        assert picker._thumb_worker is None
    finally:
        picker.close()
        qapp.processEvents()
