"""Each user's storage cap in multi-user mode.

The cap gates starting work that adds audio; it never stops a running job, so
a user can overshoot by one batch. Usage is the size of the files under the
user's library and upload staging folders, measured fresh on each gated request.
"""
from __future__ import annotations

import os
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
    return _tree_bytes(tenant.library_dir()) + _tree_bytes(tenant.upload_stage_dir())


def human_size(size: int) -> str:
    """Base 1024, one decimal below 10 and none from 10 up: 2.0 KB, 3.2 GB, 20 GB."""
    value = float(size)
    for unit in UNITS:
        if unit == UNITS[-1] or round(value) < 1024:
            break
        value /= 1024
    return f"{value:.1f} {unit}" if round(value, 1) < 10 else f"{value:.0f} {unit}"


def full_detail(used: int, cap: int) -> str:
    return (f"Your library is full ({human_size(used)} of {human_size(cap)}). "
            "Delete a story to make room.")


def require_room(extra: int = 0) -> None:
    """Refuse with 413 when the current user is at the cap, or `extra` bytes would pass it."""
    cap = limit()
    if cap is None:
        return
    current = used()
    full = current + extra >= cap if extra == 0 else current + extra > cap
    if full:
        raise HTTPException(413, full_detail(current, cap))
