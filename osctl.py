"""Controlling this computer: Windows, macOS and Linux. Every function returns (ok: bool, message: str)."""
import ctypes
import os
import platform
import shutil
import subprocess
import time
import webbrowser

SYSTEM = platform.system()  # Windows | Darwin | Linux


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=kw.pop("timeout", 20), **kw)


def _ps(script):
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])


def _osa(script):
    return _run(["osascript", "-e", script])


def have(tool):
    return shutil.which(tool) is not None


# ------------------------------------------------------------------ power
def lock():
    try:
        if SYSTEM == "Windows":
            ctypes.windll.user32.LockWorkStation()
        elif SYSTEM == "Darwin":
            _run(["pmset", "displaysleepnow"])
        elif have("loginctl"):
            _run(["loginctl", "lock-session"])
        elif have("xdg-screensaver"):
            _run(["xdg-screensaver", "lock"])
        else:
            return False, "I don't know how to lock this computer."
        return True, "Locked."
    except Exception as e:
        return False, "Could not lock: %s" % e


def sleep():
    try:
        if SYSTEM == "Windows":
            _ps("Add-Type -Assembly System.Windows.Forms; [System.Windows.Forms.Application]::SetSuspendState('Suspend',$false,$false)")
        elif SYSTEM == "Darwin":
            _run(["pmset", "sleepnow"])
        else:
            _run(["systemctl", "suspend"])
        return True, "Going to sleep."
    except Exception as e:
        return False, "Could not sleep: %s" % e


def shutdown(restart=False):
    try:
        if SYSTEM == "Windows":
            _run(["shutdown", "/r" if restart else "/s", "/t", "15"])
        elif SYSTEM == "Darwin":
            _osa('tell app "System Events" to %s' % ("restart" if restart else "shut down"))
        else:
            _run(["systemctl", "reboot" if restart else "poweroff"])
        return True, "Restarting." if restart else "Shutting down."
    except Exception as e:
        return False, "Could not: %s" % e


# ------------------------------------------------------------------ keys, typing, media
_WIN_VK = {"volume_up": 0xAF, "volume_down": 0xAE, "mute": 0xAD, "next": 0xB0, "previous": 0xB1,
           "stop": 0xB2, "play_pause": 0xB3, "enter": 0x0D, "tab": 0x09, "escape": 0x1B,
           "backspace": 0x08, "space": 0x20, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
           "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22}
_XDO = {"volume_up": "XF86AudioRaiseVolume", "volume_down": "XF86AudioLowerVolume", "mute": "XF86AudioMute",
        "next": "XF86AudioNext", "previous": "XF86AudioPrev", "stop": "XF86AudioStop",
        "play_pause": "XF86AudioPlay", "enter": "Return", "tab": "Tab", "escape": "Escape",
        "backspace": "BackSpace", "space": "space", "left": "Left", "up": "Up", "right": "Right",
        "down": "Down", "delete": "Delete", "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next"}
_MAC_CODE = {"enter": 36, "tab": 48, "escape": 53, "backspace": 51, "space": 49, "left": 123, "right": 124,
             "down": 125, "up": 126, "delete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121}
_MAC_MEDIA = {"volume_up": "output volume (output volume of (get volume settings)) + 10",
              "volume_down": "output volume (output volume of (get volume settings)) - 10"}


def press(key):
    """key: volume_up volume_down mute next previous stop play_pause enter tab escape backspace space arrows..."""
    try:
        if SYSTEM == "Windows":
            vk = _WIN_VK[key]
            u = ctypes.windll.user32
            u.keybd_event(vk, 0, 0, 0)
            u.keybd_event(vk, 0, 2, 0)
        elif SYSTEM == "Darwin":
            if key in _MAC_MEDIA:
                _osa("set volume " + _MAC_MEDIA[key])
            elif key == "mute":
                _osa("set volume with output muted")
            elif key in _MAC_CODE:
                _osa('tell app "System Events" to key code %d' % _MAC_CODE[key])
            else:
                return False, "That key is not supported on this Mac."
        else:
            if have("xdotool"):
                _run(["xdotool", "key", _XDO[key]])
            elif key in ("volume_up", "volume_down", "mute") and have("pactl"):
                arg = {"volume_up": ["set-sink-volume", "@DEFAULT_SINK@", "+5%"],
                       "volume_down": ["set-sink-volume", "@DEFAULT_SINK@", "-5%"],
                       "mute": ["set-sink-mute", "@DEFAULT_SINK@", "toggle"]}[key]
                _run(["pactl"] + arg)
            elif have("playerctl") and key in ("next", "previous", "play_pause", "stop"):
                _run(["playerctl", {"play_pause": "play-pause"}.get(key, key)])
            else:
                return False, "Install xdotool for keyboard control on Linux."
        return True, "Done."
    except Exception as e:
        return False, "Key press failed: %s" % e


def type_text(text):
    try:
        if SYSTEM == "Windows":
            INPUT_KEYBOARD, KEYEVENTF_UNICODE, KEYEVENTF_KEYUP = 1, 4, 2
            class KI(ctypes.Structure):
                _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                            ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]
            class U(ctypes.Union):
                _fields_ = [("ki", KI), ("pad", ctypes.c_byte * 32)]
            class INPUT(ctypes.Structure):
                _fields_ = [("type", ctypes.c_ulong), ("u", U)]
            extra = ctypes.pointer(ctypes.c_ulong(0))
            for ch in text:
                for code in (ord(ch),) if ord(ch) < 0x10000 else (0,):
                    for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
                        i = INPUT(INPUT_KEYBOARD, U(ki=KI(0, code, flags, 0, extra)))
                        ctypes.windll.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(i))
                time.sleep(0.005)
        elif SYSTEM == "Darwin":
            safe = text.replace("\\", "\\\\").replace('"', '\\"')
            _osa('tell app "System Events" to keystroke "%s"' % safe)
        else:
            if not have("xdotool"):
                return False, "Install xdotool for keyboard control on Linux."
            _run(["xdotool", "type", "--delay", "12", "--", text])
        return True, "Typed."
    except Exception as e:
        return False, "Typing failed: %s" % e


# ------------------------------------------------------------------ apps, web
def open_url(url):
    try:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        webbrowser.open(url)
        return True, "Opened."
    except Exception as e:
        return False, "Could not open: %s" % e


def open_app(name):
    try:
        if SYSTEM == "Windows":
            r = _ps("Start-Process '%s'" % name.replace("'", "''"))
            if r.returncode != 0:
                r = _run(["cmd", "/c", "start", "", name])
            return (r.returncode == 0), ("Opening %s." % name if r.returncode == 0 else "I couldn't find %s." % name)
        if SYSTEM == "Darwin":
            r = _run(["open", "-a", name])
            return (r.returncode == 0), ("Opening %s." % name if r.returncode == 0 else "I couldn't find %s." % name)
        exe = shutil.which(name) or shutil.which(name.lower().replace(" ", "-"))
        if exe:
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True, "Opening %s." % name
        if have("gtk-launch"):
            r = _run(["gtk-launch", name.lower().replace(" ", "-")])
            if r.returncode == 0:
                return True, "Opening %s." % name
        return False, "I couldn't find %s." % name
    except Exception as e:
        return False, "Could not open %s: %s" % (name, e)


# ------------------------------------------------------------------ screenshot, clipboard, notify
def screenshot(path):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if SYSTEM == "Windows":
            _ps("Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
                "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
                "$g=[System.Drawing.Graphics]::FromImage($bmp);"
                "$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size);"
                "$bmp.Save('%s')" % path.replace("'", "''"))
        elif SYSTEM == "Darwin":
            _run(["screencapture", "-x", path])
        else:
            for cmd in (["gnome-screenshot", "-f", path], ["scrot", path], ["import", "-window", "root", path],
                        ["grim", path], ["spectacle", "-b", "-n", "-o", path]):
                if have(cmd[0]):
                    _run(cmd)
                    break
            else:
                return False, "Install scrot or gnome-screenshot to take screenshots."
        return os.path.exists(path), ("Screenshot taken." if os.path.exists(path) else "Screenshot failed.")
    except Exception as e:
        return False, "Screenshot failed: %s" % e


def clipboard_get():
    try:
        if SYSTEM == "Windows":
            return True, _ps("Get-Clipboard").stdout.strip()
        if SYSTEM == "Darwin":
            return True, _run(["pbpaste"]).stdout
        for cmd in (["wl-paste"], ["xclip", "-selection", "clipboard", "-o"], ["xsel", "-b", "-o"]):
            if have(cmd[0]):
                return True, _run(cmd).stdout
        return False, "Install xclip to use the clipboard on Linux."
    except Exception as e:
        return False, str(e)


def clipboard_set(text):
    try:
        if SYSTEM == "Windows":
            subprocess.run(["clip"], input=text.encode("utf-16le"), timeout=10)
        elif SYSTEM == "Darwin":
            subprocess.run(["pbcopy"], input=text.encode(), timeout=10)
        else:
            for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-b", "-i"]):
                if have(cmd[0]):
                    subprocess.run(cmd, input=text.encode(), timeout=10)
                    break
            else:
                return False, "Install xclip to use the clipboard on Linux."
        return True, "Copied to the clipboard."
    except Exception as e:
        return False, str(e)


def notify(title, text):
    try:
        if SYSTEM == "Darwin":
            _osa('display notification "%s" with title "%s"' % (text.replace('"', "'"), title.replace('"', "'")))
        elif SYSTEM == "Linux":
            if have("notify-send"):
                _run(["notify-send", title, text])
        else:
            import threading
            threading.Thread(target=lambda: ctypes.windll.user32.MessageBoxW(0, text, title, 0x40 | 0x1000),
                             daemon=True).start()
        return True, "Shown."
    except Exception as e:
        return False, str(e)


def battery():
    try:
        if SYSTEM == "Darwin":
            return True, _run(["pmset", "-g", "batt"]).stdout.split("\n")[1].strip()
        if SYSTEM == "Linux":
            base = "/sys/class/power_supply"
            for d in os.listdir(base):
                if d.startswith("BAT"):
                    cap = open(os.path.join(base, d, "capacity")).read().strip()
                    st = open(os.path.join(base, d, "status")).read().strip().lower()
                    return True, "Battery is at %s percent, %s." % (cap, st)
            return True, "This computer has no battery."
        out = _ps("(Get-CimInstance Win32_Battery | Select -First 1).EstimatedChargeRemaining").stdout.strip()
        return True, ("Battery is at %s percent." % out) if out else "This computer has no battery."
    except Exception as e:
        return False, "Could not read the battery: %s" % e
