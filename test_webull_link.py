"""Tradestaar Link: the Mac helper that puts Radar's ticker into Webull Desktop.

The macOS automation is replaced with a fake here; the helper's rules (allowed
sites, symbol check, no typing before setup) and its HTTP surface are real."""
import importlib.util
import io
import json
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("tradestaar_link", ROOT / "tools" / "webull_link" / "tradestaar_link.py")
tl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tl)

SITE = "https://rockkstaar-trade-assistant.onrender.com"


class FakeMac:
    def __init__(self, window=None, mouse=None, send=None):
        self.calls = []
        self.window = window or {"x": 100, "y": 50, "w": 1400, "h": 900}
        self.mouse = mouse or {"x": 700, "y": 95}
        self.result = send or {"ok": True}

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script is tl.JXA_WINDOW:
            return self.window
        if script is tl.JXA_MOUSE:
            return self.mouse
        return self.result


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "config.json"
    tl.save_config({"origins": [SITE], "app": "Webull Desktop", "offset": None, "return_focus": True}, str(p))
    return str(p)


def test_never_types_before_setup_and_only_symbols(cfg):
    mac = FakeMac()
    link = tl.Link(cfg, run=mac)
    r = link.send("POAS")
    assert not r["ok"] and r["error"] == "not_calibrated" and mac.calls == []
    for bad in ("", "poas; rm -rf", "TOOLONG", "AB CD", "$POAS", "12AB", None):
        assert link.send(bad)["error"] in ("symbol", "not_calibrated")
    assert mac.calls == []
    assert tl.clean_symbol("brk.b") == "BRK.B" and tl.clean_symbol(" poas ") == "POAS"


def test_calibrate_records_the_spot_inside_webull_then_sends(cfg):
    mac = FakeMac()
    link = tl.Link(cfg, run=mac)
    r = link.calibrate(wait=0, sleep=lambda s: None)
    assert r == {"ok": True, "offset": [600, 45]}
    assert json.load(open(cfg))["offset"] == [600, 45]
    assert link.send("poas") == {"ok": True, "symbol": "POAS"}
    script, args = mac.calls[-1]
    assert script is tl.JXA_SEND and args == ("Webull Desktop", "POAS", 600, 45, "1")
    # The send script clicks the search box before typing and checks Webull is in front.
    assert script.index("click(pos[0] + dx") < script.index("keystroke(sym)")
    assert "if (!p.frontmost()) return" in script
    assert "order" not in script.lower()


def test_calibrate_rejects_a_pointer_outside_webull(cfg):
    link = tl.Link(cfg, run=FakeMac(mouse={"x": 5, "y": 5}))
    r = link.calibrate(wait=0, sleep=lambda s: None)
    assert not r["ok"] and r["error"] == "outside" and json.load(open(cfg))["offset"] is None


def test_mac_errors_come_back_in_plain_words(cfg):
    link = tl.Link(cfg, run=FakeMac(send={"error": "accessibility"}))
    tl.save_config(dict(json.load(open(cfg)), offset=[10, 10]), cfg)
    r = link.send("SPY")
    assert not r["ok"] and "Accessibility" in r["message"]
    assert "isn't open" in tl.Link(cfg, run=FakeMac(send={"error": "not_running"})).send("SPY")["message"]


def _req(port, path, *, origin=None, body=None, method=None):
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), (json.loads(r.read() or b"{}") if r.status != 204 else {})
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.loads(e.read() or b"{}")


def test_http_only_answers_the_tradestaar_site(cfg):
    mac = FakeMac()
    link = tl.Link(cfg, run=mac)
    tl.save_config(dict(json.load(open(cfg)), offset=[600, 45]), cfg)
    httpd = tl.serve(port=0, link=link)
    port = httpd.server_address[1]
    assert httpd.server_address[0] == "127.0.0.1"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        code, h, body = _req(port, "/ping", origin=SITE)
        assert code == 200 and body["calibrated"] and h["Access-Control-Allow-Origin"] == SITE
        code, h, _ = _req(port, "/symbol", origin=SITE, method="OPTIONS")
        assert code == 204 and h["Access-Control-Allow-Private-Network"] == "true"
        code, _, body = _req(port, "/symbol", origin=SITE, body={"symbol": "POAS"})
        assert code == 200 and body == {"ok": True, "symbol": "POAS"}
        n = len(mac.calls)
        code, h, body = _req(port, "/symbol", origin="https://evil.example", body={"symbol": "POAS"})
        assert code == 403 and "Access-Control-Allow-Origin" not in h and len(mac.calls) == n
        code, _, _ = _req(port, "/symbol", body={"symbol": "POAS"})          # no Origin header
        assert code == 403 and len(mac.calls) == n
        assert _req(port, "/order", origin=SITE, body={})[0] == 404
    finally:
        httpd.shutdown()


@pytest.fixture
def client():
    import web_app
    c = web_app.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = 1
    return c


def test_setup_page_and_download(client):
    html = client.get("/radar/webull").get_data(as_text=True)
    assert "Point at Webull's search box" in html and "Test with SPY" in html and "never places" in html
    assert "js/webull_link.js" in html
    r = client.get("/radar/webull/tradestaar-link.zip", headers={"X-Forwarded-Proto": "https"})
    assert r.status_code == 200 and r.mimetype == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.data))
    names = set(z.namelist())
    assert {"Tradestaar Link/tradestaar_link.py", "Tradestaar Link/install.command",
            "Tradestaar Link/uninstall.command", "Tradestaar Link/README.txt", "Tradestaar Link/config.json"} <= names
    assert (z.getinfo("Tradestaar Link/install.command").external_attr >> 16) & 0o111
    cfg = json.loads(z.read("Tradestaar Link/config.json"))
    assert cfg["origins"] == ["https://localhost"] and cfg["offset"] is None     # this site's own address
    assert cfg["setup_url"] == "https://localhost/radar/webull"


def test_radar_has_the_webull_button(client):
    html = client.get("/radar").get_data(as_text=True)
    assert 'id="rp-webull"' in html and 'id="rp-webull-auto"' in html and "/radar/webull" in html
    assert html.index("js/webull_link.js") < html.index("js/radar_panel.js")
    mini = client.get("/radar/mini").get_data(as_text=True)
    assert "js/webull_link.js" in mini
    js = (ROOT / "static/js/webull_link.js").read_text()
    assert "http://127.0.0.1:47821" in js and "order" not in js.lower().replace("orders", "")
