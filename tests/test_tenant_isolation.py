"""Two users in one process never see each other's database, library, or lock."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from app import config, db, library, tenant


@pytest.fixture
def two_users(monkeypatch):
    monkeypatch.setattr(config, "AUTH_JWKS_URL", "https://idp.test/jwks")
    users = tenant.user_for("ann@example.com"), tenant.user_for("bob@example.com")
    for user in users:
        with tenant.use(user):
            tenant.ensure_dirs()
            db.init()
    return users


def test_each_user_has_their_own_job_ids(two_users):
    ann, bob = two_users
    with tenant.use(ann):
        a = db.create_job("prepare_url", "A", {})
    with tenant.use(bob):
        b = db.create_job("prepare_url", "B", {})
    assert a == b == 1
    with tenant.use(bob):
        assert db.get_job(1)["label"] == "B"


def test_settings_stars_and_credentials_do_not_cross(two_users):
    ann, bob = two_users
    with tenant.use(ann):
        db.replace_credentials("ann-tonies", "pw")
        db.set_stars("slug", ["a.mp3"], True)
    with tenant.use(bob):
        assert db.get_credentials() == ("", "")
        assert db.starred_chapters() == {}


def test_collections_do_not_cross(two_users):
    ann, bob = two_users
    with tenant.use(ann):
        slug = library.create("Ann's story")
    with tenant.use(bob):
        assert library.list_all() == []
        assert library.get(slug) is None
    assert (config.LIBRARY_DIR / ann.id / slug).is_dir()


def test_one_users_library_lock_does_not_block_another(two_users):
    ann, bob = two_users
    with tenant.use(ann):
        with library.collection_lease():
            done = threading.Event()

            def read_bob():
                with tenant.use(bob):
                    library.list_all()
                done.set()

            threading.Thread(target=read_bob, daemon=True).start()
            assert done.wait(2)


def test_a_library_root_is_resolved_once_per_process(two_users, monkeypatch):
    ann, bob = two_users
    resolved: list[Path] = []
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        resolved.append(self)
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    for _ in range(3):
        for user in two_users:
            with tenant.use(user):
                library._library_lock()
    assert resolved == [config.LIBRARY_DIR / ann.id, config.LIBRARY_DIR / bob.id]
    with tenant.use(ann):
        assert library._library_lock() is library._library_locks[(config.LIBRARY_DIR / ann.id).resolve()]


def test_the_same_users_library_lock_is_shared_across_threads(two_users):
    ann, _ = two_users
    attempts: list[bool] = []

    def try_ann_lock():
        with tenant.use(ann):
            lock = library._library_lock()
            acquired = lock.acquire(blocking=False)
            if acquired:
                lock.release()
            attempts.append(acquired)

    def attempt():
        thread = threading.Thread(target=try_ann_lock, daemon=True)
        thread.start()
        thread.join(2)

    with tenant.use(ann):
        with library.collection_lease():
            attempt()
    attempt()
    assert attempts == [False, True]
