"""内置播放/阅读的统一路由：按条目/资产选择 MusicPlayerDialog、MediaPlayerDialog 或 ReaderDialog。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QMessageBox

from ..core import readers as readers_core
from ..core import shell as shell_ops
from ..core.catalog import Catalog
from .frameless_dialog import show_modeless_dialog
from .media_player_dialog import MediaPlayerDialog
from .music_player_dialog import MusicPlayerDialog
from .reader_dialog import ReaderDialog


def _category_family(catalog: Catalog, item_kind: str) -> str:
    try:
        cat = catalog.get_category(item_kind) or {}
    except Exception:
        cat = {}
    return str(cat.get("family") or "")


def builtin_mode_for_item(
    catalog: Catalog, item_id: str, assets: list[dict] | None = None
) -> str | None:
    item = catalog.get_item(item_id) or {}
    all_assets = list(assets) if assets is not None else catalog.list_assets(item_id)
    if not all_assets:
        return None
    kind = str(item.get("kind") or "")
    is_comic = kind in ("manga", "comic") or _category_family(catalog, kind) == "comic"
    if is_comic and all(str(a.get("kind") or "") == "image" for a in all_assets):
        return readers_core.MODE_MANGA
    asset = shell_ops.pick_primary_asset(all_assets)
    return readers_core.builtin_kind_for_asset(asset, kind)


def builtin_mode_for_asset(asset: dict | None, item_kind: str | None = None) -> str | None:
    return readers_core.builtin_kind_for_asset(asset, item_kind)


def open_builtin(
    catalog: Catalog,
    vault_root: str | Path,
    item_id: str,
    asset_id: int | None = None,
    *,
    parent=None,
    assets: list[dict] | None = None,
) -> bool:
    """用内置窗口打开条目/指定资产；不支持时返回 False（调用方回退外部打开）。"""
    item = catalog.get_item(item_id) or {}
    all_assets = list(assets) if assets is not None else catalog.list_assets(item_id)
    if not all_assets:
        return False
    item_kind = str(item.get("kind") or "")
    asset: dict | None = None
    if asset_id is not None:
        asset = next((a for a in all_assets if int(a["id"]) == int(asset_id)), None)
    if asset is None:
        asset = shell_ops.pick_primary_asset(all_assets)
    is_comic = item_kind in ("manga", "comic") or _category_family(catalog, item_kind) == "comic"
    if is_comic and all(str(a.get("kind") or "") == "image" for a in all_assets):
        mode = readers_core.MODE_MANGA
    else:
        mode = readers_core.builtin_kind_for_asset(asset, item_kind)
    if mode is None:
        return False
    try:
        if mode == readers_core.MODE_MUSIC:
            # 0.25 主路径：音频/音乐进入主窗口底部常驻音乐栏（可在主窗口内展开完整音乐中心），不再弹独立窗口。
            # 没有 MainWindow 宿主时（独立单元测试/旧调用方）保留 MusicPlayerDialog 作为独立后备。
            try:
                host = parent.window() if parent is not None else None
            except Exception:
                host = None
            play_embedded = getattr(host, "play_music_item", None) if host is not None else None
            if callable(play_embedded):
                if not play_embedded(item_id, asset_id=int(asset["id"]) if asset else None, assets=all_assets):
                    return False
                return True
            dialog = MusicPlayerDialog(
                catalog, vault_root, item_id,
                assets=all_assets,
                start_asset_id=int(asset["id"]) if asset else None,
                parent=parent,
            )
        elif mode == readers_core.MODE_MEDIA:
            dialog = MediaPlayerDialog(
                catalog, vault_root, item_id,
                assets=all_assets,
                start_asset_id=int(asset["id"]) if asset else None,
                parent=parent,
            )
        else:
            dialog = ReaderDialog(
                catalog, vault_root, item_id,
                asset_id=int(asset["id"]) if asset else None,
                assets=all_assets,
                parent=parent,
            )
        # 非阻塞打开：播放器/阅读器不占用模态事件循环，主窗口和合集子窗口仍可操作/关闭
        show_modeless_dialog(dialog)
    except Exception as exc:
        QMessageBox.warning(parent, "无法使用内置播放/阅读", f"打开失败：\n{exc}")
    return True
