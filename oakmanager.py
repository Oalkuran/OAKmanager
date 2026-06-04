#!/usr/bin/env python3
"""OAKManager - Modern File Explorer"""

import os
import json
import shutil
import mimetypes
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime

HOST = "0.0.0.0"
PORT = 8765
ROOT_DIR = "/"
FRONTEND_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend.html")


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
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/api/"):
            self._handle_api_get()
        else:
            self._serve_frontend()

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
            path = self._get_path()
            if self.path.startswith("/api/download"):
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
            if self.path == "/api/mkdir":
                self._handle_mkdir()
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
        os.makedirs(path, exist_ok=True)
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

    def _handle_upload(self):
        body = self._read_body()
        boundary = self.headers.get("Content-Type", "").split("boundary=")
        if len(boundary) < 2:
            self._send_error("Invalid multipart")
            return
        boundary = boundary[1].encode()

        parts = body.split(b"--" + boundary)
        dest_path = None
        file_data = None
        filename = None

        for part in parts:
            if b"Content-Disposition" not in part:
                continue
            header_end = part.find(b"\r\n\r\n")
            if header_end == -1:
                continue
            headers_raw = part[:header_end].decode("utf-8", errors="replace")
            content = part[header_end + 4:]
            content = content.rstrip(b"\r\n--")

            if 'name="path"' in headers_raw:
                dest_path = content.decode("utf-8", errors="replace").strip()
            elif 'name="file"' in headers_raw or 'name="files"' in headers_raw:
                for line in headers_raw.split("\r\n"):
                    if 'filename="' in line:
                        filename = line.split('filename="')[1].split('"')[0]
                        break
                file_data = content

        if not file_data or not filename or not dest_path:
            self._send_error("Missing file or path data")
            return

        dest = os.path.join(dest_path, filename)
        os.makedirs(dest_path, exist_ok=True)
        with open(dest, "wb") as f:
            f.write(file_data)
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

    def log_message(self, format, *args):
        print(f"[OAKManager] {args[0]}" if args else "")


def main():
    print(f"""
  ╔══════════════════════════════════════╗
  ║        OAKManager v1.0               ║
  ║  Modern File Explorer                ║
  ║                                      ║
  ║  http://localhost:{PORT}                ║
  ╚══════════════════════════════════════╝
    """)
    server = HTTPServer((HOST, PORT), OAKHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[OAKManager] Shutting down...")
        server.shutdown()


if __name__ == "__main__":
    main()
