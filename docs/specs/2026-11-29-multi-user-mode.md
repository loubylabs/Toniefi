# Multi-user mode

Status: accepted 2026-11-29.

## Intent

TonieFi serves one home today: no login, one myTonies account, one library, one job list. The
owner wants to run one instance on a server for a handful of friends, where each friend has their
own myTonies account, their own library, and their own activity, and cannot see anyone else's.

The home install must not change. Someone who downloads `docker-compose.yml` and runs it gets
exactly what they get today: no login, the same folders, the same database file.

This spec covers the engine only. Where the hosted instance runs, who its users are, and how the
sign-in page is provided are the operator's business and live outside this repository.

## Goals

- One process serves many users with full isolation of library, settings, myTonies credentials,
  jobs, history, stars, and dismissals.
- TonieFi does not handle passwords or sessions for its own users. An identity proxy in front of it
  signs the user in and passes a signed token; TonieFi verifies the token and trusts nothing else.
- With no multi-user configuration, behaviour and on-disk layout are byte-for-byte what they are
  today. The existing test suite keeps every behaviour it checks. Fixtures and the few assertions
  that name `config.DB_PATH`, `config.upload_stage_dir()`, or `db._local.conn` are re-pointed at
  the `tenant` functions and the new connection store; what each test proves does not change, and
  no compatibility alias is left behind for them.
- One user's work cannot starve another's: fair job scheduling and a storage cap per user.
- Stored myTonies passwords are encrypted at rest in multi-user mode.

## Non-goals

- No sign-up, invite, password, or session code in TonieFi. The proxy owns the list of who may
  enter.
- No admin screen. Removing a user is an operator procedure (documented), not a feature.
- No sharing between users (shared libraries, sending to another user's Tonie).
- No roles. Every user can do everything, to their own data only.
- No migration tool from a home install to a user inside a multi-user install.
- No protection against a user aiming a source URL at the server's private network. The engine
  fetches whatever HTTP URL it is given, as it does today. A multi-user deployment must confine the
  container's outbound network itself; the operations doc says so.

## Anti-goals

- A second code path for "home" and "hosted". Home is the same code with one built-in user.
- Any query or file access where isolation depends on remembering a `WHERE user_id = ?`. A missed
  filter must not be able to leak another user's data.
- A configuration that half-enables the mode. Partial configuration stops the process at startup.

## Approaches considered

1. **One container per user behind a login gate.** No engine change. Declined by the owner: they
   want one shared application.
2. **A private application that imports the engine as a package and adds its own accounts.** Full
   control, but it owns password and session code, and every engine refactor can break it.
3. **Identity proxy in front of a user-aware engine (chosen).** The engine learns what a user is;
   a proxy the operator already trusts handles sign-in. Least code to own, and the security-critical
   part (authentication) is not hand-written.

Inside approach 3, two ways to isolate data:

- **A `user_id` column on every table and a filter on every query.** One database, but about forty
  functions in `app/db.py` change and one forgotten filter is a data leak.
- **A separate data root per user (chosen, the author's call).** Each user gets their own SQLite
  file, library folder, work folder, and upload staging folder. No schema change. Isolation holds
  by construction: code running for user A has no path that resolves to user B's files. Job ids,
  slugs, and operation keys are naturally scoped per user.

## Design

### The current-user context

A new module, `app/tenant.py`, owns one `contextvars.ContextVar` holding the current user, and is
the only place that turns "current user" into paths:

| Function | Home (no user configured) | Multi-user |
|---|---|---|
| `library_dir()` | `LIBRARY_DIR` | `LIBRARY_DIR/<user-id>` |
| `work_dir()` | `WORK_DIR` | `WORK_DIR/<user-id>` |
| `db_path()` | `DATA_DIR/portal.db` | `DATA_DIR/users/<user-id>/portal.db` |
| `upload_stage_dir()` | as today, including the `UPLOAD_STAGE_DIR` override | `DATA_DIR/users/<user-id>/upload-staging` |

Every read of `config.LIBRARY_DIR`, `config.WORK_DIR`, `config.DB_PATH`, and
`config.upload_stage_dir()` outside `tenant.py` and `config.py` is replaced by the matching
function. `config.DB_PATH` and `config.upload_stage_dir()` are deleted; the base directories stay
in `config.py` as the roots `tenant.py` builds on.

Home mode is not a special case in callers. At startup with no multi-user configuration, the
context default is a built-in root user whose directories are the base directories. In multi-user
mode there is no default: resolving a path with no user set raises, so a code path that forgets to
establish a user fails loudly instead of writing into a shared folder.

`UPLOAD_STAGE_DIR` set in multi-user mode is a startup error (it would point every user at one
folder).

### User identity

- **User id:** `u_` plus the first 16 hex characters of the SHA-256 of the lower-cased, trimmed
  email claim. Used as the directory name. Never derived from any other request input.
- **`DATA_DIR/users/<user-id>/user.json`:** `{"email", "created_at"}`, written the first time the
  user is seen, so an operator can tell whose folder is whose. Never read to make an access
  decision.
- First sight of a user creates their four directories and runs the schema and migrations on their
  database (the existing `db.init()` logic, run once per user per process and remembered).

### Authentication

Multi-user mode is on when `TONIEFI_AUTH_JWKS_URL` is set. It then requires all of:

| Variable | Meaning |
|---|---|
| `TONIEFI_AUTH_JWKS_URL` | Where the proxy publishes its signing keys (JWKS) |
| `TONIEFI_AUTH_ISSUER` | Required `iss` claim |
| `TONIEFI_AUTH_AUDIENCE` | Required `aud` claim |
| `TONIEFI_AUTH_HEADER` | Request header that carries the token (no default) |
| `TONIEFI_PUBLIC_ORIGIN` | The one origin browsers use, for example `https://tonie.example.com` |
| `TONIEFI_SECRET_KEY` | Key for encrypting stored myTonies passwords (see below) |

Optional: `TONIEFI_LOGOUT_URL` (shown as "Sign out"), `TONIEFI_USER_QUOTA_BYTES` (below).

Startup fails with a message naming the problem when: any required variable is missing while
another is set; `TONIES_USERNAME` or `TONIES_PASSWORD` is set (it would hand every user one
account); `UPLOAD_STAGE_DIR` is set.

Per request, a **pure ASGI middleware** (not `BaseHTTPMiddleware`, and not a sync dependency: the
context must be set in the request's own task so it is copied into the thread that runs a sync
route, and it must also cover the mounted `/static` app):

1. Lets `GET` or `HEAD` `/healthz` through with no user.
2. Reads the token from the configured header. Verifies signature against the JWKS (RS256 or
   ES256 as published), `iss`, `aud`, `exp`, and that an `email` claim is present.
3. On any failure returns `401 {"detail": "Sign in required."}` and does not call the app. No
   detail about which check failed.
4. On success sets the current user, ensures their data root exists, and calls the app.

JWKS keys are cached in memory. An unknown key id triggers one refetch, no more often than once a
minute. A JWKS fetch failure with no cached key is a `401`, not a `500`.

A WebSocket connection is refused in multi-user mode; the app has none.

**Cross-site requests.** The proxy's sign-in cookie can ride along on a request another site
triggers, and the upload route accepts a form post. In multi-user mode the same middleware rejects
any request whose method is not `GET`, `HEAD`, or `OPTIONS` and whose `Origin` header is present
and is not exactly `TONIEFI_PUBLIC_ORIGIN`. The `Host` header is not consulted, because a proxy may rewrite it.
Response: `403 {"detail": "Cross-site request refused."}`.

New dependency: `PyJWT[crypto]`, pinned. It brings `cryptography`, which the password encryption
also uses.

### Database

`db.connect()` keeps one connection per thread **per database path** instead of one per thread.
Nothing else in the schema or the queries changes. The module-level `_lock` may stay global; the
builder may make it per database if a test shows contention.

### Background worker

One shared pool of `WORKER_THREADS` threads serves every user.

- A process-wide registry lists known users: every directory under `DATA_DIR/users` at startup,
  plus each user as the middleware first sees them. In home mode the registry holds the one
  built-in user.
- A worker walks the registry in rotation from a shared cursor. For each user it sets the current
  user, then calls the existing `db.claim_job()`. The first claim wins and is handled entirely
  inside that user's context. After the job the worker resumes rotation at the next user, so a user
  with fifty queued jobs and a user with one alternate rather than queue behind each other.
- In multi-user mode one user may have at most `max(1, WORKER_THREADS - 1)` jobs running at once.
  The claim counts that user's `running` rows inside the same locked step that claims, and skips
  the user when they are at the limit. So one user's long imports can never hold every thread. Home
  mode has no limit: its one user may use every thread, as today.
- With nothing claimed across a full rotation the worker waits as it does today.
- The claim log line gains the user id.

`jobs.start()` runs its existing startup work (recover publications, fail stale running jobs,
re-mark interrupted upload stages, sweep collection stages, sweep upload staging, sweep work
scratch) once per user, each inside that user's context, as part of that user's first successful
`jobs.ensure_user()` and before they are registered. In multi-user mode a user whose recovery fails
at startup is logged and skipped; recovery is tried again when that user next signs in, and that
request fails with `500 {"detail": "Your library could not be opened. Try again later."}` while
it keeps failing. In home mode the failure stops startup.

Job handlers run on worker threads only today (no handler starts its own threads). If a handler
ever does, the context does not follow automatically; `docs/operations/development.md` gains one
line saying so.

### Library locking

`library._manifest_lock` becomes one re-entrant lock per library root, looked up by
`tenant.library_dir()`. A long import by one user then cannot hang another user's Library page. The
existing fault where a podcast or LibriVox import holds the lock while it downloads stays as it is
(it now hangs only that user's own Library) and stays on the open-loops list.

`push._target_locks` (keyed by household and Tonie) and `jobs._upload_stage_leases` (keyed by
resolved path) are already safe to share.

### myTonies credentials

- Each user saves their own myTonies username and password through the existing Settings form.
  They land in that user's own settings table.
- When `TONIEFI_SECRET_KEY` is set, the password is encrypted (Fernet) before it is written and
  decrypted when read. Multi-user mode requires the key. A stored value that cannot be decrypted
  reads as "no saved credentials" and the user is asked to save them again; it is never a crash.
- With no key (home mode) storage is unchanged.
- In multi-user mode the credential source is only ever `saved` or `none`; the environment source
  is refused at startup, above.

### Storage cap

`TONIEFI_USER_QUOTA_BYTES`: default 20 GiB in multi-user mode; `0` means no cap; ignored in home
mode.

- **Usage** is the size on disk of the user's library folder plus their upload staging folder.
- Routes that start work which adds audio refuse with `413` and
  `{"detail": "Your library is full (<used> of <cap>). Delete a story to make room."}` when usage
  is already at or over the cap: `POST /api/prepare`, `/api/librivox/import`,
  `/api/uploads/prepare`, `/api/forge`, `/api/collections/{slug}/trim`,
  `/api/collections/{slug}/remove-ads`, and `POST /api/jobs/{job_id}/retry` for every job kind
  except `push`.
- An upload is refused **before its body is read**. Form parsing spools the whole body into a temp
  folder that every user shares, so a check inside the route is too late. The ASGI middleware
  handles `POST /api/uploads/prepare` in multi-user mode with a cap set: no `Content-Length` is
  `411 {"detail": "Upload size is required."}`; usage plus `Content-Length` over the cap is the
  `413` above. Neither reads the body.
- The cap is checked when work is requested and again when each job starts: before a claimed job
  of any kind except `push` runs its handler, the worker checks its user's usage, and a user at or
  over the cap fails the job with the `413` detail text as its error. A refused upload job keeps
  its staged files for the retention window, as a failed upload does.
- A running job is never stopped for passing the cap, so a user can pass it only by what their
  already-running jobs add (at most `max(1, WORKER_THREADS - 1)` jobs). That is accepted.
- Sending to a Tonie, playing, downloading, renaming, starring, and deleting always work.

### API and front end

`GET /api/status` gains:

| Field | Home | Multi-user |
|---|---|---|
| `user` | `null` | `{"email": "..."}` |
| `logout_url` | `null` | value of `TONIEFI_LOGOUT_URL` or `null` |
| `storage` | `null` | `{"used_bytes", "quota_bytes"}` (`quota_bytes` is `null` with no cap) |
| `library_dir`, `upload_stage_dir` | as today | `null` (server paths are not shown to users) |

Front end, smallest change that makes the mode usable:

- The sidebar shows the signed-in email and a "Sign out" link when `user` is set. Settings also
  opens with an Account section showing the same email and link, because the sidebar is hidden on a
  phone and the Account section is how a phone user signs out. The link renders only when
  `logout_url` is an `http:` or `https:` URL; startup refuses any other `TONIEFI_LOGOUT_URL`.
- In multi-user mode Settings says the saved myTonies password is stored encrypted, not as plain
  text.
- Settings shows a storage line ("3.2 GB of 20 GB used") when `storage` is set, and hides the
  library-path row when `library_dir` is `null`.
- Any API `401` shows one full-page "Your session ended. Reload to sign in again." state instead
  of a per-request error toast.
- A `413` from the cap shows its `detail` text where that action already shows its errors.

No other screen changes. A visual redesign is separate work.

### Removing a user

Documented in the operations doc, not built: remove them at the proxy, then delete
`LIBRARY_DIR/<user-id>`, `WORK_DIR/<user-id>`, and `DATA_DIR/users/<user-id>`. `user.json` maps
folders to emails. A running process keeps the removed user in its registry until restart; with no
folder the rotation skips them.

## Documentation

- `docs/architecture/overview.md`: a "Users and isolation" section (context, data roots, worker
  rotation, per-root lock) and `tenant.py` in the module table.
- `docs/architecture/api.md`: the new status fields, `401`, `403`, `413`.
- `docs/operations/configuration.md`: the new variables and the startup refusals.
- New `docs/operations/multi-user.md`: what the mode is, what the proxy must send, the outbound
  network warning, removing a user, backing up (three roots).
- `README.md`, `docker-compose.yml`, and `.env.example` do not change. The home install has no use
  for these variables, and the example file must stay inert.

## Verification

Tests are the contract for isolation. At minimum:

- **Home regression:** the existing suite passes with no multi-user variables set, and a fresh
  start creates `DATA_DIR/portal.db` and writes collections directly under `LIBRARY_DIR`.
- **Isolation, two users A and B against one app:** B's list, detail, cover, audio, download,
  trim, delete, star, and reorder calls cannot see or touch A's collection (`404`, never A's data);
  B's jobs list and job-by-id never return A's job even though both hold job id 1; B's status shows
  B's credentials state, not A's; A's forge defaults, dismissals, stars, and Tonie versions are
  absent for B.
- **Context on sync routes:** a sync route and the `/static` mount both observe the user the
  middleware set.
- **Auth:** missing header, bad signature, wrong `iss`, wrong `aud`, expired token, no `email`
  claim: each `401` and the app is not called. `/healthz` answers without a token. Unknown key id
  refetches once.
- **Cross-site:** a `POST` with a foreign `Origin` is `403`; the configured origin and no `Origin`
  pass, whatever `Host` says.
- **Running limit:** with two threads and A holding two queued long jobs, only one of A's runs and
  B's job is claimed by the free thread.
- **Upload gate:** over-cap and missing `Content-Length` are refused without the body being read.
- **Retry gate:** at the cap, retry of a failed import is `413` and retry of a failed send works.
- **Startup refusals:** partial auth config, `TONIES_USERNAME` set, `UPLOAD_STAGE_DIR` set.
- **Worker:** jobs queued by A and B are both claimed and each runs with its own library root;
  with A holding many queued jobs, B's single job is claimed within one rotation; startup recovery
  runs for every user directory present.
- **Locking:** a held lock for A's library does not block a read of B's.
- **Credentials:** the stored password value is not the plaintext; it round-trips; an undecryptable
  value reads as not configured.
- **Cap:** at the cap, each gated route returns `413` and the ungated ones still work.

## Left to the builder

- Shape of the user object in the context, and the registry's data structure.
- Whether `db._lock` stays global.
- How usage is measured (a walk per check, or a short-lived cache).
- Exact placement and wording of the sidebar email, sign-out link, and storage line, following
  `DESIGN.md`.
- Order of work. A sensible split: (1) `tenant.py` and path functions with home behaviour
  unchanged; (2) per-user database, worker rotation, per-root lock; (3) auth middleware and startup
  checks; (4) credential encryption and the cap; (5) front end and docs.
