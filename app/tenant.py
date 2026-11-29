"""The current user, and the only place that turns that user into paths.

Home mode (no multi-user configuration) defaults to the built-in ROOT user,
whose directories are the configured base directories, so a home install keeps
its layout. In multi-user mode there is no default: resolving a path with no
user set raises, so a code path that forgets to establish a user fails loudly
instead of writing into a shared folder.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass(frozen=True)
class User:
    id: str
    email: str


ROOT = User(id="", email="")


class NoCurrentUser(RuntimeError):
    """A path was resolved in multi-user mode with no user established."""


_current: contextvars.ContextVar[User] = contextvars.ContextVar("toniefi_current_user")


def multi_user() -> bool:
    return bool(config.AUTH_JWKS_URL)


def user_id_for(email: str) -> str:
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()
    return "u_" + digest[:16]


def user_for(email: str) -> User:
    return User(id=user_id_for(email), email=email.strip().lower())


def current() -> User:
    user = _current.get(None)
    if user is not None:
        return user
    if multi_user():
        raise NoCurrentUser("no current user is set in multi-user mode")
    return ROOT


def set_current(user: User) -> contextvars.Token:
    return _current.set(user)


def reset_current(token: contextvars.Token) -> None:
    _current.reset(token)


@contextmanager
def use(user: User) -> Iterator[User]:
    token = set_current(user)
    try:
        yield user
    finally:
        reset_current(token)


def library_dir() -> Path:
    user = current()
    return config.LIBRARY_DIR if user == ROOT else config.LIBRARY_DIR / user.id


def work_dir() -> Path:
    user = current()
    return config.WORK_DIR if user == ROOT else config.WORK_DIR / user.id


def data_dir() -> Path:
    user = current()
    return config.DATA_DIR if user == ROOT else config.DATA_DIR / "users" / user.id


def db_path() -> Path:
    return data_dir() / "portal.db"


def upload_stage_dir() -> Path:
    user = current()
    if user == ROOT and config.UPLOAD_STAGE_DIR is not None:
        return config.UPLOAD_STAGE_DIR
    return data_dir() / "upload-staging"


def ensure_dirs() -> None:
    for directory in (library_dir(), work_dir(), data_dir(), upload_stage_dir()):
        directory.mkdir(parents=True, exist_ok=True)


# Every user this process knows, in the order it first saw them. The worker
# rotation walks this; a user stays here until restart even if their folders go.
_registry: dict[str, User] = {}
_registry_lock = threading.Lock()


def _users_dir() -> Path:
    return config.DATA_DIR / "users"


def discover_users() -> list[User]:
    """Every user with a folder on disk; in home mode, the built-in user."""
    if not multi_user():
        return [ROOT]
    if not _users_dir().is_dir():
        return []
    users = []
    for folder in sorted(_users_dir().iterdir()):
        try:
            email = json.loads((folder / "user.json").read_text(encoding="utf-8"))["email"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(email, str):
            users.append(User(id=folder.name, email=email))
    return users


def register(user: User) -> None:
    """Add a user to the registry, recording whose folder it is the first time."""
    with _registry_lock:
        if user.id in _registry:
            return
        if multi_user():
            record = _users_dir() / user.id / "user.json"
            record.parent.mkdir(parents=True, exist_ok=True)
            try:
                with record.open("x", encoding="utf-8") as handle:
                    json.dump({"email": user.email, "created_at": time.time()}, handle)
            except FileExistsError:
                pass
        _registry[user.id] = user


def known_users() -> list[User]:
    with _registry_lock:
        return list(_registry.values())
