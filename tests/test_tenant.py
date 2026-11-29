"""The current-user context turns "who is asking" into every path the app uses."""
from __future__ import annotations

import re

import pytest

from app import config, tenant


def test_home_paths_are_the_base_directories(tmp_path, monkeypatch):
    # conftest already points config at tmp_path
    assert tenant.current() is tenant.ROOT
    assert tenant.library_dir() == config.LIBRARY_DIR
    assert tenant.work_dir() == config.WORK_DIR
    assert tenant.db_path() == config.DATA_DIR / "portal.db"
    assert tenant.upload_stage_dir() == config.DATA_DIR / "upload-staging"


def test_home_upload_stage_override(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "UPLOAD_STAGE_DIR", tmp_path / "elsewhere")
    assert tenant.upload_stage_dir() == tmp_path / "elsewhere"


def test_multi_user_paths_sit_under_the_user_id(monkeypatch):
    monkeypatch.setattr(config, "AUTH_JWKS_URL", "https://idp.test/jwks")
    ann = tenant.user_for("ann@example.com")
    with tenant.use(ann):
        assert tenant.library_dir() == config.LIBRARY_DIR / ann.id
        assert tenant.work_dir() == config.WORK_DIR / ann.id
        assert tenant.db_path() == config.DATA_DIR / "users" / ann.id / "portal.db"
        assert tenant.upload_stage_dir() == config.DATA_DIR / "users" / ann.id / "upload-staging"


def test_multi_user_with_no_user_raises(monkeypatch):
    monkeypatch.setattr(config, "AUTH_JWKS_URL", "https://idp.test/jwks")
    with pytest.raises(tenant.NoCurrentUser):
        tenant.library_dir()


def test_email_variants_are_one_user():
    assert tenant.user_for(" Ann@Example.com ") == tenant.user_for("ann@example.com")
    assert re.fullmatch(r"u_[0-9a-f]{16}", tenant.user_id_for("ann@example.com"))


def test_use_restores_the_previous_user(monkeypatch):
    monkeypatch.setattr(config, "AUTH_JWKS_URL", "https://idp.test/jwks")
    ann, bob = tenant.user_for("ann@example.com"), tenant.user_for("bob@example.com")
    with tenant.use(ann):
        with tenant.use(bob):
            assert tenant.current() == bob
        assert tenant.current() == ann
