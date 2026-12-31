# JARVIS Suite

One assistant on all your devices: an Android phone app, a laptop app (Windows / macOS / Linux) and a small relay
("Hub") that connects them over the internet.

    phone  <--->  YOUR HUB (https)  <--->  laptop
    "Jarvis, send my latest photo to my laptop"      "Jarvis, tell my phone to turn on the flashlight"

| Folder | What it is |
|---|---|
| `hub/` | The relay server (Python, no dependencies). You host it. |
| `desktop/` | Laptop JARVIS: voice + keyboard, answers questions, controls the laptop, sends/receives files. |
| `android/` | Phone JARVIS: always-listening voice assistant, emergency mode, device link. |
| `tests/` | `test_suite.py` (hub + laptop end-to-end), `jvm/run.sh` (Android parser + crypto checks). |

## 1. Start the Hub (once)

You need a place with a public **https** address. Easiest options:
* **Your laptop + Cloudflare Tunnel / Tailscale Funnel / ngrok** (free): run the hub locally, expose port 8787.
* **A free/cheap cloud host** (Render, Fly.io, Railway, a VPS): deploy `hub/` (a `Dockerfile` is included).
  Put the value printed by `--init` in the environment variable `JARVIS_HUB_AUTH`.

```
cd hub
python3 hub_server.py --init     # prints your HUB KEY. Keep it secret. Same key goes on every device.
python3 hub_server.py            # listens on :8787
```
The hub stores only a hash of the key, forwards messages, and keeps transferred files for 1 hour.
Android requires https for the hub address.

## 2. Laptop

Needs Python 3.8+ and Chrome/Edge (for voice). Run `desktop/start.bat` (Windows) or `desktop/start.sh` (macOS/Linux).
It opens a JARVIS page at `http://127.0.0.1:8765`. Open Settings there, enter the Hub address, Hub key and a device
name. Say "Jarvis ..." (mic button) or just type. Text-only mode: `python3 jarvis_desktop.py --cli`.

* **Any question** ("who won the match", "explain GST") goes to Claude with live web search if you paste an Anthropic
  API key in Settings; otherwise to DuckDuckGo answers, then a browser search.
* Laptop commands: open apps/sites, volume, media keys, lock, sleep, time/date, battery, clipboard, notifications,
  and (if allowed) type text, press keys, screenshot, shutdown.
* Autostart: put a shortcut to `start.bat` in `shell:startup` (Windows), or a Login Item / systemd user service.

## 3. Phone

Build the APK without installing anything: put this folder in a GitHub repo, open the **Actions** tab, run
**Build JARVIS APK**, download `JARVIS-debug-apk`, install it (allow "unknown sources"). Or open `android/` in Android Studio.
In the app: finish the one-time setup list, set a spoken passcode, then fill **Connected devices** (same hub address and key).
Also enable **Share > JARVIS** to push any file to your laptop from any app.

## Things you can say

* "Jarvis, send my latest photo to my laptop." / "...the screenshot..." / "...my resume to my laptop"
* "Jarvis, get my resume from my laptop."  (laptop to phone)
* "Jarvis, tell my laptop to lock the screen." / "On my laptop open YouTube."
* From the laptop: "send the latest screenshot to my phone", "tell my phone to call mom" (needs sensitive permission on the phone), "devices".

## Security model (please read)

* Every message is HMAC-signed with a key derived from the Hub Key; devices ignore anything unsigned, stale, replayed or addressed elsewhere. The hub cannot forge commands.
* Remote control is two-level. **Everyday** (open app, volume, flashlight, questions) is on by default. **Sensitive**
  (calls, SMS, taps, typing, reading notifications, screenshots, shutdown, fetching files) is **off by default** on both laptop and phone; turn it on in Settings.
* Emergency, all-clear and shutdown can never be triggered from another device. Passcodes are stored only as salted hashes.
* Treat the Hub Key like a password: anyone holding it can control your devices to the extent you allowed. Rotating it = run `--init` again and update devices.
* Files pass through the hub in clear (protected only by https in transit) and are deleted after 1 hour.

## Honest limits

* The Android app was written without the Android SDK available, so it has **not been compiled or run on a phone**: it was
  checked by reading, plus JVM tests for the parser and the signing code. Expect to fix a small build error or two; the
  GitHub Actions log will show it. The hub, laptop app and protocol *were* run end-to-end (see `tests/`).
* Android limits what an app can do with the screen off or locked; tapping/typing needs the Accessibility service and may not work on a locked screen. Android 14+ won't auto-start the microphone service after reboot without one tap.
* Finding files by name on the phone works for photos, videos, audio and "latest download" on Android 13+; arbitrary documents need Share > JARVIS.
* Browser voice recognition on the laptop sends audio to your browser vendor's speech service.
* "No limits" is not possible: the phone's own permission screens, the OS, and the rules above still apply, by design.
