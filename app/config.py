"""Runtime configuration, all overridable by environment variable."""
from __future__ import annotations

import os
from pathlib import Path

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

# Multi-user mode is on when this is set (see app/tenant.py).
AUTH_JWKS_URL = os.getenv("TONIEFI_AUTH_JWKS_URL", "")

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
