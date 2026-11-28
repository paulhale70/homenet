#!/usr/bin/env python3
"""homenet phone feed: sends this Android phone's Wi-Fi readings to homenet on your PC.

Runs in Termux (https://termux.dev, from F-Droid or GitHub) with the Termux:API app. Once:

    pkg install python termux-api
    curl -O http://<PC address>:8765/phone.py
    python phone.py

It asks for the link with the access key that the PC shows (Tools tab), then keeps sending what Android reports
about the phone's own Wi-Fi link every 3 seconds, plus the networks it hears every 30 seconds. Press Ctrl+C to
stop. Only the Python standard library is used.

When the PC can't be reached (out of Wi-Fi range, PC asleep, homenet closed), readings are saved on the phone and
sent once it can be reached again, so the PC's phone log has them with the times they were taken.

    python phone.py --reset       ask for the link again
    python phone.py --update      get the newest copy of this script from the PC
    python phone.py --shortcuts   one-tap home-screen buttons (needs the Termux:Widget app): start the survey
                                  feed, stop it, open the homenet page, survey a room
    python phone.py --room        survey one room: asks for its name, records it with this phone, then shows
                                  the result (starts the feed first if it isn't running)
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

CONFIG = os.path.expanduser("~/.homenet-phone.json")
BACKLOG = os.path.expanduser("~/.homenet-phone-backlog.jsonl")  # readings waiting for the PC
LOCK = os.path.expanduser("~/.homenet-phone.lock")  # only one feed at a time
MAX_BACKLOG = 50_000_000   # bytes kept on the phone (about two days); the oldest go first
BATCH = 1000               # saved readings per request (the PC takes up to 2000)
BATCH_BYTES = 1_500_000    # and up to this much per request (the PC takes 4 MB)
EVERY = 3           # seconds between readings
SCAN_EVERY = 30     # Android allows only about 4 scans per 2 minutes
RETRY_EVERY = 30    # seconds between tries to reach the PC while readings are being saved
LINK = re.compile(r"^\s*(https?://[^/\s]+)/k/([A-Za-z0-9-]{6,40})/?\s*$")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SHORTCUTS = os.path.expanduser("~/.shortcuts")  # where Termux:Widget looks for its widgets
DYNAMIC = os.path.expanduser("~/.termux/widget/dynamic_shortcuts")  # its touch-and-hold app shortcuts
SHELL = "#!/data/data/com.termux/files/usr/bin/bash\n"
NEW_ROOM = "New room..."
ROOM_TIMEOUT = 300  # seconds the room button waits for a room to finish


def termux(cmd, *args, timeout=20):
    """Run a Termux:API command and return its JSON (None if it failed)."""
    try:
        out = subprocess.run([cmd, *args], capture_output=True, text=True, timeout=timeout).stdout
        data = json.loads(out)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if isinstance(data, dict) and "API_ERROR" in data:
        return None
    return data


def ask_link():
    print("On the PC, open homenet's Tools tab (or run: python -m homenet phone key) and type the link here.")
    print("It looks like http://192.168.1.50:8765/k/ABCDE-FGHJK")
    while True:
        try:
            text = input("Link: ")
        except EOFError:
            sys.exit(1)
        m = LINK.match(text)
        if m:
            cfg = {"base": m.group(1), "key": m.group(2)}
            with open(CONFIG, "w") as f:
                json.dump(cfg, f)
            os.chmod(CONFIG, 0o600)
            return cfg
        print("That doesn't look like the link. It ends with /k/ and the key.")


def load_config(reset):
    if not reset:
        try:
            with open(CONFIG) as f:
                cfg = json.load(f)
            if cfg.get("base") and cfg.get("key"):
                return cfg
        except (OSError, ValueError):
            pass
    return ask_link()


def post(cfg, path, body, timeout=8):
    """(status, answer) from the PC; status None when it can't be reached."""
    req = urllib.request.Request(cfg["base"] + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Homenet-Key": cfg["key"]})
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (OSError, ValueError):
        return None, {}


def send(cfg, body):
    """(ok, message, keep): keep means the PC didn't take it but would later, so save it on the phone."""
    # short timeout: on the home network the PC answers in milliseconds, and while it's away (asleep, homenet
    # closed, the firewall dropping packets) every retry would otherwise hold up the readings for 8 s
    status, data = post(cfg, "/api/phone", body, timeout=3)
    if status is None:
        return False, ("can't reach the PC. Is 'python -m homenet web --lan' running there, and is this phone "
                       "on the same Wi-Fi?"), True
    if status == 200:
        return True, data.get("message", "ok"), False
    return False, data.get("message", f"error {status}"), status == 404 or status >= 500


class Backlog:
    """Readings saved while the PC was out of reach: one JSON line each. A side file remembers how far into it the
    PC has received, so sending a batch doesn't rewrite the whole file."""

    def __init__(self, path=BACKLOG, limit=MAX_BACKLOG):
        self.path, self.mark, self.limit = path, path + ".sent", limit
        self.waiting = 0
        try:
            with open(self.path, "rb") as f:
                f.seek(self._offset())
                self.waiting = sum(1 for line in f if line.strip())
        except OSError:
            pass

    def _offset(self):
        try:
            with open(self.mark) as f:
                return int(f.read().strip() or 0)
        except (OSError, ValueError):
            return 0

    def add(self, body):
        with open(self.path, "ab") as f:
            f.write(json.dumps(body, separators=(",", ":")).encode() + b"\n")
        self.waiting += 1
        if os.path.getsize(self.path) > self.limit:
            self._trim()

    def _trim(self):
        """Over the limit: keep the newest three quarters of what hasn't been sent."""
        with open(self.path, "rb") as f:
            f.seek(self._offset())
            lines = [line for line in f if line.strip()]
        lines = lines[len(lines) // 4:]
        tmp = self.path + ".new"
        with open(tmp, "wb") as f:
            f.writelines(lines)
        os.replace(tmp, self.path)
        self._set_offset(0)
        self.waiting = len(lines)

    def _set_offset(self, n):
        with open(self.mark, "w") as f:
            f.write(str(n))

    def batch(self):
        """(readings, end offset, lines read) from where the PC is up to."""
        readings, used, lines = [], 0, 0
        with open(self.path, "rb") as f:
            f.seek(self._offset())
            while len(readings) < BATCH:
                line = f.readline()
                if not line:
                    break
                if used + len(line) > BATCH_BYTES and readings:
                    f.seek(f.tell() - len(line))
                    break
                used += len(line)
                lines += 1 if line.strip() else 0
                try:
                    readings.append(json.loads(line))
                except ValueError:
                    pass  # a line cut short when the phone was switched off
            return readings, f.tell(), lines

    def done(self, end, lines):
        self.waiting = max(0, self.waiting - lines)
        if end >= os.path.getsize(self.path):
            for p in (self.path, self.mark):
                try:
                    os.remove(p)
                except OSError:
                    pass
            self.waiting = 0
        else:
            self._set_offset(end)


def send_saved(cfg, backlog):
    """Send one batch of saved readings. Returns how many the PC logged, or None if it couldn't take them now."""
    if not backlog.waiting:
        return 0
    try:
        readings, end, lines = backlog.batch()
    except OSError:
        backlog.waiting = 0
        return 0
    status, data = post(cfg, "/api/phone/backfill", {"readings": readings}, timeout=30)
    if status == 200:
        backlog.done(end, lines)
        return data.get("saved", 0)
    if status in (400, 413):  # the PC will never take this batch: drop it rather than stall
        backlog.done(end, lines)
        return 0
    return None


def fetch(cfg, path, limit=2_000_000):
    with OPENER.open(cfg["base"] + path, timeout=10) as r:
        return r.read(limit)


def update(cfg, me=None):
    """Replace this script with the PC's copy (homenet serves it). Keeps this copy if that fails. True if updated."""
    me = me or os.path.abspath(__file__)
    try:
        new = fetch(cfg, "/phone.py")
        compile(new, "phone.py", "exec")
    except (OSError, ValueError, SyntaxError) as e:
        print(f"Couldn't get the newest phone.py from the PC ({e}), so this copy is used.")
        return False
    with open(me, "rb") as f:
        if f.read() == new:
            return False
    tmp = me + ".new"
    with open(tmp, "wb") as f:
        f.write(new)
    os.replace(tmp, me)
    print("Updated phone.py from the PC.")
    return True


def shortcut_buttons(cfg, me=None):
    """{name: (script, icon)}. The survey button stops a copy that's already running first (and waits, so that
    copy's wake-unlock comes before this one's wake-lock). Android blocks toasts from the background, so the stop
    button shows a notification."""
    me = me or os.path.abspath(__file__)
    here, script = shlex.quote(os.path.dirname(me)), shlex.quote(me)
    return {
        "homenet survey": (
            f"pkill -INT -f 'phone[.]py' && sleep 2\ntermux-wake-lock\ncd {here}\npython {script} --update\n"
            f"python {script}\ntermux-wake-unlock\n",
            "icon-survey.png"),
        "tasks/homenet stop": (
            "pkill -INT -f 'phone[.]py'\ntermux-wake-unlock\n"
            "termux-notification --id homenet-phone --title homenet --content 'Phone feed stopped'\n",
            "icon-stop.png"),
        # the key link, not the bare page: it gives the browser the cookie (the browser may never have had it, or
        # lost it), then goes on to the page
        "tasks/homenet page": (f"termux-open-url {shlex.quote(cfg['base'] + '/k/' + cfg['key'])}\n", "icon-192.png"),
        # opens a terminal on purpose: it shows the progress, and a phone whose screen is on gives fresh readings
        "homenet room": (f"cd {here}\npython {script} --room\n", "icon-room.png"),
    }


def _write_script(path, text):
    """Replace, not overwrite: bash reads a running script as it goes, and the survey button's script may be the
    one running this."""
    tmp = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".new")
    with open(tmp, "w") as f:
        f.write(text)
    os.chmod(tmp, 0o700)
    os.replace(tmp, path)


def refresh_shortcuts(cfg, me=None, home=SHORTCUTS, dynamic=DYNAMIC):
    """After an update, bring buttons made by an older phone.py up to date (only ones that already exist)."""
    changed = 0
    for base in [d for d in (home, dynamic) if d]:
        for name, (body, _) in shortcut_buttons(cfg, me).items():
            path = os.path.join(base, *name.split("/"))
            try:
                with open(path) as f:
                    if f.read() == SHELL + body:
                        continue
                _write_script(path, SHELL + body)
                changed += 1
            except OSError:
                continue
    return changed


def install_shortcuts(cfg, me=None, home=SHORTCUTS, dynamic=DYNAMIC):
    """Termux:Widget buttons, written to both of its folders: ~/.shortcuts (for its widgets) and
    ~/.termux/widget/dynamic_shortcuts (shown when you touch and hold the Termux:Widget icon). Scripts open a
    terminal; those in tasks/ run in the background. Icons go in icons/ with the same name."""
    buttons = shortcut_buttons(cfg, me)
    pngs = {}
    for icon in {icon for _, icon in buttons.values()}:
        try:
            pngs[icon] = fetch(cfg, "/" + icon, 1_000_000)
        except OSError:
            pass  # no icon: Termux:Widget shows its own
    made = []
    if dynamic and os.path.isdir(os.path.join(dynamic, "icons")):
        shutil.rmtree(os.path.join(dynamic, "icons"))  # an older version put icons here; they showed as buttons
    for base in [d for d in (home, dynamic) if d]:
        # Icons are read only from ~/.shortcuts/icons; anything in the dynamic folder becomes a button
        folders = (base, os.path.join(base, "tasks")) + ((os.path.join(base, "icons"),) if base == home else ())
        for d in folders:
            os.makedirs(d, exist_ok=True)
            os.chmod(d, 0o700)  # Termux:Widget refuses folders others can write to
        for name, (body, icon) in buttons.items():
            path = os.path.join(base, *name.split("/"))
            _write_script(path, SHELL + body)
            made.append(path)
            if base == home and icon in pngs:
                with open(os.path.join(base, "icons", os.path.basename(path) + ".png"), "wb") as f:
                    f.write(pngs[icon])
    print(f"Made the buttons: {', '.join(n.split('/')[-1] for n in buttons)}.")
    print("To put them on the home screen: open the Termux:Widget app and tap CREATE SHORTCUTS, then touch and")
    print("hold the Termux:Widget icon and drag each homenet button onto the home screen.")
    return made


_LOCK = None


def only_copy(path=LOCK):
    """Hold a lock for as long as this feed runs. False if another phone.py feed already holds it."""
    global _LOCK
    try:
        import fcntl
    except ImportError:  # not Termux/Linux (tests on Windows)
        return True
    f = open(path, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _LOCK = f
    return True


def feed_running(path=LOCK):
    """True if a phone.py feed holds the lock."""
    try:
        import fcntl
    except ImportError:
        return False
    try:
        f = open(path, "a")
    except OSError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def start_feed(me=None):
    """Start the feed in the background (its own session, so it outlives the room button's terminal)."""
    me = me or os.path.abspath(__file__)
    subprocess.run(["termux-wake-lock"], timeout=10, check=False)
    subprocess.Popen([sys.executable, me], cwd=os.path.dirname(me), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def ask_room(rooms):
    """The room name from a Termux dialog: today's rooms to pick from, or a new name. None if cancelled."""
    names = [r for r in rooms if "," not in r]
    if names:
        picked = termux("termux-dialog", "radio", "-t", "Which room?", "-v", ",".join(names + [NEW_ROOM]),
                        timeout=300)
        if not isinstance(picked, dict) or picked.get("code") != -1 or not picked.get("text"):
            return None
        if picked["text"] != NEW_ROOM:
            return picked["text"]
    typed = termux("termux-dialog", "text", "-t", "Room name", "-i", "e.g. Kitchen", timeout=300)
    if not isinstance(typed, dict) or typed.get("code") != -1:
        return None
    return (typed.get("text") or "").strip()[:60] or None


def notify(text):
    try:
        subprocess.run(["termux-notification", "--id", "homenet-room", "--title", "homenet room", "--content", text],
                       timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def room(cfg, me=None, wait=time.sleep, clock=time.time):
    """The room button: pick a room, record it with this phone, show how it went. Returns the result text."""
    status, state = post(cfg, "/api/phone/room", {})
    if status != 200:
        msg = state.get("message") or "Can't reach the PC: is homenet running with --lan?"
        print(msg)
        return msg
    name = ask_room(state.get("rooms") or [])
    if not name:
        print("No room chosen.")
        return None
    status, state = post(cfg, "/api/phone/room", {"room": name})
    if status == 400 and not feed_running():
        print("Starting the phone feed first...")
        start_feed(me)
        for _ in range(10):  # its first reading takes a few seconds to reach the PC
            wait(2)
            status, state = post(cfg, "/api/phone/room", {"room": name})
            if status == 200:
                break
    if status != 200:
        msg = state.get("message") or "Can't reach the PC."
        print(msg)
        return msg
    print(state.get("message", ""))
    print("Keep the screen on and stay put until it's done.")
    shown, deadline = None, clock() + ROOM_TIMEOUT
    while clock() < deadline:
        wait(EVERY)
        status, state = post(cfg, "/api/phone/room", {})
        if status != 200:
            continue  # a blip: keep waiting
        if state.get("current") != name or state.get("source") != "phone":
            msg = f"Recording moved on to another room: {state.get('current')}."
            print("\n" + msg)
            return msg
        line = f"{name}: {state.get('session', 0)}/{state.get('target', '?')} readings"
        if str(state.get("message", "")).startswith("Paused: the phone's signal"):
            line += "  (screen off? turn it on)"
        if line != shown:
            print(line + "    ", end="\r", flush=True)
            shown = line
        if not state.get("recording"):
            r = state.get("result") or {}
            if state.get("session", 0) < state.get("target", 1):  # paused or stopped from the page
                msg = state.get("message") or f"{name} stopped."
            else:
                msg = f"{name}: {r.get('avg')} dBm, {r.get('verdict')} ({r.get('n')} readings so far)"
                if r.get("frozen"):
                    msg += ". The signal never changed: record it again with the screen on"
            print("\n" + msg)
            notify(msg)
            return msg
    msg = f"{name} didn't finish within {ROOM_TIMEOUT // 60} minutes; see the Survey tab."
    print("\n" + msg)
    return msg


def main():
    if "--shortcuts" in sys.argv:
        install_shortcuts(load_config("--reset" in sys.argv))
        return
    if "--update" in sys.argv:
        update(load_config("--reset" in sys.argv))
        return
    if "--room" in sys.argv:
        if not shutil.which("termux-dialog"):
            print("termux-api isn't installed. Run: pkg install termux-api")
            sys.exit(1)
        room(load_config("--reset" in sys.argv))
        time.sleep(3)  # leave the result on screen a moment before the terminal closes
        return
    if not shutil.which("termux-wifi-connectioninfo"):
        print("termux-api isn't installed. Run: pkg install termux-api")
        print("and install the Termux:API app (same place you got Termux).")
        sys.exit(1)
    if not only_copy():
        print("phone.py is already running. Tap 'homenet stop' (or run: pkill -f phone.py) first.")
        sys.exit(1)
    cfg = load_config("--reset" in sys.argv)
    if refresh_shortcuts(cfg):
        print("Updated the homenet buttons to match this phone.py.")
    print(f"Sending to {cfg['base']} every {EVERY} s. Ctrl+C to stop.")
    print("Tip: run 'termux-wake-lock' first so it keeps going with the screen off.")
    if termux("termux-wifi-connectioninfo") is None:
        print("Termux:API didn't answer. Open the Termux:API app once, and allow Location for it in Android's "
              "settings (Android needs that to show Wi-Fi details).")
    backlog = Backlog()
    if backlog.waiting:
        print(f"{backlog.waiting} readings saved earlier will be sent to the PC.")
    last_scan, last_msg, warned, retry_at, was_on = 0.0, None, False, 0.0, True
    while True:
        t0 = time.time()
        info = termux("termux-wifi-connectioninfo")
        on = bool(info) and info.get("supplicant_state") == "COMPLETED"
        if on and not was_on:
            retry_at = 0.0  # back on Wi-Fi: try the PC now rather than at the next 30 s retry
        was_on = on
        body = {"info": info or {}, "sent": t0}
        if t0 - last_scan >= SCAN_EVERY:
            scan = termux("termux-wifi-scaninfo")
            if isinstance(scan, list):
                body["scan"] = scan
            last_scan = t0
        if info and str(info.get("bssid", "")).lower() == "02:00:00:00:00:00" and not warned:
            print("Android is hiding the access point: allow Location for Termux:API and turn Location on.")
            warned = True
        rssi = info.get("rssi") if info else None
        stamp = f"{time.strftime('%H:%M:%S')}  {rssi if rssi is not None else '?'} dBm"
        if t0 < retry_at:  # the PC was out of reach a moment ago: save without waiting on it again
            ok, msg, keep = False, last_msg, True
        else:
            ok, msg, keep = send(cfg, body)
            if keep:
                retry_at = t0 + RETRY_EVERY
                if msg != last_msg:
                    print(f"{stamp}  {msg}")
                    print(f"Saving readings on the phone; trying the PC again every {RETRY_EVERY} s.")
        if keep:
            try:
                backlog.add(body)
                print(f"{stamp}  saved on the phone ({backlog.waiting} waiting)   ", end="\r", flush=True)
            except OSError as e:
                print(f"{stamp}  couldn't save on the phone: {e}")
        elif ok:
            if last_msg is not None and msg != last_msg:
                print()
            print(f"{stamp}  {msg}   ", end="\r" if msg == last_msg else "\n", flush=True)
            if backlog.waiting:
                sent = send_saved(cfg, backlog)
                if sent is not None:
                    print(f"\nSent {sent} saved readings to the PC ({backlog.waiting} still waiting).")
        elif msg != last_msg:
            print(f"{stamp}  {msg}")
        if not ok and not keep and "Wrong access key" in msg:
            print("Run: python phone.py --reset")
            sys.exit(1)
        last_msg = msg
        time.sleep(max(0.5, EVERY - (time.time() - t0)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
