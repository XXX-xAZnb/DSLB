"""dslb.download.handoff.v1 契约：校验、构造、原子写出与文件可用性自检。

只使用 Python 标准库，不 import dslb。JSON Schema 文档见
docs/handoff.v1.schema.json，字段语义见 docs/ARCHITECTURE.md 第 6 节。

核心约束：
- 顶层 schema 固定为 "dslb.download.handoff.v1"；
- item.draft 与 DSLB ItemDraft.to_dict() 字段一致，kind 必须是 DSLB 已有分类；
- draft.files 至少一个 [绝对路径, 相对文件名]；相对文件名必须通过 validate_rel_name；
- draft.meta 只允许 JSON 基础类型，且不允许 Cookie/密码/Token 类敏感键；
- 清单只能通过 write_manifest 原子写出（同目录临时文件 + os.replace）。
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

from .kinds import DSLB_KINDS

SCHEMA_ID = "dslb.download.handoff.v1"
PRODUCER = "DSLB-Downloader"
ITEM_STATUSES: tuple[str, ...] = ("ready", "held", "expired")
ITEM_STATUS_LABELS: dict[str, str] = {
    "ready": "可导入",
    "held": "暂缓",
    "expired": "已过期",
}
# 约定后端名（backend 字段允许扩展字符串，这里是文档化的已知值）。
KNOWN_BACKENDS: tuple[str, ...] = (
    "qbittorrent", "aria2", "ytdlp", "manual", "external", "native", "bilibili",
)

MAX_REL_NAME_LEN = 200
MAX_REL_DEPTH = 6
MAX_REL_SEGMENT_LEN = 80

JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
PRODUCER_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_FILENAME_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SECRET_KEY_RE = re.compile(
    r"(?i)(cookie|passw|secret|token|authorization|credential|api[_-]?key|session)"
)
_INVALID_SEGMENT_CHARS = set('<>:"\\|?*') | {chr(code) for code in range(32)}
_RESERVED_WIN_NAMES = (
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

_MANIFEST_KEYS: tuple[str, ...] = (
    "schema",
    "producer",
    "producer_version",
    "generated_at_ms",
    "items",
)
_ITEM_KEYS: tuple[str, ...] = ("job_id", "subscription_id", "backend", "status", "draft")
_DRAFT_KEYS: tuple[str, ...] = (
    "title",
    "kind",
    "tags",
    "creator",
    "description",
    "meta",
    "files",
)


class HandoffError(ValueError):
    """清单结构不符合 dslb.download.handoff.v1。"""

    def __init__(self, errors: str | Iterable[str]):
        if isinstance(errors, str):
            errors = [errors]
        self.errors: list[str] = list(errors)
        super().__init__("; ".join(self.errors))


# --------------------------------------------------------------------------- 基础校验


def _add(errors: list[str], path: str, message: str) -> None:
    errors.append(f"{path}: {message}")


def _is_int(value: Any) -> bool:
    # bool 是 int 的子类，必须排除。
    return type(value) is int


def _check_keys(
    obj: Any, expected: tuple[str, ...], path: str, errors: list[str]
) -> bool:
    if not isinstance(obj, dict):
        _add(errors, path, "必须是 JSON 对象")
        return False
    missing = [key for key in expected if key not in obj]
    if missing:
        _add(errors, path, "缺少字段 " + ", ".join(missing))
    extra = sorted(str(key) for key in obj if key not in expected)
    if extra:
        _add(errors, path, "多余字段 " + ", ".join(extra))
    return True


def _validate_json_value(
    value: Any,
    path: str,
    errors: list[str],
    depth: int = 0,
    *,
    forbid_secret_keys: bool = False,
) -> None:
    """校验 meta 只包含 JSON 基础类型；可选禁止敏感键名。"""
    if depth > 32:
        _add(errors, path, "嵌套层级过深")
        return
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            _add(errors, path, "必须是有限数字")
        return
    if isinstance(value, list):
        for index, entry in enumerate(value):
            _validate_json_value(
                entry,
                f"{path}[{index}]",
                errors,
                depth + 1,
                forbid_secret_keys=forbid_secret_keys,
            )
        return
    if isinstance(value, dict):
        for key, entry in value.items():
            if not isinstance(key, str):
                _add(errors, path, "对象键必须是字符串")
                continue
            if forbid_secret_keys and _SECRET_KEY_RE.search(key):
                _add(errors, f"{path}.{key}", "meta 不得包含 Cookie/密码/Token 类敏感键")
            _validate_json_value(
                entry,
                f"{path}.{key}",
                errors,
                depth + 1,
                forbid_secret_keys=forbid_secret_keys,
            )
        return
    _add(errors, path, f"不是 JSON 基础类型: {type(value).__name__}")


def find_secret_keys(value: Any, path: str = "meta") -> list[str]:
    """递归返回命中凭据/敏感键名的键路径（list[str]），用于在入库/建任务前拦截。"""
    hits: list[str] = []

    def walk(item: Any, where: str, depth: int) -> None:
        if depth > 32:
            return
        if isinstance(item, dict):
            for key, entry in item.items():
                if not isinstance(key, str):
                    walk(entry, f"{where}[?]", depth + 1)
                    continue
                child = f"{where}.{key}"
                if _SECRET_KEY_RE.search(key):
                    hits.append(child)
                walk(entry, child, depth + 1)
        elif isinstance(item, (list, tuple)):
            for index, entry in enumerate(item):
                walk(entry, f"{where}[{index}]", depth + 1)

    walk(value, path, 0)
    return hits


def validate_rel_name(rel_name: Any) -> list[str]:
    """校验 handoff.files 的相对文件名；返回错误列表。"""
    errors: list[str] = []
    if not isinstance(rel_name, str) or not rel_name:
        return ["相对文件名必须是非空字符串"]
    if len(rel_name) > MAX_REL_NAME_LEN:
        errors.append(f"相对文件名过长（{len(rel_name)} > {MAX_REL_NAME_LEN}）")
    if rel_name.startswith("/") or rel_name.endswith("/"):
        errors.append("相对文件名不能以 / 开头或结尾")
    if "\\" in rel_name:
        errors.append("相对文件名必须用 / 分层，不能包含反斜杠")
    segments = rel_name.split("/")
    if len(segments) > MAX_REL_DEPTH:
        errors.append(f"相对路径层级过多（{len(segments)} > {MAX_REL_DEPTH}）")
    for segment in segments:
        if not segment:
            errors.append("相对文件名不能包含空路径段")
            continue
        if segment in (".", ".."):
            errors.append("相对文件名不能包含 . 或 .. 路径段")
            continue
        if segment != segment.strip():
            errors.append(f"路径段首尾不能有空白: {segment!r}")
        if segment.endswith("."):
            errors.append(f"路径段不能以点结尾: {segment!r}")
        bad = sorted({ch for ch in segment if ch in _INVALID_SEGMENT_CHARS})
        if bad:
            errors.append(f"路径段含非法字符 {''.join(bad)!r}: {segment!r}")
        reserved_head = segment.split(".", 1)[0].strip().rstrip(".").lower()
        if reserved_head in _RESERVED_WIN_NAMES:
            errors.append(f"路径段使用了 Windows 保留名: {segment!r}")
    return errors


def _sanitize_segment(segment: str) -> str:
    cleaned = "".join(
        "_" if (ch in _INVALID_SEGMENT_CHARS or ord(ch) < 32) else ch
        for ch in segment
    )
    cleaned = cleaned.strip().rstrip(". ")
    if not cleaned or cleaned in (".", ".."):
        return ""
    head = cleaned.split(".", 1)[0].rstrip(" .").lower()
    if head in _RESERVED_WIN_NAMES:
        cleaned = "_" + cleaned
    return cleaned


def sanitize_rel_name(name: str, *, fallback: str = "file") -> str:
    """把任意标题/路径清洗为可安全放进 handoff.files 的相对文件名。

    - 同时接受 / 与 \\ 作为分层分隔；
    - 丢弃空段、. 与 ..（不解析上级，直接丢弃，避免越界）；
    - 替换 Windows 非法字符与控制字符，去掉段首尾空白与结尾的点；
    - Windows 保留名加 _ 前缀；
    - 每段 ≤ 80 字符并保留扩展名，总层级 ≤ MAX_REL_DEPTH、总长 ≤ MAX_REL_NAME_LEN。
    """
    raw_segments = re.split(r"[\\/]", str(name or ""))
    segments: list[str] = []
    for raw in raw_segments:
        segment = _sanitize_segment(raw)
        if not segment:
            continue
        if len(segment) > MAX_REL_SEGMENT_LEN:
            posix = PurePosixPath(segment)
            suffix = posix.suffix[:16]
            stem = posix.stem
            limit = max(1, MAX_REL_SEGMENT_LEN - len(suffix))
            segment = _sanitize_segment((stem[:limit] or "file") + suffix)
        if segment and segment not in (".", ".."):
            segments.append(segment)
    if not segments:
        segments = [fallback]
    if len(segments) > MAX_REL_DEPTH:
        segments = segments[-MAX_REL_DEPTH:]
    result = "/".join(segments)
    if len(result) > MAX_REL_NAME_LEN:
        tail = segments[-1]
        if len(tail) > MAX_REL_NAME_LEN:
            posix = PurePosixPath(tail)
            suffix = posix.suffix[:16]
            stem = posix.stem
            limit = max(1, MAX_REL_NAME_LEN - len(suffix))
            tail = _sanitize_segment((stem[:limit] or "file") + suffix) or fallback
        result = tail
    return result


def validate_files_entry(entry: Any) -> list[str]:
    """校验单条 files 条目：[绝对路径, 相对文件名]。"""
    errors: list[str] = []
    if not isinstance(entry, (list, tuple)) or len(entry) != 2:
        return ["每个 files 条目必须是 [绝对路径, 相对文件名] 两元数组"]
    abs_path, rel_name = entry
    if not isinstance(abs_path, str) or not abs_path.strip():
        errors.append("绝对路径必须是非空字符串")
    elif "\x00" in abs_path:
        errors.append("绝对路径不能包含 NUL")
    else:
        path = Path(abs_path)
        if not path.is_absolute():
            errors.append(f"必须是绝对路径: {abs_path!r}")
        elif not path.name:
            errors.append(f"绝对路径缺少文件名: {abs_path!r}")
    errors.extend(validate_rel_name(rel_name))
    return errors


def validate_draft(draft: Any, path: str = "draft") -> list[str]:
    errors: list[str] = []
    if not _check_keys(draft, _DRAFT_KEYS, path, errors):
        return errors
    title = draft.get("title")
    if not isinstance(title, str) or not title.strip():
        _add(errors, f"{path}.title", "必须是非空字符串")
    kind = draft.get("kind")
    if kind not in DSLB_KINDS:
        _add(
            errors,
            f"{path}.kind",
            "必须是 DSLB 已有 kind 之一: " + ", ".join(DSLB_KINDS),
        )
    tags = draft.get("tags")
    if not isinstance(tags, list):
        _add(errors, f"{path}.tags", "必须是字符串数组")
    else:
        seen: set[str] = set()
        for index, tag in enumerate(tags):
            if not isinstance(tag, str):
                _add(errors, f"{path}.tags[{index}]", "必须是字符串")
            elif not tag.strip():
                _add(errors, f"{path}.tags[{index}]", "不能是空白字符串")
            elif tag in seen:
                _add(errors, f"{path}.tags[{index}]", f"重复标签: {tag!r}")
            else:
                seen.add(tag)
    for field in ("creator", "description"):
        if not isinstance(draft.get(field), str):
            _add(errors, f"{path}.{field}", "必须是字符串")
    meta = draft.get("meta")
    if not isinstance(meta, dict):
        _add(errors, f"{path}.meta", "必须是对象")
    else:
        _validate_json_value(meta, f"{path}.meta", errors, forbid_secret_keys=True)
    files = draft.get("files")
    if not isinstance(files, list):
        _add(errors, f"{path}.files", "必须是数组")
    elif not files:
        _add(errors, f"{path}.files", "不能为空（至少一个文件）")
    else:
        for index, entry in enumerate(files):
            for message in validate_files_entry(entry):
                _add(errors, f"{path}.files[{index}]", message)
    return errors


def validate_item(item: Any, path: str = "item") -> list[str]:
    errors: list[str] = []
    if not _check_keys(item, _ITEM_KEYS, path, errors):
        return errors
    job_id = item.get("job_id")
    if not isinstance(job_id, str) or not JOB_ID_RE.match(job_id):
        _add(
            errors,
            f"{path}.job_id",
            "必须以字母或数字开头，1–80 位，仅含字母数字 . _ -",
        )
    subscription_id = item.get("subscription_id")
    if subscription_id is not None and (
        not isinstance(subscription_id, str) or not subscription_id.strip()
    ):
        _add(errors, f"{path}.subscription_id", "必须是 null 或非空字符串")
    backend = item.get("backend")
    if not isinstance(backend, str) or not backend.strip():
        _add(errors, f"{path}.backend", "必须是非空字符串")
    status = item.get("status")
    if status not in ITEM_STATUSES:
        _add(errors, f"{path}.status", "必须是 " + " / ".join(ITEM_STATUSES) + " 之一")
    draft = item.get("draft")
    if not isinstance(draft, dict):
        _add(errors, f"{path}.draft", "必须是对象")
    else:
        errors.extend(validate_draft(draft, f"{path}.draft"))
    return errors


def validate_manifest(manifest: Any) -> list[str]:
    """校验完整 handoff 清单；返回错误列表（空列表 = 合法）。"""
    errors: list[str] = []
    if not _check_keys(manifest, _MANIFEST_KEYS, "manifest", errors):
        return errors
    if manifest.get("schema") != SCHEMA_ID:
        _add(errors, "manifest.schema", f"必须是 {SCHEMA_ID!r}")
    producer = manifest.get("producer")
    if not isinstance(producer, str) or not producer.strip():
        _add(errors, "manifest.producer", "必须是非空字符串")
    version = manifest.get("producer_version")
    if not isinstance(version, str) or not PRODUCER_VERSION_RE.match(version):
        _add(errors, "manifest.producer_version", "必须是 semver（如 0.1.0）")
    generated = manifest.get("generated_at_ms")
    if not _is_int(generated) or generated < 0:
        _add(errors, "manifest.generated_at_ms", "必须是非负整数（毫秒时间戳）")
    items = manifest.get("items")
    if not isinstance(items, list):
        _add(errors, "manifest.items", "必须是数组")
    elif not items:
        _add(errors, "manifest.items", "不能为空（至少一个 item）")
    else:
        seen_jobs: set[str] = set()
        for index, item in enumerate(items):
            errors.extend(validate_item(item, f"manifest.items[{index}]"))
            if isinstance(item, dict):
                job_id = item.get("job_id")
                if isinstance(job_id, str) and job_id:
                    if job_id in seen_jobs:
                        _add(
                            errors,
                            f"manifest.items[{index}].job_id",
                            f"job_id 重复: {job_id!r}",
                        )
                    seen_jobs.add(job_id)
    return errors


def check_manifest(manifest: Any) -> None:
    """结构校验，不合法时抛 HandoffError。"""
    errors = validate_manifest(manifest)
    if errors:
        raise HandoffError(errors)


# --------------------------------------------------------------------------- 构造与写出


def make_draft(
    *,
    title: str,
    kind: str,
    files: Iterable[Any],
    tags: Iterable[str] = (),
    creator: str = "",
    description: str = "",
    meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构造并校验一个 draft：tags 去空去重保序，files 转成 [[绝对路径, 相对文件名]]。"""
    seen: set[str] = set()
    norm_tags: list[str] = []
    for tag in tags:
        text = str(tag).strip()
        if text and text not in seen:
            seen.add(text)
            norm_tags.append(text)
    file_list: list[list[str]] = []
    for entry in files:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise HandoffError("files 条目必须是 [绝对路径, 相对文件名]")
        file_list.append([str(entry[0]), str(entry[1])])
    draft = {
        "title": title,
        "kind": kind,
        "tags": norm_tags,
        "creator": creator,
        "description": description,
        "meta": dict(meta or {}),
        "files": file_list,
    }
    errors = validate_draft(draft)
    if errors:
        raise HandoffError(errors)
    return draft


def build_manifest(
    items: Iterable[Mapping[str, Any]],
    *,
    producer_version: str,
    generated_at_ms: int | None = None,
    producer: str = PRODUCER,
) -> dict[str, Any]:
    """校验并生成完整的 handoff v1 清单字典。"""
    if generated_at_ms is None:
        generated_at_ms = int(time.time() * 1000)
    manifest: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "producer": producer,
        "producer_version": producer_version,
        "generated_at_ms": generated_at_ms,
        "items": copy.deepcopy(list(items)),
    }
    check_manifest(manifest)
    return manifest


def write_manifest(
    outbox_dir: str | Path,
    manifest: Mapping[str, Any],
    *,
    filename: str | None = None,
) -> Path:
    """校验并原子写出 <outbox_dir>/<filename>.json。

    filename 省略时必须只有一个 item（用它的 job_id 命名）；多 item 清单必须显式给
    filename。写入走同目录临时文件 + flush/fsync + os.replace，失败不破坏旧清单。
    """
    check_manifest(manifest)
    items = manifest["items"]
    if filename is None:
        if len(items) != 1:
            raise HandoffError("多 item 清单必须显式传 filename")
        filename = str(items[0]["job_id"])
    if not isinstance(filename, str) or not _FILENAME_STEM_RE.match(filename):
        raise HandoffError(f"非法清单文件名: {filename!r}")
    outbox = Path(outbox_dir)
    outbox.mkdir(parents=True, exist_ok=True)
    outbox_resolved = outbox.resolve()
    target = outbox / f"{filename}.json"
    if target.resolve().parent != outbox_resolved:
        raise HandoffError(f"清单路径越界: {filename!r}")
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{filename}.", suffix=".tmp", dir=str(outbox)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def load_manifest(path: str | Path) -> dict[str, Any]:
    """读取并校验一份清单；读取/解析/结构错误统一抛 HandoffError。"""
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise HandoffError(f"无法读取清单 {file_path}: {exc}") from exc
    try:
        manifest = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HandoffError(f"清单不是合法 JSON {file_path}: {exc}") from exc
    errors = validate_manifest(manifest)
    if errors:
        raise HandoffError(errors)
    return manifest


def verify_ready_files(manifest: Mapping[str, Any]) -> list[str]:
    """对 status=ready 的条目检查文件存在、为普通文件且可读；返回错误列表。

    held / expired 条目的文件不要求存在（清单可能被列出但暂不交接）。
    """
    errors = validate_manifest(manifest)
    if errors:
        return errors
    for index, item in enumerate(manifest["items"]):
        if item["status"] != "ready":
            continue
        for file_index, (abs_path, _rel_name) in enumerate(item["draft"]["files"]):
            path = Path(abs_path)
            where = f"manifest.items[{index}].draft.files[{file_index}]"
            if not path.exists():
                _add(errors, where, f"文件不存在: {abs_path}")
            elif not path.is_file():
                _add(errors, where, f"不是普通文件: {abs_path}")
            elif not os.access(path, os.R_OK):
                _add(errors, where, f"文件不可读: {abs_path}")
    return errors


__all__ = [
    "SCHEMA_ID",
    "PRODUCER",
    "ITEM_STATUSES",
    "ITEM_STATUS_LABELS",
    "KNOWN_BACKENDS",
    "MAX_REL_NAME_LEN",
    "MAX_REL_DEPTH",
    "JOB_ID_RE",
    "HandoffError",
    "find_secret_keys",
    "validate_rel_name",
    "sanitize_rel_name",
    "validate_files_entry",
    "validate_draft",
    "validate_item",
    "validate_manifest",
    "check_manifest",
    "make_draft",
    "build_manifest",
    "write_manifest",
    "load_manifest",
    "verify_ready_files",
]
