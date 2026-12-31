"""0.70.1：品牌图标为对称展开书本，透明圆角与白色书页正确。"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_brand_pixmap_uses_symmetric_book_icon(qapp):
    from dslb.ui.endfield import brand_pixmap

    pm = brand_pixmap(64, "light")
    assert not pm.isNull() and pm.width() == 64 and pm.height() == 64
    img = pm.toImage()
    assert img.pixelColor(0, 0).alpha() == 0  # 外侧透明圆角
    assert img.pixelColor(32, 55).alpha() > 0  # 底部品牌蓝底
    page = img.pixelColor(18, 28)
    assert page.alpha() > 200 and page.red() > 220 and page.green() > 220 and page.blue() > 220
    assert brand_pixmap(16, "dark").toImage().pixelColor(0, 0).alpha() == 0
