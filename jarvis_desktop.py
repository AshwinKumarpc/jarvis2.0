#!/usr/bin/env python3
"""JARVIS for your laptop (Windows, macOS, Linux).

    python3 jarvis_desktop.py            # opens the JARVIS window in your browser
    python3 jarvis_desktop.py --cli      # text-only, in the terminal

No pip install needed. Voice uses your browser's built-in speech recognition (Chrome or Edge).
"""
import argparse
import json
import os
import queue
import re
import secrets
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import assistant as A

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = secrets.token_urlsafe(24)
PORT = 8765
ASSISTANT = None
EVENT_QUEUES = []
EVENT_LOCK = threading.Lock()
EVENT_LOG = []


def emit(kind, text):
    ev = {"kind": kind, "text": text, "t": int(time.time())}
    EVENT_LOG.append(ev)
    del EVENT_LOG[:-100]
    with EVENT_LOCK:
        for q in EVENT_QUEUES:
            q.put(ev)


SECRET_KEYS = ("hub_key", "anthropic_key")


def public_config():
    c = dict(ASSISTANT.cfg)
    for k in SECRET_KEYS:
        c[k] = "********" if c.get(k) else ""
    return c


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _host_ok(self):
        # Blocks DNS-rebinding: only answer to the exact local host names.
        return self.headers.get("Host", "") in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _token_ok(self, query=""):
        return secrets.compare_digest(self.headers.get("X-Jarvis-Local", "") or
                                      (re.search(r"[?&]token=([^&]+)", query or "") or [None, ""])[1], TOKEN)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, "{}")
        path, _, query = self.path.partition("?")
        if path == "/":
            html = open(os.path.join(HERE, "ui.html"), encoding="utf-8").read().replace("__TOKEN__", TOKEN)
            return self._send(200, html, "text/html; charset=utf-8")
        if not self._token_ok(query):
            return self._send(401, '{"error":"bad token"}')
        if path == "/api/state":
            return self._send(200, json.dumps({
                "connected": ASSISTANT.connected, "configured": bool(ASSISTANT.hub),
                "devices": ASSISTANT.devices(force=True), "config": public_config(),
                "log": EVENT_LOG[-40:]}))
        if path == "/api/events":
            return self._events()
        self._send(404, "{}")

    def _events(self):
        q = queue.Queue()
        with EVENT_LOCK:
            EVENT_QUEUES.append(q)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                try:
                    ev = q.get(timeout=20)
                    self.wfile.write(("data: " + json.dumps(ev) + "\n\n").encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except OSError:
            pass
        finally:
            with EVENT_LOCK:
                if q in EVENT_QUEUES:
                    EVENT_QUEUES.remove(q)

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, "{}")
        path = self.path.partition("?")[0]
        if not self._token_ok():
            return self._send(401, '{"error":"bad token"}')
        n = int(self.headers.get("Content-Length") or 0)
        if path == "/api/send-file":
            return self._send_file(n)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, "{}")
        if path == "/api/ask":
            text = str(body.get("text", ""))[:2000]
            reply = ASSISTANT.handle(text)
            return self._send(200, json.dumps({"reply": reply}))
        if path == "/api/config":
            cfg = ASSISTANT.cfg
            for k in ("hub_url", "device_name", "model", "honorific"):
                if k in body and str(body[k]).strip():
                    cfg[k] = str(body[k]).strip()
            for k in SECRET_KEYS:
                if body.get(k) and body[k] != "********":
                    cfg[k] = str(body[k]).strip()
            for k in ("allow_remote", "allow_sensitive", "web_search"):
                if k in body:
                    cfg[k] = bool(body[k])
            A.save_config(cfg)
            ASSISTANT.start_hub()
            return self._send(200, json.dumps({"ok": True}))
        self._send(404, "{}")

    def _send_file(self, n):
        if not ASSISTANT.hub:
            return self._send(400, '{"error":"no hub"}')
        to = self.headers.get("X-To", "")
        name = os.path.basename(self.headers.get("X-Filename", "file")) or "file"
        tmpdir = tempfile.mkdtemp(prefix="jarvis-up-")
        path = os.path.join(tmpdir, name)
        got = 0
        with open(path, "wb") as f:
            while got < n:
                chunk = self.rfile.read(min(1 << 16, n - got))
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
        try:
            ASSISTANT.send_file_path(path, to)
            emit("remote", "Sent %s." % name)
            self._send(200, '{"ok":true}')
        except Exception as e:
            self._send(500, json.dumps({"error": str(e)}))
        finally:
            try:
                os.remove(path)
                os.rmdir(tmpdir)
            except OSError:
                pass


def main():
    global ASSISTANT, PORT
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--cli", action="store_true", help="text-only mode in the terminal")
    args = ap.parse_args()
    PORT = args.port
    ASSISTANT = A.Assistant(A.load_config(), emit)
    A.save_config(ASSISTANT.cfg)  # persists the generated device id

    if args.cli:
        print("JARVIS (type a request, or 'quit').")
        while True:
            try:
                line = input("> ")
            except (EOFError, KeyboardInterrupt):
                break
            if line.strip().lower() in ("quit", "exit"):
                break
            print(ASSISTANT.handle(line))
        return

    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    url = "http://127.0.0.1:%d/" % PORT
    print("JARVIS is running at", url, "(press Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
