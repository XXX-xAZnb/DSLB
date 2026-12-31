"""桌面 UI 入口：`dslb-dl-ui` / `python -m dslb_downloader.ui`。"""
from __future__ import annotations

import sys
from typing import Iterable

from PySide6.QtWidgets import QApplication

from .. import __version__
from .main_window import MainWindow
from .runtime import Runtime
from .theme import build_qss


def create_app(argv: Iterable[str] | None = None) -> tuple[QApplication, MainWindow, Runtime]:
    args = list(argv) if argv is not None else sys.argv
    app = QApplication.instance()
    if app is None:
        app = QApplication(args)
    app.setApplicationName("DSLB-Downloader")
    app.setApplicationDisplayName("DSLB-Downloader")
    app.setOrganizationName("DSLB")
    app.setStyle("Fusion")
    runtime = Runtime()
    app.setStyleSheet(build_qss(runtime.theme))
    window = MainWindow(runtime)
    window.setWindowTitle(f"DSLB-Downloader {__version__}")
    return app, window, runtime


def main(argv: Iterable[str] | None = None) -> int:
    app, window, runtime = create_app(argv)
    window.show()
    try:
        return int(app.exec())
    finally:
        try:
            runtime.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
