"""DSLB-Downloader 桌面界面（PySide6）。"""
from __future__ import annotations

__all__ = ["create_app", "main"]


def create_app(*args, **kwargs):
    from .app import create_app as _create_app

    return _create_app(*args, **kwargs)


def main(*args, **kwargs):
    from .app import main as _main

    return _main(*args, **kwargs)
