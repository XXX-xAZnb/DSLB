"""0.30.1：继续视图音频范围（普通音乐不进入，有声书/播客放行）+ 本地资源库默认收起。"""
from __future__ import annotations

import hashlib

import pytest


def _audio_file(vault, item_id: str, name: str = "track.wav") -> None:
    item = vault.catalog.get_item(item_id)
    rel = f"library/{item['kind']}/{item_id}/{name}"
    path = vault.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF0000")
    vault.catalog.add_asset(
        item_id, kind="audio", rel_path=rel, original_name=name, format="wav",
        size=8, sha256=hashlib.sha256(f"{item_id}-{name}".encode()).hexdigest(),
    )


def _start(catalog, item_id: str, pct: float = 25.0) -> None:
    catalog.save_progress(item_id, None, position=pct, total=100, percent=pct, finished=False)


def _seed_continue_library(vault):
    c = vault.catalog
    ids = {}
    ids["anime"] = c.create_item("anime", "番剧进行中")
    _audio_file(vault, ids["anime"], "episode.wav")
    _start(c, ids["anime"], 30)
    ids["song"] = c.create_item("music", "普通歌曲进行中")
    _audio_file(vault, ids["song"], "song.wav")
    _start(c, ids["song"], 22)
    ids["title_only"] = c.create_item("music", "播客标题但没有标签")
    _audio_file(vault, ids["title_only"], "title.wav")
    _start(c, ids["title_only"], 18)
    ids["audiobook"] = c.create_item("music", "有声书专辑", tags=["有声书"])
    _audio_file(vault, ids["audiobook"], "book.wav")
    _start(c, ids["audiobook"], 12)
    ids["podcast"] = c.create_item("music", "Podcast Show", tags=["Podcast"])
    _audio_file(vault, ids["podcast"], "pod.wav")
    _start(c, ids["podcast"], 15)
    ids["radio"] = c.create_item("music", "广播剧合集", tags=["广播剧"])
    _audio_file(vault, ids["radio"], "radio.wav")
    _start(c, ids["radio"], 8)
    ids["finished"] = c.create_item("music", "听完的有声书", tags=["有声书"])
    _audio_file(vault, ids["finished"], "done.wav")
    c.save_progress(ids["finished"], None, position=100, total=100, percent=100, finished=True)
    ids["book"] = c.create_item("book", "书籍音频进行中")
    _audio_file(vault, ids["book"], "book_audio.wav")
    _start(c, ids["book"], 55)
    ids["novel"] = c.create_item("novel", "未开始的小说")
    ids["docs"] = c.create_item("docs", "资料进行中")
    _start(c, ids["docs"], 40)
    return ids


def test_continue_scope_excludes_music_and_allows_spoken_audio_tags(vault):
    ids = _seed_continue_library(vault)
    c = vault.catalog
    in_progress_all = {r["id"] for r in c.list_items(progress="in_progress")}
    # 通用进度筛选语义不变：普通音乐仍在 in_progress 里
    assert ids["song"] in in_progress_all
    assert ids["title_only"] in in_progress_all
    assert ids["finished"] not in in_progress_all

    expected = {
        ids["anime"], ids["audiobook"], ids["podcast"], ids["radio"],
        ids["book"], ids["docs"],
    }
    rows = c.list_items(progress="in_progress", continue_only=True)
    assert {r["id"] for r in rows} == expected
    assert ids["song"] not in {r["id"] for r in rows}
    assert ids["title_only"] not in {r["id"] for r in rows}  # 只靠标题关键词不猜，必须标签/分类
    assert ids["finished"] not in {r["id"] for r in rows}
    assert ids["novel"] not in {r["id"] for r in rows}
    # continue_only 不传 progress 时默认按进行中
    assert {r["id"] for r in c.list_items(continue_only=True)} == expected
    assert c.count_items(progress="in_progress", continue_only=True) == len(expected)
    assert c.count_items(continue_only=True) == len(expected)
    # 叠加标签 AND 仍生效（有声书只有一个进行中）
    assert [r["id"] for r in c.list_items(tags=["有声书"], progress="in_progress", continue_only=True)] == [ids["audiobook"]]
    # 大小写不敏感命中 Podcast
    assert ids["podcast"] in {r["id"] for r in c.list_items(query="Podcast", continue_only=True)}
def test_music_presets_include_spoken_audio_markers():
    from dslb.core.tag_presets import (
        AUDIO_CONTINUE_TAGS, groups_for_kind, preset_names_for,
    )

    names = preset_names_for("music")
    for marker in ("有声书", "有声小说", "广播剧", "播客"):
        assert marker in names
        assert marker in AUDIO_CONTINUE_TAGS
    groups = groups_for_kind("music")
    assert groups[1][0] == "节目类型"
    assert "有声书" in groups[1][1] and "播客" in groups[1][1]
    # 原有音乐风格标签仍在
    assert "摇滚" in names and "无损" in names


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
        config=AppConfig(vault_root=str(vault.root), default_view="detail", auto_thumbnails=False),
    )
    w.show()
    return w


def _ids(window) -> list[str]:
    return [window.model.row_at(r)["id"] for r in range(window.model.rowCount())]


def test_window_continue_scope_and_default_collapsed(qapp, vault):
    from PySide6.QtCore import Qt

    from dslb.ui.sidebar import ROLE_COUNT, ROLE_EXPANDED

    ids = _seed_continue_library(vault)
    w = _new_window(vault)
    qapp.processEvents()
    try:
        # 1) 本地资源库默认收起：父箭头收起、10 个分类子行隐藏、高度收紧
        assert w._archive_collapsed is True
        assert w.sidebar.item(0).data(ROLE_EXPANDED) is False
        assert w.sidebar.isRowHidden(1) and w.sidebar.isRowHidden(10)
        assert w.sidebar.height() == 36 + 2
        assert w.smart_sidebar.isVisible() and w.smart_sidebar.currentRow() == -1
        assert all(not w.smart_sidebar.item(r).isHidden() for r in range(3))
        # 刷新不应偷偷展开
        w.refresh()
        qapp.processEvents()
        assert w._archive_collapsed is True and w.sidebar.isRowHidden(1)

        # 2) 智能视图计数：继续只算番剧/有声书/播客/广播剧/书籍/资料，不算普通歌曲或只有标题关键词的歌
        expected_continue = {
            ids["anime"], ids["audiobook"], ids["podcast"], ids["radio"],
            ids["book"], ids["docs"],
        }
        counts = [w.smart_sidebar.item(r).data(ROLE_COUNT) for r in range(3)]
        assert counts[0] == len(expected_continue)
        assert counts[1] == 10  # 库内全部条目
        assert counts[2] == 0
        assert w.sidebar.item(1).data(ROLE_COUNT) == 1  # 番剧（子行隐藏时计数仍正确）
        assert w.sidebar.item(9).data(ROLE_COUNT) == 6  # 音乐分类总数不因继续视图收紧而改变

        # 3) 真实进入继续视图：普通音乐不在结果中，有声书/播客在
        w.smart_sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._smart_view == "continue"
        assert set(_ids(w)) == expected_continue
        assert ids["song"] not in _ids(w) and ids["title_only"] not in _ids(w)
        assert ids["finished"] not in _ids(w)
        assert w.sidebar.currentRow() == -1
        assert w.sort_combo.currentText() == "最近播放" and not w.sort_combo.isEnabled()
        # 在继续视图里按标签「有声书」筛选只留有声书专辑（不是已听完的那条）
        w._filter_tags = ["有声书"]
        w.refresh()
        qapp.processEvents()
        assert _ids(w) == [ids["audiobook"]]
        w._reset_manual_filters()
        qapp.processEvents()
        assert set(_ids(w)) == expected_continue

        # 4) 展开/收起本地资源库：智能视图和当前范围保持；展开后刷新不重新收起
        w._toggle_archive_group()
        qapp.processEvents()
        assert w._archive_collapsed is False
        assert w.sidebar.item(0).data(ROLE_EXPANDED) is True
        assert not w.sidebar.isRowHidden(1) and not w.sidebar.isRowHidden(10)
        assert w.sidebar.height() == 36 + 10 * 28 + 2
        assert w._smart_view == "continue" and set(_ids(w)) == expected_continue
        w.refresh()
        qapp.processEvents()
        assert w._archive_collapsed is False and not w.sidebar.isRowHidden(1)
        w._toggle_archive_group()
        qapp.processEvents()
        assert w._archive_collapsed is True
        assert w.sidebar.isRowHidden(1) and w.sidebar.item(0).data(ROLE_EXPANDED) is False
        assert w._smart_view == "continue" and set(_ids(w)) == expected_continue
        # 5) 回全部：普通音乐又能看到（只有继续视图收紧音频范围）
        w.sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._smart_view is None
        assert ids["song"] in _ids(w)
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
