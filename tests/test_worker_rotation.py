"""One worker pool serves every user in turn, and no user can hold every thread."""
from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
import time

import pytest

from app import config, db, jobs, library, tenant
from tests.conftest import reset_registry


@pytest.fixture
def multi(monkeypatch):
    monkeypatch.setattr(config, "AUTH_JWKS_URL", "https://idp.test/jwks")
    users = tenant.user_for("ann@example.com"), tenant.user_for("bob@example.com")
    for user in users:
        jobs.ensure_user(user)
    return users


def test_home_claims_as_before():
    jobs.ensure_user(tenant.ROOT)
    db.create_job("prepare_url", "one", {})
    user, job = jobs._claim_next()
    assert user is tenant.ROOT and job["label"] == "one"


def test_users_alternate(multi, monkeypatch):
    ann, bob = multi
    with tenant.use(ann):
        for n in range(3):
            db.create_job("prepare_url", f"a{n}", {})
    with tenant.use(bob):
        db.create_job("prepare_url", "b0", {})
    monkeypatch.setattr(config, "WORKER_THREADS", 4)  # limit 3, so the limit is not what alternates them
    labels = [jobs._claim_next()[1]["label"] for _ in range(4)]
    assert labels == ["a0", "b0", "a1", "a2"]


def test_running_limit_holds_a_thread_back(multi, monkeypatch):
    monkeypatch.setattr(config, "WORKER_THREADS", 2)  # limit 1
    ann, bob = multi
    with tenant.use(ann):
        db.create_job("prepare_url", "a0", {})
        db.create_job("prepare_url", "a1", {})
    assert jobs._claim_next()[1]["label"] == "a0"
    assert jobs._claim_next() is None  # a1 must wait: ann is at her limit
    with tenant.use(bob):
        db.create_job("prepare_url", "b0", {})
    assert jobs._claim_next()[1]["label"] == "b0"


def test_home_has_no_running_limit(monkeypatch):
    monkeypatch.setattr(config, "WORKER_THREADS", 2)
    jobs.ensure_user(tenant.ROOT)
    db.create_job("prepare_url", "one", {})
    db.create_job("prepare_url", "two", {})
    assert jobs._claim_next() and jobs._claim_next()


def test_running_limit_values(monkeypatch):
    monkeypatch.setattr(config, "WORKER_THREADS", 1)
    assert jobs.running_limit() is None
    monkeypatch.setattr(config, "AUTH_JWKS_URL", "https://idp.test/jwks")
    assert jobs.running_limit() == 1
    monkeypatch.setattr(config, "WORKER_THREADS", 4)
    assert jobs.running_limit() == 3


def test_a_deleted_user_is_skipped_and_not_recreated(multi):
    ann, bob = multi
    with tenant.use(ann):
        db.close_thread_connections()
    shutil.rmtree(config.DATA_DIR / "users" / ann.id)
    with tenant.use(bob):
        db.create_job("prepare_url", "b0", {})
    assert jobs._claim_next()[1]["label"] == "b0"
    assert not (config.DATA_DIR / "users" / ann.id).exists()


def test_ensuring_a_deleted_user_again_does_not_recreate_them(multi):
    ann, _ = multi
    with tenant.use(ann):
        db.close_thread_connections()
    shutil.rmtree(config.DATA_DIR / "users" / ann.id)
    jobs.ensure_user(ann)
    assert not (config.DATA_DIR / "users" / ann.id).exists()


def test_a_failed_claim_for_one_user_still_reaches_the_next(multi, monkeypatch):
    ann, bob = multi
    with tenant.use(bob):
        db.create_job("prepare_url", "b0", {})
    real_claim = db.claim_job

    def claim(max_running=None):
        if tenant.current() == ann:
            raise sqlite3.OperationalError("database is locked")
        return real_claim(max_running)

    monkeypatch.setattr(db, "claim_job", claim)
    user, job = jobs._claim_next()
    assert user == bob and job["label"] == "b0"


def test_start_recovers_every_user_on_disk(multi, monkeypatch):
    for user in multi:
        with tenant.use(user):
            job = db.create_job("prepare_url", "x", {})
            db.update_job(job, status="running")
    reset_registry()  # as a fresh process would be
    monkeypatch.setattr(config, "WORKER_THREADS", 0)
    jobs.start()
    for user in multi:
        with tenant.use(user):
            assert db.get_job(1)["status"] == "failed"
    assert set(tenant.known_users()) == set(multi)


def corrupt_database(user: tenant.User) -> None:
    with tenant.use(user):
        db.close_thread_connections()
        tenant.db_path().write_bytes(b"this is not a database" * 100)


def test_one_users_failed_recovery_does_not_stop_the_others(multi, monkeypatch, caplog):
    ann, bob = multi
    with tenant.use(bob):
        job = db.create_job("prepare_url", "x", {})
        db.update_job(job, status="running")
    corrupt_database(ann)
    reset_registry()
    monkeypatch.setattr(config, "WORKER_THREADS", 0)
    with caplog.at_level(logging.WARNING, logger="app.jobs"):
        jobs.start()
    with tenant.use(bob):
        assert db.get_job(job)["status"] == "failed"
    assert tenant.known_users() == [bob]
    warning = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert ann.id in warning.getMessage()
    assert "file is not a database" in warning.getMessage()


@pytest.fixture
def anns_recovery_fails(multi, monkeypatch):
    """Ann's recovery raises after her database opens, for as long as the flag is set."""
    ann, _ = multi
    failing = {"on": True}
    real_recover = library.recover_collection_publications

    def recover():
        if failing["on"] and tenant.current() == ann:
            raise OSError("library unreadable")
        real_recover()

    monkeypatch.setattr(library, "recover_collection_publications", recover)
    monkeypatch.setattr(config, "WORKER_THREADS", 0)
    reset_registry()
    return failing


def test_a_user_whose_recovery_fails_after_the_database_opens_is_left_out(multi, anns_recovery_fails):
    _, bob = multi
    jobs.start()
    assert tenant.known_users() == [bob]


def test_recovery_that_failed_at_startup_runs_again_on_first_sign_in(multi, anns_recovery_fails):
    ann, bob = multi
    with tenant.use(ann):
        ghost = db.create_job("prepare_url", "ghost", {})
        db.update_job(ghost, status="running")
    jobs.start()
    assert tenant.known_users() == [bob]
    anns_recovery_fails["on"] = False
    jobs.ensure_user(ann)  # her first sign-in
    assert set(tenant.known_users()) == {ann, bob}
    with tenant.use(ann):
        assert db.get_job(ghost)["status"] == "failed"
        db.create_job("prepare_url", "fresh", {})
    user, job = jobs._claim_next()
    assert (user, job["label"]) == (ann, "fresh")


def test_recovery_that_keeps_failing_never_registers_the_user(multi, anns_recovery_fails):
    ann, bob = multi
    jobs.start()
    for _ in range(2):
        with pytest.raises(OSError, match="library unreadable"):
            jobs.ensure_user(ann)
    assert tenant.known_users() == [bob]
    with tenant.use(bob):
        db.create_job("prepare_url", "b0", {})
    user, job = jobs._claim_next()
    assert (user, job["label"]) == (bob, "b0")


def test_a_brand_new_users_first_ensure_runs_recovery(multi, monkeypatch):
    recovered: list[tenant.User] = []
    real_recover = jobs._recover

    def recover():
        recovered.append(tenant.current())
        real_recover()

    monkeypatch.setattr(jobs, "_recover", recover)
    carol = tenant.user_for("carol@example.com")
    jobs.ensure_user(carol)
    jobs.ensure_user(carol)
    assert recovered == [carol]
    assert carol in tenant.known_users()
    with tenant.use(carol):
        assert db.get_job(1) is None


def test_a_failed_recovery_at_home_still_stops_startup(monkeypatch):
    jobs.ensure_user(tenant.ROOT)
    corrupt_database(tenant.ROOT)
    reset_registry()
    monkeypatch.setattr(config, "WORKER_THREADS", 0)
    with pytest.raises(sqlite3.DatabaseError):
        jobs.start()


def test_user_json_names_the_owner(multi):
    ann, _ = multi
    stored = json.loads((config.DATA_DIR / "users" / ann.id / "user.json").read_text())
    assert stored["email"] == "ann@example.com"
    assert isinstance(stored["created_at"], float)


def test_discover_users_skips_a_folder_without_user_json(multi):
    (config.DATA_DIR / "users" / "u_stray").mkdir()
    assert sorted(tenant.discover_users(), key=lambda u: u.email) == list(multi)


def test_home_discovers_only_the_built_in_user():
    assert tenant.discover_users() == [tenant.ROOT]


def test_a_job_runs_with_its_owners_library(multi, monkeypatch):
    ann, bob = multi
    with tenant.use(ann):
        db.create_job("prepare_url", "a", {})
    with tenant.use(bob):
        db.create_job("prepare_url", "b", {})
    seen: dict[str, object] = {}
    both = threading.Event()

    def handle(job):
        seen[job["label"]] = tenant.library_dir()
        if len(seen) == 2:
            both.set()
        return {}

    monkeypatch.setattr(jobs, "_handle", handle)
    worker = threading.Thread(target=jobs._worker, daemon=True)
    worker.start()
    try:
        assert both.wait(10)
        deadline = time.time() + 10
        while time.time() < deadline:
            statuses = []
            for user in multi:
                with tenant.use(user):
                    statuses.append(db.get_job(1)["status"])
            if statuses == ["done", "done"]:
                break
            time.sleep(0.05)
        assert statuses == ["done", "done"]
    finally:
        jobs._stop.set()
        worker.join(5)
        jobs._stop.clear()
    assert seen == {"a": config.LIBRARY_DIR / ann.id, "b": config.LIBRARY_DIR / bob.id}
