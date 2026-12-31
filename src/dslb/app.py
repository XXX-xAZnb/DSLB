"""应用入口。"""
from __future__ import annotations

import os
import sys

from . import APP_ABBR, APP_NAME, BRAND_NAME
from .config import load_config, resolve_vault_root
from .core.vault import Vault


def main(argv: list[str] | None = None) -> int:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .ui.main_window import MainWindow
    from .ui.theme import apply_theme

    os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")  # 使用 PySide6-Addons 自带 FFmpeg 多媒体插件
    app = QApplication(sys.argv if argv is None else argv)
    app.setApplicationName(APP_ABBR)
    # 显示名与窗口标题一致：Qt 在 Windows 原生标题栏不再追加旧大小写名称后缀
    app.setApplicationDisplayName(BRAND_NAME)
    app.setOrganizationName("DSLB")

    # 单实例：重复启动（桌面快捷方式/任务栏/双击 exe）只唤起已有主窗口，不再打开第二套主应用。
    from .core.single_instance import SingleInstanceGuard

    guard = SingleInstanceGuard()
    if not guard.listen():
        return 0

    config = load_config()
    apply_theme(app, config.theme)

    try:
        vault_root = resolve_vault_root(config)
        vault = Vault.open(vault_root)
    except Exception as exc:
        QMessageBox.critical(None, APP_NAME, f"无法打开内容库：{exc}")
        return 1

    from .core.metadata import backfill_embedded_metadata

    try:
        backfill_embedded_metadata(vault.catalog, vault_root)
    except Exception:
        pass
    window = MainWindow(vault, config=config)
    window.show()

    def _activate_window() -> None:
        try:
            window._show_from_tray()
        except Exception:
            window.show()
        try:
            window.raise_()
            window.activateWindow()
        except Exception:
            pass

    guard.activated.connect(_activate_window)
    try:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(600, window.start_downloader_background)
    except Exception:
        pass
    try:
        return int(app.exec())
    finally:
        guard.close()
        vault.close()


if __name__ == "__main__":
    raise SystemExit(main())
