"""单实例保护：同一 DSLB_HOME 只允许一个主进程，重复启动时唤起已有主窗口。"""
from __future__ import annotations

import hashlib
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


def instance_home() -> Path:
    home = os.environ.get("DSLB_HOME")
    if home:
        return Path(home).expanduser()
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "DSLB"
    return Path.home() / ".config" / "DSLB"


def instance_server_name() -> str:
    """按 DSLB_HOME/APPDATA 隔离：正式实例互斥，隔离测试/便携多实例可并行。"""
    digest = hashlib.sha1(str(instance_home()).casefold().encode("utf-8", "ignore")).hexdigest()[:16]
    return f"DSLB-Instance-{digest}"


def notify_existing_instance(name: str | None = None, timeout_ms: int = 500) -> bool:
    """向已有实例发送唤起信号；没有实例在监听时返回 False。"""
    name = name or instance_server_name()
    if sys.platform == "win32":
        try:
            import ctypes

            # 允许即将被唤起的旧实例把窗口切到前台（新启动进程此刻仍在用户桌面前台）。
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:
            pass
    sock = QLocalSocket()
    try:
        sock.connectToServer(name)
        if not sock.waitForConnected(timeout_ms):
            return False
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(timeout_ms)
        return True
    finally:
        try:
            sock.disconnectFromServer()
        except Exception:
            pass
        sock.close()


class SingleInstanceGuard(QObject):
    """持有本进程的 QLocalServer；收到其它实例消息时发出 activated。"""

    activated = Signal()

    def __init__(self, name: str | None = None, parent=None):
        super().__init__(parent)
        self.name = name or instance_server_name()
        self._lock: QLockFile | None = None
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self._on_new_connection)

    def listen(self) -> bool:
        home = instance_home()
        try:
            home.mkdir(parents=True, exist_ok=True)
        except OSError:
            return True
        lock = QLockFile(str(home / "instance.lock"))
        # Windows 的 QLocalServer 同名可能允许多个 listener，必须先用文件锁做互斥。
        if not lock.tryLock(100):
            # 另一个实例可能正在启动：给它一点时间把本地服务起起来并通知它。
            for _ in range(3):
                if notify_existing_instance(self.name, 300):
                    return False
                time.sleep(0.08)
            return False
        self._lock = lock
        if not self.server.listen(self.name):
            QLocalServer.removeServer(self.name)
            self.server.listen(self.name)
        return True

    def _on_new_connection(self) -> None:
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            if sock is None:
                continue
            try:
                sock.waitForReadyRead(100)
                sock.readAll()
                sock.write(b"ok")
                sock.flush()
                sock.waitForBytesWritten(100)
            except Exception:
                pass
            finally:
                try:
                    sock.disconnectFromServer()
                except Exception:
                    pass
                sock.deleteLater()
            self.activated.emit()

    def close(self) -> None:
        try:
            self.server.close()
        except Exception:
            pass
        lock = self._lock
        self._lock = None
        if lock is not None:
            try:
                lock.unlock()
            except Exception:
                pass
