# OAKManager

A lightweight web-based file explorer for Linux. Python stdlib HTTP server plus a single-page UI.

## Features

- Browse, search, upload, download, rename, delete, copy, cut, and paste files
- List and grid views with keyboard shortcuts
- Dark theme UI served from `frontend.html`

## Requirements

- Python 3 (stdlib only — no pip dependencies)

## Run locally

```bash
python3 oakmanager.py
```

Open [http://localhost:8765](http://localhost:8765).

## Configuration

Edit `oakmanager.py`:

- `HOST` — bind address (default `0.0.0.0`)
- `PORT` — listen port (default `8765`)
- `ROOT_DIR` — filesystem root for browsing (default `/`)

## systemd (optional)

Example user service:

```ini
[Service]
WorkingDirectory=/path/to/oakmanager
ExecStart=/usr/bin/python3 /path/to/oakmanager/oakmanager.py
Restart=on-failure
```

## Security

The server can access any path the process user can read/write under `ROOT_DIR`. Do not expose it publicly without a reverse proxy and authentication.
