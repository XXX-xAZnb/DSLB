import os
import sys
from pathlib import Path

import pytest

# GUI 测试用离屏平台；必须在导入 PySide6 之前设置
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from dslb.core.vault import Vault  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_dslb_home(tmp_path, monkeypatch):
    """所有测试默认把 DSLB_HOME 指到临时目录，避免新增的偏好写盘测试碰到真实用户 player.json/config.json。"""
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))


@pytest.fixture
def vault(tmp_path):
    v = Vault.open(tmp_path / "vault")
    yield v
    v.close()


@pytest.fixture
def make_file(tmp_path):
    """在 tmp_path/src 下造文件：make_file('a/b.mkv', b'...') 或字符串内容。"""

    def _make(name: str, content=b"data") -> Path:
        p = tmp_path / "src" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            content = content.encode("utf-8")
        p.write_bytes(content)
        return p

    return _make
