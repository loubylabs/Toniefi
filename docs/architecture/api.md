# HTTP API

Every endpoint speaks JSON unless noted. In a home install every endpoint is unauthenticated:
TonieFi has no application-level access control there, so treat network reachability as the only
gate and do not expose it. In [multi-user mode](../operations/multi-user.md) an identity proxy
signs every request, and the API adds the responses described under
[Multi-user responses](#multi-user-responses).

## Route map

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/status` | Version, build, paths, capacity, tool availability, credential source, signed-in user and storage |
| `POST` | `/api/settings/credentials` | Save a myTonies credential pair locally |
| `DELETE` | `/api/settings/credentials` | Remove locally saved credentials (idempotent) |
| `POST` | `/api/settings/test` | Test the active credentials against the Tonie Cloud |
| `GET` | `/api/settings/forge-defaults` | Read the complete saved Forge profile |
| `PUT` | `/api/settings/forge-defaults` | Replace the complete saved Forge profile |
| `POST` | `/api/prepare` | Queue one preparation job per source URL |
| `POST` | `/api/playlist/preview` | List a playlist's entries, a podcast's episodes or a Spotify list's songs without downloading audio |
| `GET` | `/api/librivox/search` | Search LibriVox (`q`, optional `limit`) |
| `POST` | `/api/librivox/import` | Queue a LibriVox book |
| `POST` | `/api/uploads/prepare` | Stage uploaded files as one collection and queue it |
| `POST` | `/api/forge` | Migration path for a legacy `extracted` collection |
| `GET` | `/api/collections` | Every local collection |
| `GET` | `/api/collections/{slug}` | One collection (`refresh=true` rescans it) |
| `PATCH` | `/api/collections/{slug}` | Rename a collection |
| `DELETE` | `/api/collections/{slug}` | Delete a collection and its audio files |
| `POST` | `/api/collections/{slug}/reorder` | Reorder tracks |
| `POST` | `/api/collections/{slug}/trim` | Cut seconds off every track of a finished collection |
| `POST` | `/api/collections/{slug}/remove-ads` | Cut ads from a finished podcast collection |
| `POST` | `/api/collections/{slug}/stars` | Star or unstar chapters of a finished collection (`{names, starred}`) |
| `PATCH` | `/api/collections/{slug}/tracks/{name}` | Rename one track |
| `DELETE` | `/api/collections/{slug}/tracks/{name}` | Delete one track |
| `GET` | `/api/collections/{slug}/cover` | Cover image |
| `GET` | `/api/collections/{slug}/tracks/{name}/audio` | Stream one track |
| `GET` | `/api/collections/{slug}/download` | Whole collection as a streamed zip |
| `GET` | `/api/tonies` | Creative Tonies with their current chapters |
| `POST` | `/api/push/batch` | Queue one confirmed send batch |
| `PUT` | `/api/tonies/{household}/{tonie}/chapters` | Canonical whole-list chapter write |
| `PATCH` | `/api/tonies/{household}/{tonie}` | Rename one Creative Tonie |
| `GET` | `/api/tonies/{household}/{tonie}/versions` | Chapter lists TonieFi has seen on one Tonie, newest first |
| `GET` | `/api/jobs` | Active and recent jobs (default 40) |
| `GET` | `/api/jobs/history` | Job history (default 40) |
| `GET` | `/api/jobs/{id}` | One job |
| `POST` | `/api/jobs/{id}/retry` | Retry one eligible failed job |
| `GET` | `/healthz` | Liveness |

## Application status

`GET /api/status` includes `build`, the seven-character label for the deployed Git commit, and
`build_url`, the GitHub commit page for it. Source checkouts with no injected commit report
`development` for `build` and `null` for `build_url`. The app has no separate version number.

Four fields differ between the two modes:

| Field | Home | Multi-user |
|---|---|---|
| `user` | `null` | `{"email": "..."}` |
| `logout_url` | `null` | `TONIEFI_LOGOUT_URL`, or `null` when it is unset |
| `storage` | `null` | `{"used_bytes", "quota_bytes"}`; `quota_bytes` is `null` when there is no cap |
| `library_dir`, `upload_stage_dir` | the configured paths | `null`: server paths are not shown to users |

`storage.used_bytes` is the size of the user's library folder plus their upload staging folder. The
status reuses a measurement for up to 10 seconds; the `413` gates always measure fresh.

## Multi-user responses

These apply only in multi-user mode. Home mode never returns them.

| Status | Body `detail` | When |
|---|---|---|
| `401` | `Sign in required.` | The token header is missing, repeated, unsigned by a known key, expired, for the wrong issuer or audience, or has no `email`. Any route can answer it, including `/static`. The front end shows one "Your session ended." page for it. |
| `403` | `Cross-site request refused.` | A request other than `GET`, `HEAD` or `OPTIONS` carries an `Origin` header that is not exactly `TONIEFI_PUBLIC_ORIGIN`. |
| `411` | `Upload size is required.` | `POST /api/uploads/prepare` with a storage cap set and no usable `Content-Length`. |
| `413` | `Your library is full (<used> of <cap>). Delete a story to make room.` | The user is at or over their cap, and the request would start work that adds audio. |
| `500` | `Your library could not be opened. Try again later.` | The signed-in user's folders, database or recovery failed to prepare (a corrupt database, say). Only that user is affected; the next request tries again. |

`GET` and `HEAD` `/healthz` answer without a token. A WebSocket connection is refused; the app has
none.

The `413` gate covers `POST /api/prepare`, `/api/librivox/import`, `/api/uploads/prepare`,
`/api/forge`, `/api/collections/{slug}/trim`, `/api/collections/{slug}/remove-ads`, and
`POST /api/jobs/{id}/retry` for every job kind except a send. Sending to a Tonie, playing,
downloading, renaming, starring and deleting are never refused for size. An upload is refused
before its body is read: the proxy-facing middleware compares the usage plus the declared
`Content-Length` with the cap, so a refused upload costs no disk. The worker checks the cap again
before each queued job except a send starts; a job whose user is at the cap fails with the same
message as its `error` and does not run. A running job is never stopped for passing the cap, so a
user can pass it only by what their already-running jobs add, at most
`max(1, WORKER_THREADS - 1)` jobs. Sizes in the message use base 1024
with units B, KB, MB, GB and TB, one decimal below 10 and none from 10 up (`2.0 KB`, `3.2 GB`,
`20 GB`).

## Saved Forge defaults

`GET /api/settings/forge-defaults` returns the complete local profile that prefills URL, LibriVox,
and upload preparation. The profile remains editable for each batch and never enforces chapter
behavior. When no profile has been saved, `GET` returns the built-in profile. `PUT` requires every
field, uses strict booleans and finite nonnegative trim values, then replaces the whole profile as
one SQLite setting.

The browser saves each complete edit automatically. Its application-owned coordinator keeps those
saves ordered across Desk navigation and uses unload-safe delivery.

An existing profile that is unreadable or fails validation returns an explicit server error.
Editing any Forge control later writes a complete valid profile and repairs that stored value.

```json
{
  "use_chapters": false,
  "normalize": true,
  "clean_titles": true,
  "trim_head": 0,
  "trim_tail": 0,
  "split_oversized": true
}
```

## Prepare several source URLs

`POST /api/prepare` creates one independent preparation job per source and returns every job ID in
source order.

```bash
curl -s -X POST http://127.0.0.1:8080/api/prepare \
  -H 'content-type: application/json' \
  -d '{
    "sources": [
      {"url": "https://www.youtube.com/watch?v=FIRST"},
      {"url": "https://www.youtube.com/playlist?list=SECOND", "playlist_items": [1, 3, 4, 5]}
    ],
    "options": {
      "use_chapters": true,
      "normalize": true,
      "clean_titles": true,
      "trim_head": 0,
      "trim_tail": 0,
      "split_oversized": true
    }
  }' | python3 -m json.tool
```

```json
{
  "jobs": [
    {"id": 42, "url": "https://www.youtube.com/watch?v=FIRST"},
    {"id": 43, "url": "https://www.youtube.com/playlist?list=SECOND"}
  ]
}
```

A batch holds at most 50 sources. Whitespace is trimmed, duplicates and unsupported schemes are
rejected, and source order is preserved.

`playlist_items` is optional. It names the playlist entries to download, numbered from 1 in
playlist order. Omit it, or send `null`, to let the link decide. A list is a pick, so it is
rejected when it is empty and when any number in it is below 1.

`kind` is optional and only ever `"podcast"`. The Desk sends it when the preview said the link is
a podcast, which is how a raw RSS feed URL reaches the podcast import. Spotify show and episode
links and Apple Podcasts links are recognized without it. Any other `kind` is rejected with 422.
A Spotify playlist, album or song link (`open.spotify.com/playlist/<id>`, `/album/<id>` or
`/track/<id>`, with an optional `intl-xx` and `embed` segment and any `?si=` query) is a music
source. It is known by its shape, so it never carries `kind`. A Spotify artist link is rejected
with 400: "Paste a Spotify playlist, album or song link. Artist pages are not supported."

A music source picks with `track_ids`, the `id` of each picked preview entry (the song's
`spotify:track:<id>` uri), and never with `playlist_items` or `episode_ids`, which are rejected
with 400 there. Ids survive a playlist that gains or drops a song, where positions would shift.
Picked songs download in list order; ids no longer in the list are counted in the collection's
`skipped` list. An empty list is rejected with 400, and so is `track_ids` on any source that is not
a music link. Omit it, or send `null`, to import every available song. The collection's manifest
`source` is `"music"`, and the job kind stays `prepare_url`.

A podcast source picks with `episode_ids`, the `id` of each picked preview entry, and never with
`playlist_items`, which is rejected with 400 there. Ids survive a feed that gains or drops an
episode, where positions would shift. Picked episodes download oldest first; ids no longer in the
feed are counted in the collection's `skipped` list. An empty list is rejected with 400, and so is
`episode_ids` on any source that is not a podcast. Omit it, or send `null`, to import what the
link means: the one episode a Spotify episode link names when its title is still in the feed, and
every episode otherwise.

`POST /api/playlist/preview` with `{"url": "..."}` returns those numbers alongside each entry
title, without downloading audio. A podcast answers in the same shape with two extra keys, and
each entry's `id` is the episode's guid:

```json
{
  "title": "Moonbeam Bedtime Tales",
  "entries": [{"index": 1, "id": "ep-1", "title": "The Owl Who Lost Her Hat", "available": true}],
  "kind": "podcast",
  "preselect": [1]
}
```

Podcast episodes are numbered oldest first. `preselect` names the episodes to tick: all of them
for a show link, or the one episode a Spotify episode link names. A link without a `list` query
parameter is read as an RSS feed before yt-dlp sees it; when neither can read it, yt-dlp's error
is returned with 502. YouTube previews carry neither extra key.

A Spotify music link answers in the same shape with `"kind": "music"` and no `preselect`, so every
available song starts ticked. Each entry's `id` is the song's uri, its `title` is
`"<song> - <artists>"` with ` (explicit)` appended for an explicit song, and `available` is
Spotify's `isPlayable`. `notice` is present only when a playlist reached Spotify's 100-song limit.
An unreadable Spotify page is 502, and an artist link is 400.

```json
{
  "title": "Car Songs",
  "entries": [{"index": 1, "id": "spotify:track:abc", "title": "Baby Beluga - Raffi", "available": true}],
  "kind": "music",
  "notice": "Spotify lists only the first 100 songs of a playlist. Songs after that are not shown."
}
```

The song list comes from Spotify's public embed page, so only public lists work. The audio is not
Spotify's: each song is found with a YouTube search and accepted only when its length is within 30
seconds of Spotify's. A song with no close match, one whose search fails or times out, or one that
fails to download, is left out and named in the collection's `skipped` list with the reason. A
failed search is never reported as no close match.

## Upload one collection from several files

Send every selected file under the repeated `files` field. The server stages the whole collection
and creates one persisted preparation job.

```bash
curl -s -X POST http://127.0.0.1:8080/api/uploads/prepare \
  -F 'files=@chapter-01.mp3' \
  -F 'files=@chapter-02.mp3' \
  -F 'title=Peter Pan' \
  -F 'options={"use_chapters":true,"normalize":true,"clean_titles":true,"trim_head":0,"trim_tail":0,"split_oversized":true}'
```

One upload collection can hold up to 500 files and 20 GiB of staged audio. Incoming files stream to
`UPLOAD_STAGE_DIR`, which defaults to persistent storage under `DATA_DIR`. Expired owned upload
stages are cleaned after 24 hours. `/work` is reserved for disposable downloads and transcodes
on host storage.

## Send a confirmed batch

`POST /api/push/batch` takes one assignment per capacity group. Each assignment carries its target
Tonie, its effect, and its own `sources`: collection slugs, manifest fingerprints, and the exact
files in that group.

An assignment's files are the chapters the operator chose. They may be a subset of a collection,
but they must appear in the order the collection's manifest holds, with no repeats and no name the
manifest does not carry. The server validates every assignment against the manifests on disk, never
against the file order the browser submitted, and plans the capacity groups itself from the chosen
chapters. Job creation is atomic: either every assignment is queued or none is. The
`operation_key` makes an uncertain response safe to retry without creating a second send batch.

An assignment may also carry `tonie_name`, the target's name as the picker showed it. It is
display only: it names the job ("Send Moon Story to Bedtime Bear", clipped to 100 characters, or
"a Creative Tonie" when absent or blank), it is never length-checked, and it stays out of the
idempotency digest and the stored job payload. A retry that carries a different name for the same
target is still the same operation.

A batch holds at most 100 assignments. Manifest fingerprints are exactly 64 characters.

Push jobs are not retryable through `/api/jobs/{id}/retry`, because a Creative Tonie write has no
undo and remote state may have changed.

## Rename a Creative Tonie

```bash
curl -s -X PATCH http://127.0.0.1:8080/api/tonies/HOUSEHOLD/TONIE \
  -H 'content-type: application/json' \
  -d '{"base_name": "Creative Tonie", "name": "Bedtime Bear"}'
```

The body is only the name and the name the browser had on screen. The upstream
`PATCH /households/{h}/creativetonies/{t}` accepts a bare `{"name": ...}`, and its own
documentation states that only including `chapters` triggers a re-transcode, so a rename never
touches a Tonie's audio.

`base_name` is the precondition. The Tonie Cloud offers no conditional write, so TonieFi re-reads
the Tonie and compares its current name before writing. That narrows the lost-update window to one
round trip; it cannot close it.

| Status | When |
| --- | --- |
| `200` | Renamed. The body is the same shape as one entry of `GET /api/tonies`. |
| `400` | The name was empty after trimming, or the Tonie Cloud refused the write. |
| `409` | The Tonie was renamed somewhere else since the browser read it. |

The name is trimmed and capped at 100 characters, matching the upstream `maxLength`. That is a
different limit from the 128 characters a chapter title allows.

## Version history of a Creative Tonie

```bash
curl -s http://127.0.0.1:8080/api/tonies/HOUSEHOLD/TONIE/versions
```

Every distinct chapter list TonieFi has seen on one Tonie, newest first. TonieFi stores one
whenever it reads a Tonie (`GET /api/tonies`, and the re-read before every chapter write, rename
or send) and after each of its own writes, skipping a list identical to the newest one stored.
Each entry carries `id`, `created_at`, `source`, `tonie_name`, `chapters` (`id`, `title`,
`seconds`, `duration`) and `changes` against the version before it (`first`, `added`, `removed`,
`renamed`, `reordered`). `source` is `toniefi` for a list TonieFi wrote and `seen` for one it read.

Each chapter also carries `collection`: `{slug, title}` of the Library collection it was last sent
from, or `null`. It is read from finished push jobs by uploaded title, and a chapter keeps its
origin across renames by id. `title` is the collection's current title, or the slug when the
collection is gone.

The route is read only and never calls the Tonie Cloud. A Tonie TonieFi has never read returns
`[]`. There is no restore.

## Finish a legacy extracted collection

Library and the collection page show **Finish preparation** for an older collection whose manifest
stage is `extracted`. The action enqueues the persisted Forge job exactly once. The same migration
route is available directly:

```bash
curl -s -X POST http://127.0.0.1:8080/api/forge \
  -H 'content-type: application/json' \
  -d '{"slug":"legacy-collection"}'
```

Assignment stays unavailable until the collection reaches manifest stage `forged` and appears in
the Library ready to send.

## Trim a finished collection

The collection page's **Trim** panel cuts the same seconds off the start and end of every chapter
of a `forged` collection. The route enqueues one `trim` job per collection; a second request while
one is active returns the same `job_id`.

```bash
curl -s -X POST http://127.0.0.1:8080/api/collections/my-story/trim \
  -H 'content-type: application/json' \
  -d '{"trim_head":4.5,"trim_tail":0}'
```

At least one value must be above zero (`400`). A collection that has not finished Forge is `409`.
The job trims a hidden copy and swaps it in only when every chapter succeeded, so a chapter too
short to cut fails the job and leaves the collection as it was. The cut adds to the manifest's
`forge.trim_head` and `forge.trim_tail`. The saved audio changes for good; there is no undo.

## Remove ads from a podcast collection

Podcast hosts stitch ads into each download and change them over hours or days. The collection
page's **Remove ads** panel downloads every episode of a `forged` podcast collection again, lines
each chapter up against the fresh copy, and cuts the stretches the fresh copy does not have. An ad
that only the fresh copy has changes nothing, and an ad in both copies stays until a later run.
The route enqueues one `remove_ads` job per collection; a second request while one is active
returns the same `job_id`.

```bash
curl -s -X POST http://127.0.0.1:8080/api/collections/my-story/remove-ads
```

A collection that is not a podcast is `400`; one that has not finished Forge is `409`. Chapters
map to episodes by file name, so a renamed chapter still maps. The job works on a hidden copy and
swaps it in only when every cut succeeded. It records the running total in
`forge.ads_cut_seconds` and the last check in `forge.ads_last`
(`checked_at`, `cut_seconds`, `chapters_changed`, `unchecked`). `unchecked` lists the chapters
with no episode in the feed, no download, or a fresh copy that could not be lined up. There is no
undo.

## Jobs

```bash
curl -s http://127.0.0.1:8080/api/jobs | python3 -m json.tool
curl -s -X POST http://127.0.0.1:8080/api/jobs/42/retry
```

`GET /api/jobs` returns current and recent work; `GET /api/jobs/history` returns the history,
including failures kept after an eligible retry. Both default to 40 rows.

Every job carries `progress`, the worker's own sentence, and `progress_percent`, a number from 0 to
100 or `null`. `null` means the current phase has nothing it can honestly measure, such as signing
in to myTonies, and the front end renders it as an indeterminate meter rather than as zero
progress. A send's percentage is weighted by audio bytes uploaded, not by chapter count, so a
30-second intro and a 20-minute chapter do not count as equal work. Nothing derives the figure by
parsing `progress`.

A push job's `phase` reads `sending` while it runs and `sent` once it finishes.
