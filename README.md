# OAKManager

A lightweight web-based file explorer for Linux. Python stdlib HTTP server plus a single-page UI.

## Features

- Browse, search, upload, download, rename, delete, copy, cut, and paste files
- List and grid views with keyboard shortcuts
- In-app local terminal (web shell in the current folder)
- Dark theme UI served from `frontend.html`

## Requirements

- Python 3 (stdlib only — no pip dependencies)

## Run locally

```bash
python3 oakmanager.py
```

Open [http://localhost:8766](http://localhost:8766).

## Configuration

Edit `oakmanager.py`:

- `HOST` — bind address (default `0.0.0.0`)
- `PORT` — listen port (default `8766`)
- `ROOT_DIR` — filesystem root for browsing (default `/`)

A first-run password is saved to `~/.oakmanager_auth` (default `Admin123`). Override with `OAKMANAGER_PASSWORD`.

## Terminal

The Terminal button (or `Ctrl+``) opens a local shell as the OAKManager process user, starting in the folder shown in the UI. Hide the panel to keep the session; Close or Restart ends it.

This is a web terminal on this host, not SSH to other machines.

## systemd (optional)

Example user service:

```ini
[Service]
WorkingDirectory=/path/to/oakmanager
ExecStart=/usr/bin/python3 /path/to/oakmanager/oakmanager.py
Restart=on-failure
```

## Security

The server can read and write any path the process user can access, and the in-app terminal is a full login shell as that user. Treat LAN access like SSH to this machine. Do not expose OAKManager on the public internet without TLS, a reverse proxy, and a strong password. Change the default password immediately.
