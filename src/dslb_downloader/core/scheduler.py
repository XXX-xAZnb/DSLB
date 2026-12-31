"""订阅调度器：按订阅间隔到期检查、可暂停、可选手动线程；每次 tick 先轮询再派发。"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .db import Database
from .models import CheckReport, Subscription
from .service import DownloaderService

logger = logging.getLogger("dslb_downloader.scheduler")


@dataclass
class SchedulerTick:
    checked: list[CheckReport] = field(default_factory=list)
    polled: int = 0
    dispatched: int = 0
    skipped_paused: bool = False
    errors: list[str] = field(default_factory=list)


class Scheduler:
    def __init__(
        self,
        db: Database,
        service: DownloaderService,
        *,
        now_ms: Callable[[], int] | None = None,
        poll_seconds: float = 1.0,
    ):
        self.db = db
        self.service = service
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self.poll_seconds = max(0.05, float(poll_seconds))
        self._paused = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ 暂停 / 继续

    @property
    def paused(self) -> bool:
        return self._paused

    def pause(self) -> None:
        """暂停订阅检查（队列的轮询/派发仍继续，避免已下载任务被搁置）。"""
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def toggle(self) -> bool:
        self._paused = not self._paused
        return self._paused

    # ------------------------------------------------------------------ 到期计算

    def _interval_ms(self, sub: Subscription) -> int:
        return max(1, int(sub.interval_min)) * 60_000

    def due_subscriptions(self, now_ms: int | None = None) -> list[Subscription]:
        now = self._now() if now_ms is None else int(now_ms)
        due: list[Subscription] = []
        for sub in self.db.list_subscriptions(enabled=True):
            if sub.last_checked_at_ms is None:
                due.append(sub)
            elif now >= int(sub.last_checked_at_ms) + self._interval_ms(sub):
                due.append(sub)
        return due

    def next_due_at_ms(self, now_ms: int | None = None) -> int | None:
        now = self._now() if now_ms is None else int(now_ms)
        candidates: list[int] = []
        for sub in self.db.list_subscriptions(enabled=True):
            if sub.last_checked_at_ms is None:
                candidates.append(now)
            else:
                candidates.append(int(sub.last_checked_at_ms) + self._interval_ms(sub))
        return min(candidates) if candidates else None

    # ------------------------------------------------------------------ tick

    def tick(self, *, now_ms: int | None = None) -> SchedulerTick:
        now = self._now() if now_ms is None else int(now_ms)
        result = SchedulerTick()
        if self._paused:
            result.skipped_paused = True
        else:
            for sub in self.due_subscriptions(now):
                try:
                    result.checked.append(
                        self.service.check_subscription(sub.id, now_ms=now)
                    )
                except Exception as exc:  # 单订阅异常不拖垮调度
                    message = f"检查订阅 {sub.id} 失败: {exc}"
                    logger.exception(message)
                    result.errors.append(message)
        # 先轮询（可能腾出并发名额），再派发新任务。
        result.polled = self.service.poll()
        result.dispatched = self.service.dispatch()
        return result

    # ------------------------------------------------------------------ 可选后台线程

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="dslb-downloader-scheduler", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception:  # pragma: no cover - 后台线程兜底
                logger.exception("scheduler tick failed")
            self._stop_event.wait(self.poll_seconds)

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread = self._thread
        self._thread = None
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def __enter__(self) -> "Scheduler":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


__all__ = ["Scheduler", "SchedulerTick"]
