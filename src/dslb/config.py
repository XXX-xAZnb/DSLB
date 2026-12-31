"""应用配置：%APPDATA%\\DSLB\\config.json；DSLB_HOME / DSLB_VAULT 环境变量覆盖。"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

VIEW_MODES = ("icon", "detail")
THEME_MODES = (
    "light", "dawn", "sand", "sage", "mist", "lilac", "rose", "slate",
    "dark", "graphite", "midnight", "catppuccin", "nord", "gruvbox", "tokyo",
    "everforest", "rosepine",
)
LIBRARY_SORT_KEYS = ("created_at", "updated_at", "title", "creator", "size", "last_played")
ICON_SIZE_MIN = 120
ICON_SIZE_MAX = 320
ICON_SIZE_DEFAULT = 176
TRASH_RETENTION_DAYS_MIN = 0
TRASH_RETENTION_DAYS_MAX = 3650
TRASH_RETENTION_DAYS_DEFAULT = 0  # 0 = 不自动清理（保守默认，需用户在设置里显式开启）
TRASH_MAX_MB_MIN = 0
TRASH_MAX_MB_MAX = 102400
TRASH_MAX_MB_DEFAULT = 0  # 0 = 不限制容量
BACKGROUND_OPACITY_MIN = 0
BACKGROUND_OPACITY_MAX = 100
BACKGROUND_OPACITY_DEFAULT = 35


def clamp_icon_size(value) -> int:
    """图标视图缩略图边长（像素）：120–320，非法值回退默认 176。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = ICON_SIZE_DEFAULT
    return max(ICON_SIZE_MIN, min(ICON_SIZE_MAX, n))


def clamp_trash_retention_days(value) -> int:
    """回收站保留天数：0（不自动清理）–3650；非法值回退默认 0。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = TRASH_RETENTION_DAYS_DEFAULT
    return max(TRASH_RETENTION_DAYS_MIN, min(TRASH_RETENTION_DAYS_MAX, n))


def clamp_trash_max_mb(value) -> int:
    """回收站容量上限（MB）：0（不限）–102400；非法值回退默认 0。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = TRASH_MAX_MB_DEFAULT
    return max(TRASH_MAX_MB_MIN, min(TRASH_MAX_MB_MAX, n))


def clamp_background_opacity(value) -> int:
    """自定义背景图可见度：0（隐藏）–100；非法值回退默认 35。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = BACKGROUND_OPACITY_DEFAULT
    return max(BACKGROUND_OPACITY_MIN, min(BACKGROUND_OPACITY_MAX, n))


@dataclass
class AppConfig:
    vault_root: str = ""
    default_view: str = "detail"      # 启动主视图：icon / detail（旧 list 自动回退 detail）
    show_sidebar: bool = True         # 显示左侧分类栏
    close_to_tray: bool = True        # 关闭主窗口时最小化到托盘
    auto_thumbnails: bool = True      # 浏览时自动生成缩略图/封面
    theme: str = "light"              # 界面主题：light（等高线纸面）/ dark（夜航终端）
    library_sort: str = "created_at"  # 主体库排序：入库时间/最近更新/标题/作者/大小/最近播放
    library_sort_desc: bool = True    # 主体库排序方向：默认降序（新→旧/大→小）
    icon_size: int = ICON_SIZE_DEFAULT  # 图标视图缩略图边长（像素），设置中心可拖动调整
    trash_retention_days: int = TRASH_RETENTION_DAYS_DEFAULT  # 回收站保留天数，0 = 不自动清理
    trash_max_mb: int = TRASH_MAX_MB_DEFAULT  # 回收站容量上限（MB），0 = 不限
    background_image: str = ""  # 自定义背景图路径；空 = 无
    background_opacity: int = BACKGROUND_OPACITY_DEFAULT  # 背景图可见度 0–100（0 隐藏）


def app_home() -> Path:
    override = os.environ.get("DSLB_HOME")
    if override:
        return Path(override).expanduser()
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "DSLB"
    return Path.home() / ".config" / "DSLB"


def config_file() -> Path:
    return app_home() / "config.json"


def _as_bool(value, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def load_config() -> AppConfig:
    path = config_file()
    if not path.exists():
        return AppConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return AppConfig()
    if not isinstance(data, dict):
        return AppConfig()
    vault_root = data.get("vault_root", "")
    view = data.get("default_view", "detail")
    if view not in VIEW_MODES:
        view = "detail"
    theme = data.get("theme", "light")
    if theme not in THEME_MODES:
        theme = "light"
    library_sort = data.get("library_sort", "created_at")
    if library_sort not in LIBRARY_SORT_KEYS:
        library_sort = "created_at"
    return AppConfig(
        vault_root=str(vault_root or ""),
        default_view=view,
        show_sidebar=_as_bool(data.get("show_sidebar"), True),
        close_to_tray=_as_bool(data.get("close_to_tray"), True),
        auto_thumbnails=_as_bool(data.get("auto_thumbnails"), True),
        theme=theme,
        library_sort=library_sort,
        library_sort_desc=_as_bool(data.get("library_sort_desc"), True),
        icon_size=clamp_icon_size(data.get("icon_size", ICON_SIZE_DEFAULT)),
        trash_retention_days=clamp_trash_retention_days(data.get("trash_retention_days", TRASH_RETENTION_DAYS_DEFAULT)),
        trash_max_mb=clamp_trash_max_mb(data.get("trash_max_mb", TRASH_MAX_MB_DEFAULT)),
        background_image=str(data.get("background_image", "") or ""),
        background_opacity=clamp_background_opacity(data.get("background_opacity", BACKGROUND_OPACITY_DEFAULT)),
    )


def save_config(config: AppConfig) -> None:
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(config), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def default_vault_root() -> Path:
    override = os.environ.get("DSLB_VAULT")
    if override:
        return Path(override).expanduser()
    installed = _installed_vault_root()
    if installed:
        return Path(installed).expanduser()
    if Path("X:/").exists():
        return Path("X:/DSLB-Vault")
    return Path.home() / "DSLB-Vault"


def _installed_vault_marker() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    exe = str(getattr(sys, "executable", "") or "").strip()
    if not exe:
        return None
    return Path(exe).resolve().parent / "vault_location.txt"


def _installed_vault_root() -> str:
    """安装器在主程序旁写入的 vault_location.txt（仅冻结安装版读取）。

    只在 config.vault_root 为空时由 default_vault_root 使用；首次启动 resolve_vault_root
    会把结果写进 config.json，之后用户在设置里迁移库以 config 为准。
    """
    marker = _installed_vault_marker()
    if marker is None:
        return ""
    try:
        raw = marker.read_bytes()
    except OSError:
        return ""
    if not raw.strip():
        return ""
    # Inno SaveStringToFile 在中文 Windows 写 GBK（ANSI）；旧版本/手工 marker 可能是 UTF-8+/
    # UTF-16 BOM，按 BOM 优先再 utf-8-sig → gb18030 解码，避免中文主库路径启动时报错。
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = raw.decode(encoding).strip().strip("\ufeff")
        except UnicodeDecodeError:
            continue
        if text:
            return text
    return ""


def resolve_vault_root(config: AppConfig) -> Path:
    if config.vault_root:
        chosen = Path(config.vault_root).expanduser()
        installed = _installed_vault_root()
        marker = _installed_vault_marker()
        if installed and marker is not None:
            try:
                # 重装/升级时安装器刚写了新的 vault_location.txt（mtime 更新），
                # 首次启动采用安装时选择的主库并写回 config；之后 config 更新较新，以 config 为准。
                if marker.stat().st_mtime > config_file().stat().st_mtime:
                    new_root = Path(installed).expanduser()
                    config.vault_root = str(new_root)
                    save_config(config)
                    return new_root
            except OSError:
                pass
        return chosen
    root = default_vault_root()
    config.vault_root = str(root)
    save_config(config)
    return root
