# Theme folder

Status: accepted 2026-11-29.

## Intent

Someone who runs TonieFi for their own household or group may want it to carry their own look
without forking the front end. One environment variable points TonieFi at a folder holding a
stylesheet; TonieFi loads that stylesheet after its own, so the folder can restyle anything while
the screens, markup, and behaviour stay TonieFi's.

With the variable unset, nothing changes: the same bytes are served as today.

## Goals

- One variable, `TONIEFI_THEME_DIR`, turns it on. No build step, no template language.
- The theme can restyle everything with CSS, replace the favicon, and set the browser-bar colour.
- A broken theme folder stops the process at startup with a message naming the problem.

## Non-goals

- No markup or script changes from a theme. A theme is CSS and static assets.
- No theme switching at runtime, no per-user themes, no theme settings screen.
- No change to the bundled look.

## Design

### Configuration

`TONIEFI_THEME_DIR`: a path. Unset or empty means no theme.

When set, `config.validate()` raises `ConfigError` unless the path is a directory that contains a
file `theme.css`. If the directory contains `theme.json`, it must parse as a JSON object, and its
optional `theme_color` must match `#` plus six hex digits; anything else is a `ConfigError`. This
check runs whether or not multi-user mode is configured.

### What a theme folder may hold

| File | Effect |
|---|---|
| `theme.css` (required) | Loaded after `/static/style.css` on every page |
| `favicon.svg` (optional) | Replaces the bundled favicon |
| `theme.json` (optional) | `{"theme_color": "#rrggbb"}` replaces the `<meta name="theme-color">` value |
| anything else | Served as a static file under `/theme/`, so `theme.css` can reference `fonts/x.woff2` |

### Serving

- The folder is mounted read-only at `/theme` with the same revalidation headers as `/static`.
- The page shell (`index.html`, served for `/`, `/desk`, `/library`, `/tonies`, `/activity`,
  `/settings`, `/collection/{slug}`) is built from the bundled file on each request, and once at
  startup as a check, with exactly these replacements, each of which must match exactly once or
  startup fails:
  - after `<link rel="stylesheet" href="/static/style.css">` insert a new line
    `<link rel="stylesheet" href="/theme/theme.css">`;
  - if `favicon.svg` exists in the folder, `href="/static/favicon.svg"` becomes
    `href="/theme/favicon.svg"`;
  - if `theme.json` gives a `theme_color`, the `content` of `<meta name="theme-color" ...>` becomes
    that value.
- With no theme, the shell is served from the bundled file exactly as today (same response type,
  same headers).
- In multi-user mode `/theme` sits behind the identity middleware like every other path.

## Documentation

`docs/operations/configuration.md` gains the variable and a short "Theme" section with the table
above. `docs/architecture/overview.md` gains one sentence. `README.md` does not change.

## Verification

- Unset: the shell response body equals the bundled `index.html` bytes, and `/theme/theme.css` is
  404.
- Set, with only `theme.css`: the shell contains the theme link directly after the bundled
  stylesheet link, the favicon and theme colour are unchanged, and `/theme/theme.css` returns the
  file.
- Set, with `favicon.svg` and `theme.json`: both replacements appear; a file in a subfolder is
  served.
- Startup refusals: path missing; path is a file; no `theme.css`; `theme.json` not JSON; not an
  object; `theme_color` not `#rrggbb`.
- A test pins that the three anchor strings each occur exactly once in the bundled `index.html`, so
  a markup edit cannot silently break theming.
- Path traversal out of the theme folder through `/theme/..` is refused.
- In multi-user mode `/theme/theme.css` is `401` without a token and `200` with one.
