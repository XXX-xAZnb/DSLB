"""图标视图媒体角标与媒体摘要测试。"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QListView, QStyle, QStyleOptionViewItem

from dslb.config import AppConfig
from dslb.core.vault import Vault
from dslb.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _thumb(vault, iid: str, color=(40, 110, 170)) -> str:
    p = vault.root / ".vault" / "thumbs" / f"{iid}.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (160, 100), color).save(p)
    return f".vault/thumbs/{iid}.jpg"


def _add(vault, iid, kind, title, ak, fmt, meta=None, color=(40, 110, 170)):
    vault.catalog.create_item(kind, title, item_id=iid)
    vault.catalog.set_cover_rel(iid, _thumb(vault, iid, color))
    vault.catalog.add_asset(
        iid, role="main", kind=ak, rel_path=f"library/{kind}/{iid}/demo.{fmt}",
        original_name=f"{title}.{fmt}", format=fmt, size=2_000_000,
        sha256=hashlib.sha256(iid.encode()).hexdigest(), meta=meta or {},
    )


def test_asset_media_summaries_and_icon_badges(qapp, vault):
    _add(vault, "pho_badge1", "photo", "海边旅行照片", "image", "jpg", {}, (40, 110, 170))
    _add(vault, "ani_badge2", "anime", "沉默的魔女", "video", "mp4", {"duration": 1425.0}, (70, 55, 130))
    for k in range(2, 14):
        vault.catalog.add_asset(
            "ani_badge2", role="main", kind="video", rel_path=f"library/anime/ani_badge2/ep{k}.mp4",
            original_name=f"ep{k}.mp4", format="mp4", size=1_000_000,
            sha256=hashlib.sha256(f"ep{k}".encode()).hexdigest(), meta={"duration": 1425.0},
        )
    _add(vault, "mus_badge3", "music", "夜航精选", "audio", "flac", {}, (30, 120, 100))
    _add(vault, "bok_badge4", "book", "一本电子书", "epub", "epub", {}, (80, 80, 100))

    # Catalog 摘要：照片格式/张数、视频集数/时长、音乐格式、文档格式
    summary = vault.catalog.asset_media_summaries()
    assert summary["pho_badge1"]["image_count"] == 1
    assert summary["pho_badge1"]["image_format"] == "JPG"
    assert summary["ani_badge2"]["video_count"] == 13
    assert summary["ani_badge2"]["duration"] == 1425.0
    assert summary["ani_badge2"]["video_format"] == "MP4"
    assert summary["mus_badge3"]["audio_count"] == 1 and summary["mus_badge3"]["audio_format"] == "FLAC"
    assert summary["bok_badge4"]["doc_format"] == "EPUB"

    w = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    w.resize(1100, 700)
    w.show()
    qapp.processEvents()
    try:
        rows = {r["id"]: r for r in [w.model.row_at(i) for i in range(w.model.rowCount())] if r}
        assert rows["ani_badge2"]["_media"]["video_count"] == 13
        assert rows["ani_badge2"]["_kind_label"] == "番剧"
        assert rows["mus_badge3"]["_media"]["audio_format"] == "FLAC"
        assert rows["pho_badge1"]["_kind_label"] == "照片"

        # 只有图标模式开启角标委托；详细模式关闭（主库已移除紧凑列表）
        delegate = w._icon_delegate
        w._set_view_mode("icon"); qapp.processEvents()
        assert delegate.icon_mode is True and w.list_view.viewMode() == QListView.ViewMode.IconMode
        w._set_view_mode("detail"); qapp.processEvents()
        assert delegate.icon_mode is False

        # 直接驱动委托绘制：开启角标应比关闭多出深色圆角徽标像素
        w._set_view_mode("icon"); qapp.processEvents()
        model = w.list_model
        idx = model.index(0, 0)
        def render(icon_mode: bool) -> QImage:
            delegate.icon_mode = icon_mode
            img = QImage(300, 260, QImage.Format.Format_ARGB32)
            img.fill(Qt.GlobalColor.white)
            p = QPainter(img)
            opt = QStyleOptionViewItem()
            opt.rect = QRect(10, 10, 250, 230)
            opt.state = QStyle.StateFlag.State_Enabled
            opt.widget = w.list_view
            opt.decorationSize = QSize(176, 132)
            delegate.paint(p, opt, idx)
            p.end()
            return img

        plain = render(False)
        badged = render(True)
        assert badged != plain  # 图标模式启用角标会改变绘制结果（真实截屏见 docs/preview-blue-icon-badges-*.png）
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
