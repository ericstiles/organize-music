# organize_music

Tools and scripts for organizing a music library — reading track metadata,
de-duplicating, and tidying folder structure.

Companion to the music copied onto the Pi 5's 1 TB SSD
(`$MUSIC_LIB`) by the
[talk-to-pi](../talk-to-pi) project.

## Usage

The tools run **on the Pi** (`ssh $PI_HOST`) against
the library in place; you develop and run the tests on the Mac. Deploy and run:

```bash
# on the Mac, from the repo root — rsync + install into a venv on the Pi
scripts/deploy_to_pi.sh

# then on the Pi
ssh $PI_HOST
tmux new -s music
cd ~/organize_music && source .venv/bin/activate
LIB=$MUSIC_LIB
organize-music dupes "$LIB" --report ~/organize_music/reports/DUPLICATES_REPORT.md
```

Full, copy-pasteable examples with real output — deploy, the `meta`/`hash`/`dupes`
commands, and local development on the Mac — live in
[docs/EXAMPLES.md](docs/EXAMPLES.md).

## Try the web UI locally

`scripts/start_dev_server.sh` starts a running web server on a throwaway library (20 small
silent fixture files, or a copy of a folder you point it at) and opens it in Google Chrome. It
never touches a real library. Needs the repo's `.venv` (`.venv/bin/pip install -e '.[dev]'`).

```bash
scripts/start_dev_server.sh                  # log in with the password "password"
scripts/start_dev_server.sh -p 'my secret'   # or choose the password (--password also works)
scripts/start_dev_server.sh --reload         # restart the server when src/ files change
```

- **Default password:** without `-p`/`--password` the login password is `password`, and the
  script prints a warning. That default is public knowledge: use it only on this throwaway
  server, which listens on `127.0.0.1` only. Pass `-p` for anything else.
- **Reload (`-r`/`--reload`):** watches `src/organize_music` (`.py`, `.html`, `.css`, `.js`) and
  restarts the server when a file changes, so Python edits are picked up too. The throwaway
  library, database and password survive a restart; refresh the browser afterwards. If an edit
  breaks the server, it waits for the next change and starts again. Without `--reload`, only
  template and static files refresh on their own and Python changes need a manual restart.
- **Stop:** Ctrl-C stops the server and deletes the temp directory.
- **Options (environment):** `OM_DEV_PORT` (default `47400`), `OM_DEV_OPEN=0` skips opening Chrome, `OM_DEV_KEEP=1` keeps the temp
  directory after exit, `OM_DEV_LIBRARY=/path/to/folder` serves a *copy* of that folder.
- **Pages:** `/files` (redirects to `/login`) and `/healthz`.
- Chrome opens automatically on macOS only; elsewhere the script prints the URL.

For your own library, set a password with `organize-music set-password --config <config>`
and run `organize-music serve --config <config>`.

## Layout

```
scripts/   # shell/python scripts (all scripts live here)
```

## Conventions

- All shell scripts go in `scripts/`.
- Markdown filenames are `UPPERCASE_WITH_UNDERSCORES.md`.
- Conventional commits only.
