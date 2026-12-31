"""播放器偏好设置：独立保存在 %APPDATA%/DSLB/player.json（与 config.json 分开，避免主窗口保存配置时覆盖）。"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from ..config import app_home

ASPECT_MODES = ("fit", "fill")
SUB_FONT_SIZES = (36.0, 55.0, 68.0, 80.0)
SUB_BORDER_SIZES = (0.0, 2.0, 3.0, 5.0)
SUB_POSITIONS = (100, 94, 88)
PLAYER_THEMES = ("dark", "light")
VIDEO_SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
MUSIC_PLAY_MODES = ("order", "repeat_all", "repeat_one", "shuffle")
MUSIC_LIBRARY_SORTS = ("default", "title", "artist", "album", "duration", "format")

# 0.25 嵌入式音乐播放器：10 段图形均衡器（真实写入 libmpv 的 audio filter 链）
EQ_FREQUENCIES = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
EQ_BAND_COUNT = len(EQ_FREQUENCIES)
EQ_MIN_DB = -12.0
EQ_MAX_DB = 12.0
DEFAULT_EQ_GAINS = (0.0,) * EQ_BAND_COUNT
EQ_PRESETS: dict[str, tuple[float, ...]] = {
    "flat": (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    "pop": (2.0, 3.0, 4.0, 3.0, 0.0, -1.0, -1.0, 1.0, 2.0, 2.0),
    "rock": (4.0, 3.0, 2.0, 0.0, -1.0, 1.0, 3.0, 4.0, 4.0, 3.0),
    "jazz": (3.0, 2.0, 1.0, 2.0, -1.0, -1.0, 0.0, 1.0, 2.0, 3.0),
    "classical": (3.0, 2.0, 1.0, 0.0, 0.0, 0.0, -1.0, -2.0, -3.0, -4.0),
    "vocal": (-2.0, -1.0, 0.0, 1.0, 3.0, 4.0, 3.0, 1.0, 0.0, -1.0),
    "bass": (6.0, 5.0, 4.0, 2.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    "treble": (0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 2.0, 4.0, 5.0, 6.0),
}
EQ_PRESET_LABELS: dict[str, str] = {
    "flat": "平直", "pop": "流行", "rock": "摇滚", "jazz": "爵士",
    "classical": "古典", "vocal": "人声", "bass": "低音增强", "treble": "高音增强",
    "custom": "自定义",
}
EQ_PRESET_KEYS = tuple(EQ_PRESETS) + ("custom",)


@dataclass(frozen=True)
class PlayerPrefs:
    hdr_force: bool = False            # HDR：False=自动（按显示器能力）；True=强制 HDR10 直通
    aspect: str = "fit"                # 画面比例：fit=适应窗口留黑边；fill=铺满裁切
    sub_font_size: float = 55.0        # 字幕字号（mpv sub-font-size）
    sub_border_size: float = 3.0       # 字幕描边粗细（mpv sub-border-size）
    sub_pos: int = 100                 # 字幕底部位置（mpv sub-pos，100=最底）
    auto_next: bool = True             # 播完自动播放下一项
    resume_progress: bool = True       # 打开时继续上次播放进度（仍会保存进度）
    player_theme: str = "dark"         # 播放器独立主题：dark=深色·曜石；light=浅色·晨雾
    eq_enabled: bool = False           # 音乐均衡器开关（libmpv 音频滤镜实时生效）
    eq_preset: str = "flat"            # 均衡器预设；custom=手动拖动
    eq_gains: tuple[float, ...] = DEFAULT_EQ_GAINS  # 10 段增益（dB，-12..+12）
    # 0.29 播放舒适性：上次调好的音量/速度/模式/界面收纳与排序都记住；静音为临时状态不保存。
    volume: int = 80                   # 内置视频播放器音量（0–100）
    music_volume: int = 80             # 音乐播放器音量（0–100；嵌入式底栏与后备音乐窗口共用）
    video_speed: float = 1.0           # 视频播放速度（VIDEO_SPEEDS 之一）
    music_play_mode: str = "order"     # 音乐播放模式（MUSIC_PLAY_MODES）
    music_playlists_sidebar_expanded: bool = True  # 音乐中心侧栏「我的歌单」箭头展开态
    music_library_sort: str = "default"  # 音乐库排序字段（MUSIC_LIBRARY_SORTS）
    music_library_sort_desc: bool = False  # 音乐库是否降序


# 播放器设置弹窗负责的视频/播放行为字段；其余字段由音乐/音量等各自保存，避免互相覆盖。
VIDEO_SETTING_FIELDS = (
    "hdr_force", "aspect", "sub_font_size", "sub_border_size", "sub_pos",
    "auto_next", "resume_progress", "player_theme",
)


def player_prefs_file() -> Path:
    return app_home() / "player.json"


def _as_bool(value, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _choice(value, allowed, default):
    for item in allowed:
        try:
            if isinstance(item, float):
                if isinstance(value, (int, float)) and not isinstance(value, bool) and abs(float(value) - item) < 0.01:
                    return item
            elif isinstance(item, int):
                if isinstance(value, (int, float)) and not isinstance(value, bool) and int(value) == item:
                    return item
            elif value == item:
                return item
        except Exception:
            continue
    return default


def _normalize_volume(value, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return int(default)
    try:
        return max(0, min(100, int(round(float(value)))))
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _normalize_eq_gains(value, base: PlayerPrefs) -> tuple[float, ...]:
    fallback = tuple(float(v) for v in (base.eq_gains or DEFAULT_EQ_GAINS))
    if len(fallback) != EQ_BAND_COUNT:
        fallback = DEFAULT_EQ_GAINS
    if not isinstance(value, (list, tuple)) or len(value) != EQ_BAND_COUNT:
        return fallback
    out: list[float] = []
    for i, v in enumerate(value):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            try:
                out.append(round(max(EQ_MIN_DB, min(EQ_MAX_DB, float(v))), 1))
            except (TypeError, ValueError):
                out.append(float(fallback[i]))
        else:
            out.append(float(fallback[i]))
    return tuple(out)


def normalize_player_prefs(data: dict | None = None, base: PlayerPrefs | None = None) -> PlayerPrefs:
    base = base or PlayerPrefs()
    data = data if isinstance(data, dict) else {}
    return PlayerPrefs(
        hdr_force=_as_bool(data.get("hdr_force"), base.hdr_force),
        aspect=_choice(data.get("aspect"), ASPECT_MODES, base.aspect),
        sub_font_size=_choice(data.get("sub_font_size"), SUB_FONT_SIZES, base.sub_font_size),
        sub_border_size=_choice(data.get("sub_border_size"), SUB_BORDER_SIZES, base.sub_border_size),
        sub_pos=_choice(data.get("sub_pos"), SUB_POSITIONS, base.sub_pos),
        auto_next=_as_bool(data.get("auto_next"), base.auto_next),
        resume_progress=_as_bool(data.get("resume_progress"), base.resume_progress),
        player_theme=_choice(data.get("player_theme"), PLAYER_THEMES, base.player_theme),
        eq_enabled=_as_bool(data.get("eq_enabled"), base.eq_enabled),
        eq_preset=_choice(data.get("eq_preset"), EQ_PRESET_KEYS, base.eq_preset),
        eq_gains=_normalize_eq_gains(data.get("eq_gains"), base),
        volume=_normalize_volume(data.get("volume"), base.volume),
        music_volume=_normalize_volume(data.get("music_volume"), base.music_volume),
        video_speed=_choice(data.get("video_speed"), VIDEO_SPEEDS, base.video_speed),
        music_play_mode=_choice(data.get("music_play_mode"), MUSIC_PLAY_MODES, base.music_play_mode),
        music_playlists_sidebar_expanded=_as_bool(
            data.get("music_playlists_sidebar_expanded"), base.music_playlists_sidebar_expanded
        ),
        music_library_sort=_choice(
            data.get("music_library_sort"), MUSIC_LIBRARY_SORTS, base.music_library_sort
        ),
        music_library_sort_desc=_as_bool(
            data.get("music_library_sort_desc"), base.music_library_sort_desc
        ),
    )


def load_player_prefs(path: str | Path | None = None) -> PlayerPrefs:
    p = Path(path) if path is not None else player_prefs_file()
    if not p.exists():
        return PlayerPrefs()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return PlayerPrefs()
    return normalize_player_prefs(data)


def save_player_prefs(prefs: PlayerPrefs, path: str | Path | None = None) -> None:
    prefs = normalize_player_prefs(asdict(prefs))
    _write_player_prefs(prefs, path)


def _write_player_prefs(prefs: PlayerPrefs, path: str | Path | None = None) -> None:
    p = Path(path) if path is not None else player_prefs_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(asdict(prefs), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def update_player_prefs(
    changes: dict, path: str | Path | None = None, *, base: PlayerPrefs | None = None
) -> PlayerPrefs:
    """字段级合并保存：读盘上最新偏好，只覆盖 changes 中列出的字段，避免旧快照把别人的设置写回旧值。

    base 仅在磁盘文件不存在/损坏时作为回退（测试里注入的 prefs 也能正常保存）。
    """
    p = Path(path) if path is not None else player_prefs_file()
    current: PlayerPrefs | None = None
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                current = normalize_player_prefs(data)
        except (OSError, json.JSONDecodeError):
            current = None
    if current is None:
        current = normalize_player_prefs(asdict(base)) if base is not None else PlayerPrefs()
    merged = asdict(current)
    for key, value in dict(changes).items():
        if key in merged:
            merged[key] = value
    updated = normalize_player_prefs(merged)
    _write_player_prefs(updated, p)
    return updated


def with_video_defaults_reset(base: PlayerPrefs) -> PlayerPrefs:
    """视频设置面板「恢复默认」只重置它展示/管理的视频与播放行为，保留音量、速度、音乐 EQ/模式/界面偏好。"""
    defaults = PlayerPrefs()
    preserved = {
        k: getattr(base, k)
        for k in (
            "volume", "music_volume", "video_speed", "music_play_mode",
            "music_playlists_sidebar_expanded", "music_library_sort", "music_library_sort_desc",
            "eq_enabled", "eq_preset", "eq_gains",
        )
    }
    return replace(defaults, **preserved)
