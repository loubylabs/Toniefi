"""Each user's storage cap gates starting work that adds audio, and nothing else."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, db, jobs, library, main, quota, tenant
from tests.multi_user import multi_user_app

ANN = "ann@example.com"
BOB = "bob@example.com"
CAP = 2048
FULL = "Your library is full (2.0 KB of 2.0 KB). Delete a story to make room."
TRACKS = ("one.mp3", "two.mp3")


@pytest.fixture
def mu(monkeypatch):
    monkeypatch.setattr(config, "USER_QUOTA_BYTES", CAP)
    return multi_user_app(monkeypatch)


def make_library(email: str) -> str:
    """A finished two-chapter story and one failed import and one failed send for the user."""
    user = tenant.user_for(email)
    jobs.ensure_user(user)
    with tenant.use(user):
        slug = library.create("A story")
        path = tenant.library_dir() / slug
        for name in TRACKS:
            (path / name).write_bytes(name.encode())
        manifest_path = path / library.MANIFEST
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["stage"] = "forged"
        manifest["tracks"] = [
            {"name": name, "title": name, "seconds": 60, "size": len(name), "mtime": 1}
            for name in TRACKS
        ]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        for kind in ("prepare_url", "push"):
            job_id = db.create_job(kind, f"Failed {kind}", {})
            db.update_job(job_id, status="failed", error="it broke")
    return slug


def failed_job(email: str, kind: str) -> int:
    with tenant.use(tenant.user_for(email)):
        row = db.connect().execute(
            "SELECT id FROM jobs WHERE kind=? AND status='failed'", (kind,)
        ).fetchone()
    return row["id"]


def fill_to_cap(email: str) -> None:
    """Pad the user's library so its usage is exactly the cap."""
    with tenant.use(tenant.user_for(email)):
        tenant.ensure_dirs()
        room = CAP - quota.used()
        assert room >= 0
        (tenant.library_dir() / "padding.bin").write_bytes(b"x" * room)
        assert quota.used() == CAP


GATED = {
    "prepare": lambda slug, job: ("POST", "/api/prepare",
                                  {"json": {"sources": [{"url": "https://example.com/story"}]}}),
    "librivox": lambda slug, job: ("POST", "/api/librivox/import", {"json": {"book_id": "123"}}),
    "upload": lambda slug, job: ("POST", "/api/uploads/prepare",
                                 {"files": [("files", ("story.mp3", b"tiny", "audio/mpeg"))]}),
    "forge": lambda slug, job: ("POST", "/api/forge", {"json": {"slug": slug}}),
    "trim": lambda slug, job: ("POST", f"/api/collections/{slug}/trim", {"json": {"trim_head": 1}}),
    "remove-ads": lambda slug, job: ("POST", f"/api/collections/{slug}/remove-ads", {}),
    "retry an import": lambda slug, job: ("POST", f"/api/jobs/{job}/retry", {}),
}


def call(mu, email: str, case: str, slug: str):
    method, path, kwargs = GATED[case](slug, failed_job(email, "prepare_url"))
    return mu.client.request(method, path, headers=mu.as_user(email), **kwargs)


@pytest.mark.parametrize("case", GATED)
def test_under_the_cap_a_gated_route_is_not_refused(mu, case):
    slug = make_library(ANN)
    response = call(mu, ANN, case, slug)
    assert response.status_code != 413, response.json()


@pytest.mark.parametrize("case", GATED)
def test_at_the_cap_a_gated_route_is_413(mu, case):
    slug = make_library(ANN)
    fill_to_cap(ANN)
    response = call(mu, ANN, case, slug)
    assert (response.status_code, response.json()) == (413, {"detail": FULL})


def push_body(email: str, slug: str) -> dict:
    with tenant.use(tenant.user_for(email)):
        fingerprint = library.get(slug)["manifest_fingerprint"]
    return {
        "operation_key": "send-at-the-cap",
        "assignments": [{
            "household_id": "house-1",
            "tonie_id": "tonie-1",
            "replace": False,
            "remote_chapters": [],
            "sources": [{"slug": slug, "manifest_fingerprint": fingerprint, "files": list(TRACKS)}],
        }],
    }


UNGATED = {
    "list": lambda slug: ("GET", "/api/collections", {}),
    "audio": lambda slug: ("GET", f"/api/collections/{slug}/tracks/one.mp3/audio", {}),
    "download": lambda slug: ("GET", f"/api/collections/{slug}/download", {}),
    "rename": lambda slug: ("PATCH", f"/api/collections/{slug}", {"json": {"title": "Renamed"}}),
    "star": lambda slug: ("POST", f"/api/collections/{slug}/stars",
                          {"json": {"names": ["one.mp3"], "starred": True}}),
    "delete": lambda slug: ("DELETE", f"/api/collections/{slug}", {}),
    "send": lambda slug: ("POST", "/api/push/batch", {"json": push_body(ANN, slug)}),
}


@pytest.mark.parametrize("case", UNGATED)
def test_at_the_cap_sending_playing_and_tidying_still_work(mu, case):
    slug = make_library(ANN)
    fill_to_cap(ANN)
    method, path, kwargs = UNGATED[case](slug)
    response = mu.client.request(method, path, headers=mu.as_user(ANN), **kwargs)
    assert response.status_code == 200


def test_at_the_cap_a_failed_send_can_still_be_retried_but_an_import_cannot(mu):
    make_library(ANN)
    fill_to_cap(ANN)
    headers = mu.as_user(ANN)
    send = mu.client.post(f"/api/jobs/{failed_job(ANN, 'push')}/retry", headers=headers)
    assert send.status_code != 413
    imported = mu.client.post(f"/api/jobs/{failed_job(ANN, 'prepare_url')}/retry", headers=headers)
    assert (imported.status_code, imported.json()) == (413, {"detail": FULL})


def test_anns_full_library_does_not_limit_bob(mu):
    make_library(ANN)
    fill_to_cap(ANN)
    slug = make_library(BOB)
    assert call(mu, ANN, "librivox", slug).status_code == 413
    assert call(mu, BOB, "librivox", slug).status_code == 200


def test_a_cap_of_zero_is_no_cap(mu, monkeypatch):
    slug = make_library(ANN)
    fill_to_cap(ANN)
    monkeypatch.setattr(config, "USER_QUOTA_BYTES", 0)
    assert quota.limit() is None
    storage = mu.client.get("/api/status", headers=mu.as_user(ANN)).json()["storage"]
    assert storage == {"used_bytes": CAP, "quota_bytes": None}
    assert call(mu, ANN, "librivox", slug).status_code == 200
    assert call(mu, ANN, "upload", slug).status_code == 200


def test_home_mode_has_no_cap_and_no_storage(monkeypatch):
    monkeypatch.setattr(config, "USER_QUOTA_BYTES", 1)
    tenant.ensure_dirs()
    db.init()
    (tenant.library_dir() / "padding.bin").write_bytes(b"x" * 10)
    assert quota.limit() is None
    home = TestClient(main.app)
    assert home.post("/api/librivox/import", json={"book_id": "123"}).status_code == 200
    status = home.get("/api/status").json()
    assert (status["user"], status["logout_url"], status["storage"]) == (None, None, None)
    assert status["library_dir"] == str(config.LIBRARY_DIR)
    assert status["upload_stage_dir"] == str(config.DATA_DIR / "upload-staging")


def test_status_in_multi_user_mode_shows_the_user_and_hides_server_paths(mu, monkeypatch):
    monkeypatch.setattr(config, "LOGOUT_URL", "https://idp.test/logout")
    make_library(ANN)
    with tenant.use(tenant.user_for(ANN)):
        used = quota.used()
    status = mu.client.get("/api/status", headers=mu.as_user(ANN)).json()
    assert status["user"] == {"email": ANN}
    assert status["logout_url"] == "https://idp.test/logout"
    assert status["storage"] == {"used_bytes": used, "quota_bytes": CAP}
    assert used > 0
    assert status["library_dir"] is None
    assert status["upload_stage_dir"] is None


@pytest.fixture
def walks(monkeypatch):
    """Count every fresh usage measurement."""
    counted: list[str] = []
    measure = quota.used

    def counting_used() -> int:
        counted.append(tenant.current().email)
        return measure()

    monkeypatch.setattr(quota, "used", counting_used)
    return counted


def test_two_status_calls_inside_the_window_walk_once(mu, walks):
    make_library(ANN)
    headers = mu.as_user(ANN)
    first = mu.client.get("/api/status", headers=headers).json()["storage"]
    with tenant.use(tenant.user_for(ANN)):
        (tenant.library_dir() / "later.bin").write_bytes(b"x" * 100)
    second = mu.client.get("/api/status", headers=headers).json()["storage"]
    assert walks == [ANN]
    assert second == first


def test_status_measures_again_once_the_window_passes(mu, walks, monkeypatch):
    make_library(ANN)
    headers = mu.as_user(ANN)
    first = mu.client.get("/api/status", headers=headers).json()["storage"]["used_bytes"]
    with tenant.use(tenant.user_for(ANN)):
        (tenant.library_dir() / "later.bin").write_bytes(b"x" * 100)
    monkeypatch.setattr(quota, "STATUS_CACHE_SECONDS", 0.0)
    second = mu.client.get("/api/status", headers=headers).json()["storage"]["used_bytes"]
    assert (len(walks), second) == (2, first + 100)


def test_a_gate_measures_fresh_while_status_is_cached(mu):
    slug = make_library(ANN)
    headers = mu.as_user(ANN)
    shown = mu.client.get("/api/status", headers=headers).json()["storage"]["used_bytes"]
    assert shown < CAP
    fill_to_cap(ANN)
    assert mu.client.get("/api/status", headers=headers).json()["storage"]["used_bytes"] == shown
    assert call(mu, ANN, "librivox", slug).status_code == 413
    response, reads = raw_upload(mu, {"Content-Length": "1"})
    assert (response.status_code, reads) == (413, [])


def test_one_users_cached_figure_is_never_shown_to_another(mu):
    make_library(ANN)
    fill_to_cap(ANN)
    ann = mu.client.get("/api/status", headers=mu.as_user(ANN)).json()["storage"]["used_bytes"]
    bob = mu.client.get("/api/status", headers=mu.as_user(BOB)).json()["storage"]["used_bytes"]
    assert (ann, bob) == (CAP, 0)


def test_with_no_logout_url_status_shows_null(mu):
    assert mu.client.get("/api/status", headers=mu.as_user(ANN)).json()["logout_url"] is None


# ------------------------------------------------- the upload gate, before the body

def raw_upload(mu, headers: dict) -> tuple[httpx.Response, list[str]]:
    """Post an upload whose body records being read and then fails if it is."""
    reads: list[str] = []

    async def body():
        reads.append("read")
        raise AssertionError("the upload body was read")
        yield b""  # pragma: no cover - makes this an async generator

    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://tonie.test") as client:
            return await client.post(
                "/api/uploads/prepare",
                content=body(),
                headers={**mu.as_user(ANN), "Content-Type": "multipart/form-data; boundary=x",
                         **headers},
            )

    return asyncio.run(send()), reads


def test_an_upload_with_no_size_is_411_unread(mu):
    make_library(ANN)
    response, reads = raw_upload(mu, {})
    assert (response.status_code, response.json()) == (411, {"detail": "Upload size is required."})
    assert response.headers.get_list("cache-control") == ["no-store"]
    assert reads == []


def test_an_upload_past_the_cap_is_413_unread(mu):
    make_library(ANN)
    with tenant.use(tenant.user_for(ANN)):
        used = quota.used()
    response, reads = raw_upload(mu, {"Content-Length": str(CAP - used + 1)})
    assert response.status_code == 413
    assert response.json() == {"detail": quota.full_detail(used, CAP)}
    assert response.headers.get_list("cache-control") == ["no-store"]
    assert reads == []


def test_an_upload_that_fits_reaches_the_route_and_is_read(mu):
    """The control for the two above: the same request just under the cap is read."""
    make_library(ANN)
    with tenant.use(tenant.user_for(ANN)):
        used = quota.used()
    response, reads = raw_upload(mu, {"Content-Length": str(CAP - used)})
    assert response.status_code != 413
    assert reads == ["read"]


# ------------------------------------------------------------- configuration

def test_the_cap_defaults_to_20_gib():
    """A freshly loaded config, with the variable unset, caps each user at 20 GiB."""
    env = {name: value for name, value in os.environ.items() if name != "TONIEFI_USER_QUOTA_BYTES"}
    loaded = subprocess.run(
        [sys.executable, "-c", "from app import config; print(repr(config.USER_QUOTA_BYTES))"],
        cwd=Path(__file__).resolve().parents[1], env=env,
        capture_output=True, text=True, check=True,
    )
    assert loaded.stdout.strip() == "21474836480"


def test_a_cap_that_is_not_a_number_is_kept_for_validate_to_name():
    assert config._whole_number("abc") == "abc"
    assert config._whole_number("5") == 5


@pytest.mark.parametrize("value", ["abc", "1.5", -1])
def test_validate_refuses_a_cap_that_is_not_a_whole_number(mu, monkeypatch, value):
    monkeypatch.setattr(config, "USER_QUOTA_BYTES", value)
    with pytest.raises(config.ConfigError, match="TONIEFI_USER_QUOTA_BYTES"):
        config.validate()


def test_validate_accepts_a_cap_of_zero(mu, monkeypatch):
    monkeypatch.setattr(config, "USER_QUOTA_BYTES", 0)
    config.validate()


def test_home_mode_ignores_the_cap_setting(monkeypatch):
    monkeypatch.setattr(config, "USER_QUOTA_BYTES", "abc")
    config.validate()


# ------------------------------------------------------------------- sizes

@pytest.mark.parametrize("size, shown", [
    (0, "0 B"),
    (5, "5 B"),
    (1023, "1023 B"),
    (2048, "2.0 KB"),
    (int(3.2 * 1024**3), "3.2 GB"),
    (21474836480, "20 GB"),
    (10 * 1024**2, "10 MB"),
    (1023 * 1024 + 1000, "1.0 MB"),
    (5 * 1024**4, "5.0 TB"),
])
def test_sizes_render_whole_bytes_then_one_decimal_below_ten(size, shown):
    assert quota.human_size(size) == shown


def test_full_detail_is_the_exact_message():
    assert quota.full_detail(2048, 21474836480) == (
        "Your library is full (2.0 KB of 20 GB). Delete a story to make room."
    )


def test_usage_counts_library_and_staging_without_following_symlinks(mu, tmp_path):
    user = tenant.user_for(ANN)
    with tenant.use(user):
        assert quota.used() == 0, "missing folders count as nothing"
        tenant.ensure_dirs()
        (tenant.library_dir() / "story").mkdir()
        (tenant.library_dir() / "story" / "a.mp3").write_bytes(b"x" * 100)
        (tenant.upload_stage_dir() / "b.mp3").write_bytes(b"x" * 50)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "big.bin").write_bytes(b"x" * 10_000)
        (tenant.library_dir() / "linked-dir").symlink_to(outside, target_is_directory=True)
        (tenant.library_dir() / "linked-file").symlink_to(outside / "big.bin")
        assert quota.used() == 150


@pytest.fixture
def handled(monkeypatch):
    """Replace every job handler with one that records the label it ran."""
    calls: list[str] = []

    def handle(job):
        calls.append(job["label"])
        return {}

    monkeypatch.setattr(jobs, "_handle", handle)
    return calls


def queue(email: str | None, kind: str, payload: dict | None = None) -> int:
    user = tenant.user_for(email) if email else tenant.ROOT
    jobs.ensure_user(user)
    with tenant.use(user):
        return db.create_job(kind, f"{email or 'home'} {kind}", payload or {})


def run_next() -> None:
    user, job = jobs._claim_next()
    jobs._run(user, job)


def job_row(email: str | None, job_id: int) -> dict:
    with tenant.use(tenant.user_for(email) if email else tenant.ROOT):
        return db.get_job(job_id)


def test_a_queued_import_for_a_user_at_the_cap_fails_without_running(mu, handled):
    job_id = queue(ANN, "prepare_url")
    fill_to_cap(ANN)
    run_next()
    job = job_row(ANN, job_id)
    assert (job["status"], job["error"]) == ("failed", FULL)
    assert handled == []


def test_a_queued_send_for_a_user_at_the_cap_still_runs(mu, handled):
    job_id = queue(ANN, "push")
    fill_to_cap(ANN)
    run_next()
    assert job_row(ANN, job_id)["status"] == "done"
    assert handled == [f"{ANN} push"]


def test_a_queued_upload_refused_at_the_cap_keeps_its_stage_for_the_retention_window(
    mu, handled, monkeypatch
):
    user = tenant.user_for(ANN)
    jobs.ensure_user(user)
    monkeypatch.setattr(jobs, "_now", lambda: 1_000_000)
    with tenant.use(user):
        _, stage = jobs.create_upload_stage()
        job_id = jobs.enqueue_upload_stage(stage, "Upload", {"files": []})
    fill_to_cap(ANN)
    monkeypatch.setattr(jobs, "_now", lambda: 2_000_000)
    run_next()
    job = job_row(ANN, job_id)
    assert (job["status"], job["error"]) == ("failed", FULL)
    assert handled == []
    marker = json.loads((stage / jobs.UPLOAD_STAGE_MARKER).read_text(encoding="utf-8"))
    assert marker == {"retained_at": 2_000_000}


def test_a_cap_of_zero_never_refuses_a_queued_job(mu, handled, monkeypatch):
    job_id = queue(ANN, "prepare_url")
    fill_to_cap(ANN)
    monkeypatch.setattr(config, "USER_QUOTA_BYTES", 0)
    run_next()
    assert job_row(ANN, job_id)["status"] == "done"


def test_home_mode_never_refuses_a_queued_job(monkeypatch, handled):
    monkeypatch.setattr(config, "USER_QUOTA_BYTES", 1)
    job_id = queue(None, "prepare_url")
    (tenant.library_dir() / "padding.bin").write_bytes(b"x" * 10)
    run_next()
    assert job_row(None, job_id)["status"] == "done"


def test_anns_full_library_does_not_stop_bobs_queued_job(mu, handled):
    anns = queue(ANN, "prepare_url")
    bobs = queue(BOB, "prepare_url")
    fill_to_cap(ANN)
    run_next()
    run_next()
    assert job_row(ANN, anns)["status"] == "failed"
    assert job_row(BOB, bobs)["status"] == "done"
    assert handled == [f"{BOB} prepare_url"]
