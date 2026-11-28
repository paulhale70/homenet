"""The web page's live API and its protected actions."""

import json
import threading
import urllib.error
import urllib.request

import pytest
from click.testing import CliRunner

from homenet.cli import main
from homenet.web import make_server
from test_monitor import monitor  # noqa: F401 - the fake-sourced Monitor fixture

urlopen = urllib.request.build_opener(urllib.request.ProxyHandler({})).open  # no system proxy for localhost


@pytest.fixture
def served(monitor, cfg):  # noqa: F811
    server = make_server(lambda: {"people": []}, 0, monitor=monitor, token="secret-token", surveys=cfg.surveys)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base
    server.shutdown()
    server.server_close()


def post(base, name, body=b"{}", headers=None):
    h = {"Content-Type": "application/json", "Origin": base, "X-Homenet-Token": "secret-token"}
    h.update(headers or {})
    req = urllib.request.Request(f"{base}/api/action/{name}", data=body, headers=h, method="POST")
    try:
        with urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}") if e.headers.get("Content-Type") == "application/json" else {}


def test_page_and_assets_are_served_with_the_token(served):
    page = urlopen(served + "/").read().decode()
    assert 'content="secret-token"' in page and "{{TOKEN}}" not in page
    js = urlopen(served + "/app.js")
    assert js.headers["Content-Type"].startswith("text/javascript") and "X-Homenet-Token" in js.read().decode()
    assert "unsafe-inline" not in js.headers["Content-Security-Policy"]  # the page runs no inline script
    assert urlopen(served + "/app.css").headers["Content-Type"].startswith("text/css")


def test_live_api_shape(served):
    live = json.loads(urlopen(served + "/api/live").read())
    assert live["monitor"] is True and "new_events" not in live
    assert {"wifi", "bluetooth", "ble", "ping", "events", "survey", "capture", "csv", "files", "reports"} <= live.keys()


def test_actions_need_the_token_and_the_pages_origin(served, cfg):
    assert post(served, "snapshot", headers={"X-Homenet-Token": "wrong"})[0] == 403
    assert post(served, "snapshot", headers={"X-Homenet-Token": ""})[0] == 403
    assert post(served, "snapshot", headers={"Origin": "http://evil.example"})[0] == 403
    assert post(served, "snapshot", headers={"Origin": ""})[0] == 403
    assert not list(cfg.captures.glob("snapshot_*"))  # none of the refused requests did anything
    code, data = post(served, "snapshot")
    assert code == 200 and data["ok"] and list(cfg.captures.glob("snapshot_*.json"))


def test_bad_actions_and_bodies_are_refused(served):
    assert post(served, "not_an_action")[0] == 400
    assert post(served, "snapshot", body=b"[1, 2]")[0] == 400
    assert post(served, "snapshot", body=b"x" * 5000)[0] == 413
    code, data = post(served, "capture_start")
    assert code == 400 and "administrator" in data["message"]
    req = urllib.request.Request(served + "/api/action/snapshot", method="OPTIONS")
    with pytest.raises(urllib.error.HTTPError) as err:
        urlopen(req)
    assert err.value.code == 403


def test_survey_reports_are_served_by_safe_name_only(served, cfg):
    assert post(served, "survey_start", body=json.dumps({"room": "Office"}).encode())[0] == 200
    with pytest.raises(urllib.error.HTTPError):
        urlopen(served + "/survey/survey_nothing.html")
    cfg.surveys.mkdir(parents=True, exist_ok=True)
    (cfg.home / "secret.html").write_text("no", encoding="utf-8")
    for bad in ("../secret.html", "..%2Fsecret.html", "survey_x.json"):
        with pytest.raises(urllib.error.HTTPError) as err:
            urlopen(served + "/survey/" + bad)
        assert err.value.code == 404
    report = cfg.surveys / "survey_2026-11-26.html"
    report.write_text("<p>report</p>", encoding="utf-8")
    r = urlopen(served + "/survey/survey_2026-11-26.html")
    assert r.read() == b"<p>report</p>" and r.headers["Content-Security-Policy"].startswith("default-src 'none'")


def test_board_only_mode_has_no_actions(cfg):
    server = make_server(lambda: {}, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert json.loads(urlopen(base + "/api/live").read()) == {"monitor": False}
        code, _ = post(base, "snapshot", headers={"X-Homenet-Token": server.token})
        assert code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_survey_report_command(tmp_path):
    from homenet.monitor.survey import Survey
    s = Survey(tmp_path / "survey_x.json")
    s.start_room("Office")
    s.add_sample([{"Name": "Wi-Fi", "connected": True, "SSID": "Home", "rssi": -50, "signal": 100}])
    r = CliRunner().invoke(main, ["survey", "report", str(s.path)])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "survey_x.html").is_file()
    empty = tmp_path / "empty.json"
    empty.write_text('{"rooms": {}}', encoding="utf-8")
    assert CliRunner().invoke(main, ["survey", "report", str(empty)]).exit_code != 0


def test_admin_refuses_before_the_windows_prompt_when_the_port_is_taken(monkeypatch):
    import homenet.cli as cli
    from homenet.monitor import system
    relaunched = []
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(system, "is_admin", lambda: False)
    monkeypatch.setattr(cli, "_relaunch_as_admin", lambda args: relaunched.append(args) or True)
    monkeypatch.setattr(cli, "_port_in_use", lambda port: True)
    monkeypatch.setattr(cli, "_homenet_on", lambda port: True)
    r = CliRunner().invoke(main, ["web", "--admin"])
    assert r.exit_code != 0 and "homenet is already open" in r.output and not relaunched
    monkeypatch.setattr(cli, "_homenet_on", lambda port: False)
    assert "another program" in CliRunner().invoke(main, ["web", "--admin"]).output
    monkeypatch.setattr(cli, "_port_in_use", lambda port: False)
    r = CliRunner().invoke(main, ["web", "--admin", "--open"])
    assert r.exit_code == 0 and relaunched == [["web", "--open", "--admin", "--elevated"]]


def test_the_administrator_window_stays_open_to_show_why_it_failed(monkeypatch):
    import click

    import homenet.cli as cli
    asked = []
    monkeypatch.setattr(cli, "_serve", lambda *a: (_ for _ in ()).throw(click.ClickException("port taken")))
    r = CliRunner().invoke(main, ["web", "--elevated"], input="\n")
    assert r.exit_code == 1 and "port taken" in r.output and "Press Enter" in r.output
    r = CliRunner().invoke(main, ["web"])  # a normal window shows the error and exits as usual
    assert r.exit_code == 1 and "Press Enter" not in r.output and not asked


def test_port_check_sees_a_bound_port():
    import socket

    import homenet.cli as cli
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    try:
        assert cli._port_in_use(s.getsockname()[1])
    finally:
        s.close()
