"""Two users against one app, through the real routes: Bob never sees or touches Ann's data."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import config, db, jobs, library, main, tenant
from tests.multi_user import multi_user_app

ANN = "ann@example.com"
BOB = "bob@example.com"
TRACKS = ("one.mp3", "two.mp3")


@pytest.fixture
def mu(monkeypatch):
    return multi_user_app(monkeypatch)


@pytest.fixture
def ann_slug(mu):
    """Ann's finished collection with a cover and two chapters, and her job 1."""
    ann = tenant.user_for(ANN)
    jobs.ensure_user(ann)
    with tenant.use(ann):
        slug = write_story("Ann's story")
        assert db.create_job("prepare_url", "Ann's job", {}) == 1
    return slug


def write_story(title: str) -> str:
    """A finished collection with a cover and two chapters for the current user."""
    slug = library.create(title)
    path = tenant.library_dir() / slug
    for name in TRACKS:
        (path / name).write_bytes(name.encode())
    (path / "cover.jpg").write_bytes(b"jpeg")
    manifest_path = path / library.MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["stage"] = "forged"
    manifest["tracks"] = [
        {"name": name, "title": name, "seconds": 60, "size": len(name), "mtime": 1}
        for name in TRACKS
    ]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return slug


def ann_files(slug: str) -> dict[str, bytes]:
    path = config.LIBRARY_DIR / tenant.user_for(ANN).id / slug
    return {child.name: child.read_bytes() for child in sorted(path.iterdir())}


def test_ann_sees_her_own_collection(mu, ann_slug):
    response = mu.client.get(f"/api/collections/{ann_slug}", headers=mu.as_user(ANN))
    assert response.status_code == 200
    assert response.json()["title"] == "Ann's story"


def test_bob_lists_no_collections(mu, ann_slug):
    response = mu.client.get("/api/collections", headers=mu.as_user(BOB))
    assert (response.status_code, response.json()) == (200, [])


@pytest.mark.parametrize("suffix", ["", "/cover", "/tracks/one.mp3/audio", "/download"])
def test_bob_cannot_read_anns_collection(mu, ann_slug, suffix):
    response = mu.client.get(f"/api/collections/{ann_slug}{suffix}", headers=mu.as_user(BOB))
    assert response.status_code == 404
    assert "Ann's story" not in response.text


@pytest.mark.parametrize("method, suffix, body", [
    ("PATCH", "", {"title": "Bob was here"}),
    ("DELETE", "", None),
    ("POST", "/trim", {"trim_head": 5}),
    ("POST", "/reorder", {"names": ["two.mp3", "one.mp3"]}),
    ("POST", "/stars", {"names": ["one.mp3"], "starred": True}),
    ("PATCH", "/tracks/one.mp3", {"title": "Bob was here"}),
    ("DELETE", "/tracks/one.mp3", None),
])
def test_bob_cannot_change_anns_collection(mu, ann_slug, method, suffix, body):
    before = ann_files(ann_slug)
    response = mu.client.request(method, f"/api/collections/{ann_slug}{suffix}",
                                 json=body, headers=mu.as_user(BOB))
    assert response.status_code == 404
    assert ann_files(ann_slug) == before
    with tenant.use(tenant.user_for(ANN)):
        assert db.starred_chapters() == {}
        assert [job["id"] for job in db.jobs_for_history(40)] == [1]


def test_bob_never_sees_anns_jobs(mu, ann_slug):
    headers = mu.as_user(BOB)
    assert mu.client.get("/api/jobs", headers=headers).json() == []
    assert mu.client.get("/api/jobs/history", headers=headers).json() == []
    assert mu.client.get("/api/jobs/1", headers=headers).status_code == 404
    with tenant.use(tenant.user_for(BOB)):
        assert db.create_job("prepare_url", "Bob's job", {}) == 1
    response = mu.client.get("/api/jobs/1", headers=headers)
    assert (response.status_code, response.json()["label"]) == (200, "Bob's job")
    ann = mu.client.get("/api/jobs/1", headers=mu.as_user(ANN))
    assert ann.json()["label"] == "Ann's job"


def test_bobs_status_shows_his_own_credentials(mu):
    saved = mu.client.post("/api/settings/credentials", json={"username": "ann-tonies", "password": "pw"},
                           headers=mu.as_user(ANN))
    assert saved.status_code == 200
    assert mu.client.get("/api/status", headers=mu.as_user(ANN)).json()["credentials"]["configured"] is True
    bob = mu.client.get("/api/status", headers=mu.as_user(BOB)).json()["credentials"]
    assert bob["configured"] is False
    assert bob["username"] == ""


def test_anns_forge_defaults_and_dismissals_are_absent_for_bob(mu):
    ann, bob = mu.as_user(ANN), mu.as_user(BOB)
    defaults = mu.client.get("/api/settings/forge-defaults", headers=bob).json()
    changed = {**defaults, "normalize": not defaults["normalize"], "trim_head": 7}
    assert mu.client.put("/api/settings/forge-defaults", json=changed, headers=ann).status_code == 200
    assert mu.client.post("/api/desk/dismissals", json={"keys": ["job-1"]}, headers=ann).status_code == 200
    assert mu.client.get("/api/settings/forge-defaults", headers=ann).json() == changed
    assert mu.client.get("/api/settings/forge-defaults", headers=bob).json() == defaults
    assert list(mu.client.get("/api/desk/dismissals", headers=ann).json()) == ["job-1"]
    assert mu.client.get("/api/desk/dismissals", headers=bob).json() == {}


def test_a_sync_route_runs_as_the_user_the_middleware_set(mu):
    response = mu.client.get("/api/status", headers=mu.as_user(BOB))
    assert response.status_code == 200
    assert response.json()["user"] == {"email": BOB}
    assert mu.client.get("/api/status").status_code == 401


def test_the_static_mount_is_behind_the_middleware(mu):
    response = mu.client.get("/static/app.js", headers=mu.as_user(BOB))
    assert response.status_code == 200
    refused = mu.client.get("/static/app.js")
    assert (refused.status_code, refused.json()) == (401, {"detail": "Sign in required."})


# Every user fetches the same URLs, so a shared cache in front must never keep one user's copy.
CACHE_CASES = {
    "json": lambda slug: "/api/status",
    "static": lambda slug: "/static/app.js",
    "audio": lambda slug: f"/api/collections/{slug}/tracks/one.mp3/audio",
}


@pytest.mark.parametrize(("case", "expected"), [
    ("json", "private"),
    ("static", "private, no-cache"),
    ("audio", "private"),
])
def test_every_multi_user_response_is_private(mu, ann_slug, case, expected):
    response = mu.client.get(CACHE_CASES[case](ann_slug), headers=mu.as_user(ANN))
    assert response.status_code == 200
    assert response.headers.get_list("cache-control") == [expected]


def test_an_existing_private_or_no_store_header_is_left_alone(mu, monkeypatch):
    monkeypatch.setattr(main, "REVALIDATE", {"Cache-Control": "no-store, max-age=0"})
    response = mu.client.get("/static/app.js", headers=mu.as_user(ANN))
    assert response.headers.get_list("cache-control") == ["no-store, max-age=0"]


def test_a_refusal_is_never_stored(mu):
    signed_out = mu.client.get("/api/status")
    cross_site = mu.client.post("/api/settings/credentials", json={},
                                headers={**mu.as_user(ANN), "Origin": "https://evil.test"})
    assert (signed_out.status_code, cross_site.status_code) == (401, 403)
    assert signed_out.headers.get_list("cache-control") == ["no-store"]
    assert cross_site.headers.get_list("cache-control") == ["no-store"]


@pytest.mark.parametrize(("case", "expected"), [
    ("json", None),
    ("static", "no-cache"),
    ("audio", None),
])
def test_home_responses_keep_their_cache_headers(case, expected):
    jobs.ensure_user(tenant.ROOT)
    slug = write_story("Home story")
    response = TestClient(main.app).get(CACHE_CASES[case](slug))
    assert response.status_code == 200
    assert response.headers.get("cache-control") == expected
