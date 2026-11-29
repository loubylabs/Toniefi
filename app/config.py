"""Runtime configuration, all overridable by environment variable."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet

# Where finished, Tonie-ready collections live. On Unraid, bind-mount your
# array share here (e.g. /mnt/user/media/tonies -> /library).
LIBRARY_DIR = Path(os.getenv("LIBRARY_DIR", "/library"))

# Scratch space for downloads and transcodes. Keep it on fast storage.
WORK_DIR = Path(os.getenv("WORK_DIR", "/work"))

# SQLite job/settings store (portal.db) and retained upload input.
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))

# Retained upload input has a different lifecycle from disposable transcode
# scratch, so by default it stays under the durable data directory
# (tenant.upload_stage_dir()). Set this to put it somewhere else.
UPLOAD_STAGE_DIR: Path | None = (
    Path(os.environ["UPLOAD_STAGE_DIR"]) if os.getenv("UPLOAD_STAGE_DIR") else None
)

# Multi-user mode is on when this is set (see app/tenant.py). An identity
# proxy in front signs a token per request (app/auth.py); these name the keys,
# the claims it must carry, and the header it arrives in.
AUTH_JWKS_URL = os.getenv("TONIEFI_AUTH_JWKS_URL", "")
AUTH_ISSUER = os.getenv("TONIEFI_AUTH_ISSUER", "")
AUTH_AUDIENCE = os.getenv("TONIEFI_AUTH_AUDIENCE", "")
AUTH_HEADER = os.getenv("TONIEFI_AUTH_HEADER", "")
# The one origin browsers use; a state-changing request from any other is refused.
PUBLIC_ORIGIN = os.getenv("TONIEFI_PUBLIC_ORIGIN", "")
# Fernet key for stored myTonies passwords in multi-user mode.
SECRET_KEY = os.getenv("TONIEFI_SECRET_KEY", "")
LOGOUT_URL = os.getenv("TONIEFI_LOGOUT_URL", "")

# An optional folder holding theme.css, loaded after the bundled stylesheet
# (see app/main.py). Unset or empty means no theme.
THEME_DIR: Path | None = Path(os.environ["TONIEFI_THEME_DIR"]) if os.getenv("TONIEFI_THEME_DIR") else None


def _whole_number(text: str) -> int | str:
    """The value as an int, or the text unchanged so validate() can name it."""
    try:
        return int(text)
    except ValueError:
        return text


# Each user's storage cap in multi-user mode, in bytes; 0 means no cap.
# Ignored in home mode. A value that is not a whole number stops startup.
USER_QUOTA_BYTES: int | str = _whole_number(os.getenv("TONIEFI_USER_QUOTA_BYTES", str(20 * 1024**3)))

# A Creative Tonie holds 90 minutes. Leave a little headroom so a rounding
# error in a source file's duration never gets a push rejected.
TONIE_LIMIT_SECONDS = int(os.getenv("TONIE_LIMIT_SECONDS", str(90 * 60)))
TONIE_HEADROOM_SECONDS = int(os.getenv("TONIE_HEADROOM_SECONDS", "30"))

# myTonies credentials. Prefer env vars; the UI can also store them in the DB.
TONIES_USERNAME = os.getenv("TONIES_USERNAME", "")
TONIES_PASSWORD = os.getenv("TONIES_PASSWORD", "")

# Transcode target. Creative Tonies accept a lot of formats, but normalizing
# to a consistent MP3 avoids surprises with odd containers from the web.
AUDIO_BITRATE = os.getenv("AUDIO_BITRATE", "128k")
AUDIO_SAMPLE_RATE = os.getenv("AUDIO_SAMPLE_RATE", "44100")

# Concurrency for the background worker.
WORKER_THREADS = int(os.getenv("WORKER_THREADS", "2"))

# Which YouTube player clients yt-dlp may impersonate, most preferred first.
# The default set alone gets refused for a lot of otherwise-playable videos:
# the tv client asks to reload the page, and web/ios return metadata but no
# downloadable formats, which surfaces as the misleading "This video is not
# available". Naming android as a fallback keeps those working. Which clients
# YouTube accepts changes over time, so this is an env var, not a constant.
YTDLP_PLAYER_CLIENTS = os.getenv("YTDLP_PLAYER_CLIENTS", "default,android")


def usable_limit() -> int:
    return max(60, TONIE_LIMIT_SECONDS - TONIE_HEADROOM_SECONDS)


class ConfigError(RuntimeError):
    """The configuration cannot be run safely; startup must stop."""


def theme_color() -> str | None:
    """The validated `theme_color` in the theme folder's theme.json, or None if there is none.

    Raises ConfigError for a theme.json that is not a JSON object or whose
    colour is not # plus six hex digits. The one reader, so nothing unchecked
    can reach the page.
    """
    path = THEME_DIR / "theme.json" if THEME_DIR is not None else None
    if path is None or not path.exists():
        return None
    try:
        settings = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ConfigError(f"theme.json is not readable JSON ({exc})") from exc
    if not isinstance(settings, dict):
        raise ConfigError("theme.json must be a JSON object")
    color = settings.get("theme_color")
    if color is not None and not (isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
        raise ConfigError("theme.json theme_color must be # followed by six hex digits")
    return color


def _validate_theme() -> None:
    if THEME_DIR is None:
        return
    problem = None
    if not THEME_DIR.is_dir():
        problem = f"{THEME_DIR} is not a directory"
    elif not (THEME_DIR / "theme.css").is_file():
        problem = f"{THEME_DIR} has no theme.css"
    else:
        try:
            theme_color()
        except ConfigError as exc:
            problem = str(exc)
    if problem:
        raise ConfigError(f"TONIEFI_THEME_DIR is not usable: {problem}.")


def validate() -> None:
    """Refuse a bad theme folder and a partial or unsafe multi-user configuration."""
    _validate_theme()
    required = {
        "TONIEFI_AUTH_JWKS_URL": AUTH_JWKS_URL,
        "TONIEFI_AUTH_ISSUER": AUTH_ISSUER,
        "TONIEFI_AUTH_AUDIENCE": AUTH_AUDIENCE,
        "TONIEFI_AUTH_HEADER": AUTH_HEADER,
        "TONIEFI_PUBLIC_ORIGIN": PUBLIC_ORIGIN,
        "TONIEFI_SECRET_KEY": SECRET_KEY,
    }
    if not any(required.values()):
        return
    problems = [f"{name} is not set" for name, value in required.items() if not value]
    for name, value in (("TONIES_USERNAME", TONIES_USERNAME), ("TONIES_PASSWORD", TONIES_PASSWORD)):
        if value:
            problems.append(f"{name} must not be set: it would give every user one myTonies account")
    if UPLOAD_STAGE_DIR is not None:
        problems.append("UPLOAD_STAGE_DIR must not be set: uploads stage in each user's own folder")
    if SECRET_KEY:
        try:
            Fernet(SECRET_KEY)
        except (ValueError, TypeError):
            problems.append("TONIEFI_SECRET_KEY is not a valid Fernet key")
    if not isinstance(USER_QUOTA_BYTES, int) or USER_QUOTA_BYTES < 0:
        problems.append("TONIEFI_USER_QUOTA_BYTES must be a whole number of bytes, 0 or more")
    if PUBLIC_ORIGIN and not _is_origin(PUBLIC_ORIGIN):
        problems.append("TONIEFI_PUBLIC_ORIGIN must be scheme://host[:port] with no path")
    logout = urlsplit(LOGOUT_URL)
    if LOGOUT_URL and (logout.scheme not in ("http", "https") or not logout.netloc):
        problems.append("TONIEFI_LOGOUT_URL must be an absolute http:// or https:// URL")
    if problems:
        raise ConfigError("Multi-user configuration is not usable: " + "; ".join(problems) + ".")


def _is_origin(value: str) -> bool:
    """True for exactly what a browser sends as Origin, byte for byte.

    That is scheme://host[:port], lower-case, with no default port and no path
    (not even "/"), since the middleware compares the header as a plain string.
    """
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and bool(parts.hostname)
        and "@" not in parts.netloc
        and value == value.lower()
        and (parts.scheme, port) not in (("https", 443), ("http", 80))
        and not (parts.path or parts.query or parts.fragment)
        and value == f"{parts.scheme}://{parts.netloc}"
    )
