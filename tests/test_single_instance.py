"""0.71.1：单实例保护，重复启动只唤起已有实例。"""
from __future__ import annotations

import time
import uuid

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_instance_name_scoped_by_dslb_home(monkeypatch, tmp_path):
    from dslb.core.single_instance import instance_server_name

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "A"))
    first = instance_server_name()
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "B"))
    second = instance_server_name()
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "A"))
    assert instance_server_name() == first
    assert first != second


def test_second_instance_notifies_first(qapp):
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtNetwork import QLocalServer

    from dslb.core.single_instance import SingleInstanceGuard, notify_existing_instance

    name = f"DSLB-Test-{uuid.uuid4().hex}"
    guard = SingleInstanceGuard(name)
    activated: list[bool] = []
    guard.activated.connect(lambda: activated.append(True))
    try:
        assert guard.listen() is True
        assert notify_existing_instance(name) is True
        deadline = time.time() + 2.0
        while not activated and time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        assert activated
    finally:
        guard.close()
        QLocalServer.removeServer(name)


def test_second_guard_does_not_become_primary(qapp):
    from PySide6.QtNetwork import QLocalServer

    from dslb.core.single_instance import SingleInstanceGuard

    name = f"DSLB-Test-{uuid.uuid4().hex}"
    first = SingleInstanceGuard(name)
    second = SingleInstanceGuard(name)
    activated: list[bool] = []
    first.activated.connect(lambda: activated.append(True))
    try:
        assert first.listen() is True
        assert second.listen() is False
        deadline = time.time() + 2.0
        while not activated and time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        assert activated
    finally:
        second.close()
        first.close()
        QLocalServer.removeServer(name)
