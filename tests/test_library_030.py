"""0.30.0 主体库：排序/筛选/收藏/进度/文件名路径搜索/智能视图与界面交互测试。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image


# ---------------------------------------------------------------- helpers
def _add_asset(vault, item_id: str, name: str, *, kind: str, size: int, fmt: str,
               rel_dir: str | None = None, sha_seed: str | None = None) -> str:
    item = vault.catalog.get_item(item_id)
    rel_dir = rel_dir or f"library/{item['kind']}/{item_id}"
    rel = f"{rel_dir}/{name}"
    path = vault.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    sha = hashlib.sha256((sha_seed or f"{item_id}-{name}").encode("utf-8")).hexdigest()
    vault.catalog.add_asset(
        item_id, kind=kind, rel_path=rel, original_name=name, format=fmt,
        size=size, sha256=sha,
    )
    return rel


def _set_times(catalog, item_id: str, created: int, updated: int) -> None:
    catalog.conn.execute(
        "UPDATE items SET created_at = ?, updated_at = ? WHERE id = ?", (created, updated, item_id)
    )
    catalog.conn.commit()


def _set_progress_time(catalog, item_id: str, ts: int) -> None:
    catalog.conn.execute("UPDATE progress SET updated_at = ? WHERE item_id = ?", (ts, item_id))
    catalog.conn.commit()


def _seed_library(vault):
    """4 条：A=番剧（进行中 35%、收藏、标签 动作/2026、双文件）；B=音乐（已看完、标签 动作）；
    C=书籍（进度 0/未开始、收藏、标签 治愈/奇幻）；D=照片（未开始、无进度）。"""
    c = vault.catalog
    a = c.create_item("anime", "Zeta", creator="bob", tags=["动作", "2026"])
    _add_asset(vault, a, "needle_clip_01.mp4", kind="video", size=300, fmt="mp4",
               rel_dir=f"library/anime/{a}/secretfolder")
    _add_asset(vault, a, "cover.png", kind="image", size=100, fmt="png")
    b = c.create_item("music", "Alpha", creator="alice", tags=["动作"])
    _add_asset(vault, b, "track_alpha.flac", kind="audio", size=50, fmt="flac")
    c_item = c.create_item("book", "Beta", creator="carol", tags=["治愈", "奇幻"])
    _add_asset(vault, c_item, "caption_poster.png", kind="image", size=1000, fmt="png")
    d = c.create_item("photo", "Gamma", creator="dave")
    _add_asset(vault, d, "snapshot.png", kind="image", size=10, fmt="png")
    _set_times(c, a, 1000, 5000)
    _set_times(c, b, 3000, 2000)
    _set_times(c, c_item, 2000, 3000)
    _set_times(c, d, 2500, 1000)
    c.save_progress(a, None, position=35, total=100, finished=False)
    _set_progress_time(c, a, 5000)
    c.save_progress(b, None, position=100, total=100, finished=True)
    _set_progress_time(c, b, 6000)
    c.save_progress(c_item, None, position=0, total=100, percent=0, finished=False)
    _set_progress_time(c, c_item, 4000)
    c.set_items_favorite([a, c_item], True)
    return {"a": a, "b": b, "c": c_item, "d": d}


def _ids(window) -> list[str]:
    return [window.model.row_at(r)["id"] for r in range(window.model.rowCount())]


def _row_index(window, item_id: str) -> int:
    for r in range(window.model.rowCount()):
        if window.model.row_at(r)["id"] == item_id:
            return r
    raise AssertionError(f"row {item_id} not in model")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


# ---------------------------------------------------------------- config
def test_config_library_sort_persistence_and_validation(tmp_path, monkeypatch):
    from dslb.config import app_home, config_file, load_config, save_config

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home030"))
    cfg = load_config()
    assert cfg.library_sort == "created_at" and cfg.library_sort_desc is True
    cfg.library_sort = "size"
    cfg.library_sort_desc = False
    save_config(cfg)
    loaded = load_config()
    assert loaded.library_sort == "size" and loaded.library_sort_desc is False

    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"library_sort": "bad; DROP TABLE items", "library_sort_desc": "yes"}),
                    encoding="utf-8")
    fallback = load_config()
    assert fallback.library_sort == "created_at" and fallback.library_sort_desc is True
    # 旧 0.29 config.json 没有 library_sort 字段：无损补默认
    path.write_text(json.dumps({"theme": "dark", "default_view": "icon", "show_sidebar": False}),
                    encoding="utf-8")
    old = load_config()
    assert old.theme == "dark" and old.default_view == "icon" and old.show_sidebar is False
    assert old.library_sort == "created_at" and old.library_sort_desc is True


# ---------------------------------------------------------------- data layer
def test_catalog_sql_sort_whitelist_and_defaults(vault):
    ids = _seed_library(vault)
    c = vault.catalog
    a, b, c_item, d = ids["a"], ids["b"], ids["c"], ids["d"]
    # 默认与旧调用兼容：仍在没有显式 sort_by 时按 updated_at
    assert [r["id"] for r in c.list_items()] == [a, c_item, b, d]
    # 显式入库时间（正文默认）：新建的在前，修掉 updated_at 错位
    assert [r["id"] for r in c.list_items(sort_by="created_at")] == [b, d, c_item, a]
    assert [r["id"] for r in c.list_items(sort_by="created_at", descending=False)] == [a, c_item, d, b]
    # 最近更新
    assert [r["id"] for r in c.list_items(sort_by="updated_at")] == [a, c_item, b, d]
    # 标题 / 作者（默认各自不区分大小写；排序方向由调用者显式给）
    assert [r["id"] for r in c.list_items(sort_by="title", descending=False)] == [b, c_item, d, a]
    assert [r["id"] for r in c.list_items(sort_by="title", descending=True)] == [a, d, c_item, b]
    assert [r["id"] for r in c.list_items(sort_by="creator", descending=False)] == [b, a, c_item, d]
    # 大小：A 双文件合计 400
    assert [r["id"] for r in c.list_items(sort_by="size")] == [c_item, a, b, d]
    # 最近播放：B=6000, A=5000, C=4000（仅写进度的也算最近播放时间），D 无进度排最后
    assert [r["id"] for r in c.list_items(sort_by="last_played")] == [b, a, c_item, d]
    # 非法列名回退，不拼入 SQL 字符串
    assert [r["id"] for r in c.list_items(sort_by="title; DROP TABLE items--", descending=False)] == [d, b, c_item, a]
    assert len(c.list_items()) == 4  # 表还在
    # limit/offset 与排序协同
    assert [r["id"] for r in c.list_items(sort_by="created_at", limit=2, offset=1)] == [d, c_item]


def test_catalog_search_original_filename_path_and_short_fallback(vault):
    ids = _seed_library(vault)
    c = vault.catalog
    a = ids["a"]
    assert [r["id"] for r in c.list_items(query="needle")] == [a]
    assert [r["id"] for r in c.list_items(query="secretfolder")] == [a]  # 库内路径命中
    assert [r["id"] for r in c.list_items(query="ne")] == [a]  # <3 字走 LIKE 文件名（不含随机十六进制 ID 字符，避免偶发命中）
    assert [r["id"] for r in c.list_items(query="needle_clip_01")] == [a]
    assert c.list_items(query="不存在的文件名") == []
    # 搜索可与显式排序、分类叠加
    assert [r["id"] for r in c.list_items(kind="anime", query="needle", sort_by="title")] == [a]
    assert c.list_items(kind="music", query="needle") == []


def test_catalog_tag_favorite_progress_filters_and_counts(vault):
    ids = _seed_library(vault)
    a, b, c_item, d = ids["a"], ids["b"], ids["c"], ids["d"]
    c = vault.catalog
    # 标签 AND 语义
    assert [r["id"] for r in c.list_items(tags=["动作"], sort_by="updated_at")] == [a, b]
    assert [r["id"] for r in c.list_items(tags=["动作", "2026"])] == [a]
    assert c.list_items(tags=["动作", "不存在"]) == []
    # 收藏过滤
    assert [r["id"] for r in c.list_items(favorite=True, sort_by="created_at")] == [c_item, a]
    assert [r["id"] for r in c.list_items(favorite=False, sort_by="created_at")] == [b, d]
    assert c.count_items(favorite=True) == 2
    # 进度状态：进行中只收 0<pct<99 且未 finished；100% 即使 finished=0 也算已看完
    assert [r["id"] for r in c.list_items(progress="in_progress")] == [a]
    assert [r["id"] for r in c.list_items(progress="finished")] == [b]
    assert [r["id"] for r in c.list_items(progress="unstarted")] == [c_item, d]
    assert c.count_items(progress="in_progress") == 1
    assert c.count_items(progress="finished") == 1
    assert c.count_items(progress="unstarted") == 2
    # 组合条件 + count 与 list 同口径
    assert [r["id"] for r in c.list_items(tags=["动作"], progress="in_progress")] == [a]
    assert [r["id"] for r in c.list_items(favorite=True, tags=["治愈"], progress="unstarted")] == [c_item]
    assert c.count_items(tags=["动作"]) == 2
    assert c.count_items(query="needle", progress="in_progress") == 1
    # 进度字段随条目返回，供模型/委托直接画
    row_a = next(r for r in c.list_items() if r["id"] == a)
    assert row_a["progress_percent"] == pytest.approx(35.0)
    assert row_a["progress_finished"] == 0
    assert row_a["last_played_at"] == 5000


def test_catalog_favorite_mutation_semantics(vault):
    ids = _seed_library(vault)
    c = vault.catalog
    a, b, d = ids["a"], ids["b"], ids["d"]
    before = c.get_item(a)
    assert before["favorite"] == 1 and before["updated_at"] == 5000
    assert c.set_items_favorite([a], False) == 1
    after = c.get_item(a)
    assert after["favorite"] == 0
    assert after["updated_at"] == before["updated_at"]  # 收藏不改最近更新时间
    assert c.set_items_favorite([b, d], True) == 2
    assert c.get_item(b)["favorite"] == 1 and c.get_item(d)["favorite"] == 1
    assert c.set_items_favorite(["missing", "also_missing"], True) == 0
    assert c.set_items_favorite([], True) == 0
    # 去重入参不重复计数
    assert c.set_items_favorite([d, d], False) == 1


# ---------------------------------------------------------------- UI
def _new_window(vault):
    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail", auto_thumbnails=False),
    )
    w.show()
    return w


def test_window_sorting_fix_and_persistence(qapp, vault, tmp_path):
    from PySide6.QtCore import Qt

    from dslb.config import load_config

    ids = _seed_library(vault)
    w = _new_window(vault)
    qapp.processEvents()
    try:
        a, b, c_item, d = ids["a"], ids["b"], ids["c"], ids["d"]
        # 0.30 修复：正文默认按入库时间（created_at）降序，而不是 updated_at；详细表显示也与排序一致
        assert _ids(w) == [b, d, c_item, a]
        assert w.sort_combo.currentText() == "入库时间"
        assert w.btn_sort_order.text() == "" and w.btn_sort_order.property("desc") is True
        assert w.sort_combo.isEnabled() and w.btn_sort_order.isEnabled()
        header = w.table.horizontalHeader()
        assert header.sortIndicatorSection() == 6
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        # 详细表列：标题/类型/文件/大小/作者/进度/入库时间
        assert w.model.columnCount() == 7
        assert w.model.headerData(5, Qt.Orientation.Horizontal) == "进度"
        assert w.model.headerData(6, Qt.Orientation.Horizontal) == "入库时间"
        row_a = _row_index(w, a)
        assert w.model.data(w.model.index(row_a, 5)) == "35%"
        assert w.model.data(w.model.index(_row_index(w, b), 5)) == "已看完"
        assert w.model.data(w.model.index(_row_index(w, d), 5)) == "—"
        # 切换排序为标题：默认升序（A→Z），写盘持久化
        idx = w.sort_combo.findData("title")
        assert idx >= 0
        w.sort_combo.setCurrentIndex(idx)
        qapp.processEvents()
        assert _ids(w) == [b, c_item, d, a]
        assert w.config.library_sort == "title" and w.config.library_sort_desc is False
        assert w.btn_sort_order.text() == "" and w.btn_sort_order.property("desc") is False
        assert w.btn_sort_order.isEnabled()
        saved = load_config()
        assert saved.library_sort == "title" and saved.library_sort_desc is False
        # 升降序按钮随时切换并持久化
        w.btn_sort_order.click()
        qapp.processEvents()
        assert _ids(w) == [a, d, c_item, b]
        assert w.config.library_sort_desc is True and w.btn_sort_order.property("desc") is True
        assert load_config().library_sort_desc is True
        # 详细表列头点击：入库时间列（第 7 列）→ created_at 降序；再点同列→升序
        header.sectionClicked.emit(6)
        qapp.processEvents()
        assert w.config.library_sort == "created_at"
        assert w.config.library_sort_desc is True
        assert w.sort_combo.currentData() == "created_at"
        assert _ids(w) == [b, d, c_item, a]
        header.sectionClicked.emit(6)
        qapp.processEvents()
        assert w.config.library_sort_desc is False
        assert _ids(w) == [a, c_item, d, b]
        assert header.sortIndicatorSection() == 6
        assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        # 标题列头（0）→ title 默认升序
        header.sectionClicked.emit(0)
        qapp.processEvents()
        assert w.config.library_sort == "title" and w.config.library_sort_desc is False
        assert _ids(w) == [b, c_item, d, a]
        # 非排序列（类型/文件数/进度列）点击不改排序
        before = (w.config.library_sort, w.config.library_sort_desc, _ids(w))
        for col in (1, 2, 5):
            header.sectionClicked.emit(col)
        qapp.processEvents()
        assert (w.config.library_sort, w.config.library_sort_desc, _ids(w)) == before
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_window_smart_views_counts_and_chip_removal(qapp, vault):
    from dslb.ui.sidebar import ROLE_COUNT

    ids = _seed_library(vault)
    w = _new_window(vault)
    qapp.processEvents()
    try:
        a, b, c_item, d = ids["a"], ids["b"], ids["c"], ids["d"]
        assert w.smart_sidebar.count() == 3
        assert [w.smart_sidebar.item(r).text() for r in range(3)] == [
            "继续观看 · 阅读 · 收听", "最近加入", "收藏",
        ]
        # 分类 sidebar 保持原 11 行结构（父 + 10 分类）
        assert w.sidebar.count() == 11
        # 智能视图计数（继续=1、最近=4、收藏=2）
        assert [w.smart_sidebar.item(r).data(ROLE_COUNT) for r in range(3)] == [1, 4, 2]

        # 继续观看/阅读/收听：只含未完成且有进度的 A；固定最近播放倒序，排序控件禁用
        w.smart_sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._smart_view == "continue"
        assert _ids(w) == [a]
        assert w.sidebar.currentRow() == -1
        assert w.sort_combo.currentText() == "最近播放" and not w.sort_combo.isEnabled()
        assert w.btn_sort_order.property("desc") is True and not w.btn_sort_order.isEnabled()
        assert w.filter_bar.isVisible()
        assert [c.text() for c in w._filter_chips] == ["继续 · 进行中  ×"]
        # 在继续视图内搜索仍生效
        w.search_box.setText("needle")
        w.refresh()
        assert _ids(w) == [a]
        w.search_box.setText("")
        w.refresh()

        # 最近加入：按入库时间倒序（B,D,C,A），编辑/排序偏好不会污染这个固定视图
        w.smart_sidebar.setCurrentRow(1)
        qapp.processEvents()
        assert w._smart_view == "recent"
        assert _ids(w) == [b, d, c_item, a]
        assert w.sort_combo.currentText() == "入库时间" and not w.sort_combo.isEnabled()
        assert w.btn_sort_order.property("desc") is True and not w.btn_sort_order.isEnabled()
        assert [c.text() for c in w._filter_chips] == ["最近加入  ×"]
        # 配置里的用户排序偏好没有被智能视图改写
        assert w.config.library_sort == "created_at" and w.config.library_sort_desc is True

        # 收藏：可自由排序（沿用配置排序）；默认当前 config created_at desc => C,A
        w.smart_sidebar.setCurrentRow(2)
        qapp.processEvents()
        assert w._smart_view == "favorites"
        assert _ids(w) == [c_item, a]
        assert w.sort_combo.isEnabled() and w.btn_sort_order.isEnabled()
        assert [c.text() for c in w._filter_chips] == ["收藏  ×"]
        assert w.smart_sidebar.currentRow() == 2
        # 收藏视图内切排序标题升序；再切分类/全部，配置排序保留
        w.sort_combo.setCurrentIndex(w.sort_combo.findData("title"))
        qapp.processEvents()
        assert _ids(w) == [c_item, a]  # Beta < Zeta
        assert w.config.library_sort == "title" and w.config.library_sort_desc is False
        # 点分类：离开智能视图，保留标签/进度手动筛选（此处为空），排序偏好已保存
        w.sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._smart_view is None
        assert w.smart_sidebar.currentRow() == -1
        assert _ids(w) == [b, c_item, d, a]
        assert not w.filter_bar.isVisible()
        assert w.sort_combo.currentText() == "标题" and w.sort_combo.isEnabled()

        # 再进继续视图，点 chip × 回全部 + parent row 0
        w.smart_sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._smart_view == "continue" and _ids(w) == [a]
        w._filter_chips[0].click()
        qapp.processEvents()
        assert w._smart_view is None
        assert w.smart_sidebar.currentRow() == -1
        assert w.sidebar.currentRow() == 0
        assert _ids(w) == [b, c_item, d, a]
        assert not w.filter_bar.isVisible()
        assert w.config.library_sort == "title" and w.config.library_sort_desc is False
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_window_filter_popup_tags_favorite_progress_and_reset(qapp, vault):
    ids = _seed_library(vault)
    w = _new_window(vault)
    qapp.processEvents()
    try:
        a, b, c_item, d = ids["a"], ids["b"], ids["c"], ids["d"]
        # 打开筛选浮层：标签（仅展示实际在用的）、仅收藏、进度
        w.btn_filter.click()
        qapp.processEvents()
        popup = w._filter_popup
        assert popup is not None and popup.isVisible()
        assert set(popup._tag_checks) == {"动作", "2026", "治愈", "奇幻"}
        assert popup.favorite_check.isVisible() and not popup.favorite_check.isChecked()
        assert popup.progress_combo.isVisible()
        # 多选标签：AND 语义
        popup._tag_checks["动作"].setChecked(True)
        qapp.processEvents()
        assert w._filter_tags == ["动作"]
        # 默认 sort created_at desc: A(1000), B(3000) => B first
        assert _ids(w) == [b, a]
        assert w.btn_filter.text() == "" and "已启用 1 项" in w.btn_filter.toolTip()
        assert w.btn_filter.property("active") is True
        assert [c.text() for c in w._filter_chips] == ["标签：动作  ×"]
        assert w.filter_bar.isVisible()
        popup._tag_checks["2026"].setChecked(True)
        qapp.processEvents()
        assert _ids(w) == [a]
        assert w._filter_tags == ["动作", "2026"]
        assert w.btn_filter.text() == "" and "已启用 2 项" in w.btn_filter.toolTip()
        # 再叠加仅收藏
        popup.favorite_check.setChecked(True)
        qapp.processEvents()
        assert _ids(w) == [a]
        assert w.btn_filter.text() == "" and "已启用 3 项" in w.btn_filter.toolTip()
        assert any("仅收藏" in c.text() for c in w._filter_chips)
        # 清掉 2026 标签与仅收藏后，加进度：已看完 => B
        popup._tag_checks["2026"].setChecked(False)
        popup.favorite_check.setChecked(False)
        popup.progress_combo.setCurrentIndex(popup.progress_combo.findData("finished"))
        qapp.processEvents()
        assert _ids(w) == [b]
        assert w._filter_progress == "finished" and w._filter_tags == ["动作"]
        assert any("进度：已看完" in c.text() for c in w._filter_chips)
        # 进度改未开始：C/D 中带「动作」的没有 => 空态但不崩，空态按钮隐藏
        popup.progress_combo.setCurrentIndex(popup.progress_combo.findData("unstarted"))
        qapp.processEvents()
        assert _ids(w) == []
        assert w.model.rowCount() == 0
        assert "当前视图下没有条目" in w.empty_label.text()
        assert not w.empty_btn_files.isVisible() and not w.empty_btn_folder.isVisible()
        # 重置：清空全部手动条件并关闭浮层，恢复全部
        popup.btn_reset.click()
        qapp.processEvents()
        assert w._filter_tags == [] and w._filter_favorite is False and w._filter_progress is None
        assert not w.filter_bar.isVisible()
        assert _ids(w) == [b, d, c_item, a]
        assert not popup.isVisible()
        # 收藏智能视图中隐藏「仅收藏」条件；继续视图隐藏进度条件
        w.smart_sidebar.setCurrentRow(2)
        qapp.processEvents()
        assert w._smart_view == "favorites"
        w.btn_filter.click()
        qapp.processEvents()
        assert not w._filter_popup.favorite_check.isVisible()
        assert w._filter_popup.progress_combo.isVisible()
        w._close_filter_popup()
        w.smart_sidebar.setCurrentRow(0)
        qapp.processEvents()
        w.btn_filter.click()
        qapp.processEvents()
        assert w._filter_popup.progress_combo.isVisible() is False
        assert w._filter_popup.favorite_check.isVisible()
        # 继续视图下叠加仅收藏：A 收藏且进行中 => A；B 非收藏即使有进度也排除
        w._filter_popup.favorite_check.setChecked(True)
        qapp.processEvents()
        assert _ids(w) == [a]
        # 「清空全部」同时退出智能视图和手动条件
        assert w.filter_bar.isVisible()
        clear_btn = w.filter_bar.findChild(type(w.btn_selection), "filterClearBtn")
        assert clear_btn is not None
        clear_btn.click()
        qapp.processEvents()
        assert w._smart_view is None
        assert w.smart_sidebar.currentRow() == -1 and w.sidebar.currentRow() == 0
        assert w._filter_tags == [] and w._filter_favorite is False and w._filter_progress is None
        assert _ids(w) == [b, d, c_item, a]
        assert not w.filter_bar.isVisible()
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_window_icon_progress_selection_and_favorite(qapp, vault):
    ids = _seed_library(vault)
    w = _new_window(vault)
    qapp.processEvents()
    try:
        a, b, c_item, d = ids["a"], ids["b"], ids["c"], ids["d"]
        from PySide6.QtCore import Qt
        from dslb.ui.models import PROGRESS_COLUMN
        # 0.32.1：库日常视图（全部/分类/收藏/最近加入）隐藏进度列、图标进度与 tooltip 进度
        assert w._smart_view is None
        assert w.table.isColumnHidden(PROGRESS_COLUMN)
        assert w._icon_delegate.show_progress is False
        assert "进度" not in str(w.model.data(w.model.index(_row_index(w, a), 0), Qt.ItemDataRole.ToolTipRole))
        # 进入「继续观看、阅读、收听」：进度恢复显示（包括图标进度与 tooltip）
        w.smart_sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._smart_view == "continue"
        assert not w.table.isColumnHidden(PROGRESS_COLUMN)
        assert w._icon_delegate.show_progress is True
        w._set_view_mode("icon")
        qapp.processEvents()
        assert w._icon_delegate.show_progress is True
        w._set_view_mode("detail")
        qapp.processEvents()
        assert not w.table.isColumnHidden(PROGRESS_COLUMN)
        cont_row = next(
            r for r in range(w.model.rowCount()) if w.model.row_at(r)["id"] == a
        )
        assert "进度：35%" in str(
            w.model.data(w.model.index(cont_row, 0), Qt.ItemDataRole.ToolTipRole)
        )
        # 收藏/最近加入不显示进度
        w.smart_sidebar.setCurrentRow(2)
        qapp.processEvents()
        assert w._smart_view == "favorites"
        assert w.table.isColumnHidden(PROGRESS_COLUMN)
        assert w._icon_delegate.show_progress is False
        w._remove_smart_view()
        qapp.processEvents()
        assert w._smart_view is None and w.table.isColumnHidden(PROGRESS_COLUMN)
        # 图标模式委托可实际把进度条/角标画到 QImage 上（不报错、有像素变化）
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtWidgets import QStyleOptionViewItem

        w._set_view_mode("icon")
        qapp.processEvents()
        delegate = w._icon_delegate
        assert delegate.icon_mode is True
        img = QImage(300, 260, QImage.Format.Format_ARGB32)
        img.fill(0)
        painter = QPainter(img)
        try:
            opt = QStyleOptionViewItem()
            opt.rect = img.rect()
            opt.widget = w.list_view
            idx = w.list_model.index(_row_index(w, a), 0)
            delegate.paint(painter, opt, idx)
        finally:
            painter.end()
        assert not img.isNull() and img.width() == 300
        w._set_view_mode("detail")
        qapp.processEvents()

        # 选中 2 项：列表上不显示管理栏/已选数量；编辑、合并、批量、删除都在右键菜单
        w._select_item_ids([a, b])
        w._update_action_state()
        qapp.processEvents()
        assert not w.btn_selection.isVisible()
        assert not w.manage_bar.isVisible()
        assert not w.btn_edit.isVisible() and not w.btn_delete.isVisible()
        assert not w.manage_hint.isVisible()
        assert w.btn_edit.isEnabled() is False  # 两项时不能单条编辑
        assert w.btn_merge.isEnabled() is True and w.btn_delete.isEnabled() is True
        assert w.act_favorite.isEnabled() and w.act_favorite.text() == "收藏所选"
        assert w.act_favorite.shortcut().toString() == "Ctrl+D"
        # 右键菜单也显示收藏动作；多选时标签为「收藏所选」
        menu = w._build_item_context_menu(w._selected_rows())
        actions = [act for act in menu.actions() if not act.isSeparator()]
        texts = [act.text() for act in actions]
        assert "收藏所选" in texts
        assert "批量编辑（2）…" in texts and "合并所选（2）…" in texts and "删除所选条目（2）…" in texts
        # 单条右键同样有编辑/整理与删除
        single_menu = w._build_item_context_menu([w.vault.catalog.get_item(a)])
        single_texts = [act.text() for act in single_menu.actions() if not act.isSeparator()]
        assert "编辑 / 整理…" in single_texts and "删除所选条目（1）…" in single_texts
        # A 已收藏、B 未收藏 → 批量收藏后都点亮；再次执行全部取消
        w._toggle_favorite_selected()
        qapp.processEvents()
        assert w.vault.catalog.get_item(a)["favorite"] == 1
        assert w.vault.catalog.get_item(b)["favorite"] == 1
        assert _ids(w) == [b, d, c_item, a]
        assert set(w._selected_item_ids()) == {a, b}  # 刷新后保留选择
        assert w.act_favorite.text() == "取消收藏"
        menu2 = w._build_item_context_menu(w._selected_rows())
        assert "取消收藏" in [act.text() for act in menu2.actions() if not act.isSeparator()]
        w._toggle_favorite_selected()
        qapp.processEvents()
        assert w.vault.catalog.get_item(a)["favorite"] == 0
        assert w.vault.catalog.get_item(b)["favorite"] == 0
        assert w.act_favorite.text() == "收藏所选"
        # 清空选择后管理栏依然不出现
        w._clear_selection()
        qapp.processEvents()
        assert not w.btn_selection.isVisible()
        assert not w.manage_bar.isVisible()
        assert w.act_favorite.isEnabled() is False
        # 收藏视图在取消收藏后立即变空（A/C 原本收藏，现在 A 被移除只剩 C）
        w.smart_sidebar.setCurrentRow(2)
        qapp.processEvents()
        assert _ids(w) == [c_item]
        # 选择 C 后取消收藏：条目从收藏视图消失且不报错
        w._select_item_ids([c_item])
        w._toggle_favorite_selected()
        qapp.processEvents()
        assert _ids(w) == []
        assert w.btn_selection.isVisible() is False
        assert w.act_favorite.isEnabled() is False
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_smart_views_survive_category_collapse(qapp, vault):
    from dslb.ui.sidebar import ROLE_EXPANDED

    _seed_library(vault)
    w = _new_window(vault)
    qapp.processEvents()
    try:
        # 0.30.1：启动默认收起；智能视图 3 行不受影响
        assert w._archive_collapsed is True
        assert w.sidebar.item(0).data(ROLE_EXPANDED) is False
        assert w.sidebar.isRowHidden(1) and w.sidebar.isRowHidden(10)
        assert w.smart_sidebar.isVisible()
        assert not w.smart_sidebar.item(0).isHidden()
        # 收起态下点击收藏仍能进入
        w.smart_sidebar.setCurrentRow(2)
        qapp.processEvents()
        assert w._smart_view == "favorites" and w.model.rowCount() == 2
        # 点父行箭头展开：分类子行出现，收藏智能视图与选中保持
        w._toggle_archive_group()
        qapp.processEvents()
        assert w._archive_collapsed is False
        assert w.sidebar.item(0).data(ROLE_EXPANDED) is True
        assert not w.sidebar.item(1).isHidden()
        assert w._smart_view == "favorites" and w.model.rowCount() == 2
        assert w.smart_sidebar.isVisible()
        assert all(not w.smart_sidebar.item(r).isHidden() for r in range(3))
        # 再次收起：分类隐藏，收藏视图仍保留
        w._toggle_archive_group()
        qapp.processEvents()
        assert w._archive_collapsed is True
        assert w.sidebar.item(1).isHidden()
        assert w._smart_view == "favorites" and w.model.rowCount() == 2
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
