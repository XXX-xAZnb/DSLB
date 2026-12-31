"""优化第五批（Must 5）：Downloader 队列派发串行化，避免并发重复派发。"""
from __future__ import annotations

import threading
import time


def test_concurrent_dispatch_ready_only_dispatches_once(tmp_path):
    from dslb_downloader.core.db import Database
    from dslb_downloader.core.models import BackendHealth, RemoteTask, TaskStatus
    from dslb_downloader.core.queue import TaskQueue

    db = Database(tmp_path / "downloader.db")
    try:
        first = db.create_task(source_url="https://example.com/a", backend="fake")
        second = db.create_task(source_url="https://example.com/b", backend="fake")
        db.transition_task(first.id, TaskStatus.QUEUED)
        db.transition_task(second.id, TaskStatus.QUEUED)

        added: list[str] = []
        first_entered = threading.Event()

        class FakeBackend:
            name = "fake"

            def health(self):
                return BackendHealth(backend="fake", available=True, message="")

            def add(self, task, source_payload=None):
                added.append(task.id)
                if len(added) == 1:
                    first_entered.set()
                    time.sleep(0.15)  # 给第二个派发者足够时间在旧实现里重复进入
                return RemoteTask(remote_id=f"remote-{task.id}")

        queue = TaskQueue(
            db, {"fake": FakeBackend()}, staging_root=tmp_path / "staging", max_concurrent=1
        )
        results: list[int] = []
        t1 = threading.Thread(target=lambda: results.append(queue.dispatch_ready()))
        t1.start()
        assert first_entered.wait(2.0), "第一个派发没有进入 backend.add"
        t2 = threading.Thread(target=lambda: results.append(queue.dispatch_ready()))
        t2.start()
        t1.join(3.0)
        t2.join(3.0)
        assert not t1.is_alive() and not t2.is_alive()
        assert len(added) == 1, f"同一任务被重复派发: {added}"
        assert sorted(results) == [0, 1]
        assert db.count_tasks(status=TaskStatus.DOWNLOADING) == 1
        assert db.count_tasks(status=TaskStatus.QUEUED) == 1
    finally:
        db.close()
