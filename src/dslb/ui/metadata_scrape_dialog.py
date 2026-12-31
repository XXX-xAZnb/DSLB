"""元数据与封面刮削窗口：Bangumi 候选搜索、预览、批量匹配与应用。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThread, QThreadPool, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..config import app_home
from ..core.catalog import Catalog
from ..core.kinds import KINDS
from ..core.metadata_scraper import (
    BANGUMI_SEARCH_LIMIT,
    MetadataScrapeError,
    MetadataScrapeService,
    ScrapeCandidate,
    apply_manual_metadata,
    apply_scrape_candidate,
    choose_best_candidate,
    rank_candidates,
)
from .spinner import BusySpinner
from ..core.tag_presets import normalize_tag_list
from ..core.thumbnails import ThumbnailService
from .animations import install_fade_in
from .frameless_dialog import FramelessDialog


class _CoverSignals(QObject):
    loaded = Signal(str, object)


class _CoverJob(QRunnable):
    """后台取候选封面（失败静默，不阻塞搜索/应用）。"""

    def __init__(self, client, url: str, signals: _CoverSignals):
        super().__init__()
        self.client = client
        self.url = str(url or "")
        self.signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:  # pragma: no cover - 线程异步
        data = None
        try:
            data = self.client.fetch_cover_bytes(self.url)
        except Exception:
            data = None
        try:
            self.signals.loaded.emit(self.url, data)
        except RuntimeError:
            pass


class _SearchWorker(QThread):
    done = Signal(object, str)

    def __init__(
        self,
        service,
        source: str,
        keyword: str,
        kind: str,
        family: str,
        parent=None,
    ):
        super().__init__(parent)
        self.service = service
        self.source = str(source or "auto")
        self.keyword = keyword
        self.kind = kind
        self.family = family
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            if self.source == "auto":
                candidates, errors, any_ok = self.service.search_auto(
                    self.keyword, kind=self.kind, family=self.family,
                    limit=BANGUMI_SEARCH_LIMIT, early_stop=False,
                )
                if not any_ok:
                    raise MetadataScrapeError("；".join(errors) or "没有可用来源")
            else:
                candidates = self.service.search(
                    self.source, self.keyword, kind=self.kind, family=self.family,
                    limit=BANGUMI_SEARCH_LIMIT,
                )
            if self._cancel:
                return
            payload = [cand.to_dict() for cand in candidates]
            self.done.emit(payload, "")
        except MetadataScrapeError as exc:
            if self._cancel:
                return
            self.done.emit([], str(exc))
        except Exception as exc:  # pragma: no cover - 防御性
            if self._cancel:
                return
            self.done.emit([], f"搜索失败：{str(exc)[:140]}")


class _MatchWorker(QThread):
    progress = Signal(int, int, str)
    source_progress = Signal(str, str)
    partial = Signal(str, dict)
    item_done = Signal(str, dict)
    all_done = Signal(dict)

    def __init__(self, service, items: list[dict], parent=None):
        super().__init__(parent)
        self.service = service
        self.items = list(items)
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        total = len(self.items)
        counts = {
            "matched": 0, "review": 0, "not_found": 0,
            "error": 0, "unsupported": 0, "cancelled": 0, "total": total,
        }
        for idx, item in enumerate(self.items):
            iid = str(item.get("id") or "")
            if not iid:
                continue
            if self._cancel:
                counts["cancelled"] += 1
                continue
            title = str(item.get("title") or "")
            self.progress.emit(idx, total, title)
            kind = str(item.get("kind") or "")
            family = str(item.get("family") or "")
            if not self.service.auto_sources(kind, family):
                counts["unsupported"] += 1
                self.item_done.emit(iid, {
                    "state": "unsupported",
                    "error": "该分类暂无自动来源，请手动选择来源或手动填写",
                    "candidates": [],
                    "best": None,
                })
                continue
            sources = self.service.auto_sources(kind, family)
            collected: list[ScrapeCandidate] = []
            errors: list[str] = []
            any_ok = False
            cancelled_item = False
            for source in sources:
                if self._cancel:
                    cancelled_item = True
                    break
                source_label = self.service.label_for(source)
                self.source_progress.emit(source_label, title)
                try:
                    cands = self.service.search(
                        source, title, kind=kind, family=family,
                        limit=BANGUMI_SEARCH_LIMIT,
                    )
                except MetadataScrapeError as exc:
                    errors.append(f"{source_label}：{exc}")
                    continue
                except Exception as exc:  # pragma: no cover - 防御性
                    errors.append(f"{source_label}：{str(exc)[:120]}")
                    continue
                any_ok = True
                collected.extend(cands)
                if not cands:
                    continue
                ranked = rank_candidates(title, collected)
                best, state = choose_best_candidate(title, ranked)
                self.partial.emit(iid, {
                    "state": state,
                    "error": "",
                    "candidates": [cand.to_dict() for cand in ranked],
                    "best": best.to_dict() if best is not None else None,
                    "source": source,
                    "source_label": source_label,
                })
                # 已匹配到满足阈值的来源立即采用并停止，不再等慢回退源；未匹配才继续下一来源。
                if state == "matched" and best is not None:
                    break
            if cancelled_item:
                counts["cancelled"] += 1
                continue
            if not any_ok:
                counts["error"] += 1
                self.item_done.emit(iid, {
                    "state": "error",
                    "error": "；".join(errors) or "所有来源搜索失败",
                    "candidates": [],
                    "best": None,
                })
                continue
            ranked = rank_candidates(title, collected)
            best, state = choose_best_candidate(title, ranked)
            counts[state] = counts.get(state, 0) + 1
            self.item_done.emit(iid, {
                "state": state,
                "error": "",
                "candidates": [cand.to_dict() for cand in ranked],
                "best": best.to_dict() if best is not None else None,
            })
        self.all_done.emit({**counts, "cancelled": bool(self._cancel)})


class _ApplyWorker(QThread):
    progress = Signal(int, int, str)
    item_done = Signal(str, dict)
    all_done = Signal(dict)

    def __init__(
        self,
        client,
        db_path: str | Path,
        vault_root: str | Path,
        jobs: list[dict],
        parent=None,
    ):
        super().__init__(parent)
        self.client = client
        self.db_path = Path(db_path)
        self.vault_root = Path(vault_root)
        self.jobs = list(jobs)
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        total = len(self.jobs)
        counts = {"applied": 0, "failed": 0, "cancelled": 0, "total": total}
        catalog = None
        try:
            catalog = Catalog(self.db_path)
            thumbs = ThumbnailService(catalog, self.vault_root)
            for idx, job in enumerate(self.jobs):
                iid = str(job.get("item_id") or "")
                if not iid:
                    continue
                if self._cancel:
                    counts["cancelled"] += 1
                    continue
                self.progress.emit(idx, total, str(job.get("title") or ""))
                try:
                    result = apply_scrape_candidate(
                        catalog,
                        thumbs,
                        iid,
                        job.get("candidate"),
                        overwrite_existing=bool(job.get("overwrite_existing")),
                        overwrite_manual_cover=bool(job.get("overwrite_manual_cover")),
                        cover_fetcher=self.client.fetch_cover_bytes,
                    )
                    result["ok"] = True
                    counts["applied"] += 1
                except Exception as exc:
                    result = {
                        "ok": False,
                        "item_id": iid,
                        "error": str(exc)[:180],
                        "cover_error": "",
                        "changed": False,
                    }
                    counts["failed"] += 1
                self.item_done.emit(iid, result)
        except Exception as exc:  # pragma: no cover - 基础设施失败
            counts["failed"] = total - counts["applied"] - counts["cancelled"]
            self.all_done.emit({**counts, "fatal": str(exc)[:180], "cancelled": bool(self._cancel)})
            if catalog is not None:
                catalog.close()
            return
        if catalog is not None:
            catalog.close()
        self.all_done.emit({**counts, "cancelled": bool(self._cancel)})


class MetadataScrapeDialog(FramelessDialog):
    """选择条目 → 搜索/自动匹配候选 → 预览 → 单条或批量应用。"""

    changed = Signal(list)
    # 默认「待刮削」列表排除的媒体：图片、个人视频、资料（含自定义 family 兜底）。
    _PENDING_EXCLUDED_KINDS = frozenset({"photo", "home_video", "docs"})
    _PENDING_EXCLUDED_FAMILIES = frozenset({"image", "document"})

    def __init__(
        self,
        catalog,
        vault_root: str | Path,
        parent=None,
        *,
        item_ids: list[str] | None = None,
        client=None,
        auto_match: bool = False,
        focus_pending: bool = False,
        embedded: bool = False,
    ):
        super().__init__(parent, embedded=embedded)
        self._embedded = bool(embedded)
        self.catalog = catalog
        self.vault_root = Path(vault_root).expanduser().resolve()
        self._categories = {c["key"]: c for c in catalog.list_categories(enabled_only=False)}
        self._display_total = catalog.count_items()
        requested_ids = [str(raw or "").strip() for raw in (item_ids or [])]
        requested_ids = [iid for iid in dict.fromkeys(requested_ids) if iid]
        self._focus_ids: list[str] = []
        if not requested_ids:
            self._pending_mode = True
            self._items = self._load_items(None)
        elif focus_pending and not auto_match:
            # 0.54.1 右键入口：左侧始终列出全部未刮削条目，并定位/选中刚右键的那一条。
            pending = self._load_items(None)
            pending_ids = {str(item.get("id")) for item in pending}
            extras: list[dict] = []
            for iid in requested_ids:
                if iid in pending_ids:
                    continue
                item = self.catalog.get_item(iid)
                if item is not None:
                    extras.append(item)
                    pending_ids.add(iid)
            # 显式右键已刮削/非默认条目时把它附加进列表（保留重刮/手动填写能力），其余未刮削条目照常显示。
            self._pending_mode = True
            self._items = pending + extras
            self._focus_ids = [iid for iid in requested_ids if iid in pending_ids]
        else:
            self._pending_mode = False
            self._items = self._load_items(requested_ids)
        if self._pending_mode:
            self._display_total = len(self._items)
        self._item_by_id = {str(item["id"]): item for item in self._items}
        self.service = client or MetadataScrapeService(
            cache_path=app_home() / "cache" / "metadata_search.json"
        )
        self.thumbs = ThumbnailService(catalog, self.vault_root)
        self._candidates: dict[str, list[ScrapeCandidate]] = {}
        self._matches: dict[str, ScrapeCandidate] = {}
        self._states: dict[str, str] = {iid: "idle" for iid in self._item_by_id}
        self._errors: dict[str, str] = {}
        self._applied: dict[str, str] = {}
        self._changed_ids: set[str] = set()
        self._item_rows: dict[str, QListWidgetItem] = {}
        self._preview_candidate: ScrapeCandidate | None = None
        self._cover_cache: dict[str, QPixmap] = {}
        self._cover_requested: set[str] = set()
        self._cover_pool = QThreadPool(self)
        self._cover_signals = _CoverSignals(self)
        self._cover_signals.loaded.connect(self._on_cover_loaded)
        self._worker = None
        self._worker_kind = ""
        self._busy = False
        # 匹配进行中用户手选的候选：后续 partial 结果只更新候选池，不覆盖手选。
        self._user_picked: set[str] = set()
        self._close_when_idle = False
        self._auto_match_on_open = bool(auto_match)
        self._manual_cover_path = ""
        self._manual_clear_cover = False
        self._manual_form_item_id = ""

        self.setObjectName("metadataScrapeDialog")
        self.setWindowTitle("元数据与封面刮削")
        if not self._embedded:
            self.resize(1100, 740)
            self.setMinimumSize(960, 640)
        else:
            self.setMinimumSize(760, 520)
        self._build_ui()
        if not self._embedded:
            install_fade_in(self, 130)
        self._populate_items()
        if self._auto_match_on_open:
            QTimer.singleShot(0, self._auto_match_initial)

    def _auto_match_initial(self) -> None:
        """从导入流程带入时自动选中全部条目并开始匹配（仍需用户确认/应用）。"""
        if self._busy or not self._items:
            return
        self.item_list.selectAll()
        self._refresh_action_state()
        self._start_match_selected()

    # ------------------------------------------------------------- setup
    @property
    def changed_item_ids(self) -> list[str]:
        return sorted(self._changed_ids)

    def _load_items(self, item_ids: list[str] | None) -> list[dict]:
        if item_ids:
            out: list[dict] = []
            seen: set[str] = set()
            for raw in item_ids:
                iid = str(raw or "").strip()
                if not iid or iid in seen:
                    continue
                seen.add(iid)
                item = self.catalog.get_item(iid)
                if item is not None:
                    out.append(item)
            self._display_total = len(out)
            return out
        # 默认待刮削列表：只显示未刮削且允许刮削的分类；已刮削、图片、个人视频、资料不进列表。
        rows = self.catalog.list_items(
            limit=1000, sort_by="title", descending=False, scraped=False
        )
        return [item for item in rows if self._is_pending_scrape_item(item)]

    def _is_pending_scrape_item(self, item: dict) -> bool:
        kind = str(item.get("kind") or "")
        if kind in self._PENDING_EXCLUDED_KINDS:
            return False
        family = str((self._categories.get(kind) or {}).get("family") or "")
        if family in self._PENDING_EXCLUDED_FAMILIES:
            return False
        return True

    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 14, 18, 12)
        root.setSpacing(10)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title = QLabel("元数据与封面", self)
        title.setObjectName("settingsTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        badge = QLabel("多来源 · 公开接口", self)
        badge.setObjectName("scrapeBadge")
        if self._embedded:
            badge.hide()
        else:
            title_row.addWidget(badge)
        root.addLayout(title_row)
        hint_text = (
            "默认只补空字段；覆盖已有标题、作者、简介或封面时需勾选。"
            if self._embedded
            else "先自动匹配或手动选来源搜索；也可「手动填写」直接编辑。默认只补空字段并追加标签，"
            "已有标题、作者、简介和手动封面保留，覆盖需勾选。"
        )
        hint = QLabel(hint_text, self)
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(10)
        left_card = QFrame(self)
        left_card.setObjectName("card")
        left_card.setMinimumWidth(292)
        left_card.setMaximumWidth(340)
        left = QVBoxLayout(left_card)
        left.setContentsMargins(10, 10, 10, 10)
        left.setSpacing(6)
        left_head = QHBoxLayout()
        self.left_title_label = QLabel("待刮削条目", left_card)
        self.left_title_label.setObjectName("fieldLabel")
        left_head.addWidget(self.left_title_label)
        left_head.addStretch(1)
        self.item_count_label = QLabel("", left_card)
        self.item_count_label.setObjectName("hintLabel")
        left_head.addWidget(self.item_count_label)
        left.addLayout(left_head)
        self.item_filter_edit = QLineEdit(left_card)
        self.item_filter_edit.setPlaceholderText("筛选条目…")
        self.item_filter_edit.setClearButtonEnabled(True)
        self.item_filter_edit.textChanged.connect(self._apply_item_filter)
        left.addWidget(self.item_filter_edit)
        self.item_list = QListWidget(left_card)
        self.item_list.setObjectName("scrapeItemList")
        self.item_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.item_list.currentItemChanged.connect(self._on_current_item_changed)
        self.item_list.itemSelectionChanged.connect(self._refresh_action_state)
        left.addWidget(self.item_list, 1)
        left_buttons = QHBoxLayout()
        left_buttons.setSpacing(6)
        self.btn_select_all = QPushButton("全选", left_card)
        self.btn_select_all.setAutoDefault(False)
        self.btn_select_all.clicked.connect(self._select_all_items)
        self.btn_clear_selection = QPushButton("清空选择", left_card)
        self.btn_clear_selection.setAutoDefault(False)
        self.btn_clear_selection.clicked.connect(self._clear_item_selection)
        self.btn_match = QPushButton("匹配所选", left_card)
        self.btn_match.setAutoDefault(False)
        self.btn_match.setToolTip("按所选条目的标题自动选择来源批量匹配；低置信度留给人工确认")
        self.btn_match.clicked.connect(self._start_match_selected)
        left_buttons.addWidget(self.btn_select_all)
        left_buttons.addWidget(self.btn_clear_selection)
        if self._embedded:
            self.btn_select_all.hide()
            self.btn_clear_selection.hide()
        left_buttons.addStretch(1)
        left_buttons.addWidget(self.btn_match)
        left.addLayout(left_buttons)
        body.addWidget(left_card, 0)

        right_card = QFrame(self)
        right_card.setObjectName("card")
        right = QVBoxLayout(right_card)
        right.setContentsMargins(10, 10, 10, 10)
        right.setSpacing(7)
        source_row = QHBoxLayout()
        source_row.setSpacing(6)
        source_label = QLabel("来源", right_card)
        source_label.setObjectName("fieldLabel")
        source_row.addWidget(source_label)
        self.source_combo = QComboBox(right_card)
        self.source_combo.setObjectName("scrapeSourceCombo")
        self.source_combo.addItem("自动（按分类）", "auto")
        for source_id, source_name in self.service.source_list():
            self.source_combo.addItem(source_name, source_id)
        self.source_combo.setMinimumWidth(150)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        source_row.addWidget(self.source_combo)
        self.source_hint = QLabel("", right_card)
        self.source_hint.setObjectName("hintLabel")
        source_row.addWidget(self.source_hint, 1)
        right.addLayout(source_row)
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        search_label = QLabel("关键词", right_card)
        search_label.setObjectName("fieldLabel")
        search_row.addWidget(search_label)
        self.query_edit = QLineEdit(right_card)
        self.query_edit.setPlaceholderText("手动输入标题 / 艺人 / 关键词…")
        self.query_edit.returnPressed.connect(self._start_search)
        search_row.addWidget(self.query_edit, 1)
        self.btn_search = QPushButton("手动搜索", right_card)
        self.btn_search.setAutoDefault(False)
        self.btn_search.setToolTip("按所选来源搜索关键词；选「自动」时合并该分类适用来源")
        self.btn_search.clicked.connect(self._start_search)
        search_row.addWidget(self.btn_search)
        right.addLayout(search_row)
        self.candidate_list = QListWidget(right_card)
        self.candidate_list.setObjectName("scrapeCandidateList")
        self.candidate_list.setMinimumHeight(96)
        self.candidate_list.setMaximumHeight(160)
        self.candidate_list.currentItemChanged.connect(self._on_candidate_changed)
        right.addWidget(self.candidate_list)

        self.preview_card = QFrame(right_card)
        self.preview_card.setObjectName("scrapePreviewCard")
        preview = QHBoxLayout(self.preview_card)
        preview.setContentsMargins(12, 10, 12, 10)
        preview.setSpacing(12)
        self.cover_label = QLabel("暂无封面", self.preview_card)
        self.cover_label.setObjectName("scrapeCover")
        self.cover_label.setFixedSize(132, 180)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setWordWrap(True)
        preview.addWidget(self.cover_label, 0, Qt.AlignmentFlag.AlignTop)
        detail = QVBoxLayout()
        detail.setSpacing(4)
        self.candidate_title = QLabel("选择左侧条目并搜索候选", self.preview_card)
        self.candidate_title.setObjectName("candidateTitle")
        self.candidate_title.setWordWrap(True)
        detail.addWidget(self.candidate_title)
        self.candidate_meta = QLabel("", self.preview_card)
        self.candidate_meta.setObjectName("candidateMeta")
        self.candidate_meta.setWordWrap(True)
        detail.addWidget(self.candidate_meta)
        self.candidate_tags = QLabel("", self.preview_card)
        self.candidate_tags.setObjectName("candidateTags")
        self.candidate_tags.setWordWrap(True)
        detail.addWidget(self.candidate_tags)
        self.candidate_summary = QTextBrowser(self.preview_card)
        self.candidate_summary.setObjectName("scrapeSummary")
        self.candidate_summary.setOpenLinks(False)
        self.candidate_summary.setMinimumHeight(74)
        self.candidate_summary.setFrameShape(QFrame.Shape.NoFrame)
        detail.addWidget(self.candidate_summary, 1)
        preview.addLayout(detail, 1)
        self.detail_stack = QStackedWidget(right_card)
        self.detail_stack.addWidget(self.preview_card)
        self.manual_card = self._build_manual_card(right_card)
        self.detail_stack.addWidget(self.manual_card)
        right.addWidget(self.detail_stack, 1)

        options = QHBoxLayout()
        options.setSpacing(12)
        self.chk_overwrite = QCheckBox("覆盖已有标题 / 作者 / 简介", right_card)
        self.chk_overwrite.setToolTip("默认只补空字段；勾选后才会用候选值覆盖已有非空标题、作者、简介与年份")
        self.chk_overwrite_cover = QCheckBox("覆盖已有手动封面", right_card)
        self.chk_overwrite_cover.setToolTip("默认保留手动封面；勾选后才用候选封面替换")
        self.keep_tags_label = QLabel("本地标签只追加、不删除", right_card)
        self.keep_tags_label.setObjectName("hintLabel")
        options.addWidget(self.chk_overwrite)
        options.addWidget(self.chk_overwrite_cover)
        options.addWidget(self.keep_tags_label)
        options.addStretch(1)
        right.addLayout(options)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_manual = QPushButton("手动填写", right_card)
        self.btn_manual.setAutoDefault(False)
        self.btn_manual.setToolTip("不用外部来源，手动填写标题/作者/简介/年份/标签并选择本地封面")
        self.btn_manual.clicked.connect(self._toggle_manual_edit)
        actions.addWidget(self.btn_manual)
        self.btn_apply_current = QPushButton("应用当前候选", right_card)
        self.btn_apply_current.setAutoDefault(False)
        self.btn_apply_current.setToolTip("把右侧预览中的候选应用到当前条目")
        self.btn_apply_current.clicked.connect(self._apply_current)
        self.btn_apply_matched = QPushButton("应用匹配项（0）", right_card)
        self.btn_apply_matched.setAutoDefault(False)
        self.btn_apply_matched.setToolTip("把已自动匹配或手动选中的候选批量应用到对应条目")
        self.btn_apply_matched.clicked.connect(self._apply_matched)
        self.btn_close = QPushButton("关闭", right_card)
        self.btn_close.setObjectName("primaryButton")
        self.btn_close.setAutoDefault(False)
        self.btn_close.clicked.connect(self._on_close_clicked)
        actions.addWidget(self.btn_apply_current)
        actions.addWidget(self.btn_apply_matched)
        actions.addStretch(1)
        actions.addWidget(self.btn_close)
        if self._embedded:
            self.btn_close.hide()
        right.addLayout(actions)
        body.addWidget(right_card, 1)
        root.addLayout(body, 1)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setObjectName("scrapeProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.hide()
        root.addWidget(self.progress_bar)
        self.status_label = QLabel(
            "先匹配，再确认应用。" if self._embedded
            else "选择条目后：自动/手动搜索候选，应用当前候选或批量匹配；也可手动填写。",
            self,
        )
        self.status_label.setObjectName("hintLabel")
        self.status_label.setWordWrap(True)
        self.busy_spinner = BusySpinner(16, self)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(6)
        status_row.addWidget(self.busy_spinner, 0, Qt.AlignmentFlag.AlignTop)
        status_row.addWidget(self.status_label, 1)
        root.addLayout(status_row)

    def _build_manual_card(self, parent) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("scrapePreviewCard")
        outer = QVBoxLayout(card)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(7)
        title = QLabel("手动填写当前条目", card)
        title.setObjectName("candidateTitle")
        outer.addWidget(title)
        hint = QLabel(
            "不依赖外部来源，直接编辑本地条目；保存后来源记为手动，标签按输入内容替换，封面可选择本地图片。",
            card,
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        outer.addWidget(hint)
        form = QFormLayout()
        form.setSpacing(5)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.manual_title_edit = QLineEdit(card)
        self.manual_title_edit.setPlaceholderText("条目标题")
        form.addRow("标题", self.manual_title_edit)
        self.manual_creator_edit = QLineEdit(card)
        self.manual_creator_edit.setPlaceholderText("作者 / 导演 / 艺术家")
        form.addRow("作者", self.manual_creator_edit)
        self.manual_year_spin = QSpinBox(card)
        self.manual_year_spin.setRange(0, 9999)
        self.manual_year_spin.setSpecialValueText("未知")
        self.manual_year_spin.setFixedWidth(110)
        form.addRow("年份", self.manual_year_spin)
        self.manual_tags_edit = QLineEdit(card)
        self.manual_tags_edit.setPlaceholderText("逗号分隔，例如：奇幻, 治愈")
        form.addRow("标签", self.manual_tags_edit)
        self.manual_desc_edit = QPlainTextEdit(card)
        self.manual_desc_edit.setPlaceholderText("简介 / 备注")
        self.manual_desc_edit.setMinimumHeight(58)
        self.manual_desc_edit.setMaximumHeight(92)
        form.addRow("简介", self.manual_desc_edit)
        cover_row = QHBoxLayout()
        cover_row.setSpacing(6)
        self.manual_cover_label = QLabel("未选择新封面（保留当前封面）", card)
        self.manual_cover_label.setObjectName("hintLabel")
        self.manual_cover_label.setWordWrap(True)
        cover_row.addWidget(self.manual_cover_label, 1)
        self.btn_manual_cover = QPushButton("选择封面…", card)
        self.btn_manual_cover.setAutoDefault(False)
        self.btn_manual_cover.clicked.connect(self._choose_manual_cover)
        cover_row.addWidget(self.btn_manual_cover)
        self.btn_manual_cover_clear = QPushButton("恢复自动封面", card)
        self.btn_manual_cover_clear.setAutoDefault(False)
        self.btn_manual_cover_clear.clicked.connect(self._mark_manual_clear_cover)
        cover_row.addWidget(self.btn_manual_cover_clear)
        form.addRow("封面", cover_row)
        outer.addLayout(form, 1)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.btn_manual_save = QPushButton("保存手动信息", card)
        self.btn_manual_save.setObjectName("primaryButton")
        self.btn_manual_save.setAutoDefault(False)
        self.btn_manual_save.clicked.connect(self._save_manual_edit)
        self.btn_manual_cancel = QPushButton("返回候选", card)
        self.btn_manual_cancel.setAutoDefault(False)
        self.btn_manual_cancel.clicked.connect(self._show_preview_page)
        buttons.addWidget(self.btn_manual_save)
        buttons.addWidget(self.btn_manual_cancel)
        buttons.addStretch(1)
        outer.addLayout(buttons)
        return card

    def _populate_items(self) -> None:
        self.left_title_label.setText("待刮削条目" if self._pending_mode else "已选条目")
        self.item_list.blockSignals(True)
        self.item_list.clear()
        self._item_rows.clear()
        for item in self._items:
            iid = str(item["id"])
            row = QListWidgetItem()
            row.setData(Qt.ItemDataRole.UserRole, iid)
            self._item_rows[iid] = row
            self.item_list.addItem(row)
            self._refresh_item_row(iid)
        self.item_list.blockSignals(False)
        focus_rows: list[int] = []
        if self._focus_ids:
            for iid in self._focus_ids:
                row = self._item_rows.get(iid)
                if row is not None:
                    idx = self.item_list.row(row)
                    if idx >= 0:
                        focus_rows.append(idx)
            self._focus_ids = []
        if focus_rows:
            self.item_list.setCurrentRow(focus_rows[0])
            for idx in focus_rows[1:]:
                row = self.item_list.item(idx)
                if row is not None:
                    row.setSelected(True)
            self.item_list.scrollToItem(self.item_list.item(focus_rows[0]))
            self._refresh_action_state()
        elif self._items:
            self.item_list.setCurrentRow(0)
        else:
            if self._pending_mode:
                self.status_label.setText(
                    "没有待刮削条目：已刮削条目、照片、个人视频、资料已自动排除；"
                    "如需重新刮削或手动填写，可在主库选中条目后右键「刮削元数据与封面…」。"
                )
            else:
                self.status_label.setText("未找到指定条目。")
            self._refresh_action_state()
        self._update_item_count_label()

    def _remove_pending_rows(self, item_ids) -> int:
        """待刮削模式下移除已刮削条目（保留显式选入的条目列表）。"""
        if not self._pending_mode:
            return 0
        current_before = self._current_item_id()
        removed = 0
        self.item_list.blockSignals(True)
        for raw in list(item_ids or []):
            iid = str(raw)
            row = self._item_rows.pop(iid, None)
            if row is None:
                continue
            idx = self.item_list.row(row)
            if idx >= 0:
                self.item_list.takeItem(idx)
            self._item_by_id.pop(iid, None)
            self._items = [it for it in self._items if str(it.get("id")) != iid]
            removed += 1
        if self.item_list.count() and self.item_list.currentItem() is None:
            self.item_list.setCurrentRow(0)
        self.item_list.blockSignals(False)
        if removed:
            self._display_total = max(0, self._display_total - removed)
            self._update_item_count_label()
            if self._current_item_id() != current_before or not self._current_item_id():
                self._on_current_item_changed(self.item_list.currentItem(), None)
            self._refresh_action_state()
        return removed

    def _update_item_count_label(self) -> None:
        visible = sum(
            1 for iid, row in self._item_rows.items() if not row.isHidden()
        )
        total = len(self._items)
        if total != self._display_total and self._display_total > total:
            self.item_count_label.setText(f"{visible}/{total} 项（库内共 {self._display_total}）")
        else:
            self.item_count_label.setText(f"{visible}/{total} 项")

    # ------------------------------------------------------------- item list
    def _item_family(self, item_id: str) -> str:
        item = self._item_by_id.get(item_id) or {}
        return str(
            (self._categories.get(str(item.get("kind") or "")) or {}).get("family") or ""
        )

    def _auto_source_ids(self, item_id: str) -> tuple[str, ...]:
        item = self._item_by_id.get(item_id)
        if item is None:
            return ()
        return self.service.auto_sources(str(item.get("kind") or ""), self._item_family(item_id))

    @staticmethod
    def _candidate_key(source: str, source_id: str) -> str:
        return f"{source}:{source_id}"

    def _on_source_changed(self, _index: int = 0) -> None:
        self._refresh_source_hint()

    def _refresh_source_hint(self) -> None:
        iid = self._current_item_id()
        if not iid:
            self.source_hint.setText("")
            return
        source = str(self.source_combo.currentData() or "auto")
        if source == "auto":
            ids = self._auto_source_ids(iid)
            if ids:
                order = " → ".join(self.service.label_for(s) for s in ids)
                self.source_hint.setText(f"自动顺序：{order}")
            else:
                self.source_hint.setText("该分类暂无自动来源；请选具体来源或手动填写")
        else:
            self.source_hint.setText(f"手动来源：{self.service.label_for(source)}")

    def _show_preview_page(self) -> None:
        self.detail_stack.setCurrentWidget(self.preview_card)
        self.candidate_list.show()
        self.candidate_list.setMaximumHeight(160)
        self.btn_manual.setText("手动填写")
        self._refresh_action_state()

    def _toggle_manual_edit(self) -> None:
        if self._busy:
            return
        iid = self._current_item_id()
        if not iid:
            self.status_label.setText("请先在左侧选择条目。")
            return
        if self.detail_stack.currentWidget() is self.manual_card:
            self._show_preview_page()
            return
        self._populate_manual_form(iid)
        self.detail_stack.setCurrentWidget(self.manual_card)
        # 手动填写使用完整右侧空间，收起候选列表，避免表单与封面行挤压重叠。
        self.candidate_list.hide()
        self.btn_manual.setText("返回候选")
        self._refresh_action_state()

    def _populate_manual_form(self, item_id: str | None = None) -> None:
        iid = str(item_id or self._current_item_id() or "")
        item = self._item_by_id.get(iid)
        self._manual_form_item_id = iid
        self._manual_cover_path = ""
        self._manual_clear_cover = False
        if item is None:
            self.manual_title_edit.clear()
            self.manual_creator_edit.clear()
            self.manual_year_spin.setValue(0)
            self.manual_tags_edit.clear()
            self.manual_desc_edit.clear()
            self.manual_cover_label.setText("未选择新封面（保留当前封面）")
            return
        self.manual_title_edit.setText(str(item.get("title") or ""))
        self.manual_creator_edit.setText(str(item.get("creator") or ""))
        year_val = item.get("year")
        try:
            year_int = int(year_val) if year_val not in (None, "") else 0
        except (TypeError, ValueError):
            year_int = 0
        self.manual_year_spin.setValue(year_int if 1000 <= year_int <= 9999 else 0)
        self.manual_tags_edit.setText(", ".join(self.catalog.get_item_tags(iid)))
        self.manual_desc_edit.setPlainText(str(item.get("description") or ""))
        self.manual_cover_label.setText("未选择新封面（保留当前封面）")

    def _choose_manual_cover(self) -> None:
        if not self._manual_form_item_id:
            return
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "选择手动封面",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff);;所有文件 (*)",
        )
        if not path:
            return
        self._manual_cover_path = str(path)
        self._manual_clear_cover = False
        self.manual_cover_label.setText(f"将设为手动封面：{Path(path).name}")

    def _mark_manual_clear_cover(self) -> None:
        if not self._manual_form_item_id:
            return
        self._manual_cover_path = ""
        self._manual_clear_cover = True
        self.manual_cover_label.setText("保存时恢复自动封面（移除手动/刮削封面）")

    def _save_manual_edit(self) -> None:
        if self._busy:
            return
        iid = self._current_item_id()
        item = self._item_by_id.get(iid)
        if item is None:
            self.status_label.setText("请先在左侧选择条目。")
            return
        year_val = self.manual_year_spin.value()
        year = year_val if 1000 <= year_val <= 9999 else None
        tags = normalize_tag_list(self.manual_tags_edit.text())
        try:
            result = apply_manual_metadata(
                self.catalog,
                self.thumbs,
                iid,
                title=self.manual_title_edit.text(),
                creator=self.manual_creator_edit.text(),
                description=self.manual_desc_edit.toPlainText(),
                year=year,
                tags=tags,
                cover_path=self._manual_cover_path or None,
                clear_cover=self._manual_clear_cover,
            )
        except Exception as exc:
            self.status_label.setText(f"手动保存失败：{exc}")
            return
        self._errors[iid] = (
            f"封面未更新：{result['cover_error']}" if result.get("cover_error") else ""
        )
        removed = 0
        if result.get("changed"):
            self._states[iid] = "applied"
            self._matches.pop(iid, None)
            self._applied[iid] = "manual"
            self._changed_ids.add(iid)
            self.changed.emit(sorted(self._changed_ids))
            if self._pending_mode:
                removed = self._remove_pending_rows([iid])
            fresh = self.catalog.get_item(iid)
            title_now = str((fresh or item).get("title") or "")
            self.status_label.setText(
                f"已保存手动填写：{title_now}"
                + (f"（{self._errors[iid]}）" if self._errors[iid] else "")
                + ("；已移出待刮削列表" if removed else "")
            )
        else:
            self.status_label.setText("手动填写未产生变化。")
        if not removed:
            fresh = self.catalog.get_item(iid)
            if fresh is not None:
                self._item_by_id[iid] = fresh
            self._refresh_item_row(iid)
            self._populate_manual_form(iid)
        self._refresh_action_state()

    def _item_kind_label(self, kind: str) -> str:
        cat = self._categories.get(kind) or {}
        return str(cat.get("label") or KINDS.get(kind, kind))

    def _state_suffix(self, item_id: str) -> str:
        state = self._states.get(item_id, "idle")
        return {
            "running": " · 匹配中…",
            "matched": " · 已匹配",
            "review": " · 待确认",
            "not_found": " · 未找到",
            "error": " · 失败",
            "unsupported": " · 不支持",
            "applied": " · 已应用",
        }.get(state, "")

    def _refresh_item_row(self, item_id: str) -> None:
        row = self._item_rows.get(item_id)
        item = self._item_by_id.get(item_id)
        if row is None or item is None:
            return
        text = f"{item.get('title') or '未命名'} · {self._item_kind_label(str(item.get('kind') or ''))}"
        text += self._state_suffix(item_id)
        row.setText(text)
        lines = [text]
        if item.get("creator"):
            lines.append(f"作者/导演：{item['creator']}")
        error = self._errors.get(item_id)
        if error:
            lines.append(f"状态：{error}")
        match = self._matches.get(item_id)
        if match is not None:
            lines.append(f"候选：{match.title}（{self.service.label_for(match.source)} #{match.source_id}）")
        row.setToolTip("\n".join(lines))

    def _apply_item_filter(self, _text: str = "") -> None:
        needle = self.item_filter_edit.text().strip().casefold()
        for iid, row in self._item_rows.items():
            item = self._item_by_id.get(iid) or {}
            haystack = " ".join(
                str(item.get(key) or "") for key in ("title", "creator", "description", "kind")
            ).casefold()
            row.setHidden(bool(needle) and needle not in haystack)
        self._update_item_count_label()

    def _select_all_items(self) -> None:
        self.item_list.selectAll()
        self._refresh_action_state()

    def _clear_item_selection(self) -> None:
        self.item_list.clearSelection()
        self._refresh_action_state()

    def _selected_item_ids(self) -> list[str]:
        return [
            str(item.data(Qt.ItemDataRole.UserRole))
            for item in self.item_list.selectedItems()
            if item.data(Qt.ItemDataRole.UserRole)
        ]

    def _current_item_id(self) -> str:
        item = self.item_list.currentItem()
        if item is None:
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def _on_current_item_changed(self, current, _previous) -> None:
        iid = str(current.data(Qt.ItemDataRole.UserRole) or "") if current is not None else ""
        item = self._item_by_id.get(iid)
        if item is None:
            self.query_edit.clear()
            self._show_candidates_for("")
            self.source_hint.setText("")
            self._show_preview_page()
            self._refresh_action_state()
            return
        self.query_edit.setText(str(item.get("title") or ""))
        self._show_candidates_for(iid)
        self._refresh_source_hint()
        if self.detail_stack.currentWidget() is self.manual_card:
            self._populate_manual_form(iid)
        self._refresh_source_hint()
        self._refresh_action_state()

    # ------------------------------------------------------------- candidates
    def _show_candidates_for(self, item_id: str) -> None:
        self.candidate_list.blockSignals(True)
        self.candidate_list.clear()
        self._preview_candidate = None
        candidates = list(self._candidates.get(item_id, []))
        candidates.sort(key=lambda c: (-c.match_score, -int(c.collection_total or 0)))
        for cand in candidates:
            row = QListWidgetItem(self._candidate_text(cand))
            row.setData(Qt.ItemDataRole.UserRole, cand.to_dict())
            tooltip = cand.description[:320] if cand.description else (cand.name or cand.title)
            if cand.source_url:
                tooltip = f"{tooltip}\n{cand.source_url}"
            row.setToolTip(tooltip)
            self.candidate_list.addItem(row)
        match = self._matches.get(item_id)
        selected_row = -1
        if match is not None:
            for idx in range(self.candidate_list.count()):
                data = self.candidate_list.item(idx).data(Qt.ItemDataRole.UserRole) or {}
                if str(data.get("source_id") or "") == match.source_id and str(data.get("source") or "") == match.source:
                    selected_row = idx
                    break
        if selected_row >= 0:
            self.candidate_list.setCurrentRow(selected_row)
            self._show_candidate_preview(match)
        elif candidates:
            self._show_candidate_preview(candidates[0])
        else:
            self._show_candidate_preview(None)
        self.candidate_list.blockSignals(False)

    def _candidate_text(self, cand: ScrapeCandidate) -> str:
        source_label = self.service.label_for(cand.source)
        parts = [cand.title, source_label, cand.subject_type_label]
        if cand.year:
            parts.append(str(cand.year))
        if cand.community_score:
            parts.append(f"评分 {cand.community_score:.1f}")
        parts.append(f"匹配 {int(round(cand.match_score * 100))}%")
        return " · ".join(parts)

    def _on_candidate_changed(self, current, _previous) -> None:
        iid = self._current_item_id()
        if current is None or not iid:
            return
        cand = ScrapeCandidate.from_dict(current.data(Qt.ItemDataRole.UserRole))
        if not cand.source_id:
            return
        if self._busy and self._worker_kind == "match":
            self._user_picked.add(iid)
        self._matches[iid] = cand
        self._errors.pop(iid, None)
        if self._applied.get(iid) == self._candidate_key(cand.source, cand.source_id):
            self._states[iid] = "applied"
        else:
            self._states[iid] = "matched"
        self._refresh_item_row(iid)
        if self.detail_stack.currentWidget() is self.manual_card:
            self._show_preview_page()
        self._show_candidate_preview(cand)
        self._refresh_action_state()

    def _show_candidate_preview(self, cand: ScrapeCandidate | None) -> None:
        self._preview_candidate = cand
        if cand is None:
            self.candidate_title.setText("选择左侧条目并搜索候选")
            self.candidate_title.setToolTip("")
            self.candidate_meta.setText("")
            self.candidate_tags.setText("")
            self.candidate_summary.setPlainText("")
            self.cover_label.setPixmap(QPixmap())
            self.cover_label.setText("暂无封面")
            return
        self.candidate_title.setText(cand.title or cand.name)
        self.candidate_title.setToolTip(
            "\n".join(x for x in (cand.name, cand.source_url) if x)
        )
        source_label = self.service.label_for(cand.source)
        meta: list[str] = [source_label, cand.subject_type_label]
        if cand.year:
            meta.append(str(cand.year))
        if cand.platform and cand.platform != source_label:
            meta.append(cand.platform)
        if cand.community_score:
            meta.append(f"社区评分 {cand.community_score:.1f}")
        if cand.collection_total:
            meta.append(f"{cand.collection_total} 人收藏")
        if cand.creator:
            meta.append(f"作者/创建者：{cand.creator}")
        meta_text = " · ".join(meta)
        if cand.name and cand.name != cand.title:
            meta_text = f"原名：{cand.name}\n{meta_text}"
        self.candidate_meta.setText(meta_text)
        self.candidate_tags.setText("标签：" + (" · ".join(cand.tags) if cand.tags else "—"))
        self.candidate_summary.setPlainText(cand.description or "（无简介）")
        self.candidate_summary.verticalScrollBar().setValue(0)
        self._show_cover(cand.cover_url)

    # ------------------------------------------------------------- cover preview
    def _set_cover_pixmap(self, pixmap: QPixmap | None) -> None:
        if pixmap is None or pixmap.isNull():
            self.cover_label.setPixmap(QPixmap())
            self.cover_label.setText("暂无封面")
            return
        scaled = pixmap.scaled(
            128, 176,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.cover_label.setPixmap(scaled)

    def _show_cover(self, url: str) -> None:
        if not url:
            self._set_cover_pixmap(None)
            return
        cached = self._cover_cache.get(url)
        if cached is not None and not cached.isNull():
            self._set_cover_pixmap(cached)
            return
        self.cover_label.setPixmap(QPixmap())
        self.cover_label.setText("封面加载中…")
        if url in self._cover_requested:
            return
        self._cover_requested.add(url)
        self._cover_pool.start(_CoverJob(self.service, url, self._cover_signals))

    def _on_cover_loaded(self, url: str, data) -> None:
        self._cover_requested.discard(url)
        if not data:
            if self._preview_candidate is not None and self._preview_candidate.cover_url == url:
                self.cover_label.setText("封面加载失败")
            return
        pix = QPixmap()
        if not pix.loadFromData(data):
            return
        self._cover_cache[url] = pix
        if self._preview_candidate is not None and self._preview_candidate.cover_url == url:
            self._set_cover_pixmap(pix)

    # ------------------------------------------------------------- actions state
    def _pending_match_ids(self) -> list[str]:
        out: list[str] = []
        for iid in self._item_by_id:
            cand = self._matches.get(iid)
            if cand is not None and self._applied.get(iid) != self._candidate_key(cand.source, cand.source_id):
                out.append(iid)
        return out

    def _refresh_action_state(self) -> None:
        busy = self._busy
        picking = (not busy) or self._worker_kind == "match"
        iid = self._current_item_id()
        selected = self._selected_item_ids()
        pending = self._pending_match_ids()
        has_item = bool(iid)
        has_candidate = bool(has_item and self._preview_candidate is not None)
        manual_active = self.detail_stack.currentWidget() is self.manual_card
        # 忙碌只锁“发起新任务/写回数据”的动作；浏览、过滤、选候选不锁（apply 期间候选禁用，
        # 避免后台写回条目时用户又改了当前候选映射）。
        self.item_filter_edit.setEnabled(True)
        self.item_list.setEnabled(True)
        self.candidate_list.setEnabled(picking)
        self.query_edit.setEnabled(has_item)
        self.source_combo.setEnabled(has_item)
        self.btn_search.setEnabled(not busy and has_item)
        self.btn_match.setEnabled(not busy and bool(selected))
        if busy and self._worker_kind == "match":
            self.btn_match.setText("匹配中…")
        else:
            self.btn_match.setText(f"匹配所选（{len(selected)}）" if selected else "匹配所选")
        self.btn_select_all.setEnabled(bool(self._items))
        self.btn_clear_selection.setEnabled(bool(selected))
        self.btn_manual.setEnabled(not busy and has_item)
        self.btn_manual.setText("返回候选" if manual_active else "手动填写")
        self.btn_apply_current.setEnabled(not busy and has_candidate and not manual_active)
        self.btn_apply_matched.setEnabled(not busy and bool(pending))
        self.btn_apply_matched.setText(f"应用匹配项（{len(pending)}）")
        self.chk_overwrite.setEnabled(True)
        self.chk_overwrite_cover.setEnabled(True)
        self.manual_card.setEnabled(not busy)
        self.btn_close.setEnabled(True)
        self.btn_close.setText("取消并关闭" if busy else "关闭")

    # ------------------------------------------------------------- workers
    def _start_worker(self, kind: str, worker: QThread) -> None:
        self._worker = worker
        self._worker_kind = kind
        self._busy = True
        self.progress_bar.show()
        self.busy_spinner.set_running(True)
        self._refresh_action_state()
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))

    def _on_worker_finished(self, worker) -> None:
        if self._worker is worker:
            self._worker = None
            self._worker_kind = ""
            self._busy = False
            self._user_picked.clear()
            self.progress_bar.hide()
            self.busy_spinner.set_running(False)
            self._refresh_action_state()
            if self._close_when_idle:
                self._close_when_idle = False
                QTimer.singleShot(0, self.accept)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _cancel_worker(self) -> None:
        worker = self._worker
        if worker is not None and hasattr(worker, "cancel"):
            try:
                worker.cancel()
            except Exception:
                pass

    def _start_search(self) -> None:
        if self._busy:
            return
        iid = self._current_item_id()
        item = self._item_by_id.get(iid)
        if item is None:
            self.status_label.setText("请先在左侧选择条目。")
            return
        source = str(self.source_combo.currentData() or "auto")
        if source == "auto" and not self._auto_source_ids(iid):
            self.status_label.setText(
                "该分类暂无自动来源；请在上方选择具体来源搜索，或使用「手动填写」。"
            )
            return
        keyword = self.query_edit.text().strip() or str(item.get("title") or "")
        if not keyword:
            self.status_label.setText("请输入搜索关键词。")
            return
        kind = str(item.get("kind") or "")
        family = self._item_family(iid)
        worker = _SearchWorker(self.service, source, keyword, kind, family, self)
        worker.done.connect(lambda payload, error, i=iid: self._on_search_done(i, payload, error))
        self.progress_bar.setRange(0, 0)
        self._start_worker("search", worker)
        src_text = "自动来源" if source == "auto" else self.service.label_for(source)
        self.status_label.setText(f"正在从 {src_text} 搜索「{keyword}」…")
        worker.start()

    def _on_search_done(self, iid: str, payload, error: str) -> None:
        item = self._item_by_id.get(iid)
        if item is None:
            return
        if error:
            self._errors[iid] = error
            self._states[iid] = "error"
            self._refresh_item_row(iid)
            self.status_label.setText(f"搜索失败：{error}")
            return
        candidates = rank_candidates(
            str(item.get("title") or ""),
            [ScrapeCandidate.from_dict(raw) for raw in (payload or [])],
        )
        self._candidates[iid] = candidates
        self._matches.pop(iid, None)
        self._errors.pop(iid, None)
        self._states[iid] = "review" if candidates else "not_found"
        self._refresh_item_row(iid)
        if iid == self._current_item_id():
            self._show_preview_page()
            self._show_candidates_for(iid)
        self.status_label.setText(
            f"找到 {len(candidates)} 个候选：点击候选后应用，或继续匹配其他条目。"
            if candidates else "没有找到候选，可调整关键词后重试。"
        )

    def _start_match_selected(self) -> None:
        if self._busy:
            return
        ids = self._selected_item_ids()
        if not ids:
            self.status_label.setText("请先在左侧选择要匹配的条目（可 Ctrl/Shift 多选或全选）。")
            return
        payload: list[dict] = []
        for iid in ids:
            item = self._item_by_id.get(iid)
            if item is None:
                continue
            kind = str(item.get("kind") or "")
            family = self._item_family(iid)
            payload.append({
                "id": iid,
                "title": str(item.get("title") or ""),
                "kind": kind,
                "family": family,
            })
            if self.service.auto_sources(kind, family):
                self._states[iid] = "running"
                self._errors.pop(iid, None)
                self._refresh_item_row(iid)
        if not payload:
            self.status_label.setText("没有可匹配的条目。")
            return
        worker = _MatchWorker(self.service, payload, self)
        worker.progress.connect(self._on_match_progress)
        worker.source_progress.connect(self._on_match_source_progress)
        worker.partial.connect(self._on_match_partial)
        worker.item_done.connect(self._on_match_item_done)
        worker.all_done.connect(self._on_match_all_done)
        self.progress_bar.setRange(0, len(payload))
        self.progress_bar.setValue(0)
        self._start_worker("match", worker)
        self.status_label.setText(f"开始匹配 {len(payload)} 个条目…")
        worker.start()

    def _on_match_progress(self, index: int, total: int, title: str) -> None:
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(index)
        self.status_label.setText(f"匹配中 {index + 1}/{total}：{title}")

    def _on_match_source_progress(self, source_label: str, title: str) -> None:
        self.status_label.setText(f"正在从 {source_label} 匹配「{title}」…")

    def _apply_match_result(self, iid: str, result: dict) -> None:
        if iid not in self._item_by_id:
            return
        state = str(result.get("state") or "error")
        candidates = [
            ScrapeCandidate.from_dict(raw) for raw in (result.get("candidates") or [])
        ]
        if iid in self._user_picked:
            # 用户在匹配期间手选了候选：只补充候选池，保留手选与对应状态。
            if candidates:
                self._candidates[iid] = candidates
            self._refresh_item_row(iid)
            if iid == self._current_item_id():
                self._show_candidates_for(iid)
            return
        self._states[iid] = state
        self._errors[iid] = str(result.get("error") or "")
        if candidates:
            self._candidates[iid] = candidates
        best_raw = result.get("best")
        if state == "matched" and best_raw:
            self._matches[iid] = ScrapeCandidate.from_dict(best_raw)
        else:
            self._matches.pop(iid, None)
        self._refresh_item_row(iid)
        if iid == self._current_item_id():
            self._show_candidates_for(iid)

    def _on_match_partial(self, iid: str, result: dict) -> None:
        self._apply_match_result(iid, result)
        if iid != self._current_item_id():
            return
        label = str(result.get("source_label") or "")
        state = str(result.get("state") or "")
        if label and state == "matched":
            self.status_label.setText(f"已从 {label} 匹配到候选…")
        elif label and result.get("candidates"):
            self.status_label.setText(f"已从 {label} 得到候选，继续尝试其他来源…")

    def _on_match_item_done(self, iid: str, result: dict) -> None:
        self._apply_match_result(iid, result)

    def _on_match_all_done(self, summary: dict) -> None:
        if summary.get("cancelled"):
            for iid, state in list(self._states.items()):
                if state == "running":
                    self._states[iid] = "idle"
                    self._refresh_item_row(iid)
        parts: list[str] = []
        if summary.get("matched"):
            parts.append(f"已匹配 {summary['matched']} 项")
        if summary.get("review"):
            parts.append(f"待确认 {summary['review']} 项")
        if summary.get("not_found"):
            parts.append(f"未找到 {summary['not_found']} 项")
        if summary.get("error"):
            parts.append(f"失败 {summary['error']} 项")
        if summary.get("unsupported"):
            parts.append(f"不支持 {summary['unsupported']} 项")
        if summary.get("cancelled"):
            parts.append("已取消剩余项")
        if summary.get("fatal"):
            parts.append(f"任务失败：{summary['fatal']}")
        self.status_label.setText("批量匹配完成：" + ("，".join(parts) if parts else "无结果"))
        self._refresh_action_state()

    def _apply_jobs(self, jobs: list[dict], label: str) -> None:
        if self._busy or not jobs:
            return
        worker = _ApplyWorker(self.service, self.catalog.db_path, self.vault_root, jobs, self)
        worker.progress.connect(self._on_apply_progress)
        worker.item_done.connect(self._on_apply_item_done)
        worker.all_done.connect(self._on_apply_all_done)
        self.progress_bar.setRange(0, len(jobs))
        self.progress_bar.setValue(0)
        self._start_worker("apply", worker)
        self.status_label.setText(f"正在应用 {len(jobs)} 项（{label}）…")
        worker.start()

    def _apply_current(self) -> None:
        iid = self._current_item_id()
        cand = self._preview_candidate
        item = self._item_by_id.get(iid)
        if iid and cand and item:
            self._matches[iid] = cand
        if not iid or not cand or item is None:
            self.status_label.setText("请先搜索并点击一个候选。")
            return
        job = {
            "item_id": iid,
            "title": str(item.get("title") or ""),
            "candidate": cand.to_dict(),
            "overwrite_existing": self.chk_overwrite.isChecked(),
            "overwrite_manual_cover": self.chk_overwrite_cover.isChecked(),
        }
        self._apply_jobs([job], "当前候选")

    def _apply_matched(self) -> None:
        pending = self._pending_match_ids()
        if not pending:
            self.status_label.setText("没有待应用的匹配项；可先匹配或点击候选选择。")
            return
        jobs: list[dict] = []
        for iid in pending:
            item = self._item_by_id.get(iid)
            cand = self._matches.get(iid)
            if item is None or cand is None:
                continue
            jobs.append({
                "item_id": iid,
                "title": str(item.get("title") or ""),
                "candidate": cand.to_dict(),
                "overwrite_existing": self.chk_overwrite.isChecked(),
                "overwrite_manual_cover": self.chk_overwrite_cover.isChecked(),
            })
        self._apply_jobs(jobs, "匹配项")

    def _on_apply_progress(self, index: int, total: int, title: str) -> None:
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(index)
        self.status_label.setText(f"应用中 {index + 1}/{total}：{title}")

    def _on_apply_item_done(self, iid: str, result: dict) -> None:
        if iid not in self._item_by_id:
            return
        if result.get("ok"):
            self._states[iid] = "applied"
            self._applied[iid] = self._candidate_key(
                str(result.get("source") or ""), str(result.get("source_id") or "")
            )
            self._changed_ids.add(iid)
            note = str(result.get("cover_error") or "")
            self._errors[iid] = f"封面未更新：{note}" if note else ""
        else:
            self._states[iid] = "error"
            self._errors[iid] = str(result.get("error") or "应用失败")
        fresh = self.catalog.get_item(iid)
        if fresh is not None:
            self._item_by_id[iid] = fresh
        self._refresh_item_row(iid)
        if iid == self._current_item_id():
            self._show_candidates_for(iid)

    def _on_apply_all_done(self, summary: dict) -> None:
        parts: list[str] = []
        if summary.get("applied"):
            parts.append(f"已应用 {summary['applied']} 项")
        if summary.get("failed"):
            parts.append(f"失败 {summary['failed']} 项")
        if summary.get("cancelled"):
            parts.append(f"取消 {summary['cancelled']} 项")
        if summary.get("fatal"):
            parts.append(f"任务失败：{summary['fatal']}")
        removed = 0
        if self._pending_mode and self._changed_ids:
            removed = self._remove_pending_rows(self._changed_ids)
        status = "刮削完成：" + ("，".join(parts) if parts else "没有变化")
        if removed:
            status += f"；已移出待刮削列表 {removed} 项"
        self.status_label.setText(status)
        if self._changed_ids:
            self.changed.emit(sorted(self._changed_ids))

    # ------------------------------------------------------------- close
    def is_busy(self) -> bool:
        """搜索/匹配/应用线程是否正在运行；主窗口在库导出/转移与退出前据此阻止操作。"""
        return bool(getattr(self, "_busy", False))

    def _on_close_clicked(self) -> None:
        if self._busy:
            self._close_when_idle = True
            self._cancel_worker()
            self.status_label.setText("正在取消当前任务…")
            self._refresh_action_state()
            return
        self.accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._busy:
            event.ignore()
            self._on_close_clicked()
            return
        self._cancel_worker()
        try:
            self._cover_pool.clear()
        except Exception:
            pass
        super().closeEvent(event)
