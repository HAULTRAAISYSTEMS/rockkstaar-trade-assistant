"""Optional end-to-end workbench test using Playwright and local Chromium."""
from datetime import date
import shutil
from urllib.parse import urlsplit

import pytest

from test_wealth_routes import client, env  # noqa: F401


def test_save_drafts_and_confirm_one_gate_in_chromium(env):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("chromium") or shutil.which("google-chrome")
    if not chrome:
        pytest.skip("Use a system Chromium installation for the panel test")
    from flask import render_template
    from jinja2 import ChoiceLoader, DictLoader
    app = env[0]
    a = client(app, 1)
    # Render the real panel and API helpers in isolation from unrelated dashboards.
    app.jinja_env.loader = ChoiceLoader([DictLoader({"_ipo_intelligence.html": "", "_dollar_assets.html": ""}),
                                       app.jinja_env.loader])
    with app.test_request_context("/fundamentals?tab=mcff"):
        html = render_template("_mcff_panel.html", ticker="KLAC") + "<script>MCFF.start()</script>"
    path = "/api/wealth/mcff/KLAC"
    posts = []

    def handle(route):
        req = route.request
        url = urlsplit(req.url).path
        if url == "/":
            return route.fulfill(content_type="text/html", body=html)
        if not url.startswith("/api/wealth/mcff/"):
            return route.fulfill(status=204)
        if url == path + "/autodraft":
            draft = {"score": 8, "evidence": "Switching requires extensive retraining.",
                     "sources": [{"label": "Report", "url": "https://www.sec.gov/Archives/report.htm"}]}
            return route.fulfill(json={"ok": True, "drafts": dict.fromkeys(("moat", "ceo", "future"), draft)})
        if req.method == "POST" and not url.endswith("/check-claims"):   # read-only comparison, not a save
            posts.append((url, req.post_data_json))
        result = a.open(url, method=req.method, json=req.post_data_json)
        route.fulfill(status=result.status_code, json=result.get_json())

    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(6000)
        page.route("**/*", handle)
        page.goto("https://workbench.test/")
        page.locator('[data-g="future"][data-unconfirmed]').wait_for()
        page.fill("[name=buy_high]", "220")
        page.fill('[data-g="moat"] [name=verified_on]', date.today().isoformat())
        page.click("#mf button[type=submit]")
        page.locator('[data-confirm="moat"]').wait_for()
        assert [url for url, _ in posts] == [path]
        assert not posts[0][1]["ceo"]["verified_on"]
        page.click('[data-confirm="moat"]')
        page.locator('[data-g="moat"] .wa-origin.investor').wait_for()
        assert posts[-1][0] == path + "/confirm" and posts[-1][1]["gate"] == "moat"
        assert page.locator(".wa-origin.investor").count() == 1
        assert not errors
        browser.close()
    gates = a.get(path).get_json()["evaluation"]["gates"]
    assert [g for g in gates if gates[g].get("counted")] == ["moat"]
