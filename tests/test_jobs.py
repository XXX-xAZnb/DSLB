import pytest

import dslb.core.jobs as jobs_mod
from dslb.core.drafts import ItemDraft
from dslb.core.jobs import run_import_job


def test_import_job_lifecycle(vault, make_file):
    src = make_file("movie.mkv", b"fake-video")
    draft = ItemDraft(title="movie", kind="movie", files=[(src, src.name)])
    payload = {"drafts": [draft.to_dict()]}
    job_id = vault.catalog.enqueue_job("import", payload)
    job = vault.catalog.get_job(job_id)
    assert job["status"] == "queued" and job["payload"]["drafts"][0]["title"] == "movie"

    data = run_import_job(vault.db_path, vault.root, job_id, payload)
    assert data["copied"] == 1 and len(data["item_ids"]) == 1
    done = vault.catalog.get_job(job_id)
    assert done["status"] == "done" and done["attempts"] == 1
    assert done["started_at"] and done["finished_at"] and done["progress"] == 1.0
    assert done["result"]["copied"] == 1
    item = vault.catalog.get_item(data["item_ids"][0])
    assert item["kind"] == "movie" and item["title"] == "movie"


def test_job_marks_failed_on_exception(vault, make_file, monkeypatch):
    src = make_file("x.mkv", b"x")
    draft = ItemDraft(title="x", kind="movie", files=[(src, src.name)])
    payload = {"drafts": [draft.to_dict()]}
    job_id = vault.catalog.enqueue_job("import", payload)

    class Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("boom")

    monkeypatch.setattr(jobs_mod, "ImportService", Boom)
    with pytest.raises(RuntimeError, match="boom"):
        run_import_job(vault.db_path, vault.root, job_id, payload)
    job = vault.catalog.get_job(job_id)
    assert job["status"] == "failed" and "boom" in job["error"] and job["finished_at"]


def test_job_queue_priority_and_lifecycle(vault):
    c = vault.catalog
    j1 = c.enqueue_job("import", {"drafts": []}, priority=200)
    j2 = c.enqueue_job("import", {"drafts": []}, priority=10)
    assert c.get_job(j1)["priority"] == 200 and c.get_job(j2)["priority"] == 10
    assert c.list_jobs()[0]["id"] == j2
    c.mark_job_running(j1)
    running = c.get_job(j1)
    assert running["status"] == "running" and running["attempts"] == 1
    c.finish_job(j1, "done", result={"ok": True})
    done = c.get_job(j1)
    assert done["status"] == "done" and done["result"] == {"ok": True}
