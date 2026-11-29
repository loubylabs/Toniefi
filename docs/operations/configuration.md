# Configuration

Every setting is an environment variable. The defaults run TonieFi with its library in
`library/`, in the folder that holds `docker-compose.yml`, so a first run needs no configuration
at all.

## Compose settings

These are read by `docker-compose.yml` and belong in a `.env` file next to it. A Docker
installation is only that compose file, so fetch the commented starting point rather than
looking for it in a checkout:

```bash
curl -O https://raw.githubusercontent.com/loubylabs/Toniefi/main/.env.example
```

Copy the lines you want into `.env`. Saving the example over `.env` would drop the
`TONIEFI_UID`/`TONIEFI_GID` lines a Linux install already put there.

| Variable | Default | Purpose |
|---|---|---|
| `TONIEFI_LIBRARY` | `./library` | Host path for audiobook collections |
| `TONIEFI_DATA` | `./data` | Host path for SQLite history and settings |
| `TONIEFI_WORK` | `./work` | Host path for disposable downloads and transcodes |
| `TONIEFI_PORT` | `8080` | Published host port |
| `TONIEFI_UID` / `TONIEFI_GID` | `0` | Container user and group on Linux |

`TONIEFI_WORK` should point at fast host storage with enough free space for the largest source
you will prepare. TonieFi removes normal job scratch after success or failure. A hard container
stop can leave an incomplete temporary directory behind, which is safe to delete while TonieFi
is stopped.

All three host paths are bind mounts, and on plain Linux a bind mount Docker has to create comes
out owned by root regardless of `TONIEFI_UID`. Create the directories before the first start, or
`chown` them afterwards, or a non-root container cannot write to them. Docker Desktop maps
ownership on macOS and Windows, so this is a Linux-only concern.

## Application settings

These are read by the application itself and work in both run modes.

| Variable | Default | Purpose |
|---|---|---|
| `LIBRARY_DIR` | `/library` | Finished and in-progress local collections |
| `DATA_DIR` | `/data` | SQLite job history and locally saved settings |
| `WORK_DIR` | `/work` | Disposable downloads and transcodes |
| `UPLOAD_STAGE_DIR` | `DATA_DIR/upload-staging` | Restart-safe retained upload inputs |
| `TONIE_LIMIT_SECONDS` | `5400` | Capacity of one Creative Tonie |
| `TONIE_HEADROOM_SECONDS` | `30` | Safety margin used by capacity planning |
| `TONIES_USERNAME` / `TONIES_PASSWORD` | unset | Environment myTonies credentials |
| `AUDIO_BITRATE` | `128k` | Transcode target bitrate |
| `AUDIO_SAMPLE_RATE` | `44100` | Transcode target sample rate |
| `WORKER_THREADS` | `2` | Concurrent background jobs; each start logs `Job N (kind) started after Xs queued` |
| `YTDLP_PLAYER_CLIENTS` | `default,android` | YouTube clients that `yt-dlp` may use |
| `TONIEFI_THEME_DIR` | unset | Folder holding `theme.css`; see [Theme](#theme) |

`UPLOAD_STAGE_DIR` deliberately defaults inside `DATA_DIR` rather than `WORK_DIR`. Retained
upload input has a different lifecycle from disposable downloads and transcodes, which are
removed when their job finishes.

## Theme

Set `TONIEFI_THEME_DIR` to a folder to restyle TonieFi with your own CSS. The screens, markup, and
behaviour stay TonieFi's; with the variable unset, nothing changes. Mount the folder into the
container and point the variable at its container path. The app refuses to start unless the path is
a directory containing `theme.css`, and, if there is a `theme.json`, unless it is a JSON object
whose optional `theme_color` is `#` plus six hex digits.

| File | Effect |
|---|---|
| `theme.css` (required) | Loaded after `/static/style.css` on every page |
| `favicon.svg` (optional) | Replaces the bundled favicon |
| `theme.json` (optional) | `{"theme_color": "#rrggbb"}` replaces the `<meta name="theme-color">` value |
| anything else | Served as a static file under `/theme/`, so `theme.css` can reference `fonts/x.woff2` |

The folder is checked at startup. Files are read on each request, so editing `theme.css` takes
effect on the next page load. A `theme.json` that is edited into something invalid while the app
runs is ignored, with a logged warning, until it is fixed; the bundled colour is used meanwhile.

## Multi-user settings

None of these belong in a home install, and `.env.example` leaves them out on purpose. Setting
`TONIEFI_AUTH_JWKS_URL` turns multi-user mode on; [multi-user.md](multi-user.md) explains what
that means and what the proxy in front must do.

| Variable | Required | Purpose |
|---|---|---|
| `TONIEFI_AUTH_JWKS_URL` | yes | Where the identity proxy publishes its signing keys (JWKS) |
| `TONIEFI_AUTH_ISSUER` | yes | The `iss` claim every token must carry |
| `TONIEFI_AUTH_AUDIENCE` | yes | The `aud` claim every token must carry |
| `TONIEFI_AUTH_HEADER` | yes | The request header that carries the token. No default |
| `TONIEFI_PUBLIC_ORIGIN` | yes | The one origin browsers use, as `scheme://host[:port]` with no path and no trailing slash, for example `https://tonie.example.com` |
| `TONIEFI_SECRET_KEY` | yes | A Fernet key that encrypts stored myTonies passwords |
| `TONIEFI_LOGOUT_URL` | no | Where the "Sign out" links (sidebar and Settings) go. Must be an absolute `http://` or `https://` URL. Unset hides the links |
| `TONIEFI_USER_QUOTA_BYTES` | no | Each user's storage cap in bytes. Default `21474836480` (20 GiB); `0` means no cap |

Make a secret key with
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
Keep it; without it every saved password reads as unset and each user must save theirs again.

TonieFi refuses to start, with a message naming each problem, when:

- any of the six required variables is unset while another one is set;
- `TONIES_USERNAME` or `TONIES_PASSWORD` is set, because it would hand every user one myTonies
  account;
- `UPLOAD_STAGE_DIR` is set, because it would point every user at one staging folder;
- `TONIEFI_SECRET_KEY` is not a valid Fernet key;
- `TONIEFI_PUBLIC_ORIGIN` is not exactly what a browser sends as `Origin`: lower-case
  `http` or `https`, the host, and a port only when it is not the scheme's default, with no path;
- `TONIEFI_LOGOUT_URL` is set and is not an absolute `http://` or `https://` URL;
- `TONIEFI_USER_QUOTA_BYTES` is not a whole number of bytes, zero or more.

With none of the first six set, the other multi-user variables are ignored and the app runs as a
home install.

## Storage limits

| Limit | Value |
|---|---|
| Sources in one prepare batch | 50 |
| Files in one upload collection | 500 |
| Staged audio in one upload collection | 20 GiB |
| Upload staging retention after a failure | 24 hours |
| Jobs kept in Activity | 40 |

## myTonies accounts

Settings labels a complete environment or saved credential pair **Configured**. It becomes
**Connected** only after a successful connection test in the current browser session. The tested
timestamp is kept for that session, and a failed test shows an explicit connection failure.
Settings also names where the active credentials come from: environment variables, local SQLite,
or nowhere.

Environment credentials take precedence. When both `TONIES_USERNAME` and `TONIES_PASSWORD` are
set, the local form fields are disabled, because a saved value could not override them anyway.
Removing saved credentials is idempotent and never touches environment variables.

Credentials saved through Settings are stored as **plain text** in the local SQLite database.
Protect the data directory, or prefer the environment variables. The private password-grant login
TonieFi uses does not support myTonies accounts with two-factor authentication. Passwords are
never returned by any TonieFi API and are never placed back into a browser field. In multi-user
mode the saved password is encrypted instead; see [multi-user.md](multi-user.md).

## Running on Unraid

Use the same compose file with array-backed paths in `.env`:

```text
TONIEFI_LIBRARY=/mnt/user/media/toniefi
TONIEFI_DATA=/mnt/user/appdata/toniefi
TONIEFI_UID=99
TONIEFI_GID=100
```

Then `docker compose pull && docker compose up -d`, and open `http://<tower>:8080`.

TonieFi binds plain HTTP and has no application-level access control. Do not port-forward it.
Use Tailscale or another private network for remote access.

## Taking an update

The image is built and published by GitHub Actions to `ghcr.io/loubylabs/toniefi:latest`. Every
commit on `main` also gets an immutable `sha-<short>` tag, which is what to pin if you ever need
to hold a version still. Settings names the commit the running image was built from.

```bash
docker compose pull
docker compose up -d
```

`run-local.sh` upgrades its Python dependencies on every start, so a local run picks up a fresh
`yt-dlp` by restarting it.
