"""The phone launcher: app icon and manifest for the page, and the Termux:Widget buttons made by phone.py."""

import importlib.util
import json
import os
import stat
import sys
from importlib import resources

from test_monitor import monitor  # noqa: F401 - the fake-sourced Monitor fixture
from test_phone import as_phone, lan_server, request  # noqa: F401


def load_phone_script():
    path = resources.files("homenet").joinpath("static", "phone.py")
    spec = importlib.util.spec_from_file_location("homenet_phone_script", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def read(self, limit=-1):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, files):
        self.files, self.asked = files, []

    def open(self, url, timeout=None):
        self.asked.append(url)
        path = url.split("8765", 1)[1]
        if path not in self.files:
            raise OSError("not found")
        return FakeResponse(self.files[path])


CFG = {"base": "http://192.168.1.10:8765", "key": "ABCDE-FGHJK"}


def test_icons_and_manifest_need_no_key(lan_server, as_phone):  # noqa: F811
    code, headers, body = request(lan_server, "GET", "/manifest.webmanifest")
    assert code == 200 and headers["Content-Type"] == "application/manifest+json"
    manifest = json.loads(body)
    assert manifest["start_url"] == "/" and manifest["display"] == "standalone"
    for icon in manifest["icons"]:
        code, headers, png = request(lan_server, "GET", icon["src"])
        assert code == 200 and headers["Content-Type"] == "image/png" and png.startswith(bytes.fromhex("89504e47"))
    assert request(lan_server, "GET", "/icon-survey.png")[0] == 200
    assert request(lan_server, "GET", "/")[0] == 403  # the page itself still needs the key


def test_page_links_the_manifest_and_icon(lan_server):  # noqa: F811
    page = request(lan_server, "GET", "/")[2].decode()
    assert 'rel="manifest" href="/manifest.webmanifest"' in page and 'rel="apple-touch-icon"' in page


def test_shortcuts_are_made_with_icons(tmp_path, monkeypatch):
    phone = load_phone_script()
    opener = FakeOpener({"/icon-survey.png": b"S", "/icon-stop.png": b"X", "/icon-192.png": b"P", "/icon-room.png": b"R"})
    monkeypatch.setattr(phone, "OPENER", opener)
    me = "/data/data/com.termux/files/home/phone.py"  # only written into the scripts, never opened
    (tmp_path / "dyn" / "icons").mkdir(parents=True)  # left by an older version
    (tmp_path / "dyn" / "icons" / "old.png").write_bytes(b"O")
    made = phone.install_shortcuts(CFG, me=me, home=str(tmp_path / ".shortcuts"), dynamic=str(tmp_path / "dyn"))
    home, dyn = tmp_path / ".shortcuts", tmp_path / "dyn"
    survey, stop, page = home / "homenet survey", home / "tasks" / "homenet stop", home / "tasks" / "homenet page"
    room = home / "homenet room"
    copies = [dyn / "homenet survey", dyn / "tasks" / "homenet stop", dyn / "tasks" / "homenet page", dyn / "homenet room"]
    assert sorted(made) == sorted(map(str, [survey, stop, page, room] + copies))
    assert [c.read_text() for c in copies] == [f.read_text() for f in (survey, stop, page, room)]
    assert f"python {me} --room\n" in room.read_text()  # in a terminal (not tasks/), so its progress shows
    assert (home / "icons" / "homenet room.png").read_bytes() == b"R"
    assert not (dyn / "icons").exists()  # files there would show up as extra buttons
    for f in (survey, stop, page):
        text = f.read_text()
        assert text.startswith("#!/data/data/com.termux/files/usr/bin/bash\n")
    assert f"python {me} --update\npython {me}\n" in survey.read_text()
    assert "termux-wake-lock" in survey.read_text() and "termux-wake-unlock" in survey.read_text()
    assert "pkill -INT -f 'phone[.]py'" in stop.read_text()
    assert "termux-open-url http://192.168.1.10:8765/k/ABCDE-FGHJK\n" in page.read_text()  # sets the cookie
    assert (home / "icons" / "homenet survey.png").read_bytes() == b"S"
    assert (home / "icons" / "homenet stop.png").read_bytes() == b"X"
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(home).st_mode) == 0o700 and os.access(survey, os.X_OK)


def test_buttons_from_an_older_phone_py_are_brought_up_to_date(tmp_path):
    phone = load_phone_script()
    me = "/data/data/com.termux/files/home/phone.py"
    home = tmp_path / "s"
    (home / "tasks").mkdir(parents=True)
    (home / "homenet survey").write_text(phone.SHELL + "python phone.py\n")         # old
    (home / "tasks" / "homenet stop").write_text(phone.SHELL + "termux-toast x\n")  # old
    assert phone.refresh_shortcuts(CFG, me=me, home=str(home), dynamic=None) == 2
    survey = (home / "homenet survey").read_text()
    assert survey.index("pkill -INT -f 'phone[.]py'") < survey.index("termux-wake-lock")  # old copy stopped first
    assert "termux-notification" in (home / "tasks" / "homenet stop").read_text()
    assert not (home / "tasks" / "homenet page").exists()  # only buttons that were made are refreshed
    assert phone.refresh_shortcuts(CFG, me=me, home=str(home), dynamic=None) == 0
    assert sorted(p.name for p in home.iterdir()) == ["homenet survey", "tasks"]  # no temp files left


def test_shortcuts_still_made_when_icons_cant_be_fetched(tmp_path, monkeypatch):
    phone = load_phone_script()
    monkeypatch.setattr(phone, "OPENER", FakeOpener({}))
    phone.install_shortcuts(CFG, me=str(tmp_path / "phone.py"), home=str(tmp_path / "s"), dynamic=None)
    assert (tmp_path / "s" / "homenet survey").is_file() and not any((tmp_path / "s" / "icons").iterdir())


def test_update_replaces_the_script_only_with_valid_python(tmp_path, monkeypatch):
    phone = load_phone_script()
    me = tmp_path / "phone.py"
    me.write_bytes(b"print('old')\n")
    monkeypatch.setattr(phone, "OPENER", FakeOpener({"/phone.py": b"print('new')\n"}))
    assert phone.update(CFG, me=str(me)) is True and me.read_bytes() == b"print('new')\n"
    assert phone.update(CFG, me=str(me)) is False  # already the same
    monkeypatch.setattr(phone, "OPENER", FakeOpener({"/phone.py": b"this is not python ("}))
    assert phone.update(CFG, me=str(me)) is False and me.read_bytes() == b"print('new')\n"
    monkeypatch.setattr(phone, "OPENER", FakeOpener({}))  # PC unreachable
    assert phone.update(CFG, me=str(me)) is False and me.read_bytes() == b"print('new')\n"


def test_served_phone_script_is_the_packaged_one(lan_server):  # noqa: F811
    body = request(lan_server, "GET", "/phone.py")[2]
    assert b"--shortcuts" in body and b"def install_shortcuts" in body
