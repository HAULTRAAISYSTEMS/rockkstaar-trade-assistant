#!/usr/bin/env python3
"""Tradestaar Link: puts the ticker you click in Tradestaar into Webull Desktop.

Runs on your Mac and listens only on 127.0.0.1 (this computer). When Radar
asks it to show a symbol it:
  1. brings Webull Desktop to the front,
  2. clicks Webull's own symbol search box (the spot you picked during setup),
  3. types the ticker and presses Return,
  4. switches back to the app you were in.

It never places, changes or cancels orders, never reads your account, and
refuses to type anything until setup has recorded where the search box is,
so letters can't land in an order ticket or trigger a Webull hotkey.

Standard library only. Needs macOS Accessibility permission for python3.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

VERSION = 1
PORT = 47821
HOME = os.path.expanduser("~/Library/Application Support/TradestaarLink")
CONFIG = os.path.join(HOME, "config.json")
SYMBOL = re.compile(r"^[A-Z]{1,5}([.\-][A-Z]{1,2})?$")
DEFAULTS = {"origins": ["http://localhost:5000", "http://127.0.0.1:5000"],
            "app": "Webull Desktop", "offset": None, "return_focus": True}

_lock = threading.Lock()


def load_config(path=CONFIG):
    cfg = dict(DEFAULTS)
    try:
        with open(path, encoding="utf-8") as fh:
            cfg.update(json.load(fh) or {})
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg, path=CONFIG):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
    os.replace(tmp, path)


def clean_symbol(raw):
    s = str(raw or "").strip().upper()
    return s if SYMBOL.match(s) else None


# ── macOS automation (JavaScript for Automation via osascript) ──────────────
# Arguments go in argv, never spliced into the script text.

JXA_WINDOW = r"""
function run(argv) {
  var app = argv[0];
  var se = Application('System Events');
  if (!se.processes.whose({name: app}).length) return JSON.stringify({error: 'not_running'});
  var p = se.processes.byName(app);
  if (!p.windows.length) return JSON.stringify({error: 'no_window'});
  var w = p.windows[0], pos = w.position(), size = w.size();
  return JSON.stringify({x: pos[0], y: pos[1], w: size[0], h: size[1]});
}
"""

JXA_MOUSE = r"""
ObjC.import('CoreGraphics');
function run(argv) {
  var loc = $.CGEventGetLocation($.CGEventCreate(null));
  return JSON.stringify({x: loc.x, y: loc.y});
}
"""

JXA_SEND = r"""
ObjC.import('CoreGraphics');
function click(x, y) {
  var p = $.CGPointMake(x, y);
  [$.kCGEventMouseMoved, $.kCGEventLeftMouseDown, $.kCGEventLeftMouseUp].forEach(function (t) {
    $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, t, p, $.kCGMouseButtonLeft));
    delay(0.04);
  });
}
function run(argv) {
  var app = argv[0], sym = argv[1], dx = Number(argv[2]), dy = Number(argv[3]), back = argv[4] === '1';
  var se = Application('System Events');
  if (!se.processes.whose({name: app}).length) return JSON.stringify({error: 'not_running'});
  var prev = se.processes.whose({frontmost: true})[0].name();
  Application(app).activate();
  delay(0.35);
  var p = se.processes.byName(app);
  if (!p.frontmost()) return JSON.stringify({error: 'not_front'});
  if (!p.windows.length) return JSON.stringify({error: 'no_window'});
  var pos = p.windows[0].position();
  var save = $.CGEventGetLocation($.CGEventCreate(null));
  click(pos[0] + dx, pos[1] + dy);
  delay(0.25);
  se.keystroke('a', {using: 'command down'});
  delay(0.05);
  se.keystroke(sym);
  delay(0.45);
  se.keyCode(36);
  delay(0.15);
  $.CGEventPost($.kCGHIDEventTap, $.CGEventCreateMouseEvent(null, $.kCGEventMouseMoved, save, $.kCGMouseButtonLeft));
  if (back && prev && prev !== app) { delay(0.2); se.processes.byName(prev).frontmost = true; }
  return JSON.stringify({ok: true, returned_to: back ? prev : null});
}
"""


def osascript(script, *args, timeout=8):
    try:
        r = subprocess.run(["osascript", "-l", "JavaScript", "-e", script, *[str(a) for a in args]],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": "script", "detail": type(exc).__name__}
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if "1002" in err or "not allowed" in err or "assistive" in err:
            return {"error": "accessibility"}
        if "-1743" in err or "Not authorized" in err:
            return {"error": "automation"}
        return {"error": "script", "detail": err[-200:]}
    try:
        return json.loads(r.stdout.strip() or "{}")
    except ValueError:
        return {"error": "script", "detail": r.stdout[-200:]}


MESSAGES = {
    "not_running": "Webull Desktop isn't open.",
    "no_window": "Webull Desktop has no window open.",
    "not_front": "Couldn't bring Webull Desktop to the front, so nothing was typed.",
    "not_calibrated": "Finish setup first: show Tradestaar Link where Webull's search box is.",
    "accessibility": "macOS blocked the keystrokes. Add python3 under System Settings → Privacy & Security → Accessibility.",
    "automation": "macOS blocked control of System Events. Allow it under Privacy & Security → Automation.",
    "script": "The Mac automation step failed.",
    "busy": "Still sending the last symbol.",
}


class Link:
    """Everything except HTTP, so it can be tested without a Mac."""

    def __init__(self, cfg_path=CONFIG, run=osascript):
        self.cfg_path = cfg_path
        self.run = run

    def cfg(self):
        return load_config(self.cfg_path)

    def status(self):
        c = self.cfg()
        return {"ok": True, "version": VERSION, "app": c["app"], "calibrated": bool(c.get("offset")),
                "python": os.path.realpath(sys.executable)}

    def calibrate(self, wait=4.0, sleep=time.sleep):
        """Record the mouse position relative to Webull's window after `wait` seconds."""
        c = self.cfg()
        sleep(wait)
        win = self.run(JXA_WINDOW, c["app"])
        if win.get("error"):
            return self._err(win)
        mouse = self.run(JXA_MOUSE)
        if mouse.get("error"):
            return self._err(mouse)
        dx, dy = mouse["x"] - win["x"], mouse["y"] - win["y"]
        if not (0 <= dx <= win["w"] and 0 <= dy <= win["h"]):
            return {"ok": False, "error": "outside", "message": "The pointer wasn't over the Webull window. Try again."}
        c["offset"] = [round(dx), round(dy)]
        save_config(c, self.cfg_path)
        return {"ok": True, "offset": c["offset"]}

    def send(self, raw):
        sym = clean_symbol(raw)
        if not sym:
            return {"ok": False, "error": "symbol", "message": "Not a stock symbol."}
        c = self.cfg()
        if not c.get("offset"):
            return {"ok": False, "error": "not_calibrated", "message": MESSAGES["not_calibrated"]}
        if not _lock.acquire(blocking=False):
            return {"ok": False, "error": "busy", "message": MESSAGES["busy"]}
        try:
            dx, dy = c["offset"]
            r = self.run(JXA_SEND, c["app"], sym, dx, dy, "1" if c.get("return_focus", True) else "0")
        finally:
            _lock.release()
        if r.get("error"):
            return self._err(r)
        return {"ok": True, "symbol": sym}

    @staticmethod
    def _err(r):
        return {"ok": False, "error": r["error"], "message": MESSAGES.get(r["error"], r["error"]),
                "detail": r.get("detail")}


def allowed(origin, cfg):
    if not origin:
        return False
    o = urlparse(origin)
    base = f"{o.scheme}://{o.netloc}".lower()
    return base in [x.rstrip("/").lower() for x in cfg.get("origins") or []]


def make_handler(link):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TradestaarLink/%d" % VERSION

        def log_message(self, *a):
            pass

        def _cors(self):
            origin = self.headers.get("Origin", "")
            if allowed(origin, link.cfg()):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                return True
            return False

        def _json(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _gate(self):
            if not allowed(self.headers.get("Origin", ""), link.cfg()):
                self._json(403, {"ok": False, "error": "origin", "message": "This site isn't allowed to use Tradestaar Link."})
                return False
            return True

        def do_GET(self):
            if self.path.split("?")[0] == "/ping":
                if self._gate():
                    self._json(200, link.status())
                return
            self._json(404, {"ok": False})

        def do_POST(self):
            path = self.path.split("?")[0]
            if path not in ("/symbol", "/calibrate"):
                return self._json(404, {"ok": False})
            if not self._gate():
                return
            try:
                n = min(int(self.headers.get("Content-Length") or 0), 512)
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                body = {}
            if path == "/symbol":
                self._json(200, link.send(body.get("symbol")))
            else:
                self._json(200, link.calibrate(wait=min(max(float(body.get("wait") or 4), 1), 10)))

    return Handler


def serve(port=PORT, link=None):
    link = link or Link()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(link))
    return httpd


if __name__ == "__main__":
    if not os.path.exists(CONFIG):
        save_config(dict(DEFAULTS))
    print("Tradestaar Link listening on http://127.0.0.1:%d" % PORT, flush=True)
    serve().serve_forever()
