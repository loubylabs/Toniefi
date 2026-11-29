from __future__ import annotations

import sqlite3

import pytest

from app import config, db, jobs, tenant


@pytest.fixture
def isolated_db(monkeypatch, tmp_path):
    db.close_thread_connections()
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(config, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    jobs.ensure_user(tenant.ROOT)
    yield tmp_path
    db.close_thread_connections()


@pytest.fixture
def stop_after(monkeypatch):
    """Let the worker loop run until the given number of idle waits."""
    def arm(idle_waits: int):
        remaining = [idle_waits]

        def wait(_timeout):
            remaining[0] -= 1
            if remaining[0] <= 0:
                jobs._stop.set()
            return jobs._stop.is_set()

        monkeypatch.setattr(jobs._stop, "wait", wait)
    yield arm
    jobs._stop.clear()


def test_worker_logs_how_long_a_job_waited(isolated_db, monkeypatch, capsys, stop_after):
    job_id = db.create_job("push", "Send", {})
    monkeypatch.setattr(jobs, "_handle", lambda job: {})
    stop_after(1)

    jobs._worker()

    out = capsys.readouterr().out
    assert f"Job {job_id} (push) started after " in out
    assert "s queued user=home" in out
    assert db.get_job(job_id)["status"] == "done"


def test_worker_survives_a_failed_claim(isolated_db, monkeypatch, stop_after):
    job_id = db.create_job("push", "Send", {})
    real_claim = db.claim_job
    calls = []

    def flaky_claim(max_running=None):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_claim(max_running)

    monkeypatch.setattr(db, "claim_job", flaky_claim)
    monkeypatch.setattr(jobs, "_handle", lambda job: {})
    stop_after(2)

    jobs._worker()

    assert db.get_job(job_id)["status"] == "done"
