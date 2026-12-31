"""音乐中心 · 在线音乐 POC（网易云音乐）：登录、歌单/喜爱、搜索、播放、下载入库。"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from PySide6.QtCore import (
    QObject, QPointF, QRunnable, QSize, Qt, QThread, QThreadPool, QTimer, Signal,
)
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea,
    QStackedWidget, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from ..core.catalog import Catalog
from ..core.importer import ImportService
from ..core.music_download import download_track, remove_staging_file
from ..core.music_providers import PLATFORM_LABELS, platform_label, make_music_client
from ..core.netease_music import (
    LEVEL_INFO, NeteaseAccount, NeteaseClient, NeteaseError, NeteasePlaylist,
    NeteaseStream, NeteaseTrack, levels_from_qualities, quality_summary, _DEFAULT_UA,
)
from .music_player_dialog import MusicTrack, _fmt_ms
from .endfield import THEMES


class NeteaseCookieDialog(QDialog):
    """手动粘贴 Cookie：验证成功后由客户端用 DPAPI 加密保存。"""

    def __init__(self, client: NeteaseClient, parent=None):
        super().__init__(parent)
        self.client = client
        self.account: NeteaseAccount | None = None
        self.setWindowTitle("导入网易云 Cookie")
        self.setModal(True)
        self.setMinimumWidth(540)
        lay = QVBoxLayout(self)
        hint = QLabel(
            "在网易云音乐网页版登录后，复制请求里的 Cookie（必须包含 MUSIC_U）。"
            "凭据只会用 Windows DPAPI 加密保存到本机 DSLB_HOME，不写入资料库或日志。",
            self,
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.edit = QPlainTextEdit(self)
        self.edit.setPlaceholderText("MUSIC_U=…; __csrf=…")
        self.edit.setMinimumHeight(130)
        lay.addWidget(self.edit)
        self.error_label = QLabel("", self)
        self.error_label.setObjectName("musicOnlineError")
        self.error_label.setWordWrap(True)
        lay.addWidget(self.error_label)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setObjectName("musicOverlayGhostBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        row.addWidget(self.btn_cancel)
        self.btn_ok = QPushButton("导入并验证", self)
        self.btn_ok.setObjectName("musicOnlinePrimaryBtn")
        self.btn_ok.setAutoDefault(False)
        self.btn_ok.clicked.connect(self._submit)
        row.addWidget(self.btn_ok)
        lay.addLayout(row)

    def _submit(self) -> None:
        self.error_label.setText("")
        text = self.edit.toPlainText().strip()
        if not text:
            self.error_label.setText("请粘贴 Cookie")
            return
        self.btn_ok.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.account = self.client.import_cookie(text)
        except NeteaseError as exc:
            self.error_label.setText(str(exc))
            return
        except Exception as exc:  # pragma: no cover - defensive
            self.error_label.setText(f"导入失败：{exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()
            self.btn_ok.setEnabled(True)
        self.edit.clear()
        self.accept()


class NeteaseLoginDialog(QDialog):
    """扫码登录：展示二维码并轮询；也提供手动 Cookie 兜底入口。"""

    def __init__(self, client: NeteaseClient, parent=None, *, poll_interval_ms: int = 1600):
        super().__init__(parent)
        self.client = client
        self.account: NeteaseAccount | None = None
        self.qr_key = ""
        self.qr_png = b""
        self._finalized = False
        self._poll_failures = 0
        platform = str(getattr(client, "platform", "netease") or "netease")
        label = PLATFORM_LABELS.get(platform, "网易云音乐")
        app_hint = {
            "netease": "打开手机网易云音乐 → 扫一扫 → 在手机上确认登录。",
            "qqmusic": "打开手机 QQ → 扫一扫 → 在手机上确认登录（QQ音乐授权）。",
            "kugou": "打开手机酷狗音乐 → 扫一扫 → 在手机上确认登录。",
            "kuwo": "打开微信 → 扫一扫 → 在手机上确认登录（酷我音乐网页授权）。",
        }.get(platform, "使用手机 App 扫码并在手机上确认登录。")
        self.setWindowTitle(f"{label} · 扫码登录")
        self.setModal(True)
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        self.title_label = QLabel(f"使用{label}扫码登录", self)
        self.title_label.setObjectName("musicOverlaySection")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.title_label)
        self.qr_label = QLabel("正在生成二维码…", self)
        self.qr_label.setObjectName("musicLoginQr")
        self.qr_label.setFixedSize(260, 260)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.qr_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.status_label = QLabel("等待扫码…", self)
        self.status_label.setObjectName("musicOnlineAccount")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)
        hint = QLabel(f"{app_hint}二维码约 3 分钟有效。", self)
        hint.setObjectName("musicOverlayHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        lay.addWidget(hint)
        row = QHBoxLayout()
        self.btn_refresh = QPushButton("刷新二维码", self)
        self.btn_refresh.setObjectName("musicOverlayGhostBtn")
        self.btn_refresh.setAutoDefault(False)
        self.btn_refresh.clicked.connect(self._start_qr)
        row.addWidget(self.btn_refresh)
        self.btn_cookie = QPushButton("手动导入 Cookie…", self)
        self.btn_cookie.setObjectName("musicOverlayGhostBtn")
        self.btn_cookie.setAutoDefault(False)
        self.btn_cookie.clicked.connect(self._manual_cookie)
        self.btn_cookie.setVisible(platform == "netease")
        row.addWidget(self.btn_cookie)
        row.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setObjectName("musicOverlayGhostBtn")
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        row.addWidget(self.btn_cancel)
        lay.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(max(200, int(poll_interval_ms)))
        self._timer.timeout.connect(self._poll)
        self._start_qr()

    def _cancel_qr(self) -> None:
        self._timer.stop()
        if self.qr_key:
            try:
                self.client.qr_cancel(self.qr_key)
            except Exception:
                pass
            self.qr_key = ""

    def _start_qr(self) -> None:
        self._cancel_qr()
        self.account = None
        self._poll_failures = 0
        self.qr_label.setPixmap(QPixmap())
        self.qr_label.setText("正在生成二维码…")
        self.status_label.setText("正在生成二维码…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            session = self.client.qr_start()
        except NeteaseError as exc:
            self.status_label.setText(f"无法生成二维码：{exc}")
            self.qr_label.setText("二维码不可用")
            return
        except Exception as exc:  # pragma: no cover - defensive
            self.status_label.setText(f"无法生成二维码：{exc}")
            self.qr_label.setText("二维码不可用")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.qr_key = session.key
        self.qr_png = session.image_png
        pix = QPixmap()
        if pix.loadFromData(session.image_png, "PNG"):
            self.qr_label.setPixmap(pix.scaled(
                QSize(240, 240), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
        else:
            self.qr_label.setText("二维码图片解码失败")
        self.status_label.setText("等待扫码…")
        self._timer.start()

    def _poll(self) -> None:
        if not self.qr_key or self._finalized:
            return
        key = self.qr_key
        try:
            status, account = self.client.qr_poll(key)
        except NeteaseError as exc:
            message = str(exc)
            if "风控" in message:
                self._timer.stop()
                self._qr_key = ""
                self.status_label.setText(f"扫码登录失败：{message}")
                self.qr_label.setText("扫码登录不可用\n请使用「手动导入 Cookie」")
                return
            # 网络波动/临时接口错误不能永久停止轮询：手机已授权时继续等下一次 803。
            self._poll_failures += 1
            self.status_label.setText(f"网络波动，正在重试扫码状态…（{message}）")
            return
        except Exception as exc:  # pragma: no cover - defensive
            self._poll_failures += 1
            self.status_label.setText(f"扫码状态查询异常，正在重试…（{exc}）")
            return
        self._poll_failures = 0
        if status == "waiting":
            self.status_label.setText("等待扫码…")
        elif status == "scanned":
            self.status_label.setText("已扫码，请在手机上确认登录…")
        elif status == "confirmed" and account is not None:
            self._timer.stop()
            self._finalized = True
            self.account = account
            who = account.nickname or account.userid
            self.status_label.setText(f"登录成功：{who}" if who else "登录成功")
            self.accept()
        elif status == "expired":
            self._timer.stop()
            self.qr_key = ""
            self.qr_label.setText("二维码已过期\n请点击下方「刷新二维码」")
            self.status_label.setText("二维码已过期，请刷新二维码")

    def _manual_cookie(self) -> None:
        dlg = NeteaseCookieDialog(self.client, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.account is not None:
            self._cancel_qr()
            self.account = dlg.account
            self._finalized = True
            self.accept()

    def done(self, result: int) -> None:  # noqa: N802
        if result != int(QDialog.DialogCode.Accepted) or not self._finalized:
            self._cancel_qr()
        else:
            self._timer.stop()
        super().done(result)


class OnlineDownloadWorker(QThread):
    """后台下载→校验→写标签→自动入库；每个曲目完成即报告，全部结束再汇总。"""

    track_started = Signal(int, str)
    track_progress = Signal(int, int, int)
    track_finished = Signal(int, dict)
    all_finished = Signal(list)

    def __init__(self, client, tracks: list[NeteaseTrack], vault_root: str | Path, parent=None):
        super().__init__(parent)
        self.client = client
        self.tracks = list(tracks)
        self.vault_root = Path(vault_root)
        self._cancel_event = threading.Event()
        self._response_lock = threading.Lock()
        self._active_response = None

    def cancel(self) -> None:
        self._cancel_event.set()
        with self._response_lock:
            resp = self._active_response
        if resp is not None:
            try:
                resp.close()  # 打断阻塞中的 socket 读取，避免退出时同步等满超时
            except Exception:
                pass

    def _remember_response(self, resp) -> None:
        with self._response_lock:
            self._active_response = resp
        if self._cancel_event.is_set():
            try:
                resp.close()
            except Exception:
                pass

    def _clear_response(self) -> None:
        with self._response_lock:
            self._active_response = None

    def run(self) -> None:
        results: list[dict] = []
        staging = self.vault_root / ".vault" / "staging" / "downloads" / "netease"
        catalog = None
        try:
            catalog = Catalog(self.vault_root / ".vault" / "catalog.db")
            for idx, track in enumerate(self.tracks):
                if self._cancel_event.is_set():
                    result = {"ok": False, "status": "cancelled", "title": track.title, "artist": track.artist, "error": "已取消"}
                    results.append(result)
                    self.track_finished.emit(idx, result)
                    continue
                self.track_started.emit(idx, track.title)
                path: Path | None = None
                try:
                    def _progress(done: int, total: int, i: int = idx) -> None:
                        self.track_progress.emit(i, int(done), int(total))
                        if self._cancel_event.is_set():
                            raise RuntimeError("下载已取消")

                    meta_out: dict = {}
                    path, stream = download_track(
                        self.client, track, staging, progress=_progress, meta_out=meta_out,
                        cancel_event=self._cancel_event, on_response=self._remember_response,
                    )
                    if self._cancel_event.is_set():
                        raise RuntimeError("下载已取消")
                    report = ImportService(catalog, self.vault_root).import_paths(
                        [path], kind="music", title=track.title,
                    )
                    if report.errors:
                        raise RuntimeError(report.errors[0].message or "导入资料库失败")
                    outcome = report.outcomes[0] if report.outcomes else None
                    item_id = str((outcome.item_id if outcome else "") or (report.item_ids[0] if report.item_ids else "") or "")
                    asset_id = outcome.asset_id if outcome is not None else None
                    if item_id and meta_out:
                        meta_patch = {
                            k: v for k, v in meta_out.items()
                            if v not in (None, "", [], {})
                        }
                        try:
                            catalog.merge_item_meta(item_id, meta_patch)
                        except Exception:
                            pass
                        if asset_id is not None:
                            try:
                                catalog.update_asset_meta(int(asset_id), meta_patch)
                            except Exception:
                                pass
                    status = "imported" if report.copied else "duplicate"
                    result = {
                        "ok": True, "status": status, "title": track.title,
                        "artist": track.artist, "quality": stream.quality,
                        "level": stream.level, "fmt": stream.fmt, "size": stream.size,
                        "item_id": item_id, "asset_id": asset_id,
                        "metadata_packaged": bool(meta_out),
                        "has_cover": bool(meta_out.get("cover_embedded")),
                        "has_lyrics": bool(meta_out.get("lyrics")),
                        "message": "已入库" if status == "imported" else "资料库已存在同文件",
                    }
                except Exception as exc:
                    if self._cancel_event.is_set():
                        result = {
                            "ok": False, "status": "cancelled", "title": track.title,
                            "artist": track.artist, "error": "已取消",
                        }
                    else:
                        result = {
                            "ok": False, "status": "error", "title": track.title,
                            "artist": track.artist, "error": str(exc),
                        }
                finally:
                    self._clear_response()
                    if path is not None:
                        remove_staging_file(path)
                results.append(result)
                self.track_finished.emit(idx, result)
        except Exception as exc:  # pragma: no cover - infrastructure failure
            results.append({"ok": False, "status": "error", "title": "", "artist": "", "error": str(exc)})
        finally:
            if catalog is not None:
                try:
                    catalog.close()
                except Exception:
                    pass
        self.all_finished.emit(results)



class _CoverSignals(QObject):
    loaded = Signal(str, object)


class _CoverJob(QRunnable):
    """后台取歌单/推荐封面（urllib 走系统代理；不阻塞 UI）。"""

    def __init__(self, url: str, signals: _CoverSignals, timeout: float = 8.0):
        super().__init__()
        self.url = str(url or "")
        self.signals = signals
        self.timeout = float(timeout)
        self.setAutoDelete(True)

    def run(self) -> None:  # pragma: no cover - 线程异步，测试用缓存/假图验证
        data = None
        try:
            if self.url.lower().startswith(("http://", "https://")):
                req = urllib.request.Request(
                    self.url,
                    headers={"User-Agent": _DEFAULT_UA, "Referer": "https://music.163.com/"},
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    if not ctype or ctype.startswith("image/"):
                        raw = resp.read(4 * 1024 * 1024 + 1)
                        if raw and len(raw) <= 4 * 1024 * 1024:
                            data = raw
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError, ValueError):
            data = None
        try:
            self.signals.loaded.emit(self.url, data)
        except RuntimeError:
            pass


class PlaylistTile(QFrame):
    """带封面的平台歌单磁贴：平台来源、歌单名、曲目数、查看与加入我的歌单。"""

    open_requested = Signal(object)
    import_requested = Signal(object)

    def __init__(self, playlist: NeteasePlaylist, *, role: str = "account", imported: bool = False, parent=None):
        super().__init__(parent)
        self.playlist = playlist
        self.role = role
        self.imported = bool(imported)
        self.setObjectName("musicOnlineTile")
        self.setFixedWidth(184)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(5)
        self.cover_button = QPushButton("♪", self)
        self.cover_button.setObjectName("musicOnlineCoverButton")
        self.cover_button.setFixedSize(166, 166)
        self.cover_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cover_button.setToolTip(f"查看歌单：{playlist.name}")
        self.cover_button.clicked.connect(lambda: self.open_requested.emit(self.playlist))
        lay.addWidget(self.cover_button, 0, Qt.AlignmentFlag.AlignHCenter)
        label = PLATFORM_LABELS.get(str(getattr(playlist, "platform", "netease") or "netease"), "网易云音乐")
        if role == "daily":
            badge = f"{label} · 每日推荐"
        elif role == "recommend":
            badge = f"{label} · 平台推荐"
        elif playlist.is_favorite:
            badge = f"{label} · {'我的收藏' if label == '酷我音乐' else '我喜欢的音乐'}"
        else:
            badge = f"{label} · 账号歌单"
        self.badge_label = QLabel(badge, self)
        self.badge_label.setObjectName("musicOnlineTileBadge")
        lay.addWidget(self.badge_label)
        self.title_label = QLabel(playlist.name, self)
        self.title_label.setObjectName("musicOnlineTileTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setFixedHeight(40)
        self.title_label.setToolTip(playlist.name)
        lay.addWidget(self.title_label)
        meta = f"{playlist.track_count} 首 · {playlist.creator or label}"
        self.meta_label = QLabel(meta, self)
        self.meta_label.setObjectName("musicOnlineTileMeta")
        self.meta_label.setToolTip(meta)
        self.meta_label.setFixedHeight(18)
        lay.addWidget(self.meta_label)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.btn_view = QPushButton("查看", self)
        self.btn_view.setObjectName("musicOnlineSmallGhostBtn")
        self.btn_view.setAutoDefault(False)
        self.btn_view.clicked.connect(lambda: self.open_requested.emit(self.playlist))
        row.addWidget(self.btn_view)
        self.btn_import = QPushButton("加入我的歌单", self)
        self.btn_import.setObjectName("musicOnlineSmallPrimaryBtn")
        self.btn_import.setAutoDefault(False)
        self.btn_import.clicked.connect(lambda: self.import_requested.emit(self.playlist))
        row.addWidget(self.btn_import, 1)
        lay.addLayout(row)
        self.set_imported(self.imported)

    def set_imported(self, imported: bool) -> None:
        self.imported = bool(imported)
        if self.imported:
            self.btn_import.setText("已加入")
            self.btn_import.setEnabled(False)
            self.btn_import.setToolTip("已在本地「我的歌单」中")
        else:
            self.btn_import.setText("加入我的歌单")
            self.btn_import.setEnabled(True)
            self.btn_import.setToolTip("把这张平台歌单加入本地「我的歌单」")


class OnlineMusicPage(QWidget):
    """音乐中心 · 在线音乐：平台搜索入口 + 封面歌单磁贴 + 歌单导入本地。"""

    library_changed = Signal()
    download_finished = Signal(str)

    def __init__(
        self, controller, catalog, vault_root, theme: str = "light", *,
        client: NeteaseClient | None = None, parent=None,
    ):
        super().__init__(parent)
        self.controller = controller
        self.catalog = catalog
        self.root = Path(vault_root)
        self._theme = theme
        self.client = client if client is not None else NeteaseClient()
        self._selected_platform = str(getattr(self.client, "platform", "netease") or "netease")
        if self._selected_platform not in PLATFORM_LABELS:
            self._selected_platform = "netease"
        self._clients: dict[str, object] = {self._selected_platform: self.client}
        self._account = self.client.saved_account()
        self._playlists: list[NeteasePlaylist] = []
        self._recommended: list[NeteasePlaylist] = []
        self._daily_playlist: NeteasePlaylist | None = None
        self._daily_tracks: list[NeteaseTrack] = []
        self._daily_error = ""
        self._account_error = ""
        self._recommended_error = ""
        self._tracks: list[NeteaseTrack] = []
        self._current_playlist: NeteasePlaylist | None = None
        self._source_mode = ""
        self._source_name = ""
        self._search_query = ""
        self._search_offset = 0
        self._has_more = False
        self._url_cache: dict[str, tuple[float, NeteaseStream]] = {}
        self._downloaded_map: dict[str, int] = {}
        self._download_thread: OnlineDownloadWorker | None = None
        self._download_total = 0
        self._download_tracks: list[NeteaseTrack] = []
        self._cover_cache: dict[str, QPixmap] = {}
        self._cover_waiters: dict[str, list[tuple[QPushButton, int]]] = {}
        self._cover_pending: set[str] = set()
        self._cover_jobs: list[_CoverJob] = []
        self._cover_pool = QThreadPool(self)
        self._cover_pool.setMaxThreadCount(3)
        self._cover_signals = _CoverSignals(self)
        self._cover_signals.loaded.connect(self._on_cover_loaded)
        self._account_tiles: list[PlaylistTile] = []
        self._recommend_tiles: list[PlaylistTile] = []
        self._home_loaded = False
        self._refresh_downloaded_map()
        self._build_ui()
        self.controller.set_online_resolver(self._resolve_track_url, background=True)
        self.controller.current_changed.connect(self._on_controller_current_changed)
        self.controller.online_play_failed.connect(self._on_controller_online_play_failed)
        self._update_account_ui()
        self._update_controls()
        self._update_import_button()

    # ------------------------------------------------------------- build
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        bar = QFrame(self)
        bar.setObjectName("musicOnlineBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(12, 8, 12, 8)
        bl.setSpacing(8)
        brand = QLabel("网易云音乐", bar)
        self.lbl_brand = brand
        brand.setObjectName("musicOverlaySection")
        bl.addWidget(brand)
        self.lbl_account = QLabel("未登录", bar)
        self.lbl_account.setObjectName("musicOnlineAccount")
        bl.addWidget(self.lbl_account, 1)
        self.btn_scan_login = QPushButton("扫码登录", bar)
        self.btn_scan_login.setObjectName("musicOnlinePrimaryBtn")
        self.btn_scan_login.setAutoDefault(False)
        self.btn_scan_login.clicked.connect(self._open_login_dialog)
        bl.addWidget(self.btn_scan_login)
        self.btn_cookie_login = QPushButton("导入 Cookie", bar)
        self.btn_cookie_login.setObjectName("musicOverlayGhostBtn")
        self.btn_cookie_login.setAutoDefault(False)
        self.btn_cookie_login.clicked.connect(self._open_cookie_dialog)
        bl.addWidget(self.btn_cookie_login)
        self.btn_refresh_online = QPushButton("刷新", bar)
        self.btn_refresh_online.setObjectName("musicOverlayGhostBtn")
        self.btn_refresh_online.setAutoDefault(False)
        self.btn_refresh_online.clicked.connect(self._on_refresh_clicked)
        bl.addWidget(self.btn_refresh_online)
        self.btn_logout_online = QPushButton("退出登录", bar)
        self.btn_logout_online.setObjectName("musicOnlineDangerBtn")
        self.btn_logout_online.setAutoDefault(False)
        self.btn_logout_online.clicked.connect(self._on_logout_clicked)
        bl.addWidget(self.btn_logout_online)
        root.addWidget(bar)
        root.addWidget(self._build_platform_bar())
        root.addWidget(self._build_search_bar())

        self.content_stack = QStackedWidget(self)
        self.home_page = self._build_home_page()
        self.detail_page = self._build_detail_page()
        self.content_stack.addWidget(self.home_page)
        self.content_stack.addWidget(self.detail_page)
        self.content_stack.setCurrentWidget(self.home_page)
        root.addWidget(self.content_stack, 1)

    def _build_platform_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("musicPlatformBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(12, 4, 12, 4)
        row.setSpacing(6)
        hint = QLabel("音乐平台", bar)
        hint.setObjectName("musicOverlayHint")
        row.addWidget(hint)
        self._platform_buttons: dict[str, QPushButton] = {}
        for key in ("netease", "qqmusic", "kugou", "kuwo"):
            btn = QPushButton(PLATFORM_LABELS[key], bar)
            btn.setObjectName("musicPlatformChip")
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setToolTip(f"切换到 {PLATFORM_LABELS[key]}")
            btn.clicked.connect(lambda _checked=False, plat=key: self._switch_platform(plat))
            row.addWidget(btn)
            self._platform_buttons[key] = btn
        row.addStretch(1)
        self.lbl_platform_note = QLabel("网易云：账号歌单/推荐；其他平台：公开搜索/热歌单", bar)
        self.lbl_platform_note.setObjectName("musicOverlayHint")
        row.addWidget(self.lbl_platform_note)
        return bar

    def _build_search_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("musicOnlineSearchBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(12, 4, 12, 4)
        row.setSpacing(6)
        self.search_edit = QLineEdit(bar)
        self.search_edit.setObjectName("musicOnlineSearch")
        self.search_edit.setPlaceholderText("搜索网易云歌曲、歌手、专辑…（流媒体搜索入口）")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.returnPressed.connect(self._on_search)
        row.addWidget(self.search_edit, 1)
        self.btn_search = QPushButton("搜索", bar)
        self.btn_search.setObjectName("musicOnlinePrimaryBtn")
        self.btn_search.setAutoDefault(False)
        self.btn_search.clicked.connect(self._on_search)
        row.addWidget(self.btn_search)
        self.btn_more = QPushButton("更多", bar)
        self.btn_more.setObjectName("musicOverlayGhostBtn")
        self.btn_more.setAutoDefault(False)
        self.btn_more.setToolTip("加载更多搜索结果")
        self.btn_more.clicked.connect(self._on_search_more)
        row.addWidget(self.btn_more)
        return bar

    def _build_home_page(self) -> QWidget:
        scroll = QScrollArea(self)
        scroll.setObjectName("musicOnlineHomeScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget(scroll)
        host.setObjectName("musicOnlineHome")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(12, 8, 12, 12)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.lbl_account_section = QLabel("账号歌单", host)
        self.lbl_account_section.setObjectName("musicOverlaySection")
        head.addWidget(self.lbl_account_section)
        self.lbl_account_hint = QLabel("网易云音乐 · 平台歌单，点击封面查看，或一键加入本地「我的歌单」", host)
        self.lbl_account_hint.setObjectName("musicOverlayHint")
        head.addWidget(self.lbl_account_hint, 1)
        self.btn_refresh_playlists = QPushButton("刷新歌单", host)
        self.btn_refresh_playlists.setObjectName("musicOverlayGhostBtn")
        self.btn_refresh_playlists.setAutoDefault(False)
        self.btn_refresh_playlists.clicked.connect(self._refresh_playlists)
        head.addWidget(self.btn_refresh_playlists)
        lay.addLayout(head)
        self.account_grid_host = QWidget(host)
        self.account_grid = QGridLayout(self.account_grid_host)
        self.account_grid.setContentsMargins(0, 0, 0, 0)
        self.account_grid.setHorizontalSpacing(12)
        self.account_grid.setVerticalSpacing(12)
        lay.addWidget(self.account_grid_host)
        self.lbl_account_empty = QLabel("登录后显示账号歌单与「我喜欢的音乐」", host)
        self.lbl_account_empty.setObjectName("musicOverlayHint")
        self.lbl_account_empty.setWordWrap(True)
        lay.addWidget(self.lbl_account_empty)

        reco_head = QHBoxLayout()
        reco_head.setSpacing(8)
        self.lbl_recommend_section = QLabel("平台推荐", host)
        self.lbl_recommend_section.setObjectName("musicOverlaySection")
        reco_head.addWidget(self.lbl_recommend_section)
        self.lbl_recommend_hint = QLabel("网易云音乐 · 算法推荐歌单（可查看/加入我的歌单）", host)
        self.lbl_recommend_hint.setObjectName("musicOverlayHint")
        reco_head.addWidget(self.lbl_recommend_hint, 1)
        lay.addLayout(reco_head)
        self.recommend_grid_host = QWidget(host)
        self.recommend_grid = QGridLayout(self.recommend_grid_host)
        self.recommend_grid.setContentsMargins(0, 0, 0, 0)
        self.recommend_grid.setHorizontalSpacing(12)
        self.recommend_grid.setVerticalSpacing(12)
        lay.addWidget(self.recommend_grid_host)
        self.lbl_recommend_empty = QLabel("暂无推荐歌单（登录或刷新后重试）", host)
        self.lbl_recommend_empty.setObjectName("musicOverlayHint")
        self.lbl_recommend_empty.setWordWrap(True)
        lay.addWidget(self.lbl_recommend_empty)
        lay.addStretch(1)
        scroll.setWidget(host)
        self.home_scroll = scroll
        return scroll

    def _build_detail_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        action_row = QHBoxLayout()
        action_row.setSpacing(6)
        self.btn_back_home = QPushButton("← 返回歌单", page)
        self.btn_back_home.setObjectName("musicOverlayGhostBtn")
        self.btn_back_home.setAutoDefault(False)
        self.btn_back_home.setToolTip("返回账号歌单/平台推荐磁贴")
        self.btn_back_home.clicked.connect(self._show_home)
        action_row.addWidget(self.btn_back_home)
        self.lbl_source = QLabel("", page)
        self.lbl_source.setObjectName("musicOverlaySection")
        action_row.addWidget(self.lbl_source, 1)
        self.btn_import_current = QPushButton("＋ 加入我的歌单", page)
        self.btn_import_current.setObjectName("musicOnlinePrimaryBtn")
        self.btn_import_current.setAutoDefault(False)
        self.btn_import_current.clicked.connect(self._on_import_current_clicked)
        action_row.addWidget(self.btn_import_current)
        self.btn_play_all = QPushButton("播放全部", page)
        self.btn_play_all.setObjectName("musicOnlinePrimaryBtn")
        self.btn_play_all.setAutoDefault(False)
        self.btn_play_all.clicked.connect(lambda: self._on_play_clicked(all_tracks=True))
        action_row.addWidget(self.btn_play_all)
        self.btn_play_selected = QPushButton("播放所选", page)
        self.btn_play_selected.setObjectName("musicOverlayGhostBtn")
        self.btn_play_selected.setAutoDefault(False)
        self.btn_play_selected.clicked.connect(lambda: self._on_play_clicked(all_tracks=False))
        action_row.addWidget(self.btn_play_selected)
        self.btn_download_selected = QPushButton("下载所选", page)
        self.btn_download_selected.setObjectName("musicOverlayGhostBtn")
        self.btn_download_selected.setAutoDefault(False)
        self.btn_download_selected.clicked.connect(lambda: self._on_download_clicked(all_tracks=False))
        action_row.addWidget(self.btn_download_selected)
        self.btn_download_all = QPushButton("下载全部", page)
        self.btn_download_all.setObjectName("musicOverlayGhostBtn")
        self.btn_download_all.setAutoDefault(False)
        self.btn_download_all.clicked.connect(lambda: self._on_download_clicked(all_tracks=True))
        action_row.addWidget(self.btn_download_all)
        lay.addLayout(action_row)

        self.track_stack = QStackedWidget(page)
        self.track_table = QTableWidget(0, 6, page)
        self.track_table.setObjectName("musicOnlineTable")
        self.track_table.setHorizontalHeaderLabels(["歌曲", "歌手", "专辑", "时长", "音质", "状态"])
        self.track_table.verticalHeader().setVisible(False)
        self.track_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.track_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.track_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.track_table.setAlternatingRowColors(True)
        self.track_table.setShowGrid(False)
        header = self.track_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 128), (2, 128), (3, 66), (4, 124), (5, 118)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.track_table.setColumnWidth(col, width)
        self.track_table.cellDoubleClicked.connect(self._on_track_double_clicked)
        self.track_table.itemSelectionChanged.connect(self._update_controls)
        self.track_stack.addWidget(self.track_table)
        self.empty_label = QLabel(
            "登录后可从账号歌单磁贴选择歌单，或在上方搜索歌曲", page,
        )
        self.empty_label.setObjectName("musicOverlayEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.track_stack.addWidget(self.empty_label)
        self.track_stack.setCurrentWidget(self.empty_label)
        lay.addWidget(self.track_stack, 1)
        self.lbl_progress = QLabel("", page)
        self.lbl_progress.setObjectName("musicOnlineAccount")
        self.lbl_progress.setWordWrap(True)
        lay.addWidget(self.lbl_progress)

        return page

    # ------------------------------------------------------------- state/ui
    def apply_theme(self, theme: str) -> None:
        self._theme = theme if theme in THEMES else "light"

    def on_shown(self) -> None:
        saved = self.client.saved_account()
        if saved.logged_in and not self._account.logged_in:
            self._account = saved
        self._update_account_ui()
        self._refresh_downloaded_map()
        if not self._home_loaded:
            QTimer.singleShot(0, self._refresh_playlists)
        else:
            self._update_tile_imported()
        self._update_controls()

    def client_for_platform(self, platform: str):
        key = str(platform or "netease").strip() or "netease"
        if key == self._selected_platform:
            self._clients[key] = self.client
            return self.client
        if key in self._clients:
            return self._clients[key]
        client = make_music_client(key)
        self._clients[key] = client
        return client

    def fetch_playlist_for_refresh(self, platform: str, source_playlist_id: str):
        client = self.client_for_platform(platform)
        if str(source_playlist_id or "").startswith("daily:"):
            if not hasattr(client, "fetch_daily_playlist"):
                raise NeteaseError(f"{platform_label(platform)}每日推荐刷新暂未接入")
            return client.fetch_daily_playlist()
        if not hasattr(client, "fetch_playlist_tracks"):
            raise NeteaseError(f"{platform_label(platform)}歌单刷新暂未接入")
        return client.fetch_playlist_tracks(source_playlist_id)

    def _update_platform_buttons(self) -> None:
        for key, btn in self._platform_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key == self._selected_platform)
            btn.blockSignals(False)
        self.lbl_brand.setText(platform_label(self._selected_platform))
        self.lbl_platform_note.setText(
            "各平台：平台推荐/每日推荐；账号登录后可读取账号歌单（酷我个人歌单暂未接入）"
        )

    def _switch_platform(self, platform: str) -> None:
        key = str(platform or "netease").strip()
        if key not in PLATFORM_LABELS:
            return
        if key == self._selected_platform:
            self._update_platform_buttons()
            return
        new_client = self.client_for_platform(key)
        self._selected_platform = key
        self.client = new_client
        self._account = self.client.saved_account()
        self._playlists = []
        self._recommended = []
        self._daily_playlist = None
        self._daily_tracks = []
        self._daily_error = ""
        self._account_error = ""
        self._recommended_error = ""
        self._current_playlist = None
        self._source_mode = ""
        self._source_name = ""
        self._search_query = ""
        self._search_offset = 0
        self._has_more = False
        self._home_loaded = False
        self._set_tracks([], "")
        self._update_platform_buttons()
        self._update_account_ui()
        self._rebuild_home_tiles()
        self.content_stack.setCurrentWidget(self.home_page)
        self._refresh_playlists()

    def _set_status(self, text: str) -> None:
        self.lbl_progress.setText(str(text or ""))

    def _update_account_ui(self) -> None:
        logged = bool(self._account.logged_in)
        supports_account = bool(getattr(self.client, "supports_account", self._selected_platform == "netease"))
        label = platform_label(self._selected_platform)
        self._update_platform_buttons()
        if supports_account and logged:
            name = self._account.nickname or f"{label}用户"
            self.lbl_account.setText(f"已登录：{name}  ·  ID {self._account.userid}  ·  {label}")
        elif supports_account:
            self.lbl_account.setText(f"未登录 · {label}（可搜索公开歌曲；登录后显示账号歌单与「我喜欢的音乐」）")
        else:
            self.lbl_account.setText(f"{label} · 公开搜索（账号登录与个人歌单暂未接入）")
        self.btn_scan_login.setVisible(supports_account)
        self.btn_cookie_login.setVisible(supports_account and self._selected_platform == "netease")
        self.btn_logout_online.setVisible(supports_account and logged)
        self.btn_scan_login.setEnabled(supports_account)
        self.btn_cookie_login.setEnabled(supports_account and self._selected_platform == "netease")
        self.btn_refresh_playlists.setEnabled(True)
        if hasattr(self, "lbl_account_section"):
            for widget in (
                self.lbl_account_section, self.lbl_account_hint,
                self.account_grid_host, self.lbl_account_empty,
            ):
                widget.setVisible(supports_account)
            self.search_edit.setPlaceholderText(f"搜索{label}歌曲、歌手、专辑…（流媒体搜索入口）")
            if supports_account:
                if self._selected_platform == "netease":
                    self.lbl_recommend_section.setText("平台推荐")
                    self.lbl_recommend_hint.setText("网易云音乐 · 算法推荐歌单（可查看/加入我的歌单）")
                else:
                    self.lbl_recommend_section.setText("平台热门")
                    self.lbl_recommend_hint.setText(
                        f"{label} · 平台推荐/每日推荐；登录后可读取账号歌单"
                    )
            else:
                self.lbl_recommend_section.setText("平台热门歌单")
                self.lbl_recommend_hint.setText(
                    f"{label} · 公开热门歌单（可查看/加入本地「我的歌单」）"
                    if self._selected_platform == "qqmusic"
                    else f"{label} · 公开搜索已启用（顶部搜索歌曲，结果可在线播放/下载）"
                )
        if not supports_account:
            self.lbl_account_hint.setText(
                f"{label} · 公开歌曲搜索/在线播放"
                + ("；热门歌单可查看/加入本地「我的歌单」" if self._selected_platform == "qqmusic" else "；账号与歌单功能待后续接入")
            )
        elif logged:
            self.lbl_account_hint.setText(f"{label} · 账号歌单；点击封面查看，或一键加入本地「我的歌单」")
        else:
            self.lbl_account_hint.setText("登录后显示账号歌单；未登录可直接搜索公开歌曲或浏览平台推荐")
        self._update_controls()

    def _update_controls(self) -> None:
        has_tracks = bool(self._tracks)
        downloading = self._download_thread is not None
        selected = self._selected_indices()
        self.btn_play_all.setEnabled(has_tracks)
        self.btn_play_selected.setEnabled(has_tracks and bool(selected))
        self.btn_download_all.setEnabled(has_tracks and not downloading)
        self.btn_download_selected.setEnabled(has_tracks and bool(selected) and not downloading)
        self.btn_more.setEnabled(self._source_mode == "search" and self._has_more and not downloading)
        self._update_import_button()

    def _update_import_button(self) -> None:
        playlist = self._current_playlist
        visible = self._source_mode == "playlist" and playlist is not None
        self.btn_import_current.setVisible(visible)
        if not visible or playlist is None:
            return
        store = getattr(self.controller, "playlist_store", None)
        platform = str(getattr(playlist, "platform", self._selected_platform) or self._selected_platform)
        imported = bool(store is not None and store.find_online_playlist(platform, playlist.id))
        if imported:
            self.btn_import_current.setText("已在我的歌单")
            self.btn_import_current.setEnabled(False)
            self.btn_import_current.setToolTip("已加入本地「我的歌单」")
        else:
            self.btn_import_current.setText("＋ 加入我的歌单")
            self.btn_import_current.setEnabled(True)
            self.btn_import_current.setToolTip("把当前平台歌单加入本地「我的歌单」（在线可播，未下载标云）")

    def _ui_busy(self, text: str) -> None:
        self._set_status(text)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()

    def _ui_done(self) -> None:
        QApplication.restoreOverrideCursor()

    # ------------------------------------------------------------- login
    def _open_login_dialog(self) -> None:
        dlg = NeteaseLoginDialog(self.client, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.account is not None:
            self._handle_login_success(dlg.account)

    def _open_cookie_dialog(self) -> None:
        dlg = NeteaseCookieDialog(self.client, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.account is not None:
            self._handle_login_success(dlg.account)

    def _handle_login_success(self, account: NeteaseAccount) -> None:
        self._account = account
        self._home_loaded = False
        self._update_account_ui()
        self._set_status(f"{platform_label(self._selected_platform)}登录成功：{account.nickname or account.userid}")
        self._refresh_playlists()

    def _on_refresh_clicked(self) -> None:
        supports_account = bool(getattr(self.client, "supports_account", self._selected_platform == "netease"))
        if not supports_account:
            self._refresh_playlists()
            return
        if not self._account.logged_in:
            self._refresh_playlists()
            self._set_status("未登录；可扫码登录，或直接搜索公开歌曲")
            return
        self._ui_busy(f"正在验证{platform_label(self._selected_platform)}登录…")
        try:
            self._account = self.client.refresh_account()
        except NeteaseError as exc:
            self._set_status(f"刷新登录失败：{exc}")
            return
        finally:
            self._ui_done()
        self._update_account_ui()
        self._set_status("登录状态正常")
        self._refresh_playlists()

    def _on_logout_clicked(self) -> None:
        try:
            self.client.logout()
        except Exception as exc:
            self._set_status(f"退出登录失败：{exc}")
            return
        self._account = NeteaseAccount()
        self._playlists = []
        self._recommended = []
        self._url_cache.clear()
        self._current_playlist = None
        self._source_mode = ""
        self._source_name = ""
        self._home_loaded = False
        self._set_tracks([], "")
        self._rebuild_home_tiles()
        self.content_stack.setCurrentWidget(self.home_page)
        self._update_account_ui()
        label = platform_label(self._selected_platform)
        self._refresh_playlists()
        self._set_status(f"已退出{label}账号并清除本机凭据")

    # ---------------------------------------------------------- playlists
    def _refresh_playlists(self) -> None:
        self._ui_busy("正在读取账号歌单、平台推荐与每日推荐…")
        try:
            supports_account = bool(getattr(self.client, "supports_account", self._selected_platform == "netease"))
            account_playlists: list[NeteasePlaylist] | None = None
            account_error = ""
            if supports_account and self._account.logged_in:
                try:
                    account_playlists = list(self.client.fetch_user_playlists())
                except NeteaseError as exc:
                    account_error = str(exc)
                    account_playlists = []
                except Exception as exc:
                    account_error = str(exc)
                    account_playlists = []
            else:
                account_playlists = []
            recommended: list[NeteasePlaylist] = []
            recommended_error = ""
            if hasattr(self.client, "fetch_recommended_playlists"):
                try:
                    recommended = list(self.client.fetch_recommended_playlists(limit=12))
                except Exception as exc:
                    recommended_error = str(exc)
                    recommended = []
            daily_playlist: NeteasePlaylist | None = None
            daily_tracks: list[NeteaseTrack] = []
            daily_error = ""
            if hasattr(self.client, "fetch_daily_playlist"):
                try:
                    daily_playlist, daily_tracks = self.client.fetch_daily_playlist()
                except Exception as exc:
                    daily_error = str(exc)
            elif self._selected_platform == "netease":
                daily_error = "每日推荐需要登录网易云音乐"
            if daily_playlist is None:
                # 所有平台都保留「每日推荐」组件：未登录/接口失败时显示占位，点击给出明确原因。
                daily_playlist = NeteasePlaylist(
                    id=f"daily:{self._selected_platform}", name="每日推荐", track_count=0,
                    creator=platform_label(self._selected_platform), platform=self._selected_platform,
                    description=daily_error or "每日更新",
                )
        finally:
            self._ui_done()
        self._playlists = account_playlists
        self._recommended = recommended
        self._account_error = account_error
        self._recommended_error = recommended_error
        self._daily_error = daily_error
        self._daily_playlist = daily_playlist
        self._daily_tracks = daily_tracks
        self._home_loaded = True
        self._current_playlist = None
        self._source_mode = ""
        self._source_name = ""
        self._rebuild_home_tiles()
        self.content_stack.setCurrentWidget(self.home_page)
        self._update_controls()
        label = platform_label(self._selected_platform)
        parts = [f"{label}：账号歌单 {len(self._playlists)} 张", f"平台推荐 {len(self._recommended)} 张"]
        parts.append(f"每日推荐 {len(self._daily_tracks)} 首" if self._daily_tracks else "每日推荐需登录/暂不可用")
        if account_error:
            parts.append(f"账号歌单读取失败：{account_error}")
        if recommended_error:
            parts.append(f"推荐读取失败：{recommended_error}")
        if daily_error and not account_error:
            parts.append(f"每日推荐：{daily_error}")
        self._set_status("；".join(parts))

    def _clear_grid(self, layout: QGridLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _rebuild_home_tiles(self) -> None:
        self._clear_grid(self.account_grid)
        self._clear_grid(self.recommend_grid)
        self._account_tiles = []
        self._recommend_tiles = []
        store = getattr(self.controller, "playlist_store", None)
        cols = 4
        for idx, playlist in enumerate(self._playlists):
            platform = str(getattr(playlist, "platform", self._selected_platform) or self._selected_platform)
            imported = bool(store is not None and store.find_online_playlist(platform, playlist.id))
            role = "favorite" if playlist.is_favorite else "account"
            tile = PlaylistTile(playlist, role=role, imported=imported, parent=self.account_grid_host)
            tile.open_requested.connect(self._open_tile)
            tile.import_requested.connect(self._on_import_tile_requested)
            self.account_grid.addWidget(tile, idx // cols, idx % cols, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            self._request_cover(playlist.cover_url, tile.cover_button)
            self._account_tiles.append(tile)
        if self._account_tiles:
            self.account_grid.setColumnStretch(cols, 1)
        self.lbl_account_empty.setVisible(not self._account_tiles)
        if self._account_error:
            self.lbl_account_empty.setText(f"账号歌单读取失败：{self._account_error}")
        elif not self._account.logged_in:
            self.lbl_account_empty.setText(
                "登录后显示账号歌单与「我喜欢的音乐」"
                if getattr(self.client, "supports_account", self._selected_platform == "netease")
                else f"{platform_label(self._selected_platform)}账号登录/个人歌单暂未接入；顶部搜索可直接使用"
            )
        else:
            self.lbl_account_empty.setText("账号还没有可读取的歌单")
        grid_index = 0
        if self._daily_playlist is not None:
            daily = self._daily_playlist
            platform = str(getattr(daily, "platform", self._selected_platform) or self._selected_platform)
            imported = bool(store is not None and store.find_online_playlist(platform, daily.id))
            tile = PlaylistTile(daily, role="daily", imported=imported, parent=self.recommend_grid_host)
            tile.open_requested.connect(self._open_tile)
            tile.import_requested.connect(self._on_import_tile_requested)
            self.recommend_grid.addWidget(tile, 0, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            self._request_cover(daily.cover_url, tile.cover_button)
            self._recommend_tiles.append(tile)
            grid_index = 1
        for idx, playlist in enumerate(self._recommended):
            platform = str(getattr(playlist, "platform", self._selected_platform) or self._selected_platform)
            imported = bool(store is not None and store.find_online_playlist(platform, playlist.id))
            tile = PlaylistTile(playlist, role="recommend", imported=imported, parent=self.recommend_grid_host)
            tile.open_requested.connect(self._open_tile)
            tile.import_requested.connect(self._on_import_tile_requested)
            pos = grid_index + idx
            self.recommend_grid.addWidget(tile, pos // cols, pos % cols, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            self._request_cover(playlist.cover_url, tile.cover_button)
            self._recommend_tiles.append(tile)
        if self._recommend_tiles:
            self.recommend_grid.setColumnStretch(cols, 1)
        self.lbl_recommend_empty.setVisible(not self._recommend_tiles)
        if not self._recommend_tiles:
            if self._recommended_error:
                self.lbl_recommend_empty.setText(f"推荐歌单加载失败：{self._recommended_error}")
            elif getattr(self.client, "supports_account", self._selected_platform == "netease"):
                self.lbl_recommend_empty.setText("暂无推荐歌单（登录或刷新后重试）")
            else:
                self.lbl_recommend_empty.setText(
                    f"{platform_label(self._selected_platform)} · 可在顶部搜索公开歌曲，结果可在线播放/下载"
                )

    def _update_tile_imported(self) -> None:
        store = getattr(self.controller, "playlist_store", None)
        if store is None:
            return
        for tile in [*self._account_tiles, *self._recommend_tiles]:
            try:
                platform = str(getattr(tile.playlist, "platform", self._selected_platform) or self._selected_platform)
                tile.set_imported(bool(store.find_online_playlist(platform, tile.playlist.id)))
            except RuntimeError:
                pass
        self._update_import_button()

    # ---------------------------------------------------------- cover
    def _request_cover(self, url: str, button: QPushButton, size: int = 166) -> None:
        link = str(url or "").strip()
        if not link:
            return
        cached = self._cover_cache.get(link)
        if cached is not None:
            self._apply_cover(button, cached, size)
            return
        waiters = self._cover_waiters.setdefault(link, [])
        waiters.append((button, size))
        if link not in self._cover_pending:
            self._cover_pending.add(link)
            job = _CoverJob(link, self._cover_signals)
            self._cover_jobs.append(job)
            self._cover_pool.start(job)

    def _apply_cover(self, button: QPushButton, pixmap: QPixmap, size: int = 166) -> None:
        try:
            button.setText("")
            button.setIcon(QIcon(pixmap.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)))
            button.setIconSize(QSize(size, size))
        except RuntimeError:
            pass

    def _on_cover_loaded(self, url: str, data: object) -> None:
        self._cover_pending.discard(url)
        waiters = self._cover_waiters.pop(url, [])
        if not isinstance(data, (bytes, bytearray)) or not data:
            return
        pix = QPixmap()
        if not pix.loadFromData(bytes(data)):
            return
        self._cover_cache[url] = pix
        for button, size in waiters:
            self._apply_cover(button, pix, size)

    # ---------------------------------------------------------- playlists
    def _open_tile(self, playlist: NeteasePlaylist) -> None:
        if (
            self._daily_playlist is not None
            and str(playlist.id) == str(self._daily_playlist.id)
            and str(playlist.id).startswith("daily:")
        ):
            return self._open_daily_playlist(playlist)
        self._load_playlist_tracks(playlist)

    def _open_daily_playlist(self, playlist: NeteasePlaylist) -> None:
        if not self._daily_tracks:
            self._set_status(self._daily_error or "每日推荐暂时没有可播放歌曲")
            return
        detail = self._daily_playlist if self._daily_playlist is not None else playlist
        self._current_playlist = detail
        self._source_mode = "playlist"
        self._source_name = detail.name or "每日推荐"
        self._search_query = ""
        self._search_offset = 0
        self._has_more = False
        self._refresh_downloaded_map()
        tracks = list(self._daily_tracks)
        self._set_tracks(tracks, f"每日推荐 · {platform_label(self._selected_platform)}  ·  {len(tracks)} 首")
        self.content_stack.setCurrentWidget(self.detail_page)
        self._update_import_button()
        self._set_status(f"已读取「{detail.name or '每日推荐'}」：{len(tracks)} 首（每日更新，可加入我的歌单）")

    def _load_playlist_tracks(self, playlist: NeteasePlaylist) -> None:
        self._ui_busy(f"正在读取歌单：{playlist.name}…")
        try:
            detail, tracks = self.client.fetch_playlist_tracks(playlist.id)
        except NeteaseError as exc:
            self._set_status(f"读取歌单失败：{exc}")
            return
        finally:
            self._ui_done()
        self._current_playlist = detail if detail is not None else playlist
        if detail is not None:
            self._current_playlist.cover_url = self._current_playlist.cover_url or playlist.cover_url
            self._current_playlist.creator = self._current_playlist.creator or playlist.creator
            self._current_playlist.platform = getattr(detail, "platform", "") or getattr(playlist, "platform", self._selected_platform) or self._selected_platform
        self._source_mode = "playlist"
        self._source_name = self._current_playlist.name or playlist.name
        self._search_query = ""
        self._search_offset = 0
        self._has_more = False
        self._refresh_downloaded_map()
        self._set_tracks(tracks, f"歌单 · {self._source_name}  ·  {len(tracks)} 首")
        self.content_stack.setCurrentWidget(self.detail_page)
        self._update_import_button()
        self._set_status(f"已读取「{self._source_name}」：{len(tracks)} 首（未下载曲目可在线播放或点 ↓ 下载）")

    def _show_home(self) -> None:
        self._update_tile_imported()
        self.content_stack.setCurrentWidget(self.home_page)
        self._update_controls()

    def _on_import_tile_requested(self, playlist: NeteasePlaylist) -> None:
        self._import_playlist(playlist)

    def _on_import_current_clicked(self) -> None:
        playlist = self._current_playlist
        if playlist is None:
            self._set_status("当前不是平台歌单视图")
            return
        tracks = self._tracks if self._source_mode == "playlist" else None
        self._import_playlist(playlist, tracks=tracks or None)

    def _online_entry(self, remote: NeteaseTrack, *, platform: str = "") -> dict:
        plat = str(platform or getattr(remote, "platform", "") or self._selected_platform or "netease")
        return {
            "platform": plat, "id": remote.id, "title": remote.title,
            "artist": remote.artist, "album": remote.album,
            "album_id": remote.album_id, "cover_url": remote.cover_url,
            "duration_ms": int(remote.duration_ms or 0),
            "qualities": [dict(q) for q in (remote.qualities or []) if isinstance(q, dict)],
            "track_no": remote.track_no, "disc_no": remote.disc_no,
            "year": remote.year, "publish_time": remote.publish_time,
            "media_mid": str(getattr(remote, "media_mid", "") or ""),
        }

    def _import_playlist(self, playlist: NeteasePlaylist, tracks: list[NeteaseTrack] | None = None) -> dict | None:
        store = getattr(self.controller, "playlist_store", None)
        if store is None:
            self._set_status("当前没有本地歌单存储，无法加入我的歌单")
            return None
        platform = str(getattr(playlist, "platform", "") or self._selected_platform or "netease")
        existing = store.find_online_playlist(platform, playlist.id)
        if existing is not None:
            self._update_tile_imported()
            self._set_status(f"已在本地我的歌单中：{existing['name']}")
            return existing
        self._ui_busy(f"正在读取歌单并加入我的歌单：{playlist.name}…")
        try:
            name = playlist.name
            chosen = list(tracks or [])
            is_daily = str(playlist.id).startswith("daily:")
            if is_daily and self._daily_playlist is not None and str(playlist.id) == str(self._daily_playlist.id):
                if not chosen:
                    chosen = list(self._daily_tracks)
                if not chosen:
                    raise NeteaseError(self._daily_error or "每日推荐暂时没有可播放歌曲")
            if not chosen and not is_daily:
                detail, chosen = self.client.fetch_playlist_tracks(playlist.id)
                name = (detail.name if detail is not None else "") or playlist.name
            entries = [self._online_entry(t) for t in chosen]
            local, created = store.import_online_playlist(
                name=name, platform=platform, source_playlist_id=playlist.id,
                cover_url=playlist.cover_url, tracks=entries,
            )
        except Exception as exc:
            self._set_status(f"加入我的歌单失败：{exc}")
            return None
        finally:
            self._ui_done()
        self._update_tile_imported()
        if created:
            self._set_status(
                f"已加入本地我的歌单「{local['name']}」：{len(local.get('online_tracks') or [])} 首"
                "在线曲目；未下载可在线播放，下载后自动标记已下载"
            )
            emit = getattr(self.controller, "playlists_changed", None)
            if emit is not None:
                try:
                    emit.emit()
                except Exception:
                    pass
        else:
            self._set_status(f"已在本地我的歌单中：{local['name']}")
        return local

    # ------------------------------------------------------------- search
    def _on_search(self) -> None:
        query = self.search_edit.text().strip()
        if not query:
            self._set_status("请输入搜索关键词")
            return
        self._ui_busy(f"正在搜索：{query}…")
        try:
            tracks, has_more = self.client.search_songs(query, limit=30, offset=0)
        except NeteaseError as exc:
            self._set_status(f"搜索失败：{exc}")
            return
        finally:
            self._ui_done()
        self._current_playlist = None
        self._source_mode = "search"
        self._source_name = query
        self._search_query = query
        self._search_offset = 30
        self._has_more = bool(has_more)
        self._refresh_downloaded_map()
        self._set_tracks(tracks, f"搜索 · {query}  ·  {len(tracks)} 首")
        self.content_stack.setCurrentWidget(self.detail_page)
        more = "，还有更多结果" if self._has_more else ""
        self._set_status(f"搜索「{query}」：已加载 {len(tracks)} 首{more}")

    def _on_search_more(self) -> None:
        if self._source_mode != "search" or not self._search_query or not self._has_more:
            return
        query = self._search_query
        self._ui_busy(f"正在加载更多：{query}…")
        try:
            tracks, has_more = self.client.search_songs(query, limit=30, offset=self._search_offset)
        except NeteaseError as exc:
            self._set_status(f"加载更多失败：{exc}")
            return
        finally:
            self._ui_done()
        known = {t.id for t in self._tracks}
        new_tracks = [t for t in tracks if t.id not in known]
        self._tracks.extend(new_tracks)
        self._search_offset += 30
        self._has_more = bool(has_more and tracks)
        self._fill_track_table()
        self.lbl_source.setText(f"搜索 · {query}  ·  {len(self._tracks)} 首")
        self._update_controls()
        self._set_status(f"搜索「{query}」：已加载 {len(self._tracks)} 首")

    # ------------------------------------------------------------- table
    def _set_tracks(self, tracks: list[NeteaseTrack], label: str = "") -> None:
        self._tracks = list(tracks)
        if label:
            self.lbl_source.setText(label)
        self._fill_track_table()
        self._update_controls()

    def _refresh_downloaded_map(self) -> None:
        mapping: dict[str, int] = {}
        store = getattr(self.controller, "playlist_store", None)
        if store is not None:
            try:
                for pl in store.list_playlists():
                    for entry in pl.get("online_tracks") or []:
                        if entry.get("asset_id"):
                            try:
                                key = f"{entry.get('platform') or 'netease'}:{entry.get('id') or ''}"
                                mapping[key] = int(entry["asset_id"])
                            except (TypeError, ValueError):
                                pass
            except Exception:
                pass
        try:
            rows = self.catalog.conn.execute("SELECT id, meta_json FROM assets WHERE kind = 'audio'").fetchall()
            for row in rows:
                try:
                    meta = json.loads(row["meta_json"] or "{}")
                except (TypeError, ValueError):
                    continue
                src = str(meta.get("source") or "netease")
                if str(meta.get("source_id") or ""):
                    mapping[f"{src}:{meta['source_id']}"] = int(row["id"])
        except Exception:
            pass
        self._downloaded_map = mapping

    def _is_downloaded(self, platform: str, track_id: str) -> bool:
        return f"{platform or 'netease'}:{track_id}" in self._downloaded_map

    def _fill_track_table(self) -> None:
        self.track_table.setUpdatesEnabled(False)
        try:
            self.track_table.clearContents()
            self.track_table.setRowCount(len(self._tracks))
            for row, track in enumerate(self._tracks):
                full_quality = quality_summary(track) or "—"
                top_quality = full_quality.split(" / ")[0] if full_quality != "—" else "—"
                vals = [
                    track.title, track.artist or "—", track.album or "—",
                    _fmt_ms(track.duration_ms) if track.duration_ms > 0 else "--:--",
                    top_quality,
                ]
                for col, text in enumerate(vals):
                    item = QTableWidgetItem(str(text))
                    if col == 0:
                        item.setData(Qt.ItemDataRole.UserRole, row)
                        item.setToolTip(f"{track.title}\n{track.artist} · {track.album}")
                    elif col == 4:
                        item.setToolTip(f"可用音质：{full_quality}")
                    self.track_table.setItem(row, col, item)
                track_platform = str(getattr(track, "platform", "") or self._selected_platform or "netease")
                if self._is_downloaded(track_platform, track.id):
                    status = QTableWidgetItem("✓ 已下载")
                    status.setData(Qt.ItemDataRole.UserRole, "downloaded")
                    status.setToolTip("已下载并导入音乐库")
                    status.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.track_table.setItem(row, 5, status)
                else:
                    cell = QWidget(self.track_table)
                    cell.setObjectName("musicOnlineStatusCell")
                    cl = QHBoxLayout(cell)
                    cl.setContentsMargins(4, 0, 4, 0)
                    cl.setSpacing(4)
                    cloud = QLabel("☁ 在线", cell)
                    cloud.setObjectName("musicOnlineCloudMark")
                    cl.addWidget(cloud)
                    cl.addStretch(1)
                    btn = QToolButton(cell)
                    btn.setObjectName("musicOnlineRowDownload")
                    btn.setText("↓")
                    btn.setToolTip(f"下载「{track.title}」（最高可用音质，含封面/歌词/专辑信息）")
                    btn.setAutoRaise(True)
                    btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    btn.clicked.connect(
                        lambda _checked=False, plat=track_platform, tid=track.id:
                        self._download_single(plat, tid)
                    )
                    cl.addWidget(btn)
                    self.track_table.setCellWidget(row, 5, cell)
        finally:
            self.track_table.setUpdatesEnabled(True)
        if self._tracks:
            self.track_stack.setCurrentWidget(self.track_table)
        else:
            self.empty_label.setText("暂无歌曲")
            self.track_stack.setCurrentWidget(self.empty_label)
        self._update_controls()

    def _selected_indices(self) -> list[int]:
        if not hasattr(self, "track_table"):
            return []
        try:
            rows = self.track_table.selectionModel().selectedRows()
            return sorted({int(idx.row()) for idx in rows if 0 <= int(idx.row()) < len(self._tracks)})
        except Exception:
            return []

    def _on_track_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._tracks):
            self._play_indices(list(range(len(self._tracks))), start_index=row)

    # --------------------------------------------------------- play
    def _build_music_track(self, remote: NeteaseTrack) -> MusicTrack:
        track_platform = str(getattr(remote, "platform", "") or self._selected_platform or "netease")
        media_mid = str(getattr(remote, "media_mid", "") or "")
        meta = {
            "source": track_platform, "source_id": remote.id, "album": remote.album,
            "album_id": remote.album_id,
            "duration_ms": remote.duration_ms, "cover_url": remote.cover_url,
            "qualities": list(remote.qualities),
            "track_no": remote.track_no, "disc_no": remote.disc_no,
            "year": remote.year, "publish_time": remote.publish_time,
            "media_mid": media_mid,
        }
        asset = {
            "id": None, "item_id": "", "title": remote.title, "creator": remote.artist,
            "album": remote.album, "kind": "audio", "format": "mp3",
            "original_name": f"{remote.artist} - {remote.title}",
            "meta_json": json.dumps(meta, ensure_ascii=False),
        }
        fmt = str(remote.qualities[0].get("ext") if remote.qualities else "mp3") or "mp3"
        size = int(remote.qualities[0].get("size") or 0) if remote.qualities else 0
        return MusicTrack(
            asset=asset, path=Path(""), title=remote.title, artist=remote.artist,
            album=remote.album, track_no=remote.track_no, disc_no=remote.disc_no,
            year=remote.year,
            duration_ms=int(remote.duration_ms or 0), fmt=fmt, size=size, meta=meta,
            online={
                "platform": track_platform, "id": remote.id, "title": remote.title,
                "artist": remote.artist, "album": remote.album,
                "duration_ms": int(remote.duration_ms or 0),
                "cover_url": remote.cover_url, "qualities": list(remote.qualities),
                "media_mid": media_mid,
            },
        )

    def _resolve_track_url(self, track: MusicTrack) -> str:
        online = getattr(track, "online", None) or {}
        sid = str(online.get("id") or "")
        if not sid:
            raise NeteaseError("在线曲目缺少歌曲 ID")
        platform = str(online.get("platform") or "netease")
        cache_key = f"{platform}:{sid}"
        now = time.monotonic()
        cached = self._url_cache.get(cache_key)
        if cached and cached[0] > now:
            stream = cached[1]
        else:
            levels = levels_from_qualities(online.get("qualities") or [])
            client = self.client_for_platform(platform)
            if platform == "netease":
                stream = client.resolve_best_stream(sid, levels=levels)
            else:
                stream = client.resolve_best_stream(
                    sid, levels=levels, media_mid=str(online.get("media_mid") or ""),
                )
            self._url_cache[cache_key] = (now + 300.0, stream)
        track.fmt = stream.fmt
        track.meta["resolved_quality"] = stream.quality
        track.meta["resolved_level"] = stream.level
        track.meta["resolved_size"] = stream.size
        return stream.url

    def _play_indices(self, indices: list[int], *, start_index: int = 0) -> None:
        choices = [i for i in indices if 0 <= i < len(self._tracks)]
        if not choices:
            self._set_status("请先选择歌曲")
            return
        tracks = [self._build_music_track(self._tracks[i]) for i in choices]
        start = max(0, min(start_index, len(tracks) - 1))
        queue_name = f"{platform_label(self._selected_platform)} · {self._source_name or '在线音乐'}"
        ok = self.controller.load_queue(tracks, start_index=start, autoplay=True, queue_name=queue_name)
        if ok:
            if getattr(self.controller, "is_resolving_online", False):
                self._set_status(f"正在解析音源：{tracks[start].title}…")
            else:
                self._set_status(f"正在播放：{tracks[start].title}  ·  {tracks[start].artist}")
        else:
            self._set_status("当前歌曲无法播放，已保留原在播歌曲")

    def _on_controller_current_changed(self, _index: int) -> None:
        track = self.controller.current_track
        if track is not None and getattr(track, "online", None):
            self._set_status(f"正在播放：{track.title}  ·  {track.artist}")

    def _on_controller_online_play_failed(self, title: str, reason: str) -> None:
        self._set_status(f"无法播放「{title}」：{reason}")

    def _on_play_clicked(self, *, all_tracks: bool) -> None:
        if all_tracks:
            self._play_indices(list(range(len(self._tracks))), start_index=0)
        else:
            self._play_indices(self._selected_indices(), start_index=0)

    # --------------------------------------------------------- download
    def _on_download_clicked(self, *, all_tracks: bool) -> None:
        if all_tracks:
            chosen = list(self._tracks)
        else:
            chosen = [self._tracks[i] for i in self._selected_indices()]
        self._start_download(chosen)

    def _download_single(self, platform: str, track_id: str) -> None:
        track = next(
            (t for t in self._tracks
             if str(t.id) == str(track_id) and str(getattr(t, "platform", self._selected_platform) or self._selected_platform) == str(platform)),
            None,
        )
        if track is None:
            return
        self._start_download([track])

    def download_online_entries(self, entries: list[dict]) -> bool:
        """从本地歌单/其他页面提交在线条目到统一下载队列（返回是否成功启动）。"""
        if self._download_thread is not None:
            return False
        tracks: list[NeteaseTrack] = []
        for e in entries or []:
            if not isinstance(e, dict):
                continue
            sid = str(e.get("id") or "").strip()
            if not sid:
                continue
            try:
                dur = int(e.get("duration_ms") or 0)
            except (TypeError, ValueError):
                dur = 0
            tracks.append(NeteaseTrack(
                id=sid, platform=str(e.get("platform") or "netease") or "netease",
                title=str(e.get("title") or sid), artist=str(e.get("artist") or ""),
                album=str(e.get("album") or ""), album_id=str(e.get("album_id") or ""),
                cover_url=str(e.get("cover_url") or ""), duration_ms=max(0, dur),
                qualities=[dict(q) for q in (e.get("qualities") or []) if isinstance(q, dict)],
                track_no=e.get("track_no"), disc_no=e.get("disc_no"),
                year=str(e.get("year") or ""), publish_time=int(e.get("publish_time") or 0),
                media_mid=str(e.get("media_mid") or ""),
            ))
        if not tracks:
            return False
        self._start_download(tracks)
        return True

    def _start_download(self, chosen: list[NeteaseTrack]) -> None:
        if self._download_thread is not None:
            self._set_status("已有下载任务在进行中")
            return
        chosen = list(chosen or [])
        if not chosen:
            self._set_status("请先选择要下载的歌曲")
            return
        self._ui_busy(f"准备下载 {len(chosen)} 首歌曲…")
        try:
            platforms = {str(getattr(t, "platform", "") or "netease") for t in chosen}
            download_client = self.client_for_platform(platforms.pop()) if len(platforms) == 1 else self.client
            worker = OnlineDownloadWorker(download_client, chosen, self.root, parent=self)
        finally:
            self._ui_done()
        self._download_thread = worker
        self._download_tracks = list(chosen)
        self._download_total = len(chosen)
        worker.track_started.connect(self._on_download_track_started)
        worker.track_progress.connect(self._on_download_track_progress)
        worker.track_finished.connect(self._on_download_track_finished)
        worker.all_finished.connect(self._on_download_all_finished)
        worker.finished.connect(worker.deleteLater)
        self._update_controls()
        self._set_status(f"开始下载 {len(chosen)} 首歌曲（最高可用音质，含封面/歌词/专辑信息，完成后自动入库）…")
        worker.start()

    def _on_download_track_started(self, idx: int, title: str) -> None:
        self._set_status(f"正在下载 {idx + 1}/{getattr(self, '_download_total', 0)}：{title}")

    def _on_download_track_progress(self, idx: int, done: int, total: int) -> None:
        if total > 0:
            pct = int(done * 100 / total)
            self._set_status(
                f"正在下载 {idx + 1}/{getattr(self, '_download_total', 0)} · {done / 1048576:.1f}/{total / 1048576:.1f} MB（{pct}%）"
            )
        else:
            self._set_status(f"正在下载 {idx + 1}/{getattr(self, '_download_total', 0)} · {done / 1048576:.1f} MB")

    def _on_download_track_finished(self, idx: int, result: dict) -> None:
        if not result.get("ok"):
            self._set_status(f"下载失败：{result.get('title') or ''} · {result.get('error') or '未知错误'}")
            return
        track_id = ""
        track_platform = self._selected_platform
        if 0 <= idx < len(self._download_tracks):
            track_id = str(self._download_tracks[idx].id)
            track_platform = str(getattr(self._download_tracks[idx], "platform", "") or self._selected_platform)
        asset_id = result.get("asset_id")
        if track_id and asset_id is not None:
            try:
                aid = int(asset_id)
            except (TypeError, ValueError):
                aid = None
            if aid is not None:
                self._downloaded_map[f"{track_platform}:{track_id}"] = aid
                store = getattr(self.controller, "playlist_store", None)
                if store is not None:
                    try:
                        store.mark_online_downloaded(track_platform, track_id, aid)
                    except Exception:
                        pass
                emit = getattr(self.controller, "playlists_changed", None)
                if emit is not None:
                    try:
                        emit.emit()
                    except Exception:
                        pass

    def _on_download_all_finished(self, results: list) -> None:
        self._download_thread = None
        self._download_tracks = []
        self._download_total = 0
        imported = sum(1 for r in results if r.get("status") == "imported")
        duplicates = sum(1 for r in results if r.get("status") == "duplicate")
        packaged = sum(1 for r in results if r.get("ok") and r.get("metadata_packaged"))
        failures = [r for r in results if not r.get("ok")]
        parts = [f"下载完成：入库 {imported} 首"]
        if duplicates:
            parts.append(f"已存在 {duplicates} 首")
        if failures:
            parts.append(f"失败 {len(failures)} 首")
        if packaged:
            parts.append(f"已打包专辑/封面/歌词元数据 {packaged} 首")
        text = "，".join(parts)
        if failures:
            extra = f"；{failures[0].get('title') or ''}：{failures[0].get('error') or '失败'}"
            text += extra
            self.lbl_progress.setToolTip("\n".join(
                f"{r.get('title') or ''}：{r.get('error') or '失败'}" for r in failures
            ))
        else:
            self.lbl_progress.setToolTip("")
        self._set_status(text)
        self._refresh_downloaded_map()
        self._update_tile_imported()
        self._fill_track_table()
        self._update_controls()
        if imported or duplicates:
            self.library_changed.emit()
        self._set_status(text)
        try:
            self.download_finished.emit(text)
        except Exception:
            pass

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self._cover_pool.waitForDone(1200)
        except Exception:
            pass
        super().closeEvent(event)

    def shutdown_downloads(self) -> None:
        """应用退出前请求停止下载线程；只取消并关闭响应，不阻塞 UI 等线程结束。"""
        worker = self._download_thread
        if worker is not None and worker.isRunning():
            worker.cancel()

    def download_busy(self) -> bool:
        worker = self._download_thread
        return bool(worker is not None and worker.isRunning())

    def cancel_downloads(self) -> None:
        self.shutdown_downloads()
