"""0.43.0 回收站保留策略：配置夹取、超龄/容量清理、策略展示与主窗口接入。"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json

import pytest

from dslb.config import (
    AppConfig, TRASH_MAX_MB_DEFAULT, TRASH_RETENTION_DAYS_DEFAULT,
    clamp_trash_max_mb, clamp_trash_retention_days, config_file, load_config, save_config,
)
from dslb.core.organize import LibraryManager

DAY_MS = 24 * 60 * 60 * 1000


def _mk(c, root, title: str, *, size: int = 64, file_name: str | None = None) -> str:
    iid = c.create_item("docs", title, creator="测试作者", description="回收站策略测试", tags=["t"])
    name = file_name or f"{title}.bin"
    rel = f"library/docs/{iid}/{name}"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    content = bytes((i % 251) for i in range(size))
    path.write_bytes(content)
    c.add_asset(
        iid, kind="document", rel_path=rel, original_name=name, format="bin",
        size=len(content), sha256=hashlib.sha256(f"{title}:{name}:{size}".encode()).hexdigest(),
    )
    return iid


def _set_trashed_at(root, trash_id: str, when_ms: int) -> None:
    entry = root / ".vault" / "trash" / trash_id / "entry.json"
    data = json.loads(entry.read_text(encoding="utf-8"))
    data["trashed_at"] = int(when_ms)
    entry.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _trash_map(mgr: LibraryManager) -> dict[str, dict]:
    return {e["item_id"]: e for e in mgr.list_trash()}


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_trash_retention_config_defaults_clamp_and_legacy_config():
    assert TRASH_RETENTION_DAYS_DEFAULT == 0 and TRASH_MAX_MB_DEFAULT == 0
    cfg = AppConfig()
    assert cfg.trash_retention_days == 0 and cfg.trash_max_mb == 0
    assert clamp_trash_retention_days(None) == 0 and clamp_trash_retention_days("bad") == 0
    assert clamp_trash_retention_days(-5) == 0 and clamp_trash_retention_days(99999) == 3650
    assert clamp_trash_retention_days("30") == 30
    assert clamp_trash_max_mb("bad") == 0 and clamp_trash_max_mb(-1) == 0 and clamp_trash_max_mb(10**9) == 102400
    assert clamp_trash_max_mb(2048) == 2048

    # 旧配置没有新字段：无损补默认（自动清理关闭）；保存后新字段可往返
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"vault_root": "V", "default_view": "icon", "icon_size": 200}), encoding="utf-8")
    old = load_config()
    assert old.vault_root == "V" and old.default_view == "icon" and old.icon_size == 200
    assert old.trash_retention_days == 0 and old.trash_max_mb == 0
    save_config(replace(old, trash_retention_days=30, trash_max_mb=2048))
    loaded = load_config()
    assert loaded.trash_retention_days == 30 and loaded.trash_max_mb == 2048
    # 非法/越界值在读取时夹取
    path.write_text(json.dumps({"trash_retention_days": 99999, "trash_max_mb": -7}), encoding="utf-8")
    clamped = load_config()
    assert clamped.trash_retention_days == 3650 and clamped.trash_max_mb == 0


def test_prune_trash_expiry_removes_old_keeps_recent_and_skips_corrupt(vault):
    root = vault.root
    mgr = LibraryManager(vault.catalog, root)
    old_id = _mk(vault.catalog, root, "超龄条目", size=512)
    mid_id = _mk(vault.catalog, root, "未超龄条目", size=256)
    new_id = _mk(vault.catalog, root, "新条目", size=128)
    out = mgr.delete_items([old_id, mid_id, new_id])
    assert len(out["trashed"]) == 3
    entries = _trash_map(mgr)
    now = 1_800_000_000_000
    _set_trashed_at(root, entries[old_id]["trash_id"], now - 40 * DAY_MS)
    _set_trashed_at(root, entries[mid_id]["trash_id"], now - 10 * DAY_MS)
    _set_trashed_at(root, entries[new_id]["trash_id"], now - 2 * DAY_MS)

    trash_root = root / ".vault" / "trash"
    # 损坏条目：不参与自动清理、不被删除
    bad_dir = trash_root / "broken-entry"
    bad_dir.mkdir(parents=True, exist_ok=True)
    (bad_dir / "entry.json").write_text("{broken", encoding="utf-8")
    # 缺 trashed_at 的有效条目：保守保留
    no_ts_dir = trash_root / "no-timestamp"
    no_ts_dir.mkdir(parents=True, exist_ok=True)
    data = json.loads((trash_root / entries[new_id]["trash_id"] / "entry.json").read_text(encoding="utf-8"))
    data["trash_id"] = "no-timestamp"
    data["item_id"] = "no-timestamp-item"
    data["trashed_at"] = 0
    (no_ts_dir / "entry.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # 超龄条目的手动封面副本与缩略图也随策略清理
    cover = root / ".vault" / "covers" / f"{old_id}.png"
    cover.parent.mkdir(parents=True, exist_ok=True)
    cover.write_bytes(b"cover")
    thumb = root / ".vault" / "thumbs" / f"{old_id}.jpg"
    thumb.parent.mkdir(parents=True, exist_ok=True)
    thumb.write_bytes(b"thumb")

    res = mgr.prune_trash(30, 0, now_ms=now)
    assert res["expired"] == [entries[old_id]["trash_id"]]
    assert res["overflow"] == [] and res["count"] == 1
    assert res["freed_bytes"] == entries[old_id]["size"] == 512
    assert not (trash_root / entries[old_id]["trash_id"]).exists()
    assert not cover.exists() and not thumb.exists()
    remaining_ids = {e["item_id"] for e in mgr.list_trash()}
    assert remaining_ids == {mid_id, new_id, "no-timestamp-item"}
    assert bad_dir.is_dir() and no_ts_dir.is_dir()
    # 幂等：再次按同一策略清理不重复计数，也不动未超龄/无时间条目
    again = mgr.prune_trash(30, 0, now_ms=now)
    assert again["count"] == 0 and again["removed"] == []
    assert {e["item_id"] for e in mgr.list_trash()} == {mid_id, new_id, "no-timestamp-item"}
    # 0 天 + 0 容量：策略禁用，任何条目不清理
    disabled = mgr.prune_trash(0, 0, now_ms=now + 1000 * DAY_MS)
    assert disabled["count"] == 0 and disabled["remaining"] == 3


def test_prune_trash_quota_removes_oldest_and_always_keeps_newest(vault):
    root = vault.root
    mgr = LibraryManager(vault.catalog, root)
    ids = [_mk(vault.catalog, root, f"配额条目{i}", size=size) for i, size in enumerate((1000, 2000, 3000))]
    mgr.delete_items(ids)
    entries = _trash_map(mgr)
    now = 1_800_000_000_000
    for iid, age in zip(ids, (3, 2, 1)):
        _set_trashed_at(root, entries[iid]["trash_id"], now - age * DAY_MS)

    res = mgr.prune_trash(0, 3500, now_ms=now)
    assert res["expired"] == []
    assert set(res["overflow"]) == {entries[ids[0]]["trash_id"], entries[ids[1]]["trash_id"]}
    assert res["count"] == 2 and res["freed_bytes"] == 3000
    assert [e["item_id"] for e in mgr.list_trash()] == [ids[2]]
    # 最新一条即使自身超过上限也保留，不会在随后的清理中立刻消失
    tight = mgr.prune_trash(0, 100, now_ms=now)
    assert tight["count"] == 0 and tight["overflow"] == []
    assert [e["item_id"] for e in mgr.list_trash()] == [ids[2]]
    # 超龄 + 容量同时开启：超龄先清，剩余再按配额从旧到新清
    ids2 = [_mk(vault.catalog, root, f"配额条目B{i}", size=4000) for i in range(3)]
    mgr.delete_items(ids2)
    entries = _trash_map(mgr)
    for iid, age in zip(ids2, (50, 4, 0)):
        _set_trashed_at(root, entries[iid]["trash_id"], now - age * DAY_MS)
    combo = mgr.prune_trash(30, 8000, now_ms=now)
    assert combo["expired"] == [entries[ids2[0]]["trash_id"]]
    # 剩余三条共 11000 > 8000：按最旧优先清掉 4 天前的 ids2[1]（4000）→ 7000 不超限
    assert combo["overflow"] == [entries[ids2[1]]["trash_id"]]
    assert {e["item_id"] for e in mgr.list_trash()} == {ids[2], ids2[2]}


def test_prune_trash_skips_symlink_entries(vault, tmp_path):
    root = vault.root
    mgr = LibraryManager(vault.catalog, root)
    trash_root = root / ".vault" / "trash"
    trash_root.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside-data"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("do not delete", encoding="utf-8")
    link = trash_root / "linked-entry"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"当前环境不能创建目录符号链接：{exc}")
    # 即使给了按天策略且时间很早，符号链接也不能被跟随/删除
    mgr.prune_trash(1, 100, now_ms=10**15)
    assert sentinel.exists() and outside.is_dir()
    assert link.is_symlink() or link.exists()


def test_trash_dialog_shows_policy_and_expiry_text(qapp, vault):
    from dslb.ui.trash_dialog import TrashDialog

    root = vault.root
    mgr = LibraryManager(vault.catalog, root)
    iid = _mk(vault.catalog, root, "到期条目")
    mgr.delete_items([iid])
    entry = mgr.list_trash()[0]
    # 删除于 29 天 1 小时前 → 30 天策略下剩余 23 小时，向上取整显示“剩 1 天”
    _set_trashed_at(root, entry["trash_id"], int(__import__("time").time() * 1000) - 29 * DAY_MS - 3600 * 1000)
    dlg = TrashDialog(mgr)
    dlg.set_retention_policy(30, 2048 * 1024 * 1024)
    dlg.show()
    qapp.processEvents()
    try:
        policy = dlg.policy_label.text()
        assert "保留 30 天" in policy and "容量上限 2048 MB" in policy and "设置 → 库与存储" in policy
        row_text = dlg.list.item(0).text()
        assert "到期（剩 1 天）" in row_text
        # 关闭按天与容量上限：行内不再显示到期信息，策略文案明示未启用/不限
        dlg.set_retention_policy(0, 0)
        assert "未启用按天自动清理" in dlg.policy_label.text() and "容量不限" in dlg.policy_label.text()
        assert "到期（剩" not in dlg.list.item(0).text()
        # 容量上限展示：向下取整 MB，0 字节不显示上限
        dlg.set_retention_policy(7, 1536 * 1024 * 1024)
        assert "保留 7 天" in dlg.policy_label.text() and "容量上限 1536 MB" in dlg.policy_label.text()
        # 删除于 29 天前，7 天策略下已到期（宿主打开前会清理；直接改策略时行内提示已到期）
        assert "已到期" in dlg.list.item(0).text()
    finally:
        dlg.close()
        qapp.processEvents()


def test_settings_storage_saves_trash_policy_and_preserves_fields(qapp, vault):
    from dslb.ui.settings_dialog import SettingsDialog

    dlg = SettingsDialog(
        vault,
        AppConfig(vault_root=str(vault.root), default_view="detail", auto_thumbnails=False,
                  icon_size=200, library_sort="title", library_sort_desc=False),
        initial_page="storage",
    )
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.current_page_key() == "storage"
        assert dlg.trash_retention_spin.value() == 0 and dlg.trash_max_spin.value() == 0
        assert dlg.trash_retention_spin.specialValueText() == "不自动清理"
        assert dlg.trash_max_spin.specialValueText() == "不限"
        dlg.trash_retention_spin.setValue(30)
        dlg.trash_max_spin.setValue(2048)
        dlg.icon_size_slider.setValue(240)
        dlg._on_save()
        from PySide6.QtWidgets import QDialog

        assert dlg.result() == QDialog.DialogCode.Accepted
        saved = load_config()
        assert saved.trash_retention_days == 30 and saved.trash_max_mb == 2048
        assert saved.icon_size == 240 and saved.library_sort == "title" and saved.library_sort_desc is False
        assert saved.default_view == "detail" and saved.auto_thumbnails is False
    finally:
        dlg.close()
        qapp.processEvents()


def test_window_applies_trash_policy_on_startup_settings_and_before_open(qapp, vault, monkeypatch):
    from dslb.ui import main_window as mw_mod
    from dslb.ui.main_window import MainWindow

    root = vault.root
    mgr = LibraryManager(vault.catalog, root)
    old_id = _mk(vault.catalog, root, "启动前超龄", size=300)
    keep_id = _mk(vault.catalog, root, "启动前未到期", size=200)
    mgr.delete_items([old_id, keep_id])
    entries = _trash_map(mgr)
    now = int(__import__("time").time() * 1000)
    _set_trashed_at(root, entries[old_id]["trash_id"], now - 40 * DAY_MS)
    _set_trashed_at(root, entries[keep_id]["trash_id"], now - 1 * DAY_MS)

    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(root), default_view="detail", auto_thumbnails=False,
                         trash_retention_days=30, trash_max_mb=0),
    )
    w.show()
    qapp.processEvents()
    try:
        assert {e["item_id"] for e in mgr.list_trash()} == {keep_id}
        assert "清理回收站 1 个条目" in w.statusBar().currentMessage()
        # 修改设置（保留 1 天）+ 应用配置：立即按新策略清理
        old2 = _mk(vault.catalog, root, "设置后超龄", size=150)
        mgr.delete_items([old2])
        e2 = _trash_map(mgr)[old2]
        _set_trashed_at(root, e2["trash_id"], now - 2 * DAY_MS)
        w.config = replace(w.config, trash_retention_days=1)
        w._apply_config_from_settings()
        qapp.processEvents()
        # 1 天策略会把 1 天前的 keep_id（略超 1 天）和 2 天前的 old2 一起清理
        assert mgr.list_trash() == []
        assert "清理回收站 2 个条目" in w.statusBar().currentMessage()
        # 打开回收站前先按策略清理，并把策略传给对话框
        old3 = _mk(vault.catalog, root, "打开前超龄", size=120)
        mgr.delete_items([old3])
        e3 = _trash_map(mgr)[old3]
        _set_trashed_at(root, e3["trash_id"], now - 3 * DAY_MS)
        seen = {}

        class FakeTrash:
            def __init__(self, manager, parent=None):
                seen["count_at_init"] = len(manager.list_trash())

            changed = type("SignalStub", (), {"connect": lambda self, fn: None})()

            def set_retention_policy(self, days, max_bytes):
                seen["policy"] = (days, max_bytes)

            def exec(self):
                return 0

        monkeypatch.setattr(mw_mod, "TrashDialog", FakeTrash)
        w._open_trash_dialog()
        assert mgr.list_trash() == []
        assert seen["count_at_init"] == 0 and seen["policy"] == (1, 0)
        # 策略为 0 时不自动清理任何条目
        w.config = replace(w.config, trash_retention_days=0, trash_max_mb=0)
        again = mgr.delete_items([_mk(vault.catalog, root, "保留测试", size=90)])
        assert again["trashed"]
        before = len(mgr.list_trash())
        res = w._prune_trash_by_policy()
        assert res["count"] == 0 and len(mgr.list_trash()) == before
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
