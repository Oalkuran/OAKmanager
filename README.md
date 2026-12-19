# OAKManager

A lightweight, self-hosted web file explorer for Linux. A single Python file (stdlib only — no pip dependencies) serves both the API and a single-page web UI, so you can manage files on a machine from any browser on your network.

## Features

- **File management** — browse, search, upload, download, rename, delete, copy, cut, and paste; create files and folders; drag-and-drop uploads
- **List and grid views** with multi-select (Ctrl/Shift-click), breadcrumbs, and keyboard navigation
- **In-app terminal** — a web shell (xterm.js over WebSocket) running as the server's user in the current folder
- **URL downloads** with background jobs, progress tracking, and optional bearer tokens (e.g. for gated Hugging Face models)
- **Five colour schemes** (Dark, Light, Midnight, Ocean, Forest), selectable hidden-file visibility, and configurable start location
- **Password authentication** with session tokens, in-app password change, and brute-force protection on login

## Requirements

- Python 3.8+ (standard library only)
- A modern browser (Chrome, Firefox, Safari, Edge)

## Quick start

```bash
git clone https://github.com/Oalkuran/OAKmanager.git
cd OAKmanager
python3 oakmanager.py
```

Open [http://localhost:8766](http://localhost:8766) and sign in with the password shown in the server's startup message.

To listen on all interfaces (default) and reach it from other devices on your LAN, use the machine's IP: `http://<machine-ip>:8766`.

## Configuration

### Environment variables

| Variable | Purpose |
|---|---|
| `OAKMANAGER_PASSWORD` | Password for login. If unset, a first-run password is generated and saved to `~/.oakmanager_auth` (mode `0600`), and printed once at startup. |

### Constants in `oakmanager.py`

| Constant | Default | Purpose |
|---|---|---|
| `HOST` | `0.0.0.0` | Bind address |
| `PORT` | `8766` | Listen port |
| `ROOT_DIR` | `/` | Filesystem root for browsing |
| `LOGIN_MAX_ATTEMPTS` | `5` | Failed logins per IP before lockout |
| `LOGIN_WINDOW_SECONDS` | `300` | Sliding window for failed-login counting |
| `LOGIN_LOCKOUT_SECONDS` | `900` | Lockout duration after too many failures |
| `SESSION_TIMEOUT` | `86400` | Session token lifetime (sliding) |
| `MAX_TERMINALS` | `4` | Maximum concurrent terminal sessions |

### Changing the password

Use **Settings → Change Password** in the UI, or set `OAKMANAGER_PASSWORD` before starting. Changing the password in the UI signs all other sessions out immediately.

## Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `↑` / `↓` | Move selection |
| `Enter` | Open selected item |
| `Ctrl+`` ` | Toggle the terminal panel |
| `Esc` | Close dialogs and menus |
| `Ctrl/Shift + click` | Multi-select |

## Terminal

The Terminal button (or `Ctrl+``) opens a local shell as the OAKManager process user, starting in the folder shown in the UI. Hiding the panel keeps the session alive; **Close** or **Restart** ends it. Up to four sessions can run concurrently.

This is a web terminal on the host running OAKManager — it is not SSH, and it cannot reach other machines.

## URL downloads

**From URL** fetches a file over HTTP(S) into the current folder, with live progress. It blocks localhost and private/reserved IP ranges (including via DNS resolution), so it cannot be pointed at your internal network. Hugging Face `blob/` URLs are automatically rewritten to `resolve/` for direct download, and an optional token field supports gated repositories.

## systemd (optional)

Example user service (`~/.config/systemd/user/oakmanager.service`):

```ini
[Unit]
Description=OAKManager file explorer
After=network.target

[Service]
WorkingDirectory=/path/to/OAKmanager
ExecStart=/usr/bin/python3 /path/to/OAKmanager/oakmanager.py
Restart=on-failure

[Install]
WantedBy=default.target
```

Enable with `systemctl --user enable --now oakmanager`.

## Project layout

```
oakmanager.py   # HTTP server, API, WebSocket terminal (stdlib only)
frontend.html   # Complete single-page UI (HTML/CSS/JS inline)
vendor/         # Vendored xterm.js and fit addon
```

There is no build step: edit `frontend.html` and refresh the browser.

## Security

Read this before exposing OAKManager anywhere.

- The server reads and writes **any path the process user can access**, and the in-app terminal is a **full login shell** as that user. Treat LAN access like SSH to this machine.
- **Change the default password immediately.** Login is brute-force protected (5 failures per IP per 5 minutes triggers a 15-minute lockout), but a strong password is still essential.
- Sessions use bearer tokens valid for 24 hours (sliding); the token is stored in the browser's `localStorage`.
- **Do not expose OAKManager on the public internet** without TLS, a reverse proxy, and a strong password.
- Run as a dedicated, low-privilege user if possible — the process user's filesystem access is the app's access.