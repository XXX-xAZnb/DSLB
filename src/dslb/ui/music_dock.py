"""DSLB 0.25 嵌入式音乐播放器：主窗口底部常驻控制栏 + 上拉覆盖式完整音乐中心。

- MusicPlaybackController：独立于窗口的播控内核（libmpv 纯音频 / QtMultimedia 回退），
  负责队列、播放/暂停、随机/循环、自动下一项、进度续播、音量/静音与 10 段均衡器。
- MusicBar：主窗口底部常驻轻量栏（常用功能 + 音乐库/展开按钮 + 向上拖动展开）。
- MusicOverlay：覆盖主窗口内容区的完整播放器（正在播放/曲目详情/队列、可搜索音乐库、均衡器）。
- 两者跟随主程序明暗主题（tokens(mode)），不单独占用窗口；旧的 MusicPlayerDialog 仅作为
  没有 MainWindow 宿主时的独立后备窗口保留。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from string import Template

from PySide6.QtCore import (
    QEvent, QEasingCurve, QObject, QPoint, QPropertyAnimation, QRectF, QSize, QTimer,
    QThreadPool, QUrl, Qt, Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.catalog import Catalog
from ..config import app_home
from ..core.lyrics import lyric_at, load_track_lyrics
from ..core.mpv_engine import MpvEngine, mpv_available
from ..core.player_prefs import (
    DEFAULT_EQ_GAINS,
    EQ_BAND_COUNT,
    EQ_FREQUENCIES,
    EQ_MAX_DB,
    EQ_MIN_DB,
    EQ_PRESET_KEYS,
    EQ_PRESET_LABELS,
    EQ_PRESETS,
    MUSIC_LIBRARY_SORTS,
    MUSIC_PLAY_MODES,
    PlayerPrefs,
    load_player_prefs,
    update_player_prefs,
)
from .endfield import ContourBackground, THEMES, tokens
from .media_player_dialog import SeekSlider, VolumeSlider, _choose_player_backend
from .music_player_dialog import MusicTrack, _fmt_bytes, _fmt_ms, build_music_tracks
from .player_icons import player_icon
from .online_music_dock import OnlineMusicPage, _CoverJob, _CoverSignals


# =========================================================================== helpers
def _clamp_gain(value: float) -> float:
    return round(max(EQ_MIN_DB, min(EQ_MAX_DB, float(value))), 1)


def _normalize_gains(values) -> tuple[float, ...]:
    try:
        vals = list(values)
    except TypeError:
        return DEFAULT_EQ_GAINS
    if len(vals) != EQ_BAND_COUNT:
        return DEFAULT_EQ_GAINS
    out: list[float] = []
    for v in vals:
        try:
            out.append(_clamp_gain(float(v)))
        except (TypeError, ValueError):
            out.append(0.0)
    return tuple(out)


def _preset_for_gains(gains: tuple[float, ...]) -> str:
    for key, preset in EQ_PRESETS.items():
        if all(abs(float(a) - float(b)) < 0.05 for a, b in zip(gains, preset)):
            return key
    return "custom"


def _fmt_db(value: float) -> str:
    if abs(value) < 0.05:
        return "0.0"
    return f"{value:+.1f}"


def load_library_tracks(catalog: Catalog, vault_root: str | Path) -> list[MusicTrack]:
    """扫描资料库全部音频资产（按专辑/艺术家/条目分组，组内保持 disc/track 顺序）。"""
    root = Path(vault_root)
    items: list[dict] = []
    for item_id in catalog.list_audio_item_ids():
        item = catalog.get_item(item_id)
        if item:
            items.append(item)
    items.sort(key=lambda it: (
        str(it.get("title") or "").casefold(),
        str(it.get("creator") or "").casefold(),
        str(it.get("id") or ""),
    ))
    tracks: list[MusicTrack] = []
    for item in items:
        assets = catalog.list_assets(str(item["id"]))
        item_title = str(item.get("title") or "")
        for a in assets:
            a["item_title"] = item_title
        tracks.extend(build_music_tracks(assets, root, item, read_duration_fallback=False))
    return tracks


# =========================================================================== play modes / playlists
PLAY_MODE_ORDER = "order"
PLAY_MODE_REPEAT_ALL = "repeat_all"
PLAY_MODE_REPEAT_ONE = "repeat_one"
PLAY_MODE_SHUFFLE = "shuffle"
PLAY_MODES = (PLAY_MODE_ORDER, PLAY_MODE_REPEAT_ALL, PLAY_MODE_REPEAT_ONE, PLAY_MODE_SHUFFLE)
PLAY_MODE_LABELS = {
    PLAY_MODE_ORDER: "顺序播放",
    PLAY_MODE_REPEAT_ALL: "列表循环",
    PLAY_MODE_REPEAT_ONE: "单曲循环",
    PLAY_MODE_SHUFFLE: "随机播放",
}
PLAY_MODE_ICONS = {
    PLAY_MODE_ORDER: "order",
    PLAY_MODE_REPEAT_ALL: "repeat",
    PLAY_MODE_REPEAT_ONE: "repeat_one",
    PLAY_MODE_SHUFFLE: "shuffle",
}


FAVORITES_PLAYLIST_ID = "favorites"
FAVORITES_PLAYLIST_NAME = "红心歌单"
ONLINE_PLATFORM_NAMES = {"netease": "网易云音乐"}


def _clean_online_track(entry: dict) -> dict | None:
    """规范化在线歌单曲目条目（只保存在线标识与展示/下载所需元数据）。"""
    if not isinstance(entry, dict):
        return None
    platform = str(entry.get("platform") or "netease").strip() or "netease"
    tid = str(entry.get("id") or "").strip()
    title = str(entry.get("title") or "").strip()
    if not tid or not title:
        return None
    out: dict = {
        "platform": platform, "id": tid, "title": title,
        "artist": str(entry.get("artist") or "").strip(),
        "album": str(entry.get("album") or "").strip(),
        "album_id": str(entry.get("album_id") or ""),
        "duration_ms": int(entry.get("duration_ms") or 0),
        "cover_url": str(entry.get("cover_url") or ""),
        "media_mid": str(entry.get("media_mid") or ""),
    }
    for key in ("track_no", "disc_no"):
        raw = entry.get(key)
        if raw not in (None, ""):
            try:
                out[key] = int(raw)
            except (TypeError, ValueError):
                pass
    for key in ("year", "publish_time"):
        raw = entry.get(key)
        if raw not in (None, ""):
            out[key] = int(raw) if key == "publish_time" and str(raw).isdigit() else str(raw)
    qualities = entry.get("qualities")
    if isinstance(qualities, list):
        out["qualities"] = [dict(q) for q in qualities if isinstance(q, dict)]
    aid = entry.get("asset_id")
    if aid not in (None, ""):
        try:
            out["asset_id"] = int(aid)
        except (TypeError, ValueError):
            pass
    return out


def _remote_playlist_track(entry: dict) -> MusicTrack:
    """把本地歌单里的在线条目构造成可交给播放控制器的远程 MusicTrack。"""
    platform = str(entry.get("platform") or "netease")
    sid = str(entry.get("id") or "")
    title = str(entry.get("title") or f"在线歌曲 {sid}")
    artist = str(entry.get("artist") or "")
    album = str(entry.get("album") or "")
    cover = str(entry.get("cover_url") or "")
    qualities = [dict(q) for q in (entry.get("qualities") or []) if isinstance(q, dict)]
    meta = {
        "source": platform, "source_id": sid, "album": album,
        "duration_ms": int(entry.get("duration_ms") or 0),
        "cover_url": cover, "qualities": qualities,
        "media_mid": str(entry.get("media_mid") or ""),
    }
    asset = {
        "id": None, "item_id": "", "title": title, "creator": artist,
        "album": album, "kind": "audio", "format": "mp3",
        "original_name": f"{artist} - {title}",
        "meta_json": json.dumps(meta, ensure_ascii=False),
    }
    fmt = str(qualities[0].get("ext") if qualities else "mp3") or "mp3"
    size = int(qualities[0].get("size") or 0) if qualities else 0
    online = {
        "platform": platform, "id": sid, "title": title, "artist": artist,
        "album": album, "duration_ms": int(entry.get("duration_ms") or 0),
        "cover_url": cover, "qualities": qualities,
        "media_mid": str(entry.get("media_mid") or ""),
    }
    track = MusicTrack(
        asset=asset, path=Path(""), title=title, artist=artist, album=album,
        track_no=entry.get("track_no"), disc_no=entry.get("disc_no"),
        year=str(entry.get("year") or ""),
        duration_ms=int(entry.get("duration_ms") or 0), fmt=fmt, size=size,
        meta=meta, online=online,
    )
    setattr(track, "playlist_online", {"platform": platform, "id": sid})
    return track


class PlaylistTrackTable(QTableWidget):
    """歌单曲目表：支持拖拽行重排（模仿流媒体歌单拖动排序）。"""

    rows_reordered = Signal(list, int)

    def __init__(self, rows: int, cols: int, parent=None):
        super().__init__(rows, cols, parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(True)
        self.setDragDropOverwriteMode(False)
        self.setToolTip("右键：播放 / 添加歌曲 / 移除歌曲；按住行拖拽可调整顺序")

    def dropEvent(self, event) -> None:  # noqa: N802
        # 不交给默认 internal move 直接挪单元格：仅发出源行与插入位置，由页面
        # 更新 MusicPlaylistStore 后重绘，保证顺序持久化（含在线歌单）。
        if event.source() is not self:
            event.ignore()
            return
        rows = sorted({int(idx.row()) for idx in self.selectionModel().selectedRows()})
        if not rows:
            event.ignore()
            return
        pos = event.position().toPoint()
        row_at = self.rowAt(pos.y())
        if row_at < 0:
            insert_at = 0 if pos.y() < 0 else self.rowCount()
        else:
            rect = self.visualRect(self.model().index(row_at, 0))
            insert_at = row_at + (1 if pos.y() > rect.center().y() else 0)
        self.rows_reordered.emit(rows, int(insert_at))
        event.ignore()


class MusicPlaylistStore:
    """用户自定义歌单存储：<Vault>/.vault/music_playlists.json（原子写入，随库迁移/备份）。

    歌单条目以 audio asset 的全局 id 保存（assets.id）；播放时从当前资料库音频索引解析。
    文件缺失/损坏时降级为空歌单，不阻塞音乐中心启动。
    默认始终存在受保护的「红心歌单」（id=favorites，favorite=True）：音乐播放器的喜爱按钮直接写入它。
    """

    def __init__(self, vault_root: str | Path):
        self.root = Path(vault_root)
        self.path = self.root / ".vault" / "music_playlists.json"
        self._playlists: list[dict] = []
        self.load()
        self._ensure_favorites()

    def _ensure_favorites(self) -> None:
        fav = None
        for p in self._playlists:
            if p["id"] == FAVORITES_PLAYLIST_ID or p.get("favorite"):
                fav = p
                break
        changed = False
        if fav is None:
            existing = next((p for p in self._playlists if p["name"] == FAVORITES_PLAYLIST_NAME), None)
            if existing is not None:
                existing["id"] = FAVORITES_PLAYLIST_ID
                existing["name"] = FAVORITES_PLAYLIST_NAME
                existing["favorite"] = True
                fav = existing
                changed = True
            else:
                now = time.time()
                fav = {
                    "id": FAVORITES_PLAYLIST_ID,
                    "name": FAVORITES_PLAYLIST_NAME,
                    "favorite": True,
                    "asset_ids": [],
                    "created_at": now,
                    "updated_at": now,
                }
                self._playlists.append(fav)
                changed = True
        if fav["id"] != FAVORITES_PLAYLIST_ID:
            fav["id"] = FAVORITES_PLAYLIST_ID
            changed = True
        if not fav.get("favorite"):
            fav["favorite"] = True
            changed = True
        if fav["name"] != FAVORITES_PLAYLIST_NAME:
            fav["name"] = FAVORITES_PLAYLIST_NAME
            changed = True
        if self._playlists and self._playlists[0] is not fav:
            self._playlists.remove(fav)
            self._playlists.insert(0, fav)
            changed = True
        if changed:
            self._save()

    def load(self) -> None:
        self._playlists = []
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        raw = data.get("playlists") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            return
        seen: set[str] = set()
        cleaned: list[dict] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            pid = str(entry.get("id") or "").strip()
            name = str(entry.get("name") or "").strip()
            ids = entry.get("asset_ids")
            if not pid or not name or pid in seen or not isinstance(ids, list):
                continue
            clean_ids: list[int] = []
            for value in ids:
                try:
                    aid = int(value)
                except (TypeError, ValueError):
                    continue
                if aid not in clean_ids:
                    clean_ids.append(aid)
            playlist = {
                "id": pid,
                "name": name,
                "favorite": bool(entry.get("favorite")) or pid == FAVORITES_PLAYLIST_ID,
                "asset_ids": clean_ids,
                "created_at": float(entry.get("created_at") or 0.0),
                "updated_at": float(entry.get("updated_at") or 0.0),
            }
            raw_online = entry.get("online_tracks")
            online: list[dict] = []
            if isinstance(raw_online, list):
                seen_online: set[tuple[str, str]] = set()
                for item in raw_online:
                    cleaned_track = _clean_online_track(item)
                    if cleaned_track is None:
                        continue
                    key = (cleaned_track["platform"], cleaned_track["id"])
                    if key in seen_online:
                        continue
                    seen_online.add(key)
                    online.append(cleaned_track)
            if online or str(entry.get("source_platform") or "").strip():
                playlist["online_tracks"] = online
                for key in ("source_platform", "source_playlist_id", "source_cover_url"):
                    value = str(entry.get(key) or "").strip()
                    if value:
                        playlist[key] = value
            cleaned.append(playlist)
            seen.add(pid)
        self._playlists = cleaned

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        payload = {"version": 1, "playlists": self._playlists}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def list_playlists(self) -> list[dict]:
        return copy.deepcopy(self._playlists)

    def get_playlist(self, playlist_id: str) -> dict | None:
        for p in self._playlists:
            if p["id"] == playlist_id:
                return copy.deepcopy(p)
        return None

    def track_count(self, playlist: dict | None) -> int:
        if not isinstance(playlist, dict):
            return 0
        return len(playlist.get("asset_ids") or []) + len(playlist.get("online_tracks") or [])

    def prune_missing_assets(self, playlist_id: str, valid_asset_ids: set[int]) -> int:
        """移除本地歌单中指向资料库已不存在资产的条目（如删除音乐），避免计数虚高。"""
        p = self._find(playlist_id)
        if p is None:
            return 0
        valid = {int(a) for a in (valid_asset_ids or set())}
        removed = 0
        changed = False
        old_ids = p.get("asset_ids") or []
        kept: list[int] = []
        seen: set[int] = set()
        for value in old_ids:
            try:
                aid = int(value)
            except (TypeError, ValueError):
                removed += 1
                continue
            if aid in seen:
                continue
            if aid not in valid:
                removed += 1
                continue
            kept.append(aid)
            seen.add(aid)
        if kept != old_ids:
            p["asset_ids"] = kept
            changed = True
        if changed:
            p["updated_at"] = time.time()
            self._save()
        return removed

    def find_online_playlist(self, platform: str, source_playlist_id: str) -> dict | None:
        plat = str(platform or "").strip()
        sid = str(source_playlist_id or "").strip()
        if not plat or not sid:
            return None
        for p in self._playlists:
            if str(p.get("source_platform") or "") == plat and str(p.get("source_playlist_id") or "") == sid:
                return copy.deepcopy(p)
        return None

    def import_online_playlist(
        self, *, name: str, platform: str, source_playlist_id: str,
        cover_url: str = "", tracks: list[dict] | None = None,
    ) -> tuple[dict, bool]:
        """把平台歌单加入本地「我的歌单」（在线条目可播放，下载后可标记 asset_id）。

        返回 (playlist, created)；同一平台同一来源歌单重复导入不产生重复项。
        """
        plat = str(platform or "").strip()
        source_id = str(source_playlist_id or "").strip()
        chosen = str(name or "").strip() or "在线歌单"
        existing = self.find_online_playlist(plat, source_id)
        if existing is not None:
            return existing, False
        online: list[dict] = []
        seen: set[tuple[str, str]] = set()
        for raw in tracks or []:
            entry = _clean_online_track(raw)
            if entry is None:
                continue
            entry["platform"] = plat or entry["platform"]
            key = (entry["platform"], entry["id"])
            if key in seen:
                continue
            seen.add(key)
            online.append(entry)
        now = time.time()
        playlist = {
            "id": "pl_" + uuid.uuid4().hex[:12],
            "name": chosen,
            "favorite": False,
            "asset_ids": [],
            "online_tracks": online,
            "source_platform": plat,
            "source_playlist_id": source_id,
            "source_cover_url": str(cover_url or ""),
            "created_at": now,
            "updated_at": now,
        }
        self._playlists.append(playlist)
        self._save()
        return copy.deepcopy(playlist), True

    def mark_online_downloaded(self, platform: str, track_id: str, asset_id: int | None) -> int:
        """下载入库后把各导入歌单中对应在线条目标记为已下载（记下本地 asset_id）。"""
        if asset_id is None:
            return 0
        try:
            aid = int(asset_id)
        except (TypeError, ValueError):
            return 0
        plat = str(platform or "").strip()
        tid = str(track_id or "").strip()
        changed = 0
        now = time.time()
        for p in self._playlists:
            for entry in p.get("online_tracks") or []:
                if str(entry.get("platform") or "") == plat and str(entry.get("id") or "") == tid:
                    if entry.get("asset_id") != aid:
                        entry["asset_id"] = aid
                        changed += 1
                        p["updated_at"] = now
        if changed:
            self._save()
        return changed

    def update_online_playlist(
        self, playlist_id: str, *, tracks: list[dict], cover_url: str = "",
    ) -> dict | None:
        """刷新导入的平台歌单：用最新平台曲目替换 online_tracks，保留同曲的已下载 asset_id。

        返回 {added, removed, total, downloaded, name}；未知歌单返回 None。
        本地歌单名（可能被用户重命名）不被覆盖；removed 只移出歌单，不删已下载的本地文件。
        """
        p = self._find(playlist_id)
        if p is None:
            return None
        old_assets: dict[str, int] = {}
        for entry in p.get("online_tracks") or []:
            aid = entry.get("asset_id")
            if aid is not None:
                try:
                    old_assets[str(entry.get("id") or "")] = int(aid)
                except (TypeError, ValueError):
                    pass
        platform = str(p.get("source_platform") or "netease")
        cleaned: list[dict] = []
        seen: set[tuple[str, str]] = set()
        for raw in tracks or []:
            entry = _clean_online_track(raw)
            if entry is None:
                continue
            entry["platform"] = platform or entry["platform"]
            key = (entry["platform"], entry["id"])
            if key in seen:
                continue
            seen.add(key)
            if entry["id"] in old_assets:
                entry["asset_id"] = old_assets[entry["id"]]
            cleaned.append(entry)
        old_ids = {str(e.get("id") or "") for e in (p.get("online_tracks") or [])}
        new_ids = {e["id"] for e in cleaned}
        p["online_tracks"] = cleaned
        if cover_url:
            p["source_cover_url"] = str(cover_url)
        p["updated_at"] = time.time()
        self._save()
        return {
            "added": len(new_ids - old_ids), "removed": len(old_ids - new_ids),
            "total": len(cleaned),
            "downloaded": sum(1 for e in cleaned if e.get("asset_id") is not None),
            "name": p["name"],
        }

    def move_online_track(self, playlist_id: str, platform: str, track_id: str, delta: int) -> bool:
        p = self._find(playlist_id)
        if p is None:
            return False
        entries = p.get("online_tracks") or []
        for idx, entry in enumerate(entries):
            if str(entry.get("platform") or "") == str(platform or "") and str(entry.get("id") or "") == str(track_id or ""):
                new_idx = idx + int(delta)
                if new_idx < 0 or new_idx >= len(entries):
                    return False
                entries.pop(idx)
                entries.insert(new_idx, entry)
                p["updated_at"] = time.time()
                self._save()
                return True
        return False

    def set_online_order(self, playlist_id: str, ordered_ids: list[str]) -> bool:
        """按给定在线曲目 id 顺序重排（未知 id 忽略，未列出的已有在线条目追加末尾）。"""
        p = self._find(playlist_id)
        if p is None:
            return False
        entries = p.get("online_tracks") or []
        existing = {str(e.get("id") or ""): e for e in entries}
        ordered: list[dict] = []
        seen: set[str] = set()
        for raw in ordered_ids:
            tid = str(raw or "")
            if tid in existing and tid not in seen:
                ordered.append(existing[tid])
                seen.add(tid)
        for entry in entries:
            tid = str(entry.get("id") or "")
            if tid not in seen:
                ordered.append(entry)
                seen.add(tid)
        if [str(e.get("id") or "") for e in ordered] == [str(e.get("id") or "") for e in entries]:
            return False
        p["online_tracks"] = ordered
        p["updated_at"] = time.time()
        self._save()
        return True

    def remove_online_track(self, playlist_id: str, platform: str, track_id: str) -> bool:
        p = self._find(playlist_id)
        if p is None:
            return False
        entries = p.get("online_tracks") or []
        for idx, entry in enumerate(entries):
            if str(entry.get("platform") or "") == str(platform or "") and str(entry.get("id") or "") == str(track_id or ""):
                entries.pop(idx)
                p["updated_at"] = time.time()
                self._save()
                return True
        return False

    def _find(self, playlist_id: str) -> dict | None:
        for p in self._playlists:
            if p["id"] == playlist_id:
                return p
        return None

    def create_playlist(self, name: str | None = None) -> dict:
        existing = {p["name"] for p in self._playlists}
        chosen = str(name or "").strip()
        if not chosen:
            n = 1
            while f"新建歌单 {n}" in existing:
                n += 1
            chosen = f"新建歌单 {n}"
        now = time.time()
        playlist = {
            "id": "pl_" + uuid.uuid4().hex[:12],
            "name": chosen,
            "favorite": False,
            "asset_ids": [],
            "created_at": now,
            "updated_at": now,
        }
        self._playlists.append(playlist)
        self._save()
        return copy.deepcopy(playlist)

    def is_favorites(self, playlist_id: str | None) -> bool:
        if not playlist_id:
            return False
        p = self._find(playlist_id)
        return bool(p is not None and (p.get("favorite") or p["id"] == FAVORITES_PLAYLIST_ID))

    def rename_playlist(self, playlist_id: str, name: str) -> bool:
        chosen = str(name or "").strip()
        p = self._find(playlist_id)
        if p is None or not chosen or chosen == p["name"]:
            return False
        if p.get("favorite") or p["id"] == FAVORITES_PLAYLIST_ID:
            return False
        p["name"] = chosen
        p["updated_at"] = time.time()
        self._save()
        return True

    def delete_playlist(self, playlist_id: str) -> bool:
        p = self._find(playlist_id)
        if p is None:
            return False
        if p.get("favorite") or p["id"] == FAVORITES_PLAYLIST_ID:
            return False
        self._playlists.remove(p)
        self._save()
        return True

    def is_favorite(self, asset_id: int) -> bool:
        try:
            aid = int(asset_id)
        except (TypeError, ValueError):
            return False
        fav = self._find(FAVORITES_PLAYLIST_ID)
        return bool(fav is not None and aid in fav["asset_ids"])

    def toggle_favorite(self, asset_id: int) -> bool:
        """切换某首歌是否在默认「红心歌单」中；返回切换后的喜爱状态。"""
        try:
            aid = int(asset_id)
        except (TypeError, ValueError):
            return False
        fav = self._find(FAVORITES_PLAYLIST_ID)
        if fav is None:
            self._ensure_favorites()
            fav = self._find(FAVORITES_PLAYLIST_ID)
        if fav is None:
            return False
        if aid in fav["asset_ids"]:
            fav["asset_ids"].remove(aid)
            fav["updated_at"] = time.time()
            self._save()
            return False
        fav["asset_ids"].append(aid)
        fav["updated_at"] = time.time()
        self._save()
        return True

    def set_asset_order(self, playlist_id: str, asset_ids: list[int]) -> bool:
        """按给定顺序重排歌单（未知 id 忽略，未列出的已有歌曲按原顺序追加到末尾）。"""
        p = self._find(playlist_id)
        if p is None:
            return False
        existing = list(p["asset_ids"])
        ordered: list[int] = []
        seen: set[int] = set()
        for value in asset_ids:
            try:
                aid = int(value)
            except (TypeError, ValueError):
                continue
            if aid in existing and aid not in seen:
                ordered.append(aid)
                seen.add(aid)
        for aid in existing:
            if aid not in seen:
                ordered.append(aid)
        if ordered == existing:
            return False
        p["asset_ids"] = ordered
        p["updated_at"] = time.time()
        self._save()
        return True

    def add_assets(self, playlist_id: str, asset_ids: list[int]) -> int:
        p = self._find(playlist_id)
        if p is None:
            return 0
        added = 0
        for value in asset_ids:
            try:
                aid = int(value)
            except (TypeError, ValueError):
                continue
            if aid in p["asset_ids"]:
                continue
            p["asset_ids"].append(aid)
            added += 1
        if added:
            p["updated_at"] = time.time()
            self._save()
        return added

    def remove_asset(self, playlist_id: str, asset_id: int) -> bool:
        p = self._find(playlist_id)
        if p is None:
            return False
        try:
            aid = int(asset_id)
        except (TypeError, ValueError):
            return False
        if aid not in p["asset_ids"]:
            return False
        p["asset_ids"].remove(aid)
        p["updated_at"] = time.time()
        self._save()
        return True

    def move_asset(self, playlist_id: str, asset_id: int, delta: int) -> bool:
        p = self._find(playlist_id)
        if p is None:
            return False
        try:
            aid = int(asset_id)
        except (TypeError, ValueError):
            return False
        if aid not in p["asset_ids"]:
            return False
        idx = p["asset_ids"].index(aid)
        new_idx = idx + int(delta)
        if new_idx < 0 or new_idx >= len(p["asset_ids"]):
            return False
        p["asset_ids"].pop(idx)
        p["asset_ids"].insert(new_idx, aid)
        p["updated_at"] = time.time()
        self._save()
        return True


# =========================================================================== controller
class _OnlineResolveSignals(QObject):
    """把后台线程的在线音源解析结果排队回 UI 线程。"""

    done = Signal(int, object, str, str)  # request_seq, track, target, error


class MusicPlaybackController(QObject):
    """嵌入式音乐播放器的播控内核；惰性创建音频引擎，关闭前由 MainWindow 调用 shutdown。"""

    queue_changed = Signal()
    current_changed = Signal(int)
    state_changed = Signal(bool)
    position_changed = Signal(int, int)  # position_ms, duration_ms
    duration_changed = Signal(int, int)  # queue index, duration_ms
    prefs_changed = Signal(object)
    equalizer_changed = Signal()
    volume_changed = Signal(int)
    mute_changed = Signal(bool)
    play_mode_changed = Signal(str)
    favorite_changed = Signal(bool)
    playlists_changed = Signal()
    online_play_failed = Signal(str, str)  # 歌名, 原因；UI 弹窗后保持当前播放不变
    status_message = Signal(str)

    def __init__(
        self,
        catalog: Catalog,
        vault_root: str | Path,
        *,
        prefs: PlayerPrefs | None = None,
        engine_factory=None,
        parent=None,
    ):
        super().__init__(parent)
        self.catalog = catalog
        self.root = Path(vault_root)
        self.prefs = prefs if prefs is not None else load_player_prefs()
        self._engine_factory = engine_factory
        self.playlist_store = MusicPlaylistStore(self.root)
        self.session_path = self.root / ".vault" / "music_session.json"
        self._pending_resume_ms = 0
        self._pending_resume = False
        self._engine = None
        self._backend: str | None = None
        self._qt_player: QMediaPlayer | None = None
        self._qt_audio: QAudioOutput | None = None
        self._tracks: list[MusicTrack] = []
        self._index = -1
        self._loaded = False
        self._play_mode = self.prefs.music_play_mode if self.prefs.music_play_mode in PLAY_MODES else PLAY_MODE_ORDER
        self._queue_name = ""
        self._order: list[int] = []
        self._order_pos = 0
        self._playing_visual = False
        self._eof_handled = False
        self._qt_eof = False
        self._closed = False
        self._pos_ms = 0
        self._dur_ms = 0
        self._volume = max(0, min(100, int(self.prefs.music_volume)))
        self._muted = False  # 静音为临时状态：重启后取消静音，但保留音量
        self._last_progress_save = time.monotonic()
        self._online_resolver = None
        self._online_resolver_background = False
        self._resolve_seq = 0
        self._pending_online_op: dict | None = None
        self._resolving_online = False
        self._online_resolve_signals = _OnlineResolveSignals(self)
        self._online_resolve_signals.done.connect(
            self._on_online_resolved, Qt.ConnectionType.QueuedConnection
        )
        self._pending_pref_changes: dict = {}
        self._prefs_save_timer = QTimer(self)
        self._prefs_save_timer.setSingleShot(True)
        self._prefs_save_timer.setInterval(180)
        self._prefs_save_timer.timeout.connect(self._flush_pending_prefs)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(120)
        self._poll_timer.timeout.connect(self._poll_tick)

    # ------------------------------------------------------------ properties
    @property
    def tracks(self) -> list[MusicTrack]:
        return self._tracks

    def set_online_resolver(self, resolver, *, background: bool = False) -> None:
        """注册在线曲目解析器：callable(MusicTrack) -> 可交给 mpv 的 URL 或本地路径字符串。

        background=True 时解析放到 daemon 线程，成功后排队回 UI 线程加载，避免网络解析卡住界面；
        默认 False 保留同步行为（已有调用方/测试依赖立即返回结果）。
        """
        self._online_resolver = resolver
        self._online_resolver_background = bool(background)
        self._cancel_pending_online_resolution()

    @property
    def is_resolving_online(self) -> bool:
        return bool(self._resolving_online)

    def _cancel_pending_online_resolution(self) -> None:
        self._resolve_seq += 1
        self._pending_online_op = None
        self._resolving_online = False

    def _emit_online_failure(self, track: MusicTrack, exc: Exception, *, from_eof: bool = False) -> None:
        reason = str(exc) or "无法解析在线音源"
        title = str(getattr(track, "title", "") or "未知歌曲")
        self.online_play_failed.emit(title, reason)
        self.status_message.emit(f"无法播放「{title}」：{reason}（当前播放保持不变）")
        if from_eof:
            self._eof_handled = True
            self._set_play_visual(False)

    def _start_online_resolution(self, track: MusicTrack, op: dict) -> bool:
        resolver = self._online_resolver
        self._resolve_seq += 1
        seq = self._resolve_seq
        self._pending_online_op = dict(op)
        self._resolving_online = True
        title = str(getattr(track, "title", "") or "未知歌曲")
        self.status_message.emit(f"正在解析音源：{title}…")
        if op.get("from_eof"):
            self._set_play_visual(False)

        def work() -> None:
            target = ""
            error = ""
            try:
                if resolver is None:
                    raise RuntimeError("未配置在线音源解析器")
                target = str(resolver(track) or "")
                if not target:
                    error = "无法解析在线音源"
            except Exception as exc:  # noqa: BLE001 - 解析失败交回 UI 处理
                error = str(exc) or "无法解析在线音源"
            try:
                self._online_resolve_signals.done.emit(seq, track, target, error)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True, name="dslb-online-resolve").start()
        return True

    def _on_online_resolved(self, seq: int, track, target: str, error: str) -> None:
        if self._closed or seq != self._resolve_seq:
            return
        op = dict(self._pending_online_op or {})
        self._pending_online_op = None
        self._resolving_online = False
        if error or not target:
            self._emit_online_failure(
                track, RuntimeError(error or "无法解析在线音源"),
                from_eof=bool(op.get("from_eof")),
            )
            return
        track.stream_url = str(target)
        kind = str(op.get("kind") or "")
        if kind == "load_queue":
            self._apply_queue_load(
                list(op.get("tracks") or []), int(op.get("start") or 0),
                bool(op.get("autoplay", True)), str(op.get("queue_name") or ""),
                resolved_target=str(target),
            )
        elif kind == "load_track":
            self._load_track(
                int(op.get("index") or 0),
                autoplay=bool(op.get("autoplay", True)),
                preserve_order=bool(op.get("preserve_order", False)),
                save_previous=bool(op.get("save_previous", True)),
                start_ms=op.get("start_ms"),
                from_eof=bool(op.get("from_eof", False)),
                resolved_target=str(target),
            )
        will_play = bool(op.get("autoplay", True))
        title = str(getattr(track, "title", "") or "未知歌曲")
        self.status_message.emit(f"{'正在播放' if will_play else '已加载'}：{title}")

    def _resolve_online_target(self, track: MusicTrack) -> str:
        resolver = getattr(self, "_online_resolver", None)
        if resolver is not None:
            target = resolver(track)
            if target:
                track.stream_url = str(target)
                return str(target)
        if getattr(track, "stream_url", ""):
            return str(track.stream_url)
        raise RuntimeError("未配置在线音源解析器")

    @property
    def current_index(self) -> int:
        return self._index

    @property
    def current_track(self) -> MusicTrack | None:
        if 0 <= self._index < len(self._tracks):
            return self._tracks[self._index]
        return None

    @property
    def has_queue(self) -> bool:
        return bool(self._tracks) and 0 <= self._index < len(self._tracks)

    @property
    def is_playing(self) -> bool:
        return bool(self._playing_visual)

    @property
    def position_ms(self) -> int:
        return int(self._pos_ms)

    @property
    def duration_ms(self) -> int:
        return int(self._dur_ms)

    @property
    def volume(self) -> int:
        return int(self._volume)

    @property
    def muted(self) -> bool:
        return bool(self._muted)

    @property
    def play_mode(self) -> str:
        return self._play_mode

    @property
    def queue_name(self) -> str:
        return self._queue_name

    @property
    def backend(self) -> str | None:
        return self._backend

    @property
    def eq_supported(self) -> bool:
        if self._backend == "mpv":
            return True
        if self._backend == "qt":
            return False
        if self._engine_factory is not None:
            return True
        try:
            return _choose_player_backend() == "mpv" and mpv_available()
        except Exception:
            return False

    # ------------------------------------------------------------ engine
    def _ensure_backend(self) -> None:
        if self._engine is not None or self._qt_player is not None:
            return
        if self._engine_factory is not None:
            self._engine = self._engine_factory()
            self._backend = "mpv"
            self._apply_eq_to_engine()
            self._poll_timer.start()
            return
        backend = "qt"
        try:
            backend = _choose_player_backend()
        except Exception:
            backend = "mpv" if mpv_available() else "qt"
        if backend == "mpv" and mpv_available():
            try:
                self._engine = MpvEngine(
                    audio_only=True,
                    log_callback=self._on_mpv_log,
                    volume=float(self._volume),
                    muted=bool(self._muted),
                )
                self._backend = "mpv"
                self._apply_eq_to_engine()
                self._poll_timer.start()
                return
            except Exception as exc:
                self.status_message.emit(f"libmpv 不可用，回退 Qt 音频：{exc}")
                self._engine = None
        self._backend = "qt"
        self._qt_player = QMediaPlayer(self)
        self._qt_audio = QAudioOutput(self)
        self._qt_audio.setVolume(float(self._volume) / 100.0)
        self._qt_audio.setMuted(bool(self._muted))
        self._qt_player.setAudioOutput(self._qt_audio)
        self._qt_player.errorOccurred.connect(self._on_qt_error)
        self._poll_timer.start()

    def _on_mpv_log(self, level: str, text: str) -> None:
        if not self._closed and level in ("error", "fatal"):
            self.status_message.emit(f"音频输出：{text[:110]}")

    def _on_qt_error(self, *_args) -> None:
        if self._closed or self._qt_player is None:
            return
        self.status_message.emit(f"音频播放错误：{self._qt_player.errorString() or '未知错误'}")

    # ------------------------------------------------------------ queue / playback
    def _rebuild_order(self, start_index: int | None = None) -> None:
        import random

        n = len(self._tracks)
        start = self._index if start_index is None else int(start_index)
        rest = [i for i in range(n) if i != start]
        random.shuffle(rest)
        self._order = [start] + rest
        self._order_pos = 0

    def load_queue(
        self, tracks: list[MusicTrack], start_index: int = 0, *, autoplay: bool = True, queue_name: str = ""
    ) -> bool:
        if self._closed or not tracks:
            return False
        tracks = list(tracks)
        start = max(0, min(int(start_index), len(tracks) - 1))
        # 起始在线曲先解析；失败时绝不替换当前队列/在播信息，也不启动新播放。
        first = tracks[start]
        if getattr(first, "online", None):
            if self._online_resolver_background:
                return self._start_online_resolution(
                    first,
                    {
                        "kind": "load_queue", "tracks": tracks, "start": start,
                        "autoplay": bool(autoplay), "queue_name": str(queue_name or ""),
                    },
                )
            try:
                self._resolve_online_target(first)
            except Exception as exc:
                self._emit_online_failure(first, exc)
                return False
        self._cancel_pending_online_resolution()
        resolved = (
            str(getattr(first, "stream_url", "") or "")
            if getattr(first, "online", None) else None
        )
        return self._apply_queue_load(
            tracks, start, autoplay, queue_name, resolved_target=resolved or None
        )

    def _apply_queue_load(
        self,
        tracks: list[MusicTrack],
        start: int,
        autoplay: bool,
        queue_name: str,
        *,
        resolved_target: str | None = None,
    ) -> bool:
        if not tracks:
            return False
        start = max(0, min(int(start), len(tracks) - 1))
        if self._loaded and not self._eof_handled:
            self._save_progress()
        self._tracks = tracks
        self._queue_name = str(queue_name or "")
        self._index = start
        if self._play_mode == PLAY_MODE_SHUFFLE:
            self._order = []
            self._rebuild_order(self._index)
        else:
            self._order = list(range(len(tracks)))
            self._order_pos = self._index
        self._loaded = False
        self.queue_changed.emit()
        self._load_track(
            self._index, autoplay=autoplay, preserve_order=True, save_previous=False,
            resolved_target=resolved_target,
        )
        return True

    def play_track(self, index: int, *, autoplay: bool = True) -> None:
        if not (0 <= int(index) < len(self._tracks)):
            return
        index = int(index)
        self._load_track(index, autoplay=autoplay, preserve_order=False)

    def is_current_favorite(self) -> bool:
        track = self.current_track
        if track is None or track.asset.get("id") is None:
            return False
        try:
            return self.playlist_store.is_favorite(int(track.asset["id"]))
        except (TypeError, ValueError):
            return False

    def toggle_current_favorite(self) -> bool:
        """喜爱/取消喜爱当前曲 → 写入或移出默认「红心歌单」；返回切换后的状态。"""
        track = self.current_track
        if track is None or track.asset.get("id") is None:
            return False
        try:
            aid = int(track.asset["id"])
            state = self.playlist_store.toggle_favorite(aid)
        except Exception as exc:
            self.status_message.emit(f"更新红心歌单失败：{exc}")
            return self.is_current_favorite()
        self.favorite_changed.emit(bool(state))
        self.playlists_changed.emit()
        self.status_message.emit("已加入红心歌单" if state else "已从红心歌单移除")
        return bool(state)

    # ------------------------------------------------------------ session snapshot (last closed node)
    def _read_session(self) -> dict | None:
        try:
            data = json.loads(self.session_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or int(data.get("version") or 0) != 1:
            return None
        tracks = data.get("tracks")
        if not isinstance(tracks, list) or not tracks:
            return None
        return data

    def _save_session(self) -> None:
        """记录当前曲目/队列/进度（上次关闭节点）；写入失败不影响播放。"""
        if not (0 <= self._index < len(self._tracks)):
            return
        entries: list[dict] = []
        for t in self._tracks:
            iid = str(t.asset.get("item_id") or "")
            aid = t.asset.get("id")
            if not iid or aid is None:
                continue
            entries.append({"item_id": iid, "asset_id": int(aid)})
        if not entries:
            return
        dur = int(self._dur_ms or 0)
        pos = max(0, int(self._pos_ms or 0))
        if dur > 0:
            pos = min(pos, dur)
        payload = {
            "version": 1,
            "saved_at": time.time(),
            "tracks": entries,
            "index": int(self._index),
            "position_ms": pos,
            "duration_ms": dur,
            "queue_name": str(self._queue_name or ""),
            "play_mode": self._play_mode if self._play_mode in PLAY_MODES else PLAY_MODE_ORDER,
        }
        try:
            self.session_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.session_path.with_name(self.session_path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.session_path)
        except OSError:
            pass

    def restore_last_session(self) -> bool:
        """恢复上次退出时的曲目、队列与播放节点（暂停态、不自动播放；点播放继续）。"""
        if self._closed or self._tracks:
            return False
        data = self._read_session()
        if data is None:
            return False
        try:
            saved_index = int(data.get("index"))
        except (TypeError, ValueError):
            return False
        entries = data.get("tracks") or []
        cache: dict[str, dict[int, MusicTrack]] = {}
        resolved: list[MusicTrack] = []
        new_index = -1
        for pos, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            iid = str(entry.get("item_id") or "")
            try:
                aid = int(entry.get("asset_id"))
            except (TypeError, ValueError):
                continue
            if not iid:
                continue
            if iid not in cache:
                mapping: dict[int, MusicTrack] = {}
                try:
                    item = self.catalog.get_item(iid)
                    assets = [a for a in self.catalog.list_assets(iid) if a.get("kind") == "audio"]
                    if assets:
                        for t in build_music_tracks(assets, self.root, item, read_duration_fallback=False):
                            if t.asset.get("id") is not None:
                                mapping[int(t.asset["id"])] = t
                except Exception:
                    mapping = {}
                cache[iid] = mapping
            track = cache[iid].get(aid)
            if track is None:
                continue
            resolved.append(track)
            if pos == saved_index:
                new_index = len(resolved) - 1
        if new_index < 0 or new_index >= len(resolved):
            return False
        track = resolved[new_index]
        dur = int(track.duration_ms or 0)
        try:
            saved_dur = int(data.get("duration_ms") or 0)
            saved_pos = int(data.get("position_ms") or 0)
        except (TypeError, ValueError):
            return False
        if dur <= 0 and saved_dur > 0:
            dur = saved_dur
        pos = max(0, saved_pos)
        if dur > 0:
            if pos >= dur - 1000:
                pos = 0
            pos = min(pos, dur)
        mode = str(data.get("play_mode") or PLAY_MODE_ORDER)
        self._tracks = resolved
        self._index = new_index
        self._queue_name = str(data.get("queue_name") or "")
        self._play_mode = mode if mode in PLAY_MODES else PLAY_MODE_ORDER
        self._dur_ms = dur
        self._pos_ms = pos
        self._loaded = False
        self._pending_resume = pos > 0
        self._pending_resume_ms = pos
        self._eof_handled = False
        self._qt_eof = False
        self._playing_visual = False
        if self._play_mode == PLAY_MODE_SHUFFLE:
            self._order = []
            self._rebuild_order(new_index)
        else:
            self._order = list(range(len(resolved)))
            self._order_pos = new_index
        self.queue_changed.emit()
        self.current_changed.emit(self._index)
        self.play_mode_changed.emit(self._play_mode)
        self.state_changed.emit(False)
        self.position_changed.emit(self._pos_ms, self._dur_ms)
        return True

    def _load_track(
        self,
        index: int,
        *,
        autoplay: bool = True,
        preserve_order: bool = False,
        save_previous: bool = True,
        start_ms: int | None = None,
        from_eof: bool = False,
        resolved_target: str | None = None,
    ) -> bool:
        if not (0 <= int(index) < len(self._tracks)) or self._closed:
            return False
        index = int(index)
        track = self._tracks[index]
        target = track.path
        if getattr(track, "online", None):
            if resolved_target:
                target = str(resolved_target)
                track.stream_url = target
            elif self._online_resolver_background:
                return self._start_online_resolution(
                    track,
                    {
                        "kind": "load_track", "index": index, "autoplay": bool(autoplay),
                        "preserve_order": bool(preserve_order),
                        "save_previous": bool(save_previous), "start_ms": start_ms,
                        "from_eof": bool(from_eof),
                    },
                )
            else:
                try:
                    target = self._resolve_online_target(track)
                except Exception as exc:
                    # 解析失败时不改 _index / 队列 / 在播信息，也不触发自动下一首。
                    self._emit_online_failure(track, exc, from_eof=from_eof)
                    return False
        if resolved_target is None and not getattr(track, "online", None):
            self._cancel_pending_online_resolution()
        if save_previous and self._loaded and not self._eof_handled:
            self._save_progress()
        self._index = index
        if self._play_mode == PLAY_MODE_SHUFFLE:
            if not preserve_order:
                self._rebuild_order(index)
        else:
            self._order_pos = index
        self._eof_handled = False
        self._qt_eof = False
        self._dur_ms = int(track.duration_ms or 0)
        # 普通点选/切歌/歌单播放一律从头开始；只有 restore_last_session 指定的启动恢复节点会带 start_ms。
        resume_ms = max(0, int(start_ms)) if start_ms is not None else 0
        self._pending_resume = False
        self._pending_resume_ms = 0
        self._pos_ms = resume_ms
        self._ensure_backend()
        loaded_ok = True
        try:
            if self._backend == "mpv" and self._engine is not None:
                self._engine.load(target, start_sec=resume_ms / 1000.0, autoplay=bool(autoplay))
                try:
                    self._engine.set_volume(float(self._volume))
                    self._engine.set_muted(bool(self._muted))
                except Exception:
                    pass
                self._apply_eq_to_engine()
            elif self._qt_player is not None:
                if getattr(track, "online", None):
                    raise RuntimeError("当前音频后端不支持在线播放，请使用 libmpv 后端")
                self._qt_player.setSource(QUrl.fromLocalFile(str(track.path)))
                if resume_ms > 0:
                    self._qt_player.setPosition(int(resume_ms))
                if autoplay:
                    self._qt_player.play()
                else:
                    self._qt_player.pause()
                if self._qt_audio is not None:
                    self._qt_audio.setVolume(float(self._volume) / 100.0)
                    self._qt_audio.setMuted(bool(self._muted))
            else:
                loaded_ok = False
        except Exception as exc:
            loaded_ok = False
            self.status_message.emit(f"无法加载音频：{exc}")
        self._loaded = True
        self._last_progress_save = time.monotonic()
        self._set_play_visual(bool(autoplay) and loaded_ok)
        self.current_changed.emit(self._index)
        self.position_changed.emit(self._pos_ms, self._dur_ms)
        self._save_session()
        return True

    def _set_play_visual(self, playing: bool) -> None:
        playing = bool(playing)
        if playing != self._playing_visual:
            self._playing_visual = playing
            self.state_changed.emit(playing)
        else:
            self._playing_visual = playing

    def _is_actually_playing(self) -> bool:
        if self._closed:
            return False
        if self._backend == "mpv" and self._engine is not None:
            try:
                return (
                    not bool(self._engine.is_paused())
                    and not self._eof_handled
                    and not bool(self._engine.eof_reached())
                )
            except Exception:
                return self._playing_visual
        if self._qt_player is not None:
            return self._qt_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        return self._playing_visual

    def play(self) -> None:
        if self._closed or not self._tracks:
            return
        if not self._loaded:
            # 启动恢复后的首次播放：从上次关闭节点继续（不自动播放，直到用户点播放）。
            start_ms = self._pending_resume_ms if self._pending_resume else 0
            self._load_track(self._index, autoplay=True, preserve_order=True, start_ms=start_ms, save_previous=False)
            return
        self._ensure_backend()
        try:
            if self._backend == "mpv" and self._engine is not None:
                if self._eof_handled:
                    self._eof_handled = False
                    self._seek_backend(0)
                    self._pos_ms = 0
                self._engine.play()
            elif self._qt_player is not None:
                if self._qt_eof or self._qt_player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                    self._seek_backend(0)
                    self._qt_eof = False
                    self._pos_ms = 0
                self._qt_player.play()
            else:
                return
            self._eof_handled = False
            self._set_play_visual(True)
            self.position_changed.emit(self._pos_ms, self._dur_ms)
        except Exception as exc:
            self.status_message.emit(f"播放失败：{exc}")
            self._set_play_visual(False)

    def pause(self) -> None:
        if self._closed or not self._tracks:
            return
        if self._resolving_online:
            self._cancel_pending_online_resolution()
        try:
            if self._backend == "mpv" and self._engine is not None:
                self._engine.pause()
            elif self._qt_player is not None:
                self._qt_player.pause()
        except Exception:
            pass
        self._set_play_visual(False)
        self._save_progress()

    def toggle_play(self) -> None:
        if self._is_actually_playing():
            self.pause()
        else:
            self.play()

    def _seek_backend(self, target_ms: int) -> None:
        self._ensure_backend()
        if self._backend == "mpv" and self._engine is not None:
            self._engine.seek_ms(int(target_ms))
        elif self._qt_player is not None:
            self._qt_player.setPosition(int(target_ms))

    def seek_to(self, ms: int) -> None:
        if self._closed or not self._tracks:
            return
        target = max(0, int(ms))
        if self._dur_ms > 0:
            target = min(target, int(self._dur_ms))
        if not self._loaded:
            # 启动恢复后仍暂停：只更新待续播节点，等用户按播放再创建后端。
            self._eof_handled = False
            self._qt_eof = False
            self._pos_ms = target
            self._pending_resume = target > 0
            self._pending_resume_ms = target
            self.position_changed.emit(self._pos_ms, self._dur_ms)
            self._save_session()
            return
        try:
            self._seek_backend(target)
        except Exception as exc:
            self.status_message.emit(f"跳转失败：{exc}")
            return
        self._eof_handled = False
        self._qt_eof = False
        self._pos_ms = target
        self.position_changed.emit(self._pos_ms, self._dur_ms)

    def seek_relative(self, delta_ms: int) -> None:
        target = max(0, int(self._pos_ms) + int(delta_ms))
        if self._dur_ms > 0:
            target = min(target, self._dur_ms)
        self.seek_to(target)
        self.status_message.emit(f"{'快进' if delta_ms > 0 else '快退'} {abs(int(delta_ms)) // 1000} 秒")

    # ------------------------------------------------------------ play mode (single button)
    def _mode_wrap(self) -> bool:
        return self._play_mode in (PLAY_MODE_REPEAT_ALL, PLAY_MODE_SHUFFLE)

    def set_play_mode(self, mode: str) -> None:
        if mode not in PLAY_MODES or mode == self._play_mode:
            return
        self._play_mode = mode
        if mode == PLAY_MODE_SHUFFLE:
            if self._tracks:
                self._rebuild_order(self._index if self._index >= 0 else 0)
        else:
            self._order = list(range(len(self._tracks)))
            self._order_pos = max(0, self._index)
        self.play_mode_changed.emit(self._play_mode)
        self.status_message.emit(f"播放模式：{PLAY_MODE_LABELS[mode]}")
        # 播放模式作为用户偏好保存（同时立即写入会话，避免只等退出/轮询才落盘）
        self._queue_pref_changes(music_play_mode=mode)
        if self._tracks and 0 <= self._index < len(self._tracks):
            self._save_session()

    def set_playlists_sidebar_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if expanded == bool(self.prefs.music_playlists_sidebar_expanded):
            return
        self._queue_pref_changes(music_playlists_sidebar_expanded=expanded)

    def set_library_sort(self, key: str, desc: bool) -> None:
        if key not in MUSIC_LIBRARY_SORTS:
            key = "default"
        desc = bool(desc)
        if key == self.prefs.music_library_sort and desc == self.prefs.music_library_sort_desc:
            return
        self._queue_pref_changes(music_library_sort=key, music_library_sort_desc=desc)

    def cycle_play_mode(self) -> None:
        idx = PLAY_MODES.index(self._play_mode)
        self.set_play_mode(PLAY_MODES[(idx + 1) % len(PLAY_MODES)])

    def _neighbor(self, delta: int, *, wrap: bool):
        n = len(self._tracks)
        if n <= 0:
            return None
        if self._play_mode == PLAY_MODE_SHUFFLE:
            if len(self._order) != n or sorted(self._order) != list(range(n)):
                self._rebuild_order(self._index if self._index >= 0 else 0)
            pos = self._order_pos + int(delta)
            m = len(self._order)
            if pos < 0:
                if not wrap:
                    return None
                pos = m - 1
            elif pos >= m:
                if not wrap:
                    return None
                pos = 0
            return self._order[pos], pos
        idx = self._index + int(delta)
        if idx < 0:
            if not wrap:
                return None
            idx = n - 1
        elif idx >= n:
            if not wrap:
                return None
            idx = 0
        return idx, None

    def can_go_prev(self) -> bool:
        if not self.has_queue:
            return False
        if self._pos_ms > 3000:
            return True
        return self._neighbor(-1, wrap=self._mode_wrap()) is not None

    def can_go_next(self) -> bool:
        if not self.has_queue:
            return False
        return self._neighbor(1, wrap=self._mode_wrap()) is not None

    def _apply_neighbor(self, target, *, autoplay: bool = True, from_eof: bool = False) -> bool:
        if not target:
            return False
        idx, order_pos = target
        if order_pos is not None:
            self._order_pos = order_pos
            ok = self._load_track(idx, autoplay=autoplay, preserve_order=True, from_eof=from_eof)
        else:
            ok = self._load_track(idx, autoplay=autoplay, from_eof=from_eof)
        return bool(ok)

    def _step(self, delta: int, *, manual: bool = True) -> None:
        if self._closed or not self._tracks:
            return
        if delta < 0 and manual and self._pos_ms > 3000 and not self._eof_handled:
            self.seek_to(0)
            return
        target = self._neighbor(delta, wrap=self._mode_wrap())
        if target is None:
            self.status_message.emit("已经是第一首" if delta < 0 else "已经是最后一首")
            return
        self._apply_neighbor(target, autoplay=True)

    def next_track(self) -> None:
        self._step(1, manual=True)

    def previous_track(self) -> None:
        self._step(-1, manual=True)

    # ------------------------------------------------------------ volume / eq
    def set_volume(self, value: int) -> None:
        value = max(0, min(100, int(value)))
        if value == self._volume:
            return
        self._volume = value
        try:
            if self._backend == "mpv" and self._engine is not None:
                self._engine.set_volume(float(value))
            elif self._qt_audio is not None:
                self._qt_audio.setVolume(float(value) / 100.0)
        except Exception:
            pass
        self.volume_changed.emit(value)
        self._queue_pref_changes(music_volume=value)

    def set_muted(self, muted: bool) -> None:
        muted = bool(muted)
        if muted == self._muted:
            return
        self._muted = muted
        try:
            if self._backend == "mpv" and self._engine is not None:
                self._engine.set_muted(muted)
            elif self._qt_audio is not None:
                self._qt_audio.setMuted(muted)
        except Exception:
            pass
        self.mute_changed.emit(muted)

    def toggle_mute(self) -> None:
        self.set_muted(not self._muted)

    def _apply_eq_to_engine(self) -> None:
        if self._backend != "mpv" or self._engine is None:
            return
        fn = getattr(self._engine, "set_equalizer", None)
        if not callable(fn):
            return
        gains = None
        if self.prefs.eq_enabled:
            vals = _normalize_gains(self.prefs.eq_gains)
            if any(abs(v) >= 0.05 for v in vals):
                gains = list(vals)
        try:
            fn(gains)
        except Exception as exc:
            self.status_message.emit(f"均衡器设置失败：{exc}")

    def set_eq_enabled(self, enabled: bool, *, persist: bool = True) -> None:
        enabled = bool(enabled)
        if enabled == self.prefs.eq_enabled and not persist:
            return
        self.prefs = replace(self.prefs, eq_enabled=enabled)
        self._ensure_backend()
        self._apply_eq_to_engine()
        if persist:
            self._save_prefs({"eq_enabled": enabled})
        self.equalizer_changed.emit()
        self.status_message.emit("均衡器已启用" if enabled else "均衡器已关闭")

    def set_eq_gains(self, gains, *, preset: str | None = None, persist: bool = False) -> None:
        vals = _normalize_gains(gains)
        if preset is None:
            preset = _preset_for_gains(vals)
        if preset not in EQ_PRESET_KEYS:
            preset = "custom"
        self.prefs = replace(self.prefs, eq_gains=vals, eq_preset=preset)
        self._ensure_backend()
        self._apply_eq_to_engine()
        if persist:
            self._save_prefs({"eq_preset": preset, "eq_gains": vals})
        self.equalizer_changed.emit()

    def apply_eq_preset(self, preset: str) -> None:
        if preset not in EQ_PRESETS:
            return
        gains = tuple(float(v) for v in EQ_PRESETS[preset])
        self.prefs = replace(self.prefs, eq_preset=preset, eq_gains=gains)
        self._ensure_backend()
        self._apply_eq_to_engine()
        self._save_prefs({"eq_preset": preset, "eq_gains": gains})
        self.equalizer_changed.emit()
        self.status_message.emit(f"均衡器预设：{EQ_PRESET_LABELS.get(preset, preset)}")

    def persist_prefs(self) -> None:
        # 均衡器滑块松手、或外部需要立即落盘时，把当前均衡器三字段与防抖改动合并保存
        self._save_prefs({
            "eq_enabled": bool(self.prefs.eq_enabled),
            "eq_preset": self.prefs.eq_preset,
            "eq_gains": tuple(float(v) for v in self.prefs.eq_gains),
        })

    def _queue_pref_changes(self, **changes) -> None:
        self.prefs = replace(self.prefs, **changes)
        self._pending_pref_changes.update(changes)
        self._prefs_save_timer.start()

    def _flush_pending_prefs(self) -> None:
        if not self._pending_pref_changes:
            return
        changes = dict(self._pending_pref_changes)
        self._pending_pref_changes.clear()
        self._save_prefs(changes)

    def _save_prefs(self, changed: dict | None = None) -> None:
        merged = dict(self._pending_pref_changes)
        if changed:
            merged.update(changed)
        if not merged:
            return
        self._pending_pref_changes.clear()
        try:
            self._prefs_save_timer.stop()
        except Exception:
            pass
        try:
            self.prefs = update_player_prefs(merged, base=self.prefs)
        except Exception as exc:
            self.status_message.emit(f"保存播放器设置失败：{exc}")
            self._pending_pref_changes.update(merged)
            return
        self.prefs_changed.emit(self.prefs)

    # ------------------------------------------------------------ polling / progress
    def _poll_tick(self) -> None:
        if self._closed or not self._loaded or not self._tracks:
            return
        if self._backend == "mpv" and self._engine is not None:
            try:
                pos = int(self._engine.position_ms())
                dur = int(self._engine.duration_ms())
                eof = bool(self._engine.eof_reached())
                paused = bool(self._engine.is_paused())
            except Exception:
                return
        elif self._qt_player is not None:
            try:
                pos = int(self._qt_player.position())
                dur = int(self._qt_player.duration())
                eof = self._qt_player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia
                paused = self._qt_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
            except Exception:
                return
        else:
            return
        track = self._tracks[self._index] if 0 <= self._index < len(self._tracks) else None
        if track is not None and dur > 0 and track.duration_ms <= 0:
            track.duration_ms = int(dur)
            self.duration_changed.emit(self._index, int(dur))
        eff_dur = int(dur or self._dur_ms)
        if eff_dur > 0:
            self._dur_ms = eff_dur
            self._pos_ms = max(0, min(int(pos), eff_dur))
            self.position_changed.emit(self._pos_ms, self._dur_ms)
        if eof and not self._eof_handled:
            self._eof_handled = True
            self._qt_eof = True
            self._save_progress(finished=True)
            QTimer.singleShot(0, self._handle_track_finished)
            return
        now = time.monotonic()
        if not paused and now - self._last_progress_save >= 5.0:
            self._last_progress_save = now
            self._save_progress()

    def _handle_track_finished(self) -> None:
        if self._closed:
            return
        if self._play_mode == PLAY_MODE_REPEAT_ONE:
            self._eof_handled = False
            self._qt_eof = False
            self.seek_to(0)
            self.play()
            return
        can_auto = self._play_mode in (PLAY_MODE_REPEAT_ALL, PLAY_MODE_SHUFFLE) or bool(self.prefs.auto_next)
        if can_auto:
            target = self._neighbor(1, wrap=self._mode_wrap())
            if self._apply_neighbor(target, autoplay=True, from_eof=True):
                return
            # 解析失败已发提示；停在此处，绝不继续跳到下一首造成循环。
            self._eof_handled = True
            self._set_play_visual(False)
            return
        self._set_play_visual(False)
        self._pos_ms = self._dur_ms
        self.position_changed.emit(self._pos_ms, self._dur_ms)
        self.status_message.emit("播放结束 · 已是最后一首")

    def _save_progress(self, *, finished: bool = False) -> None:
        if not (0 <= self._index < len(self._tracks)):
            return
        track = self._tracks[self._index]
        item_id = str(track.asset.get("item_id") or "")
        aid = track.asset.get("id")
        if not item_id or aid is None:
            return
        duration_s = float(self._dur_ms or 0) / 1000.0
        pos_s = max(0.0, float(self._pos_ms or 0) / 1000.0)
        if duration_s <= 0 and pos_s <= 0 and not finished:
            return
        if duration_s > 0 and pos_s > duration_s:
            pos_s = duration_s
        percent = (pos_s / duration_s * 100.0) if duration_s > 0 else None
        try:
            self.catalog.save_progress(
                item_id, int(aid), position=pos_s,
                total=duration_s if duration_s > 0 else None,
                percent=percent, finished=bool(finished),
            )
        except Exception:
            pass
        if not finished:
            self._save_session()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._cancel_pending_online_resolution()
        finished = bool(self._eof_handled)
        try:
            self._save_progress(finished=finished)
        except Exception:
            pass
        if not finished:
            try:
                self._save_session()
            except Exception:
                pass
        try:
            self._flush_pending_prefs()
        except Exception:
            pass
        try:
            self._poll_timer.stop()
        except Exception:
            pass
        engine = self._engine
        self._engine = None
        if engine is not None:
            try:
                engine.terminate()
            except Exception:
                pass
        if self._qt_player is not None:
            try:
                self._qt_player.stop()
                self._qt_player.setSource(QUrl())
            except Exception:
                pass
            self._qt_player = None


# =========================================================================== visualizer
class MusicVisualizer(QWidget):
    """底栏的小型律动条：仅指示当前是否在播放，不使用额外音频分析（不假装是频谱）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(26, 30)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._playing = False
        self._phase = 0
        self._color = "#2563EB"
        self._timer = QTimer(self)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self._tick)

    def set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        if self._playing and not self._timer.isActive():
            self._timer.start()
        elif not self._playing:
            self._timer.stop()
            self._phase = 0
        self.update()

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 1) % 12
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        import math

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        color = QColor(self._color)
        n = 4
        gap = 3.0
        bar_w = (self.width() - gap * (n - 1)) / n
        for i in range(n):
            if self._playing:
                h = 5.0 + 17.0 * (0.5 + 0.5 * math.sin(self._phase * 0.9 + i * 1.35))
            else:
                h = 4.0 + (i % 2) * 3.0
            x = i * (bar_w + gap)
            y = (self.height() - h) / 2.0
            c = QColor(color)
            c.setAlpha(235 if self._playing else 95)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(x, y, bar_w, h), 1.2, 1.2)
        p.end()


class _ElidedLabel(QLabel):
    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self._set_elide_mode(Qt.TextElideMode.ElideRight)
        self.set_full_text(text)

    def _set_elide_mode(self, mode) -> None:
        self._elide_mode = mode

    def set_full_text(self, text: str) -> None:
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._update_elided()

    def full_text(self) -> str:
        return self._full_text

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_elided()

    def _update_elided(self) -> None:
        w = max(20, self.width())
        self.setText(self.fontMetrics().elidedText(self._full_text, self._elide_mode, w))


# =========================================================================== styles
_BAR_QSS = Template("""
QFrame#musicBar { background-color: $music_bar_bg; border-top: none; }
QFrame#musicBar QLabel { background: transparent; }
QFrame#musicBar QLabel#musicBarTitle { color: $ink; font-size: 12px; font-weight: 700; }
QFrame#musicBar QLabel#musicBarArtist { color: $chrome_muted; font-size: 10px; }
QFrame#musicBar QLabel#musicBarLyric { color: $accent; font-size: 10px; font-weight: 600; }
QFrame#musicBar QLabel#musicBarTime { color: $chrome_muted; font-family: "Segoe UI Variable Text", "Microsoft YaHei UI"; font-size: 10px; }
QFrame#musicBar QLabel#musicBarArt {
    background: $accent_soft; color: $accent; border-radius: 10px; border: none;
    font-size: 18px; font-weight: 700;
}
QPushButton#musicBarBtn {
    background: transparent; border: none; border-radius: 13px; padding: 0px; color: $ink_2;
}
QPushButton#musicBarBtn:hover { background: $hover_bg; }
QPushButton#musicBarBtn:pressed { background: $accent_soft; }
QPushButton#musicBarBtn:checked { background: $accent_soft; }
QPushButton#musicBarBtn:disabled { color: $disabled_fg; background: transparent; border-color: transparent; }
QPushButton#musicBarPlayBtn { background: $accent; border: none; border-radius: 15px; padding: 0px; }
QPushButton#musicBarPlayBtn:hover { background: $accent_hover; }
QPushButton#musicBarPlayBtn:pressed { background: $accent_deep; }
QPushButton#musicBarPlayBtn:disabled { background: $disabled_bg; border: none; }
QPushButton#musicBarLibraryBtn {
    background: transparent; color: $ink_2; border: none; border-radius: 8px; padding: 0px;
}
QPushButton#musicBarLibraryBtn:hover { color: $accent; background: $hover_bg; }
QPushButton#musicBarLibraryBtn:pressed { background: $accent_soft; }
QSlider#musicBarSeek, QSlider#musicBarVolume { min-height: 14px; }
QSlider#musicBarSeek::groove:horizontal, QSlider#musicBarVolume::groove:horizontal {
    height: 3px; background: $hair; border-radius: 1px;
}
QSlider#musicBarSeek::sub-page:horizontal, QSlider#musicBarVolume::sub-page:horizontal {
    background: $accent; border-radius: 1px; height: 3px;
}
QSlider#musicBarSeek::handle:horizontal, QSlider#musicBarVolume::handle:horizontal {
    background: $accent; border: 2px solid $music_bar_bg; width: 9px; height: 9px; margin: -4px 0; border-radius: 6px;
}
QSlider#musicBarSeek::handle:horizontal:hover, QSlider#musicBarVolume::handle:horizontal:hover {
    background: $accent_hover;
}
""")


_OVERLAY_QSS = Template("""
QWidget#musicOverlay QLabel { color: $ink; background: transparent; }
QFrame#musicOverlaySide { background: $panel; border: 1px solid $hair; border-radius: 10px; }
QLabel#musicOverlayBrand { color: $accent; font-size: 11px; font-weight: 800; }
QLabel#musicOverlaySub { color: $muted; font-size: 11px; }
QPushButton#musicOverlayNav {
    background: transparent; color: $ink_2; border: 1px solid transparent; border-radius: 6px;
    text-align: left; padding: 9px 12px; font-size: 12px; font-weight: 600;
}
QPushButton#musicOverlayNav:hover { background: $hover_bg; color: $ink; }
QPushButton#musicOverlayNav:checked { background: $accent_soft; color: $accent; border-color: $accent_line; }
QPushButton#musicOverlayNavArrow {
    background: transparent; border: 1px solid transparent; border-radius: 5px; padding: 0px;
}
QPushButton#musicOverlayNavArrow:hover { background: $hover_bg; border-color: $hair; }
QFrame#musicNowHero, QFrame#musicEqPanel { background: $card; border: 1px solid $hair; border-radius: 10px; }
QFrame#musicOnlineBar, QFrame#musicOnlinePlaylistPanel, QFrame#musicOnlineSearchBar { background: $card; border: 1px solid $hair; border-radius: 10px; }
QFrame#musicPlatformBar { background: transparent; border: none; }
QPushButton#musicPlatformChip {
    background: transparent; color: $ink_2; border: 1px solid $hair; border-radius: 14px;
    padding: 5px 12px; font-size: 12px; font-weight: 600;
}
QPushButton#musicPlatformChip:hover { color: $accent; border-color: $accent; background: $accent_soft; }
QPushButton#musicPlatformChip:checked { background: $accent; color: $accent_ink; border-color: $accent; }
QFrame#musicOnlineTile {
    background: $card; border: 1px solid $hair; border-radius: 12px;
}
QFrame#musicOnlineTile:hover { border-color: $accent_line; }
QPushButton#musicOnlineCoverButton {
    background: $control_bg; color: $muted; border: 1px solid $hair; border-radius: 10px;
    font-size: 40px; padding: 0px;
}
QPushButton#musicOnlineCoverButton:hover { border-color: $accent; }
QLabel#musicOnlineTileBadge { color: $accent; font-size: 11px; font-weight: 700; }
QLabel#musicOnlineTileTitle { color: $ink; font-size: 13px; font-weight: 700; }
QLabel#musicOnlineTileMeta { color: $muted; font-size: 11px; }
QPushButton#musicOnlineSmallGhostBtn, QPushButton#musicOnlineSmallPrimaryBtn {
    border-radius: 6px; padding: 5px 8px; font-size: 11px; font-weight: 700;
}
QPushButton#musicOnlineSmallGhostBtn {
    background: transparent; color: $ink_2; border: 1px solid $hair;
}
QPushButton#musicOnlineSmallGhostBtn:hover { color: $accent; border-color: $accent; background: $accent_soft; }
QPushButton#musicOnlineSmallPrimaryBtn {
    background: $accent; color: $accent_ink; border: 1px solid $accent;
}
QPushButton#musicOnlineSmallPrimaryBtn:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton#musicOnlineSmallPrimaryBtn:disabled {
    background: $disabled_bg; color: $disabled_fg; border-color: $disabled_border;
}
QLabel#musicOnlineCloudMark { color: $muted; font-size: 11px; }
QToolButton#musicOnlineRowDownload {
    background: transparent; color: $accent; border: 1px solid $accent_line; border-radius: 5px;
    padding: 1px 6px; font-size: 12px; font-weight: 800;
}
QToolButton#musicOnlineRowDownload:hover { background: $accent_soft; color: $accent; }
QLabel#musicPlaylistCloudMark { color: $muted; font-size: 11px; }
QToolButton#musicPlaylistRowDownload {
    background: transparent; color: $accent; border: 1px solid $accent_line; border-radius: 5px;
    padding: 1px 5px; font-size: 12px; font-weight: 800;
}
QToolButton#musicPlaylistRowDownload:hover { background: $accent_soft; color: $accent; }
QLabel#musicOnlineAccount { color: $ink_2; font-size: 12px; }
QLabel#musicOnlineError { color: $danger; font-size: 12px; }
QLabel#musicLoginQr { background: #FFFFFF; color: #111827; border: 1px solid $hair; border-radius: 8px; padding: 6px; }
QPushButton#musicOnlinePrimaryBtn {
    background: $accent; color: $accent_ink; border: 1px solid $accent; border-radius: 6px;
    padding: 6px 12px; font-size: 12px; font-weight: 700;
}
QPushButton#musicOnlinePrimaryBtn:hover { background: $accent_hover; border-color: $accent_hover; }
QPushButton#musicOnlinePrimaryBtn:disabled { background: $disabled_bg; color: $disabled_fg; border-color: $disabled_border; }
QPushButton#musicOnlineDangerBtn {
    background: transparent; color: $danger; border: 1px solid $hair; border-radius: 6px;
    padding: 6px 12px; font-size: 12px; font-weight: 600;
}
QPushButton#musicOnlineDangerBtn:hover { background: $danger; color: #FFFFFF; border-color: $danger; }
QListWidget#musicOnlinePlaylistList {
    background: transparent; color: $ink_2; border: none; outline: 0; font-size: 12px;
}
QListWidget#musicOnlinePlaylistList::item { padding: 7px 8px; border-radius: 6px; margin: 1px 0; }
QListWidget#musicOnlinePlaylistList::item:hover { background: $hover_bg; color: $ink; }
QListWidget#musicOnlinePlaylistList::item:selected { background: $accent_soft; color: $accent; }
QLabel#musicOverlayPageTitle { color: $ink; font-size: 21px; font-weight: 800; }
QLabel#musicOverlaySection { color: $ink; font-size: 14px; font-weight: 700; }
QLabel#musicOverlayEyebrow { color: $muted; font-size: 11px; font-weight: 700; }
QLabel#musicOverlayTitle { color: $ink; font-size: 26px; font-weight: 800; }
QLabel#musicOverlayArtist { color: $ink_2; font-size: 14px; font-weight: 600; }
QLabel#musicOverlayAlbum { color: $muted; font-size: 12px; }
QLabel#musicMetaChip {
    background: $control_bg; color: $ink_2; border: 1px solid $hair; border-radius: 4px;
    padding: 3px 8px; font-size: 11px;
}
QLabel#musicOverlayPath { color: $muted; font-size: 11px; }
QLabel#musicOverlayTime { color: $muted; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 11px; }
QLabel#musicOverlayHint { color: $muted; font-size: 11px; }
QLabel#musicOverlayEmpty { color: $muted; font-size: 13px; }
QLabel#musicOverlayStatus { color: $muted; font-size: 11px; }
QPushButton#musicOverlayTransport {
    background: transparent; border: 1px solid transparent; border-radius: 19px; padding: 0px;
}
QPushButton#musicOverlayTransport:hover { background: $hover_bg; border-color: $hair; }
QPushButton#musicOverlayTransport:pressed { background: $accent_soft; }
QPushButton#musicOverlayTransport:checked { background: $accent_soft; border-color: $accent_line; }
QPushButton#musicOverlayTransport:disabled { background: transparent; border-color: transparent; }
QPushButton#musicOverlayPlayBtn { background: $accent; border: none; border-radius: 23px; padding: 0px; }
QPushButton#musicOverlayPlayBtn:hover { background: $accent_hover; }
QPushButton#musicOverlayPlayBtn:pressed { background: $accent_deep; }
QPushButton#musicOverlayPlayBtn:disabled { background: $disabled_bg; }
QPushButton#musicOverlayGhostBtn {
    background: transparent; color: $ink_2; border: 1px solid $hair; border-radius: 6px;
    padding: 6px 12px; font-size: 12px; font-weight: 600;
}
QPushButton#musicOverlayGhostBtn:hover { color: $accent; border-color: $accent; background: $accent_soft; }
QPushButton#musicOverlayGhostBtn:pressed { background: $accent; color: $accent_ink; }
QPushButton#musicEqToggle {
    background: transparent; color: $ink_2; border: 1px solid $hair; border-radius: 6px;
    padding: 6px 12px; font-size: 12px; font-weight: 600;
}
QPushButton#musicEqToggle:checked { background: $accent_soft; color: $accent; border-color: $accent; }
QPushButton#musicEqToggle:disabled { color: $disabled_fg; border-color: $disabled_border; }
QLineEdit#musicLibrarySearch, QLineEdit#musicPlaylistNameEdit, QLineEdit#musicOnlineSearch {
    background: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 6px;
    padding: 6px 10px; font-size: 12px;
    selection-background-color: $accent; selection-color: $accent_ink;
}
QLineEdit#musicLibrarySearch:focus, QLineEdit#musicPlaylistNameEdit:focus, QLineEdit#musicOnlineSearch:focus { border-color: $accent; }
QLineEdit#musicPlaylistNameEdit { font-size: 13px; font-weight: 700; }
QLineEdit#musicPlaylistNameEdit:disabled { color: $disabled_fg; background: $disabled_bg; border-color: $disabled_border; }
QListWidget#musicPlaylistList {
    background: transparent; color: $ink_2; border: none; outline: 0; font-size: 12px; padding: 0 0 2px 8px;
}
QListWidget#musicPlaylistList::item { padding: 5px 8px; border-radius: 5px; margin: 1px 0; }
QListWidget#musicPlaylistList::item:hover { background: $hover_bg; color: $ink; }
QListWidget#musicPlaylistList::item:selected { background: $accent_soft; color: $accent; }
QPushButton#musicOverlayDangerBtn {
    background: transparent; color: $danger; border: 1px solid $hair; border-radius: 6px;
    padding: 6px 12px; font-size: 12px; font-weight: 600;
}
QPushButton#musicOverlayDangerBtn:hover { background: $danger; color: #FFFFFF; border-color: $danger; }
QPushButton#musicOverlayDangerBtn:disabled { color: $disabled_fg; border-color: $disabled_border; background: transparent; }
QComboBox#musicEqPreset {
    background: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 6px;
    padding: 5px 10px; min-width: 128px; font-size: 12px;
}
QComboBox#musicEqPreset:hover { border-color: $accent; }
QComboBox#musicEqPreset::drop-down { border: none; width: 20px; }
QComboBox#musicLibrarySort, QComboBox#musicPlaylistSort {
    background: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 6px;
    padding: 4px 8px; font-size: 12px;
}
QComboBox#musicLibrarySort:hover, QComboBox#musicPlaylistSort:hover { border-color: $accent; }
QComboBox#musicLibrarySort::drop-down, QComboBox#musicPlaylistSort::drop-down { border: none; width: 18px; }
QComboBox#musicLibrarySort:disabled, QComboBox#musicPlaylistSort:disabled { color: $disabled_fg; background: $disabled_bg; border-color: $disabled_border; }
QTableWidget#musicQueueTable, QTableWidget#musicLibraryTable, QTableWidget#musicPlaylistTable, QTableWidget#musicOnlineTable {
    background-color: $card; alternate-background-color: $paper; color: $ink;
    border: 1px solid $hair; border-radius: 8px; gridline-color: $hair_soft;
    outline: 0; font-size: 12px; selection-background-color: $selection; selection-color: $ink;
}
QTableWidget#musicQueueTable::item, QTableWidget#musicLibraryTable::item, QTableWidget#musicPlaylistTable::item, QTableWidget#musicOnlineTable::item {
    padding: 0px 8px; border-bottom: 1px solid $hair_soft;
}
QTableWidget#musicQueueTable::item:selected, QTableWidget#musicLibraryTable::item:selected, QTableWidget#musicPlaylistTable::item:selected, QTableWidget#musicOnlineTable::item:selected {
    background: $selection; color: $ink;
}
QHeaderView::section {
    background-color: $view_header; color: $ink_2; border: none; border-bottom: 1px solid $hair;
    padding: 7px 8px; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 11px; font-weight: 600;
}
QTableCornerButton::section { background-color: $view_header; border: none; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: $muted_light; min-height: 26px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: $accent; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 2px; }
QScrollBar::handle:horizontal { background: $muted_light; min-width: 26px; border-radius: 4px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }
QSlider#musicOverlaySeek, QSlider#musicOverlayVolume { min-height: 24px; }
QSlider#musicOverlaySeek::groove:horizontal, QSlider#musicOverlayVolume::groove:horizontal {
    height: 4px; background: $hair; border-radius: 2px;
}
QSlider#musicOverlaySeek::sub-page:horizontal, QSlider#musicOverlayVolume::sub-page:horizontal {
    background: $accent; border-radius: 2px; height: 4px;
}
QSlider#musicOverlaySeek::handle:horizontal, QSlider#musicOverlayVolume::handle:horizontal {
    background: $accent; border: 2px solid $card; width: 10px; height: 10px; margin: -4px 0; border-radius: 7px;
}
QSlider#musicOverlaySeek::handle:horizontal:hover, QSlider#musicOverlayVolume::handle:horizontal:hover {
    background: $accent_hover;
}
QSlider#musicEqSlider { min-height: 150px; }
QSlider#musicEqSlider::groove:vertical { width: 4px; background: $hair; border-radius: 2px; }
QSlider#musicEqSlider::handle:vertical {
    background: $accent; border: none; width: 14px; height: 14px; margin: 0px -5px; border-radius: 7px;
}
QSlider#musicEqSlider::handle:vertical:hover { background: $accent_hover; }
QLabel#musicEqValue { color: $accent; font-size: 11px; font-weight: 700; font-family: "Bahnschrift", "Microsoft YaHei UI"; }
QLabel#musicEqFreq { color: $muted; font-size: 11px; }
QLabel#musicEqNote { color: $muted; font-size: 11px; }
QLabel#musicEqWarning { color: $danger; font-size: 12px; }
""")


def build_music_bar_qss(mode: str | None = None) -> str:
    return _BAR_QSS.substitute(tokens(mode))


def build_music_overlay_qss(mode: str | None = None) -> str:
    return _OVERLAY_QSS.substitute(tokens(mode))


def _combo_view_qss(mode: str | None = None) -> str:
    t = tokens(mode)
    return (
        f"QAbstractItemView {{ background-color: {t['card']}; color: {t['ink']}; "
        f"border: 1px solid {t['hair']}; selection-background-color: {t['accent_soft']}; "
        f"selection-color: {t['ink']}; outline: 0; padding: 4px; font-size: 12px; }}"
    )


def build_music_dialog_qss(mode: str | None = None) -> str:
    return Template("""
QDialog#playlistPickerDialog, QDialog#playlistTargetDialog { background: $paper; color: $ink; }
QLabel#dialogTitle { color: $ink; font-size: 17px; font-weight: 800; }
QLabel#dialogHint { color: $muted; font-size: 12px; }
QLabel#dialogEmpty { color: $muted; font-size: 12px; padding: 18px 8px; }
QComboBox#playlistSourceCombo {
    background: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 6px;
    padding: 5px 8px; font-size: 12px;
}
QComboBox#playlistSourceCombo:hover { border-color: $accent; }
QComboBox#playlistSourceCombo::drop-down { border: none; width: 22px; }
QLineEdit#playlistSongSearch {
    background: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 6px;
    padding: 6px 10px; font-size: 12px;
    selection-background-color: $accent; selection-color: $accent_ink;
}
QLineEdit#playlistSongSearch:focus { border-color: $accent; }
QListWidget#playlistSongSourceList, QListWidget#playlistTargetList {
    background: $card; color: $ink; border: 1px solid $hair; border-radius: 8px;
    outline: 0; padding: 4px; font-size: 12px;
}
QListWidget#playlistSongSourceList::item, QListWidget#playlistTargetList::item {
    padding: 7px 8px; border-radius: 4px; margin: 1px 0;
}
QListWidget#playlistSongSourceList::item:hover, QListWidget#playlistTargetList::item:hover { background: $hover_bg; }
QListWidget#playlistSongSourceList::item:selected, QListWidget#playlistTargetList::item:selected {
    background: $accent_soft; color: $ink;
}
QPushButton#dialogPrimary {
    background: $accent; color: $accent_ink; border: none; border-radius: 6px;
    padding: 8px 16px; font-size: 12px; font-weight: 700;
}
QPushButton#dialogPrimary:hover { background: $accent_hover; }
QPushButton#dialogPrimary:disabled { background: $disabled_bg; color: $disabled_fg; }
QPushButton#dialogSecondary {
    background: transparent; color: $ink; border: 1px solid $hair; border-radius: 6px;
    padding: 7px 13px; font-size: 12px;
}
QPushButton#dialogSecondary:hover { border-color: $accent; color: $accent; }
QPushButton#dialogSecondary:disabled { color: $disabled_fg; border-color: $disabled_border; }
""").substitute(tokens(mode))


# =========================================================================== dialogs
class PlaylistTargetDialog(QDialog):
    """把一组歌曲添加到哪些歌单：可多选目标歌单（含默认红心歌单）。"""

    def __init__(self, store: MusicPlaylistStore, asset_ids: list[int], theme: str = "light", parent=None):
        super().__init__(parent)
        self.store = store
        self.asset_ids = [int(a) for a in asset_ids]
        self.setObjectName("playlistTargetDialog")
        self.setWindowTitle("添加歌曲到歌单")
        self.setModal(True)
        self.resize(440, 450)
        self.setStyleSheet(build_music_dialog_qss(theme))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        title = QLabel("添加歌曲到歌单", self)
        title.setObjectName("dialogTitle")
        lay.addWidget(title)
        hint = QLabel(f"将加入 {len(self.asset_ids)} 首歌曲", self)
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.playlist_list = QListWidget(self)
        self.playlist_list.setObjectName("playlistTargetList")
        self.playlist_list.itemChanged.connect(self._update_ok)
        self.playlist_list.itemDoubleClicked.connect(self._toggle_item)
        lay.addWidget(self.playlist_list, 1)
        for p in self.store.list_playlists():
            self._add_item(p, checked=False)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.btn_new = QPushButton("+ 新建歌单", self)
        self.btn_new.setObjectName("dialogSecondary")
        self.btn_new.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new.clicked.connect(self._on_new_playlist)
        footer.addWidget(self.btn_new)
        footer.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setObjectName("dialogSecondary")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)
        self.btn_ok = QPushButton("确定", self)
        self.btn_ok.setObjectName("dialogPrimary")
        self.btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ok.clicked.connect(self._on_ok)
        footer.addWidget(self.btn_ok)
        lay.addLayout(footer)
        self._update_ok()

    def _add_item(self, p: dict, *, checked: bool = False) -> QListWidgetItem:
        is_fav = self.store.is_favorites(p["id"])
        item = QListWidgetItem(("♥  " if is_fav else "") + f"{p['name']}（{len(p['asset_ids'])} 首）")
        item.setData(Qt.ItemDataRole.UserRole, p["id"])
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.playlist_list.addItem(item)
        return item

    def _toggle_item(self, item: QListWidgetItem) -> None:
        item.setCheckState(Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked)

    def _on_new_playlist(self) -> None:
        try:
            p = self.store.create_playlist()
        except Exception:
            return
        item = self._add_item(p, checked=True)
        self.playlist_list.scrollToItem(item)
        self._update_ok()

    def _update_ok(self, *_args) -> None:
        self.btn_ok.setEnabled(bool(self.selected_playlist_ids()))

    def _on_ok(self) -> None:
        if self.selected_playlist_ids():
            self.accept()

    def selected_playlist_ids(self) -> list[str]:
        out: list[str] = []
        for i in range(self.playlist_list.count()):
            item = self.playlist_list.item(i)
            if item is None or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                continue
            if item.checkState() == Qt.CheckState.Checked:
                pid = item.data(Qt.ItemDataRole.UserRole)
                if pid:
                    out.append(str(pid))
        return out


class AddSongsDialog(QDialog):
    """歌单页「添加歌曲」：选择歌曲来源（音乐库/其他歌单/当前播放队列），勾选歌曲后加入目标歌单。"""

    def __init__(self, overlay: "MusicOverlay", playlist_id: str, parent=None):
        super().__init__(parent or overlay)
        self.overlay = overlay
        self.store: MusicPlaylistStore = overlay.playlist_store
        self.playlist_id = playlist_id
        self._theme = getattr(overlay, "_theme", "light")
        playlist = self.store.get_playlist(playlist_id) or {"name": "歌单", "asset_ids": []}
        self.target_name = playlist["name"]
        self.setObjectName("playlistPickerDialog")
        self.setWindowTitle(f"添加歌曲 - {self.target_name}")
        self.setModal(True)
        self.resize(600, 620)
        self.setStyleSheet(build_music_dialog_qss(self._theme))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(9)
        title = QLabel(f"添加歌曲到「{self.target_name}」", self)
        title.setObjectName("dialogTitle")
        lay.addWidget(title)
        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        lbl_src = QLabel("歌曲来源", self)
        lbl_src.setObjectName("dialogHint")
        src_row.addWidget(lbl_src)
        self.source_combo = QComboBox(self)
        self.source_combo.setObjectName("playlistSourceCombo")
        self.source_combo.addItem("音乐库（全部歌曲）", ("library", ""))
        try:
            overlay.ensure_library_loaded()
            others = [p for p in self.store.list_playlists() if p["id"] != playlist_id]
            for p in others:
                self.source_combo.addItem(f"歌单：{p['name']}（{len(p['asset_ids'])} 首）", ("playlist", p["id"]))
            if overlay.controller.tracks:
                self.source_combo.addItem(f"当前播放队列（{len(overlay.controller.tracks)} 首）", ("queue", ""))
        except Exception:
            others = []
        self.source_combo.view().setStyleSheet(_combo_view_qss(self._theme))
        self.source_combo.currentIndexChanged.connect(self._refresh_songs)
        src_row.addWidget(self.source_combo, 1)
        lay.addLayout(src_row)

        self.song_search = QLineEdit(self)
        self.song_search.setObjectName("playlistSongSearch")
        self.song_search.setPlaceholderText("搜索歌曲…")
        self.song_search.setClearButtonEnabled(True)
        self.song_search.textChanged.connect(self._refresh_songs)
        lay.addWidget(self.song_search)

        self.song_list = QListWidget(self)
        self.song_list.setObjectName("playlistSongSourceList")
        self.song_list.itemChanged.connect(self._update_summary)
        self.song_list.itemDoubleClicked.connect(self._toggle_item)
        lay.addWidget(self.song_list, 1)
        self.lbl_empty = QLabel("没有可添加的歌曲", self)
        self.lbl_empty.setObjectName("dialogEmpty")
        self.lbl_empty.setWordWrap(True)
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.lbl_empty)

        footer = QHBoxLayout()
        footer.setSpacing(7)
        self.lbl_selection = QLabel("已选 0 首", self)
        self.lbl_selection.setObjectName("dialogHint")
        footer.addWidget(self.lbl_selection)
        self.btn_select_all = QPushButton("全选当前列表", self)
        self.btn_select_all.setObjectName("dialogSecondary")
        self.btn_select_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_select_all.clicked.connect(self._select_all_visible)
        footer.addWidget(self.btn_select_all)
        self.btn_clear = QPushButton("清空选择", self)
        self.btn_clear.setObjectName("dialogSecondary")
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self._clear_checks)
        footer.addWidget(self.btn_clear)
        footer.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setObjectName("dialogSecondary")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)
        self.btn_add = QPushButton("添加选中歌曲", self)
        self.btn_add.setObjectName("dialogPrimary")
        self.btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add.clicked.connect(self._on_confirm)
        footer.addWidget(self.btn_add)
        lay.addLayout(footer)
        self._refresh_songs()

    def _source_tracks(self) -> list[MusicTrack]:
        data = self.source_combo.currentData() or ("library", "")
        kind, pid = data[0], data[1]
        if kind == "library":
            self.overlay.ensure_library_loaded()
            return list(self.overlay._library_tracks)
        if kind == "playlist":
            return self.overlay._resolve_playlist_tracks(self.store.get_playlist(pid))
        if kind == "queue":
            return list(self.overlay.controller.tracks)
        return []

    def _existing_ids(self) -> set[int]:
        playlist = self.store.get_playlist(self.playlist_id)
        return {int(a) for a in playlist.get("asset_ids", [])} if playlist else set()

    def _refresh_songs(self, *_args) -> None:
        query = self.song_search.text().strip().casefold()
        existing = self._existing_ids()
        shown: list[tuple[MusicTrack, int]] = []
        for t in self._source_tracks():
            aid = t.asset.get("id")
            if aid is None:
                continue
            try:
                aid_int = int(aid)
            except (TypeError, ValueError):
                continue
            if aid_int in existing:
                continue
            hay = f"{t.title} {t.artist} {t.album} {t.fmt}".casefold()
            if query and query not in hay:
                continue
            shown.append((t, aid_int))
        self.song_list.blockSignals(True)
        self.song_list.clear()
        for t, aid_int in shown:
            dur = _fmt_ms(t.duration_ms) if t.duration_ms > 0 else "--:--"
            item = QListWidgetItem(f"{t.title}  ·  {t.artist}  ·  {t.album or '未知专辑'}  ·  {dur}")
            item.setData(Qt.ItemDataRole.UserRole, aid_int)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.song_list.addItem(item)
        self.song_list.blockSignals(False)
        self.lbl_empty.setVisible(not shown)
        self._update_summary()

    def selected_asset_ids(self) -> list[int]:
        out: list[int] = []
        for i in range(self.song_list.count()):
            item = self.song_list.item(i)
            if item is None or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                continue
            if item.checkState() == Qt.CheckState.Checked:
                value = item.data(Qt.ItemDataRole.UserRole)
                if value is not None:
                    out.append(int(value))
        return out

    def _toggle_item(self, item: QListWidgetItem) -> None:
        item.setCheckState(Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked)

    def _select_all_visible(self) -> None:
        self.song_list.blockSignals(True)
        for i in range(self.song_list.count()):
            item = self.song_list.item(i)
            if item is not None:
                item.setCheckState(Qt.CheckState.Checked)
        self.song_list.blockSignals(False)
        self._update_summary()

    def _clear_checks(self) -> None:
        self.song_list.blockSignals(True)
        for i in range(self.song_list.count()):
            item = self.song_list.item(i)
            if item is not None:
                item.setCheckState(Qt.CheckState.Unchecked)
        self.song_list.blockSignals(False)
        self._update_summary()

    def _update_summary(self, *_args) -> None:
        ids = self.selected_asset_ids()
        self.lbl_selection.setText(f"已选 {len(ids)} 首")
        self.btn_add.setEnabled(bool(ids))
        self.btn_add.setText(f"添加选中歌曲（{len(ids)}）" if ids else "添加选中歌曲")

    def _on_confirm(self) -> None:
        if self.selected_asset_ids():
            self.accept()


# =========================================================================== bottom bar
class _CoverCache(QObject):
    """0.54.2：在线曲目封面异步抓取 + 本地缓存（本地曲目走数据库缩略图）。"""

    ready = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._signals = _CoverSignals(self)
        self._signals.loaded.connect(self._on_loaded)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._pending: set[str] = set()
        self._failed: set[str] = set()

    @staticmethod
    def cache_path(url: str) -> Path:
        digest = hashlib.sha1(str(url).encode("utf-8")).hexdigest()
        return app_home() / "cache" / "covers" / f"{digest}.png"

    @classmethod
    def cached_pixmap(cls, url: str) -> QPixmap:
        path = cls.cache_path(url)
        if not path.exists():
            return QPixmap()
        pm = QPixmap(str(path))
        return pm if not pm.isNull() else QPixmap()

    def request(self, url: str) -> bool:
        url = str(url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return False
        if self.cache_path(url).exists() or url in self._pending or url in self._failed:
            return False
        self._pending.add(url)
        self._pool.start(_CoverJob(url, self._signals))
        return True

    def _on_loaded(self, url, data) -> None:
        key = str(url)
        self._pending.discard(key)
        ok = False
        if data:
            pm = QPixmap()
            try:
                ok = pm.loadFromData(bytes(data)) and not pm.isNull()
            except (TypeError, ValueError):
                ok = False
            if ok:
                try:
                    path = self.cache_path(key)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    pm.save(str(path), "PNG")
                except OSError:
                    pass
        if not ok:
            self._failed.add(key)
        self.ready.emit(key)


def _track_cover_url(track: MusicTrack | None) -> str:
    if track is None:
        return ""
    candidates: list[object] = []
    if isinstance(getattr(track, "online", None), dict):
        candidates.append(track.online.get("cover_url"))
    if isinstance(getattr(track, "asset", None), dict):
        candidates.append(track.asset.get("cover_url"))
    if isinstance(getattr(track, "meta", None), dict):
        candidates.append(track.meta.get("cover_url"))
    for value in candidates:
        url = str(value or "").strip()
        if url.lower().startswith(("http://", "https://")):
            return url
    return ""


def _cover_source_pixmap(track: MusicTrack | None, root: Path | None) -> QPixmap:
    """本地条目缩略图/手动封面优先；没有则使用已缓存的在线封面；都没有返回空图。"""
    if track is None:
        return QPixmap()
    item_id = str(track.asset.get("item_id") or "")
    if root is not None and item_id:
        root = Path(root)
        thumb = root / ".vault" / "thumbs" / f"{item_id}.jpg"
        if thumb.exists():
            pm = QPixmap(str(thumb))
            if not pm.isNull():
                return pm
        covers_dir = root / ".vault" / "covers"
        if covers_dir.exists():
            for path in sorted(covers_dir.glob(f"{item_id}.*")):
                pm = QPixmap(str(path))
                if not pm.isNull():
                    return pm
    url = _track_cover_url(track)
    if url:
        pm = _CoverCache.cached_pixmap(url)
        if not pm.isNull():
            return pm
    return QPixmap()


class MusicBar(QFrame):
    """主窗口底部常驻音乐栏（平时只显示常用播放功能 + 音乐库/展开按钮）。"""

    expand_requested = Signal()
    library_requested = Signal()

    def __init__(
        self,
        controller: MusicPlaybackController,
        theme: str = "light",
        parent=None,
        *,
        vault_root: str | Path | None = None,
    ):
        super().__init__(parent)
        self.controller = controller
        self.root = Path(vault_root) if vault_root else None
        self._theme = theme if theme in THEMES else "light"
        self._expanded = False
        self._seeking = False
        self._drag_origin_y: float | None = None
        self._drag_triggered = False
        self._lyrics_key: str | None = None
        self._lyrics_lines: list = []
        self._cover_requested_url = ""
        self._cover_cache = _CoverCache(self)
        self._cover_cache.ready.connect(self._on_cover_ready)
        self.setObjectName("musicBar")
        self.setFixedHeight(56)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMouseTracking(True)
        self._build_ui()
        self._connect_controller()
        self.refresh_theme(self._theme)
        self._refresh_track()
        self._refresh_play()
        self._refresh_modes()
        self._refresh_volume()

    def _build_ui(self) -> None:
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 6, 16, 6)
        lay.setSpacing(8)

        def btn(obj: str, size: int, icon_size: int, tip: str, name: str | None = None, checkable: bool = False):
            b = QPushButton(self)
            b.setObjectName(obj)
            b.setFixedSize(size, size)
            b.setIconSize(QSize(icon_size, icon_size))
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setCheckable(checkable)
            if name:
                b.setProperty("iconName", name)
            return b

        # Apple Music 网页版式底栏：左右等伸展 + 中间定宽，保证传输键严格居中。
        left = QWidget(self)
        left.setObjectName("musicBarLeft")
        left_lay = QHBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(10)
        self.art = QLabel("♪", left)
        self.art.setObjectName("musicBarArt")
        self.art.setFixedSize(40, 40)
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left_lay.addWidget(self.art, 0, Qt.AlignmentFlag.AlignVCenter)

        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(0)
        self.lbl_title = _ElidedLabel("", self)
        self.lbl_title.setObjectName("musicBarTitle")
        self.lbl_title.setMinimumWidth(110)
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.lbl_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        info.addWidget(self.lbl_title)
        self.lbl_artist = _ElidedLabel("", self)
        self.lbl_artist.setObjectName("musicBarArtist")
        self.lbl_artist.setMinimumWidth(80)
        self.lbl_artist.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.lbl_artist.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        info.addWidget(self.lbl_artist)
        self.lbl_lyric = _ElidedLabel("", self)
        self.lbl_lyric.setObjectName("musicBarLyric")
        self.lbl_lyric.setMinimumWidth(80)
        self.lbl_lyric.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.lbl_lyric.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        info.addWidget(self.lbl_lyric)
        self.lbl_lyric.hide()
        left_lay.addLayout(info, 1)
        lay.addWidget(left, 1)

        center = QWidget(self)
        center.setObjectName("musicBarCenter")
        center.setFixedWidth(420)
        center_lay = QVBoxLayout(center)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(0)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(12)
        controls.addStretch(1)
        self.btn_prev = btn("musicBarBtn", 26, 14, "上一首", "prev")
        self.btn_prev.clicked.connect(self.controller.previous_track)
        controls.addWidget(self.btn_prev)
        self.btn_play = btn("musicBarPlayBtn", 30, 14, "播放", "play")
        self.btn_play.clicked.connect(self.controller.toggle_play)
        controls.addWidget(self.btn_play)
        self.btn_next = btn("musicBarBtn", 26, 14, "下一首", "next")
        self.btn_next.clicked.connect(self.controller.next_track)
        controls.addWidget(self.btn_next)
        controls.addStretch(1)
        center_lay.addLayout(controls)

        prog = QHBoxLayout()
        prog.setContentsMargins(0, 0, 0, 0)
        prog.setSpacing(6)
        self.lbl_now = QLabel("00:00", self)
        self.lbl_now.setObjectName("musicBarTime")
        self.lbl_now.setFixedWidth(30)
        self.lbl_now.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        prog.addWidget(self.lbl_now)
        self.seek = SeekSlider(Qt.Orientation.Horizontal, self)
        self.seek.setObjectName("musicBarSeek")
        self.seek.setRange(0, 0)
        self.seek.setMinimumWidth(160)
        self.seek.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.seek.sliderPressed.connect(self._on_seek_pressed)
        self.seek.sliderMoved.connect(self._on_seek_moved)
        self.seek.sliderReleased.connect(self._on_seek_released)
        prog.addWidget(self.seek, 1)
        self.lbl_total = QLabel("00:00", self)
        self.lbl_total.setObjectName("musicBarTime")
        self.lbl_total.setFixedWidth(30)
        self.lbl_total.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        prog.addWidget(self.lbl_total)
        center_lay.addLayout(prog)
        lay.addWidget(center, 0, Qt.AlignmentFlag.AlignVCenter)

        right = QWidget(self)
        right.setObjectName("musicBarRight")
        right_lay = QHBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(2)
        right_lay.addStretch(1)
        self.btn_mode = btn("musicBarBtn", 26, 14, "播放模式：顺序播放（点击切换）", "order")
        self.btn_mode.clicked.connect(self.controller.cycle_play_mode)
        right_lay.addWidget(self.btn_mode)
        self.btn_favorite = btn("musicBarBtn", 26, 14, "喜爱这首歌 · 加入红心歌单", "heart")
        self.btn_favorite.clicked.connect(self.controller.toggle_current_favorite)
        right_lay.addWidget(self.btn_favorite)
        self.btn_mute = btn("musicBarBtn", 26, 14, "静音 (M)", "volume", checkable=True)
        self.btn_mute.clicked.connect(self.controller.toggle_mute)
        right_lay.addWidget(self.btn_mute)
        self.volume = VolumeSlider(Qt.Orientation.Horizontal, right)
        self.volume.setObjectName("musicBarVolume")
        self.volume.setRange(0, 100)
        self.volume.setValue(self.controller.volume)
        self.volume.setFixedWidth(56)
        self.volume.setToolTip("音量（点击/拖动；↑/↓ ±5%；自动记住上次音量）")
        self.volume.valueChanged.connect(self._on_volume_changed)
        right_lay.addWidget(self.volume)

        self.btn_library = QPushButton(right)
        self.btn_library.setObjectName("musicBarLibraryBtn")
        self.btn_library.setFixedSize(26, 26)
        self.btn_library.setIconSize(QSize(14, 14))
        self.btn_library.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_library.setAutoDefault(False)
        self.btn_library.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_library.setToolTip("展开音乐播放器并打开音乐库")
        self.btn_library.clicked.connect(self.library_requested.emit)
        right_lay.addWidget(self.btn_library)
        lay.addWidget(right, 1)

    def _connect_controller(self) -> None:
        c = self.controller
        c.queue_changed.connect(self._refresh_track)
        c.current_changed.connect(lambda _i: self._refresh_track())
        c.duration_changed.connect(lambda _i, _d: self._refresh_track())
        c.state_changed.connect(self._on_state_changed)
        c.position_changed.connect(self._on_position_changed)
        c.volume_changed.connect(self._sync_volume)
        c.mute_changed.connect(lambda _m: self._refresh_volume())
        c.play_mode_changed.connect(lambda _m: self._refresh_modes())
        c.favorite_changed.connect(lambda _s: self._refresh_favorite())
        c.status_message.connect(self._on_status)

    def set_library_state(self, expanded: bool, on_library_page: bool) -> None:
        if expanded:
            self.btn_library.setToolTip("收起音乐播放器，回到底部栏")
            self.btn_library.setAccessibleName("收起音乐播放器")
        else:
            self.btn_library.setToolTip("展开音乐播放器并打开音乐库（也可从底栏向上拖动）")
            self.btn_library.setAccessibleName("音乐库")

    # ------------------------------------------------------------ theme
    def refresh_theme(self, mode: str) -> None:
        self._theme = mode if mode in THEMES else "light"
        t = tokens(self._theme)
        self.setStyleSheet(build_music_bar_qss(self._theme))
        ink = t["ink_2"]
        accent = t["accent"]
        self.btn_prev.setIcon(player_icon("prev", ink))
        self.btn_next.setIcon(player_icon("next", ink))
        self._refresh_play()
        self._refresh_modes()
        self._refresh_volume()
        self._refresh_favorite()
        self.btn_library.setIcon(player_icon("playlist", accent))
        self._refresh_art()
        self.update()

    def _refresh_art(self) -> None:
        track = self.controller.current_track
        t = tokens(self._theme)
        pix = _cover_pixmap(track, self.root or Path(), t, 40)
        self.art.setPixmap(pix)
        self.art.setText("")
        if track is None:
            self.art.setToolTip("暂无正在播放的歌曲")
        else:
            self.art.setToolTip(f"{track.album} · {track.artist}".strip(" ·"))
        url = _track_cover_url(track)
        self._cover_requested_url = url
        if url and self._cover_cache.cached_pixmap(url).isNull():
            self._cover_cache.request(url)

    def _on_cover_ready(self, url: str) -> None:
        if _track_cover_url(self.controller.current_track) == str(url):
            self._refresh_art()

    # ------------------------------------------------------------ updates
    def _on_status(self, text: str) -> None:
        # 失败/提示信息交给完整面板底部状态行；底栏不另设状态行，保持紧凑。
        return

    def _refresh_track(self) -> None:
        track = self.controller.current_track
        if track is None:
            self._lyrics_key = None
            self._lyrics_lines = []
            self.lbl_lyric.set_full_text("")
            self.lbl_title.set_full_text("未在播放")
            self.lbl_artist.set_full_text("选择歌曲开始播放")
            self.lbl_now.setText("00:00")
            self.lbl_total.setText("00:00")
            self.seek.blockSignals(True)
            self.seek.setRange(0, 0)
            self.seek.setValue(0)
            self.seek.blockSignals(False)
            self.btn_prev.setEnabled(False)
            self.btn_next.setEnabled(False)
            self.btn_play.setEnabled(False)
        else:
            self.lbl_title.set_full_text(track.title)
            self.lbl_artist.set_full_text(f"{track.artist}  ·  {track.album}")
            dur = int(self.controller.duration_ms or track.duration_ms or 0)
            self.lbl_total.setText(_fmt_ms(dur) if dur > 0 else "--:--")
            if not self._seeking:
                self.seek.blockSignals(True)
                self.seek.setRange(0, max(1, dur))
                self.seek.setValue(min(self.controller.position_ms, max(1, dur)))
                self.seek.blockSignals(False)
                self.lbl_now.setText(_fmt_ms(self.controller.position_ms))
            self.btn_play.setEnabled(True)
            self._refresh_transport_enabled()
            self._load_current_lyrics(track)
        self.lbl_title._update_elided()
        self.lbl_artist._update_elided()
        self._refresh_lyric()
        self._refresh_favorite()
        self._refresh_art()

    def _load_current_lyrics(self, track) -> None:
        key = f"{track.asset.get('id')}|{getattr(track, 'path', '')}|{track.title}"
        if key == self._lyrics_key:
            return
        self._lyrics_key = key
        try:
            self._lyrics_lines = load_track_lyrics(track)
        except Exception:
            self._lyrics_lines = []

    def _refresh_lyric(self, pos: int | None = None) -> None:
        track = self.controller.current_track
        if track is None or not self._lyrics_lines:
            self.lbl_lyric.set_full_text("")
            self.lbl_lyric.hide()
            return
        position = int(self.controller.position_ms if pos is None else pos)
        duration = int(self.controller.duration_ms or track.duration_ms or 0)
        line = lyric_at(self._lyrics_lines, position, duration).strip()
        self.lbl_lyric.set_full_text(f"♪  {line}" if line else "")
        self.lbl_lyric.setVisible(bool(line))

    def _refresh_favorite(self) -> None:
        t = tokens(self._theme)
        has_track = self.controller.current_track is not None
        fav = bool(has_track and self.controller.is_current_favorite())
        self.btn_favorite.setEnabled(has_track)
        if fav:
            self.btn_favorite.setIcon(player_icon("heart_filled", t["danger"]))
            tip = "已喜爱 · 点击从红心歌单移除"
        else:
            self.btn_favorite.setIcon(player_icon("heart", t["ink_2"]))
            tip = "喜爱这首歌 · 加入红心歌单"
        self.btn_favorite.setToolTip(tip)
        self.btn_favorite.setAccessibleName(tip)

    def _refresh_transport_enabled(self) -> None:
        self.btn_prev.setEnabled(self.controller.can_go_prev())
        self.btn_next.setEnabled(self.controller.can_go_next())

    def _refresh_play(self) -> None:
        t = tokens(self._theme)
        playing = bool(self.controller.is_playing)
        self.btn_play.setIcon(player_icon("pause" if playing else "play", t["accent_ink"]))
        self.btn_play.setAccessibleName("暂停" if playing else "播放")
        self.btn_play.setToolTip("暂停（空格）" if playing else "播放（空格）")

    def _on_state_changed(self, playing: bool) -> None:
        self._refresh_play()
        self._refresh_transport_enabled()

    def _refresh_modes(self) -> None:
        t = tokens(self._theme)
        mode = self.controller.play_mode
        icon_name = PLAY_MODE_ICONS.get(mode, "order")
        label = PLAY_MODE_LABELS.get(mode, mode)
        color = t["accent"] if mode != PLAY_MODE_ORDER else t["ink_2"]
        self.btn_mode.setIcon(player_icon(icon_name, color))
        self.btn_mode.setToolTip(f"播放模式：{label}（点击切换）")
        self.btn_mode.setAccessibleName(f"播放模式：{label}")
        if hasattr(self, "btn_prev"):
            self._refresh_transport_enabled()

    def _refresh_volume(self) -> None:
        t = tokens(self._theme)
        muted = self.controller.muted
        self.btn_mute.blockSignals(True)
        self.btn_mute.setChecked(muted)
        self.btn_mute.blockSignals(False)
        self.btn_mute.setIcon(player_icon("muted" if muted else "volume", t["accent"] if muted else t["ink_2"]))
        self.btn_mute.setToolTip("取消静音 (M)" if muted else "静音 (M)")
        self.volume.blockSignals(True)
        self.volume.setValue(self.controller.volume)
        self.volume.blockSignals(False)

    def _sync_volume(self, value: int) -> None:
        self.volume.blockSignals(True)
        self.volume.setValue(int(value))
        self.volume.blockSignals(False)

    def _on_volume_changed(self, value: int) -> None:
        self.controller.set_volume(int(value))

    # ------------------------------------------------------------ seeking
    def _on_seek_pressed(self) -> None:
        self._seeking = True

    def _on_seek_moved(self, value: int) -> None:
        self.lbl_now.setText(_fmt_ms(value))

    def _on_seek_released(self) -> None:
        self._seeking = False
        self.controller.seek_to(self.seek.value())

    def _on_position_changed(self, pos: int, dur: int) -> None:
        if dur > 0:
            self.lbl_total.setText(_fmt_ms(dur))
            if self.seek.maximum() != dur:
                self.seek.blockSignals(True)
                self.seek.setRange(0, int(dur))
                self.seek.blockSignals(False)
        if not self._seeking:
            self.seek.blockSignals(True)
            self.seek.setValue(max(0, min(int(pos), self.seek.maximum())))
            self.seek.blockSignals(False)
            self.lbl_now.setText(_fmt_ms(pos))
        self._refresh_transport_enabled()
        self._refresh_lyric(pos)

    # ------------------------------------------------------------ expanded state / drag
    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.set_library_state(self._expanded, True)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin_y = float(event.globalPosition().y())
            self._drag_triggered = False
            self.setFocus()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_origin_y is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if self._drag_origin_y - float(event.globalPosition().y()) > 28 and not self._drag_triggered:
                self._drag_triggered = True
                if not self._expanded:
                    self.expand_requested.emit()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_origin_y = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._expanded:
                self.expand_requested.emit()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if event.angleDelta().y() > 0 and not self._expanded:
            self.expand_requested.emit()
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if _handle_media_key(self, event, self.controller):
            return
        super().keyPressEvent(event)


# =========================================================================== expanded overlay
class _ToastNotice(QLabel):
    """不抢焦点、不拦截鼠标、无声音的半透明淡入淡出提示。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("musicToastNotice")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(False)
        self.setStyleSheet(
            "QLabel#musicToastNotice { background-color: rgba(16, 20, 29, 218); "
            "color: #F7FAFF; border: 1px solid rgba(255, 255, 255, 38); "
            "border-radius: 12px; padding: 9px 18px; font-size: 13px; font-weight: 600; }"
        )
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.finished.connect(self._on_anim_finished)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fade_out)
        self._fading_out = False
        self.hide()

    def show_message(self, text: str, *, hold_ms: int = 2300) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self._anim.stop()
        self._timer.stop()
        self._fading_out = False
        self.setText(text)
        self.setToolTip(text)
        max_width = max(240, parent.width() - 80)
        self.setMaximumWidth(max_width)
        self.adjustSize()
        width = min(max(260, self.sizeHint().width() + 20), max_width)
        height = max(42, min(76, self.sizeHint().height() + 4))
        self.resize(width, height)
        x = max(20, (parent.width() - width) // 2)
        y = max(72, parent.height() - 148)
        self.move(x, y)
        self.raise_()
        self.show()
        self._effect.setOpacity(0.0)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(0.90)
        self._anim.start()
        self._timer.start(max(300, int(hold_ms)))

    def _fade_out(self) -> None:
        self._anim.stop()
        self._fading_out = True
        self._anim.setDuration(520)
        self._anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(0.0)
        self._anim.start()

    def _on_anim_finished(self) -> None:
        if self._fading_out and self._effect.opacity() <= 0.01:
            self.hide()
            self._fading_out = False


class MusicOverlay(ContourBackground):
    """覆盖主窗口内容区的完整音乐播放器（正在播放/详情/队列、音乐库、均衡器）。"""

    collapse_requested = Signal()
    page_changed = Signal(int)
    library_changed = Signal()

    PAGE_NOW = 0
    PAGE_LIBRARY = 1
    PAGE_PLAYLISTS = 2
    PAGE_ONLINE = 3
    PAGE_EQ = 4

    def __init__(
        self,
        controller: MusicPlaybackController,
        catalog: Catalog,
        vault_root: str | Path,
        theme: str = "light",
        parent=None,
    ):
        self._theme = theme if theme in THEMES else "light"
        super().__init__(parent, mode=self._theme)
        self.controller = controller
        self.catalog = catalog
        self.root = Path(vault_root)
        self.playlist_store = self.controller.playlist_store
        self._cover_cache = _CoverCache(self)
        self._cover_cache.ready.connect(self._on_cover_ready)
        self._current_playlist_id: str | None = None
        self._name_edit_playlist_id: str | None = None
        self._playlist_tracks: list[MusicTrack] = []
        self._tracks_by_asset_id: dict[int, MusicTrack] = {}
        self._playlist_menu: QMenu | None = None
        self._playlist_sort_desc = False
        self._library_sort_key = (
            controller.prefs.music_library_sort
            if controller.prefs.music_library_sort in MUSIC_LIBRARY_SORTS else "default"
        )
        self._library_sort_desc = bool(controller.prefs.music_library_sort_desc)
        self._playlists_sidebar_expanded = bool(controller.prefs.music_playlists_sidebar_expanded)
        self._page = self.PAGE_NOW
        self._seeking = False
        self._eq_syncing = False
        self._library_tracks: list[MusicTrack] = []
        self._filtered_tracks: list[MusicTrack] = []
        self._library_loaded = False
        self._queue_tracks: list[MusicTrack] = []
        self.setObjectName("musicOverlay")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(0, 0)
        self._build_ui()
        self._connect_controller()
        self._sync_library_sort_controls()
        self.refresh_theme(self._theme)
        self._refresh_now()
        self._refresh_queue_table()
        self._refresh_favorite()
        self._sync_eq_controls()
        self._refresh_eq_capability()
        self._refresh_playlist_list()

    def _refresh_favorite(self) -> None:
        t = tokens(self._theme)
        has_track = self.controller.current_track is not None
        fav = bool(has_track and self.controller.is_current_favorite())
        self.btn_favorite.setEnabled(has_track)
        if fav:
            self.btn_favorite.setIcon(player_icon("heart_filled", t["danger"]))
            tip = "已喜爱 · 点击从红心歌单移除"
        else:
            self.btn_favorite.setIcon(player_icon("heart", t["ink_2"]))
            tip = "喜爱这首歌 · 加入红心歌单"
        self.btn_favorite.setToolTip(tip)
        self.btn_favorite.setAccessibleName(tip)

    def _on_playlists_changed(self) -> None:
        self._online_local_cache = None
        self._refresh_playlist_list(select_id=self._current_playlist_id)
        self._refresh_favorite()

    # ------------------------------------------------------------ sidebar playlists fold
    def _playlists_sidebar_height(self) -> int:
        n = max(1, self.playlist_list.count())
        return max(34, min(154, 8 + n * 29))

    def _update_playlists_sidebar_toggle(self) -> None:
        if not hasattr(self, "btn_playlists_toggle"):
            return
        t = tokens(self._theme)
        expanded = bool(self._playlists_sidebar_expanded)
        self.btn_playlists_toggle.setIcon(player_icon("chevron_down" if expanded else "chevron_up", t["ink_2"]))
        tip = "收起我的歌单列表" if expanded else "展开我的歌单列表"
        self.btn_playlists_toggle.setToolTip(tip)
        self.btn_playlists_toggle.setAccessibleName(tip)

    def _apply_playlists_sidebar_visibility(self) -> None:
        expanded = bool(self._playlists_sidebar_expanded)
        self.playlist_list.setFixedHeight(self._playlists_sidebar_height())
        self.playlist_list.setVisible(expanded)
        self._update_playlists_sidebar_toggle()

    def _toggle_playlists_sidebar(self) -> None:
        self._playlists_sidebar_expanded = not self._playlists_sidebar_expanded
        self.controller.set_playlists_sidebar_expanded(self._playlists_sidebar_expanded)
        self._apply_playlists_sidebar_visibility()
        self._on_status("已展开我的歌单列表" if self._playlists_sidebar_expanded else "已收起我的歌单列表")

    # ------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 14)
        root.setSpacing(16)

        # ---------- sidebar
        side = QFrame(self)
        side.setObjectName("musicOverlaySide")
        side.setFixedWidth(208)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(14, 16, 14, 14)
        sl.setSpacing(6)
        brand = QLabel("♪  MUSIC CENTER", side)
        brand.setObjectName("musicOverlayBrand")
        sl.addWidget(brand)
        subtitle = QLabel("本地音乐 · 播放中心", side)
        subtitle.setObjectName("musicOverlaySub")
        sl.addWidget(subtitle)
        sl.addSpacing(10)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: list[QPushButton] = []

        def _nav_button(text: str, parent_widget) -> QPushButton:
            b = QPushButton(text, parent_widget)
            b.setObjectName("musicOverlayNav")
            b.setCheckable(True)
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            return b

        for idx, (key, text) in enumerate((("now", "正在播放"), ("library", "音乐库"), ("playlists", "我的歌单"), ("online", "在线音乐"), ("eq", "均衡器"))):
            if key == "playlists":
                # 我的歌单：导航项右侧小箭头收纳/展开用户歌单，放在原导航内（不再另起歌单侧栏框）
                row = QWidget(side)
                row.setObjectName("musicSidePlaylistRow")
                rl = QHBoxLayout(row)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.setSpacing(2)
                b = _nav_button(text, row)
                b.clicked.connect(lambda _checked=False, k=key: self.show_page(k))
                self._nav_group.addButton(b, idx)
                self._nav_buttons.append(b)
                self.btn_playlists_toggle = QPushButton(row)
                self.btn_playlists_toggle.setObjectName("musicOverlayNavArrow")
                self.btn_playlists_toggle.setFixedSize(30, 30)
                self.btn_playlists_toggle.setIconSize(QSize(13, 13))
                self.btn_playlists_toggle.setAutoDefault(False)
                self.btn_playlists_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                self.btn_playlists_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
                self.btn_playlists_toggle.clicked.connect(self._toggle_playlists_sidebar)
                rl.addWidget(b, 1)
                rl.addWidget(self.btn_playlists_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
                sl.addWidget(row)
                self.playlist_list = QListWidget(side)
                self.playlist_list.setObjectName("musicPlaylistList")
                self.playlist_list.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
                self.playlist_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                self.playlist_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self.playlist_list.setFixedHeight(36)
                self.playlist_list.setToolTip("点击歌单查看详情；用「我的歌单」右侧箭头收起/展开")
                self.playlist_list.currentRowChanged.connect(self._on_playlist_selected)
                self.playlist_list.itemClicked.connect(self._on_playlist_item_clicked)
                sl.addWidget(self.playlist_list)
            else:
                b = _nav_button(text, side)
                b.clicked.connect(lambda _checked=False, k=key: self.show_page(k))
                self._nav_group.addButton(b, idx)
                self._nav_buttons.append(b)
                sl.addWidget(b)
        self._nav_buttons[self.PAGE_NOW].setChecked(True)
        sl.addSpacing(8)

        sep = QFrame(side)
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("background: transparent; border: none; border-top: 1px solid rgba(128,128,128,0.25);")
        sl.addWidget(sep)
        self.lbl_library_stats = QLabel("音乐库：尚未扫描", side)
        self.lbl_library_stats.setObjectName("musicOverlaySub")
        self.lbl_library_stats.setWordWrap(True)
        sl.addWidget(self.lbl_library_stats)
        self.lbl_eq_badge = QLabel("均衡器：关闭", side)
        self.lbl_eq_badge.setObjectName("musicOverlaySub")
        sl.addWidget(self.lbl_eq_badge)

        sl.addStretch(1)
        root.addWidget(side)

        # ---------- right stack
        right = QVBoxLayout()
        right.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.lbl_page_title = QLabel("正在播放", self)
        self.lbl_page_title.setObjectName("musicOverlayPageTitle")
        head.addWidget(self.lbl_page_title)
        head.addStretch(1)
        self.lbl_status = QLabel("", self)
        self.lbl_status.setObjectName("musicOverlayStatus")
        head.addWidget(self.lbl_status)
        self.btn_collapse = QPushButton("收起", self)
        self.btn_collapse.setObjectName("musicOverlayGhostBtn")
        self.btn_collapse.setAutoDefault(False)
        self.btn_collapse.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_collapse.clicked.connect(self.collapse_requested.emit)
        # 0.54.2：底栏「音乐库」按钮已是唯一展开/收起入口；右上角「收起」隐藏（保留对象兼容旧调用）。
        self.btn_collapse.hide()
        right.addLayout(head)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("musicOverlayStack")
        self.stack.addWidget(self._build_now_page())
        self.stack.addWidget(self._build_library_page())
        self.stack.addWidget(self._build_playlists_page())
        self.online_page = OnlineMusicPage(self.controller, self.catalog, self.root, self._theme, parent=self)
        self.online_page.library_changed.connect(self._on_online_library_changed)
        self.online_page.download_finished.connect(self._on_online_download_finished)
        self.stack.addWidget(self.online_page)
        self.stack.addWidget(self._build_eq_page())
        right.addWidget(self.stack, 1)
        root.addLayout(right, 1)

    def _build_now_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("musicNowPage")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        hero = QFrame(page)
        hero.setObjectName("musicNowHero")
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(18, 16, 18, 16)
        hl.setSpacing(18)
        self.cover_label = QLabel(hero)
        self.cover_label.setFixedSize(184, 184)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(self.cover_label, 0, Qt.AlignmentFlag.AlignTop)

        right = QVBoxLayout()
        right.setSpacing(3)
        self.lbl_eyebrow = QLabel("NOW PLAYING", hero)
        self.lbl_eyebrow.setObjectName("musicOverlayEyebrow")
        right.addWidget(self.lbl_eyebrow)
        self.lbl_title = _ElidedLabel("未在播放", hero)
        self.lbl_title.setObjectName("musicOverlayTitle")
        self.lbl_title.setMinimumHeight(34)
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        right.addWidget(self.lbl_title)
        self.lbl_artist = _ElidedLabel("", hero)
        self.lbl_artist.setObjectName("musicOverlayArtist")
        self.lbl_artist.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        right.addWidget(self.lbl_artist)
        self.lbl_album = _ElidedLabel("", hero)
        self.lbl_album.setObjectName("musicOverlayAlbum")
        self.lbl_album.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        right.addWidget(self.lbl_album)
        right.addSpacing(4)

        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.chip_format = QLabel("—", hero)
        self.chip_format.setObjectName("musicMetaChip")
        self.chip_duration = QLabel("—", hero)
        self.chip_duration.setObjectName("musicMetaChip")
        self.chip_size = QLabel("—", hero)
        self.chip_size.setObjectName("musicMetaChip")
        self.chip_track = QLabel("—", hero)
        self.chip_track.setObjectName("musicMetaChip")
        for c in (self.chip_format, self.chip_duration, self.chip_size, self.chip_track):
            chips.addWidget(c)
        chips.addStretch(1)
        right.addLayout(chips)
        self.lbl_path = _ElidedLabel("", hero)
        self.lbl_path.setObjectName("musicOverlayPath")
        self.lbl_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        right.addWidget(self.lbl_path)
        right.addSpacing(4)

        seek_row = QHBoxLayout()
        seek_row.setSpacing(7)
        self.lbl_now = QLabel("00:00", hero)
        self.lbl_now.setObjectName("musicOverlayTime")
        self.lbl_now.setFixedWidth(40)
        self.lbl_now.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        seek_row.addWidget(self.lbl_now)
        self.seek = SeekSlider(Qt.Orientation.Horizontal, hero)
        self.seek.setObjectName("musicOverlaySeek")
        self.seek.setRange(0, 0)
        self.seek.sliderPressed.connect(self._on_seek_pressed)
        self.seek.sliderMoved.connect(self._on_seek_moved)
        self.seek.sliderReleased.connect(self._on_seek_released)
        seek_row.addWidget(self.seek, 1)
        self.lbl_total = QLabel("00:00", hero)
        self.lbl_total.setObjectName("musicOverlayTime")
        self.lbl_total.setFixedWidth(40)
        seek_row.addWidget(self.lbl_total)
        right.addLayout(seek_row)
        right.addSpacing(2)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(7)

        def tbtn(obj: str, size: int, icon_size: int, tip: str, name: str, checkable: bool = False):
            b = QPushButton(hero)
            b.setObjectName(obj)
            b.setFixedSize(size, size)
            b.setIconSize(QSize(icon_size, icon_size))
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setCheckable(checkable)
            b.setProperty("iconName", name)
            return b

        self.btn_prev = tbtn("musicOverlayTransport", 36, 17, "上一首（PgUp）", "prev")
        self.btn_prev.clicked.connect(self.controller.previous_track)
        ctrl.addWidget(self.btn_prev)
        self.btn_play = tbtn("musicOverlayPlayBtn", 46, 21, "播放（空格）", "play")
        self.btn_play.clicked.connect(self.controller.toggle_play)
        ctrl.addWidget(self.btn_play)
        self.btn_next = tbtn("musicOverlayTransport", 36, 17, "下一首（PgDn）", "next")
        self.btn_next.clicked.connect(self.controller.next_track)
        ctrl.addWidget(self.btn_next)
        self.btn_mode = tbtn("musicOverlayTransport", 38, 19, "播放模式：顺序播放（点击切换）", "order")
        self.btn_mode.clicked.connect(self.controller.cycle_play_mode)
        ctrl.addWidget(self.btn_mode)
        self.btn_favorite = tbtn("musicOverlayTransport", 38, 19, "喜爱这首歌 · 加入红心歌单", "heart")
        self.btn_favorite.clicked.connect(self.controller.toggle_current_favorite)
        ctrl.addWidget(self.btn_favorite)
        self.btn_eq_shortcut = QPushButton("均衡器", hero)
        self.btn_eq_shortcut.setObjectName("musicOverlayGhostBtn")
        self.btn_eq_shortcut.setIconSize(QSize(13, 13))
        self.btn_eq_shortcut.setAutoDefault(False)
        self.btn_eq_shortcut.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_eq_shortcut.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_eq_shortcut.clicked.connect(lambda: self.show_page("eq"))
        ctrl.addWidget(self.btn_eq_shortcut)
        ctrl.addStretch(1)
        self.btn_mute = tbtn("musicOverlayTransport", 32, 16, "静音（M）", "volume", True)
        self.btn_mute.clicked.connect(self.controller.toggle_mute)
        ctrl.addWidget(self.btn_mute)
        self.volume = VolumeSlider(Qt.Orientation.Horizontal, hero)
        self.volume.setObjectName("musicOverlayVolume")
        self.volume.setRange(0, 100)
        self.volume.setValue(self.controller.volume)
        self.volume.setFixedWidth(100)
        self.volume.setToolTip("音量（↑/↓ ±5%；自动记住上次音量）")
        self.volume.valueChanged.connect(self._on_volume_changed)
        ctrl.addWidget(self.volume)
        right.addLayout(ctrl)
        hl.addLayout(right, 1)
        lay.addWidget(hero)

        qhead = QHBoxLayout()
        qhead.setSpacing(8)
        self.lbl_queue_title = QLabel("播放队列", page)
        self.lbl_queue_title.setObjectName("musicOverlaySection")
        qhead.addWidget(self.lbl_queue_title)
        self.lbl_queue_count = QLabel("", page)
        self.lbl_queue_count.setObjectName("musicOverlayHint")
        qhead.addWidget(self.lbl_queue_count)
        qhead.addStretch(1)
        lay.addLayout(qhead)

        self.queue_stack = QStackedWidget(page)
        self.queue_stack.setObjectName("musicQueueStack")
        self.queue_table = QTableWidget(0, 6, page)
        self.queue_table.setObjectName("musicQueueTable")
        self.queue_table.setHorizontalHeaderLabels(["#", "标题", "艺术家", "专辑", "时长", "格式"])
        self._setup_table(self.queue_table, stretch_col=1, widths={0: 40, 2: 140, 3: 150, 4: 58, 5: 54})
        self.queue_table.cellDoubleClicked.connect(self._on_queue_double_clicked)
        self.queue_stack.addWidget(self.queue_table)
        self.queue_empty = QLabel("播放队列为空 · 去「音乐库」选一首歌开始播放吧", page)
        self.queue_empty.setObjectName("musicOverlayEmpty")
        self.queue_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.queue_stack.addWidget(self.queue_empty)
        lay.addWidget(self.queue_stack, 1)
        return page

    def _setup_table(self, table: QTableWidget, *, stretch_col: int, widths: dict[int, int]) -> None:
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(36)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        hh = table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for c in range(table.columnCount()):
            if c == stretch_col:
                hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch)
            else:
                hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
                table.setColumnWidth(c, widths.get(c, 80))

    def _build_library_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("musicLibraryPage")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.lbl_library_count = QLabel("音乐库", page)
        self.lbl_library_count.setObjectName("musicOverlaySection")
        head.addWidget(self.lbl_library_count)
        head.addStretch(1)
        self.library_sort_combo = QComboBox(page)
        self.library_sort_combo.setObjectName("musicLibrarySort")
        self.library_sort_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.library_sort_combo.setToolTip("排序方式")
        for key, label in (("default", "默认顺序"), ("title", "标题"), ("artist", "艺术家"), ("album", "专辑"), ("duration", "时长"), ("format", "格式")):
            self.library_sort_combo.addItem(label, key)
        self.library_sort_combo.currentIndexChanged.connect(self._on_library_sort_changed)
        head.addWidget(self.library_sort_combo)
        self.btn_library_sort_order = QPushButton("↑", page)
        self.btn_library_sort_order.setObjectName("musicOverlayGhostBtn")
        self.btn_library_sort_order.setFixedWidth(30)
        self.btn_library_sort_order.setToolTip("切换升降序")
        self.btn_library_sort_order.setAutoDefault(False)
        self.btn_library_sort_order.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_library_sort_order.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_library_sort_order.clicked.connect(self._toggle_library_sort_order)
        head.addWidget(self.btn_library_sort_order)
        self.library_search = QLineEdit(page)
        self.library_search.setObjectName("musicLibrarySearch")
        self.library_search.setPlaceholderText("搜索歌曲、艺术家…")
        self.library_search.setToolTip("搜索歌曲")
        self.library_search.setClearButtonEnabled(True)
        self.library_search.setMinimumWidth(160)
        self.library_search.textChanged.connect(self._apply_library_filter)
        head.addWidget(self.library_search)
        self.btn_add_to_playlist = QPushButton("添加到歌单", page)
        self.btn_add_to_playlist.setObjectName("musicOverlayGhostBtn")
        self.btn_add_to_playlist.setIconSize(QSize(13, 13))
        self.btn_add_to_playlist.setAutoDefault(False)
        self.btn_add_to_playlist.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_add_to_playlist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_to_playlist.setToolTip("添加到歌单")
        self.btn_add_to_playlist.clicked.connect(self._on_library_add_to_playlist_clicked)
        head.addWidget(self.btn_add_to_playlist)
        self.btn_refresh_library = QPushButton("刷新", page)
        self.btn_refresh_library.setObjectName("musicOverlayGhostBtn")
        self.btn_refresh_library.setAutoDefault(False)
        self.btn_refresh_library.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_refresh_library.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh_library.setToolTip("刷新")
        self.btn_refresh_library.clicked.connect(self.reload_library)
        head.addWidget(self.btn_refresh_library)
        lay.addLayout(head)
        self.library_stack = QStackedWidget(page)
        self.library_stack.setObjectName("musicLibraryStack")
        self.library_table = QTableWidget(0, 6, page)
        self.library_table.setObjectName("musicLibraryTable")
        self.library_table.setHorizontalHeaderLabels(["标题", "艺术家", "专辑", "时长", "格式", "来源"])
        self._setup_table(self.library_table, stretch_col=0, widths={1: 140, 2: 150, 3: 58, 4: 54, 5: 135})
        self.library_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.library_table.cellDoubleClicked.connect(self._on_library_double_clicked)
        self.library_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.library_table.customContextMenuRequested.connect(self._on_library_context_menu)
        self.library_stack.addWidget(self.library_table)
        self.library_empty = QLabel("还没有歌曲", page)
        self.library_empty.setObjectName("musicOverlayEmpty")
        self.library_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.library_stack.addWidget(self.library_empty)
        lay.addWidget(self.library_stack, 1)
        return page

    def _build_playlists_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("musicPlaylistsPage")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.lbl_my_playlists = QLabel("我的歌单", page)
        self.lbl_my_playlists.setObjectName("musicOverlaySection")
        head.addWidget(self.lbl_my_playlists)
        self.lbl_playlist_count = QLabel("", page)
        self.lbl_playlist_count.setObjectName("musicOverlayHint")
        head.addWidget(self.lbl_playlist_count)
        head.addStretch(1)
        self.btn_new_playlist = QPushButton("+ 新建歌单", page)
        self.btn_new_playlist.setObjectName("musicOverlayGhostBtn")
        self.btn_new_playlist.setAutoDefault(False)
        self.btn_new_playlist.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_new_playlist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_new_playlist.clicked.connect(self._on_new_playlist)
        head.addWidget(self.btn_new_playlist)
        lay.addLayout(head)
        right = QVBoxLayout()
        right.setSpacing(7)
        name_row = QHBoxLayout()
        name_row.setSpacing(7)
        lbl_name = QLabel("歌单名称", page)
        lbl_name.setObjectName("musicOverlayHint")
        name_row.addWidget(lbl_name)
        self.playlist_name_edit = QLineEdit(page)
        self.playlist_name_edit.setObjectName("musicPlaylistNameEdit")
        self.playlist_name_edit.setPlaceholderText("输入歌单名称后回车或移开焦点保存")
        self.playlist_name_edit.setMaxLength(60)
        self.playlist_name_edit.editingFinished.connect(self._on_playlist_name_edited)
        name_row.addWidget(self.playlist_name_edit, 1)
        self.lbl_playlist_detail_meta = QLabel("", page)
        self.lbl_playlist_detail_meta.setObjectName("musicOverlayHint")
        name_row.addWidget(self.lbl_playlist_detail_meta)
        right.addLayout(name_row)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions2 = QHBoxLayout()
        actions2.setSpacing(6)

        def pbtn(text: str, tip: str, slot, obj: str = "musicOverlayGhostBtn", layout=None):
            b = QPushButton(text, page)
            b.setObjectName(obj)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(slot)
            (layout or actions).addWidget(b)
            return b

        self.lbl_playlist_hint = QLabel("右键曲目：播放 / 添加歌曲 / 移除 · 拖动行可调整顺序", page)
        self.lbl_playlist_hint.setObjectName("musicOverlayHint")
        actions.addWidget(self.lbl_playlist_hint)
        actions.addStretch(1)
        self.btn_refresh_online_playlist = QPushButton("刷新/更新", page)
        self.btn_refresh_online_playlist.setObjectName("musicOverlayGhostBtn")
        self.btn_refresh_online_playlist.setToolTip("从来源平台重新读取歌单曲目，同步新增/移除/顺序并保留已下载标记")
        self.btn_refresh_online_playlist.setAutoDefault(False)
        self.btn_refresh_online_playlist.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_refresh_online_playlist.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh_online_playlist.clicked.connect(self._on_refresh_online_playlist)
        self.btn_refresh_online_playlist.setVisible(False)
        actions.addWidget(self.btn_refresh_online_playlist)
        self.btn_delete_playlist = pbtn("删除歌单", "删除歌单", self._on_delete_playlist, "musicOverlayDangerBtn")
        right.addLayout(actions)

        # 兼容旧调用方的隐藏按钮：功能已迁移到右键菜单/拖拽，界面上不再占位置。
        def hbtn(text: str, tip: str, slot):
            b = QPushButton(text, page)
            b.setObjectName("musicOverlayGhostBtn")
            b.setToolTip(tip)
            b.setAutoDefault(False)
            b.clicked.connect(slot)
            b.setVisible(False)
            return b

        self.btn_play_playlist = hbtn("▶ 播放全部", "播放歌单（也见右键菜单）", self._on_play_playlist)
        self.btn_add_songs = hbtn("添加歌曲", "添加歌曲（也见右键菜单）", self._on_add_songs_to_current_playlist)
        self.btn_add_current = hbtn("添加当前播放", "添加当前歌曲（也见右键菜单）", self._on_add_current_to_playlist)
        self.btn_playlist_up = hbtn("上移", "上移（拖拽替代）", lambda: self._move_selected_playlist_track(-1))
        self.btn_playlist_down = hbtn("下移", "下移（拖拽替代）", lambda: self._move_selected_playlist_track(1))
        self.btn_playlist_remove = hbtn("移除", "从歌单移除（也见右键菜单）", self._on_remove_selected_playlist_track)
        actions2.addStretch(1)
        lbl_sort = QLabel("排序", page)
        lbl_sort.setObjectName("musicOverlayHint")
        actions2.addWidget(lbl_sort)
        self.playlist_sort_combo = QComboBox(page)
        self.playlist_sort_combo.setObjectName("musicPlaylistSort")
        self.playlist_sort_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.playlist_sort_combo.setFixedWidth(108)
        self.playlist_sort_combo.setToolTip("排序并保存")
        for key, label in (("custom", "排序方式…"), ("title", "标题"), ("artist", "艺术家"), ("album", "专辑"), ("duration", "时长"), ("format", "格式")):
            self.playlist_sort_combo.addItem(label, key)
        self.playlist_sort_combo.currentIndexChanged.connect(self._on_playlist_sort_changed)
        actions2.addWidget(self.playlist_sort_combo)
        self.btn_playlist_sort_order = QPushButton("↑", page)
        self.btn_playlist_sort_order.setObjectName("musicOverlayGhostBtn")
        self.btn_playlist_sort_order.setFixedWidth(30)
        self.btn_playlist_sort_order.setAutoDefault(False)
        self.btn_playlist_sort_order.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_playlist_sort_order.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_playlist_sort_order.setToolTip("升序排序，点击切换降序")
        self.btn_playlist_sort_order.clicked.connect(self._toggle_playlist_sort_order)
        actions2.addWidget(self.btn_playlist_sort_order)
        right.addLayout(actions2)

        self.playlist_stack = QStackedWidget(page)
        self.playlist_stack.setObjectName("musicPlaylistStack")
        self.playlist_table = PlaylistTrackTable(0, 7, page)
        self.playlist_table.setObjectName("musicPlaylistTable")
        self.playlist_table.setHorizontalHeaderLabels(["#", "标题", "艺术家", "专辑", "时长", "格式", "状态"])
        self._setup_table(self.playlist_table, stretch_col=1, widths={0: 40, 2: 130, 3: 138, 4: 58, 5: 54, 6: 104})
        self.playlist_table.cellDoubleClicked.connect(self._on_playlist_track_double_clicked)
        self.playlist_table.itemSelectionChanged.connect(self._update_playlist_actions)
        self.playlist_table.rows_reordered.connect(self._on_playlist_rows_reordered)
        self.playlist_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.playlist_table.customContextMenuRequested.connect(self._on_playlist_context_menu)
        self.playlist_stack.addWidget(self.playlist_table)
        self.playlist_empty = QLabel("还没有歌单", page)
        self.playlist_empty.setObjectName("musicOverlayEmpty")
        self.playlist_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.playlist_empty.setWordWrap(True)
        self.playlist_stack.addWidget(self.playlist_empty)
        right.addWidget(self.playlist_stack, 1)
        lay.addLayout(right, 1)
        return page

    def _build_eq_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("musicEqPage")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.btn_eq_toggle = QPushButton("均衡器：关闭", page)
        self.btn_eq_toggle.setObjectName("musicEqToggle")
        self.btn_eq_toggle.setCheckable(True)
        self.btn_eq_toggle.setAutoDefault(False)
        self.btn_eq_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_eq_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_eq_toggle.clicked.connect(self._on_eq_toggle_clicked)
        head.addWidget(self.btn_eq_toggle)
        lbl_preset = QLabel("预设", page)
        lbl_preset.setObjectName("musicOverlayHint")
        head.addWidget(lbl_preset)
        self.eq_preset = QComboBox(page)
        self.eq_preset.setObjectName("musicEqPreset")
        self.eq_preset.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for key in EQ_PRESET_KEYS:
            self.eq_preset.addItem(EQ_PRESET_LABELS.get(key, key), key)
        self.eq_preset.currentIndexChanged.connect(self._on_eq_preset_changed)
        head.addWidget(self.eq_preset)
        head.addStretch(1)
        self.btn_eq_reset = QPushButton("重置平直", page)
        self.btn_eq_reset.setObjectName("musicOverlayGhostBtn")
        self.btn_eq_reset.setAutoDefault(False)
        self.btn_eq_reset.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_eq_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_eq_reset.clicked.connect(self._on_eq_reset)
        head.addWidget(self.btn_eq_reset)
        lay.addLayout(head)

        self.lbl_eq_warning = QLabel("", page)
        self.lbl_eq_warning.setObjectName("musicEqWarning")
        self.lbl_eq_warning.setVisible(False)
        lay.addWidget(self.lbl_eq_warning)

        panel = QFrame(page)
        panel.setObjectName("musicEqPanel")
        pl = QHBoxLayout(panel)
        pl.setContentsMargins(18, 14, 18, 12)
        pl.setSpacing(8)
        self.eq_sliders: list[QSlider] = []
        self.eq_value_labels: list[QLabel] = []
        self.eq_freq_labels: list[QLabel] = []
        for freq in EQ_FREQUENCIES:
            col = QVBoxLayout()
            col.setSpacing(4)
            val = QLabel("0.0", panel)
            val.setObjectName("musicEqValue")
            val.setAlignment(Qt.AlignmentFlag.AlignCenter)
            col.addWidget(val)
            sl = QSlider(Qt.Orientation.Vertical, panel)
            sl.setObjectName("musicEqSlider")
            sl.setRange(int(EQ_MIN_DB), int(EQ_MAX_DB))
            sl.setSingleStep(1)
            sl.setPageStep(2)
            sl.setValue(0)
            sl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            sl.setToolTip(f"{freq} Hz：0.0 dB")
            sl.valueChanged.connect(lambda v, i=len(self.eq_sliders): self._on_eq_slider_changed(i, v))
            sl.sliderReleased.connect(self._on_eq_slider_released)
            col.addWidget(sl, 1, Qt.AlignmentFlag.AlignHCenter)
            freq_lbl = QLabel(f"{freq // 1000}K" if freq >= 1000 else str(freq), panel)
            freq_lbl.setObjectName("musicEqFreq")
            freq_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            col.addWidget(freq_lbl)
            pl.addLayout(col, 1)
            self.eq_sliders.append(sl)
            self.eq_value_labels.append(val)
            self.eq_freq_labels.append(freq_lbl)
        lay.addWidget(panel, 1)

        return page

    # ------------------------------------------------------------ controller wiring
    def _connect_controller(self) -> None:
        c = self.controller
        c.queue_changed.connect(self._on_queue_changed)
        c.current_changed.connect(lambda _i: self._on_current_changed())
        c.duration_changed.connect(self._on_duration_changed)
        c.state_changed.connect(self._on_state_changed)
        c.position_changed.connect(self._on_position_changed)
        c.volume_changed.connect(self._sync_volume)
        c.mute_changed.connect(lambda _m: self._refresh_volume())
        c.play_mode_changed.connect(lambda _m: self._refresh_modes())
        c.favorite_changed.connect(lambda _s: self._refresh_favorite())
        c.playlists_changed.connect(self._on_playlists_changed)
        c.equalizer_changed.connect(self._on_equalizer_changed)
        c.status_message.connect(self._on_status)
        c.online_play_failed.connect(self._on_online_play_failed)
        c.prefs_changed.connect(lambda _p: self._refresh_eq_capability())

    def _on_status(self, text: str) -> None:
        self.lbl_status.setText(text)
        self._refresh_eq_capability()

    def _on_online_play_failed(self, title: str, reason: str) -> None:
        """在线曲无法解析时用无阻塞淡出提示告知；当前队列/在播歌曲由控制器保持不变。"""
        text = f"无法播放「{title}」：{reason}"
        if len(text) > 110:
            text = text[:108] + "…"
        self._show_playback_toast(text)

    def _show_playback_toast(self, text: str, *, hold_ms: int = 2300) -> None:
        host = self.window()
        toast = getattr(self, "_playback_toast", None)
        try:
            if toast is None or toast.parentWidget() is not host:
                toast = _ToastNotice(host)
                self._playback_toast = toast
            toast.show_message(str(text or ""), hold_ms=hold_ms)
        except RuntimeError:
            toast = _ToastNotice(host)
            self._playback_toast = toast
            toast.show_message(str(text or ""), hold_ms=hold_ms)

    # ------------------------------------------------------------ theme
    def refresh_theme(self, mode: str) -> None:
        self._theme = mode if mode in THEMES else "light"
        self.set_mode(self._theme)
        t = tokens(self._theme)
        self.setStyleSheet(build_music_overlay_qss(self._theme))
        self.eq_preset.view().setStyleSheet(_combo_view_qss(self._theme))
        self.library_sort_combo.view().setStyleSheet(_combo_view_qss(self._theme))
        self.playlist_sort_combo.view().setStyleSheet(_combo_view_qss(self._theme))
        ink = t["ink_2"]
        accent = t["accent"]
        self.btn_prev.setIcon(player_icon("prev", ink))
        self.btn_next.setIcon(player_icon("next", ink))
        self.btn_play.setIcon(player_icon("pause" if self.controller.is_playing else "play", t["accent_ink"]))
        self._sync_modes_buttons()
        self._refresh_favorite()
        self._update_playlists_sidebar_toggle()
        self.btn_mute.setIcon(player_icon("muted" if self.controller.muted else "volume", accent if self.controller.muted else ink))
        self.btn_eq_shortcut.setIcon(player_icon("equalizer", ink))
        self.btn_collapse.setIcon(player_icon("chevron_down", ink))
        if hasattr(self, "online_page"):
            self.online_page.apply_theme(self._theme)
        self._refresh_cover()
        self.update()

    # ------------------------------------------------------------ pages / nav
    def show_page(self, page: str) -> None:
        key = {
            "now": self.PAGE_NOW, "library": self.PAGE_LIBRARY,
            "playlists": self.PAGE_PLAYLISTS, "online": self.PAGE_ONLINE,
            "eq": self.PAGE_EQ,
        }.get(page, self.PAGE_NOW)
        self._page = key
        self.stack.setCurrentIndex(key)
        for i, b in enumerate(self._nav_buttons):
            b.setChecked(i == key)
        titles = {
            self.PAGE_NOW: "正在播放", self.PAGE_LIBRARY: "音乐库",
            self.PAGE_PLAYLISTS: "我的歌单", self.PAGE_ONLINE: "在线音乐",
            self.PAGE_EQ: "均衡器",
        }
        self.lbl_page_title.setText(titles.get(key, "正在播放"))
        if key == self.PAGE_NOW:
            if not self._library_loaded:
                self.ensure_library_loaded()
            self._refresh_now()
            self._refresh_queue_table()
        elif key == self.PAGE_LIBRARY:
            self.ensure_library_loaded()
            self._update_library_stats()
        elif key == self.PAGE_PLAYLISTS:
            if not self._library_loaded:
                self.ensure_library_loaded()
            self._refresh_playlist_list()
        elif key == self.PAGE_EQ:
            if not self._library_loaded:
                self.ensure_library_loaded()
            self._sync_eq_controls()
            self._refresh_eq_capability()
        elif key == self.PAGE_ONLINE:
            self.online_page.on_shown()
        self.page_changed.emit(key)

    def _on_online_library_changed(self) -> None:
        self.invalidate_library()
        if self._page == self.PAGE_PLAYLISTS:
            self._online_local_cache = None
            self._refresh_playlist_list(select_id=self._current_playlist_id)
        self.library_changed.emit()

    def _on_online_download_finished(self, text: str) -> None:
        self._online_local_cache = None
        # 下载完成已写入资料库：先让缓存失效，再刷新歌单，避免把新 asset_id 误判为已丢失并清掉。
        self.invalidate_library()
        if self._page == self.PAGE_PLAYLISTS:
            self._refresh_playlist_list(select_id=self._current_playlist_id)
            self._on_status(text)

    def reload_library(self) -> None:
        self._library_loaded = False
        self._online_local_cache = None
        self.ensure_library_loaded(force=True)

    def invalidate_library(self) -> None:
        """资料库导入/删除后调用：下次打开音乐库页时重新扫描（不阻塞当前播放）。"""
        self._library_loaded = False
        self._online_local_cache = None

    def ensure_library_loaded(self, *, force: bool = False) -> None:
        if self._library_loaded and not force:
            return
        try:
            self._library_tracks = load_library_tracks(self.catalog, self.root)
        except Exception as exc:
            self._library_tracks = []
            self._on_status(f"读取音乐库失败：{exc}")
        self._tracks_by_asset_id = {}
        for t in self._library_tracks:
            try:
                self._tracks_by_asset_id[int(t.asset.get("id"))] = t
            except (TypeError, ValueError):
                continue
        self._library_loaded = True
        self._prune_missing_playlist_assets()
        self._apply_library_filter()
        self._update_library_stats()

    def _prune_missing_playlist_assets(self) -> None:
        """资料库变化后，把已删除音乐从歌单（含红心）与在线下载标记中清掉，避免计数虚高。"""
        valid_ids = set(self._tracks_by_asset_id)
        try:
            playlists = self.playlist_store.list_playlists()
        except Exception:
            return
        for playlist in playlists:
            if not playlist.get("asset_ids") and not playlist.get("online_tracks"):
                continue
            self.playlist_store.prune_missing_assets(str(playlist.get("id") or ""), valid_ids)

    def _apply_library_filter(self) -> None:
        q = (self.library_search.text() or "").strip().casefold()
        if not q:
            rows = list(self._library_tracks)
        else:
            rows = []
            for t in self._library_tracks:
                hay = " ".join((t.title, t.artist, t.album, t.fmt, str(t.asset.get("item_title") or ""))).casefold()
                if q in hay:
                    rows.append(t)
        self._filtered_tracks = self._sorted_tracks(rows, self._library_sort_key, self._library_sort_desc)
        self._populate_library_table()
        self._update_library_stats()

    @staticmethod
    def _sorted_tracks(tracks: list[MusicTrack], key: str, desc: bool) -> list[MusicTrack]:
        """按标题/艺术家/专辑/时长/格式排序；key=default 保持原顺序。"""
        def natural(value: str) -> tuple:
            import re
            parts = re.split(r"(\d+)", str(value or "").strip().casefold())
            return tuple(int(p) if p.isdigit() else p for p in parts)

        if key == "title":
            fn = lambda t: (natural(t.title), natural(t.artist), natural(t.album))
        elif key == "artist":
            fn = lambda t: (natural(t.artist), natural(t.album), natural(t.title))
        elif key == "album":
            fn = lambda t: (natural(t.album), t.track_no if t.track_no is not None else 10**6, natural(t.title))
        elif key == "duration":
            fn = lambda t: (int(t.duration_ms or 0), natural(t.title))
        elif key == "format":
            fn = lambda t: (natural(t.fmt), natural(t.title), natural(t.artist))
        else:
            return list(tracks)
        return sorted(tracks, key=fn, reverse=bool(desc))

    def _sync_library_sort_controls(self) -> None:
        if not hasattr(self, "library_sort_combo"):
            return
        idx = self.library_sort_combo.findData(self._library_sort_key)
        self.library_sort_combo.blockSignals(True)
        self.library_sort_combo.setCurrentIndex(max(0, idx))
        self.library_sort_combo.blockSignals(False)
        self.btn_library_sort_order.setText("↓" if self._library_sort_desc else "↑")
        self.btn_library_sort_order.setToolTip(
            "当前降序排序，点击切换升序" if self._library_sort_desc else "当前升序排序，点击切换降序"
        )

    def _on_library_sort_changed(self, _index: int) -> None:
        self._library_sort_key = str(self.library_sort_combo.currentData() or "default")
        if self._library_sort_key not in MUSIC_LIBRARY_SORTS:
            self._library_sort_key = "default"
        self.controller.set_library_sort(self._library_sort_key, self._library_sort_desc)
        self._apply_library_filter()

    def _toggle_library_sort_order(self) -> None:
        self._library_sort_desc = not self._library_sort_desc
        self.btn_library_sort_order.setText("↓" if self._library_sort_desc else "↑")
        self.btn_library_sort_order.setToolTip("当前降序排序，点击切换升序" if self._library_sort_desc else "当前升序排序，点击切换降序")
        self.controller.set_library_sort(self._library_sort_key, self._library_sort_desc)
        if self._library_sort_key != "default":
            self._apply_library_filter()

    def _update_library_stats(self) -> None:
        total = len(self._library_tracks)
        shown = len(self._filtered_tracks)
        if total == 0:
            self.lbl_library_count.setText("音乐库")
            self.lbl_library_stats.setText("音乐库：暂无歌曲")
        else:
            if shown == total:
                self.lbl_library_count.setText(f"音乐库  ·  {total} 首")
            else:
                self.lbl_library_count.setText(f"音乐库  ·  显示 {shown} / {total} 首")
            albums = {t.album for t in self._library_tracks if t.album}
            artists = {t.artist for t in self._library_tracks if t.artist}
            total_ms = sum(int(t.duration_ms or 0) for t in self._library_tracks)
            dur = _fmt_ms(total_ms) if total_ms > 0 else "时长未知"
            self.lbl_library_stats.setText(f"{total} 首 · {len(albums)} 张专辑\n{len(artists)} 位艺术家\n总时长 {dur}")
        if shown == 0:
            self.library_empty.setText(
                "没有匹配的歌曲" if total > 0 else "还没有歌曲"
            )
            self.library_stack.setCurrentWidget(self.library_empty)
        else:
            self.library_stack.setCurrentWidget(self.library_table)

    def _populate_library_table(self) -> None:
        table = self.library_table
        table.blockSignals(True)
        table.clearContents()
        rows = self._filtered_tracks
        table.setRowCount(len(rows))
        current = self.controller.current_track
        cur_aid = current.asset.get("id") if current is not None else None
        for r, t in enumerate(rows):
            source = str(t.asset.get("item_title") or "")
            vals = [t.title, t.artist, t.album, _fmt_ms(t.duration_ms) if t.duration_ms > 0 else "--:--", t.fmt or "AUDIO", source]
            is_cur = cur_aid is not None and t.asset.get("id") == cur_aid
            for c, text in enumerate(vals):
                item = QTableWidgetItem(("▶  " if (is_cur and c == 0) else "") + text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c in (3, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                if is_cur:
                    f = QFont(item.font())
                    f.setBold(True)
                    item.setFont(f)
                table.setItem(r, c, item)
        table.blockSignals(False)

    def _on_library_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._filtered_tracks):
            self.controller.load_queue(self._filtered_tracks, row, autoplay=True, queue_name="音乐库")

    def _on_queue_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self.controller.tracks):
            self.controller.play_track(row)

    # ------------------------------------------------------------ custom playlists
    def _playlist_index(self) -> dict[int, MusicTrack]:
        if not self._library_loaded or not self._tracks_by_asset_id:
            self.ensure_library_loaded()
        return self._tracks_by_asset_id

    def _resolve_playlist_tracks(self, playlist: dict | None) -> list[MusicTrack]:
        if not playlist or not (playlist.get("asset_ids") or playlist.get("online_tracks")):
            return []
        index = self._playlist_index()
        out: list[MusicTrack] = []
        for entry in playlist.get("online_tracks") or []:
            if not isinstance(entry, dict):
                continue
            plat = str(entry.get("platform") or "netease")
            sid = str(entry.get("id") or "")
            local: MusicTrack | None = None
            aid = entry.get("asset_id")
            if aid not in (None, ""):
                try:
                    local = index.get(int(aid))
                except (TypeError, ValueError):
                    local = None
            if local is None:
                local = self._find_local_online_track(plat, sid)
            if local is not None:
                rendered = copy.copy(local)
                setattr(rendered, "playlist_online", {"platform": plat, "id": sid})
                out.append(rendered)
            else:
                out.append(_remote_playlist_track(entry))
        for value in playlist.get("asset_ids", []):
            try:
                aid = int(value)
            except (TypeError, ValueError):
                continue
            track = index.get(aid)
            if track is not None:
                out.append(track)
        return out

    def _find_local_online_track(self, platform: str, track_id: str) -> MusicTrack | None:
        cache = getattr(self, "_online_local_cache", None)
        if cache is None:
            cache = {}
            for track in self._tracks_by_asset_id.values():
                meta = track.meta or {}
                src = str(meta.get("source") or "")
                sid = str(meta.get("source_id") or "")
                if src and sid:
                    cache.setdefault((src, sid), track)
            self._online_local_cache = cache
        return cache.get((str(platform or ""), str(track_id or "")))

    def _refresh_playlist_list(self, select_id: str | None = None) -> None:
        if select_id is not None:
            self._current_playlist_id = select_id
        playlists = self.playlist_store.list_playlists()
        if not self._library_loaded and any(p.get("asset_ids") for p in playlists):
            self.ensure_library_loaded()
            playlists = self.playlist_store.list_playlists()
        self.lbl_playlist_count.setText(f"{len(playlists)} 个歌单" if playlists else "")
        self.playlist_list.blockSignals(True)
        self.playlist_list.clear()
        target_row = -1
        for idx, p in enumerate(playlists):
            is_fav = self.playlist_store.is_favorites(p["id"])
            is_online = bool(p.get("online_tracks") or p.get("source_platform"))
            # 以当前可解析到的曲目为准；已删除/丢失的本地 asset 不能只留在计数里。
            count = len(self._resolve_playlist_tracks(p)) if self._library_loaded else self.playlist_store.track_count(p)
            if is_online:
                text = f"☁  {p['name']}  ·  {count} 首"
            else:
                text = ("♥  " if is_fav else "") + f"{p['name']}  ·  {count}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, p["id"])
            if is_online:
                plat = ONLINE_PLATFORM_NAMES.get(str(p.get("source_platform") or ""), str(p.get("source_platform") or "平台"))
                item.setToolTip(f"{plat}在线歌单（在线访问，下载后自动标记为已下载）")
            else:
                item.setToolTip("默认红心歌单（音乐播放器的 ♥ 喜爱按钮自动写入）" if is_fav else p["name"])
            self.playlist_list.addItem(item)
            if p["id"] == self._current_playlist_id:
                target_row = idx
        if target_row < 0 and playlists:
            target_row = 0
        if target_row >= 0:
            self.playlist_list.setCurrentRow(target_row)
            self._current_playlist_id = self.playlist_list.item(target_row).data(Qt.ItemDataRole.UserRole)
        else:
            self._current_playlist_id = None
        self.playlist_list.blockSignals(False)
        self._refresh_playlist_detail()
        self._apply_playlists_sidebar_visibility()
        # 歌单增删/喜爱按钮/在红心歌单内移除都可能改变当前曲的喜爱状态：底栏与面板红心同步刷新
        self._refresh_favorite()
        self.controller.favorite_changed.emit(bool(self.controller.is_current_favorite()))

    def _on_playlist_selected(self, row: int) -> None:
        item = self.playlist_list.item(row) if row >= 0 else None
        new_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if new_id is None:
            return
        if new_id != self._current_playlist_id:
            self._reset_playlist_sort_controls()
        self._current_playlist_id = new_id
        if self._page != self.PAGE_PLAYLISTS:
            # 在侧栏「我的歌单」展开列表里点任意歌单，直接进入歌单详情页
            self.show_page("playlists")
        else:
            self._refresh_playlist_detail()

    def _on_playlist_item_clicked(self, item: QListWidgetItem) -> None:
        """即使点击的是当前已选中的歌单（currentRowChanged 不触发），也进入歌单页。"""
        if item is None:
            return
        row = self.playlist_list.row(item)
        if row >= 0:
            self._on_playlist_selected(row)

    def _refresh_playlist_detail(self, *, keep_selection: bool = True) -> None:
        playlist = self.playlist_store.get_playlist(self._current_playlist_id) if self._current_playlist_id else None
        if playlist is None:
            self._playlist_tracks = []
            self._name_edit_playlist_id = None
            self.playlist_name_edit.blockSignals(True)
            self.playlist_name_edit.clear()
            self.playlist_name_edit.blockSignals(False)
            self.lbl_playlist_detail_meta.setText("")
            self.playlist_table.setRowCount(0)
            self.playlist_empty.setText("还没有歌单" if not self.playlist_list.count() else "请选择歌单")
            self.playlist_stack.setCurrentWidget(self.playlist_empty)
            self._update_playlist_actions()
            return
        # 名称编辑框与歌单绑定：仅同一歌单且正在编辑时保留输入；切换歌单时强制换成新歌单名称，
        # 避免延迟到达的 editingFinished / 焦点丢失把旧输入套用到另一张歌单。
        same_bound = self._name_edit_playlist_id == playlist["id"]
        if not same_bound or self.playlist_name_edit.text() != playlist["name"]:
            if not (same_bound and self.playlist_name_edit.hasFocus()):
                self.playlist_name_edit.blockSignals(True)
                self.playlist_name_edit.setText(playlist["name"])
                self.playlist_name_edit.blockSignals(False)
        self._name_edit_playlist_id = playlist["id"]
        selected_aid: int | None = None
        selected_row: int | None = None
        if keep_selection and 0 <= self.playlist_table.currentRow() < len(self._playlist_tracks):
            selected_row = self.playlist_table.currentRow()
            try:
                it = self.playlist_table.item(selected_row, 0)
                if it is not None:
                    selected_aid = int(it.data(Qt.ItemDataRole.UserRole))
            except (TypeError, ValueError):
                selected_aid = None
        tracks = self._resolve_playlist_tracks(playlist)
        if self._library_loaded and self.playlist_store.prune_missing_assets(
            playlist["id"], set(self._tracks_by_asset_id)
        ):
            playlist = self.playlist_store.get_playlist(playlist["id"]) or playlist
            tracks = self._resolve_playlist_tracks(playlist)
        self._playlist_tracks = tracks
        total_ms = sum(int(t.duration_ms or 0) for t in tracks)
        meta = f"{len(tracks)} 首" + (f" · {_fmt_ms(total_ms)}" if total_ms > 0 else "")
        online_entries = playlist.get("online_tracks") or []
        if online_entries:
            downloaded = sum(1 for e in online_entries if isinstance(e, dict) and e.get("asset_id"))
            plat = ONLINE_PLATFORM_NAMES.get(str(playlist.get("source_platform") or ""), str(playlist.get("source_platform") or "平台"))
            meta += f" · {plat}在线歌单（在线 {len(online_entries) - downloaded} / 已下载 {downloaded}）"
        missing = len(playlist.get("asset_ids", [])) - len(tracks)
        if missing > 0 and not online_entries:
            meta += f" · {missing} 首已不在资料库"
        self.lbl_playlist_detail_meta.setText(meta)
        if selected_row is not None and not (0 <= selected_row < len(tracks)):
            selected_row = None
        self._populate_playlist_table(tracks, selected_aid, selected_row=selected_row)
        if tracks:
            self.playlist_stack.setCurrentWidget(self.playlist_table)
        else:
            if self.playlist_store.is_favorites(playlist["id"]):
                self.playlist_empty.setText("红心歌单还没有歌曲")
            else:
                self.playlist_empty.setText("还没有歌曲")
            self.playlist_stack.setCurrentWidget(self.playlist_empty)
        self._update_playlist_actions()

    def _populate_playlist_table(
        self, tracks: list[MusicTrack], selected_aid: int | None = None,
        *, selected_row: int | None = None, keep_scroll: bool = True,
    ) -> None:
        table = self.playlist_table
        old_scroll = int(table.verticalScrollBar().value())
        digits = len(str(max(1, len(tracks))))
        # 三位数/四位数序号不能靠省略号显示；按位数即时加宽，避免“1.../2...”。
        table.setColumnWidth(0, max(40, 18 + 9 * max(2, digits)))
        table.blockSignals(True)
        table.clearContents()
        table.setRowCount(len(tracks))
        current = self.controller.current_track
        cur_aid = int(current.asset.get("id")) if current is not None and current.asset.get("id") is not None else None
        select_row = -1
        for r, t in enumerate(tracks):
            try:
                aid = int(t.asset.get("id"))
            except (TypeError, ValueError):
                aid = -1
            is_cur = cur_aid is not None and aid == cur_aid
            remote = getattr(t, "playlist_online", None) is not None and t.asset.get("id") is None
            if selected_row is not None and r == int(selected_row):
                select_row = r
            elif selected_row is None and selected_aid is not None and aid == int(selected_aid):
                select_row = r
            vals = [
                str(r + 1), t.title, t.artist, t.album,
                _fmt_ms(t.duration_ms) if t.duration_ms > 0 else "--:--",
                "在线" if remote else (t.fmt or "AUDIO"),
                "☁ 在线" if remote else "✓ 本地",
            ]
            for c, text in enumerate(vals):
                if remote and c == 6:
                    continue
                item = QTableWidgetItem(("▶  " if (is_cur and c == 1) else "") + text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, aid)
                if c in (0, 4, 5, 6):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                if is_cur:
                    f = QFont(item.font())
                    f.setBold(True)
                    item.setFont(f)
                table.setItem(r, c, item)
            if remote:
                cell = QWidget(table)
                cell.setObjectName("musicPlaylistStatusCell")
                hl = QHBoxLayout(cell)
                hl.setContentsMargins(2, 0, 2, 0)
                hl.setSpacing(3)
                mark = QLabel("☁ 在线", cell)
                mark.setObjectName("musicPlaylistCloudMark")
                hl.addWidget(mark)
                hl.addStretch(1)
                btn = QToolButton(cell)
                btn.setObjectName("musicPlaylistRowDownload")
                btn.setText("↓")
                btn.setToolTip(f"下载「{t.title}」（最高可用音质，完成后自动入库并标记已下载）")
                btn.setAutoRaise(True)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _checked=False, rr=r: self._download_playlist_rows([rr]))
                hl.addWidget(btn)
                table.setCellWidget(r, 6, cell)
        table.blockSignals(False)
        if 0 <= select_row < len(tracks):
            table.selectRow(select_row)
        if keep_scroll:
            bar = table.verticalScrollBar()
            bar.setValue(min(old_scroll, bar.maximum()))
            QTimer.singleShot(0, lambda b=bar, v=old_scroll: b.setValue(min(v, b.maximum())))

    def _update_playlist_actions(self) -> None:
        playlist = self.playlist_store.get_playlist(self._current_playlist_id) if self._current_playlist_id else None
        has_playlist = playlist is not None
        is_fav = self.playlist_store.is_favorites(self._current_playlist_id)
        n = len(self._playlist_tracks)
        row = self.playlist_table.currentRow()
        has_sel = 0 <= row < n
        self.btn_play_playlist.setEnabled(has_playlist and n > 0)
        self.btn_add_songs.setEnabled(has_playlist)
        self.btn_add_current.setEnabled(has_playlist and self.controller.current_track is not None)
        self.btn_playlist_up.setEnabled(has_playlist and has_sel and row > 0)
        self.btn_playlist_down.setEnabled(has_playlist and has_sel and row < n - 1)
        self.btn_playlist_remove.setEnabled(has_playlist and has_sel)
        self.btn_delete_playlist.setEnabled(has_playlist and not is_fav)
        self.btn_delete_playlist.setToolTip("默认红心歌单不可删除（可在音乐库/播放器取消喜爱）" if is_fav else "删除整个歌单（不删除资料库中的歌曲）")
        is_online_source = bool(has_playlist and playlist.get("source_platform") and playlist.get("source_playlist_id"))
        self.btn_refresh_online_playlist.setVisible(is_online_source)
        self.btn_refresh_online_playlist.setEnabled(is_online_source and not getattr(self, "_refreshing_online_playlist", False))
        self.playlist_name_edit.setEnabled(has_playlist and not is_fav)
        self.playlist_name_edit.setToolTip("默认红心歌单不可重命名" if is_fav else "输入歌单名称后回车或移开焦点保存")
        self.playlist_sort_combo.setEnabled(has_playlist and n > 0)
        self.btn_playlist_sort_order.setEnabled(has_playlist and n > 0)
        if has_playlist and (playlist.get("online_tracks") or playlist.get("source_platform")):
            self.playlist_sort_combo.setEnabled(False)
            self.btn_playlist_sort_order.setEnabled(False)
            self.playlist_sort_combo.setToolTip("在线歌单保持平台顺序；可移除单曲或下载后使用本地歌单")
            self.btn_playlist_sort_order.setToolTip("在线歌单保持平台顺序")
        elif has_playlist:
            self.playlist_sort_combo.setToolTip("")
            self.btn_playlist_sort_order.setToolTip("排序方向")

    def _reset_playlist_sort_controls(self) -> None:
        self._playlist_sort_desc = False
        self.playlist_sort_combo.blockSignals(True)
        self.playlist_sort_combo.setCurrentIndex(0)
        self.playlist_sort_combo.blockSignals(False)
        self.btn_playlist_sort_order.setText("↑")
        self.btn_playlist_sort_order.setToolTip("升序排序，点击切换降序")

    def _on_playlist_sort_changed(self, _index: int) -> None:
        key = str(self.playlist_sort_combo.currentData() or "custom")
        if key == "custom":
            return
        self._apply_playlist_sort(key)

    def _toggle_playlist_sort_order(self) -> None:
        self._playlist_sort_desc = not self._playlist_sort_desc
        self.btn_playlist_sort_order.setText("↓" if self._playlist_sort_desc else "↑")
        self.btn_playlist_sort_order.setToolTip("当前降序排序，点击切换升序" if self._playlist_sort_desc else "当前升序排序，点击切换降序")
        key = str(self.playlist_sort_combo.currentData() or "custom")
        if key != "custom":
            self._apply_playlist_sort(key)

    def _apply_playlist_sort(self, key: str) -> None:
        playlist = self.playlist_store.get_playlist(self._current_playlist_id) if self._current_playlist_id else None
        if playlist is None or key not in ("title", "artist", "album", "duration", "format"):
            return
        if playlist.get("online_tracks"):
            self._on_status("在线歌单保持平台顺序；可移除单曲，或下载后使用本地歌单排序")
            return
        tracks = self._playlist_tracks or self._resolve_playlist_tracks(playlist)
        if not tracks:
            return
        ordered = self._sorted_tracks(tracks, key, self._playlist_sort_desc)
        aid_order = [int(t.asset["id"]) for t in ordered if t.asset.get("id") is not None]
        try:
            changed = self.playlist_store.set_asset_order(playlist["id"], aid_order)
        except Exception as exc:
            self._on_status(f"歌单排序失败：{exc}")
            return
        self._refresh_playlist_list(select_id=playlist["id"])
        label = {"title": "标题", "artist": "艺术家", "album": "专辑", "duration": "时长", "format": "格式"}.get(key, key)
        direction = "降序" if self._playlist_sort_desc else "升序"
        self._on_status(f"歌单已按{label}{direction}排序" + ("" if changed else "（顺序未变化）"))

    def _refresh_playlists_page(self) -> None:
        self._refresh_playlist_list()

    def _on_new_playlist(self) -> None:
        try:
            playlist = self.playlist_store.create_playlist()
        except Exception as exc:
            self._on_status(f"新建歌单失败：{exc}")
            return
        self._current_playlist_id = playlist["id"]
        self._reset_playlist_sort_controls()
        self._refresh_playlist_list(select_id=playlist["id"])
        self.playlist_name_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.playlist_name_edit.selectAll()
        self._on_status(f"已新建歌单「{playlist['name']}」，可直接修改名称")

    def _on_playlist_name_edited(self) -> None:
        # 以编辑框当前绑定的歌单为准（切换歌单后 _refresh_playlist_detail 会重新绑定并刷新文本）。
        pid = self._name_edit_playlist_id
        playlist = self.playlist_store.get_playlist(pid) if pid else None
        if playlist is None or self.playlist_store.is_favorites(playlist["id"]):
            return
        new_name = self.playlist_name_edit.text().strip()
        if not new_name:
            self._on_status("歌单名称不能为空")
            self.playlist_name_edit.setText(playlist["name"])
            return
        if new_name == playlist["name"]:
            return
        try:
            changed = self.playlist_store.rename_playlist(playlist["id"], new_name)
        except Exception as exc:
            self._on_status(f"重命名失败：{exc}")
            self.playlist_name_edit.setText(playlist["name"])
            return
        if changed:
            self._refresh_playlist_list(select_id=self._current_playlist_id or playlist["id"])
            self._on_status(f"歌单已重命名为「{new_name}」")

    def _on_delete_playlist(self) -> None:
        playlist = self.playlist_store.get_playlist(self._current_playlist_id) if self._current_playlist_id else None
        if playlist is None or self.playlist_store.is_favorites(playlist["id"]):
            return
        answer = QMessageBox.question(
            self, "删除歌单",
            f"确定删除歌单「{playlist['name']}」吗？\n只删除歌单，不会删除资料库中的歌曲。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.playlist_store.delete_playlist(playlist["id"])
        except Exception as exc:
            self._on_status(f"删除歌单失败：{exc}")
            return
        self._current_playlist_id = None
        self._reset_playlist_sort_controls()
        self._refresh_playlist_list()
        self._on_status(f"已删除歌单「{playlist['name']}」")

    def _on_refresh_online_playlist(self) -> None:
        """刷新由在线音乐导入的歌单：从平台重新拉取曲目并保留已下载关联。"""
        playlist_id = self._current_playlist_id
        playlist = self.playlist_store.get_playlist(playlist_id) if playlist_id else None
        if playlist is None:
            return
        platform = str(playlist.get("source_platform") or "").strip()
        source_id = str(playlist.get("source_playlist_id") or "").strip()
        if not platform or not source_id:
            return
        online_page = getattr(self, "online_page", None)
        if online_page is None or not hasattr(online_page, "fetch_playlist_for_refresh"):
            self._on_status("当前无法连接在线音乐服务")
            return
        if getattr(self, "_refreshing_online_playlist", False):
            return
        self._refreshing_online_playlist = True
        self._update_playlist_actions()
        self._on_status(f"正在更新「{playlist['name']}」…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            detail, tracks = online_page.fetch_playlist_for_refresh(platform, source_id)
            entries: list[dict] = []
            if not self._library_loaded:
                try:
                    self.ensure_library_loaded()
                except Exception:
                    pass
            for track in tracks:
                entry = online_page._online_entry(track, platform=platform)
                local = self._find_local_online_track(platform, str(entry.get("id") or ""))
                if local is not None and local.asset.get("id") is not None:
                    try:
                        entry["asset_id"] = int(local.asset["id"])
                    except (TypeError, ValueError):
                        pass
                entries.append(entry)
            stats = self.playlist_store.update_online_playlist(
                playlist_id, tracks=entries,
                cover_url=str(getattr(detail, "cover_url", "") or playlist.get("source_cover_url") or ""),
            )
            if stats is None:
                self._on_status("歌单已不存在")
                return
            self._online_local_cache = None
            self._reset_playlist_sort_controls()
            self._refresh_playlist_list(select_id=playlist_id)
            emit = getattr(self.controller, "playlists_changed", None)
            if emit is not None:
                try:
                    emit.emit()
                except Exception:
                    pass
            self._on_status(
                f"已更新「{stats['name']}」：新增 {stats['added']} 首，移除 {stats['removed']} 首，"
                f"共 {stats['total']} 首（已下载 {stats['downloaded']} 首）"
            )
        except Exception as exc:
            self._on_status(f"更新歌单失败：{exc}")
        finally:
            QApplication.restoreOverrideCursor()
            self._refreshing_online_playlist = False
            self._update_playlist_actions()

    def _add_assets_to_playlist(self, playlist_id: str, asset_ids: list[int]) -> int:
        playlist = self.playlist_store.get_playlist(playlist_id)
        if playlist is None:
            return 0
        try:
            added = self.playlist_store.add_assets(playlist_id, list(asset_ids))
        except Exception as exc:
            self._on_status(f"添加歌曲失败：{exc}")
            return 0
        self._current_playlist_id = playlist_id
        self._refresh_playlist_list(select_id=playlist_id)
        if added:
            self._on_status(f"已添加 {added} 首到歌单「{playlist['name']}」")
        else:
            self._on_status(f"所选歌曲已在歌单「{playlist['name']}」中")
        return added

    def _create_playlist_with_assets(self, asset_ids: list[int]):
        try:
            playlist = self.playlist_store.create_playlist()
            added = self.playlist_store.add_assets(playlist["id"], list(asset_ids))
        except Exception as exc:
            self._on_status(f"新建歌单失败：{exc}")
            return None
        self._current_playlist_id = playlist["id"]
        self._refresh_playlist_list(select_id=playlist["id"])
        self._on_status(f"已新建歌单「{playlist['name']}」并添加 {added} 首")
        return self.playlist_store.get_playlist(playlist["id"])

    def _on_add_current_to_playlist(self) -> None:
        playlist_id = self._current_playlist_id
        if not playlist_id:
            return
        current = self.controller.current_track
        if current is None or current.asset.get("id") is None:
            self._on_status("当前没有正在播放的歌曲")
            return
        self._add_assets_to_playlist(playlist_id, [int(current.asset["id"])])

    def _on_play_playlist(self) -> None:
        playlist = self.playlist_store.get_playlist(self._current_playlist_id) if self._current_playlist_id else None
        if playlist is None:
            return
        tracks = self._resolve_playlist_tracks(playlist)
        if not tracks:
            self._on_status("这个歌单还没有可播放的歌曲")
            return
        self.controller.load_queue(tracks, 0, autoplay=True, queue_name=playlist["name"])
        self._on_status(f"正在播放歌单「{playlist['name']}」")

    def _playlist_selected_rows(self) -> list[int]:
        try:
            rows = self.playlist_table.selectionModel().selectedRows()
            return sorted({int(idx.row()) for idx in rows if 0 <= int(idx.row()) < len(self._playlist_tracks)})
        except Exception:
            return []

    def _play_playlist_rows(self, rows: list[int], queue_name: str = "") -> None:
        playlist_id = self._current_playlist_id
        playlist = self.playlist_store.get_playlist(playlist_id) if playlist_id else None
        if playlist is None:
            return
        tracks = self._playlist_tracks or self._resolve_playlist_tracks(playlist)
        chosen = [tracks[r] for r in sorted({int(r) for r in rows}) if 0 <= int(r) < len(tracks)]
        if not chosen:
            self._on_status("请先选择要播放的歌曲")
            return
        name = queue_name or playlist["name"]
        self.controller.load_queue(chosen, 0, autoplay=True, queue_name=name)
        self._on_status(f"正在播放歌单「{name}」所选 {len(chosen)} 首")

    def _build_playlist_track_menu(self, rows: list[int] | None = None) -> QMenu:
        """歌单曲目右键菜单：播放全部/播放所选/添加歌曲/添加当前/移除（替代常驻按钮）。"""
        menu = QMenu(self)
        playlist = self.playlist_store.get_playlist(self._current_playlist_id) if self._current_playlist_id else None
        tracks = self._playlist_tracks
        chosen_rows = [int(r) for r in (rows or []) if 0 <= int(r) < len(tracks)]
        act_play_all = menu.addAction("▶ 播放全部")
        act_play_all.setEnabled(bool(tracks))
        act_play_all.triggered.connect(lambda _checked=False: self._on_play_playlist())
        if chosen_rows:
            act_play_sel = menu.addAction("播放所选")
            act_play_sel.triggered.connect(
                lambda _checked=False, rs=list(chosen_rows): self._play_playlist_rows(rs)
            )
        menu.addSeparator()
        act_add = menu.addAction("添加歌曲…")
        act_add.setEnabled(playlist is not None)
        act_add.triggered.connect(lambda _checked=False: self._on_add_songs_to_current_playlist())
        act_current = menu.addAction("添加当前播放")
        act_current.setEnabled(playlist is not None and self.controller.current_track is not None)
        act_current.setToolTip("把正在播放的本地歌曲加入当前歌单")
        act_current.triggered.connect(lambda _checked=False: self._on_add_current_to_playlist())
        pending_selected = self._pending_online_rows(chosen_rows)
        pending_all = self._pending_online_rows(list(range(len(tracks))))
        if pending_selected:
            menu.addSeparator()
            act_dl = menu.addAction(f"下载所选（{len(pending_selected)} 首在线歌曲）")
            act_dl.triggered.connect(
                lambda _checked=False, rs=list(pending_selected): self._download_playlist_rows(rs)
            )
        if pending_all and (not pending_selected or len(pending_all) > len(pending_selected)):
            act_dl_all = menu.addAction(f"下载歌单未下载歌曲（{len(pending_all)} 首）")
            act_dl_all.triggered.connect(
                lambda _checked=False, rs=list(pending_all): self._download_playlist_rows(rs)
            )
        if chosen_rows:
            menu.addSeparator()
            text = "从歌单移除" if len(chosen_rows) == 1 else f"从歌单移除所选（{len(chosen_rows)} 首）"
            act_remove = menu.addAction(text)
            act_remove.triggered.connect(
                lambda _checked=False, rs=list(chosen_rows): self._remove_playlist_rows(rs)
            )
        return menu

    def _pending_online_rows(self, rows: list[int] | range) -> list[int]:
        """返回选中行中仍是在线状态（未下载、无本地 asset_id）的在线歌单曲目行号。"""
        out: list[int] = []
        for r in rows:
            try:
                idx = int(r)
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(self._playlist_tracks):
                track = self._playlist_tracks[idx]
                if getattr(track, "playlist_online", None) and track.asset.get("id") is None:
                    out.append(idx)
        return out

    def _download_playlist_rows(self, rows: list[int]) -> None:
        """从本地「我的歌单」直接下载所选在线曲目（交给在线音乐页统一下载器）。"""
        playlist_id = self._current_playlist_id
        playlist = self.playlist_store.get_playlist(playlist_id) if playlist_id else None
        if playlist is None:
            return
        tracks = self._playlist_tracks or self._resolve_playlist_tracks(playlist)
        entries_by_key = {
            (str(e.get("platform") or "netease"), str(e.get("id") or "")): dict(e)
            for e in (playlist.get("online_tracks") or []) if isinstance(e, dict)
        }
        entries: list[dict] = []
        for r in self._pending_online_rows(rows):
            track = tracks[r]
            origin = getattr(track, "playlist_online", None) or {}
            key = (str(origin.get("platform") or "netease"), str(origin.get("id") or ""))
            entry = entries_by_key.get(key)
            if entry is None:
                continue
            entry["platform"] = key[0]
            entries.append(entry)
        if not entries:
            self._on_status("所选歌曲已下载或不是在线曲目")
            return
        online_page = getattr(self, "online_page", None)
        if online_page is None or not hasattr(online_page, "download_online_entries"):
            self._on_status("当前无法连接在线音乐下载服务")
            return
        if online_page.download_online_entries(entries):
            self._on_status(f"开始下载 {len(entries)} 首在线歌曲（完成后自动入库并标记已下载）…")
            self._update_playlist_actions()
        else:
            self._on_status("已有下载任务在进行中，请稍后再试")

    def _on_playlist_context_menu(self, pos) -> None:
        table = self.playlist_table
        index = table.indexAt(pos)
        if index.isValid():
            row = int(index.row())
            if row != table.currentRow():
                table.selectRow(row)
        rows = self._playlist_selected_rows()
        menu = self._build_playlist_track_menu(rows)
        self._playlist_track_menu = menu
        menu.exec(table.viewport().mapToGlobal(pos))

    def _remove_playlist_rows(self, rows: list[int]) -> None:
        playlist_id = self._current_playlist_id
        if not playlist_id:
            return
        playlist = self.playlist_store.get_playlist(playlist_id)
        if playlist is None:
            return
        tracks = self._playlist_tracks or self._resolve_playlist_tracks(playlist)
        chosen = sorted({int(r) for r in rows if 0 <= int(r) < len(tracks)}, reverse=True)
        if not chosen:
            return
        removed_titles: list[str] = []
        for row in chosen:
            track = tracks[row]
            origin = getattr(track, "playlist_online", None)
            try:
                if origin:
                    removed = self.playlist_store.remove_online_track(
                        playlist_id, str(origin.get("platform") or ""), str(origin.get("id") or ""),
                    )
                else:
                    aid = track.asset.get("id")
                    removed = bool(aid is not None and self.playlist_store.remove_asset(playlist_id, int(aid)))
            except Exception as exc:
                self._on_status(f"移除失败：{exc}")
                return
            if removed:
                removed_titles.append(track.title)
        if removed_titles:
            self._reset_playlist_sort_controls()
            self._refresh_playlist_list(select_id=playlist_id)
            if len(removed_titles) == 1:
                self._on_status(f"已从歌单移除「{removed_titles[0]}」")
            else:
                self._on_status(f"已从歌单移除 {len(removed_titles)} 首")
        else:
            self._on_status("所选歌曲未能移除")

    def _on_playlist_rows_reordered(self, source_rows: list[int], insert_at: int) -> None:
        """表内拖拽重排：写回本地歌单 asset_ids 或在线歌单 online_tracks。"""
        playlist_id = self._current_playlist_id
        playlist = self.playlist_store.get_playlist(playlist_id) if playlist_id else None
        if playlist is None:
            return
        tracks = self._playlist_tracks or self._resolve_playlist_tracks(playlist)
        n = len(tracks)
        rows = sorted({int(r) for r in source_rows if 0 <= int(r) < n})
        if not rows:
            return
        insert_at = max(0, min(int(insert_at), n))
        remaining = [i for i in range(n) if i not in rows]
        shift = sum(1 for r in rows if r < insert_at)
        position = max(0, min(insert_at - shift, len(remaining)))
        order = remaining[:position] + rows + remaining[position:]
        if order == list(range(n)):
            return
        try:
            if playlist.get("online_tracks"):
                online_ids: list[str] = []
                for idx in order:
                    origin = getattr(tracks[idx], "playlist_online", None)
                    if origin:
                        online_ids.append(str(origin.get("id") or ""))
                changed = self.playlist_store.set_online_order(playlist_id, online_ids)
            else:
                aid_order = [
                    int(tracks[idx].asset["id"]) for idx in order
                    if tracks[idx].asset.get("id") is not None
                ]
                changed = self.playlist_store.set_asset_order(playlist_id, aid_order)
        except Exception as exc:
            self._on_status(f"调整顺序失败：{exc}")
            return
        if not changed:
            return
        self._reset_playlist_sort_controls()
        self._refresh_playlist_list(select_id=playlist_id)
        new_row = order.index(rows[0])
        if 0 <= new_row < self.playlist_table.rowCount():
            self.playlist_table.selectRow(new_row)
        self._update_playlist_actions()
        self._on_status("歌单顺序已调整（拖拽）")

    def _on_playlist_track_double_clicked(self, row: int, _col: int) -> None:
        playlist = self.playlist_store.get_playlist(self._current_playlist_id) if self._current_playlist_id else None
        if playlist is None:
            return
        tracks = self._playlist_tracks or self._resolve_playlist_tracks(playlist)
        if not (0 <= row < len(tracks)):
            return
        self.controller.load_queue(tracks, row, autoplay=True, queue_name=playlist["name"])
        self._on_status(f"正在播放歌单「{playlist['name']}」")

    def _move_selected_playlist_track(self, delta: int) -> None:
        playlist_id = self._current_playlist_id
        row = self.playlist_table.currentRow()
        if not playlist_id or not (0 <= row < len(self._playlist_tracks)):
            return
        track = self._playlist_tracks[row]
        origin = getattr(track, "playlist_online", None)
        if origin:
            try:
                moved = self.playlist_store.move_online_track(
                    playlist_id, str(origin.get("platform") or ""), str(origin.get("id") or ""), int(delta),
                )
            except Exception as exc:
                self._on_status(f"调整顺序失败：{exc}")
                return
            if not moved:
                return
            self._reset_playlist_sort_controls()
            self._refresh_playlist_detail(keep_selection=False)
            if delta > 0:
                self.playlist_table.selectRow(min(row + 1, len(self._playlist_tracks) - 1))
            else:
                self.playlist_table.selectRow(max(row - 1, 0))
            self._update_playlist_actions()
            self._on_status("歌单顺序已调整")
            return
        aid = track.asset.get("id")
        if aid is None:
            return
        try:
            moved = self.playlist_store.move_asset(playlist_id, int(aid), int(delta))
        except Exception as exc:
            self._on_status(f"调整顺序失败：{exc}")
            return
        if not moved:
            return
        self._reset_playlist_sort_controls()
        tracks = self._resolve_playlist_tracks(self.playlist_store.get_playlist(playlist_id))
        self._playlist_tracks = tracks
        self._populate_playlist_table(tracks, selected_aid=int(aid))
        for r, t in enumerate(tracks):
            if int(t.asset.get("id") or -1) == int(aid):
                self.playlist_table.selectRow(r)
                break
        self._update_playlist_actions()
        self._on_status("歌单顺序已调整")

    def _on_remove_selected_playlist_track(self) -> None:
        playlist_id = self._current_playlist_id
        row = self.playlist_table.currentRow()
        if not playlist_id or not (0 <= row < len(self._playlist_tracks)):
            return
        self._remove_playlist_rows([row])

    def _selected_library_asset_ids(self) -> list[int]:
        rows: list[int] = []
        try:
            sm = self.library_table.selectionModel()
            if sm is not None:
                rows = sorted({idx.row() for idx in sm.selectedRows(0)})
        except Exception:
            rows = []
        out: list[int] = []
        for r in rows:
            if 0 <= r < len(self._filtered_tracks):
                aid = self._filtered_tracks[r].asset.get("id")
                if aid is not None:
                    try:
                        val = int(aid)
                    except (TypeError, ValueError):
                        continue
                    if val not in out:
                        out.append(val)
        return out

    def _on_add_songs_to_current_playlist(self) -> None:
        playlist_id = self._current_playlist_id
        if not playlist_id or self.playlist_store.get_playlist(playlist_id) is None:
            return
        try:
            dlg = AddSongsDialog(self, playlist_id, self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            asset_ids = dlg.selected_asset_ids()
        except Exception as exc:
            self._on_status(f"添加歌曲失败：{exc}")
            return
        if asset_ids:
            self._add_assets_to_playlist(playlist_id, asset_ids)

    def _open_choose_playlists_dialog(self, asset_ids: list[int]) -> list[str]:
        """打开可多选歌单的二级窗口；返回所选歌单 id 列表（取消返回空）。"""
        try:
            dlg = PlaylistTargetDialog(self.playlist_store, list(asset_ids), self._theme, self)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return []
            return dlg.selected_playlist_ids()
        except Exception as exc:
            self._on_status(f"打开歌单选择失败：{exc}")
            return []

    def _add_library_assets_to_playlists(self, asset_ids: list[int]) -> dict[str, int]:
        aids = [int(a) for a in asset_ids]
        if not aids:
            return {}
        playlist_ids = self._open_choose_playlists_dialog(aids)
        if not playlist_ids:
            return {}
        return self._add_assets_to_playlists(aids, playlist_ids)

    def _add_assets_to_playlists(self, asset_ids: list[int], playlist_ids: list[str]) -> dict[str, int]:
        """把一组歌曲添加到多个歌单；返回 {歌单id: 新增数量}。"""
        result: dict[str, int] = {}
        names: list[tuple[str, int]] = []
        for pid in playlist_ids:
            playlist = self.playlist_store.get_playlist(pid)
            if playlist is None:
                continue
            try:
                added = self.playlist_store.add_assets(pid, list(asset_ids))
            except Exception as exc:
                self._on_status(f"添加歌曲失败：{exc}")
                break
            result[pid] = added
            names.append((playlist["name"], added))
        if result:
            self._refresh_playlist_list(select_id=self._current_playlist_id)
            added_total = sum(n for _, n in names)
            if added_total > 0:
                detail = "、".join(f"「{nm}」{n} 首" for nm, n in names if n > 0)
                self._on_status(f"已添加到 {len([1 for _, n in names if n > 0])} 个歌单（共 {added_total} 首）：{detail}")
            else:
                self._on_status("所选歌曲已在所选歌单中")
        return result

    def _build_library_context_menu(self, asset_ids: list[int]) -> QMenu:
        menu = QMenu(self)
        act = menu.addAction("添加歌曲到歌单…")
        act.setToolTip("选择要添加到的歌单（可多选歌单）")
        act.triggered.connect(lambda _checked=False, aids=list(asset_ids): self._add_library_assets_to_playlists(aids))
        self._library_context_menu = menu
        return menu

    def _on_library_context_menu(self, pos) -> None:
        index = self.library_table.indexAt(pos)
        if not index.isValid():
            return
        row = index.row()
        sm = self.library_table.selectionModel()
        selected_rows = {i.row() for i in sm.selectedRows(0)} if sm is not None else set()
        if row not in selected_rows:
            self.library_table.selectRow(row)
        asset_ids = self._selected_library_asset_ids()
        if not asset_ids:
            return
        menu = self._build_library_context_menu(asset_ids)
        menu.popup(self.library_table.viewport().mapToGlobal(pos))

    def _on_library_add_to_playlist_clicked(self) -> None:
        asset_ids = self._selected_library_asset_ids()
        if not asset_ids:
            self._on_status("请先在音乐库选中歌曲（可按住 Ctrl / Shift 多选），再点「添加到歌单」")
            return
        self._add_library_assets_to_playlists(asset_ids)

    # ------------------------------------------------------------ refresh handlers
    def _on_queue_changed(self) -> None:
        self._refresh_queue_table()
        self._refresh_now()
        self._populate_library_table()
        self._refresh_favorite()
        if self._page == self.PAGE_PLAYLISTS:
            self._refresh_playlist_detail()

    def _on_current_changed(self) -> None:
        self._refresh_now()
        self._refresh_queue_table()
        self._populate_library_table()
        self._refresh_favorite()
        if self._page == self.PAGE_PLAYLISTS:
            self._refresh_playlist_detail()

    def _on_duration_changed(self, index: int, duration_ms: int) -> None:
        if 0 <= index < self.queue_table.rowCount():
            it = self.queue_table.item(index, 4)
            if it is not None:
                it.setText(_fmt_ms(duration_ms))
        if self._page == self.PAGE_PLAYLISTS:
            self._refresh_playlist_detail()
        self._update_library_stats()
        self._refresh_now()

    def _on_state_changed(self, _playing: bool) -> None:
        self._refresh_play()
        self._sync_modes_buttons()
        self._refresh_now()

    def _refresh_queue_table(self) -> None:
        tracks = self.controller.tracks
        self._queue_tracks = list(tracks)
        table = self.queue_table
        table.blockSignals(True)
        table.clearContents()
        table.setRowCount(len(tracks))
        for r, t in enumerate(tracks):
            num = str(t.track_no if t.track_no is not None else (r + 1))
            vals = [num, t.title, t.artist, t.album, _fmt_ms(t.duration_ms) if t.duration_ms > 0 else "--:--", t.fmt or "AUDIO"]
            is_cur = r == self.controller.current_index
            for c, text in enumerate(vals):
                item = QTableWidgetItem(("▶  " if (is_cur and c == 1) else "") + text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c in (0, 4, 5):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                else:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                if is_cur:
                    f = QFont(item.font())
                    f.setBold(True)
                    item.setFont(f)
                table.setItem(r, c, item)
        table.blockSignals(False)
        if tracks:
            self.queue_table.selectRow(max(0, min(self.controller.current_index, len(tracks) - 1)))
            self.queue_stack.setCurrentWidget(self.queue_table)
        else:
            self.queue_stack.setCurrentWidget(self.queue_empty)
        qname = (self.controller.queue_name or "").strip()
        self.lbl_queue_title.setText("播放队列" + (f" · {qname}" if qname else ""))
        self.lbl_queue_count.setText(f"{len(tracks)} 首" if tracks else "")
        self._refresh_now()

    def _refresh_cover(self) -> None:
        track = self.controller.current_track
        self.cover_label.setPixmap(_cover_pixmap(track, self.root, tokens(self._theme), 184))
        self.cover_label.setToolTip(
            f"{track.album}\n{track.album and track.artist or ''}" if track is not None else "暂无正在播放的歌曲"
        )
        url = _track_cover_url(track)
        if url and self._cover_cache.cached_pixmap(url).isNull():
            self._cover_cache.request(url)

    def _on_cover_ready(self, url: str) -> None:
        if _track_cover_url(self.controller.current_track) == str(url):
            self._refresh_cover()

    def _refresh_now(self) -> None:
        t = self.controller.current_track
        if t is None:
            self.lbl_eyebrow.setText("NOW PLAYING")
            self.lbl_title.set_full_text("未在播放")
            self.lbl_artist.set_full_text("从音乐库选择一首歌开始播放")
            self.lbl_album.set_full_text("")
            self.chip_format.setText("—")
            self.chip_duration.setText("—")
            self.chip_size.setText("—")
            self.chip_track.setText("—")
            self.lbl_path.set_full_text("")
            self.lbl_now.setText("00:00")
            self.lbl_total.setText("00:00")
            self.seek.blockSignals(True)
            self.seek.setRange(0, 0)
            self.seek.setValue(0)
            self.seek.blockSignals(False)
            self.btn_play.setEnabled(False)
            self.btn_prev.setEnabled(False)
            self.btn_next.setEnabled(False)
            self._refresh_cover()
            return
        n = len(self.controller.tracks)
        idx = self.controller.current_index
        self.lbl_eyebrow.setText(f"NOW PLAYING  ·  {idx + 1:02d} / {n:02d}")
        self.lbl_title.set_full_text(t.title)
        self.lbl_artist.set_full_text(t.artist)
        album_line = t.album + (f"  ·  {t.year}" if t.year else "")
        self.lbl_album.set_full_text(album_line)
        dur = int(self.controller.duration_ms or t.duration_ms or 0)
        self.chip_format.setText(t.fmt or "AUDIO")
        self.chip_duration.setText(_fmt_ms(dur) if dur > 0 else "--:--")
        self.chip_size.setText(_fmt_bytes(t.size) or "—")
        track_no = t.track_no if t.track_no is not None else (idx + 1)
        self.chip_track.setText(f"曲目 {track_no} / {n}")
        self.lbl_path.set_full_text(str(t.path))
        self.lbl_path.setToolTip(str(t.path))
        self.lbl_total.setText(_fmt_ms(dur) if dur > 0 else "--:--")
        if not self._seeking:
            self.seek.blockSignals(True)
            self.seek.setRange(0, max(1, dur))
            self.seek.setValue(max(0, min(self.controller.position_ms, max(1, dur))))
            self.seek.blockSignals(False)
            self.lbl_now.setText(_fmt_ms(self.controller.position_ms))
        self.btn_play.setEnabled(True)
        self._refresh_transport_enabled()
        self._refresh_cover()
        self._refresh_play()
        self._sync_modes_buttons()
        self._refresh_volume()

    def _refresh_play(self) -> None:
        t = tokens(self._theme)
        playing = bool(self.controller.is_playing)
        self.btn_play.setIcon(player_icon("pause" if playing else "play", t["accent_ink"]))
        self.btn_play.setAccessibleName("暂停" if playing else "播放")
        self.btn_play.setToolTip("暂停（空格）" if playing else "播放（空格）")

    def _sync_modes_buttons(self) -> None:
        t = tokens(self._theme)
        mode = self.controller.play_mode
        color = t["accent"] if mode != PLAY_MODE_ORDER else t["ink_2"]
        self.btn_mode.setIcon(player_icon(PLAY_MODE_ICONS.get(mode, "order"), color))
        self.btn_mode.setToolTip(f"播放模式：{PLAY_MODE_LABELS.get(mode, mode)}（点击切换）")
        self.btn_mode.setAccessibleName(f"播放模式：{PLAY_MODE_LABELS.get(mode, mode)}")
        self._refresh_transport_enabled()

    def _refresh_modes(self) -> None:
        self._sync_modes_buttons()
        self.lbl_eq_badge.setText(
            ("均衡器：已启用" if self.controller.prefs.eq_enabled else "均衡器：关闭")
            + ("" if self.controller.eq_supported else "（仅 libmpv）")
        )

    def _refresh_transport_enabled(self) -> None:
        if not self.controller.has_queue:
            return
        self.btn_prev.setEnabled(self.controller.can_go_prev())
        self.btn_next.setEnabled(self.controller.can_go_next())

    def _refresh_volume(self) -> None:
        t = tokens(self._theme)
        muted = self.controller.muted
        self.btn_mute.blockSignals(True)
        self.btn_mute.setChecked(muted)
        self.btn_mute.blockSignals(False)
        self.btn_mute.setIcon(player_icon("muted" if muted else "volume", t["accent"] if muted else t["ink_2"]))
        self.btn_mute.setToolTip("取消静音（M）" if muted else "静音（M）")
        self.volume.blockSignals(True)
        self.volume.setValue(self.controller.volume)
        self.volume.blockSignals(False)

    def _sync_volume(self, value: int) -> None:
        self.volume.blockSignals(True)
        self.volume.setValue(int(value))
        self.volume.blockSignals(False)

    def _on_volume_changed(self, value: int) -> None:
        self.controller.set_volume(int(value))

    # ------------------------------------------------------------ seeking / volume
    def _on_seek_pressed(self) -> None:
        self._seeking = True

    def _on_seek_moved(self, value: int) -> None:
        self.lbl_now.setText(_fmt_ms(value))

    def _on_seek_released(self) -> None:
        self._seeking = False
        self.controller.seek_to(self.seek.value())

    def _on_position_changed(self, pos: int, dur: int) -> None:
        if dur > 0:
            self.lbl_total.setText(_fmt_ms(dur))
            if self.seek.maximum() != dur:
                self.seek.blockSignals(True)
                self.seek.setRange(0, int(dur))
                self.seek.blockSignals(False)
        if not self._seeking:
            self.seek.blockSignals(True)
            self.seek.setValue(max(0, min(int(pos), self.seek.maximum())))
            self.seek.blockSignals(False)
            self.lbl_now.setText(_fmt_ms(pos))
        self._refresh_transport_enabled()

    # ------------------------------------------------------------ equalizer
    def _refresh_eq_capability(self) -> None:
        supported = self.controller.eq_supported
        self.btn_eq_toggle.setEnabled(supported)
        self.eq_preset.setEnabled(supported)
        self.btn_eq_reset.setEnabled(supported)
        for sl in self.eq_sliders:
            sl.setEnabled(supported)
        if not supported:
            self.lbl_eq_warning.setText("均衡器需要 libmpv 音频后端")
            self.lbl_eq_warning.setVisible(True)
        else:
            self.lbl_eq_warning.setVisible(False)
        self._refresh_modes()

    def _sync_eq_controls(self) -> None:
        self._eq_syncing = True
        prefs = self.controller.prefs
        gains = _normalize_gains(prefs.eq_gains)
        try:
            self.btn_eq_toggle.blockSignals(True)
            self.btn_eq_toggle.setChecked(bool(prefs.eq_enabled))
            self.btn_eq_toggle.setText("均衡器：开启" if prefs.eq_enabled else "均衡器：关闭")
            self.btn_eq_toggle.blockSignals(False)
            for i, sl in enumerate(self.eq_sliders):
                val = int(round(gains[i]))
                sl.blockSignals(True)
                sl.setValue(val)
                sl.blockSignals(False)
                self.eq_value_labels[i].setText(_fmt_db(float(val)))
                sl.setToolTip(f"{EQ_FREQUENCIES[i]} Hz：{_fmt_db(float(val))} dB")
            preset = prefs.eq_preset if prefs.eq_preset in EQ_PRESET_KEYS else _preset_for_gains(gains)
            idx = self.eq_preset.findData(preset)
            if idx < 0:
                idx = self.eq_preset.findData("custom")
            self.eq_preset.blockSignals(True)
            self.eq_preset.setCurrentIndex(max(0, idx))
            self.eq_preset.blockSignals(False)
            self.lbl_eq_badge.setText(
                ("均衡器：已启用" if prefs.eq_enabled else "均衡器：关闭")
                + ("" if self.controller.eq_supported else "（仅 libmpv）")
            )
        finally:
            self._eq_syncing = False

    def _on_equalizer_changed(self) -> None:
        self._sync_eq_controls()

    def _on_eq_toggle_clicked(self, checked: bool) -> None:
        if self._eq_syncing:
            return
        self.controller.set_eq_enabled(bool(checked))

    def _on_eq_preset_changed(self, index: int) -> None:
        if self._eq_syncing or index < 0:
            return
        key = self.eq_preset.itemData(index)
        if key in EQ_PRESETS:
            self.controller.apply_eq_preset(str(key))
        self._refresh_eq_capability()

    def _on_eq_reset(self) -> None:
        self.controller.apply_eq_preset("flat")

    def _on_eq_slider_changed(self, index: int, value: int) -> None:
        if self._eq_syncing:
            return
        if not (0 <= index < len(self.eq_sliders)):
            return
        self.eq_value_labels[index].setText(_fmt_db(float(value)))
        self.eq_sliders[index].setToolTip(f"{EQ_FREQUENCIES[index]} Hz：{_fmt_db(float(value))} dB")
        if not self.controller.eq_supported:
            return
        gains = tuple(float(sl.value()) for sl in self.eq_sliders)
        self.controller.set_eq_gains(gains, persist=False)
        # 同步预设显示（不触发 controller.apply_eq_preset）
        preset = _preset_for_gains(gains)
        self._eq_syncing = True
        idx = self.eq_preset.findData(preset)
        self.eq_preset.setCurrentIndex(max(0, idx))
        self._eq_syncing = False

    def _on_eq_slider_released(self) -> None:
        if self.controller.eq_supported:
            self.controller.persist_prefs()
            self.controller.equalizer_changed.emit()

    # ------------------------------------------------------------ keyboard
    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.collapse_requested.emit()
            event.accept()
            return
        if _handle_media_key(self, event, self.controller):
            return
        super().keyPressEvent(event)


def _handle_media_key(widget: QWidget, event, controller: MusicPlaybackController) -> bool:
    """底栏/展开面板获得焦点时处理媒体快捷键；不抢占主窗口搜索框输入。"""
    fw = widget.focusWidget() if hasattr(widget, "focusWidget") else None
    # 若焦点在文本输入控件（例如音乐库搜索框），不要吞掉按键
    try:
        from PySide6.QtWidgets import QAbstractSpinBox, QPlainTextEdit, QTextEdit

        if isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return False
    except Exception:
        pass
    key = event.key()
    if key == Qt.Key.Key_Space:
        controller.toggle_play()
        return True
    if key == Qt.Key.Key_Left:
        controller.seek_relative(-5000)
        return True
    if key == Qt.Key.Key_Right:
        controller.seek_relative(5000)
        return True
    if key == Qt.Key.Key_Up:
        controller.set_volume(controller.volume + 5)
        return True
    if key == Qt.Key.Key_Down:
        controller.set_volume(controller.volume - 5)
        return True
    if key == Qt.Key.Key_M:
        controller.toggle_mute()
        return True
    if key == Qt.Key.Key_PageUp:
        controller.previous_track()
        return True
    if key == Qt.Key.Key_PageDown:
        controller.next_track()
        return True
    return False


def _cover_pixmap(track: MusicTrack | None, root: Path, theme_tokens: dict, size: int = 184) -> QPixmap:
    ratio = 2
    px = size * ratio
    out = QPixmap(px, px)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    radius = 20.0
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, px, px), radius, radius)
    p.setClipPath(path)
    if track is None:
        p.fillRect(0, 0, px, px, QColor(theme_tokens["panel_soft"]))
        p.setPen(QColor(theme_tokens["muted"]))
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(int(px * 0.28))
        p.setFont(font)
        p.drawText(QRectF(0, 0, px, px), int(Qt.AlignmentFlag.AlignCenter), "♪")
    else:
        src = _cover_source_pixmap(track, root)
        if not src.isNull():
            scaled = src.scaled(
                px, px, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            dx = max(0, (scaled.width() - px) // 2)
            dy = max(0, (scaled.height() - px) // 2)
            p.drawPixmap(0, 0, scaled, dx, dy, px, px)
        else:
            grad = QLinearGradient(0, 0, px, px)
            grad.setColorAt(0.0, QColor(theme_tokens["accent"]))
            grad.setColorAt(1.0, QColor(theme_tokens["accent_deep"]))
            p.fillRect(0, 0, px, px, grad)
            p.setPen(QPen(QColor(255, 255, 255, 44), 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for r in range(32, px // 2, 26):
                p.drawEllipse(QRectF(px / 2 - r, px / 2 - r, r * 2, r * 2))
            initial = (track.album.strip()[:1] or "♪").upper()
            font = QFont("Bahnschrift")
            font.setPixelSize(int(px * 0.40))
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor(theme_tokens["accent_ink"]))
            p.drawText(QRectF(0, 0, px, px), int(Qt.AlignmentFlag.AlignCenter), initial)
    p.setClipping(False)
    p.setPen(QPen(QColor(theme_tokens["hair"]), 1.6))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(1, 1, px - 2, px - 2), radius, radius)
    p.end()
    return out.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
