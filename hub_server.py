#!/usr/bin/env python3
"""
JARVIS Hub: the small relay server that lets your devices talk to each other over the internet.

  python3 hub_server.py --init          # once: makes your Hub Key (put it in every device)
  python3 hub_server.py                 # run the hub (default port 8787)

What it does
  * Keeps a live (Server-Sent Events) connection to each of your devices.
  * Forwards signed messages between them. The hub never sees your Hub Key, only a hash used
    to let devices in; message signatures are checked by the receiving devices, so a hacked hub
    cannot forge commands.
  * Holds files in transit (deleted after 1 hour).

Put it behind HTTPS (Render, Fly.io, a VPS with Caddy, Cloudflare Tunnel...) before using it from the
internet. Standard library only: no pip install needed.
"""
import argparse
import collections
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

CONFIG_FILE = os.environ.get("JARVIS_HUB_CONFIG", "hub_config.json")
MAX_FILE = int(os.environ.get("JARVIS_MAX_FILE_MB", "1024")) * 1024 * 1024
FILE_TTL = 3600
BACKLOG_TTL = 600
FILE_ID_RE = re.compile(r"^[a-f0-9]{16,64}$")


def derive_auth(hub_key: str) -> str:
    return hashlib.sha256(("jarvis-auth:" + hub_key).encode()).hexdigest()


class Hub:
    def __init__(self, auth: str, file_dir: str):
        self.auth = auth
        self.file_dir = file_dir
        os.makedirs(file_dir, exist_ok=True)
        self.lock = threading.Lock()
        self.devices = {}  # id -> dict(name,type,last_seen,conns:set[queue], backlog:deque)
        self.fail_times = collections.deque(maxlen=50)

    def device(self, did):
        d = self.devices.get(did)
        if d is None:
            d = {"name": did, "type": "unknown", "last_seen": 0.0, "conns": set(), "backlog": collections.deque(maxlen=200)}
            self.devices[did] = d
        return d

    def deliver(self, env: dict) -> int:
        """Returns number of devices the message was delivered or queued for."""
        to = env["to"]
        n = 0
        with self.lock:
            targets = [i for i in self.devices if i != env["from"]] if to == "*" else ([to] if to in self.devices else [])
            for t in targets:
                d = self.devices[t]
                if d["conns"]:
                    for q in list(d["conns"]):
                        q.put(env)
                else:
                    d["backlog"].append((time.time(), env))
                n += 1
        return n

    def listing(self):
        now = time.time()
        with self.lock:
            return [
                {"id": i, "name": d["name"], "type": d["type"], "online": bool(d["conns"]), "last_seen": int(d["last_seen"])}
                for i, d in self.devices.items()
                if d["conns"] or now - d["last_seen"] < 7 * 86400
            ]

    def cleanup_loop(self):
        while True:
            time.sleep(60)
            now = time.time()
            try:
                for f in os.listdir(self.file_dir):
                    p = os.path.join(self.file_dir, f)
                    if now - os.path.getmtime(p) > FILE_TTL:
                        os.remove(p)
            except OSError:
                pass


HUB: Hub = None  # set in main


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "JarvisHub/1.0"

    def log_message(self, fmt, *args):
        if os.environ.get("JARVIS_HUB_VERBOSE"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---- helpers
    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authed(self) -> bool:
        got = self.headers.get("X-Jarvis-Auth", "")
        ok = hmac.compare_digest(got, HUB.auth)
        if not ok:
            time.sleep(0.5)  # slow down guessing
            self._json(401, {"error": "unauthorized"})
        return ok

    def _body(self, limit=1 << 20):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("too large")
        return self.rfile.read(n) if n else b""

    # ---- routes
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self._json(200, {"ok": True})
        if not self._authed():
            return
        if u.path == "/v1/devices":
            return self._json(200, {"devices": HUB.listing()})
        if u.path == "/v1/stream":
            return self._stream(parse_qs(u.query))
        m = re.match(r"^/v1/files/([a-f0-9]+)$", u.path)
        if m and FILE_ID_RE.match(m.group(1)):
            return self._download(m.group(1))
        self._json(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        if not self._authed():
            return
        if u.path == "/v1/send":
            try:
                env = json.loads(self._body())
                for k in ("id", "from", "to", "ts", "type", "body", "sig"):
                    if k not in env:
                        raise ValueError("missing " + k)
            except Exception as e:  # noqa
                return self._json(400, {"error": str(e)})
            n = HUB.deliver(env)
            return self._json(200 if n else 404, {"delivered": n})
        self._json(404, {"error": "not found"})

    def do_PUT(self):
        u = urlparse(self.path)
        if not self._authed():
            return
        m = re.match(r"^/v1/files/([a-f0-9]+)$", u.path)
        if not (m and FILE_ID_RE.match(m.group(1))):
            return self._json(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length") or -1)
        if n < 0:
            return self._json(411, {"error": "Content-Length required"})
        if n > MAX_FILE:
            return self._json(413, {"error": "file too large"})
        path = os.path.join(HUB.file_dir, m.group(1))
        tmp = path + ".part"
        got = 0
        with open(tmp, "wb") as f:
            while got < n:
                chunk = self.rfile.read(min(65536, n - got))
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
        if got != n:
            os.remove(tmp)
            self.close_connection = True
            return
        os.replace(tmp, path)
        self._json(200, {"stored": got})

    def _download(self, fid):
        path = os.path.join(HUB.file_dir, fid)
        if not os.path.isfile(path):
            return self._json(404, {"error": "expired or unknown file"})
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _stream(self, qs):
        did = (qs.get("device") or [""])[0]
        if not re.match(r"^[A-Za-z0-9_-]{3,64}$", did):
            return self._json(400, {"error": "bad device id"})
        name = (qs.get("name") or [did])[0][:40]
        dtype = (qs.get("type") or ["unknown"])[0][:20]
        q = queue.Queue()
        with HUB.lock:
            d = HUB.device(did)
            d["name"], d["type"], d["last_seen"] = name, dtype, time.time()
            d["conns"].add(q)
            now = time.time()
            while d["backlog"]:
                ts, env = d["backlog"].popleft()
                if now - ts < BACKLOG_TTL:
                    q.put(env)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    env = q.get(timeout=20)
                    self.wfile.write(("data: " + json.dumps(env) + "\n\n").encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                with HUB.lock:
                    d["last_seen"] = time.time()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with HUB.lock:
                d["conns"].discard(q)
                d["last_seen"] = time.time()


def main():
    global HUB
    ap = argparse.ArgumentParser(description="JARVIS Hub relay")
    ap.add_argument("--init", action="store_true", help="create a new Hub Key and exit")
    ap.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8787")))
    ap.add_argument("--cert", help="TLS certificate (optional; better to use a reverse proxy)")
    ap.add_argument("--key", help="TLS private key")
    ap.add_argument("--files", default=os.environ.get("JARVIS_FILE_DIR", "hub_files"))
    args = ap.parse_args()

    if args.init:
        hub_key = secrets.token_urlsafe(32)
        with open(CONFIG_FILE, "w") as f:
            json.dump({"auth": derive_auth(hub_key)}, f)
        os.chmod(CONFIG_FILE, 0o600)
        print("\nYour HUB KEY (enter it on every device, keep it secret):\n\n    %s\n" % hub_key)
        print("Saved the matching login hash to %s. On a cloud host, set the environment variable" % CONFIG_FILE)
        print("JARVIS_HUB_AUTH=%s\ninstead of using the file." % derive_auth(hub_key))
        return

    auth = os.environ.get("JARVIS_HUB_AUTH")
    if not auth and os.path.exists(CONFIG_FILE):
        auth = json.load(open(CONFIG_FILE)).get("auth")
    if not auth:
        sys.exit("No Hub Key configured. Run:  python3 hub_server.py --init")

    HUB = Hub(auth, args.files)
    threading.Thread(target=HUB.cleanup_loop, daemon=True).start()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    scheme = "http"
    if args.cert and args.key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(args.cert, args.key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        scheme = "https"
    print("JARVIS Hub listening on %s://%s:%d" % (scheme, args.host, args.port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
