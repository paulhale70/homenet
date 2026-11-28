import json
import threading
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from conftest import PHONE, ROUTER, STRANGER, T0, lan
from homenet import autorun, notify, store
from homenet.cli import main
from homenet.oui import Vendors
from homenet.poll import poll
from homenet.presence import Event


@pytest.fixture
def run_cli(cfg, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOMENET_HOME", str(cfg.home))
    monkeypatch.setenv("HOMENET_OUI_DOWNLOAD", "false")
    monkeypatch.setattr("homenet.cli.local_now", lambda: T0 + timedelta(days=3, minutes=1))

    def invoke(*args, input=None):
        result = CliRunner().invoke(main, list(args), input=input, catch_exceptions=False)
        return result

    return invoke


def seed(cfg):
    vendors = Vendors.load(cfg.home)
    for day in range(4):
        poll(cfg, T0 + timedelta(days=day), lan_fn=lambda s, n: ([lan(ROUTER), lan(PHONE), lan(STRANGER)], None),
             use_ble=False, vendors=vendors)


def test_add_people_unknown_ignore_and_name_by_number(cfg, run_cli):
    seed(cfg)
    r = run_cli("add", PHONE.upper().replace(":", "-"), "Paul's phone", "--person", "Paul")
    assert r.exit_code == 0 and "private (randomised) address" in r.output

    poll(cfg, T0 + timedelta(days=3, minutes=1), lan_fn=lambda s, n: ([lan(PHONE)], None), use_ble=False,
         vendors=Vendors.load(cfg.home))
    r = run_cli("people")
    assert "Paul" in r.output and "Home" in r.output and "since" in r.output

    r = run_cli("unknown")
    assert r.output.count("FLAG") == 2 and ROUTER in r.output and STRANGER in r.output
    number = next(line.split("#")[1].split()[0] for line in r.output.splitlines() if ROUTER in line)
    assert run_cli("name", number, "Router").exit_code == 0
    assert run_cli("ignore", STRANGER).exit_code == 0
    assert "No unknown devices" in run_cli("unknown").output

    state = store.load(cfg.home)
    assert state["devices"][ROUTER]["name"] == "Router" and state["devices"][STRANGER]["ignored"]
    assert "Router" in run_cli("devices").output
    assert "Who's around" in run_cli("board").output


def test_add_by_hostname_and_unknown_refs(cfg, run_cli):
    r = run_cli("add", "Pauls-iPhone", "Paul's phone", "-p", "Paul")
    assert r.exit_code == 0
    assert store.load(cfg.home)["devices"]["host:pauls-iphone"]["host"] == "pauls-iphone"
    r = run_cli("name", "99", "x")
    assert r.exit_code != 0 and "no unknown device #99" in r.output


def test_scan_pick_names_a_device(cfg, run_cli, monkeypatch):
    vendors = Vendors.load(cfg.home)
    monkeypatch.setattr("homenet.cli.poll", lambda c, **kw: poll(
        c, T0, lan_fn=lambda s, n: ([lan(ROUTER), lan(PHONE)], None), use_ble=False, vendors=vendors))
    r = run_cli("scan", "--pick", input="2\nAngela's phone\nAngela\n")
    assert r.exit_code == 0, r.output
    assert "2 on the network" in r.output
    assert store.load(cfg.home)["devices"][PHONE]["person"] == "Angela"


def test_run_once_logs_and_toasts(cfg, run_cli, monkeypatch, tmp_path):
    shown = []
    monkeypatch.setattr("homenet.notify.toast", lambda t, b: shown.append((t, b)) or True)
    results = iter([[lan(ROUTER)], [lan(ROUTER), lan(STRANGER)]])
    vendors = Vendors.load(cfg.home)
    monkeypatch.setattr("homenet.cli.poll", lambda c: poll(
        c, T0, lan_fn=lambda s, n: (next(results), None), use_ble=False, vendors=vendors))
    log = tmp_path / "logs" / "run.log"
    assert run_cli("run", "--once", "--log", str(log)).exit_code == 0
    assert run_cli("run", "--once", "--log", str(log)).exit_code == 0
    assert "New device" in log.read_text(encoding="utf-8")
    assert shown and shown[0][0] == "New device"


def test_status_and_init_use_the_temp_folder(cfg, run_cli, monkeypatch):
    monkeypatch.setattr("homenet.cli.autorun_task.status", lambda: (False, "Not installed"))
    r = run_cli("status")
    assert str(cfg.home) in r.output
    assert run_cli("init").exit_code == 0 and (cfg.home / ".env").is_file()


def test_scheduler_command_uses_pythonw_and_run_once(tmp_path):
    py = tmp_path / "Scripts" / "python.exe"
    py.parent.mkdir()
    py.write_text("")
    (py.parent / "pythonw.exe").write_text("")
    log = Path("C:/Users/x/.homenet/run.log")
    args = autorun.install_args(5, log, python=py)
    assert args[:7] == ["/Create", "/F", "/SC", "MINUTE", "/MO", "5", "/TN"]
    assert args[7:9] == [autorun.TASK_NAME, "/TR"]
    assert args[9] == f'"{py.parent / "pythonw.exe"}" -m homenet check --log "{log}"'
    with pytest.raises(ValueError):
        autorun.install_args(0, log, python=py)


def test_scheduler_falls_back_to_python_without_pythonw(tmp_path):
    py = tmp_path / "python.exe"
    assert autorun.command(tmp_path / "run.log", python=py).startswith(f'"{py}" -m homenet')


def test_scheduler_status_and_remove(monkeypatch):
    class Done:
        def __init__(self, code, out=""):
            self.returncode, self.stdout, self.stderr = code, out, ""

    calls = []
    monkeypatch.setattr("homenet.autorun._schtasks", lambda *a: calls.append(a) or Done(
        0, "TaskName: \\homenet check\nStatus: Ready\nAuthor: x\n"))
    ok, text = autorun.status()
    assert ok and "Status: Ready" in text and "Author" not in text
    assert autorun.remove()[0]
    assert ("/Delete", "/F", "/TN", autorun.TASK_NAME) in calls
    assert ("/Delete", "/F", "/TN", autorun.LEGACY_TASK_NAME) in calls  # the pre-rename task goes too


def test_install_removes_the_pre_rename_task(monkeypatch, tmp_path):
    class Done:
        def __init__(self, code):
            self.returncode, self.stdout, self.stderr = code, "SUCCESS", ""

    calls = []
    monkeypatch.setattr("homenet.autorun.sys.platform", "win32")
    monkeypatch.setattr("homenet.autorun._schtasks", lambda *a: calls.append(a) or Done(0))
    ok, text = autorun.install(5, tmp_path / "run.log")
    assert ok and "home-presence check" in text
    assert calls[0][0] == "/Create" and calls[-1] == ("/Delete", "/F", "/TN", autorun.LEGACY_TASK_NAME)


def test_old_setting_names_still_work_and_new_ones_win():
    from homenet.config import Config
    cfg = Config.from_env({"HOME_PRESENCE_AWAY_MINUTES": "25", "HOME_PRESENCE_PORT": "9000", "HOMENET_PORT": "9001"})
    assert cfg.away_minutes == 25 and cfg.port == 9001


def test_old_data_folder_moves_to_the_new_name_once(tmp_path, monkeypatch):
    from homenet import config
    old = tmp_path / "legacy-home"
    old.mkdir()
    (old / "state.json").write_text("{}", encoding="utf-8")
    (old / ".env").write_text("HOME_PRESENCE_AWAY_MINUTES=20\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    cfg = config.Config.load()
    assert cfg.home == tmp_path / "default-home" and (cfg.home / "state.json").is_file() and not old.exists()
    assert cfg.away_minutes == 20  # the moved .env, with its old setting names, still applies


def test_a_custom_data_folder_is_never_moved(tmp_path, monkeypatch):
    from homenet import config
    (tmp_path / "legacy-home").mkdir()
    monkeypatch.setenv("HOMENET_HOME", str(tmp_path / "mine"))
    assert config.Config.load().home == tmp_path / "mine" and (tmp_path / "legacy-home").is_dir()


def test_toast_messages_are_collapsed_and_escaped():
    events = [Event("arrived", "Paul", "Paul arrived home")]
    assert notify.messages(events) == [("Arrived home", "Paul arrived home")]
    many = [Event("new_unknown", str(i), f"New device {i}") for i in range(5)]
    assert len(notify.messages(many)) == 1
    script = notify.toast_script("Paul's <phone>", "a & b")
    assert "Paul''s &lt;phone&gt;" in script and "a &amp; b" in script
    assert notify.send(events, enabled=False) == 0


def test_web_board_is_local_and_checks_the_host_header(cfg):
    from homenet.board import board_data
    from homenet.web import make_server

    seed(cfg)
    server = make_server(lambda: board_data(store.load(cfg.home), T0 + timedelta(days=3), cfg), 0)
    port = server.server_address[1]
    assert server.server_address[0] == "127.0.0.1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    urlopen = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # no system proxy for localhost
    try:
        page = urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert "<title>homenet</title>" in page and server.token in page
        data = json.loads(urlopen(f"http://127.0.0.1:{port}/api/board").read())
        assert len(data["unknown"]) == 3 and data["flagged"] == 3
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/board", headers={"Host": "evil.example"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urlopen(req)
        assert err.value.code == 403
    finally:
        server.shutdown()
        server.server_close()


def test_web_refuses_a_port_another_program_already_has(cfg, run_cli):
    import socket
    other = socket.socket()
    other.bind(("127.0.0.1", 0))  # another program holding a port
    other.listen()
    port = other.getsockname()[1]
    try:
        r = run_cli("web", "--port", str(port))
        assert r.exit_code != 0 and f"Port {port} is already in use" in r.output
    finally:
        other.close()
