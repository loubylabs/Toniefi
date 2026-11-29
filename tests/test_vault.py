"""Stored myTonies passwords are sealed with TONIEFI_SECRET_KEY, and pass through without one."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app import config, db, tenant, vault
from tests.multi_user import multi_user_app

ANN = "ann@example.com"


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(config, "SECRET_KEY", Fernet.generate_key().decode())


def test_with_no_key_values_pass_through():
    assert vault.seal("pw") == "pw"
    assert vault.unseal("pw") == "pw"


def test_with_a_key_a_sealed_value_hides_the_text_and_round_trips(key):
    sealed = vault.seal("pw")
    assert sealed.startswith("enc:v1:")
    assert "pw" not in sealed
    assert vault.unseal(sealed) == "pw"


@pytest.mark.parametrize("stored", ["plain", "enc:v1:garbage"])
def test_with_a_key_an_unsealed_or_garbled_value_opens_to_none(key, stored):
    assert vault.unseal(stored) is None


def test_a_value_sealed_under_another_key_opens_to_none(key, monkeypatch):
    sealed = vault.seal("pw")
    monkeypatch.setattr(config, "SECRET_KEY", Fernet.generate_key().decode())
    assert vault.unseal(sealed) is None


def raw_password() -> str:
    row = db.connect().execute("SELECT value FROM settings WHERE key='tonies_password'").fetchone()
    return row["value"]


def test_a_saved_password_is_stored_sealed_in_multi_user_mode(monkeypatch):
    mu = multi_user_app(monkeypatch)
    headers = mu.as_user(ANN)
    saved = mu.client.post("/api/settings/credentials", headers=headers,
                           json={"username": "ann-tonies", "password": "hunter2"})
    assert saved.status_code == 200
    with tenant.use(tenant.user_for(ANN)):
        assert raw_password() != "hunter2"
        assert "hunter2" not in raw_password()
        assert db.get_credentials() == ("ann-tonies", "hunter2")
    credentials = mu.client.get("/api/status", headers=headers).json()["credentials"]
    assert credentials == {"configured": True, "source": "saved", "username": "ann-tonies"}


def test_an_unreadable_stored_password_reads_as_not_configured(monkeypatch):
    mu = multi_user_app(monkeypatch)
    headers = mu.as_user(ANN)
    mu.client.post("/api/settings/credentials", headers=headers,
                   json={"username": "ann-tonies", "password": "hunter2"})
    with tenant.use(tenant.user_for(ANN)):
        db.connect().execute("UPDATE settings SET value='enc:v1:corrupted' WHERE key='tonies_password'")
        db.connect().commit()
    response = mu.client.get("/api/status", headers=headers)
    assert response.status_code == 200
    assert response.json()["credentials"] == {"configured": False, "source": "none", "username": ""}


def test_a_home_database_with_plaintext_credentials_reads_back_unchanged():
    tenant.ensure_dirs()
    db.init()
    conn = db.connect()
    conn.executemany("INSERT INTO settings(key,value) VALUES(?,?)",
                     [("tonies_username", "home-account"), ("tonies_password", "plain-pw")])
    conn.commit()
    assert db.get_credentials() == ("home-account", "plain-pw")
    db.replace_credentials("home-account", "new-pw")
    assert raw_password() == "new-pw"
