"""「打开方式」子菜单构建：列出注册表中可用的桌面应用，并允许选择其他 exe。"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtWidgets import QFileDialog, QMenu, QWidget

from ..core import shell as shell_ops


def build_open_with_menu(
    menu: QMenu,
    path: Path | None,
    on_pick_app: Callable[[shell_ops.OpenWithApp], None],
    on_choose_other: Callable[[], None],
) -> None:
    """按注册表候选填充「打开方式」子菜单；没有候选时也保留「选择其他程序…」。"""
    apps = shell_ops.list_open_with_apps(path) if path is not None and path.exists() else []
    if not apps:
        info = menu.addAction("没有找到可用的打开程序")
        info.setEnabled(False)
    else:
        for app in apps:
            act = menu.addAction(app.name)
            act.setToolTip(str(app.executable))
            act.triggered.connect(lambda _checked=False, a=app: on_pick_app(a))
    menu.addSeparator()
    act_other = menu.addAction("选择其他程序…")
    act_other.triggered.connect(lambda _checked=False: on_choose_other())


def choose_other_application(parent: QWidget) -> Path | None:
    """系统文件选择框挑一个 exe（用户自选打开方式，不修改系统默认关联）。"""
    selected, _filter = QFileDialog.getOpenFileName(
        parent,
        "选择程序打开文件",
        "",
        "应用程序 (*.exe);;所有文件 (*)",
    )
    if not selected:
        return None
    return Path(selected)
