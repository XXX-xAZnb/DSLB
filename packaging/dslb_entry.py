"""PyInstaller 启动入口：走与 `python -m dslb` 相同的应用入口。"""
from __future__ import annotations

import sys

from dslb.app import main


def _selfcheck(out_path: str) -> int:
    """打包冒烟辅助：检查冻结环境里关键二进制/资源是否可见，结果写 JSON。"""
    import json
    import os
    from pathlib import Path

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    results: dict = {}
    try:
        from PySide6 import QtWebEngineCore, QtWebEngineWidgets  # noqa: F401
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        from PySide6.QtWebEngineWidgets import QWebEngineView

        view = QWebEngineView()
        results["webengine_view_created"] = view is not None
        view.deleteLater()
        app.processEvents()
        results["qtwebengine_import"] = True
    except Exception as exc:  # noqa: BLE001
        results["qtwebengine_import"] = False
        results["qtwebengine_error"] = f"{type(exc).__name__}: {exc}"
    try:
        from dslb.core import mpv_engine, readers

        dll = mpv_engine.libmpv_path()
        seven = Path(readers.__file__).resolve().parent.parent / "vendor" / "7zip" / "7z.exe"
        results["libmpv_path"] = str(dll)
        results["libmpv_exists"] = dll.is_file()
        results["mpv_available"] = bool(mpv_engine.mpv_available())
        results["mpv_error"] = mpv_engine.mpv_import_error()
        results["7zip_exists"] = seven.is_file()
    except Exception as exc:  # noqa: BLE001
        results["media_error"] = f"{type(exc).__name__}: {exc}"
    try:
        import dslb_downloader  # noqa: F401
        from dslb.ui.downloader_module import DownloaderModule  # noqa: F401
        from dslb.ui.main_window import MainWindow  # noqa: F401

        results["app_imports"] = True
    except Exception as exc:  # noqa: BLE001
        results["app_imports"] = False
        results["app_import_error"] = f"{type(exc).__name__}: {exc}"
    meipass = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    results["qtwebengine_process"] = any(meipass.rglob("QtWebEngineProcess.exe"))
    results["webengine_resources"] = any(meipass.rglob("qtwebengine_resources.pak"))
    results["ok"] = bool(
        results.get("qtwebengine_import")
        and results.get("mpv_available")
        and results.get("7zip_exists")
        and results.get("app_imports")
        and results.get("qtwebengine_process")
        and results.get("webengine_resources")
    )
    Path(out_path).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if results["ok"] else 1


if __name__ == "__main__":
    if "--selfcheck-out" in sys.argv:
        _idx = sys.argv.index("--selfcheck-out")
        _out = sys.argv[_idx + 1] if _idx + 1 < len(sys.argv) else "dslb-selfcheck.json"
        raise SystemExit(_selfcheck(_out))
    raise SystemExit(main())
