"""JARVIS desktop brain: understands what you say or type, controls this computer, talks to your other
devices through the Hub, and answers questions. Standard library only."""
import collections
import datetime
import difflib
import json
import os
import platform
import re
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import hubproto
import osctl

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".jarvis")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")


def default_config():
    home = os.path.expanduser("~")
    return {
        "device_id": "laptop-" + secrets.token_hex(3),
        "device_name": platform.node() or "Laptop",
        "hub_url": "", "hub_key": "",
        "anthropic_key": "", "model": "claude-haiku-5-5", "web_search": True,
        "allow_remote": True,        # other devices may run everyday commands here (open, lock, volume, media...)
        "allow_sensitive": False,    # other devices may also type, press keys, fetch files, take screenshots, shut down
        "honorific": "sir",
        "download_dir": os.path.join(home, "Downloads", "JARVIS"),
        "search_dirs": [os.path.join(home, d) for d in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music")],
        "shortcuts": {},             # {"morning routine": "C:\\path\\to\\script.bat"}  (you define these, nobody else can)
    }


def load_config():
    cfg = default_config()
    try:
        with open(CONFIG_PATH) as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


SENSITIVE = {"type", "press", "shutdown", "restart", "screenshot", "shortcut", "clipboard_get", "file_request"}
DEVICE_WORDS = {
    "phone": "phone", "mobile": "phone", "cell": "phone", "cellphone": "phone", "smartphone": "phone", "android": "phone",
    "laptop": "laptop", "computer": "laptop", "pc": "laptop", "desktop": "laptop", "mac": "laptop", "macbook": "laptop",
    "tablet": "tablet",
}
KEYS = {"enter": "enter", "return": "enter", "tab": "tab", "escape": "escape", "space": "space", "backspace": "backspace",
        "delete": "delete", "left": "left", "right": "right", "up": "up", "down": "down", "home": "home", "end": "end",
        "page up": "pageup", "page down": "pagedown"}
URL_RE = re.compile(r"^(?:https?://)?(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|in|io|co|edu|gov|ai|dev|app|me|tv)(?:/\S*)?$", re.I)


class Assistant:
    def __init__(self, cfg, emit=lambda kind, text: None):
        self.cfg = cfg
        self.emit = emit
        self.hub = None
        self.connected = False
        self._devices = ([], 0.0)
        self.history = collections.deque(maxlen=8)
        self.start_hub()

    # ------------------------------------------------------------------ hub
    def start_hub(self):
        if self.hub:
            self.hub.stop()
            self.hub = None
        c = self.cfg
        if not (c["hub_url"] and c["hub_key"]):
            return
        self.hub = hubproto.Hub(c["hub_url"], c["hub_key"], c["device_id"], c["device_name"], "laptop")
        self.hub.listen(self.on_message, self._on_state)

    def _on_state(self, ok):
        if ok != self.connected:
            self.connected = ok
            self.emit("status", "Connected to your hub." if ok else "Hub connection lost, retrying...")

    def devices(self, force=False):
        if not self.hub:
            return []
        lst, at = self._devices
        if force or time.time() - at > 5:
            try:
                lst = [d for d in self.hub.devices() if d["id"] != self.cfg["device_id"]]
                self._devices = (lst, time.time())
            except Exception:
                pass
        return lst

    def resolve_device(self, phrase):
        phrase = re.sub(r"^(?:my|the)\s+", "", phrase.strip().lower())
        if not phrase:
            return None
        devs = self.devices()
        kind = DEVICE_WORDS.get(phrase.split()[0]) if phrase.split() else None
        for d in devs:  # exact name
            if d["name"].lower() == phrase:
                return d
        if kind:
            pool = [d for d in devs if d["type"].lower() == kind or (kind == "laptop" and d["type"] in ("desktop", "laptop"))]
            pool.sort(key=lambda d: not d["online"])
            if pool:
                return pool[0]
        best, score = None, 0.0
        for d in devs:
            s = difflib.SequenceMatcher(None, phrase, d["name"].lower()).ratio()
            if s > score:
                best, score = d, s
        return best if score >= 0.7 else None

    def _name_of(self, dev_id):
        for d in self.devices():
            if d["id"] == dev_id:
                return d["name"]
        return dev_id

    # ------------------------------------------------------------------ inbound from other devices
    def on_message(self, sender, typ, body, env):
        who = self._name_of(sender)
        if typ == "result":
            self.emit("remote", "%s: %s" % (who, body.get("text", "")))
        elif typ == "text":
            self.emit("remote", "%s: %s" % (who, body.get("text", "")))
            osctl.notify("JARVIS from " + who, str(body.get("text", ""))[:200])
        elif typ == "clipboard":
            if self.cfg["allow_remote"]:
                ok, _ = osctl.clipboard_set(str(body.get("text", "")))
                self.emit("remote", "%s sent text to your clipboard." % who)
        elif typ == "file.offer":
            threading.Thread(target=self._receive_file, args=(sender, who, body), daemon=True).start()
        elif typ == "cmd":
            threading.Thread(target=self._remote_cmd, args=(sender, who, body, env["id"]), daemon=True).start()
        elif typ == "file.request":
            threading.Thread(target=self._remote_file_request, args=(sender, who, body, env["id"]), daemon=True).start()

    def _reply(self, to, re_id, text):
        try:
            self.hub.send(to, "result", {"re": re_id, "text": text})
        except Exception:
            pass

    def _receive_file(self, sender, who, meta):
        try:
            path = self.hub.download(meta, self.cfg["download_dir"])
            self.emit("remote", "Received %s from %s, saved to %s" % (meta["name"], who, path))
            self.hub.send(sender, "result", {"re": "", "text": "%s received on %s." % (meta["name"], self.cfg["device_name"])})
        except Exception as e:
            self.emit("remote", "File from %s failed: %s" % (who, e))

    def _remote_cmd(self, sender, who, body, env_id):
        text = str(body.get("text", ""))
        self.emit("remote", "%s asked: %s" % (who, text))
        if not self.cfg["allow_remote"]:
            return self._reply(sender, env_id, "Remote control is switched off on %s." % self.cfg["device_name"])
        intent = self.parse_local(text)
        if intent is None:
            return self._reply(sender, env_id, "I didn't understand that.")
        if intent[0] in SENSITIVE and not self.cfg["allow_sensitive"]:
            return self._reply(sender, env_id, "That needs more permission. On %s open JARVIS settings and enable "
                                               "\"Allow my other devices to type, fetch files and take screenshots\"." % self.cfg["device_name"])
        self._reply(sender, env_id, self.run_local(intent, requester=sender))

    def _remote_file_request(self, sender, who, body, env_id):
        if not (self.cfg["allow_remote"] and self.cfg["allow_sensitive"]):
            return self._reply(sender, env_id, "File access from other devices is switched off on %s." % self.cfg["device_name"])
        self._reply(sender, env_id, self.send_file_query(str(body.get("query", "")), sender))

    # ------------------------------------------------------------------ files
    def find_file(self, query):
        q = query.lower().strip()
        newest = re.match(r"^(?:the )?(?:latest|newest|last|most recent|recent)\s+(.*)$", q)
        kinds = {"screenshot": ("Pictures", "Desktop"), "photo": ("Pictures",), "picture": ("Pictures",), "image": ("Pictures",),
                 "download": ("Downloads",), "video": ("Videos",), "song": ("Music",), "music": ("Music",),
                 "document": ("Documents",), "pdf": ("Documents", "Downloads"), "file": ("Downloads", "Documents", "Desktop")}
        exts = {"photo": (".jpg", ".jpeg", ".png", ".heic"), "picture": (".jpg", ".jpeg", ".png", ".heic"),
                "image": (".jpg", ".jpeg", ".png", ".heic", ".gif"), "pdf": (".pdf",), "video": (".mp4", ".mkv", ".mov", ".avi"),
                "song": (".mp3", ".m4a", ".flac", ".wav"), "music": (".mp3", ".m4a", ".flac", ".wav")}
        dirs = self.cfg["search_dirs"]
        files = []
        count = 0
        skip = {"node_modules", "__pycache__", "appdata", "library", "site-packages", ".git"}
        for base in dirs:
            for root, subs, names in os.walk(base):
                subs[:] = [s for s in subs if not s.startswith(".") and s.lower() not in skip
                           and root[len(base):].count(os.sep) < 4]
                for n in names:
                    if n.startswith(".") or n.endswith((".part", ".tmp")):
                        continue
                    p = os.path.join(root, n)
                    files.append(p)
                    count += 1
                if count > 40000:
                    break
        if not files:
            return None
        if newest:
            what = newest.group(1)
            word = next((k for k in kinds if k in what), None)
            pool = files
            if word:
                keys = [d.lower() for d in kinds[word]]
                sub = [f for f in files if any(k in f.lower() for k in keys)]
                if word == "screenshot":
                    sub = [f for f in files if "screenshot" in os.path.basename(f).lower() or "screen shot" in os.path.basename(f).lower()] or sub
                if word in exts:
                    sub = [f for f in sub if f.lower().endswith(exts[word])]
                pool = sub or files
            try:
                return max(pool, key=os.path.getmtime)
            except (ValueError, OSError):
                return None
        tokens = [t for t in re.split(r"[^a-z0-9]+", q) if t]
        best, best_score = None, 0.0
        for p in files:
            stem = os.path.splitext(os.path.basename(p))[0].lower()
            stem_tokens = set(t for t in re.split(r"[^a-z0-9]+", stem) if t)
            cover = sum(1 for t in tokens if t in stem) / max(1, len(tokens))
            ratio = difflib.SequenceMatcher(None, q, stem).ratio()
            score = max(cover * 0.95, ratio) + (0.05 if q in stem else 0)
            if score > best_score:
                best, best_score = p, score
        return best if best_score >= 0.55 else None

    def send_file_path(self, path, to_id):
        meta = self.hub.upload(path)
        self.hub.send(to_id, "file.offer", meta)
        return meta

    def send_file_query(self, query, to_id):
        path = self.find_file(query)
        if not path:
            return "I couldn't find a file called %s on %s." % (query, self.cfg["device_name"])
        self.send_file_path(path, to_id)
        return "Sending %s from %s." % (os.path.basename(path), self.cfg["device_name"])

    # ------------------------------------------------------------------ understanding
    def parse_local(self, text):
        t = self._clean(text)
        low = t.lower()
        for name in self.cfg["shortcuts"]:
            if low == name.lower() or low == "run " + name.lower():
                return ("shortcut", name)
        if re.match(r"^(?:lock)(?: the)?(?: computer| laptop| pc| screen)?$", low):
            return ("lock", None)
        if re.match(r"^(?:sleep|go to sleep|suspend)(?: the)?(?: computer| laptop| pc)?$", low):
            return ("sleep", None)
        if re.match(r"^(?:shut ?down|power off|turn off)(?: the)?(?: computer| laptop| pc)?$", low):
            return ("shutdown", None)
        if re.match(r"^(?:restart|reboot)(?: the)?(?: computer| laptop| pc)?$", low):
            return ("restart", None)
        m = re.match(r"^(?:volume (up|down)|(?:turn|make it) (louder|quieter)|(louder|quieter)|(mute|unmute))$", low)
        if m:
            w = next(g for g in m.groups() if g)
            return ("press", {"up": "volume_up", "louder": "volume_up", "down": "volume_down", "quieter": "volume_down"}.get(w, "mute"))
        m = re.match(r"^(pause|stop|play|resume|next|skip|previous)(?: the)?(?: music| song| video| track)?$", low)
        if m:
            return ("press", {"pause": "play_pause", "stop": "play_pause", "play": "play_pause", "resume": "play_pause",
                              "next": "next", "skip": "next", "previous": "previous"}[m.group(1)])
        m = re.match(r"^(?:press|hit)\s+(.+)$", low)
        if m and m.group(1) in KEYS:
            return ("press", KEYS[m.group(1)])
        m = re.match(r"^(?:type|write|enter text)\s+(.+)$", t, re.I)
        if m:
            return ("type", m.group(1))
        if re.match(r"^(?:take |capture )?(?:a )?screen ?shot(?: of (?:my |the )?(?:screen|computer|laptop))?$", low):
            return ("screenshot", None)
        if re.match(r"^(?:what(?:'s| is) )?(?:in )?(?:my |the )?clipboard$|^read (?:my |the )?clipboard$", low):
            return ("clipboard_get", None)
        if re.match(r"^(?:what(?:'s| is) the time|what time is it|time)$", low):
            return ("time", None)
        if re.match(r"^(?:what(?:'s| is) (?:the |today's )?date|what day is it|date)$", low):
            return ("date", None)
        if "battery" in low:
            return ("battery", None)
        m = re.match(r"^(?:play)\s+(.+?)(?:\s+on youtube)?$", low)
        if m:
            return ("url", "https://www.youtube.com/results?search_query=" + urllib.parse.quote(m.group(1)))
        m = re.match(r"^(?:search(?: the web)?(?: for)?|google|look up)\s+(.+)$", low)
        if m:
            return ("url", "https://www.google.com/search?q=" + urllib.parse.quote(m.group(1)))
        m = re.match(r"^(?:open|go to|visit|launch|start)\s+(?:the\s+)?(.+?)(?:\s+(?:website|site|app|application))?$", t, re.I)
        if m:
            target = m.group(1).strip()
            if URL_RE.match(target.replace(" dot ", ".")):
                return ("url", target.replace(" dot ", "."))
            return ("app", target)
        m = re.match(r"^notify\s+(.+)$", t, re.I)
        if m:
            return ("notify", m.group(1))
        return None

    @staticmethod
    def _clean(text):
        t = text.strip().strip(".,!? ")
        t = re.sub(r"^(?:hey |ok |okay )?jarvis[ ,:]*", "", t, flags=re.I)
        t = re.sub(r"^(?:(?:please|can you|could you|would you|just|kindly)\s+)+", "", t, flags=re.I)
        t = re.sub(r"(?:\s+(?:please|for me|right now|now))+$", "", t, flags=re.I)
        return t.strip(" .,!?")

    def run_local(self, intent, requester=None):
        kind, arg = intent
        if kind == "lock": return osctl.lock()[1]
        if kind == "sleep": return osctl.sleep()[1]
        if kind == "shutdown": return osctl.shutdown(False)[1]
        if kind == "restart": return osctl.shutdown(True)[1]
        if kind == "press": return osctl.press(arg)[1]
        if kind == "type": return osctl.type_text(arg)[1]
        if kind == "url": return osctl.open_url(arg)[1]
        if kind == "app": return osctl.open_app(arg)[1]
        if kind == "notify": return osctl.notify("JARVIS", arg)[1]
        if kind == "battery": return osctl.battery()[1]
        if kind == "time": return "It's " + datetime.datetime.now().strftime("%I:%M %p").lstrip("0") + "."
        if kind == "date": return "Today is " + datetime.datetime.now().strftime("%A, %B %d").replace(" 0", " ") + "."
        if kind == "clipboard_get":
            ok, txt = osctl.clipboard_get()
            return txt[:500] if ok and txt else (txt if not ok else "The clipboard is empty.")
        if kind == "shortcut":
            try:
                import subprocess
                subprocess.Popen(self.cfg["shortcuts"][arg], shell=True)
                return "Running %s." % arg
            except Exception as e:
                return "Could not run %s: %s" % (arg, e)
        if kind == "screenshot":
            path = os.path.join(tempfile.gettempdir(), "jarvis-shot-%d.png" % int(time.time()))
            ok, msg = osctl.screenshot(path)
            if not ok:
                return msg
            if requester and self.hub:
                self.send_file_path(path, requester)
                return "Screenshot sent."
            return "Screenshot saved to " + path
        return "I can't do that here."

    # ------------------------------------------------------------------ main entry
    def handle(self, text):
        """You typed or said something on this laptop. Returns the reply."""
        t = self._clean(text)
        if not t:
            return "Yes, %s?" % self.cfg["honorific"]
        low = t.lower()

        if re.match(r"^(?:which|what|list|show)(?: of)?(?: my)? devices(?: are (?:online|connected))?$|^devices$", low):
            return self._list_devices()
        if re.match(r"^(?:what can you do|help)$", low):
            return ("I can control this computer, control your other devices (\"tell my phone to turn on the flashlight\"), "
                    "move files (\"send the latest screenshot to my phone\", \"get my resume from my phone\"), and answer any question.")

        remote = self._parse_remote(t)
        if remote:
            return remote()

        intent = self.parse_local(t)
        if intent:
            return self.run_local(intent)
        return self.ask_ai(t)

    def _list_devices(self):
        devs = self.devices(force=True)
        if not self.hub:
            return "No hub is set up yet. Add your hub address and key in Settings."
        if not devs:
            return "No other devices have connected yet."
        return "; ".join("%s is %s" % (d["name"], "online" if d["online"] else "offline") for d in devs) + "."

    def _need_hub(self):
        if not self.hub:
            return "Your hub isn't set up yet. Open Settings and enter the hub address and key."
        return None

    def _dev_or_error(self, phrase):
        d = self.resolve_device(phrase)
        if not d:
            return None, "I don't know a device called %s. Say \"devices\" to see them." % phrase
        return d, None

    def _parse_remote(self, t):
        """Returns a callable for cross-device requests, else None."""
        low = t.lower()
        m = re.match(r"^(?:tell|ask|have|make|get)\s+(?:my |the )?(.+?)\s+to\s+(.+)$", t, re.I)
        if m and self._looks_like_device(m.group(1)):
            return lambda: self._remote_cmd_out(m.group(1), m.group(2))
        m = re.match(r"^(?:on|in)\s+(?:my |the )?(.+)$", t, re.I)
        if m:
            words = m.group(1).split()
            for k in (1, 2):
                if len(words) > k and self._looks_like_device(" ".join(words[:k])):
                    return lambda k=k, words=words: self._remote_cmd_out(" ".join(words[:k]), " ".join(words[k:]).lstrip(", "))
        m = re.match(r"^send\s+(?:my |the |a )?clipboard\s+to\s+(?:my |the )?(.+)$", t, re.I)
        if m and self._looks_like_device(m.group(1)):
            return lambda: self._clipboard_out(m.group(1))
        m = re.match(r"^(?:get|fetch|bring|pull|download|grab)\s+(?:me\s+)?(?:my |the |a )?(.+?)\s+from\s+(?:my |the )?(.+)$", t, re.I)
        if m and self._looks_like_device(m.group(2)):
            return lambda: self._fetch_out(m.group(1), m.group(2))
        m = re.match(r"^send\s+(?:me\s+)?(?:my |the |a )?(.+?)\s+from\s+(?:my |the )?(.+?)\s+to\s+(?:my |the )?(.+)$", t, re.I)
        if m and self._looks_like_device(m.group(2)):
            if self._is_me(m.group(3)):
                return lambda: self._fetch_out(m.group(1), m.group(2))
        m = re.match(r"^send\s+(?:my |the |a )?(.+?)\s+to\s+(?:my |the )?(.+)$", t, re.I)
        if m and self._looks_like_device(m.group(2)):
            return lambda: self._send_out(m.group(1), m.group(2))
        return None

    def _is_me(self, phrase):
        p = re.sub(r"^(?:my|the)\s+", "", phrase.strip().lower())
        if p in ("here", "me", "this laptop", "this computer", "this pc", "laptop", "computer", "pc", "desktop"):
            return True
        return p == str(self.cfg.get("device_name", "")).strip().lower()

    def _looks_like_device(self, phrase):
        p = re.sub(r"^(?:my|the)\s+", "", phrase.strip().lower())
        if not p or len(p.split()) > 3:
            return False
        return p.split()[0] in DEVICE_WORDS or self.resolve_device(p) is not None

    def _remote_cmd_out(self, dev_phrase, command):
        err = self._need_hub()
        if err: return err
        dev, err = self._dev_or_error(dev_phrase)
        if err: return err
        try:
            self.hub.send(dev["id"], "cmd", {"text": command})
        except LookupError:
            return "%s hasn't connected to the hub yet." % dev["name"]
        except Exception as e:
            return "I couldn't reach the hub: %s" % e
        return "Asked %s%s. I'll report back." % (dev["name"], "" if dev["online"] else " (it's offline, so it will run when it reconnects)")

    def _clipboard_out(self, dev_phrase):
        err = self._need_hub()
        if err: return err
        dev, err = self._dev_or_error(dev_phrase)
        if err: return err
        ok, txt = osctl.clipboard_get()
        if not ok or not txt:
            return "Your clipboard is empty."
        self.hub.send(dev["id"], "clipboard", {"text": txt[:100000]})
        return "Sent your clipboard to %s." % dev["name"]

    def _send_out(self, what, dev_phrase):
        err = self._need_hub()
        if err: return err
        dev, err = self._dev_or_error(dev_phrase)
        if err: return err
        path = self.find_file(what)
        if not path:
            return "I couldn't find a file matching \"%s\" on this computer." % what
        try:
            self.send_file_path(path, dev["id"])
        except Exception as e:
            return "Sending failed: %s" % e
        return "Sending %s to %s." % (os.path.basename(path), dev["name"])

    def _fetch_out(self, what, dev_phrase):
        err = self._need_hub()
        if err: return err
        dev, err = self._dev_or_error(dev_phrase)
        if err: return err
        try:
            self.hub.send(dev["id"], "file.request", {"query": what})
        except LookupError:
            return "%s hasn't connected to the hub yet." % dev["name"]
        return "Asked %s for %s. It will arrive in %s." % (dev["name"], what, self.cfg["download_dir"])

    # ------------------------------------------------------------------ questions
    def ask_ai(self, question):
        key = self.cfg["anthropic_key"]
        if key:
            reply = self._claude(question, key)
            if reply:
                self.history.append(("user", question))
                self.history.append(("assistant", reply))
                return reply
        ddg = self._duckduckgo(question)
        if ddg:
            return ddg
        osctl.open_url("https://www.google.com/search?q=" + urllib.parse.quote(question))
        return "I opened a web search for that. Add an Anthropic key in Settings and I can answer questions directly."

    def _claude(self, question, key):
        msgs = [{"role": r, "content": c} for r, c in self.history] + [{"role": "user", "content": question}]
        system = ("You are JARVIS, a calm, concise assistant. Answer any question accurately, like a search engine that "
                  "talks. Keep it to a few sentences unless asked for more. Plain text only, no markdown. Today is %s. "
                  "Address the user as \"%s\" occasionally." % (datetime.date.today().isoformat(), self.cfg["honorific"]))
        base = {"model": self.cfg["model"], "max_tokens": 700, "system": system, "messages": msgs}
        attempts = []
        if self.cfg.get("web_search", True):
            attempts.append(dict(base, tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}]))
        attempts.append(base)
        for body in attempts:
            req = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(), {
                "content-type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = json.load(r)
                text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
                if text:
                    return text
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    return "My Anthropic key was rejected. Please check it in Settings."
            except Exception:
                pass
        return None

    def _duckduckgo(self, q):
        try:
            url = "https://api.duckduckgo.com/?q=%s&format=json&no_html=1&skip_disambig=1" % urllib.parse.quote(q)
            with urllib.request.urlopen(url, timeout=10) as r:
                d = json.load(r)
            return d.get("Answer") or d.get("AbstractText") or ((d.get("RelatedTopics") or [{}])[0].get("Text")) or None
        except Exception:
            return None
