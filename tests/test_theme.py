"""The optional theme folder: an operator's stylesheet loads after the bundled one."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import config, main
from tests.multi_user import multi_user_app

BUNDLED = main.STATIC_DIR / "index.html"
STYLE_LINK = '<link rel="stylesheet" href="/static/style.css">'
THEME_LINK = '<link rel="stylesheet" href="/theme/theme.css">'
FAVICON_HREF = 'href="/static/favicon.svg"'
THEME_COLOR_META = '<meta name="theme-color" content="#0b2a20">'


@pytest.fixture
def client() -> TestClient:
    return TestClient(main.app)


def theme_folder(tmp_path, monkeypatch, **files: str):
    """A theme folder holding `theme.css` and any extra named files, set live in config."""
    folder = tmp_path / "theme"
    folder.mkdir()
    (folder / "theme.css").write_text("body { color: red; }")
    for name, text in files.items():
        (folder / name.replace("__", "/")).parent.mkdir(parents=True, exist_ok=True)
        (folder / name.replace("__", "/")).write_text(text)
    monkeypatch.setattr(config, "THEME_DIR", folder)
    return folder


def test_unset_serves_the_bundled_shell_and_no_theme(client, monkeypatch):
    monkeypatch.setattr(config, "THEME_DIR", None)
    shell = client.get("/")
    assert shell.status_code == 200
    assert shell.content == BUNDLED.read_bytes()
    assert shell.headers["cache-control"] == "no-cache"
    assert client.get("/theme/theme.css").status_code == 404


def test_only_theme_css_adds_the_link_after_the_bundled_stylesheet(client, tmp_path, monkeypatch):
    theme_folder(tmp_path, monkeypatch)
    bundled = BUNDLED.read_text()
    for path in ("/", "/desk", "/library", "/tonies", "/activity", "/settings", "/collection/a-slug"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"
        assert response.text == bundled.replace(STYLE_LINK, STYLE_LINK + "\n  " + THEME_LINK)
        assert STYLE_LINK + "\n" in response.text
        assert FAVICON_HREF in response.text
        assert THEME_COLOR_META in response.text
    css = client.get("/theme/theme.css")
    assert css.status_code == 200
    assert css.text == "body { color: red; }"
    assert css.headers["cache-control"] == "no-cache"


def test_favicon_theme_color_and_subfolder_files(client, tmp_path, monkeypatch):
    theme_folder(
        tmp_path,
        monkeypatch,
        **{
            "favicon.svg": "<svg/>",
            "theme.json": json.dumps({"theme_color": "#112233"}),
            "fonts__x.woff2": "font-bytes",
        },
    )
    body = client.get("/").text
    assert 'href="/theme/favicon.svg"' in body
    assert FAVICON_HREF not in body
    assert '<meta name="theme-color" content="#112233">' in body
    assert THEME_COLOR_META not in body
    assert THEME_LINK in body
    assert client.get("/theme/fonts/x.woff2").text == "font-bytes"


def test_theme_json_without_a_colour_leaves_the_bundled_colour(client, tmp_path, monkeypatch):
    theme_folder(tmp_path, monkeypatch, **{"theme.json": "{}"})
    assert THEME_COLOR_META in client.get("/").text


def test_the_three_anchors_occur_exactly_once_in_the_bundled_shell():
    bundled = BUNDLED.read_text()
    for anchor in (STYLE_LINK, FAVICON_HREF, THEME_COLOR_META):
        assert bundled.count(anchor) == 1


@pytest.mark.parametrize(
    "case",
    ["missing", "is_file", "no_css", "not_json", "not_object", "bad_colour", "short_colour", "colour_not_text"],
)
def test_startup_refuses_a_broken_theme_folder(case, tmp_path, monkeypatch):
    folder = tmp_path / "theme"
    if case == "missing":
        pass
    elif case == "is_file":
        folder.write_text("x")
    else:
        folder.mkdir()
        if case != "no_css":
            (folder / "theme.css").write_text("")
        theme_json = {
            "not_json": "{nope",
            "not_object": "[1]",
            "bad_colour": '{"theme_color": "red"}',
            "short_colour": '{"theme_color": "#fff"}',
            "colour_not_text": '{"theme_color": 7}',
        }.get(case)
        if theme_json is not None:
            (folder / "theme.json").write_text(theme_json)
    monkeypatch.setattr(config, "THEME_DIR", folder)
    with pytest.raises(config.ConfigError, match="TONIEFI_THEME_DIR"):
        config.validate()


def test_startup_accepts_a_good_theme_folder(tmp_path, monkeypatch):
    theme_folder(tmp_path, monkeypatch, **{"theme.json": '{"theme_color": "#AbC123"}'})
    config.validate()


def test_a_path_out_of_the_theme_folder_is_refused(client, tmp_path, monkeypatch):
    theme_folder(tmp_path, monkeypatch)
    (tmp_path / "secret.txt").write_text("secret")
    for path in ("/theme/..%2fsecret.txt", "/theme/%2e%2e/secret.txt", "/theme/../secret.txt"):
        response = client.get(path)
        assert response.status_code == 404
        assert "secret" not in response.text


def test_multi_user_theme_needs_a_token(tmp_path, monkeypatch):
    app = multi_user_app(monkeypatch)
    theme_folder(tmp_path, monkeypatch)
    assert app.client.get("/theme/theme.css").status_code == 401
    ok = app.client.get("/theme/theme.css", headers=app.as_user("a@example.com"))
    assert ok.status_code == 200
