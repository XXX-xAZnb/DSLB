"""导入读条窗口、后台扫描与后台缩略图测试。"""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from dslb.config import AppConfig
from dslb.core.drafts import ItemDraft
from dslb.core.importer import ImportService
from dslb.core.jobs import run_import_job
from dslb.core.planning import plan_candidates
from dslb.core.vault import Vault
from dslb.ui.main_window import MainWindow
from dslb.ui.progress_dialog import ProgressDialog


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _png(path: Path, color=(40, 120, 200), size=(64, 48)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def test_import_service_reports_monotonic_progress(vault, tmp_path):
    p1 = _png(tmp_path / "p1.png", (30, 100, 190))
    p2 = _png(tmp_path / "p2.png", (30, 150, 90))
    txt = tmp_path / "note.txt"
    txt.write_text("progress test", encoding="utf-8")
    drafts = [
        ItemDraft(title="进度测试作品", kind="docs", files=[(p1, "p1.png"), (p2, "p2.png"), (txt, "note.txt")])
    ]
    events: list[dict] = []
    rep = ImportService(vault.catalog, vault.root, progress=events.append).import_drafts(drafts)
    assert len(rep.copied) == 3 and not rep.errors
    assert events
    percents = [e["percent"] for e in events]
    assert percents == sorted(percents)
    assert percents[0] == 0 and percents[-1] == 100
    assert events[-1]["files_done"] == events[-1]["files_total"] == 3
    assert events[-1]["bytes_done"] > 0 and events[-1]["bytes_total"] > 0
    messages = [e["message"] for e in events]
    assert any("正在校验并去重" in m for m in messages)
    assert any("正在复制" in m for m in messages)
    assert events[-1]["message"] == "导入完成"

    # 重复导入全部跳过时仍会单调走到 100%、文件计数正确
    dup_events: list[dict] = []
    rep2 = ImportService(vault.catalog, vault.root, progress=dup_events.append).import_drafts(drafts)
    assert len(rep2.duplicates) == 3 and not rep2.copied
    assert [e["percent"] for e in dup_events] == sorted(e["percent"] for e in dup_events)
    assert dup_events[-1]["percent"] == 100 and dup_events[-1]["files_done"] == 3


def test_run_import_job_passes_progress(vault, tmp_path):
    p = _png(tmp_path / "job.png")
    draft = ItemDraft(title="任务进度", kind="photo", files=[(p, "job.png")])
    job_id = vault.catalog.enqueue_job("import", {"drafts": [draft.to_dict()]})
    events: list[dict] = []
    data = run_import_job(vault.db_path, vault.root, job_id, {"drafts": [draft.to_dict()]}, progress=events.append)
    assert data["copied"] == 1
    assert events and events[-1]["percent"] == 100 and events[-1]["files_done"] == 1


def test_plan_candidates_reports_scan_progress(tmp_path):
    folder = tmp_path / "scan_dir"
    for i in range(3):
        _png(folder / f"img_{i}.png", (i * 40, 100, 180))
    events: list[dict] = []
    drafts, errors = plan_candidates([folder], progress=events.append)
    assert not errors and len(drafts) == 1 and len(drafts[0].files) == 3
    assert events and events[0]["percent"] == 0 and events[-1]["percent"] == 100
    assert [e["percent"] for e in events] == sorted(e["percent"] for e in events)
    assert events[-1]["done"] == events[-1]["total"] == 3
    assert any("正在识别文件" in e["message"] for e in events)


def test_progress_dialog_blocks_close_until_finished(qapp):
    dlg = ProgressDialog(None, title="正在导入", heading="正在导入到资料库", summary="共 3 个文件")
    dlg.show()
    qapp.processEvents()
    assert dlg.isVisible() and dlg.bar.maximum() == 100 and dlg.bar.minimum() == 0
    # 运行中拒绝 Esc / 关闭
    dlg.close()
    qapp.processEvents()
    assert dlg.isVisible()
    dlg.reject()
    qapp.processEvents()
    assert dlg.isVisible()
    dlg.update_progress(
        {"percent": 42, "message": "正在复制（2/3）：p2.png", "files_done": 1, "files_total": 3}
    )
    assert dlg.bar.value() == 42 and dlg.percent_label.text() == "42%"
    assert "正在复制" in dlg.status_label.text()
    assert "1 / 3" in dlg.detail_label.text()
    dlg.finish()
    qapp.processEvents()
    assert not dlg.isVisible() and dlg.result() == QDialog.DialogCode.Accepted


def test_main_window_import_progress_and_background_thumbnails(qapp, vault, tmp_path):
    p1 = _png(tmp_path / "mw1.png", (40, 120, 200))
    p2 = _png(tmp_path / "mw2.png", (150, 90, 40))
    drafts = [
        ItemDraft(title="相片一", kind="photo", files=[(p1, "mw1.png")]),
        ItemDraft(title="相片二", kind="photo", files=[(p2, "mw2.png")]),
    ]
    payload = {"drafts": [d.to_dict() for d in drafts]}
    w = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    w.show()
    qapp.processEvents()
    try:
        w._start_import(payload, "2 个条目")
        # 导入开始时模态读条窗口已显示且不可关闭；主程序被它占用
        assert w._import_dialog is not None
        assert w._import_dialog.isVisible() and w._import_dialog.isModal()
        assert w._import_dialog.bar.maximum() == 100
        for _ in range(600):
            qapp.processEvents()
            QTest.qWait(10)
            if (
                w._worker is None
                and w._import_dialog is None
                and w._thumb_worker is None
                and not w._thumb_pending_ids
                and not w._icon_schedule_timer.isActive()
                and not w._icon_flush_timer.isActive()
            ):
                break
        assert w._worker is None and w._import_dialog is None
        assert w.model.rowCount() == 2
        assert len(vault.catalog.list_items()) == 2
        # 缩略图在后台线程补齐，完成后模型图标与磁盘缓存都到位
        items = vault.catalog.list_items()
        assert items and all((vault.root / ".vault" / "thumbs" / f"{it['id']}.jpg").exists() for it in items)
        assert w._thumb_worker is None
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_sidebar_switch_reuses_icon_cache_without_ui_thread_decode(qapp, vault, tmp_path, monkeypatch):
    """切换分类/全部时直接复用内存图标缓存，不在 UI 线程重新解码缩略图。"""
    drafts = []
    for i in range(3):
        p = _png(tmp_path / f"sw{i}.png", (i * 50, 110, 180))
        drafts.append(ItemDraft(title=f"切换测试照片{i}", kind="photo", files=[(p, p.name)]))
    txt = tmp_path / "switch.txt"
    txt.write_text("sidebar switch cache test", encoding="utf-8")
    drafts.append(ItemDraft(title="切换测试小说", kind="novel", files=[(txt, txt.name)]))
    from dslb.core.importer import ImportService
    ImportService(vault.catalog, vault.root).import_drafts(drafts)

    w = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    w.show()
    qapp.processEvents()
    try:
        # 初始 refresh 后台补齐/解码全部缩略图，完成后全部进入内存缓存
        for _ in range(800):
            qapp.processEvents()
            QTest.qWait(10)
            if (
                w._thumb_worker is None
                and not w._thumb_pending_ids
                and not w._icon_schedule_timer.isActive()
                and not w._icon_flush_timer.isActive()
            ):
                break
        # 3 张照片有真实缩略图；0.31 起无封面的纯文本也在后台生成占位封面并进入缓存
        assert len(w._icon_cache) == 4
        # 模拟“禁止 UI 线程读图”：任何 icon_from_file 调用都会立刻失败
        import dslb.ui.main_window as mw_mod

        monkeypatch.setattr(
            mw_mod,
            "icon_from_file",
            lambda p: (_ for _ in ()).throw(AssertionError("不应在 UI 线程解码缩略图")),
        )
        rows_by_kind = {}
        for r in range(w.sidebar.count()):
            it = w.sidebar.item(r)
            rows_by_kind[it.data(Qt.ItemDataRole.UserRole)] = r

        # 切到照片分类
        w.sidebar.setCurrentRow(rows_by_kind["photo"])
        qapp.processEvents()
        assert w._current_kind() == "photo" and w.model.rowCount() == 3
        assert w._thumb_worker is None and not w._thumb_pending_ids
        for r in range(w.model.rowCount()):
            icon = w.model.data(w.model.index(r, 0), Qt.ItemDataRole.DecorationRole)
            assert icon is not None and not icon.isNull()
        # 切回全部（父项 kind=None），同样命中缓存、不排队、不卡 UI
        w.sidebar.setCurrentRow(rows_by_kind.get(None, 0))
        qapp.processEvents()
        assert w._current_kind() is None and w.model.rowCount() == 4
        assert w._thumb_worker is None and not w._thumb_pending_ids
        assert len(w._icon_cache) == 4
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_viewport_only_loads_visible_and_prefetch_pages(qapp, vault, tmp_path):
    """大库只加载当前视口 + 上下各 3 屏图标，滚动到远处再按需补加载。"""
    import io
    import time

    total = 180
    buf = io.BytesIO()
    Image.new("RGB", (80, 60), (40, 120, 200)).save(buf, format="JPEG")
    thumb_bytes = buf.getvalue()
    thumbs = vault.root / ".vault" / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    for i in range(total):
        iid = f"pho_lazy_{i:04d}"
        vault.catalog.create_item("photo", f"懒加载照片 {i:03d}", item_id=iid)
        (thumbs / f"{iid}.jpg").write_bytes(thumb_bytes)
        vault.catalog.set_cover_rel(iid, f".vault/thumbs/{iid}.jpg")
    ids = [r["id"] for r in vault.catalog.list_items(limit=total + 10)]
    assert len(ids) == total
    first_id, last_id = ids[0], ids[-1]

    def pump(cond, timeout=6.0):
        end = time.time() + timeout
        while time.time() < end:
            qapp.processEvents()
            time.sleep(0.008)
            if cond():
                return True
        return False

    w = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    w.resize(1100, 700)
    w.show()
    qapp.processEvents()
    try:
        idle = lambda: (
            w._thumb_worker is None
            and not w._thumb_pending_ids
            and not w._icon_schedule_timer.isActive()
            and not w._icon_flush_timer.isActive()
        )
        assert pump(lambda: len(w._icon_cache) > 0 and idle())
        initial = set(w._icon_cache)
        assert first_id in initial
        assert last_id not in initial, "初始不应加载整库图标"
        assert len(initial) < total, "初始只应加载视口 + 上下预取窗口"

        # 滚到底部：应只额外加载底部窗口，中间/全库不加载
        w.table.scrollToBottom()
        qapp.processEvents()
        assert pump(lambda: last_id in w._icon_cache and idle())
        after = set(w._icon_cache)
        assert last_id in after and first_id in after
        assert len(after) < total, "滚动后也只应加载浏览窗口，不应整库预热"
        assert len(after) > len(initial)

        # 切到图标视图：滚轮必须能滚动，且滚到新区域后图标按窗口继续加载（回归：滚动不加载图标）
        from PySide6.QtCore import QEvent, QPoint, QPointF
        from PySide6.QtGui import QWheelEvent

        w._set_view_mode("icon")
        qapp.processEvents()
        assert pump(lambda: idle())
        sb = w.list_view.verticalScrollBar()
        assert sb.maximum() > 0
        before_val = sb.value()
        vp = w.list_view.viewport()
        pos = QPoint(max(20, vp.width() // 3), max(20, vp.height() // 3))
        glob = vp.mapToGlobal(pos)
        ev = QWheelEvent(
            QPointF(pos), QPointF(glob), QPoint(0, 0), QPoint(0, -120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
        before_icon_scroll = set(w._icon_cache)
        for _ in range(8):
            ev = QWheelEvent(
                QPointF(pos), QPointF(glob), QPoint(0, 0), QPoint(0, -120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase, False,
            )
            QApplication.sendEvent(vp, ev)
            qapp.processEvents()
            time.sleep(0.03)
        assert sb.value() > before_val, "图标视图滚轮应能滚动"
        assert pump(lambda: idle() and len(w._icon_cache) > len(before_icon_scroll), timeout=8)
        # 滚动后视口内的条目应有图标（不能仍只加载顶部窗口）
        top, bottom = w._visible_row_span()
        ids_now = [r["id"] for r in vault.catalog.list_items(limit=total + 10)]
        assert top > 0
        assert all(ids_now[r] in w._icon_cache for r in range(top, bottom + 1))
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_main_window_scan_runs_in_background_with_progress(qapp, vault, tmp_path, monkeypatch):
    p1 = _png(tmp_path / "scan1.png", (40, 120, 200))
    p2 = _png(tmp_path / "scan2.png", (150, 90, 40))
    captured = []

    class FakeImportDialog:
        def __init__(self, candidates, categories, known_tags, parent=None):
            self.candidates = candidates
            captured.append(self)

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr("dslb.ui.main_window.ImportDialog", FakeImportDialog)
    w = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    w.show()
    qapp.processEvents()
    try:
        w._open_import_dialog([p1, p2])
        assert w._scan_dialog is not None and w._scan_dialog.isModal()
        for _ in range(400):
            qapp.processEvents()
            QTest.qWait(10)
            if w._scan_worker is None and w._scan_dialog is None:
                break
        assert w._scan_worker is None and w._scan_dialog is None
        assert len(captured) == 1 and len(captured[0].candidates) == 2
        assert w._worker is None
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
