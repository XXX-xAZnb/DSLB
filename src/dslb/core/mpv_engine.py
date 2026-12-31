"""libmpv 播放内核封装（python-mpv + vendor/mpv/libmpv-2.dll）。

提供：D3D11 硬件解码 (hwdec=auto-safe)、gpu-next 渲染、HDR 直通/色调映射选项、
播放/暂停/seek/速度/音量/静音、状态查询与错误日志回调。QtMultimedia 作为缺失 DLL 时的回退。
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable

_MPV_MODULE = None
_IMPORT_ERROR: str | None = None
_IMPORT_TRIED = False


def vendor_mpv_dir() -> Path:
    env = os.environ.get("DSLB_MPV_DIR")
    if env:
        return Path(env).expanduser().resolve()
    # src/dslb/core/mpv_engine.py -> package vendor = ../vendor/mpv
    return Path(__file__).resolve().parents[1] / "vendor" / "mpv"


def libmpv_path() -> Path:
    return vendor_mpv_dir() / "libmpv-2.dll"


def _load_mpv_module():
    global _MPV_MODULE, _IMPORT_ERROR, _IMPORT_TRIED
    if _IMPORT_TRIED:
        return _MPV_MODULE
    _IMPORT_TRY = True
    _IMPORT_TRIED = True
    dll_dir = vendor_mpv_dir()
    dll = dll_dir / "libmpv-2.dll"
    if not dll.is_file():
        _IMPORT_ERROR = f"未找到 libmpv-2.dll：{dll}"
        return None
    try:
        if str(dll_dir) not in os.environ.get("PATH", ""):
            os.environ["PATH"] = str(dll_dir) + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(str(dll_dir))
            except OSError:
                pass
        import mpv  # type: ignore
        _MPV_MODULE = mpv
        _IMPORT_ERROR = None
    except Exception as exc:  # DLL 缺失/依赖不全
        _MPV_MODULE = None
        _IMPORT_ERROR = f"加载 libmpv 失败：{exc}"
    return _MPV_MODULE


def mpv_available() -> bool:
    return _load_mpv_module() is not None


def mpv_import_error() -> str:
    if not _IMPORT_TRIED:
        _load_mpv_module()
    return _IMPORT_ERROR or ""


def mpv_version() -> str:
    mod = _load_mpv_module()
    if mod is None:
        return ""
    try:
        return str(getattr(mod, "MPV", None) and mod.__dict__.get("MPV_VERSION", ""))
    except Exception:
        return ""


def close_mpv_safely(player, timeout: float = 2.0) -> None:
    """安全关闭 python-mpv 实例，避免直接 terminate() 的事件线程竞态。

    背景：python-mpv 的 terminate() 直接调用 mpv_terminate_destroy(handle) 后再 join 事件线程；
    在 Windows + 本仓库 libmpv 0.42 上，事件线程可能仍阻塞在 mpv_wait_event，偶发触发访问冲突
    （退出码 3221225477 / faulthandler 栈停在 mpv.py::_event_generator）。正确顺序：
      1) command("quit") 让 mpv 内核优雅退出；
      2) 等待事件线程收到 SHUTDOWN 并自然结束（_loop 会自行销毁 event handle）；
      3) 线程结束后再 terminate() 释放主 handle（此时 join 立即返回，不再与事件线程竞争）。
    若在事件线程内调用则只发 quit，由主线程稍后清理；超时仍未退出时兜底 terminate。
    """
    if player is None:
        return
    try:
        handle = getattr(player, "handle", None)
    except Exception:
        handle = None
    if handle is None:
        return
    thread = getattr(player, "_event_thread", None)
    if thread is not None and thread is threading.current_thread():
        try:
            player.command("quit")
        except Exception:
            pass
        return
    try:
        player.command("quit")
    except Exception:
        try:
            player.quit()
        except Exception:
            pass
    if thread is not None and thread.is_alive():
        try:
            thread.join(max(0.05, float(timeout)))
        except Exception:
            pass
    try:
        player.terminate()
    except Exception:
        pass
    if thread is not None and thread.is_alive():
        try:
            thread.join(1.0)
        except Exception:
            pass


class MpvEngine:
    """封装 python-mpv；不直接依赖 Qt，便于在 QtMultimedia 之外独立测试。"""

    def __init__(
        self,
        wid: int | None = None,
        *,
        audio_only: bool = False,
        log_callback: Callable[[str, str], None] | None = None,
        hdr_passthrough: bool = False,
        volume: float = 80.0,
        speed: float = 1.0,
        muted: bool = False,
    ):
        mod = _load_mpv_module()
        if mod is None:
            raise RuntimeError(_IMPORT_ERROR or "libmpv 不可用")
        self._mod = mod
        self._audio_only = bool(audio_only)
        self._log_callback = log_callback
        self._errors: list[str] = []
        self._terminated = False
        self._hdr_passthrough = bool(hdr_passthrough)
        opts = dict(
            config=False,
            terminal=False,
            input_default_bindings=False,
            input_vo_keyboard=False,
            osc=False,
            ytdl=False,
            keep_open="no",
            log_handler=self._on_log,
            loglevel="warn",
        )
        if self._audio_only:
            # 音乐播放器专用：不创建任何视频输出/窗口，只走音频输出（默认 WASAPI）。
            # keep_open=yes 让纯音频播完后仍停留在 EOF 状态（eof-reached 保持为真），
            # 否则 keep_open=no 会立刻卸载并回到 idle，120ms 轮询可能错过 EOF 导致不自动切歌。
            opts.update(vo="null", vid="no", keep_open="yes")
        else:
            if wid is None:
                raise ValueError("视频播放器需要有效的窗口句柄 wid")
            opts.update(
                wid=str(int(wid)),
                vo="gpu-next",
                gpu_api="d3d11",
                hwdec="auto-safe",
                tone_mapping="bt.2390",
                hdr_compute_peak="no",
                target_colorspace_hint="auto",
                d3d11_output_format="auto",
                sub_auto="fuzzy",
            )
        self._mpv = mod.MPV(**opts)
        try:
            self._mpv.volume = float(volume)
            self._mpv.mute = bool(muted)
            self._mpv.speed = float(speed)
        except Exception:
            pass
        if not self._audio_only:
            self.apply_hdr_mode(self._hdr_passthrough)

    # ------------------------------------------------------------- logging
    def _on_log(self, level: str, prefix: str, text: str) -> None:
        msg = str(text or "").strip()
        if not msg:
            return
        if level in ("fatal", "error"):
            self._errors.append(msg)
            if len(self._errors) > 20:
                del self._errors[:-20]
            if self._log_callback is not None:
                try:
                    self._log_callback(level, msg)
                except Exception:
                    pass

    def last_error(self) -> str:
        return self._errors[-1] if self._errors else ""

    def mpv_version(self) -> str:
        try:
            return str(getattr(self._mpv, "mpv_version", "") or "")
        except Exception:
            return ""

    # ------------------------------------------------------------- playback
    def load(self, path: str | Path, *, start_sec: float = 0.0, autoplay: bool = True) -> None:
        self.check_alive()
        opts: dict = {}
        if start_sec and start_sec > 0.3:
            opts["start"] = f"{float(start_sec):.3f}"
        try:
            self._mpv.loadfile(str(path), "replace", **opts)
        except Exception:
            self._mpv.loadfile(str(path), "replace")
        try:
            self._mpv.pause = not bool(autoplay)
        except Exception:
            pass

    def check_alive(self) -> None:
        if self._terminated or getattr(self._mpv, "handle", None) is None:
            raise RuntimeError("libmpv 已关闭")

    def play(self) -> None:
        self.check_alive()
        try:
            if bool(self._mpv.eof_reached):
                position = float(self._mpv.time_pos or 0.0)
                dur = float(self._mpv.duration or 0.0)
                if dur > 0 and position >= dur - 0.5:
                    self._mpv.command("seek", "0", "absolute", "exact")
        except Exception:
            pass
        try:
            self._mpv.pause = False
        except Exception:
            pass

    def pause(self) -> None:
        self.check_alive()
        self._mpv.pause = True

    def toggle_pause(self) -> None:
        self.check_alive()
        self._mpv.pause = not bool(self._mpv.pause)

    def is_paused(self) -> bool:
        try:
            return bool(self._mpv.pause)
        except Exception:
            return True

    def eof_reached(self) -> bool:
        try:
            return bool(self._mpv.eof_reached)
        except Exception:
            return False

    def core_idle(self) -> bool:
        try:
            return bool(self._mpv.core_idle)
        except Exception:
            return True

    def is_playing(self) -> bool:
        return not self.is_paused() and not self.core_idle() and not self.eof_reached()

    def stop(self) -> None:
        if self._terminated:
            return
        try:
            self._mpv.command("stop")
        except Exception:
            pass

    def terminate(self) -> None:
        if self._terminated:
            return
        self._terminated = True
        try:
            close_mpv_safely(self._mpv)
        except Exception:
            pass
        try:
            self._mpv = None
        except Exception:
            pass

    # -------------------------------------------------------------- queries
    def position_ms(self) -> int:
        try:
            t = self._mpv.time_pos
            return int(max(0.0, float(t)) * 1000) if t is not None else 0
        except Exception:
            return 0

    def duration_ms(self) -> int:
        try:
            d = self._mpv.duration
            return int(max(0.0, float(d)) * 1000) if d is not None else 0
        except Exception:
            return 0

    def time_pos(self) -> float | None:
        try:
            return float(self._mpv.time_pos) if self._mpv.time_pos is not None else None
        except Exception:
            return None

    def seek_ms(self, ms: int) -> None:
        self.check_alive()
        try:
            self._mpv.seek(max(0, int(ms)) / 1000.0, "absolute", "exact")
        except Exception:
            pass

    def seek_relative_ms(self, delta_ms: int) -> None:
        self.check_alive()
        try:
            self._mpv.seek(int(delta_ms) / 1000.0, "relative", "exact")
        except Exception:
            pass

    def set_speed(self, speed: float) -> None:
        self.check_alive()
        try:
            self._mpv.speed = float(speed)
        except Exception:
            pass

    def set_volume(self, volume: float) -> None:
        self.check_alive()
        try:
            self._mpv.volume = max(0.0, min(130.0, float(volume)))
        except Exception:
            pass

    def set_muted(self, muted: bool) -> None:
        self.check_alive()
        try:
            self._mpv.mute = bool(muted)
        except Exception:
            pass

    def get_prop(self, name: str, default=None):
        try:
            return self._mpv._get_property(name) if hasattr(self._mpv, "_get_property") else getattr(self._mpv, name)
        except Exception:
            return default

    # ---------------------------------------------------- tracks / subtitles / shots
    def track_list(self, kind: str | None = None) -> list[dict]:
        tracks = self.get_prop("track-list", [])
        out: list[dict] = []
        if not isinstance(tracks, list):
            return out
        for t in tracks:
            if not isinstance(t, dict):
                continue
            if kind and str(t.get("type") or "") != kind:
                continue
            out.append(dict(t))
        return out

    def current_track_id(self, kind: str):
        """返回当前选中的字幕/音轨 id；未选/关闭返回 None。"""
        val = self.get_prop("sid" if kind == "sub" else "aid")
        if val in (None, False, "no", "auto", 0):
            return None
        try:
            return int(val)
        except Exception:
            return val

    def set_subtitle_track(self, track_id) -> None:
        self.check_alive()
        if track_id in (None, 0, "no"):
            self._mpv._set_property("sid", "no")
            try:
                self._mpv._set_property("sub-visibility", False)
            except Exception:
                pass
        else:
            self._mpv._set_property("sid", int(track_id))
            try:
                self._mpv._set_property("sub-visibility", True)
            except Exception:
                pass

    def set_subtitle_visible(self, visible: bool) -> None:
        self.check_alive()
        try:
            self._mpv._set_property("sub-visibility", bool(visible))
        except Exception:
            pass

    def add_subtitle(self, path: str | Path, *, select: bool = True) -> None:
        self.check_alive()
        self._mpv.command("sub-add", str(path), "select" if select else "auto")
        try:
            self._mpv._set_property("sub-visibility", True)
        except Exception:
            pass

    def set_audio_track(self, track_id) -> None:
        self.check_alive()
        if track_id in (None, 0, "auto"):
            self._mpv._set_property("aid", "auto")
        else:
            self._mpv._set_property("aid", int(track_id))

    def set_aspect_mode(self, mode: str) -> None:
        """fit=适应窗口（留黑边） / fill=铺满窗口（裁切）；保持宽高比。"""
        self.check_alive()
        try:
            self._mpv._set_property("keepaspect", True)
            self._mpv._set_property("panscan", 1.0 if mode == "fill" else 0.0)
        except Exception:
            pass

    def apply_subtitle_style(self, font_size: float = 55.0, border_size: float = 3.0, pos: int = 100) -> None:
        """字幕样式（运行时可调）：字号 sub-font-size / 描边 sub-border-size / 底部位置 sub-pos。"""
        self.check_alive()
        try:
            self._mpv._set_property("sub-font-size", float(font_size))
            self._mpv._set_property("sub-border-size", float(border_size))
            self._mpv._set_property("sub-pos", int(pos))
        except Exception as exc:
            self._errors.append(f"字幕样式设置失败：{exc}")

    # ------------------------------------------------------------ HDR/info
    def set_equalizer(self, gains: list[float] | tuple[float, ...] | None = None) -> None:
        """音乐均衡器：把 10 段 dB 增益写为 mpv 原生 equalizer 滤镜链（空/全零则清空 af）。

        真实 Windows 实测 mpv 原生 `af = "equalizer=f=31:t=q:w=1.0:g=4.0,..."` 可多段串联，
        不产生错误；只用纯 mpv 属性，不依赖外部 lavfi/FFmpeg 配置。
        """
        if self._terminated or getattr(self, "_mpv", None) is None:
            return
        freqs = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
        try:
            if not gains:
                self._mpv.af = ""
                return
            parts: list[str] = []
            for i, freq in enumerate(freqs):
                try:
                    db = float(gains[i]) if i < len(gains) else 0.0
                except (TypeError, ValueError, IndexError):
                    db = 0.0
                db = max(-12.0, min(12.0, db))
                if abs(db) >= 0.05:
                    parts.append(f"equalizer=f={freq}:t=q:w=1.0:g={db:.1f}")
            self._mpv.af = ",".join(parts)
        except Exception as exc:
            self._errors.append(f"均衡器设置失败：{exc}")

    def apply_hdr_mode(self, passthrough: bool) -> None:
        """HDR 直通：需 Windows 系统 HDR 已开启；关闭时用 BT.2390 色调映射到 SDR。"""
        self._hdr_passthrough = bool(passthrough)
        if self._terminated or getattr(self, "_mpv", None) is None:
            return
        try:
            if passthrough:
                self._mpv._set_property("target-colorspace-hint", "yes")
                self._mpv._set_property("target-trc", "pq")
                self._mpv._set_property("target-prim", "bt.2020")
                self._mpv._set_property("target-peak", "10000")
                self._mpv._set_property("tone-mapping", "bt.2390")
                self._mpv._set_property("d3d11-output-format", "auto")
            else:
                self._mpv._set_property("target-colorspace-hint", "auto")
                self._mpv._set_property("target-trc", "auto")
                self._mpv._set_property("target-prim", "auto")
                self._mpv._set_property("target-peak", "auto")
                self._mpv._set_property("tone-mapping", "bt.2390")
                self._mpv._set_property("hdr-compute-peak", "no")
        except Exception as exc:
            self._errors.append(f"HDR 选项设置失败：{exc}")

    def hdr_passthrough(self) -> bool:
        return self._hdr_passthrough

    def video_info(self) -> dict:
        """当前视频流参数（HDR 判定/角标显示用）。"""
        info: dict = {}
        for key in (
            "video-codec", "video-params/gamma", "video-params/primaries", "video-params/pixelformat",
            "video-params/sig-peak", "video-params/colorlevels", "video-params/w", "video-params/h",
            "hwdec-current", "vo-configured", "video-format", "video-target-params",
        ):
            try:
                val = self._mpv._get_property(key)
            except Exception:
                val = None
            if val is not None:
                info[key] = val
        return info
