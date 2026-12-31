"""系统保护的凭据存储：Windows DPAPI（CryptProtectData / CryptUnprotectData）。

- 密文写在各实例自己的 secrets.dpapi.json，绑定当前 Windows 用户与固定额外熵；
- 明文只在内存中使用，不写配置/数据库/日志/handoff 清单；
- 数据库与订阅 extra 只保存凭据引用名（字符串），例如 "qb_web_api"；
- 纯标准库（ctypes 调 crypt32），不引入第三方依赖。
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
from pathlib import Path
from typing import Any

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ENTROPY = b"DSLB-Downloader.secrets.v1"
_UI_FORBIDDEN = 0x1
_FILE_VERSION = 1


class CredentialError(RuntimeError):
    """凭据存储/加解密失败。"""


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    return blob, buffer


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise CredentialError("Windows DPAPI 不可用（仅支持 Windows）")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    blob_ptr = ctypes.POINTER(_DataBlob)

    in_blob, in_buf = _make_blob(data)
    entropy_blob, entropy_buf = _make_blob(_ENTROPY)
    out_blob = _DataBlob()
    if protect:
        prot = crypt32.CryptProtectData
        prot.argtypes = [
            blob_ptr,
            ctypes.c_wchar_p,
            blob_ptr,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            blob_ptr,
        ]
        prot.restype = ctypes.c_int
        ok = prot(
            ctypes.byref(in_blob),
            "DSLB-Downloader",
            ctypes.byref(entropy_blob),
            None,
            None,
            _UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        op_name = "CryptProtectData"
    else:
        unprot = crypt32.CryptUnprotectData
        unprot.argtypes = [
            blob_ptr,
            ctypes.c_void_p,
            blob_ptr,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            blob_ptr,
        ]
        unprot.restype = ctypes.c_int
        ok = unprot(
            ctypes.byref(in_blob),
            None,
            ctypes.byref(entropy_blob),
            None,
            None,
            _UI_FORBIDDEN,
            ctypes.byref(out_blob),
        )
        op_name = "CryptUnprotectData"
    # 保持 in_buf / entropy_buf 存活到调用结束
    _ = (in_buf, entropy_buf)
    if not ok:
        error = ctypes.get_last_error()
        raise CredentialError(f"DPAPI {op_name} 失败（Windows 错误 {error}）")
    try:
        if not out_blob.pbData or out_blob.cbData == 0:
            return b""
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


class CredentialStore:
    """按名字存取加密凭据（set/get/delete/list/clear）。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    # ---- 内部 ----

    @staticmethod
    def _check_name(name: Any) -> str:
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise ValueError(
                "凭据名不合法：须为字母/数字开头、1–64 位，仅含字母数字 . _ -"
            )
        return name

    def _read_raw(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            data: Any = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CredentialError(f"凭据文件无法读取: {exc}") from exc
        if (
            not isinstance(data, dict)
            or data.get("version") != _FILE_VERSION
            or not isinstance(data.get("secrets"), dict)
        ):
            raise CredentialError("凭据文件格式无效")
        secrets: dict[str, str] = {}
        for key, value in data["secrets"].items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise CredentialError("凭据文件条目类型无效")
            secrets[key] = value
        return secrets

    def _write_raw(self, secrets: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = (
            json.dumps(
                {"version": _FILE_VERSION, "secrets": secrets},
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise CredentialError(f"凭据文件写入失败: {exc}") from exc

    # ---- 对外 API ----

    def set(self, name: str, value: str) -> None:
        key = self._check_name(name)
        if not isinstance(value, str) or not value:
            raise CredentialError("凭据值必须是非空字符串")
        blob = _dpapi(value.encode("utf-8"), protect=True)
        encoded = base64.b64encode(blob).decode("ascii")
        secrets = self._read_raw()
        secrets[key] = encoded
        self._write_raw(secrets)

    def get(self, name: str) -> str | None:
        key = self._check_name(name)
        secrets = self._read_raw()
        encoded = secrets.get(key)
        if encoded is None:
            return None
        try:
            blob = base64.b64decode(encoded.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError) as exc:
            raise CredentialError(f"凭据数据损坏: {name}") from exc
        plain = _dpapi(blob, protect=False)
        try:
            return plain.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CredentialError(f"凭据明文解码失败: {name}") from exc

    def has(self, name: str) -> bool:
        return self._check_name(name) in self._read_raw()

    def delete(self, name: str) -> bool:
        key = self._check_name(name)
        secrets = self._read_raw()
        if key not in secrets:
            return False
        del secrets[key]
        self._write_raw(secrets)
        return True

    def names(self) -> list[str]:
        return sorted(self._read_raw())

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise CredentialError(f"清除凭据文件失败: {exc}") from exc


__all__ = ["CredentialStore", "CredentialError"]
