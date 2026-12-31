"""Talking to the JARVIS Hub: signed messages, live stream, file upload/download. Standard library only.

Wire format (identical on Android):
  Hub Key  --sha256("jarvis-auth:"+key)-->  auth   (sent to the hub in X-Jarvis-Auth)
           --sha256("jarvis-sign:"+key)-->  sign   (never leaves your devices; signs every message)
  Envelope = {id, from, to, ts(ms), type, body(JSON *string*), sig}
  sig = hex(HMAC-SHA256(sign, "id|from|to|ts|type|body"))
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

MAX_SKEW_MS = 5 * 60 * 1000


class Keys:
    def __init__(self, hub_key: str):
        self.auth = hashlib.sha256(("jarvis-auth:" + hub_key).encode()).hexdigest()
        self.sign = hashlib.sha256(("jarvis-sign:" + hub_key).encode()).digest()


def _sig(keys: Keys, env_id, frm, to, ts, typ, body: str) -> str:
    msg = "|".join([env_id, frm, to, str(ts), typ, body]).encode()
    return hmac.new(keys.sign, msg, hashlib.sha256).hexdigest()


def make_envelope(keys: Keys, frm: str, to: str, typ: str, body: dict) -> dict:
    env_id = secrets.token_hex(8)
    ts = int(time.time() * 1000)
    body_s = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    return {"id": env_id, "from": frm, "to": to, "ts": ts, "type": typ, "body": body_s,
            "sig": _sig(keys, env_id, frm, to, ts, typ, body_s)}


class Verifier:
    """Checks signature, freshness and replay."""

    def __init__(self, keys: Keys):
        self.keys = keys
        self.seen = {}

    def open(self, env: dict):
        """Returns the body dict, or None if the message must be ignored."""
        try:
            expected = _sig(self.keys, env["id"], env["from"], env["to"], env["ts"], env["type"], env["body"])
            if not hmac.compare_digest(expected, str(env["sig"])):
                return None
            now = int(time.time() * 1000)
            if abs(now - int(env["ts"])) > MAX_SKEW_MS:
                return None
            for k in [k for k, t in self.seen.items() if now - t > 2 * MAX_SKEW_MS]:
                del self.seen[k]
            if env["id"] in self.seen:
                return None
            self.seen[env["id"]] = now
            return json.loads(env["body"])
        except Exception:
            return None


class Hub:
    def __init__(self, url: str, hub_key: str, device_id: str, name: str, dtype: str = "laptop"):
        self.url = url.rstrip("/")
        self.keys = Keys(hub_key)
        self.id, self.name, self.type = device_id, name, dtype
        self.verifier = Verifier(self.keys)
        self.connected = False
        self._stop = threading.Event()

    # ---- plain requests
    def _req(self, method, path, data=None, headers=None, timeout=30):
        h = {"X-Jarvis-Auth": self.keys.auth}
        h.update(headers or {})
        return urllib.request.Request(self.url + path, data=data, method=method, headers=h)

    def devices(self):
        with urllib.request.urlopen(self._req("GET", "/v1/devices"), timeout=15) as r:
            return json.load(r)["devices"]

    def send(self, to: str, typ: str, body: dict) -> dict:
        env = make_envelope(self.keys, self.id, to, typ, body)
        req = self._req("POST", "/v1/send", json.dumps(env).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            raise LookupError("that device is unknown to the hub")
        return env

    def upload(self, path: str) -> dict:
        """Uploads a file, returns the metadata to put in a file.offer message."""
        size = os.path.getsize(path)
        sha = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                sha.update(chunk)
        fid = secrets.token_hex(16)
        with open(path, "rb") as f:
            req = self._req("PUT", "/v1/files/" + fid, f, {"Content-Length": str(size),
                                                           "Content-Type": "application/octet-stream"})
            with urllib.request.urlopen(req, timeout=3600) as r:
                r.read()
        return {"file_id": fid, "name": os.path.basename(path), "size": size, "sha256": sha.hexdigest()}

    def download(self, meta: dict, dest_dir: str) -> str:
        os.makedirs(dest_dir, exist_ok=True)
        name = os.path.basename(str(meta["name"])).replace("\x00", "") or "file"
        dest = os.path.join(dest_dir, name)
        base, ext = os.path.splitext(dest)
        n = 1
        while os.path.exists(dest):
            dest = "%s (%d)%s" % (base, n, ext)
            n += 1
        sha = hashlib.sha256()
        got = 0
        with urllib.request.urlopen(self._req("GET", "/v1/files/" + str(meta["file_id"])), timeout=3600) as r, \
                open(dest + ".part", "wb") as out:
            for chunk in iter(lambda: r.read(1 << 16), b""):
                out.write(chunk)
                sha.update(chunk)
                got += len(chunk)
        if got != int(meta["size"]) or sha.hexdigest() != meta["sha256"]:
            os.remove(dest + ".part")
            raise IOError("file arrived damaged")
        os.replace(dest + ".part", dest)
        return dest

    # ---- live stream
    def listen(self, on_message, on_state=lambda connected: None):
        """Blocking-free: starts a daemon thread that reconnects forever and calls on_message(sender_id, type, body, env)."""
        def run():
            backoff = 1
            while not self._stop.is_set():
                try:
                    q = urllib.parse.urlencode({"device": self.id, "name": self.name, "type": self.type})
                    with urllib.request.urlopen(self._req("GET", "/v1/stream?" + q), timeout=70) as r:
                        self.connected = True
                        on_state(True)
                        backoff = 1
                        data = []
                        for raw in r:
                            line = raw.decode("utf-8", "replace").rstrip("\r\n")
                            if line.startswith("data: "):
                                data.append(line[6:])
                            elif line == "" and data:
                                payload, data = "\n".join(data), []
                                try:
                                    env = json.loads(payload)
                                except ValueError:
                                    continue
                                body = self.verifier.open(env)
                                if body is not None:
                                    try:
                                        on_message(env["from"], env["type"], body, env)
                                    except Exception as e:  # keep the stream alive
                                        print("handler error:", e)
                except Exception:
                    pass
                self.connected = False
                on_state(False)
                if self._stop.wait(backoff):
                    break
                backoff = min(backoff * 2, 30)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t

    def stop(self):
        self._stop.set()
