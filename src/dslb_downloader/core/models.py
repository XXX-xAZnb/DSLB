"""核心数据模型、任务状态机与适配器协议（不依赖 DSLB）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class TaskStatus:
    """任务状态常量（字符串）。

    pending → queued → downloading → completed → import_ready → imported
    旁路：downloading ↔ paused；pending/queued/downloading/paused/failed → cancelled；
    queued/downloading → failed；failed/cancelled → pending（重试）。
    """

    PENDING = "pending"
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    COMPLETED = "completed"
    IMPORT_READY = "import_ready"
    IMPORTED = "imported"
    FAILED = "failed"
    CANCELLED = "cancelled"


TASK_STATUSES: tuple[str, ...] = (
    TaskStatus.PENDING,
    TaskStatus.QUEUED,
    TaskStatus.DOWNLOADING,
    TaskStatus.PAUSED,
    TaskStatus.COMPLETED,
    TaskStatus.IMPORT_READY,
    TaskStatus.IMPORTED,
    TaskStatus.FAILED,
    TaskStatus.CANCELLED,
)
TASK_STATUS_LABELS: dict[str, str] = {
    TaskStatus.PENDING: "待入队",
    TaskStatus.QUEUED: "排队中",
    TaskStatus.DOWNLOADING: "下载中",
    TaskStatus.PAUSED: "已暂停",
    TaskStatus.COMPLETED: "已下载",
    TaskStatus.IMPORT_READY: "待入库",
    TaskStatus.IMPORTED: "已入库",
    TaskStatus.FAILED: "失败",
    TaskStatus.CANCELLED: "已取消",
}

# 允许的状态迁移（source -> 可到达集合）。
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    TaskStatus.PENDING: frozenset(
        {TaskStatus.QUEUED, TaskStatus.PAUSED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
    TaskStatus.QUEUED: frozenset(
        {
            TaskStatus.DOWNLOADING,
            TaskStatus.PAUSED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.PENDING,
        }
    ),
    TaskStatus.DOWNLOADING: frozenset(
        {TaskStatus.COMPLETED, TaskStatus.PAUSED, TaskStatus.FAILED, TaskStatus.CANCELLED}
    ),
    TaskStatus.PAUSED: frozenset(
        {
            TaskStatus.DOWNLOADING,
            TaskStatus.QUEUED,
            TaskStatus.CANCELLED,
            TaskStatus.FAILED,
            TaskStatus.PENDING,
        }
    ),
    TaskStatus.COMPLETED: frozenset({TaskStatus.IMPORT_READY, TaskStatus.PENDING}),
    TaskStatus.IMPORT_READY: frozenset({TaskStatus.IMPORTED, TaskStatus.PENDING}),
    TaskStatus.IMPORTED: frozenset(),
    TaskStatus.FAILED: frozenset(
        {TaskStatus.PENDING, TaskStatus.QUEUED, TaskStatus.CANCELLED}
    ),
    TaskStatus.CANCELLED: frozenset({TaskStatus.PENDING, TaskStatus.QUEUED}),
}


class InvalidTransition(ValueError):
    """不允许的任务状态迁移。"""


def can_transition(from_status: str, to_status: str) -> bool:
    return to_status in ALLOWED_TRANSITIONS.get(from_status, frozenset())


def check_transition(from_status: str, to_status: str) -> None:
    if not can_transition(from_status, to_status):
        raise InvalidTransition(f"非法任务状态迁移: {from_status} → {to_status}")


class DownloaderError(Exception):
    """本项目业务异常基类。"""


class QueueError(DownloaderError):
    """队列操作失败（后端报错、非法状态、路径越界等）。"""


class SourceError(DownloaderError):
    """来源适配器抓取/解析失败。"""


@dataclass
class Subscription:
    id: str
    name: str
    media_type: str
    source_type: str
    source_url: str
    enabled: bool = True
    target_kind: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    interval_min: int = 60
    rules: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    title_template: str = ""
    created_at_ms: int = 0
    updated_at_ms: int = 0
    last_checked_at_ms: int | None = None
    last_status: str = ""
    last_error: str = ""


@dataclass
class Candidate:
    """来源适配器产出的统一候选对象；站点字段只放 raw。"""

    guid: str
    title: str
    url: str
    published_at_ms: int | None = None
    media_type: str = ""
    source_type: str = ""
    suggested_tags: list[str] = field(default_factory=list)
    suggested_meta: dict[str, Any] = field(default_factory=dict)
    size_bytes: int | None = None
    quality: str = ""
    video_codec: str = ""
    audio_codec: str = ""
    format: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class DownloadTask:
    id: str
    status: str
    backend: str
    source_url: str
    title: str = ""
    media_type: str = ""
    target_kind: str = ""
    subscription_id: str | None = None
    entry_id: int | None = None
    tags: list[str] = field(default_factory=list)
    remote_id: str = ""
    staging_dir: str = ""
    progress: float = 0.0
    speed_bps: int = 0
    remaining_ms: int | None = None
    error: str = ""
    attempts: int = 0
    created_at_ms: int = 0
    started_at_ms: int | None = None
    finished_at_ms: int | None = None
    updated_at_ms: int = 0
    handoff_state: str = "none"
    handoff_job_id: str = ""
    handoff_message: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class RemoteTask:
    remote_id: str
    raw: dict[str, Any] = field(default_factory=dict)


REMOTE_STATES: tuple[str, ...] = (
    "queued",
    "downloading",
    "paused",
    "completed",
    "failed",
    "cancelled",
    "unknown",
)


@dataclass
class RemoteStatus:
    remote_id: str
    state: str = "unknown"
    progress: float = 0.0
    speed_bps: int = 0
    remaining_ms: int | None = None
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    save_path: str = ""
    error: str = ""
    message: str = ""
    # 后端附加结果（实际下载画质/文件信息等）；完成时由队列并入 task.meta["download_result"]
    extra: dict[str, Any] = field(default_factory=dict)
    # 运行中附加细节（如 BT 做种数/对端数/等待时长）；不写入完成结果
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class BackendHealth:
    backend: str
    available: bool
    version: str = ""
    message: str = ""
    checked_at_ms: int = 0


@dataclass
class ResolvedFile:
    url: str
    name: str = ""
    size_bytes: int | None = None
    is_dir: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class CheckReport:
    subscription_id: str
    status: str = "ok"  # ok | error
    fetched: int = 0
    accepted: int = 0
    skipped_duplicate: int = 0
    skipped_rule: int = 0
    skipped_cross_duplicate: int = 0
    skipped_limit: int = 0
    # 首次检查「只关注之后的新内容 / 最新 N 条」时记为已见但不建任务的候选数
    skipped_baseline: int = 0
    task_ids: list[str] = field(default_factory=list)
    reasons: dict[str, int] = field(default_factory=dict)
    error: str = ""
    preview: bool = False
    # 预览（dry-run）时本次会创建的任务摘要；真实检查保持为空。
    preview_items: list[dict[str, Any]] = field(default_factory=list)

    def add_reason(self, code: str) -> None:
        self.reasons[code] = self.reasons.get(code, 0) + 1


@dataclass
class SearchHit:
    """统一搜索结果条目（不写库、不建任务）。"""

    source: str
    kind: str  # "bangumi"（番剧实体，可订阅 RSS）| "release"（具体发布/资源）
    title: str
    url: str
    subscription_source_type: str = ""
    subscription_url: str = ""
    size_bytes: int | None = None
    published_at_ms: int | None = None
    author: str = ""
    seeders: int | None = None
    season: int | None = None
    episode: float | None = None
    quality: str = ""
    suggested_rules: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class SearchReport:
    keyword: str
    hits: list[SearchHit] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)


@dataclass
class RecoverReport:
    total: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    failed_orphans: int = 0


class SourceAdapter(Protocol):
    """来源适配器：只产出统一 Candidate，不把站点字段泄漏进核心。"""

    source_type: str

    def fetch(self, subscription: Subscription) -> list[Candidate]: ...


class DownloadBackend(Protocol):
    """下载后端：Web API / JSON-RPC / 子进程的统一边界。"""

    name: str

    def health(self) -> BackendHealth: ...

    def add(self, task: DownloadTask, source_payload: Any = None) -> RemoteTask: ...

    def poll(self, remote_ids: list[str]) -> list[RemoteStatus]: ...

    def pause(self, remote_id: str) -> None: ...

    def resume(self, remote_id: str) -> None: ...

    def remove(self, remote_id: str, *, delete_files: bool = False) -> bool | None: ...


class ArtifactBuilder(Protocol):
    """整理层：把下载完成的任务产物变成 draft 列表（批次 4 实现）。"""

    def build(self, task: DownloadTask, downloaded_paths: list[str]) -> list[dict[str, Any]]: ...


class PanResolver(Protocol):
    """网盘解析器（批次 6 可选）：分享链接 → 文件/直链列表。"""

    def resolve(
        self, share_url: str, password: str = "", account_ref: str = ""
    ) -> list[ResolvedFile]: ...
