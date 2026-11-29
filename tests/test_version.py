import importlib
from pathlib import Path

from app import main, version


def test_build_label_shortens_a_commit():
    assert version.build_label("bd9d91b4f5bed02dd5111d3e41dacbe27849760d") == "bd9d91b"


def test_build_label_names_a_source_checkout():
    assert version.build_label("") == "development"
    assert version.build_label("   ") == "development"


def test_build_uses_development_when_the_commit_environment_is_empty(monkeypatch):
    try:
        with monkeypatch.context() as environment:
            environment.setenv("TONIEFI_BUILD_COMMIT", "")
            importlib.reload(version)
            assert version.BUILD == "development"
    finally:
        importlib.reload(version)


def test_build_url_links_the_full_commit():
    sha = "bd9d91b4f5bed02dd5111d3e41dacbe27849760d"
    assert version.build_url(sha) == f"https://github.com/loubylabs/Toniefi/commit/{sha}"


def test_build_url_is_absent_for_a_source_checkout():
    assert version.build_url("") is None
    assert version.build_url("  ") is None


def test_build_url_is_none_when_the_commit_environment_is_empty(monkeypatch):
    try:
        with monkeypatch.context() as environment:
            environment.setenv("TONIEFI_BUILD_COMMIT", "")
            importlib.reload(version)
            assert version.BUILD_URL is None
    finally:
        importlib.reload(version)


def test_fastapi_metadata_uses_the_build_label():
    assert main.app.version == version.BUILD


def test_publish_workflow_only_creates_sha_image_tags():
    workflow = (Path(__file__).parents[1] / ".github/workflows/publish.yml").read_text()

    assert "type=sha,prefix=sha-" in workflow
    assert "type=semver" not in workflow
    assert 'tags: ["v*"]' not in workflow


def test_image_does_not_set_the_upload_stage_dir():
    # Multi-user mode refuses UPLOAD_STAGE_DIR at startup, so the stock image must leave it unset.
    dockerfile = (Path(__file__).parents[1] / "Dockerfile").read_text()

    assert "UPLOAD_STAGE_DIR=" not in dockerfile
