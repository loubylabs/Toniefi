"""The Forge stage: turn raw extracted audio into something a kid will
actually enjoy listening to.

Four passes, each independently optional:
  - normalize   even out loudness so chapter 3 isn't twice as loud as chapter 2
  - clean       strip "FULL AUDIOBOOK [HD]" cruft out of track titles
  - trim        cut a fixed intro/outro off every track
  - split       break anything too long for one Tonie into even parts
"""
from __future__ import annotations

import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from . import adcut, audio, config, ingest, library, podcast, tenant

Progress = Callable[..., None]
"""A progress reporter: progress(message) or progress(message, percent).

`percent` is a float 0-100 when the phase can measure itself, and None when it
cannot. It is always passed through rather than remembered, so a phase with
nothing to measure clears the last figure instead of leaving a full bar over
work that is still running.
"""


def _noop(*_: Any, **__: Any) -> None:
    return None


# ------------------------------------------------------------ title cleaning

# Junk that shows up in uploaded audiobook titles. Order matters a little:
# bracketed groups go first so the bare-word patterns don't strand brackets.
_BRACKETED = re.compile(
    r"[\(\[\{]\s*(?:"
    r"full\s+(?:length\s+)?audio\s?book|audio\s?book|unabridged|abridged|"
    r"complete|full\s+version|hd|hq|4k|1080p?|720p?|remastered|official|"
    r"free\s+audio\s?book|read\s+aloud|english"
    r")\s*[\)\]\}]",
    re.IGNORECASE,
)
_BARE = re.compile(
    r"(?:^|\s[|\-\u2013\u2014]\s*)(?:"
    r"full\s+(?:length\s+)?audio\s?book|audio\s?book|unabridged|complete\s+audio\s?book|"
    r"free\s+audio\s?book|full\s+audio|bedtime\s+story|read\s+aloud|"
    r"hd|hq|4k|1080p?|720p?|480p?|remastered|full\s+hd"
    r")\s*(?=$|[|\-\u2013\u2014])",
    re.IGNORECASE,
)
_TRAILING_JUNK = re.compile(r"\s*[|\-\u2013\u2014]\s*(?:youtube|topic)\s*$", re.IGNORECASE)
# The separator need not be followed by a space: yt-dlp names chapter files
# "001-Intro". The trailing \D guard is what keeps "24-7" from becoming "7".
_LEADING_INDEX = re.compile(r"^\s*\d{1,3}\s*[.\-\u2013\u2014:)]\s*(?=\D)")
_MULTISPACE = re.compile(r"\s{2,}")


def clean_title(raw: str, *, drop_leading_index: bool = False) -> str:
    """Strip the usual upload cruft, conservatively.

    Only removes patterns that are junk in every context. It will not try to
    guess that "Chapter 4" is redundant -- losing a real chapter name is worse
    than leaving a tidy-ish one. For the same reason a bare quality token is
    only dropped when a separator sets it apart: "Alice - HD" loses the HD,
    "The Hobbit in 4K" keeps it.

    The passes run in a loop because each substitution eats the separator that
    the next one needs: "Alice - Audiobook - HD" only collapses fully on the
    second lap.
    """
    title = raw or ""
    for _ in range(4):
        before = title
        title = _BRACKETED.sub(" ", title)
        title = _BARE.sub(" ", title)
        title = _TRAILING_JUNK.sub("", title)
        title = _MULTISPACE.sub(" ", title).strip()
        if title == before:
            break

    if drop_leading_index:
        title = _LEADING_INDEX.sub("", title)
    title = title.replace("_", " ")
    title = _MULTISPACE.sub(" ", title).strip(" -\u2013\u2014|:,.")
    return title or raw.strip() or "Untitled"


def strip_channel_prefix(title: str, uploader: str | None) -> str:
    """Drop a leading "Channel Name - " when it just repeats the uploader."""
    if not uploader:
        return title
    pattern = re.compile(rf"^\s*{re.escape(uploader)}\s*[|\-\u2013\u2014:]\s*", re.IGNORECASE)
    return pattern.sub("", title).strip() or title


# ------------------------------------------------------------- audio passes

# EBU R128 targets. -16 LUFS is the streaming-speech convention and sits in a
# comfortable place for a bedroom speaker; -1.5 dBTP leaves headroom so the
# Toniebox's own resampling can't clip.
LOUDNESS_TARGET = "I=-16:TP=-1.5:LRA=11"


def normalize_track(path: Path, progress: Progress = _noop) -> None:
    """Even out loudness in place, single-pass loudnorm."""
    tmp = path.with_name(path.stem + ".norm.mp3")
    audio._run([
        "ffmpeg", "-nostdin", "-y", "-i", str(path),
        "-af", f"loudnorm={LOUDNESS_TARGET}",
        "-c:a", "libmp3lame", "-b:a", config.AUDIO_BITRATE,
        "-ar", config.AUDIO_SAMPLE_RATE, "-ac", "2",
        "-map_metadata", "0",
        str(tmp),
    ])
    tmp.replace(path)


def trim_track(path: Path, head_seconds: float = 0, tail_seconds: float = 0) -> None:
    """Cut a fixed amount off the front and/or back of a track, in place."""
    if head_seconds <= 0 and tail_seconds <= 0:
        return
    total = audio.duration_seconds(path)
    keep = total - head_seconds - tail_seconds
    if keep <= 1:
        raise audio.AudioError(
            f"Trimming {path.name} by {head_seconds}s + {tail_seconds}s would "
            f"leave nothing of its {audio.human_duration(total)}."
        )
    tmp = path.with_name(path.stem + ".trim.mp3")
    cmd = ["ffmpeg", "-nostdin", "-y"]
    if head_seconds > 0:
        cmd += ["-ss", str(head_seconds)]
    cmd += ["-i", str(path), "-t", str(keep),
            "-c:a", "libmp3lame", "-b:a", config.AUDIO_BITRATE,
            "-ar", config.AUDIO_SAMPLE_RATE, "-ac", "2",
            "-map_metadata", "0", str(tmp)]
    audio._run(cmd)
    tmp.replace(path)


# ----------------------------------------------------------------- the forge

def run(
    slug: str,
    *,
    operation_id: str,
    normalize: bool = True,
    clean_titles: bool = True,
    trim_head: float = 0,
    trim_tail: float = 0,
    split_oversized: bool = True,
    progress: Progress = _noop,
) -> dict[str, Any]:
    with library.collection_lease():
        library.recover_collection_publications()
        completed = library.completed_forge(slug)
        if completed:
            return completed
        stage = library.create_replacement_stage(slug, operation_id)
        try:
            _run_at_path(
                stage,
                normalize=normalize,
                clean_titles=clean_titles,
                trim_head=trim_head,
                trim_tail=trim_tail,
                split_oversized=split_oversized,
                progress=progress,
            )
            return library.publish_replacement(slug, stage, operation_id)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise


def retrim(
    slug: str,
    *,
    operation_id: str,
    trim_head: float = 0,
    trim_tail: float = 0,
    progress: Progress = _noop,
) -> dict[str, Any]:
    """Cut more off every track of a finished collection, all or nothing.

    The cut is added to the trim the collection already records. Publication
    stamps the operation id, so a retry after a crash returns instead of
    cutting the same seconds twice.
    """
    with library.collection_lease():
        library.recover_collection_publications()
        manifest = library.get(slug)
        if not manifest:
            raise RuntimeError(f"No collection named {slug}.")
        if manifest.get("forge_operation_id") == operation_id:
            return manifest
        if manifest.get("stage") != "forged":
            raise RuntimeError("Finish preparation before trimming this collection.")
        stage = library.create_replacement_stage(slug, operation_id)
        try:
            tracks = manifest["tracks"]
            for index, track in enumerate(tracks, start=1):
                progress(
                    f"Trimming {index}/{len(tracks)}: {track['title']}",
                    audio.step_percent(index - 1, len(tracks)),
                )
                trim_track(stage / track["name"], trim_head, trim_tail)
            progress("Re-probing")
            library.get_at_path(stage, refresh=True)
            state = dict(manifest.get("forge") or {})
            state["trim_head"] = float(state.get("trim_head") or 0) + trim_head
            state["trim_tail"] = float(state.get("trim_tail") or 0) + trim_tail
            library.set_forge_state_at_path(stage, state)
            return library.publish_replacement(slug, stage, operation_id)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise


def remove_ads(slug: str, *, operation_id: str, progress: Progress = _noop) -> dict[str, Any]:
    """Cut from each chapter what a fresh download of its episode lacks.

    Hosts stitch different ads into every download, so audio the fresh copy
    does not have is an ad. Only the library side is ever cut, which means an
    ad that only the fresh copy has changes nothing. Chapters whose episode
    has left the feed, whose download fails, or whose fresh copy cannot be
    decoded or lined up are listed as unchecked.
    Publication stamps the operation id, so a retry returns instead of
    cutting again. The downloads happen before the library lock is taken,
    so they never stall the rest of the library; everything is checked
    again once the lock is held.
    """
    # A tmp* name lets the startup sweep remove it after a hard stop.
    scratch = Path(tempfile.mkdtemp(prefix="tmp-remove-ads-", dir=tenant.work_dir()))
    try:
        manifest = _remove_ads_target(slug, operation_id)
        if manifest.get("forge_operation_id") == operation_id:
            return manifest
        progress("Reading the feed")
        feed = podcast.read_feed(manifest["feed_url"])
        needed: dict[str, podcast.Episode] = {}
        for track in manifest["tracks"]:
            episode = podcast.episode_for_track(feed, track["name"])
            if episode is not None:
                needed.setdefault(episode.guid, episode)
        fresh: dict[str, Path] = {}
        with podcast.http_client(timeout=300.0) as client:
            for index, episode in enumerate(needed.values(), start=1):
                progress(
                    f"Downloading {index}/{len(needed)}: {episode.title}",
                    audio.step_percent(index - 1, len(needed)),
                )
                target = scratch / f"{index - 1:03d}{podcast._extension(episode.url)}"
                try:
                    ingest.stream_download(client, episode.url, target)
                    fresh[episode.guid] = target
                except httpx.HTTPError:
                    pass
        with library.collection_lease():
            library.recover_collection_publications()
            manifest = _remove_ads_target(slug, operation_id)
            if manifest.get("forge_operation_id") == operation_id:
                return manifest
            stage = library.create_replacement_stage(slug, operation_id)
            try:
                return _cut_ads_at_stage(slug, stage, manifest, feed, fresh, operation_id, progress)
            except BaseException:
                shutil.rmtree(stage, ignore_errors=True)
                raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _remove_ads_target(slug: str, operation_id: str) -> dict[str, Any]:
    """The collection to remove ads from, refused unless it can have them."""
    manifest = library.get(slug)
    if not manifest:
        raise RuntimeError(f"No collection named {slug}.")
    if manifest.get("forge_operation_id") == operation_id:
        return manifest
    if manifest.get("stage") != "forged":
        raise RuntimeError("Finish preparation before removing ads.")
    if manifest.get("source") != "podcast" or not manifest.get("feed_url"):
        raise RuntimeError("Only podcast collections can have ads removed.")
    return manifest


def _cut_ads_at_stage(slug: str, stage: Path, manifest: dict[str, Any], feed: podcast.Feed,
                      fresh: dict[str, Path], operation_id: str, progress: Progress) -> dict[str, Any]:
    """Cut each staged track against its downloaded episode and publish."""
    tracks = manifest["tracks"]
    unchecked: list[str] = []
    cut_seconds = 0.0
    changed = 0
    for index, track in enumerate(tracks, start=1):
        title = track.get("title") or track["name"]
        progress(
            f"Checking {index}/{len(tracks)}: {title}",
            audio.step_percent(index - 1, len(tracks)),
        )
        episode = podcast.episode_for_track(feed, track["name"])
        source = fresh.get(episode.guid) if episode is not None else None
        if source is None:
            unchecked.append(title)
            continue
        try:
            finding = adcut.find_extra(stage / track["name"], source)
        except audio.AudioError:
            unchecked.append(title)
            continue
        if finding.matched_fraction < adcut.MIN_MATCHED:
            unchecked.append(title)
            continue
        if finding.cuts:
            adcut.cut(stage / track["name"], finding.cuts)
            cut_seconds += sum(end - start for start, end in finding.cuts)
            changed += 1
    progress("Re-probing")
    library.get_at_path(stage, refresh=True)
    state = dict(manifest.get("forge") or {})
    state["ads_cut_seconds"] = round(float(state.get("ads_cut_seconds") or 0) + cut_seconds, 1)
    state["ads_last"] = {
        "checked_at": time.time(),
        "cut_seconds": round(cut_seconds, 1),
        "chapters_changed": changed,
        "unchecked": unchecked,
    }
    library.set_forge_state_at_path(stage, state)
    return library.publish_replacement(slug, stage, operation_id)


def run_collection_stage(
    stage_identity: str,
    *,
    normalize: bool = True,
    clean_titles: bool = True,
    trim_head: float = 0,
    trim_tail: float = 0,
    split_oversized: bool = True,
    progress: Progress = _noop,
) -> dict[str, Any]:
    """Forge immutable extracted staging and publish only complete output."""
    with library.collection_lease():
        published = library.find_published_stage(stage_identity)
        if published:
            return published
        forge_identity = f"prepare-{stage_identity}"
        stage = library.create_forge_stage_from_collection_stage(stage_identity, forge_identity)
        try:
            _run_at_path(
                stage,
                normalize=normalize,
                clean_titles=clean_titles,
                trim_head=trim_head,
                trim_tail=trim_tail,
                split_oversized=split_oversized,
                progress=progress,
            )
            return library.publish_forged_collection_stage(
                stage_identity,
                stage,
                forge_identity,
            )
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise


def _run_at_path(
    path: Path,
    *,
    normalize: bool,
    clean_titles: bool,
    trim_head: float,
    trim_tail: float,
    split_oversized: bool,
    progress: Progress,
) -> dict[str, Any]:
    manifest = library.get_at_path(path, refresh=True)
    if not manifest:
        raise RuntimeError("The Forge input collection is missing.")

    tracks = manifest["tracks"]
    total = len(tracks)

    if trim_head or trim_tail:
        for index, track in enumerate(tracks, start=1):
            progress(
                f"Trimming {index}/{total}: {track['title']}",
                audio.step_percent(index - 1, total),
            )
            trim_track(path / track["name"], trim_head, trim_tail)

    if normalize:
        for index, track in enumerate(tracks, start=1):
            progress(
                f"Levelling {index}/{total}: {track['title']}",
                audio.step_percent(index - 1, total),
            )
            normalize_track(path / track["name"])

    if clean_titles:
        progress("Cleaning titles")
        uploader = manifest.get("uploader")
        for track in tracks:
            cleaned = clean_title(track.get("title") or Path(track["name"]).stem)
            cleaned = strip_channel_prefix(cleaned, uploader)
            library.rename_track_at_path(path, track["name"], cleaned)

    manifest = library.get_at_path(path, refresh=True)

    if split_oversized:
        limit = config.usable_limit()
        over = [t for t in manifest["tracks"] if t.get("seconds", 0) > limit]
        for track in over:
            progress(f"Splitting {track['title']}")
            src = path / track["name"]
            parts = audio.split(src, path, limit, stem=Path(track["name"]).stem)
            if parts and parts[0] != src:
                src.unlink()
                library.replace_track_at_path(path, track["name"], [p.name for p in parts])

    progress("Re-probing")
    library.get_at_path(path, refresh=True)
    return library.set_forge_state_at_path(path, {
        "normalized": normalize,
        "titles_cleaned": clean_titles,
        "trim_head": trim_head,
        "trim_tail": trim_tail,
        "split": split_oversized,
    })
