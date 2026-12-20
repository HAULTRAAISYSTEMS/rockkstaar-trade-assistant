"""A hung company-name lookup must not freeze the search box (Chromium)."""
import shutil
from urllib.parse import urlsplit

import pytest

PAGE = """<!doctype html><body><button id="workspace-search-open">Search</button>
<dialog id="workspace-search" data-user="t" data-thesis-url="/thesis" data-checks-url="/checks">
 <button id="workspace-search-close">x</button>
 <select id="workspace-mode"><option value="trade">Trading</option><option value="research">Research</option></select>
 <input id="workspace-query" type="search">
 <div id="workspace-results">
  <a id="workspace-ticker" href="/research" data-research-url="/research" hidden><strong></strong></a>
  <div id="workspace-company-jumps" hidden></div><div id="workspace-company-results"></div>
  <a data-workspace-destination data-mode="trade" href="/terminal"><strong>Terminal</strong><small>Charts</small></a>
  <p id="workspace-empty" hidden>No match</p>
 </div></dialog><script src="/static/js/workspace.js"></script></body>"""


def test_enter_still_opens_the_company_when_the_name_lookup_hangs():
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("chromium") or shutil.which("google-chrome")
    if not chrome:
        pytest.skip("needs a system Chromium")
    js = open("static/js/workspace.js", encoding="utf-8").read()
    seen = []

    def handle(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(content_type="text/html", body=PAGE)
        if path == "/static/js/workspace.js":
            return route.fulfill(content_type="text/javascript", body=js)
        if path == "/api/symbols/search":
            seen.append(path)
            return                                   # never answers: the hang
        seen.append(path)
        return route.fulfill(content_type="text/html", body="<p>company page</p>")

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        page = browser.new_page()
        page.route("**/*", handle)
        page.goto("http://app.test/")
        page.click("#workspace-search-open")
        page.fill("#workspace-query", "strl")
        page.wait_for_selector("#workspace-company-jumps a")
        page.press("#workspace-query", "Enter")
        page.wait_for_url("**/research?ticker=STRL*", timeout=6000)
        assert "/api/symbols/search" in seen
        browser.close()
