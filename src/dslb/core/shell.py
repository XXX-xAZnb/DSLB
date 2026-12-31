"""库内文件的外部打开辅助：Windows 默认关联程序 / 打开方式候选 / 资源管理器定位。

不引入播放器或浏览器依赖：库内文件保留原文件名与扩展名，直接交给 Windows Shell 处理，
与在资源管理器里双击文件等价；只操作库内副本，不改来源原件。
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

# 多文件条目双击「打开主文件」的优先级（越小越优先）：
# 视频/音频 > PDF > EPUB/电子书 > 漫画归档 > 图片 > 文本 > 文档 > 其他 > 字幕
PRIMARY_ASSET_PRIORITY: dict[str, int] = {
    "video": 0,
    "audio": 1,
    "pdf": 2,
    "epub": 3,
    "ebook": 3,
    "comic": 4,
    "image": 5,
    "text": 6,
    "document": 7,
    "other": 8,
    "subtitle": 9,
}

_TEXT_LIKE_EXTS = {
    ".txt", ".md", ".markdown", ".rst", ".org", ".adoc", ".asciidoc", ".log", ".csv",
    ".ini", ".cfg", ".conf", ".json", ".xml", ".yaml", ".yml", ".toml", ".py", ".js",
    ".ts", ".css", ".html", ".htm", ".c", ".cpp", ".h", ".hpp", ".java", ".cs", ".go",
    ".rs", ".sh", ".bat", ".cmd", ".ps1",
}

_COMMON_APP_NAMES = {
    "notepad.exe": "记事本",
    "mspaint.exe": "画图",
    "msedge.exe": "Microsoft Edge",
    "chrome.exe": "Google Chrome",
    "firefox.exe": "Mozilla Firefox",
    "code.exe": "Visual Studio Code",
    "wmplayer.exe": "Windows Media Player",
    "vlc.exe": "VLC media player",
    "potplayer.exe": "PotPlayer",
    "potplayermini.exe": "PotPlayer",
    "potplayermini64.exe": "PotPlayer",
    "winrar.exe": "WinRAR",
    "7zfm.exe": "7-Zip",
    "acrord32.exe": "Adobe Acrobat Reader",
    "cherry studio.exe": "Cherry Studio",
    "powerpnt.exe": "Microsoft PowerPoint",
    "winword.exe": "Microsoft Word",
    "excel.exe": "Microsoft Excel",
    "illustrator.exe": "Adobe Illustrator",
    "photoshop.exe": "Adobe Photoshop",
    "notepad++.exe": "Notepad++",
    "explorer.exe": "文件资源管理器",
}

_EXECUTABLE_SUFFIXES = (".exe", ".com", ".bat", ".cmd", ".msc")


@dataclass(frozen=True)
class OpenWithApp:
    """一个可用来打开库内文件的应用候选。"""

    name: str
    executable: Path
    command: str | None = None  # 注册表原始命令行模板（含 %1），None 表示直接 exe + 文件路径


def is_supported() -> bool:
    """外部打开依赖 Windows Shell（os.startfile / explorer.exe / 注册表）。"""
    return sys.platform == "win32"


def pick_primary_asset(assets: Iterable[dict[str, Any]] | None) -> dict[str, Any] | None:
    """按类型优先级选主文件；同类型优先 role=main，其余保持列表原顺序。"""
    best: dict[str, Any] | None = None
    best_key: tuple[int, int, int] | None = None
    for idx, asset in enumerate(assets or []):
        if not isinstance(asset, dict):
            continue
        kind = str(asset.get("kind") or "other").lower()
        priority = PRIMARY_ASSET_PRIORITY.get(kind, PRIMARY_ASSET_PRIORITY["other"])
        role_rank = 0 if str(asset.get("role") or "").lower() == "main" else 1
        key = (priority, role_rank, idx)
        if best_key is None or key < best_key:
            best_key = key
            best = asset
    return best


def vault_path(vault_root: str | Path, rel: str | None) -> Path:
    """把数据库中的 Vault 相对路径解析为库内绝对路径；越界（.. / 绝对路径 / 符号链接逃逸）抛 ValueError。"""
    text = str(rel or "").replace("\\", "/").strip()
    if not text or text.startswith("/") or (len(text) >= 2 and text[1] == ":"):
        raise ValueError(f"非法的库内路径: {rel!r}")
    root = Path(vault_root).expanduser().resolve()
    path = (root / text).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"库内路径越界: {rel!r}") from exc
    return path


def asset_path(vault_root: str | Path, asset: dict[str, Any]) -> Path:
    """把 assets.rel_path（Vault 相对 POSIX 路径）解析为库内绝对路径；越界路径直接拒绝。"""
    return vault_path(vault_root, str(asset.get("rel_path") or ""))


def unique_rel(rel_name: str, used: set[str]) -> str:
    """同条目/同目录内重名文件追加 ' (2)'、' (3)'…，并记录到 used（casefold 比较）。"""
    rel = PurePosixPath(rel_name)
    candidate = rel.as_posix()
    n = 2
    while candidate.casefold() in used:
        candidate = rel.with_name(f"{rel.stem} ({n}){rel.suffix}").as_posix()
        n += 1
    used.add(candidate.casefold())
    return candidate


def _ensure_file(path: str | Path) -> Path:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    return p


def open_default(path: str | Path) -> None:
    """用 Windows 默认关联程序打开文件（等价于资源管理器双击）。"""
    p = _ensure_file(path)
    if sys.platform != "win32":
        raise OSError("当前平台不支持 Windows Shell 默认程序打开")
    os.startfile(os.fspath(p))  # type: ignore[attr-defined]


# ---------------------------------------------------------------- command / launch


def _split_exe_and_args(command: str) -> tuple[str, str] | None:
    """从注册表 shell\\open\\command 模板拆出 exe 字符串与剩余参数串。"""
    cmd = (command or "").strip()
    if not cmd:
        return None
    if cmd.startswith('"'):
        end = cmd.find('"', 1)
        if end < 0:
            return None
        return cmd[1:end], cmd[end + 1 :].strip()
    lower = cmd.lower()
    # 未加引号时，截到第一个可执行扩展名；否则取首个空白前内容
    best_end = -1
    for suffix in _EXECUTABLE_SUFFIXES:
        pos = lower.find(suffix)
        if pos != -1:
            end = pos + len(suffix)
            if best_end == -1 or end < best_end:
                best_end = end
    if best_end != -1:
        return cmd[:best_end], cmd[best_end:].strip()
    parts = cmd.split(None, 1)
    return parts[0], (parts[1] if len(parts) > 1 else "")


def _build_command_argv(template: str, file_path: str) -> list[str]:
    """把注册表命令模板（如 "C:\\App\\app.exe" "%1"）转换为安全列表参数并填入文件路径。"""
    parsed = _split_exe_and_args(template)
    if parsed is None:
        raise OSError("无效的程序命令行模板")
    exe_raw, rest = parsed
    exe = os.path.expandvars(exe_raw.strip('"'))
    argv: list[str] = [exe]
    if not rest:
        argv.append(file_path)
        return argv
    try:
        raw_tokens = shlex.split(rest, posix=False)
    except ValueError:
        raw_tokens = rest.split()
    replaced = False
    for token in raw_tokens:
        tok = token.strip('"') if len(token) >= 2 and token[0] == token[-1] == '"' else token
        tok = os.path.expandvars(tok)
        if re.search(r"%[1Ll]", tok):
            tok = re.sub(r"%[1Ll]", lambda _m: file_path, tok)
            replaced = True
            argv.append(tok)
        elif re.search(r"%[*2-9]", tok):
            cleaned = re.sub(r"%[*2-9]", "", tok)
            if cleaned.strip():
                argv.append(cleaned)
        elif tok:
            argv.append(tok)
    if not replaced:
        argv.append(file_path)
    return argv


def open_with_application(path: str | Path, app: OpenWithApp | dict[str, Any]) -> None:
    """用指定的候选应用打开文件（不改系统默认关联）。"""
    p = _ensure_file(path)
    if isinstance(app, dict):
        exe = Path(str(app.get("executable") or ""))
        template = app.get("command")
    else:
        exe = Path(app.executable)
        template = app.command
    if not str(exe) or not exe.is_file():
        raise FileNotFoundError(str(exe))
    if template:
        argv = _build_command_argv(str(template), os.fspath(p))
    else:
        argv = [os.fspath(exe), os.fspath(p)]
    subprocess.Popen(argv, close_fds=True)


def open_with_executable(path: str | Path, executable: str | Path) -> None:
    """用用户通过「选择其他程序…」挑的可执行文件打开（exe + 文件路径）。"""
    p = _ensure_file(path)
    exe = Path(executable)
    if not exe.is_file():
        raise FileNotFoundError(str(exe))
    subprocess.Popen([os.fspath(exe), os.fspath(p)], close_fds=True)


# ---------------------------------------------------------------- open-with candidates (Windows registry)


def _reg_query(root, subkey: str, name: str = "") -> str | None:
    try:
        import winreg

        with winreg.OpenKey(root, subkey) as key:
            value, _typ = winreg.QueryValueEx(key, name)
            return value if isinstance(value, str) else None
    except (OSError, ImportError):
        return None


def _reg_values(root, subkey: str) -> list[tuple[str, str]]:
    try:
        import winreg

        out: list[tuple[str, str]] = []
        with winreg.OpenKey(root, subkey) as key:
            idx = 0
            while True:
                try:
                    name, value, _typ = winreg.EnumValue(key, idx)
                except OSError:
                    break
                idx += 1
                if isinstance(value, str):
                    out.append((name, value))
        return out
    except (OSError, ImportError):
        return []


def _reg_subkeys(root, subkey: str) -> list[str]:
    try:
        import winreg

        out: list[str] = []
        with winreg.OpenKey(root, subkey) as key:
            idx = 0
            while True:
                try:
                    out.append(winreg.EnumKey(key, idx))
                except OSError:
                    break
                idx += 1
        return out
    except (OSError, ImportError):
        return []


def _app_name(exe: Path) -> str:
    key = exe.name.lower()
    if key in _COMMON_APP_NAMES:
        return _COMMON_APP_NAMES[key]
    try:
        import winreg

        for root, base in (
            (winreg.HKEY_CLASSES_ROOT, f"Applications\\{exe.name}"),
            (winreg.HKEY_CLASSES_ROOT, f"Applications\\{exe.name}\\shell\\open"),
        ):
            val = _reg_query(root, base, "FriendlyAppName") or _reg_query(root, base, "")
            if val and not val.startswith("@") and not os.path.sep in val:
                return val
    except ImportError:
        pass
    return exe.stem


def _resolve_command(command: str) -> tuple[Path, str] | None:
    parsed = _split_exe_and_args(command)
    if parsed is None:
        return None
    exe = Path(os.path.expandvars(parsed[0].strip('"')))
    if exe.is_file():
        return exe, command
    return None


def _resolve_token(token: str, *, progid: bool = False) -> OpenWithApp | None:
    """把一个注册表候选（ProgID / exe 名 / 完整路径 / UWP AppID）解析为 OpenWithApp。"""
    tok = (token or "").strip().strip('"')
    if not tok or "!" in tok or tok.lower().startswith("appx"):
        return None  # UWP AppUserModelID 不能直接 CreateProcess 并传文件路径，跳过
    try:
        import winreg
    except ImportError:
        return None

    # 1) ProgID：HKCR\<ProgID>\shell\open\command
    try_progid = progid or (not tok.lower().endswith(tuple(_EXECUTABLE_SUFFIXES)) and "." in tok)
    if try_progid:
        command = _reg_query(winreg.HKEY_CLASSES_ROOT, f"{tok}\\shell\\open\\command", "")
        if command:
            resolved = _resolve_command(command)
            if resolved is not None:
                exe, full_cmd = resolved
                exe_key = exe.name.lower()
                if exe_key in _COMMON_APP_NAMES:
                    name = _COMMON_APP_NAMES[exe_key]
                else:
                    name_hint = _reg_query(winreg.HKEY_CLASSES_ROOT, tok, "")
                    name = name_hint if name_hint and not name_hint.startswith("@") else _app_name(exe)
                return OpenWithApp(name=name, executable=exe, command=full_cmd)

    # 2) 完整路径 exe
    expanded = Path(os.path.expandvars(tok))
    if expanded.is_file() and expanded.suffix.lower() in _EXECUTABLE_SUFFIXES:
        return OpenWithApp(name=_app_name(expanded), executable=expanded)

    # 3) 裸 exe 名：先查 Applications\<exe>\shell\open\command（可带自定义参数）
    if tok.lower().endswith(tuple(_EXECUTABLE_SUFFIXES)):
        for root, base in (
            (winreg.HKEY_CLASSES_ROOT, f"Applications\\{tok}"),
            (winreg.HKEY_CURRENT_USER, f"Software\\Classes\\Applications\\{tok}"),
        ):
            command = _reg_query(root, f"{base}\\shell\\open\\command", "")
            if command:
                resolved = _resolve_command(command)
                if resolved is not None:
                    exe, full_cmd = resolved
                    return OpenWithApp(name=_app_name(exe), executable=exe, command=full_cmd)
        # App Paths
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            raw = _reg_query(root, f"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\{tok}", "")
            if raw:
                exe = Path(os.path.expandvars(raw.strip('"')))
                if exe.is_file():
                    return OpenWithApp(name=_app_name(exe), executable=exe)
        system_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        for candidate in (system_root / "System32" / tok, system_root / tok):
            if candidate.is_file():
                return OpenWithApp(name=_app_name(candidate), executable=candidate)

    # 4) 没有 .exe 后缀但可能是 ProgID 且没有点（少见），跳过
    return None


def list_open_with_apps(path: str | Path) -> list[OpenWithApp]:
    """枚举「打开方式」子菜单的候选应用：来自注册表中该扩展名的已注册应用。

    先读 HKCU FileExts 的 OpenWithList（按 MRUList 顺序）/ OpenWithProgids / UserChoice，
    再读 HKCR .ext 的 OpenWithList / OpenWithProgids；跳过无法直接带文件参数启动的 UWP AppID；
    对常见文本扩展名补上系统记事本兜底。返回前按 exe 路径去重、最多 12 个。
    """
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []

    ext = Path(path).suffix.lower()
    tokens: list[tuple[str, bool]] = []  # (token, is_progid)
    if ext:
        # 1) HKCU FileExts\<ext>\OpenWithList（按 MRUList 排序）
        key = f"Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\{ext}\\OpenWithList"
        vals = dict(_reg_values(winreg.HKEY_CURRENT_USER, key))
        mru = vals.pop("MRUList", "")
        ordered: list[str] = []
        for ch in mru:
            if ch in vals and vals[ch] not in ordered:
                ordered.append(vals[ch])
        for _n, v in sorted(vals.items()):
            if v not in ordered:
                ordered.append(v)
        tokens.extend((v, False) for v in ordered)
        # 2) HKCU FileExts\<ext>\OpenWithProgids
        for name, _v in _reg_values(winreg.HKEY_CURRENT_USER, f"Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\{ext}\\OpenWithProgids"):
            tokens.append((name, True))
        # 3) UserChoice ProgId（默认打开程序也列在候选中）
        choice = _reg_query(winreg.HKEY_CURRENT_USER, f"Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\{ext}\\UserChoice", "ProgId")
        if choice:
            tokens.append((choice, True))
        # 4) HKCR .ext
        for name, v in _reg_values(winreg.HKEY_CLASSES_ROOT, f"{ext}\\OpenWithList"):
            if name != "MRUList":
                tokens.append((v or name, False))
        for sub in _reg_subkeys(winreg.HKEY_CLASSES_ROOT, f"{ext}\\OpenWithList"):
            tokens.append((sub, False))
        for name, _v in _reg_values(winreg.HKEY_CLASSES_ROOT, f"{ext}\\OpenWithProgids"):
            tokens.append((name, True))
        default_progid = _reg_query(winreg.HKEY_CLASSES_ROOT, ext, "")
        if default_progid:
            tokens.append((default_progid, True))

    apps: list[OpenWithApp] = []
    seen: set[str] = set()

    def _add(app: OpenWithApp | None) -> None:
        if app is None or len(apps) >= 12:
            return
        key = os.path.normcase(os.path.abspath(os.fspath(app.executable)))
        if key in seen:
            return
        seen.add(key)
        apps.append(app)

    for token, is_progid in tokens:
        _add(_resolve_token(token, progid=is_progid))

    if ext in _TEXT_LIKE_EXTS:
        notepad = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "notepad.exe"
        if notepad.is_file():
            _add(OpenWithApp(name=_COMMON_APP_NAMES["notepad.exe"], executable=notepad))
    return apps


def reveal_in_explorer(path: str | Path | None = None, *, fallback_dir: str | Path | None = None) -> None:
    """在资源管理器中显示并选中文件；文件缺失或没有文件时打开 fallback_dir。"""
    p = Path(path) if path is not None else None
    if p is not None and p.exists():
        if p.is_dir():
            os.startfile(os.fspath(p))  # type: ignore[attr-defined]
            return
        norm = os.path.normpath(os.fspath(p))
        # explorer 的资源管理器命令行解析要求 `/select,` 与路径分开传参：
        # 拼接成单个 `/select,C:\...` 且路径含空格时，Python 会把整段包成引号
        # `"/select,C:\a b\f"`，Explorer 拿不到要选中的文件（实测无窗口/不选中）。
        # 分开传会让 Windows 只给路径加引号：`explorer.exe /select, "C:\a b\f"`。
        subprocess.Popen(["explorer.exe", "/select,", norm], close_fds=True)
        return
    if fallback_dir is not None:
        folder = Path(fallback_dir)
        if folder.exists():
            os.startfile(os.fspath(folder))  # type: ignore[attr-defined]
            return
    raise FileNotFoundError(str(path or fallback_dir or ""))
