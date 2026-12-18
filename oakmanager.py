#!/usr/bin/env python3
"""OAKManager - Modern File Explorer"""

import os
import json
import shutil
import mimetypes
import urllib.parse
import urllib.request
import urllib.error
import ipaddress
import socket
import threading
import uuid
import base64
import hashlib
import struct
import select
import signal
import fcntl
import termios
import pty
import subprocess
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
import time

HOST = "0.0.0.0"
PORT = 8766
ROOT_DIR = "/"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_PATH = os.path.join(BASE_DIR, "frontend.html")
VENDOR_DIR = os.path.join(BASE_DIR, "vendor")
VENDOR_FILES = {
    "xterm.min.js": "application/javascript; charset=utf-8",
    "xterm.css": "text/css; charset=utf-8",
    "addon-fit.js": "application/javascript; charset=utf-8",
}

DOWNLOAD_JOBS = {}
DOWNLOAD_JOBS_LOCK = threading.Lock()

DEFAULT_PASSWORD = "Admin123"
AUTH_PASSWORD = os.environ.get("OAKMANAGER_PASSWORD", "")
SESSIONS = {}
SESSIONS_LOCK = threading.Lock()
SESSION_TIMEOUT = 86400  # 24 hours
AUTH_FILE = os.path.expanduser("~/.oakmanager_auth")

# Brute-force protection for /api/login: per-IP attempt window with lockout.
LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 300
LOGIN_LOCKOUT_SECONDS = 900
LOGIN_ATTEMPTS = {}
LOGIN_ATTEMPTS_LOCK = threading.Lock()

MAX_TERMINALS = 4
TERMINAL_SESSIONS = 0
TERMINAL_SESSIONS_LOCK = threading.Lock()
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MAX_FRAME = 1024 * 1024


def _save_auth_password(password):
    try:
        with open(AUTH_FILE, "w") as f:
            f.write(password + "\n")
        os.chmod(AUTH_FILE, 0o600)
    except OSError:
        pass


def _validate_session(token):
    if not AUTH_PASSWORD:
        return True
    if not token:
        return False
    with SESSIONS_LOCK:
        ts = SESSIONS.get(token)
        if ts is None:
            return False
        if time.time() - ts < SESSION_TIMEOUT:
            SESSIONS[token] = time.time()
            return True
        del SESSIONS[token]
    return False


def _acquire_terminal_slot():
    global TERMINAL_SESSIONS
    with TERMINAL_SESSIONS_LOCK:
        if TERMINAL_SESSIONS >= MAX_TERMINALS:
            return False
        TERMINAL_SESSIONS += 1
        return True


def _release_terminal_slot():
    global TERMINAL_SESSIONS
    with TERMINAL_SESSIONS_LOCK:
        if TERMINAL_SESSIONS > 0:
            TERMINAL_SESSIONS -= 1


def _ws_accept_key(key):
    digest = hashlib.sha1((key + WS_GUID).encode("utf-8")).digest()
    return base64.b64encode(digest).decode("ascii")


def _ws_send(sock, payload, opcode=0x2):
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
        opcode = 0x1
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    sock.sendall(header + payload)


def _ws_parse_frame(buf):
    if len(buf) < 2:
        return None
    b1, b2 = buf[0], buf[1]
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    idx = 2
    if length == 126:
        if len(buf) < 4:
            return None
        length = struct.unpack("!H", bytes(buf[2:4]))[0]
        idx = 4
    elif length == 127:
        if len(buf) < 10:
            return None
        length = struct.unpack("!Q", bytes(buf[2:10]))[0]
        idx = 10
    if length > WS_MAX_FRAME:
        raise ValueError("WebSocket frame too large")
    mask_len = 4 if masked else 0
    if len(buf) < idx + mask_len + length:
        return None
    if masked:
        mask = buf[idx:idx + 4]
        idx += 4
        data = bytes(buf[idx + i] ^ mask[i % 4] for i in range(length))
    else:
        data = bytes(buf[idx:idx + length])
    idx += length
    return opcode, data, buf[idx:]


def _set_winsize(fd, rows, cols):
    rows = max(1, min(int(rows), 500))
    cols = max(2, min(int(cols), 1000))
    packed = struct.pack("HHHH", rows, cols, 0, 0)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, packed)


def _resolve_cwd(cwd):
    if cwd:
        cwd = os.path.normpath(cwd)
        try:
            if os.path.isdir(cwd) and os.access(cwd, os.X_OK):
                return cwd
        except OSError:
            pass
    home = os.path.expanduser("~")
    if os.path.isdir(home):
        return home
    return "/"


def _spawn_shell(cwd, cols, rows):
    master_fd, slave_fd = pty.openpty()
    try:
        _set_winsize(master_fd, rows, cols)
    except OSError:
        pass
    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    shell = "/bin/bash" if os.path.isfile("/bin/bash") else "/bin/sh"
    args = [shell, "-l"] if os.path.basename(shell) == "bash" else [shell]
    try:
        proc = subprocess.Popen(
            args,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            cwd=cwd,
            env=env,
            preexec_fn=os.setsid,
            close_fds=True,
        )
    except OSError:
        os.close(master_fd)
        os.close(slave_fd)
        raise
    os.close(slave_fd)
    return proc, master_fd


def _kill_shell(proc, master_fd):
    if proc is not None:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGHUP)
        except (ProcessLookupError, OSError, PermissionError):
            pass
        try:
            proc.wait(timeout=1)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, OSError, PermissionError):
                pass
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
    if master_fd is not None:
        try:
            os.close(master_fd)
        except OSError:
            pass


class OAKHandler(BaseHTTPRequestHandler):
    def _send_json(self, data, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def _send_error(self, message, status=400):
        self._send_json({"error": message}, status)

    def _get_path(self):
        query = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(query)
        raw = params.get("path", [""])[0]
        decoded = urllib.parse.unquote(raw)
        if not decoded:
            decoded = ROOT_DIR
        return os.path.normpath(decoded)

    def _parse_size(self, size):
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024:
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{size:.1f} PB"

    def _parse_time(self, ts):
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(length) if length else b""

    def _get_mime(self, name):
        mime, _ = mimetypes.guess_type(name)
        return mime or "application/octet-stream"

    def _is_safe_path(self, path):
        return os.path.exists(path)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/vendor/"):
            self._serve_vendor(parsed.path)
            return
        if parsed.path == "/api/terminal":
            self._handle_terminal()
            return
        if self.path.startswith("/api/"):
            if self.path in ("/api/login", "/api/check-auth"):
                self._handle_api_get()
                return
            if not self._check_auth():
                self._send_error("Authentication required", 401)
                return
            self._handle_api_get()
        else:
            self._serve_frontend()

    def _serve_vendor(self, url_path):
        name = os.path.basename(url_path)
        if name not in VENDOR_FILES:
            self._send_error("Not found", 404)
            return
        path = os.path.join(VENDOR_DIR, name)
        real_vendor = os.path.realpath(VENDOR_DIR)
        real_path = os.path.realpath(path)
        if real_path != os.path.join(real_vendor, name):
            self._send_error("Not found", 404)
            return
        try:
            with open(real_path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            self._send_error("Not found", 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", VENDOR_FILES[name])
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def _handle_terminal(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        token = params.get("token", [""])[0]
        if not _validate_session(token):
            self._send_error("Authentication required", 401)
            return
        upgrade = (self.headers.get("Upgrade") or "").lower()
        if upgrade != "websocket":
            self._send_error("WebSocket upgrade required", 400)
            return
        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            self._send_error("Missing Sec-WebSocket-Key", 400)
            return
        if not _acquire_terminal_slot():
            self._send_error("Too many terminal sessions", 503)
            return
        cwd = _resolve_cwd(params.get("cwd", [""])[0])
        try:
            cols = int(params.get("cols", ["80"])[0])
            rows = int(params.get("rows", ["24"])[0])
        except ValueError:
            cols, rows = 80, 24
        proc = None
        master_fd = None
        headers_sent = False
        try:
            proc, master_fd = _spawn_shell(cwd, cols, rows)
            accept = _ws_accept_key(key)
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.end_headers()
            self.close_connection = True
            self.wfile.flush()
            headers_sent = True
            self._pump_terminal(self.connection, proc, master_fd)
        except Exception as e:
            print(f"[OAKManager] Terminal error: {e}")
            if not headers_sent:
                try:
                    self._send_error("Failed to start terminal", 500)
                except Exception:
                    pass
        finally:
            _kill_shell(proc, master_fd)
            _release_terminal_slot()

    def _pump_terminal(self, sock, proc, master_fd):
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        sock.settimeout(None)
        try:
            flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
            fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        except OSError:
            pass
        buf = bytearray()
        try:
            while True:
                try:
                    readable, _, _ = select.select([sock, master_fd], [], [], 0.5)
                except (ValueError, OSError):
                    break
                if master_fd in readable:
                    try:
                        data = os.read(master_fd, 8192)
                    except BlockingIOError:
                        data = None
                    except OSError:
                        data = b""
                    if data is None:
                        pass
                    elif not data:
                        break
                    else:
                        _ws_send(sock, data, 0x2)
                if sock in readable:
                    try:
                        chunk = sock.recv(65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    while True:
                        frame = _ws_parse_frame(buf)
                        if frame is None:
                            break
                        opcode, payload, rest = frame
                        buf = bytearray(rest)
                        if opcode == 0x8:
                            try:
                                _ws_send(sock, payload, 0x8)
                            except OSError:
                                pass
                            return
                        if opcode == 0x9:
                            _ws_send(sock, payload, 0xA)
                            continue
                        if opcode == 0xA:
                            continue
                        if opcode in (0x1, 0x2):
                            self._terminal_input(master_fd, opcode, payload)
                if proc.poll() is not None and not readable:
                    try:
                        leftover = os.read(master_fd, 8192)
                    except (BlockingIOError, OSError):
                        leftover = b""
                    if leftover:
                        try:
                            _ws_send(sock, leftover, 0x2)
                        except OSError:
                            pass
                    break
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            try:
                _ws_send(sock, b"", 0x8)
            except OSError:
                pass

    def _terminal_input(self, master_fd, opcode, payload):
        if opcode == 0x1:
            try:
                msg = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                os.write(master_fd, payload)
                return
            if isinstance(msg, dict) and msg.get("type") == "resize":
                try:
                    _set_winsize(master_fd, msg.get("rows", 24), msg.get("cols", 80))
                except (OSError, TypeError, ValueError):
                    pass
                return
            os.write(master_fd, payload)
            return
        os.write(master_fd, payload)

    def _serve_frontend(self):
        try:
            with open(FRONTEND_PATH, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(content)
        except FileNotFoundError:
            self._send_error("Frontend not found", 404)

    def _handle_api_get(self):
        try:
            if self.path == "/api/home":
                self._send_json({"home": os.path.expanduser("~")})
                return
            if self.path == "/api/check-auth":
                ok = self._check_auth()
                self._send_json({"authenticated": ok, "auth_enabled": bool(AUTH_PASSWORD)})
                return
            if self.path == "/api/settings":
                self._handle_get_settings()
                return
            if self.path.startswith("/api/download-status"):
                self._handle_download_status()
                return
            path = self._get_path()
            if self.path.startswith("/api/download?"):
                self._handle_download(path)
                return
            if self.path.startswith("/api/search"):
                self._handle_search()
                return
            self._handle_list(path)
        except Exception as e:
            self._send_error(str(e), 500)

    def _handle_download(self, path):
        if not os.path.isfile(path):
            self._send_error("Not a file", 404)
            return
        size = os.path.getsize(path)
        name = os.path.basename(path)
        mime = self._get_mime(name)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(size))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def _handle_search(self):
        query = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(query)
        term = params.get("q", [""])[0].lower()
        base = params.get("path", ["/"])[0]
        results = []
        try:
            for root, dirs, files in os.walk(os.path.normpath(base)):
                for name in files + dirs:
                    if term in name.lower():
                        full = os.path.join(root, name)
                        try:
                            st = os.stat(full)
                            results.append({
                                "name": name,
                                "path": full,
                                "size": st.st_size,
                                "modified": st.st_mtime,
                                "is_dir": os.path.isdir(full),
                            })
                        except:
                            pass
                if len(results) >= 100:
                    break
        except:
            pass
        # sort by modified date descending
        results.sort(key=lambda x: x["modified"], reverse=True)
        for r in results:
            r["size"] = self._parse_size(r["size"])
            r["modified"] = self._parse_time(r["modified"])
        self._send_json({"items": results})

    def _handle_list(self, path):
        if not os.path.exists(path):
            self._send_error("Path not found", 404)
            return
        if os.path.isfile(path):
            st = os.stat(path)
            info = {
                "name": os.path.basename(path),
                "path": path,
                "size": self._parse_size(st.st_size),
                "modified": self._parse_time(st.st_mtime),
                "is_dir": False,
                "parent": os.path.dirname(path),
            }
            self._send_json(info)
            return
        items = []
        try:
            entries = sorted(os.listdir(path), key=lambda x: (not os.path.isdir(os.path.join(path, x)), x.lower()))
        except PermissionError:
            self._send_error("Permission denied", 403)
            return
        for entry in entries:
            full = os.path.join(path, entry)
            try:
                st = os.stat(full)
                items.append({
                    "name": entry,
                    "path": full,
                    "size": self._parse_size(st.st_size) if os.path.isfile(full) else "-",
                    "modified": self._parse_time(st.st_mtime),
                    "is_dir": os.path.isdir(full),
                })
            except:
                items.append({
                    "name": entry,
                    "path": full,
                    "size": "?",
                    "modified": "?",
                    "is_dir": os.path.isdir(full),
                })
        parent = os.path.dirname(path)
        if path == "/":
            parent = None
        info = {
            "name": os.path.basename(path) or "/",
            "path": path,
            "parent": parent,
            "items": items,
        }
        self._send_json(info)

    def do_POST(self):
        try:
            if self.path == "/api/login":
                self._handle_login()
                return
            if not self._check_auth():
                self._send_error("Authentication required", 401)
                return
            if self.path == "/api/logout":
                self._handle_logout()
            elif self.path == "/api/mkdir":
                self._handle_mkdir()
            elif self.path == "/api/touch":
                self._handle_touch()
            elif self.path == "/api/rename":
                self._handle_rename()
            elif self.path == "/api/delete":
                self._handle_delete()
            elif self.path == "/api/move":
                self._handle_move()
            elif self.path == "/api/copy":
                self._handle_copy()
            elif self.path == "/api/upload":
                self._handle_upload()
            elif self.path == "/api/paste":
                self._handle_paste()
            elif self.path == "/api/download-url":
                self._handle_download_url()
            elif self.path == "/api/change-password":
                self._handle_change_password()
            else:
                self._send_error("Unknown endpoint", 404)
        except Exception as e:
            self._send_error(str(e), 500)

    def _get_json_body(self):
        body = self._read_body()
        return json.loads(body.decode()) if body else {}

    def _handle_mkdir(self):
        data = self._get_json_body()
        path = data.get("path", "")
        if not path:
            self._send_error("Path required")
            return
        try:
            os.makedirs(path, exist_ok=True)
        except PermissionError:
            self._send_error(f"Permission denied: {path}", 403)
            return
        except OSError as e:
            self._send_error(str(e), 500)
            return
        self._send_json({"success": True, "path": path})

    def _handle_touch(self):
        data = self._get_json_body()
        path = data.get("path", "")
        if not path:
            self._send_error("Path required")
            return
        if os.path.exists(path):
            self._send_error("File already exists")
            return
        parent = os.path.dirname(path)
        try:
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "wb"):
                pass
        except PermissionError:
            self._send_error(f"Permission denied: {parent or path}", 403)
            return
        except OSError as e:
            self._send_error(str(e), 500)
            return
        self._send_json({"success": True, "path": path})

    def _handle_rename(self):
        data = self._get_json_body()
        old = data.get("oldPath", "")
        new = data.get("newPath", "")
        if not old or not new:
            self._send_error("oldPath and newPath required")
            return
        if os.path.exists(new):
            self._send_error("Target already exists")
            return
        os.rename(old, new)
        self._send_json({"success": True})

    def _handle_delete(self):
        data = self._get_json_body()
        path = data.get("path", "")
        if not path:
            self._send_error("Path required")
            return
        if os.path.isfile(path):
            os.remove(path)
        elif os.path.isdir(path):
            shutil.rmtree(path)
        else:
            self._send_error("Path not found", 404)
            return
        self._send_json({"success": True})

    def _handle_move(self):
        data = self._get_json_body()
        src = data.get("source", "")
        dst = data.get("destination", "")
        if not src or not dst:
            self._send_error("source and destination required")
            return
        if os.path.exists(dst):
            self._send_error("Destination already exists")
            return
        shutil.move(src, dst)
        self._send_json({"success": True})

    def _handle_copy(self):
        data = self._get_json_body()
        src = data.get("source", "")
        dst = data.get("destination", "")
        if not src or not dst:
            self._send_error("source and destination required")
            return
        if os.path.exists(dst):
            self._send_error("Destination already exists")
            return
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        self._send_json({"success": True})

    def _parse_multipart_form(self, body, content_type):
        if not content_type.lower().startswith("multipart/form-data"):
            raise ValueError("Expected multipart form data")
        headers = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n"
        msg = BytesParser(policy=policy.default).parsebytes(headers.encode() + body)
        fields = {}
        files = []
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                payload = b""
            filename = part.get_filename()
            if filename:
                files.append((name, os.path.basename(filename), payload))
            else:
                fields[name] = payload.decode("utf-8", errors="replace").strip()
        return fields, files

    def _handle_upload(self):
        content_type = self.headers.get("Content-Type", "")
        body = self._read_body()
        try:
            fields, files = self._parse_multipart_form(body, content_type)
        except ValueError as e:
            self._send_error(str(e))
            return

        dest_path = fields.get("path")
        file_data = None
        filename = None
        for name, fname, data in files:
            if name in ("file", "files"):
                filename = fname
                file_data = data
                break

        if file_data is None or not filename or not dest_path:
            self._send_error("Missing file or path data")
            return

        dest = os.path.join(dest_path, filename)
        try:
            os.makedirs(dest_path, exist_ok=True)
            with open(dest, "wb") as f:
                f.write(file_data)
        except PermissionError:
            self._send_error(f"Permission denied: {dest_path}", 403)
            return
        except OSError as e:
            self._send_error(str(e), 500)
            return
        self._send_json({"success": True, "path": dest})

    def _handle_paste(self):
        data = self._get_json_body()
        action = data.get("action", "copy")
        sources = data.get("sources", [])
        dest = data.get("destination", "")
        if not sources or not dest:
            self._send_error("sources and destination required")
            return
        results = []
        for src in sources:
            name = os.path.basename(src)
            dst = os.path.join(dest, name)
            if os.path.exists(dst):
                base, ext = os.path.splitext(name)
                idx = 1
                while os.path.exists(os.path.join(dest, f"{base} ({idx}){ext}")):
                    idx += 1
                dst = os.path.join(dest, f"{base} ({idx}){ext}")
            try:
                if action == "copy":
                    if os.path.isdir(src):
                        shutil.copytree(src, dst)
                    else:
                        shutil.copy2(src, dst)
                else:
                    shutil.move(src, dst)
                results.append({"src": src, "dst": dst, "success": True})
            except Exception as e:
                results.append({"src": src, "dst": dst, "success": False, "error": str(e)})
        self._send_json({"success": True, "results": results})

    def _validate_remote_url(self, url):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("Only http and https URLs are allowed")
        if not parsed.hostname:
            raise ValueError("Invalid URL")
        host = parsed.hostname.lower()
        if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
            raise ValueError("Local addresses are not allowed")
        try:
            addr = ipaddress.ip_address(host)
            if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
                raise ValueError("Private or reserved addresses are not allowed")
        except ValueError as e:
            if "does not appear to be an IPv4 or IPv6 address" not in str(e):
                raise
            for info in socket.getaddrinfo(host, None):
                addr = ipaddress.ip_address(info[4][0])
                if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
                    raise ValueError("Private or reserved addresses are not allowed")

    def _filename_from_content_disposition(self, header):
        if not header:
            return None
        for part in header.split(";"):
            part = part.strip()
            if part.lower().startswith("filename*="):
                value = part.split("=", 1)[1].strip().strip('"')
                if "''" in value:
                    value = value.split("''", 1)[1]
                return os.path.basename(urllib.parse.unquote(value))
            if part.lower().startswith("filename="):
                value = part.split("=", 1)[1].strip().strip('"')
                return os.path.basename(value)
        return None

    def _unique_dest_path(self, dest_dir, filename):
        dest = os.path.join(dest_dir, filename)
        if not os.path.exists(dest):
            return dest
        base, ext = os.path.splitext(filename)
        idx = 1
        while os.path.exists(os.path.join(dest_dir, f"{base} ({idx}){ext}")):
            idx += 1
        return os.path.join(dest_dir, f"{base} ({idx}){ext}")

    def _normalize_url(self, url):
        parsed = urllib.parse.urlparse(url)
        if "huggingface.co" in parsed.netloc and "/blob/" in parsed.path:
            path = parsed.path.replace("/blob/", "/resolve/", 1)
            return urllib.parse.urlunparse(parsed._replace(path=path))
        return url

    def _update_job(self, job_id, **fields):
        with DOWNLOAD_JOBS_LOCK:
            if job_id in DOWNLOAD_JOBS:
                DOWNLOAD_JOBS[job_id].update(fields)

    def _run_download_job(self, job_id, url, dest_dir, filename, token=None):
        dest = None
        try:
            self._update_job(job_id, status="running")
            url = self._normalize_url(url)
            self._validate_remote_url(url)
            headers = {"User-Agent": "OAKManager/1.0"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            req = urllib.request.Request(url, headers=headers)
            print(f"[OAKManager] Download started: {url} -> {dest_dir}")
            with urllib.request.urlopen(req, timeout=60) as response:
                total = response.headers.get("Content-Length")
                total_bytes = int(total) if total else None
                self._update_job(job_id, total_bytes=total_bytes)

                if not filename:
                    filename = self._filename_from_content_disposition(
                        response.headers.get("Content-Disposition")
                    )
                if not filename:
                    filename = os.path.basename(urllib.parse.unquote(urllib.parse.urlparse(url).path))
                if not filename or filename in (".", "/"):
                    filename = "download"

                dest = self._unique_dest_path(dest_dir, filename)
                self._update_job(job_id, filename=os.path.basename(dest), path=dest)
                downloaded = 0
                with open(dest, "wb") as f:
                    while True:
                        chunk = response.read(1024 * 64)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        self._update_job(job_id, bytes_downloaded=downloaded)

            print(f"[OAKManager] Download complete: {dest} ({downloaded} bytes)")
            self._update_job(job_id, status="completed", bytes_downloaded=downloaded)
        except Exception as e:
            print(f"[OAKManager] Download failed: {url} ({e})")
            if dest and os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
            self._update_job(job_id, status="failed", error=str(e))

    def _handle_download_status(self):
        query = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(query)
        job_id = params.get("job_id", [""])[0]
        if not job_id:
            self._send_error("job_id required")
            return
        with DOWNLOAD_JOBS_LOCK:
            job = DOWNLOAD_JOBS.get(job_id)
        if not job:
            self._send_error("Download job not found", 404)
            return
        self._send_json(dict(job))

    def _handle_download_url(self):
        data = self._get_json_body()
        url = data.get("url", "").strip()
        dest_dir = data.get("destination", "").strip()
        filename = data.get("filename", "").strip()
        token = data.get("token", "").strip()

        if not url or not dest_dir:
            self._send_error("url and destination required")
            return
        if not os.path.isdir(dest_dir):
            self._send_error("Destination directory not found", 404)
            return

        try:
            url = self._normalize_url(url)
            self._validate_remote_url(url)
        except ValueError as e:
            self._send_error(str(e))
            return

        job_id = str(uuid.uuid4())
        with DOWNLOAD_JOBS_LOCK:
            DOWNLOAD_JOBS[job_id] = {
                "id": job_id,
                "status": "pending",
                "url": url,
                "destination": dest_dir,
                "filename": filename or None,
                "path": None,
                "bytes_downloaded": 0,
                "total_bytes": None,
                "error": None,
            }

        thread = threading.Thread(
            target=self._run_download_job,
            args=(job_id, url, dest_dir, filename, token or None),
            daemon=True,
        )
        thread.start()
        self._send_json({"success": True, "job_id": job_id})

    def _check_auth(self):
        auth = self.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        return _validate_session(token)

    def _login_client_ip(self):
        return self.client_address[0] if self.client_address else "unknown"

    def _login_rate_state(self, ip):
        """Returns (locked_out_for_seconds, attempts_left). Prunes stale entries."""
        now = time.time()
        with LOGIN_ATTEMPTS_LOCK:
            for key in [k for k, v in LOGIN_ATTEMPTS.items() if v["locked_until"] < now and not v["attempts"]]:
                del LOGIN_ATTEMPTS[key]
            entry = LOGIN_ATTEMPTS.get(ip)
            if entry is None:
                return 0, LOGIN_MAX_ATTEMPTS
            if entry["locked_until"] > now:
                return int(entry["locked_until"] - now), 0
            entry["attempts"] = [t for t in entry["attempts"] if now - t < LOGIN_WINDOW_SECONDS]
            if not entry["attempts"]:
                del LOGIN_ATTEMPTS[ip]
                return 0, LOGIN_MAX_ATTEMPTS
            return 0, LOGIN_MAX_ATTEMPTS - len(entry["attempts"])

    def _login_record_failure(self, ip):
        now = time.time()
        with LOGIN_ATTEMPTS_LOCK:
            entry = LOGIN_ATTEMPTS.setdefault(ip, {"attempts": [], "locked_until": 0})
            entry["attempts"] = [t for t in entry["attempts"] if now - t < LOGIN_WINDOW_SECONDS]
            entry["attempts"].append(now)
            if len(entry["attempts"]) >= LOGIN_MAX_ATTEMPTS:
                entry["locked_until"] = now + LOGIN_LOCKOUT_SECONDS

    def _handle_login(self):
        ip = self._login_client_ip()
        locked_for, _ = self._login_rate_state(ip)
        if locked_for > 0:
            self.send_response(429)
            self.send_header("Retry-After", str(locked_for))
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(json.dumps({
                "error": f"Too many failed attempts. Try again in {locked_for} seconds."
            }).encode())
            return
        data = self._get_json_body()
        password = data.get("password", "")
        if password == AUTH_PASSWORD:
            with LOGIN_ATTEMPTS_LOCK:
                LOGIN_ATTEMPTS.pop(ip, None)
            session_id = str(uuid.uuid4())
            with SESSIONS_LOCK:
                SESSIONS[session_id] = time.time()
            self._send_json({"success": True, "token": session_id})
        else:
            self._login_record_failure(ip)
            _, attempts_left = self._login_rate_state(ip)
            self._send_error(
                f"Invalid password. {attempts_left} attempts remaining before lockout.", 403
            )

    def _handle_logout(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
            with SESSIONS_LOCK:
                SESSIONS.pop(token, None)
        self._send_json({"success": True})

    def _handle_get_settings(self):
        self._send_json({
            "version": "1.0",
            "port": PORT,
            "auth_enabled": bool(AUTH_PASSWORD),
            "session_timeout_hours": SESSION_TIMEOUT // 3600,
            "root_dir": ROOT_DIR,
        })

    def _handle_change_password(self):
        global AUTH_PASSWORD
        if not AUTH_PASSWORD:
            self._send_error("Authentication is not enabled", 400)
            return
        data = self._get_json_body()
        current = data.get("current_password", "")
        new_password = data.get("new_password", "")
        if current != AUTH_PASSWORD:
            self._send_error("Current password is incorrect", 403)
            return
        if len(new_password) < 6:
            self._send_error("New password must be at least 6 characters", 400)
            return
        AUTH_PASSWORD = new_password
        _save_auth_password(new_password)
        auth = self.headers.get("Authorization", "")
        current_token = auth[7:] if auth.startswith("Bearer ") else None
        with SESSIONS_LOCK:
            SESSIONS.clear()
            if current_token:
                SESSIONS[current_token] = time.time()
        self._send_json({"success": True})

    def log_message(self, format, *args):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/terminal":
            print("[OAKManager] GET /api/terminal")
            return
        print(f"[OAKManager] {args[0]}" if args else "")


def main():
    global AUTH_PASSWORD
    if not AUTH_PASSWORD:
        if os.path.exists(AUTH_FILE):
            with open(AUTH_FILE) as f:
                AUTH_PASSWORD = f.read().strip()
        else:
            AUTH_PASSWORD = DEFAULT_PASSWORD
            _save_auth_password(AUTH_PASSWORD)
            print(f"[OAKManager] Default password set to: {AUTH_PASSWORD}")
            print(f"[OAKManager] Auth password saved to {AUTH_FILE}")

    header_auth = " [AUTH ENABLED]" if AUTH_PASSWORD else " [NO AUTH]"
    print(f"""
  ╔══════════════════════════════════════╗
  ║        OAKManager v1.0{header_auth[:19]:19s}║
  ║  Modern File Explorer                ║
  ║                                      ║
  ║  http://localhost:{PORT}                ║
  ╚══════════════════════════════════════╝
    """)
    server = ThreadingHTTPServer((HOST, PORT), OAKHandler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[OAKManager] Shutting down...")
        server.shutdown()


if __name__ == "__main__":
    main()
