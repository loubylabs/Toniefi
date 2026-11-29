"""Each user's storage cap in multi-user mode.

The cap is checked when work that adds audio is requested and again when each
job starts; it never stops a running job, so a user passes it only by what
their already-running jobs add. Usage is the size of the files under the
user's library and upload staging folders, measured fresh on each gated request
(only the figure shown in status is cached briefly).
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from . import config, tenant

UNITS = ("B", "KB", "MB", "GB", "TB")


def limit() -> int | None:
    """The current user's cap in bytes; None in home mode or when the cap is 0."""
    if not tenant.multi_user() or not config.USER_QUOTA_BYTES:
        return None
    return config.USER_QUOTA_BYTES


def _tree_bytes(folder: Path) -> int:
    """Bytes in regular files under a folder, never following a symlink."""
    total = 0
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return 0
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False):
                total += _tree_bytes(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue  # removed while we looked
    return total


def used() -> int:
    """Fresh usage; every gate measures with this."""
    return _tree_bytes(tenant.library_dir()) + _tree_bytes(tenant.upload_stage_dir())


# Status is polled every few seconds per open tab, and a hosted library can sit
# on a slow filesystem, so the figure it shows may be this old. Gates never use it.
STATUS_CACHE_SECONDS = 10.0
_status_cache: dict[Path, tuple[float, int]] = {}
_status_cache_lock = threading.Lock()


def used_for_status() -> int:
    """Usage for display, cached per library root for STATUS_CACHE_SECONDS."""
    root = tenant.library_dir()
    now = time.monotonic()
    with _status_cache_lock:
        cached = _status_cache.get(root)
    if cached is not None and now - cached[0] < STATUS_CACHE_SECONDS:
        return cached[1]
    measured = used()
    with _status_cache_lock:
        _status_cache[root] = (now, measured)
    return measured


def human_size(size: int) -> str:
    """Base 1024; whole bytes, then one decimal below 10 and none from 10 up: 5 B, 2.0 KB, 20 GB."""
    value = float(size)
    for unit in UNITS:
        if unit == UNITS[-1] or round(value) < 1024:
            break
        value /= 1024
    if unit == UNITS[0]:
        return f"{size} B"
    return f"{value:.1f} {unit}" if round(value, 1) < 10 else f"{value:.0f} {unit}"


def full_detail(used_bytes: int, cap: int) -> str:
    return (f"Your library is full ({human_size(used_bytes)} of {human_size(cap)}). "
            "Delete a story to make room.")


class LibraryFull(Exception):
    """The current user is at the cap; the message is the text a user sees."""


def check_room(extra: int = 0) -> None:
    """Raise LibraryFull when the current user is at the cap, or `extra` bytes would pass it."""
    cap = limit()
    if cap is None:
        return
    current = used()
    full = current + extra >= cap if extra == 0 else current + extra > cap
    if full:
        raise LibraryFull(full_detail(current, cap))


def require_room(extra: int = 0) -> None:
    """check_room for a request: refuse with 413 and the same text."""
    try:
        check_room(extra)
    except LibraryFull as exc:
        raise HTTPException(413, str(exc)) from None
