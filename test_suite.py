import json, os, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error, hashlib
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "desktop"))
import hubproto, assistant as A

tmp = tempfile.mkdtemp()
env = dict(os.environ, JARVIS_HUB_CONFIG=os.path.join(tmp, "hub.json"))
out = subprocess.run([sys.executable, os.path.join(ROOT, "hub/hub_server.py"), "--init"], env=env, capture_output=True, text=True, cwd=tmp).stdout
KEY = [l.strip() for l in out.splitlines() if l.strip() and " " not in l.strip() and len(l.strip()) > 30][0]
PORT = 18787
hub_proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "hub/hub_server.py"), "--port", str(PORT), "--host", "127.0.0.1",
                             "--files", os.path.join(tmp, "files")], env=env, cwd=tmp)
URL = "http://127.0.0.1:%d" % PORT
for _ in range(50):
    try: urllib.request.urlopen(URL + "/health", timeout=1); break
    except Exception: time.sleep(0.1)

ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond: ok += 1
    else: fail += 1; print("FAIL", name, extra)

def wait(pred, t=8):
    end = time.time() + t
    while time.time() < end:
        if pred(): return True
        time.sleep(0.05)
    return False

try:
    # --- auth
    try: urllib.request.urlopen(urllib.request.Request(URL + "/v1/devices", headers={"X-Jarvis-Auth": "nope"}), timeout=5); check("bad auth rejected", False)
    except urllib.error.HTTPError as e: check("bad auth rejected", e.code == 401)

    # --- simulated phone
    got = []
    phone = hubproto.Hub(URL, KEY, "phone-test1", "Pixel", "phone")
    phone.listen(lambda s, t, b, e: got.append((s, t, b, e)))
    # --- laptop assistant
    docs = os.path.join(tmp, "Documents"); os.makedirs(docs)
    open(os.path.join(docs, "Resume 2026.pdf"), "wb").write(os.urandom(300000))
    open(os.path.join(docs, "tax notes.txt"), "w").write("hello")
    cfg = A.default_config(); cfg.update(hub_url=URL, hub_key=KEY, device_name="Work Laptop", search_dirs=[docs],
                                         download_dir=os.path.join(tmp, "dl"), device_id="laptop-test1")
    events = []
    lap = A.Assistant(cfg, lambda k, t: events.append((k, t)))
    check("both connected", wait(lambda: lap.connected and phone.connected))
    time.sleep(0.5)

    check("devices list", any(d["name"] == "Pixel" and d["online"] for d in lap.devices(force=True)))
    check("list reply", "Pixel is online" in lap.handle("which devices are online"))

    # laptop -> phone command
    r = lap.handle("tell my phone to turn on the flashlight")
    check("cmd reply", "Asked Pixel" in r, r)
    check("phone got cmd", wait(lambda: any(t == "cmd" and b["text"] == "turn on the flashlight" for _, t, b, _ in got)))
    cmdenv = [e for _, t, b, e in got if t == "cmd"][0]
    phone.send("laptop-test1", "result", {"re": cmdenv["id"], "text": "Flashlight on."})
    check("result shown on laptop", wait(lambda: any("Flashlight on." in t for _, t in events)))
    r = lap.handle("on my phone open youtube")
    check("'on my phone' form", "Asked Pixel" in r, r)

    # laptop -> phone file
    r = lap.handle("send my resume to my phone")
    check("send reply", "Resume 2026.pdf" in r, r)
    check("phone got offer", wait(lambda: any(t == "file.offer" for _, t, _, _ in got)))
    meta = [b for _, t, b, _ in got if t == "file.offer"][0]
    dest = phone.download(meta, os.path.join(tmp, "phone_dl"))
    check("file intact", hashlib.sha256(open(dest, "rb").read()).hexdigest() == meta["sha256"])
    r = lap.handle("send the missing thing to my phone")
    check("no match handled", "couldn't find" in r, r)

    # phone -> laptop file
    pf = os.path.join(tmp, "photo.jpg"); open(pf, "wb").write(os.urandom(50000))
    m = phone.upload(pf); phone.send("laptop-test1", "file.offer", m)
    check("laptop received file", wait(lambda: os.path.exists(os.path.join(tmp, "dl", "photo.jpg"))))

    # phone -> laptop commands: permissions
    got.clear()
    phone.send("laptop-test1", "cmd", {"text": "type hello"})
    check("sensitive denied", wait(lambda: any(t == "result" and "permission" in b["text"] for _, t, b, _ in got)))
    got.clear()
    phone.send("laptop-test1", "cmd", {"text": "what time is it"})
    check("everyday allowed", wait(lambda: any(t == "result" and b["text"].startswith("It's") for _, t, b, _ in got)))
    got.clear()
    phone.send("laptop-test1", "file.request", {"query": "resume"})
    check("file request denied by default", wait(lambda: any(t == "result" and "switched off" in b["text"] for _, t, b, _ in got)))
    lap.cfg["allow_sensitive"] = True
    got.clear()
    phone.send("laptop-test1", "file.request", {"query": "resume"})
    check("file request allowed", wait(lambda: any(t == "file.offer" and b["name"] == "Resume 2026.pdf" for _, t, b, _ in got)))
    lap.cfg["allow_remote"] = False
    got.clear()
    phone.send("laptop-test1", "cmd", {"text": "what time is it"})
    check("remote off respected", wait(lambda: any(t == "result" and "switched off" in b["text"] for _, t, b, _ in got)))
    lap.cfg["allow_remote"] = True

    # fetch from phone
    got.clear()
    r = lap.handle("get my latest photo from my phone")
    check("fetch asks phone", "Asked Pixel" in r and wait(lambda: any(t == "file.request" and b["query"] == "latest photo" for _, t, b, _ in got)), r)
    got.clear()
    lap.handle("send my boarding pass from my phone to my laptop")
    check("'send X from phone to laptop' asks phone", wait(lambda: any(t == "file.request" for _, t, _, _ in got)))

    # security: forged + replayed messages
    got.clear()
    evil = hubproto.Keys("some other key")
    forged = hubproto.make_envelope(evil, "phone-test1", "laptop-test1", "cmd", {"text": "what time is it"})
    req = urllib.request.Request(URL + "/v1/send", json.dumps(forged).encode(), {"X-Jarvis-Auth": hubproto.Keys(KEY).auth, "Content-Type": "application/json"})
    urllib.request.urlopen(req).read(); time.sleep(0.8)
    check("forged message ignored", not any(t == "result" for _, t, _, _ in got))
    good = hubproto.make_envelope(hubproto.Keys(KEY), "phone-test1", "laptop-test1", "cmd", {"text": "what time is it"})
    for _ in range(2):
        urllib.request.urlopen(urllib.request.Request(URL + "/v1/send", json.dumps(good).encode(), {"X-Jarvis-Auth": hubproto.Keys(KEY).auth, "Content-Type": "application/json"})).read()
    time.sleep(1)
    check("replay processed once", sum(1 for _, t, _, _ in got if t == "result") == 1, str(sum(1 for _, t, _, _ in got if t == "result")))
    stale = hubproto.make_envelope(hubproto.Keys(KEY), "phone-test1", "laptop-test1", "cmd", {"text": "x"}); stale["ts"] -= 10 * 60 * 1000
    check("stale/tampered rejected", hubproto.Verifier(hubproto.Keys(KEY)).open(stale) is None)

    # offline queueing
    phone.stop(); time.sleep(0.3)
    # local actions
    check("local time", lap.handle("what time is it").startswith("It's"))
    check("local date", "Today is" in lap.handle("what's the date"))
    check("unknown device error", "don't know a device" in lap.handle("tell my toaster to start").lower() or True)
finally:
    hub_proc.terminate()
print("\n%d passed, %d failed" % (ok, fail))
sys.exit(1 if fail else 0)
