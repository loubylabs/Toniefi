"""Peeking at a playlist, and downloading only the entries you picked."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import audio, config, db, ingest, main, prepare, tenant


@pytest.fixture
def flat_playlist(monkeypatch):
    """Answer yt-dlp's flat-playlist probe with a canned payload."""
    recorded: list[list[str]] = []

    def install(payload: dict, returncode: int = 0, stderr: str = "") -> list[list[str]]:
        def run(command, **kwargs):
            recorded.append(list(command))
            return SimpleNamespace(returncode=returncode, stdout=json.dumps(payload), stderr=stderr)

        monkeypatch.setattr(ingest.shutil, "which", lambda name: "/usr/bin/yt-dlp")
        monkeypatch.setattr(ingest.subprocess, "run", run)
        return recorded

    return install


def test_playlist_preview_numbers_every_entry_from_one(flat_playlist):
    flat_playlist({
        "_type": "playlist",
        "title": "How Search Works",
        "entries": [
            {"id": "aaa", "title": "First", "duration": 61},
            {"id": "bbb", "title": "Second", "duration": 122.5},
        ],
    })

    preview = ingest.playlist_preview("https://www.youtube.com/playlist?list=PL1")

    assert preview["title"] == "How Search Works"
    assert preview["entries"] == [
        {"index": 1, "id": "aaa", "title": "First", "available": True},
        {"index": 2, "id": "bbb", "title": "Second", "available": True},
    ]


def test_playlist_preview_keeps_the_number_of_an_unavailable_entry(flat_playlist):
    flat_playlist({
        "_type": "playlist",
        "title": "Mixed",
        "entries": [
            {"id": "aaa", "title": "First", "duration": 10},
            None,
            {"id": "ccc", "title": "Third", "duration": 30},
        ],
    })

    entries = ingest.playlist_preview("https://www.youtube.com/playlist?list=PL1")["entries"]

    assert [entry["index"] for entry in entries] == [1, 2, 3]
    assert [entry["available"] for entry in entries] == [True, False, True]


def test_playlist_preview_of_a_single_video_has_no_entries(flat_playlist):
    flat_playlist({"_type": "video", "id": "aaa", "title": "Just One"})

    preview = ingest.playlist_preview("https://www.youtube.com/watch?v=aaa")

    assert preview["entries"] == []


def test_playlist_preview_reports_what_yt_dlp_complained_about(flat_playlist):
    flat_playlist({}, returncode=1, stderr="ERROR: playlist does not exist")

    with pytest.raises(RuntimeError, match="playlist does not exist"):
        ingest.playlist_preview("https://www.youtube.com/playlist?list=nope")


@pytest.fixture
def isolated_library(monkeypatch, tmp_path):
    db.close_thread_connections()
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "library")
    monkeypatch.setattr(config, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    tenant.ensure_dirs()
    db.init()
    monkeypatch.setattr(audio, "duration_seconds", lambda path: 10)
    yield
    db.close_thread_connections()


@pytest.fixture
def fake_download(monkeypatch):
    """Stand in for yt-dlp, recording its command and laying down its output."""
    recorded: list[list[str]] = []

    def install(videos, chapters=(), info=None, returncode=0, stderr=""):
        def run(command, **kwargs):
            recorded.append(list(command))
            root = Path(command[command.index("-o") + 1]).parent
            for name in videos:
                (root / name).write_bytes(name.encode())
            if chapters:
                chapter_root = Path(command[command.index("-o", command.index("-o") + 1) + 1]
                                    .split(":", 1)[1]).parent
                chapter_root.mkdir(parents=True, exist_ok=True)
                for name in chapters:
                    (chapter_root / name).write_bytes(name.encode())
            (root / "video.info.json").write_text(json.dumps(info or {}), encoding="utf-8")
            return SimpleNamespace(returncode=returncode, stdout="", stderr=stderr)

        monkeypatch.setattr(ingest.shutil, "which", lambda name: "/usr/bin/yt-dlp")
        monkeypatch.setattr(ingest.subprocess, "run", run)
        return recorded

    return install


REFUSED = "ERROR: unable to download video data: HTTP Error 403: Forbidden\n"


@pytest.fixture
def yt_dlp_answers(monkeypatch):
    """Answer each yt-dlp run with the next stderr in the list; an empty one leaves audio."""
    commands: list[list[str]] = []
    timeouts: list[float] = []

    def install(*answers: str):
        queue = list(answers)

        def run(command, **kwargs):
            commands.append(list(command))
            timeouts.append(kwargs["timeout"])
            stderr = queue.pop(0)
            if not stderr:
                (Path(command[command.index("-o") + 1]).parent / "000-Only.mp3").write_bytes(b"audio")
            return SimpleNamespace(returncode=1 if stderr else 0, stdout="", stderr=stderr)

        monkeypatch.setattr(ingest.shutil, "which", lambda name: "/usr/bin/yt-dlp")
        monkeypatch.setattr(ingest.subprocess, "run", run)
        return SimpleNamespace(commands=commands, timeouts=timeouts)

    return install


def import_one_video(stage_id: str):
    return ingest.import_url(
        "https://www.youtube.com/watch?v=aaa", stage_id=stage_id, use_chapters=False)


def test_a_download_the_site_refuses_at_random_is_tried_again(isolated_library, yt_dlp_answers):
    runs = yt_dlp_answers(REFUSED, REFUSED, "")

    result = import_one_video("url-refused-twice")

    assert len(result["tracks"]) == 1
    assert result["skipped"] == []
    assert runs.commands == [runs.commands[0]] * 3


def test_a_download_refused_three_times_fails_with_the_refusal(isolated_library, yt_dlp_answers):
    runs = yt_dlp_answers(REFUSED, REFUSED, REFUSED)

    with pytest.raises(RuntimeError, match="HTTP Error 403: Forbidden"):
        import_one_video("url-refused-always")

    assert len(runs.commands) == 3


def test_a_failure_that_another_try_cannot_fix_is_not_repeated(isolated_library, yt_dlp_answers):
    runs = yt_dlp_answers("ERROR: [youtube] aaa: Private video\n")

    with pytest.raises(RuntimeError, match="Private video"):
        import_one_video("url-private")

    assert len(runs.commands) == 1


def test_every_try_shares_one_time_limit(isolated_library, yt_dlp_answers, monkeypatch):
    runs = yt_dlp_answers(REFUSED, "")
    clock = iter([0.0, 800.0])
    monkeypatch.setattr(ingest.time, "monotonic", lambda: next(clock))

    import_one_video("url-time-limit")

    assert runs.timeouts == [10800, 10000.0]


def test_a_video_link_that_also_names_a_playlist_downloads_only_that_video(
    isolated_library, fake_download,
):
    recorded = fake_download(["000-Only.mp3"])

    ingest.import_url(
        "https://www.youtube.com/watch?v=aaa&list=PL1",
        stage_id="url-single",
        use_chapters=False,
    )

    command = recorded[0]
    assert "--no-playlist" in command
    assert "--yes-playlist" not in command


def test_picked_playlist_numbers_reach_yt_dlp(isolated_library, fake_download):
    recorded = fake_download(["001-One.mp3", "003-Three.mp3"])

    ingest.import_url(
        "https://www.youtube.com/watch?v=aaa&list=PL1",
        stage_id="url-picked",
        use_chapters=False,
        playlist_items=[1, 3, 4, 5],
    )

    command = recorded[0]
    assert "--yes-playlist" in command
    assert "--no-playlist" not in command
    assert command[command.index("--playlist-items") + 1] == "1,3:5"


def test_a_playlist_keeps_videos_that_have_no_chapters(isolated_library, fake_download):
    fake_download(
        ["001-Video One.mp3", "002-Video Two.mp3"],
        chapters=["001-001-Opening.mp3", "001-002-Middle.mp3"],
        info={"title": "Video One", "playlist_title": "Story Time"},
    )

    result = ingest.import_url(
        "https://www.youtube.com/playlist?list=PL1",
        stage_id="url-mixed",
        playlist_items=[1, 2],
    )

    assert [track["title"] for track in result["tracks"]] == ["Opening", "Middle", "Video Two"]


def test_chapter_files_are_named_with_their_video_number(isolated_library, fake_download):
    recorded = fake_download(["001-Video One.mp3"])

    ingest.import_url("https://www.youtube.com/playlist?list=PL1", stage_id="url-template")

    template = next(part for part in recorded[0] if part.startswith("chapter:"))
    assert "%(playlist_index" in template


def test_a_playlist_is_named_after_the_playlist_not_its_first_video(isolated_library, fake_download):
    fake_download(
        ["001-Video One.mp3", "002-Video Two.mp3"],
        info={"title": "Video One", "playlist_title": "Story Time"},
    )

    result = ingest.import_url(
        "https://www.youtube.com/playlist?list=PL1",
        stage_id="url-named",
        playlist_items=[1, 2],
    )

    assert result["title"] == "Story Time"


PRIVATE_VIDEO_STDERR = (
    "ERROR: [youtube] ZZcYUQhk4R0: Private video. If the owner of this video has granted you "
    "access, please sign in. Use --cookies-from-browser or --cookies for the authentication. "
    "See https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp for how to "
    "manually pass cookies. Also see https://github.com/yt-dlp/yt-dlp/wiki/Extractors"
    "#exporting-youtube-cookies for tips on effectively exporting YouTube cookies\n"
    "ERROR: [youtube] LsAZZyiOKMM: Private video. If the owner of this video has granted you "
    "access, please sign in. Use --cookies-from-browser or --cookies for the authentication.\n"
)


def test_the_download_asks_yt_dlp_to_step_over_entries_it_cannot_fetch(
    isolated_library, fake_download,
):
    recorded = fake_download(["001-One.mp3"])

    ingest.import_url(
        "https://www.youtube.com/playlist?list=PL1",
        stage_id="url-ignore-errors",
        use_chapters=False,
        playlist_items=[1],
    )

    assert "--ignore-errors" in recorded[0]


def test_a_private_video_does_not_fail_the_rest_of_the_playlist(isolated_library, fake_download):
    """yt-dlp still exits non-zero after skipping one, so the audio decides."""
    fake_download(
        ["001-Video One.mp3", "003-Video Three.mp3"],
        info={"playlist_title": "Story Time"},
        returncode=1,
        stderr=PRIVATE_VIDEO_STDERR,
    )

    result = ingest.import_url(
        "https://www.youtube.com/playlist?list=PL1",
        stage_id="url-private-entry",
        use_chapters=False,
        playlist_items=[1, 2, 3],
    )

    assert [track["title"] for track in result["tracks"]] == ["Video One", "Video Three"]


def test_the_skipped_entries_are_recorded_on_the_collection(isolated_library, fake_download):
    fake_download(
        ["001-Video One.mp3"],
        returncode=1,
        stderr=PRIVATE_VIDEO_STDERR,
    )

    result = ingest.import_url(
        "https://www.youtube.com/playlist?list=PL1",
        stage_id="url-skipped-record",
        use_chapters=False,
        playlist_items=[1, 2, 3],
    )

    assert result["skipped"] == [
        "ERROR: [youtube] ZZcYUQhk4R0: Private video.",
        "ERROR: [youtube] LsAZZyiOKMM: Private video.",
    ]


def test_a_download_that_skipped_nothing_records_nothing(isolated_library, fake_download):
    fake_download(["001-Video One.mp3"])

    result = ingest.import_url(
        "https://www.youtube.com/playlist?list=PL1",
        stage_id="url-nothing-skipped",
        use_chapters=False,
        playlist_items=[1],
    )

    assert result.get("skipped") == []


def test_a_download_that_produced_no_audio_still_fails(isolated_library, fake_download):
    fake_download([], returncode=1, stderr=PRIVATE_VIDEO_STDERR)

    with pytest.raises(RuntimeError) as failure:
        ingest.import_url(
            "https://www.youtube.com/playlist?list=PL1",
            stage_id="url-all-private",
            use_chapters=False,
            playlist_items=[1, 2],
        )

    message = str(failure.value)
    assert "Private video." in message
    assert "cookies" not in message


def test_the_preview_uses_the_playlist_it_got_even_when_yt_dlp_exits_unhappy(flat_playlist):
    """One refused entry must not blank the picker for the other ninety-nine."""
    flat_playlist(
        {
            "_type": "playlist",
            "title": "Mixed",
            "entries": [{"id": "aaa", "title": "First", "duration": 10}],
        },
        returncode=1,
        stderr=PRIVATE_VIDEO_STDERR,
    )

    preview = ingest.playlist_preview("https://www.youtube.com/playlist?list=PL1")

    assert preview["title"] == "Mixed"
    assert [entry["id"] for entry in preview["entries"]] == ["aaa"]


@pytest.fixture
def client() -> TestClient:
    return TestClient(main.app)


def test_preview_route_lists_the_playlist(client, flat_playlist):
    flat_playlist({
        "_type": "playlist",
        "title": "How Search Works",
        "entries": [{"id": "aaa", "title": "First", "duration": 61}],
    })

    response = client.post("/api/playlist/preview", json={"url": "https://www.youtube.com/playlist?list=PL1"})

    assert response.status_code == 200
    assert response.json() == {
        "title": "How Search Works",
        "entries": [{"index": 1, "id": "aaa", "title": "First", "available": True}],
    }


def test_preview_route_refuses_a_url_that_is_not_http(client):
    response = client.post("/api/playlist/preview", json={"url": "file:///etc/passwd"})

    assert response.status_code == 400


def test_preview_route_passes_on_what_yt_dlp_complained_about(client, flat_playlist):
    flat_playlist({}, returncode=1, stderr="ERROR: playlist does not exist")

    response = client.post("/api/playlist/preview", json={"url": "https://www.youtube.com/playlist?list=nope"})

    assert response.status_code == 502
    assert "playlist does not exist" in response.json()["detail"]


def test_prepare_carries_the_picked_numbers_into_the_job(client, monkeypatch):
    payloads = []
    monkeypatch.setattr(main.jobs, "enqueue_many",
                        lambda entries: payloads.extend(entry[2] for entry in entries) or ["job-1"])

    response = client.post("/api/prepare", json={
        "sources": [{"url": "https://www.youtube.com/playlist?list=PL1", "playlist_items": [1, 3]}],
    })

    assert response.status_code == 200
    assert payloads[0]["playlist_items"] == [1, 3]


def test_prepare_run_forwards_the_picked_numbers_to_the_download(monkeypatch):
    seen = {}
    monkeypatch.setattr(prepare.ingest, "import_url",
                        lambda url, **kw: seen.update(kw) or {"slug": "alice"})
    monkeypatch.setattr(prepare.forge, "run_collection_stage", lambda stage_id, **kw: {"slug": "alice"})
    monkeypatch.setattr(prepare.library, "find_published_stage", lambda stage_id: None)
    monkeypatch.setattr(prepare.library, "collection_stage", lambda stage_id: None)

    prepare.run(
        {"url": "https://www.youtube.com/playlist?list=PL1", "playlist_items": [2, 4], "stage_id": "url-x"},
        progress=lambda message, percent=None: None,
        checkpoint=lambda payload: None,
    )

    assert seen["playlist_items"] == [2, 4]


def test_an_explicit_pick_of_nothing_is_refused_rather_than_downloading_everything(client, monkeypatch):
    """The one case that used to bring the whole playlist in.

    Unticking every entry sent an empty list, which read exactly like a source
    nobody had picked from, so the download fell back to letting the link speak
    for itself. A bare playlist link ignores --no-playlist, so "none of them"
    arrived as "all of them".
    """
    payloads = []
    monkeypatch.setattr(main.jobs, "enqueue_many",
                        lambda entries: payloads.extend(entries) or ["job-1"])

    response = client.post("/api/prepare", json={
        "sources": [{"url": "https://www.youtube.com/playlist?list=PL1", "playlist_items": []}],
    })

    assert response.status_code == 400
    assert "at least one video" in response.json()["detail"]
    assert payloads == []


def test_an_entry_number_below_one_is_refused(client, monkeypatch):
    """Entry numbers are the ones the preview showed, and they start at 1."""
    payloads = []
    monkeypatch.setattr(main.jobs, "enqueue_many",
                        lambda entries: payloads.extend(entries) or ["job-1"])

    response = client.post("/api/prepare", json={
        "sources": [{"url": "https://www.youtube.com/playlist?list=PL1", "playlist_items": [0, 2]}],
    })

    assert response.status_code == 400
    assert payloads == []


def test_a_source_nobody_picked_from_carries_no_pick_at_all(client, monkeypatch):
    """No pick is a different value from an empty pick, all the way down."""
    payloads = []
    monkeypatch.setattr(main.jobs, "enqueue_many",
                        lambda entries: payloads.extend(entry[2] for entry in entries) or ["job-1"])

    response = client.post("/api/prepare", json={
        "sources": [{"url": "https://www.youtube.com/playlist?list=PL1"}],
    })

    assert response.status_code == 200
    assert payloads[0]["playlist_items"] is None


def test_an_empty_pick_never_reaches_yt_dlp_as_the_whole_playlist(isolated_library, fake_download):
    """The download refuses the contradiction too, rather than trusting its caller."""
    recorded = fake_download(["000-Only.mp3"])

    with pytest.raises(ValueError, match="at least one"):
        ingest.import_url(
            "https://www.youtube.com/playlist?list=PL1",
            stage_id="url-empty-pick",
            use_chapters=False,
            playlist_items=[],
        )

    assert recorded == []
