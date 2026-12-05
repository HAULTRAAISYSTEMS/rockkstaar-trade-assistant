"""The phone design system covers Portfolio, Terminal and Earnings Center too."""
from pathlib import Path

CSS = Path("static/css/phone_system.css").read_text()


def test_rollout_selectors_present():
    for sel in (".wa-card h2", ".wa-pill.is-on", ".ov-k", ".tw-title", ".tw-status .tw-chip", ".earn-scan-status"):
        assert f"html.has-dock.has-dock body {sel}" in CSS, sel


def test_terminal_desktop_keeps_uppercase_while_phone_uses_sentence_case():
    t = Path("templates/terminal.html").read_text()
    assert "◧</span> Terminal</span>" in t and ">Paper ticket</span>" in t
    assert ".tw-paper-flag { text-transform: uppercase; }" in t
    assert "text-transform: uppercase" in t.split(".tw-title {", 1)[1].split("}", 1)[0]
