"""应用目录与路径约定（独立项目自己的数据目录，不碰 DSLB）。

默认：%LOCALAPPDATA%\\DSLB-Downloader
测试/多实例：环境变量 DSLB_DOWNLOADER_HOME 覆盖。
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "DSLB-Downloader"
ENV_HOME = "DSLB_DOWNLOADER_HOME"


def default_home() -> Path:
    env = os.environ.get(ENV_HOME)
    if env and env.strip():
        return Path(env).expanduser()
    return _system_legacy_home()


def _system_legacy_home() -> Path:
    """0.55 之前独立 Downloader 的默认目录（仅在迁移旧数据时使用）。"""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / APP_NAME
        return Path.home() / "AppData" / "Local" / APP_NAME
    return Path.home() / ".local" / "share" / "dslb-downloader"


def vault_home(vault_root: str | Path) -> Path:
    """DSLB 内嵌下载订阅的数据目录：跟随资源库放在 <Vault>/.vault/downloader。"""
    return Path(vault_root).expanduser().resolve() / ".vault" / "downloader"


def migrate_legacy_home(vault_root: str | Path) -> dict[str, object]:
    """把旧版 %LOCALAPPDATA%\\DSLB-Downloader 迁到库内；目标非空/旧目录不存在时不做事。

    先完整复制到同盘临时目录，成功后再原子改名；复制失败不删旧目录。迁移成功后删除旧目录，
    确保缓存/日志/交接/暂存/数据不再继续占用 C 盘。
    """
    target = vault_home(vault_root)
    legacy = _system_legacy_home()
    if not legacy.is_dir() or not (legacy / "downloader.db").exists():
        return {"migrated": False, "reason": "no_legacy"}
    if target.exists() and any(target.iterdir()):
        return {"migrated": False, "reason": "target_not_empty", "home": str(target)}
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".downloader-migrating-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    try:
        shutil.copytree(legacy, tmp)
        if target.exists():
            shutil.rmtree(target)
        os.replace(tmp, target)
    except Exception:
        try:
            if tmp.exists():
                shutil.rmtree(tmp)
        except OSError:
            pass
        raise
    removed = False
    try:
        shutil.rmtree(legacy)
        removed = True
    except OSError:
        removed = False
    return {"migrated": True, "home": str(target), "legacy_removed": removed}


@dataclass(frozen=True)
class AppPaths:
    home: Path
    db_path: Path
    staging_dir: Path
    logs_dir: Path
    handoff_outbox: Path
    config_path: Path
    secrets_path: Path

    @classmethod
    def from_home(cls, home: str | Path) -> "AppPaths":
        root = Path(home).expanduser()
        return cls(
            home=root,
            db_path=root / "downloader.db",
            staging_dir=root / "staging",
            logs_dir=root / "logs",
            handoff_outbox=root / "handoff" / "outbox",
            config_path=root / "config.json",
            secrets_path=root / "secrets.dpapi.json",
        )

    @classmethod
    def default(cls) -> "AppPaths":
        return cls.from_home(default_home())

    @classmethod
    def for_vault(cls, vault_root: str | Path) -> "AppPaths":
        return cls.from_home(vault_home(vault_root))

    def ensure(self) -> "AppPaths":
        """创建运行所需目录（幂等），返回自身便于链式调用。"""
        for directory in (
            self.home,
            self.staging_dir,
            self.logs_dir,
            self.handoff_outbox,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        return self
