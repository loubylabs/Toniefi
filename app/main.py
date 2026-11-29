"""Toniefi: the FastAPI application, serving the JSON API and the single-page front end."""
from __future__ import annotations

import json
import hashlib
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs, quote, unquote_to_bytes, urlparse

from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from . import archive, audio, auth, config, db, ingest, jobs, library, music, podcast, push, quota, tenant, tonie_history, tonies, version

STATIC_DIR = Path(__file__).parent / "static"
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    config.validate()
    shell_document()  # a theme the shell cannot take stops startup, not the first page load
    jobs.start()
    yield
    jobs.stop()


app = FastAPI(title="Toniefi", version=version.BUILD, lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def request_validation_handler(
    _: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Return useful validation facts without echoing invalid request values.

    A non-finite JSON number is itself not JSON serializable. FastAPI's default
    response includes the rejected input, so the intended 422 becomes a 500
    while encoding its own error. Location, type, and message are the complete
    client contract and remain safe for every invalid value.
    """
    details = [
        {
            key: value
            for key, value in error.items()
            if key not in {"input", "ctx"}
        }
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": details})


def invalid_collection_slug_response() -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"detail": library.INVALID_PUBLIC_COLLECTION_SLUG_DETAIL},
    )


@app.exception_handler(library.InvalidPublicCollectionSlug)
async def invalid_collection_slug_handler(
    _: Request,
    __: library.InvalidPublicCollectionSlug,
) -> JSONResponse:
    return invalid_collection_slug_response()


def raw_collection_slug(request: Request) -> str | None:
    raw_path = request.scope.get("raw_path")
    if not isinstance(raw_path, bytes):
        raw_path = request.url.path.encode("utf-8")
    prefix = b"/api/collections/"
    if not raw_path.startswith(prefix):
        return None
    segment = raw_path[len(prefix):].split(b"/", 1)[0]
    try:
        return unquote_to_bytes(segment).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise library.InvalidPublicCollectionSlug() from exc


@app.middleware("http")
async def enforce_collection_path_boundary(request: Request, call_next):
    try:
        slug = raw_collection_slug(request)
        if slug is not None:
            library.validate_public_collection_slug(slug)
    except library.InvalidPublicCollectionSlug:
        return invalid_collection_slug_response()
    return await call_next(request)


# Added after every other middleware, so it is the outermost: no app code runs
# for a request until its token is verified. Keep any new middleware above.
app.add_middleware(auth.IdentityMiddleware)


@app.exception_handler(library.CollectionNotFound)
async def collection_not_found_handler(_: Request, exc: library.CollectionNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


def fail(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


def valid_source_url(value: str) -> bool:
    """Match the browser's accepted HTTP and HTTPS URL boundary."""
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
        parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme in {"http", "https"}
        and bool(hostname)
        and not any(character.isspace() or ord(character) < 32 for character in parsed.netloc)
    )


def names_a_playlist(url: str) -> bool:
    """The playlist shape the Desk offers for picking: a `list` query parameter."""
    try:
        return bool(parse_qs(urlparse(url).query).get("list"))
    except ValueError:
        return False


# ------------------------------------------------------------------ models

class RequestModel(BaseModel):
    """The base every request body inherits, so extras are refused everywhere.

    A request that carries a retired field beside its replacement comes from a
    caller nobody migrated, and accepting it while silently discarding the
    retired field is how that caller stays wrong without anyone finding out.
    The only client is the browser in this repository, so there is no installed
    base to keep working and no reason to be lenient.
    """

    model_config = ConfigDict(extra="forbid")


class TitlePatch(RequestModel):
    title: str


class ReorderRequest(RequestModel):
    names: list[str]


class StarRequest(RequestModel):
    names: list[str]
    starred: bool


class PrepareSource(RequestModel):
    url: str
    # Which playlist entries to download, as the numbers the preview showed.
    # None means nobody picked, and the link speaks for itself: one video, or
    # a whole playlist. A list is a pick, and a pick of nothing is a
    # contradiction rather than a default, so prepare_sources refuses it. The
    # two used to share the empty list, which turned "none of them" into "all
    # of them" for any link a --no-playlist flag does not restrain.
    playlist_items: list[int] | None = None
    # A podcast's pick, as the episode ids (guids) the preview showed. Picks
    # name episodes because a new episode shifts every position.
    episode_ids: list[str] | None = None
    # A Spotify music pick, as the track uris the preview showed, for the same
    # reason: a song added to a playlist shifts every position after it.
    track_ids: list[str] | None = None
    # "podcast" when the preview read this link as a podcast. Spotify and
    # Apple links are known by their shape; a raw feed URL only this way.
    kind: Literal["podcast"] | None = None


class PlaylistPreviewRequest(RequestModel):
    url: str


ForgeTrimSeconds = Annotated[
    float,
    Field(strict=True, ge=0, allow_inf_nan=False),
]


class PrepareOptions(RequestModel):
    use_chapters: StrictBool = True
    normalize: StrictBool = True
    clean_titles: StrictBool = True
    trim_head: ForgeTrimSeconds = 0
    trim_tail: ForgeTrimSeconds = 0
    split_oversized: StrictBool = True


class PrepareBatch(RequestModel):
    sources: list[PrepareSource]
    options: PrepareOptions = Field(default_factory=PrepareOptions)


class UploadPrepare(RequestModel):
    """The multipart intake form, declared so it is refused the same way.

    A form is a request body like any other, and the base class is what makes
    a stray field a 422 here rather than something the server drops in silence.
    """

    files: list[UploadFile]
    title: str = ""
    options: str = "{}"


class LibrivoxImport(RequestModel):
    book_id: str
    options: PrepareOptions = Field(default_factory=PrepareOptions)


class ForgeRequest(RequestModel):
    slug: str
    normalize: bool = True
    clean_titles: bool = True
    trim_head: float = 0
    trim_tail: float = 0
    split_oversized: bool = True


class TrimRequest(RequestModel):
    trim_head: ForgeTrimSeconds = 0
    trim_tail: ForgeTrimSeconds = 0


class ChapterRef(RequestModel):
    id: str
    title: str = ""


class PushSource(RequestModel):
    slug: str
    manifest_fingerprint: str = Field(min_length=64, max_length=64)
    files: list[str] = Field(min_length=1)


class PushAssignment(RequestModel):
    household_id: str
    tonie_id: str
    # The Tonie's name as the picker showed it. Display only: it names the job,
    # and it stays out of the idempotency digest and the stored payload, so a
    # rename between a send and its retry is still the same operation. Never
    # length-checked: a long name from the cloud must not refuse a send, so the
    # label clips it instead.
    tonie_name: str = ""
    replace: bool
    remote_chapters: list[ChapterRef]
    # One assignment is one Creative Tonie, and a Tonie can hold chapters from
    # several collections, so the collection identity lives here rather than on
    # the batch.
    sources: list[PushSource] = Field(min_length=1)


class PushBatch(RequestModel):
    operation_key: str = Field(min_length=1, max_length=128)
    assignments: list[PushAssignment] = Field(min_length=1, max_length=100)


class ChaptersPut(RequestModel):
    # `base` carries titles as well as ids, because a rename made elsewhere is
    # invisible to an id-only precondition and would be silently reverted.
    base: list[ChapterRef]
    chapters: list[ChapterRef]


class TonieNamePatch(RequestModel):
    # base_name is the precondition: the name the browser had on screen. The
    # Tonie Cloud has no conditional write, so this is what stops a rename made
    # in the myTonies app a moment ago from being silently reverted.
    base_name: str = ""
    name: str


class Credentials(RequestModel):
    username: str
    password: str


class DeskDismissals(RequestModel):
    """The work cart rows to hide, named by the keys the cart itself builds."""

    keys: list[str] = Field(min_length=1, max_length=db.DESK_DISMISSAL_LIMIT)


# ------------------------------------------------------------------ status

@app.get("/api/status")
def status() -> dict[str, Any]:
    hosted = tenant.multi_user()
    return {
        "build": version.BUILD,
        "build_url": version.BUILD_URL,
        "user": {"email": tenant.current().email} if hosted else None,
        "logout_url": (config.LOGOUT_URL or None) if hosted else None,
        "storage": {"used_bytes": quota.used_for_status(), "quota_bytes": quota.limit()} if hosted else None,
        # Server paths are not shown to the users of a shared instance.
        "library_dir": None if hosted else str(tenant.library_dir()),
        "tonie_limit_seconds": config.TONIE_LIMIT_SECONDS,
        "usable_limit_seconds": config.usable_limit(),
        "tonie_limit_human": audio.human_duration(config.TONIE_LIMIT_SECONDS),
        "upload_max_bytes": jobs.UPLOAD_MAX_BYTES,
        "upload_max_human": jobs.upload_limit_label(jobs.UPLOAD_MAX_BYTES),
        "upload_max_files": jobs.UPLOAD_MAX_FILES,
        "upload_stage_retention_seconds": jobs.UPLOAD_STAGE_RETENTION_SECONDS,
        "upload_stage_dir": None if hosted else str(tenant.upload_stage_dir()),
        "tools": audio.have_tools(),
        "credentials": push.credential_status(),
    }


@app.post("/api/settings/credentials")
def save_credentials(body: Credentials) -> dict[str, Any]:
    db.replace_credentials(body.username.strip(), body.password)
    return {"ok": True}


@app.get("/api/settings/forge-defaults")
def get_forge_defaults() -> PrepareOptions:
    try:
        stored = db.forge_defaults()
    except db.InvalidForgeDefaults as exc:
        raise fail(500, str(exc)) from exc
    if stored is None:
        return PrepareOptions()
    try:
        selected = PrepareOptions.model_validate(stored)
    except ValidationError as exc:
        raise fail(500, db.INVALID_FORGE_DEFAULTS_DETAIL) from exc
    if selected.model_fields_set != set(PrepareOptions.model_fields):
        raise fail(500, db.INVALID_FORGE_DEFAULTS_DETAIL)
    return selected


@app.put("/api/settings/forge-defaults")
def save_forge_defaults(body: PrepareOptions) -> PrepareOptions:
    if body.model_fields_set != set(PrepareOptions.model_fields):
        raise fail(422, "A Forge defaults update must include every setting.")
    db.replace_forge_defaults(body.model_dump())
    return body


@app.delete("/api/settings/credentials")
def delete_credentials() -> dict[str, Any]:
    db.delete_credentials()
    return push.credential_status()


@app.post("/api/settings/test")
def test_credentials() -> dict[str, Any]:
    client = None
    try:
        client = push.client_from_settings()
        profile = client.check_login()
    except tonies.TonieCloudError as exc:
        raise fail(400, str(exc)) from exc
    finally:
        if client is not None:
            client.close()
    return {"ok": True, "email": profile.get("email", "")}


# ---------------------------------------------------------- 1. preparation

@app.post("/api/prepare")
def prepare_sources(body: PrepareBatch) -> dict[str, Any]:
    quota.require_room()
    sources = [source.url.strip() for source in body.sources]
    if not sources:
        raise fail(400, "At least one source URL is required.")
    if not all(valid_source_url(url) for url in sources):
        raise fail(400, "Sources must use HTTP or HTTPS.")
    if len(set(sources)) != len(sources):
        raise fail(400, "Duplicate source URLs are not allowed.")
    if len(sources) > 50:
        raise fail(400, "A batch can contain at most 50 sources.")
    for url, source in zip(sources, body.sources, strict=True):
        if music.is_artist_url(url):
            raise fail(400, music.ARTIST_REFUSAL)
        # A music link is known by its shape alone, so it is settled before a
        # podcast `kind` could claim it.
        if music.is_music_url(url):
            if source.playlist_items is not None or source.episode_ids is not None:
                raise fail(400, "A Spotify music source picks songs with track_ids, "
                                "not playlist_items or episode_ids.")
            if source.track_ids is not None and not source.track_ids:
                raise fail(400, "Pick at least one song, or remove that source.")
            continue
        if source.track_ids is not None:
            raise fail(400, "Only a Spotify music source can pick songs.")
        if source.kind == "podcast" or podcast.is_podcast_url(url):
            if source.playlist_items is not None:
                raise fail(400, "A podcast source picks episodes with episode_ids, not playlist_items.")
            if source.episode_ids is not None and not source.episode_ids:
                raise fail(400, "Pick at least one episode, or remove that podcast source.")
            continue
        if source.episode_ids is not None:
            raise fail(400, "Only a podcast source can pick episodes.")
        if source.playlist_items is None:
            continue
        if not source.playlist_items:
            raise fail(400, "Pick at least one video, or remove that playlist source.")
        if any(item < 1 for item in source.playlist_items):
            raise fail(400, "Playlist entry numbers start at 1.")

    options = body.options.model_dump()
    entries = [
        ("prepare_url", url, {
            "url": url,
            "playlist_items": source.playlist_items,
            "episode_ids": source.episode_ids,
            "track_ids": source.track_ids,
            "kind": source.kind,
            "options": options,
        })
        for url, source in zip(sources, body.sources, strict=True)
    ]
    ids = jobs.enqueue_many(entries)
    created = [{"id": job_id, "url": url} for job_id, url in zip(ids, sources, strict=True)]
    return {"jobs": created}


@app.post("/api/playlist/preview")
def playlist_preview(body: PlaylistPreviewRequest) -> dict[str, Any]:
    """List a playlist's entries, or a podcast's episodes, for the desk to offer."""
    url = body.url.strip()
    if not valid_source_url(url):
        raise fail(400, "Sources must use HTTP or HTTPS.")
    # An artist link is refused by name; left alone it would fall through to
    # the feed and yt-dlp readers and fail with an error about neither.
    if music.is_artist_url(url):
        raise fail(400, music.ARTIST_REFUSAL)
    if music.is_music_url(url):
        try:
            return music.preview(url)
        except RuntimeError as exc:
            raise fail(502, str(exc)) from exc
    if podcast.is_podcast_url(url):
        try:
            return podcast.preview(url)
        except RuntimeError as exc:
            raise fail(502, str(exc)) from exc
    # yt-dlp reads any RSS feed as a playlist of its own, newest first and
    # without the show's details, so a link that could be a feed is read as
    # one first. A `list` parameter is a playlist, so it goes straight to
    # yt-dlp. When both fail, yt-dlp's error is the one the operator sees.
    if not names_a_playlist(url):
        try:
            return podcast.preview(url)
        except RuntimeError:
            pass
    try:
        return ingest.playlist_preview(url)
    except RuntimeError as exc:
        raise fail(502, str(exc)) from exc


@app.get("/api/librivox/search")
def librivox_search(q: str, limit: int = 20) -> list[dict[str, Any]]:
    try:
        return ingest.librivox_search(q, limit)
    except RuntimeError as exc:
        raise fail(502, str(exc)) from exc


@app.post("/api/librivox/import")
def librivox_import(body: LibrivoxImport) -> dict[str, Any]:
    quota.require_room()
    job_id = jobs.enqueue("librivox", f"LibriVox import {body.book_id}",
                          {"book_id": body.book_id, "options": body.options.model_dump()})
    return {"job_id": job_id}


@app.post("/api/uploads/prepare")
async def prepare_uploads(body: Annotated[UploadPrepare, Form()]) -> dict[str, Any]:
    # Re-checks the cap after IdentityMiddleware's body-free check on Content-Length.
    await run_in_threadpool(quota.require_room)
    files, title = body.files, body.title
    try:
        forge_options = PrepareOptions.model_validate(json.loads(body.options)).model_dump()
    except (json.JSONDecodeError, ValidationError) as exc:
        raise fail(400, "Upload options are invalid.") from exc
    if not files:
        raise fail(400, "Choose at least one audio file.")
    if len(files) > jobs.UPLOAD_MAX_FILES:
        raise fail(400, f"A collection can contain at most {jobs.UPLOAD_MAX_FILES} uploaded files.")

    described = []
    for index, upload in enumerate(files):
        name = upload.filename or f"upload-{index + 1}.mp3"
        suffix = Path(name).suffix.lower()
        if suffix not in audio.AUDIO_EXTENSIONS:
            raise fail(400, f"{suffix or 'That file'} is not a supported audio format.")
        described.append({
            "name": name,
            "stored": f"{index:03d}{suffix}",
            "target": f"{index + 1:03d}-{audio.slugify(Path(name).stem)}{suffix}",
        })

    jobs.sweep_upload_staging()
    _, stage = jobs.create_upload_stage()
    try:
        total_bytes = 0
        for upload, item in zip(files, described, strict=True):
            destination = stage / item["stored"]
            with destination.open("wb") as output:
                while chunk := await upload.read(1024 * 1024):
                    total_bytes += len(chunk)
                    if total_bytes > jobs.UPLOAD_MAX_BYTES:
                        limit = jobs.upload_limit_label(jobs.UPLOAD_MAX_BYTES)
                        raise fail(
                            413,
                            f"The selected files exceed the upload limit of {limit}. "
                            "Choose fewer or smaller files and submit the collection again.",
                        )
                    output.write(chunk)
                    jobs.mark_upload_stage(stage)
        payload = {
            "title": title.strip(),
            "files": described,
            "options": forge_options,
        }
        label = title.strip() or described[0]["name"]
        job_id = jobs.enqueue_upload_stage(stage, f"Upload {label}", payload)
    except Exception:
        jobs.remove_upload_stage(stage)
        raise
    return {"job_id": job_id}


# --------------------------------------------------------------- 3. forge

@app.post("/api/forge")
def run_forge(body: ForgeRequest) -> dict[str, Any]:
    quota.require_room()
    collection = library.get(body.slug)
    if not collection:
        raise fail(404, f"No collection named {body.slug}.")
    if collection.get("stage") == "forged":
        raise fail(409, "Forge is already complete for this collection.")
    job_id = db.create_collection_job_once("forge", f"Forge {body.slug}", body.model_dump())
    return {"job_id": job_id}


# --------------------------------------------------------- 4. collections

def _mark_chapters(manifests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each chapter its latest finished send, as `sent: {tonie, at}`, and
    `starred: true` when it is starred.

    Added after the fingerprint is taken, so neither a send nor a star changes
    what the next send must confirm. A send or star older than the collection
    belongs to an earlier collection that had the same slug, and is ignored.
    """
    sent = db.sent_chapters()
    stars = db.starred_chapters()
    for manifest in manifests:
        created = manifest.get("created_at") or 0
        for track in manifest.get("tracks", []):
            key = (manifest["slug"], track.get("name"))
            mark = sent.get(key)
            if mark and mark["at"] >= created:
                track["sent"] = mark
            if stars.get(key, -1) >= created:
                track["starred"] = True
    return manifests


@app.get("/api/collections")
def list_collections() -> list[dict[str, Any]]:
    return _mark_chapters(library.list_all())


@app.get("/api/collections/{slug}")
def get_collection(slug: str, refresh: bool = False) -> dict[str, Any]:
    manifest = library.get(slug, refresh=refresh)
    if not manifest:
        raise fail(404, f"No collection named {slug}.")
    manifest["plan"] = library.plan(slug)
    return _mark_chapters([manifest])[0]


@app.post("/api/collections/{slug}/trim")
def trim_collection(slug: str, body: TrimRequest) -> dict[str, Any]:
    quota.require_room()
    if body.trim_head <= 0 and body.trim_tail <= 0:
        raise fail(400, "Enter seconds to cut from the start or the end.")
    collection = library.get(slug)
    if not collection:
        raise fail(404, f"No collection named {slug}.")
    if collection.get("stage") != "forged":
        raise fail(409, "Finish preparation before trimming this collection.")
    job_id = db.create_collection_job_once("trim", f"Trim {slug}", {"slug": slug, **body.model_dump()})
    return {"job_id": job_id}


@app.post("/api/collections/{slug}/remove-ads")
def remove_collection_ads(slug: str) -> dict[str, Any]:
    quota.require_room()
    collection = library.get(slug)
    if not collection:
        raise fail(404, f"No collection named {slug}.")
    if collection.get("stage") != "forged":
        raise fail(409, "Finish preparation before removing ads.")
    if collection.get("source") != "podcast" or not collection.get("feed_url"):
        raise fail(400, "Only podcast collections can have ads removed.")
    job_id = db.create_collection_job_once("remove_ads", f"Remove ads from {slug}", {"slug": slug})
    return {"job_id": job_id}


@app.patch("/api/collections/{slug}")
def rename_collection(slug: str, body: TitlePatch) -> dict[str, Any]:
    try:
        return library.set_title(slug, body.title)
    except ValueError as exc:
        raise fail(400, str(exc)) from exc


@app.post("/api/collections/{slug}/reorder")
def reorder_tracks(slug: str, body: ReorderRequest) -> dict[str, Any]:
    try:
        return library.reorder(slug, body.names)
    except ValueError as exc:
        raise fail(400, str(exc)) from exc


@app.patch("/api/collections/{slug}/tracks/{name}")
def rename_track(slug: str, name: str, body: TitlePatch) -> dict[str, Any]:
    try:
        return library.rename_track(slug, name, body.title)
    except ValueError as exc:
        raise fail(400, str(exc)) from exc


@app.delete("/api/collections/{slug}/tracks/{name}")
def delete_track(slug: str, name: str) -> dict[str, Any]:
    try:
        manifest = library.delete_track(slug, name)
    except ValueError as exc:
        raise fail(400, str(exc)) from exc
    db.forget_stars(slug, name)
    return manifest


@app.post("/api/collections/{slug}/stars")
def star_chapters(slug: str, body: StarRequest) -> dict[str, Any]:
    """Star or unstar chapters of a finished collection; returns its starred names."""
    collection = library.get(slug)
    if not collection:
        raise fail(404, f"No collection named {slug}.")
    if collection.get("stage") != "forged":
        raise fail(409, "Finish preparation before starring chapters.")
    names = [track["name"] for track in collection.get("tracks", [])]
    unknown = [name for name in body.names if name not in names]
    if unknown:
        raise fail(400, f"No chapter named {unknown[0]} in this collection.")
    db.set_stars(slug, body.names, body.starred)
    marked = _mark_chapters([collection])[0]
    return {"starred": [track["name"] for track in marked["tracks"] if track.get("starred")]}


@app.delete("/api/collections/{slug}")
def delete_collection(slug: str) -> dict[str, Any]:
    try:
        library.delete(slug)
    except (ValueError, FileNotFoundError) as exc:
        raise fail(404, str(exc)) from exc
    db.forget_stars(slug)
    return {"ok": True}


@app.get("/api/collections/{slug}/cover")
def collection_cover(slug: str):
    try:
        path = library.cover_path(slug)
    except ValueError as exc:
        raise fail(404, str(exc)) from exc
    if not path:
        raise fail(404, "No cover art for this collection.")
    return FileResponse(path)


@app.get("/api/collections/{slug}/tracks/{name}/audio")
def stream_track(slug: str, name: str):
    """Preview a track in the browser before committing it to a Tonie."""
    try:
        path = library.track_path(slug, name)
    except ValueError as exc:
        raise fail(404, str(exc)) from exc
    return FileResponse(path)


def content_disposition(filename: str) -> str:
    """Offer a download under `filename`, encoded only when it needs it.

    A collection folder dropped in by hand can be named anything printable, so
    a quote or a non-ASCII character must not be able to break the header apart.
    """
    fallback = "".join(
        character for character in filename
        if character.isascii() and character.isprintable() and character not in '"\\'
    )
    header = f'attachment; filename="{fallback or "collection.zip"}"'
    if fallback == filename:
        return header
    return f"{header}; filename*=UTF-8''{quote(filename, safe='')}"


@app.get("/api/collections/{slug}/download")
def download_collection(slug: str):
    """Hand one whole collection back as an ordinary zip: audio, cover, manifest.

    The archive streams as it is built, so a multi-Tonie collection never has
    to be duplicated in memory or in the scratch directory.
    """
    try:
        members = library.download_entries(slug)
    except FileNotFoundError as exc:
        raise fail(404, str(exc)) from exc
    return StreamingResponse(
        archive.stream(members),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(f"{slug}.zip")},
    )


# ---------------------------------------------------------------- 5. send

@app.get("/api/tonies")
def list_tonies() -> list[dict[str, Any]]:
    read_started = time.monotonic()
    try:
        client = push.client_from_settings()
        result = client.all_creative_tonies()
        client.close()
    except tonies.TonieCloudError as exc:
        raise fail(400, str(exc)) from exc
    for tonie in result:
        push.remember_seen_if_quiet(
            tonie.get("householdId") or "", tonie.get("id") or "", tonie, read_started
        )
    return [push.describe_tonie(tonie) for tonie in result]


def _push_job_title(assignment: dict[str, Any], tonie_name: str) -> str:
    """Name a send by what it carries and where, in the words the operator chose.

    The raw slug was unreadable in Activity two weeks later. The collection's
    own title is already on disk, and costs one lookup per assignment at
    enqueue time. The target is the name the picker showed; a send made
    without one falls back to the generic phrase rather than a bare id.
    """
    target = tonie_name.strip()[:100].strip() or "a Creative Tonie"
    slugs: list[str] = []
    for source in assignment["sources"]:
        if source["slug"] not in slugs:
            slugs.append(source["slug"])
    if len(slugs) == 1:
        manifest = library.get(slugs[0])
        title = (manifest or {}).get("title") or slugs[0]
        return f"Send {title} to {target}"
    return f"Send {len(slugs)} collections to {target}"


@app.post("/api/push/batch")
def push_batch(body: PushBatch) -> dict[str, Any]:
    assignments = [assignment.model_dump(exclude={"tonie_name"}) for assignment in body.assignments]
    names = [assignment.tonie_name for assignment in body.assignments]
    for assignment in assignments:
        for source in assignment["sources"]:
            library.validate_public_collection_slug(source["slug"])
    targets = [(item["household_id"], item["tonie_id"]) for item in assignments]
    if len(targets) != len(set(targets)):
        raise fail(400, "Each capacity group needs a different Creative Tonie.")
    try:
        canonical = {"assignments": assignments}
        digest = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        existing = db.existing_idempotent_jobs(body.operation_key, digest)
        if existing is not None:
            return {"operation_key": body.operation_key, "job_ids": existing}
        push.validate_confirmed_batch(assignments)
        entries = [
            ("push", _push_job_title(assignment, name), assignment)
            for assignment, name in zip(assignments, names)
        ]
        job_ids, _ = db.create_idempotent_jobs(body.operation_key, digest, entries)
    except (push.StalePush, ValueError) as exc:
        raise fail(409, str(exc)) from exc
    except db.OperationConflict as exc:
        raise fail(409, str(exc)) from exc
    return {"operation_key": body.operation_key, "job_ids": job_ids}


@app.put("/api/tonies/{household_id}/{tonie_id}/chapters")
def put_tonie_chapters(household_id: str, tonie_id: str, body: ChaptersPut) -> dict[str, Any]:
    """Rename, reorder, remove or clear the chapters on a Creative Tonie."""
    try:
        return push.set_tonie_chapters(
            household_id, tonie_id,
            [chapter.model_dump() for chapter in body.base],
            [chapter.model_dump() for chapter in body.chapters],
        )
    except push.StaleChapters as exc:
        raise fail(409, str(exc)) from exc
    except ValueError as exc:
        raise fail(400, str(exc)) from exc
    except tonies.TonieCloudError as exc:
        raise fail(400, str(exc)) from exc


@app.patch("/api/tonies/{household_id}/{tonie_id}")
def patch_tonie_name(household_id: str, tonie_id: str, body: TonieNamePatch) -> dict[str, Any]:
    """Rename a Creative Tonie. This never touches its chapters."""
    try:
        return push.set_tonie_name(household_id, tonie_id, body.base_name, body.name)
    except push.StaleTonieName as exc:
        raise fail(409, str(exc)) from exc
    except ValueError as exc:
        raise fail(400, str(exc)) from exc
    except tonies.TonieCloudError as exc:
        raise fail(400, str(exc)) from exc


@app.get("/api/tonies/{household_id}/{tonie_id}/versions")
def list_tonie_versions(household_id: str, tonie_id: str) -> list[dict[str, Any]]:
    """Every distinct chapter list Toniefi has seen on this Tonie, newest first."""
    return tonie_history.versions(household_id, tonie_id)


# -------------------------------------------------------------------- jobs

@app.get("/api/jobs")
def list_jobs(limit: int = 40) -> list[dict[str, Any]]:
    return [jobs.present(job) for job in db.jobs_for_refresh(limit)]


@app.get("/api/jobs/history")
def list_job_history(limit: int = 40) -> list[dict[str, Any]]:
    return [jobs.present(job) for job in db.jobs_for_history(limit)]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: int) -> dict[str, Any]:
    job = db.get_job(job_id)
    if not job:
        raise fail(404, "No such job.")
    return jobs.present(job)


@app.post("/api/jobs/{job_id}/retry")
def retry_job(job_id: int) -> dict[str, Any]:
    # A send adds no audio, so it can be retried at the cap.
    if quota.limit() is not None:
        failed = db.get_job(job_id)
        if failed and failed.get("kind") != "push":
            quota.require_room()
    try:
        retry_id = jobs.retry_failed_job(job_id)
    except jobs.PushRetryConflict as exc:
        raise fail(409, str(exc)) from exc
    if not retry_id:
        raise fail(400, "Only failed jobs can be retried.")
    job = db.get_job(retry_id)
    if not job:
        raise fail(404, "No such job.")
    return jobs.present(job)


# --------------------------------------------------------------- work cart

DESK_DISMISSAL_KEY_DETAIL = (
    "A work cart row is dismissed by its own key: job-<number> or collection-<slug>."
)


def _validated_dismissal_key(key: str) -> str:
    """Return one key the work cart could have built, or refuse the request."""
    kind, separator, rest = key.partition("-")
    if not separator:
        raise fail(400, DESK_DISMISSAL_KEY_DETAIL)
    if kind == "job":
        # The work cart writes `job-${job.id}`, and an id is an ASCII integer.
        # str.isdigit() alone would accept other scripts' digits.
        if not (rest.isascii() and rest.isdigit()):
            raise fail(400, DESK_DISMISSAL_KEY_DETAIL)
        return key
    if kind == "collection":
        library.validate_public_collection_slug(rest)
        return key
    raise fail(400, DESK_DISMISSAL_KEY_DETAIL)


@app.get("/api/desk/dismissals")
def list_desk_dismissals() -> dict[str, float]:
    return db.desk_dismissals()


@app.post("/api/desk/dismissals")
def dismiss_desk_rows(body: DeskDismissals) -> dict[str, float]:
    """Hide finished work cart rows. Nothing is deleted: the jobs stay in
    Activity with their real errors, and the collections stay in the Library."""
    keys = [_validated_dismissal_key(key) for key in body.keys]
    return db.add_desk_dismissals(keys, time.time())


# ------------------------------------------------------------------- pages

@app.api_route("/healthz", methods=["GET", "HEAD"])
def healthz() -> JSONResponse:
    return JSONResponse({"ok": True})


@app.get("/")
@app.get("/desk")
@app.get("/library")
@app.get("/tonies")
@app.get("/activity")
@app.get("/settings")
def application_document() -> Response:
    return shell_document()


@app.get("/collection/{slug}")
def collection_document(slug: str) -> Response:
    return shell_document()


# The browser modules import each other with no build step and no hashed
# names, so a heuristically cached module survives a deploy beside its newer
# importers and the route crashes on a missing export. `no-cache` keeps the
# cache but makes every load revalidate; an unchanged file is a cheap 304.
REVALIDATE = {"Cache-Control": "no-cache"}


def replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise config.ConfigError(f"The theme cannot be applied: {old!r} must occur exactly once in index.html.")
    return text.replace(old, new)


def shell_document() -> Response:
    """The page shell: the bundled file, or with the theme folder's changes if one is set."""
    theme = config.THEME_DIR
    if theme is None:
        return FileResponse(STATIC_DIR / "index.html", headers=REVALIDATE)
    html = (STATIC_DIR / "index.html").read_text()
    stylesheet = '<link rel="stylesheet" href="/static/style.css">'
    html = replace_once(html, stylesheet, stylesheet + '\n  <link rel="stylesheet" href="/theme/theme.css">')
    if (theme / "favicon.svg").is_file():
        html = replace_once(html, 'href="/static/favicon.svg"', 'href="/theme/favicon.svg"')
    try:
        color = config.theme_color()
    except config.ConfigError as exc:
        log.warning("Ignoring the theme colour until theme.json is fixed: %s", exc)
        color = None
    if color:
        html = replace_once(html, '<meta name="theme-color" content="#0b2a20">', f'<meta name="theme-color" content="{color}">')
    return HTMLResponse(html, headers=REVALIDATE)


@app.get("/theme/{path:path}")
def theme_file(path: str) -> FileResponse:
    theme = config.THEME_DIR
    if theme is None:
        raise HTTPException(status_code=404)
    try:
        root = theme.resolve()
        target = (root / path).resolve()
        found = target.is_relative_to(root) and target.is_file()
    except (ValueError, OSError):
        found = False
    if not found:
        raise HTTPException(status_code=404)
    return FileResponse(target, headers=REVALIDATE)


class RevalidatedStaticFiles(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers.update(REVALIDATE)
        return response


app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")
