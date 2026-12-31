"""账号凭据本地保护：Windows DPAPI（CurrentUser）加密的小型 JSON 存储。

凭据只落在 DSLB_HOME 的独立文件中，不写入 Vault、不进入日志；文件内容是
CryptProtectData 输出的二进制，不能直接读出 Cookie/token。
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
from pathlib import Path
from typing import Any


class SecretStoreError(RuntimeError):
    """凭据保护/读取失败；错误信息不包含原文。"""


if sys.platform == "win32":
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _CRYPTPROTECT_UI_FORBIDDEN = 0x01


def _blob_from_bytes(data: bytes) -> tuple["_DATA_BLOB", ctypes.Array]:
    buf = (ctypes.c_ubyte * max(1, len(data))).from_buffer_copy(data or b"\x00")
    return _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))), buf


class WindowsDPAPI:
    """CryptProtectData / CryptUnprotectData 的 CurrentUser 封装。"""

    @staticmethod
    def available() -> bool:
        return sys.platform == "win32"

    @classmethod
    def encrypt(cls, data: bytes) -> bytes:
        if not cls.available():
            raise SecretStoreError("账号凭据保护仅支持 Windows DPAPI")
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("data must be bytes")
        in_blob, in_buf = _blob_from_bytes(bytes(data))
        out_blob = _DATA_BLOB()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(in_blob), "DSLB account credentials", None, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob),
        )
        if not ok:
            err = ctypes.get_last_error()
            raise SecretStoreError(f"Windows DPAPI 加密失败 ({err})")
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            if out_blob.pbData:
                _kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))

    @classmethod
    def decrypt(cls, blob: bytes) -> bytes:
        if not cls.available():
            raise SecretStoreError("账号凭据保护仅支持 Windows DPAPI")
        if not blob:
            raise SecretStoreError("账号凭据文件为空")
        in_blob, in_buf = _blob_from_bytes(bytes(blob))
        out_blob = _DATA_BLOB()
        desc = wintypes.LPWSTR()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), ctypes.byref(desc), None, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob),
        )
        if desc:
            _kernel32.LocalFree(ctypes.cast(desc, ctypes.c_void_p))
        if not ok:
            err = ctypes.get_last_error()
            raise SecretStoreError(f"Windows DPAPI 解密失败 ({err})")
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            if out_blob.pbData:
                _kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


class ProtectedJSONStore:
    """DPAPI 加密 JSON 文件；写入使用同目录临时文件 + os.replace。"""

    MAGIC = b"DSLB-DPAPI-1\n"

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        raw = self.path.read_bytes()
        if not raw:
            raise SecretStoreError("账号凭据文件为空")
        if raw.startswith(self.MAGIC):
            raw = raw[len(self.MAGIC):]
        plain = WindowsDPAPI.decrypt(raw)
        try:
            data = json.loads(plain.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SecretStoreError("账号凭据内容损坏") from exc
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        blob = self.MAGIC + WindowsDPAPI.encrypt(payload)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_bytes(blob)
            os.replace(tmp, self.path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise SecretStoreError(f"清除账号凭据失败: {exc}") from exc
