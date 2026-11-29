# Multi-user mode

One TonieFi process can serve several people, each with their own myTonies account, library,
settings, jobs, history, stars and dismissals, and none able to see another's. This page is for
the operator who runs that instance. A home install does not need it and does not change: with no
`TONIEFI_AUTH_*` variable set, TonieFi has no login and uses the folders and database file it
always has.

## What it is

TonieFi does not handle passwords or sessions for its users. An **identity proxy** that you run in
front of it signs people in and adds a signed token to every request. TonieFi checks that token
and trusts nothing else. The proxy owns the list of who may enter; TonieFi has no sign-up, invite,
role or admin screen.

Each user gets a data root of their own, named from their email address, so no code path for one
user can resolve to another user's files:

| What | Where |
|---|---|
| Collections | `LIBRARY_DIR/<user-id>` |
| Disposable downloads and transcodes | `WORK_DIR/<user-id>` |
| Database, settings, upload staging | `DATA_DIR/users/<user-id>` |

`<user-id>` is `u_` plus the first 16 hex characters of the SHA-256 of the lower-cased email.
`DATA_DIR/users/<user-id>/user.json` holds the email, so you can tell whose folder is whose.
TonieFi writes it the first time it sees a user and never reads it to decide access. Upper and
lower case in an email are one user.

## What the proxy must provide

The proxy must send a signed token in the request header named by `TONIEFI_AUTH_HEADER`, on
**every** request. That includes the page, the scripts and styles under `/static`, and the
requests a browser makes without your code: audio streams, cover images and zip downloads. A proxy
that signs only page loads leaves the player and the downloads signed out. Cloudflare Access is one
proxy that sends a signed token header; any proxy that does the same will do.

TonieFi accepts a token when all of these hold:

- the header appears exactly once;
- it is signed with RS256 or ES256, with a `kid` in the token header naming a key in the JWKS at
  `TONIEFI_AUTH_JWKS_URL`;
- `iss` equals `TONIEFI_AUTH_ISSUER` and `aud` equals `TONIEFI_AUTH_AUDIENCE`;
- `exp` is present and in the future;
- an `email` claim is present and not empty.

Anything else is `401 {"detail": "Sign in required."}` with no hint about which check failed. The
browser then shows "Your session ended. Reload to sign in again." and stops polling. Only
`GET` and `HEAD` `/healthz` answer without a token, so a health check works.

TonieFi also refuses cross-site writes. A request that is not `GET`, `HEAD` or `OPTIONS` and has an
`Origin` header other than `TONIEFI_PUBLIC_ORIGIN` is `403 {"detail": "Cross-site request
refused."}`. The `Host` header is not consulted, so the proxy may rewrite it. Set
`TONIEFI_PUBLIC_ORIGIN` to the one address browsers use. A WebSocket is refused; the app has none.

Every response carries `Cache-Control: private` (added in front of any value the app set, unless
it already says `private` or `no-store`), and TonieFi's own `401`, `403`, `411` and `413` refusals
carry `no-store`, so a shared cache in front never serves one user's response to another.

Only the proxy should be able to reach TonieFi's port. A request that bypasses the proxy has no
valid token and is refused, but there is no reason to leave the port open.

The variables, and what makes TonieFi refuse to start, are in
[configuration.md](configuration.md#multi-user-settings). A partial configuration stops the
process; it never half-enables the mode.

The home install's `docker-compose.yml` passes `UPLOAD_STAGE_DIR`, which multi-user mode refuses,
so it cannot be used as-is. Start the image with your own `docker run` or compose file that does
not set `UPLOAD_STAGE_DIR`; the image itself leaves it unset.

## Outbound network

TonieFi fetches whatever HTTP address a user gives it as a source, as it does in a home install.
Nothing in it stops a user pointing a source at your private network, your cloud's metadata
address, or another service on the same host. **Confine the container's outbound network yourself**:
allow the public internet and the myTonies cloud, and block private ranges and metadata addresses.
This is the operator's job and TonieFi does not do it.

## Passwords and storage

- Settings shows each user their email and a Sign out link (set `TONIEFI_LOGOUT_URL`; the sidebar
  has the same link, but a phone only shows the one in Settings).
- Each user saves their own myTonies username and password in Settings. The password is encrypted
  with `TONIEFI_SECRET_KEY` before it is written. Lose or change the key and every saved password
  reads as unset; users save theirs again, and nothing crashes. `TONIES_USERNAME` and
  `TONIES_PASSWORD` must stay unset.
- `TONIEFI_USER_QUOTA_BYTES` caps each user's library plus upload staging (default 20 GiB, `0` for
  no cap). The cap stops new work that adds audio, with `413`, once a user is at it, and is checked
  again as each queued job starts: a job that starts with its user at the cap fails with the same
  message. It never stops a running job, so a user can pass it only by what their already-running
  jobs add, at most `max(1, WORKER_THREADS - 1)` jobs. Sending to a Tonie, playing, downloading,
  renaming, starring and deleting always work. An upload with a cap set must declare its size
  (`411` otherwise) and is refused before its body is read.
- A user may have at most `max(1, WORKER_THREADS - 1)` jobs running at once, so one user's long
  imports cannot hold every worker. Queued jobs from different users take turns. With the default
  of two threads, each user runs one job at a time.

## Known limits

- If one user's data cannot be recovered at startup (a corrupt database, say), TonieFi logs a
  warning naming the user id and starts for everyone else. Recovery is tried again when that user
  next signs in; until it succeeds, their requests get `500` and their jobs do not run.

- Each server thread keeps one open database connection per user it has served, so the number of
  open file handles grows with threads times users. A handful of users is far inside normal limits;
  raise the container's open-file limit if you serve many more.
- Right after the proxy rotates its signing key, requests signed with the new key wait briefly
  while TonieFi fetches the key set. It refetches for an unknown key id no more than once a minute.
  If the proxy cannot be reached and no key is cached, requests get `401` until it can.
- Run one TonieFi process against the data directory, as in a home install.
- A podcast or LibriVox import holds its user's library lock while it downloads, so that user's
  own Library page waits. Other users are not affected.
- There is no tool to move a home install's library or settings into a user.

## Removing a user

TonieFi has no screen for this.

1. Remove the person at the proxy, so they can no longer get a token.
2. Stop TonieFi, or accept that the next step can race a running job.
3. Delete `LIBRARY_DIR/<user-id>`, `WORK_DIR/<user-id>` and `DATA_DIR/users/<user-id>`. Find the
   id by searching `DATA_DIR/users/*/user.json` for the email, or compute it as above.
4. Restart TonieFi. A running process keeps the removed user's database connection open, so until
   it restarts the same person signing in again would hit errors.

A running process keeps a removed user in its worker rotation until it restarts. With no folder
left, the rotation skips them. If the same person signs in again after the restart, they start
empty.

## Backing up

A multi-user install keeps its files under three roots, each with one folder per user:
`LIBRARY_DIR`, `DATA_DIR` and `WORK_DIR`.

- `DATA_DIR` holds every user's database, saved settings and `user.json`. Back it up.
- `LIBRARY_DIR` holds every user's collections. Back it up.
- `WORK_DIR` holds disposable downloads and transcodes. A restore without it loses only work in
  progress, so back it up only if you want running jobs to survive a restore.
- Store `TONIEFI_SECRET_KEY` apart from the data it unlocks. A restore without the key keeps every
  library but loses the saved myTonies passwords.

Back up while TonieFi is stopped, or copy each SQLite database with `sqlite3 <file> ".backup
<copy>"`, since a plain file copy of a database in use can be inconsistent.
