"""外部打开 / «Windows 资源管理器式» 右键菜单测试。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

from dslb.config import AppConfig
from dslb.core import shell as shell_ops
from dslb.core.drafts import ItemDraft
from dslb.core.importer import ImportService


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_item_with_two_files(vault, tmp_path):
    img = tmp_path / "cover.png"
    Image.new("RGB", (80, 60), (42, 120, 200)).save(img)
    txt = tmp_path / "readme.txt"
    txt.write_text("hello external open", encoding="utf-8")
    rep = ImportService(vault.catalog, vault.root).import_drafts(
        [ItemDraft(title="外部打开测试作品", kind="docs", files=[(txt, "readme.txt"), (img, "cover.png")])]
    )
    assert not rep.errors and rep.item_ids
    return rep.item_ids[0]


def _make_single_file_item(vault, tmp_path):
    img = tmp_path / "single.png"
    Image.new("RGB", (80, 60), (42, 120, 200)).save(img)
    rep = ImportService(vault.catalog, vault.root).import_drafts(
        [ItemDraft(title="单文件测试作品", kind="photo", files=[(img, "single.png")])]
    )
    assert not rep.errors and rep.item_ids
    return rep.item_ids[0]


def test_primary_asset_priority_and_path():
    a = [
        {"kind": "subtitle", "role": "subtitle", "rel_path": "x.srt"},
        {"kind": "text", "role": "extra", "rel_path": "readme.txt"},
        {"kind": "image", "role": "extra", "rel_path": "cover.png"},
    ]
    assert shell_ops.pick_primary_asset(a)["rel_path"] == "cover.png"
    assert shell_ops.pick_primary_asset([{"kind": "comic"}, {"kind": "image"}])["kind"] == "comic"
    assert shell_ops.pick_primary_asset([{"kind": "epub"}, {"kind": "comic"}])["kind"] == "epub"
    assert shell_ops.pick_primary_asset([{"kind": "audio"}, {"kind": "pdf"}])["kind"] == "audio"
    assert shell_ops.pick_primary_asset([{"kind": "video"}, {"kind": "audio"}])["kind"] == "video"
    # 同类型优先 role=main，其次按列表原顺序
    same = [
        {"kind": "image", "role": "extra", "rel_path": "first.png"},
        {"kind": "image", "role": "main", "rel_path": "main.png"},
        {"kind": "image", "role": "extra", "rel_path": "last.png"},
    ]
    assert shell_ops.pick_primary_asset(same)["rel_path"] == "main.png"
    assert shell_ops.pick_primary_asset([]) is None
    assert shell_ops.asset_path(r"X:\Vault", {"rel_path": "library/docs/doc_1/cover.png"}) == Path(
        r"X:\Vault\library\docs\doc_1\cover.png"
    )


def test_command_template_parsing_and_shell_wrappers(monkeypatch, tmp_path):
    # 注册表命令模板 → 安全参数列表
    assert shell_ops._build_command_argv('"D:\\tool\\Code.exe" "%1"', r"C:\a b.txt") == [
        r"D:\tool\Code.exe", r"C:\a b.txt"
    ]
    assert shell_ops._build_command_argv(r"C:\foo\bar.exe %1", r"C:\a b.txt") == [
        r"C:\foo\bar.exe", r"C:\a b.txt"
    ]
    # 没有占位符时自动追加文件路径
    assert shell_ops._build_command_argv(r'"C:\foo\bar.exe" --flag', r"C:\a b.txt") == [
        r"C:\foo\bar.exe", "--flag", r"C:\a b.txt"
    ]

    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    calls = []
    popen_calls = []
    monkeypatch.setattr(shell_ops.os, "startfile", lambda p, *a, **k: calls.append(("start", str(p))), raising=False)
    monkeypatch.setattr(shell_ops.subprocess, "Popen", lambda args, **kw: popen_calls.append(args))
    shell_ops.open_default(f)
    assert calls == [("start", os.fspath(f))]

    exe = Path(sys.executable)
    # 指定应用：带命令行模板时按模板填 %1；无模板时 exe + 文件
    shell_ops.open_with_application(f, shell_ops.OpenWithApp("Python 模板", exe, f'"{exe}" "%1"'))
    assert popen_calls[-1] == [os.fspath(exe), os.fspath(f)]
    shell_ops.open_with_application(f, {"name": "Python", "executable": str(exe), "command": None})
    assert popen_calls[-1] == [os.fspath(exe), os.fspath(f)]
    shell_ops.open_with_executable(f, exe)
    assert popen_calls[-1] == [os.fspath(exe), os.fspath(f)]

    popen_calls.clear()
    shell_ops.reveal_in_explorer(f)
    assert popen_calls and popen_calls[0] == ["explorer.exe", "/select,", os.path.normpath(str(f))]

    # 含空格/中文路径：/select, 必须与路径分开为两个参数，否则 Explorer 不选中文件
    spaced_dir = tmp_path / "空格 目录"
    spaced_dir.mkdir()
    spaced = spaced_dir / "待选 文件.txt"
    spaced.write_text("x", encoding="utf-8")
    popen_calls.clear()
    shell_ops.reveal_in_explorer(spaced)
    assert popen_calls and popen_calls[0][0] == "explorer.exe"
    assert popen_calls[0][1] == "/select,"
    assert popen_calls[0][2] == os.path.normpath(str(spaced))
    assert " " in popen_calls[0][2]

    # 文件缺失时回退到条目文件夹
    start_calls = []
    monkeypatch.setattr(shell_ops.os, "startfile", lambda p, *a, **k: start_calls.append(str(p)), raising=False)
    folder = tmp_path / "item_folder"
    folder.mkdir()
    shell_ops.reveal_in_explorer(tmp_path / "missing.bin", fallback_dir=folder)
    assert start_calls == [os.fspath(folder)]

    with pytest.raises(FileNotFoundError):
        shell_ops.open_default(tmp_path / "not-exist.bin")


def test_list_open_with_apps_registry_fallback():
    if sys.platform != "win32":
        pytest.skip("Windows only")
    probe = Path(os.environ.get("TEMP", ".")) / "dslb_openwith_probe.txt"
    apps = shell_ops.list_open_with_apps(probe)
    # 常见文本扩展名一定有系统记事本兜底；UWP AppID 被跳过；路径必须存在且去重
    names = [a.name for a in apps]
    assert "记事本" in names
    assert all(a.executable.is_file() for a in apps)
    assert all("!" not in a.executable.name for a in apps)
    lowered = [os.path.normcase(os.path.abspath(os.fspath(a.executable))) for a in apps]
    assert len(lowered) == len(set(lowered))


def test_main_window_double_click_enter_and_context_menu(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui.main_window import MainWindow

    item_id = _make_single_file_item(vault, tmp_path)
    expected = vault.root / "library" / "photo" / item_id / "single.png"
    assert expected.exists()
    opened, opened_apps, opened_exes, revealed = [], [], [], []
    fake_apps = [
        shell_ops.OpenWithApp("测试应用", Path(sys.executable)),
        shell_ops.OpenWithApp("记事本", Path(r"C:\Windows\System32\notepad.exe")),
    ]
    monkeypatch.setattr(shell_ops, "open_default", lambda p: opened.append(Path(p)))
    monkeypatch.setattr(shell_ops, "open_with_application", lambda p, a: opened_apps.append((Path(p), a.name)))
    monkeypatch.setattr(shell_ops, "open_with_executable", lambda p, e: opened_exes.append((Path(p), Path(e))))
    monkeypatch.setattr(shell_ops, "reveal_in_explorer", lambda p=None, *, fallback_dir=None: revealed.append((p, fallback_dir)))
    monkeypatch.setattr(shell_ops, "list_open_with_apps", lambda p: fake_apps)
    monkeypatch.setattr("dslb.ui.main_window.choose_other_application", lambda parent: Path(r"C:\Tools\custom.exe"))

    w = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    w.show()
    qapp.processEvents()
    try:
        assert w.model.rowCount() == 1
        w.table.setCurrentIndex(w.model.index(0, 0))
        # 单文件条目双击 → 直接用系统默认程序打开
        w._on_item_activated(w.model.index(0, 0))
        assert opened == [expected]
        # Enter → 同打开
        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(w.table, ev)
        assert opened == [expected, expected]

        # 单条右键：Windows 资源管理器式上半段 + 本库管理下半段
        menu = w._build_item_context_menu(w._selected_rows())
        actions = [a for a in menu.actions() if not a.isSeparator()]
        assert [a.text() for a in actions] == [
            "打开", "打开方式", "在资源管理器中显示", "复制文件地址",
            "设置封面…", "恢复自动封面", "导出到移动设备…",
            "收藏", "编辑 / 整理…", "刮削元数据与封面…", "合并所选（1）…", "删除所选条目（1）…",
        ]
        assert menu.defaultAction() is actions[0]
        assert actions[0].font().bold()
        by_text = {a.text(): a for a in actions}
        # 打开方式子菜单：候选应用来自注册表枚举 + 选择其他程序…
        with_menu = by_text["打开方式"].menu()
        assert with_menu is not None
        with_actions = [a for a in with_menu.actions() if not a.isSeparator()]
        assert [a.text() for a in with_actions] == ["测试应用", "记事本", "选择其他程序…"]
        with_actions[0].trigger()
        assert opened_apps == [(expected, "测试应用")]
        with_actions[-1].trigger()
        assert opened_exes == [(expected, Path(r"C:\Tools\custom.exe"))]
        by_text["在资源管理器中显示"].trigger()
        assert revealed and revealed[-1][0] == expected
        by_text["复制文件地址"].trigger()
        assert QApplication.clipboard().text() == str(expected)

        # 多选右键不出现打开方式，管理项保留
        multi = w._build_item_context_menu([
            {"id": item_id, "kind": "docs", "title": "外部打开测试作品"},
            {"id": "doc_other", "kind": "docs", "title": "第二个作品"},
        ])
        multi_actions = [a for a in multi.actions() if not a.isSeparator()]
        multi_texts = [a.text() for a in multi_actions]
        assert "打开" not in multi_texts and "合并所选（2）…" in multi_texts
        assert multi_actions[0].text() == "导出到移动设备…"
        assert "收藏所选" in multi_texts
        edit_action = next(a for a in multi_actions if a.text() == "编辑 / 整理…")
        assert not edit_action.isEnabled()
        # 空白处右键菜单
        bg_texts = [a.text() for a in w._build_background_context_menu().actions() if not a.isSeparator()]
        assert bg_texts == [
            "导入文件…", "导入文件夹…", "通过移动设备导入…",
            "刷新", "在资源管理器中打开库目录",
        ]

        # 打开单个文件失败时给出提示而不是崩溃（主文件缺失场景）
        msgs = []
        from PySide6.QtWidgets import QMessageBox
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: msgs.append(a))
        expected.unlink()
        w._open_item_default(item_id)
        assert msgs and "文件不存在" in str(msgs[-1])
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_item_dialog_asset_double_click_and_context_menu(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui.item_dialog import ItemDialog

    item_id = _make_item_with_two_files(vault, tmp_path)
    opened, opened_apps, opened_exes, revealed = [], [], [], []
    fake_apps = [shell_ops.OpenWithApp("测试应用", Path(sys.executable))]
    monkeypatch.setattr(shell_ops, "open_default", lambda p: opened.append(Path(p)))
    monkeypatch.setattr(shell_ops, "open_with_application", lambda p, a: opened_apps.append((Path(p), a.name)))
    monkeypatch.setattr(shell_ops, "open_with_executable", lambda p, e: opened_exes.append((Path(p), Path(e))))
    monkeypatch.setattr(shell_ops, "reveal_in_explorer", lambda p=None, *, fallback_dir=None: revealed.append(Path(p)))
    monkeypatch.setattr(shell_ops, "list_open_with_apps", lambda p: fake_apps)
    monkeypatch.setattr("dslb.ui.item_dialog.choose_other_application", lambda parent: Path(r"C:\Tools\custom.exe"))
    dlg = ItemDialog(vault.catalog, vault.root, item_id)
    try:
        assert dlg.asset_list.count() == 2
        row = next(i for i in range(dlg.asset_list.count()) if "cover.png" in dlg.asset_list.item(i).text())
        item = dlg.asset_list.item(row)
        asset_id = int(item.data(Qt.ItemDataRole.UserRole))
        expected = vault.root / "library" / "docs" / item_id / "cover.png"
        dlg._on_asset_activated(item)
        assert opened == [expected]
        # 右键菜单模拟资源管理器 + 移除文件
        menu = dlg._build_asset_context_menu([asset_id])
        actions = [a for a in menu.actions() if not a.isSeparator()]
        assert [a.text() for a in actions] == [
            "打开", "打开方式", "在资源管理器中显示", "复制文件地址", "移除此文件…",
        ]
        assert menu.defaultAction() is actions[0] and actions[0].font().bold()
        with_menu = actions[1].menu()
        with_actions = [a for a in with_menu.actions() if not a.isSeparator()]
        assert [a.text() for a in with_actions] == ["测试应用", "选择其他程序…"]
        with_actions[0].trigger()
        assert opened_apps == [(expected, "测试应用")]
        with_actions[-1].trigger()
        assert opened_exes == [(expected, Path(r"C:\Tools\custom.exe"))]
        actions[2].trigger()
        assert revealed == [expected]
        actions[3].trigger()
        assert QApplication.clipboard().text() == str(expected)
        # 多选文件时最后一个动作变为批量移除
        menu2 = dlg._build_asset_context_menu([int(a["id"]) for a in dlg.assets])
        texts2 = [a.text() for a in menu2.actions() if not a.isSeparator()]
        assert texts2[-1] == "移除所选文件（2）…"
    finally:
        dlg.close()
        qapp.processEvents()


def test_multi_file_item_opens_asset_picker(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui.asset_picker_dialog import AssetPickerDialog
    from dslb.ui.main_window import MainWindow

    item_id = _make_item_with_two_files(vault, tmp_path)
    opened, opened_apps, opened_exes, revealed = [], [], [], []
    fake_apps = [shell_ops.OpenWithApp("测试应用", Path(sys.executable))]
    monkeypatch.setattr(shell_ops, "open_default", lambda p: opened.append(Path(p)))
    monkeypatch.setattr(shell_ops, "open_with_application", lambda p, a: opened_apps.append((Path(p), a.name)))
    monkeypatch.setattr(shell_ops, "open_with_executable", lambda p, e: opened_exes.append((Path(p), Path(e))))
    monkeypatch.setattr(shell_ops, "reveal_in_explorer", lambda p=None, *, fallback_dir=None: revealed.append(Path(p)))
    monkeypatch.setattr(shell_ops, "list_open_with_apps", lambda p: fake_apps)
    monkeypatch.setattr("dslb.ui.asset_picker_dialog.choose_other_application", lambda parent: Path(r"C:\Tools\custom.exe"))

    pickers = []

    class FakePicker:
        def __init__(self, catalog, root, iid, parent=None):
            pickers.append(iid)

        def show(self):
            return None

    monkeypatch.setattr("dslb.ui.main_window.AssetPickerDialog", FakePicker)
    monkeypatch.setattr("dslb.ui.main_window.show_modeless_dialog", lambda d: d.show())
    w = MainWindow(vault, config=AppConfig(vault_root=str(vault.root)))
    w.show()
    qapp.processEvents()
    try:
        assert w.model.rowCount() == 1
        w.table.setCurrentIndex(w.model.index(0, 0))
        # 多文件作品双击/Enter：先开子文件列表，不直接把主文件丢给播放器
        w._on_item_activated(w.model.index(0, 0))
        assert pickers == [item_id] and opened == []
        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(w.table, ev)
        assert pickers == [item_id, item_id] and opened == []
        # 多文件条目右键：不提供糊模的条目级「打开方式」，避免绕过子文件清单
        menu = w._build_item_context_menu(w._selected_rows())
        texts = [a.text() for a in menu.actions() if not a.isSeparator()]
        assert texts == [
            "打开", "在资源管理器中显示", "复制文件地址",
            "设置封面…", "恢复自动封面", "导出到移动设备…",
            "收藏", "编辑 / 整理…", "刮削元数据与封面…", "合并所选（1）…", "删除所选条目（1）…",
        ]
        assert "打开方式" not in texts
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()

    # 子文件列表窗口：双击/右键打开指定文件
    dlg = AssetPickerDialog(vault.catalog, vault.root, item_id)
    dlg.show()
    qapp.processEvents()
    assert dlg.file_list.count() == 2
    row = next(i for i in range(dlg.file_list.count()) if "cover.png" in dlg.file_list.item(i).text())
    item = dlg.file_list.item(row)
    asset_id = int(item.data(Qt.ItemDataRole.UserRole))
    expected = vault.root / "library" / "docs" / item_id / "cover.png"
    dlg._on_item_activated(item)
    assert opened == [expected]
    assert dlg.result() == dlg.DialogCode.Accepted

    dlg2 = AssetPickerDialog(vault.catalog, vault.root, item_id)
    dlg2.show()
    qapp.processEvents()
    try:
        menu = dlg2._build_context_menu(asset_id)
        actions = [a for a in menu.actions() if not a.isSeparator()]
        assert [a.text() for a in actions] == [
            "打开", "打开方式", "在资源管理器中显示", "复制文件地址",
            "导出到移动设备…", "编辑资料…",
        ]
        assert menu.defaultAction() is actions[0] and actions[0].font().bold()
        with_actions = [a for a in actions[1].menu().actions() if not a.isSeparator()]
        assert [a.text() for a in with_actions] == ["测试应用", "选择其他程序…"]
        with_actions[0].trigger()
        assert opened_apps == [(expected, "测试应用")]
        with_actions[-1].trigger()
        assert opened_exes == [(expected, Path(r"C:\Tools\custom.exe"))]
        actions[2].trigger()
        assert revealed == [expected]
        actions[3].trigger()
        assert QApplication.clipboard().text() == str(expected)
    finally:
        dlg2.close()
        qapp.processEvents()


def test_asset_picker_views_and_internal_meta_edit(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QListView
    from dslb.ui.asset_picker_dialog import AssetEditDialog, AssetPickerDialog

    item_id = _make_item_with_two_files(vault, tmp_path)
    dlg = AssetPickerDialog(vault.catalog, vault.root, item_id)
    dlg.show()
    qapp.processEvents()
    try:
        # 单一视图切换按钮循环切换：图标（IconMode 网格）→ 列表（ListMode）→ 详细（表格）→ 图标
        assert not hasattr(dlg, "view_seg") and not hasattr(dlg, "view_buttons")
        assert dlg.btn_view_mode.objectName() == "viewModeButton"
        assert not dlg.btn_view_mode.icon().isNull()
        assert dlg._view_mode == "list" and "列表视图" in dlg.btn_view_mode.toolTip()
        dlg._set_view_mode("icon")
        qapp.processEvents()
        assert dlg._view_mode == "icon"
        assert "图标视图" in dlg.btn_view_mode.toolTip()
        assert dlg.file_list.viewMode() == QListView.ViewMode.IconMode
        assert dlg.view_stack.currentWidget() is dlg.file_list
        dlg._set_view_mode("list")
        qapp.processEvents()
        assert "列表视图" in dlg.btn_view_mode.toolTip()
        assert dlg.file_list.viewMode() == QListView.ViewMode.ListMode
        assert dlg.view_stack.currentWidget() is dlg.file_list
        dlg._set_view_mode("detail")
        qapp.processEvents()
        assert "详细视图" in dlg.btn_view_mode.toolTip()
        assert dlg.view_stack.currentWidget() is dlg.file_table
        assert dlg.file_table.rowCount() == 2 and dlg.file_table.columnCount() == 8
        assert "readme.txt" in dlg.file_table.item(0, 1).text()
        dlg._cycle_view_mode()
        qapp.processEvents()
        assert dlg._view_mode == "icon" and dlg.view_stack.currentWidget() is dlg.file_list
        dlg._set_view_mode("detail")
        qapp.processEvents()

        # 右键编辑内部资料：显示标题 / 作者 / 标签 / 简介 存入 assets.meta_json
        aid = int(dlg.assets[0]["id"])
        asset = vault.catalog.get_asset(aid)
        ed = AssetEditDialog(asset, dlg)
        ed.title_edit.setText("第1话 自定义标题")
        ed.author_edit.setText("作者X")
        ed.tags_edit.setText("主线，战斗; 测试")
        ed.desc_edit.setPlainText("这是内部文件简介")
        ed._on_save()
        assert ed.result() == ed.DialogCode.Accepted
        values = ed.values()
        assert values == {
            "display_title": "第1话 自定义标题",
            "author": "作者X",
            "tags": ["主线", "战斗", "测试"],
            "description": "这是内部文件简介",
        }
        updated = vault.catalog.update_asset_meta(aid, values)
        assert updated is not None
        meta = updated["meta_json"]
        assert "第1话 自定义标题" in meta and "这是内部文件简介" in meta
        # 重新加载视图：详细表、列表文本、提示与右键菜单均反映内部资料
        dlg._load_assets(select_id=aid)
        qapp.processEvents()
        assert dlg.file_table.item(0, 0).text() == "第1话 自定义标题"
        assert dlg.file_table.item(0, 1).text() == "readme.txt"
        assert dlg.file_table.item(0, 2).text() == "作者X"
        assert dlg.file_table.item(0, 6).text() == "主线，战斗，测试"
        assert dlg.file_table.item(0, 7).text() == "这是内部文件简介"
        li = dlg._list_items[aid]
        assert "第1话 自定义标题" in li.text() and "readme.txt" in li.text()
        assert "作者X" in li.toolTip() and "主线" in li.toolTip() and "这是内部文件简介" in li.toolTip()
        menu = dlg._build_context_menu(aid)
        assert "编辑资料…" in [a.text() for a in menu.actions() if not a.isSeparator()]
        # 原文件名不被修改，仅覆盖显示标题；清空标题可回退原文件名
        assert vault.catalog.get_asset(aid)["original_name"] == "readme.txt"
        vault.catalog.update_asset_meta(aid, {"display_title": ""})
        dlg._load_assets(select_id=aid)
        assert dlg.file_table.item(0, 0).text() == "readme.txt"
    finally:
        dlg.done(0)
        qapp.processEvents()
