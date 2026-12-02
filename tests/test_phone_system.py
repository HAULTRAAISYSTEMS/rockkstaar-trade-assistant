"""Phone design system: one look across pages, a solid dock, a clean avatar."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "static/css/phone_system.css").read_text()


def test_base_loads_phone_system_after_dock():
    base = (ROOT / "templates/base.html").read_text()
    assert "css/phone_system.css" in base
    assert base.index("css/phone_dock.css") < base.index("css/phone_system.css")


def test_phone_only():
    assert CSS.count("@media (max-width: 760px)") == 1
    body = CSS.split("@media (max-width: 760px)", 1)[1]
    assert body.rstrip().endswith("}")


def test_dock_is_solid_not_hazy():
    dock = CSS.split(".workspace-bar {", 1)[1].split("}", 1)[0]
    assert "#050b17" in dock and "backdrop-filter: none" in dock


def test_avatar_photo_fills_its_circle():
    photo = CSS.split(".mobile-app-nav__photo {", 1)[1].split("}", 1)[0]
    assert "object-fit: cover" in photo and "36px" in photo and "border-radius: 50%" in photo


def test_research_title_is_plain_sentence_case():
    title = CSS.split("body .intel-title,", 1)[1].split("}", 1)[0]
    assert "text-transform: none" in title and "28px" in title
    assert ".intel-title span" in CSS and "background: none" in CSS


def test_filters_are_sentence_case_mint_when_on():
    tab = CSS.split(".intel-tab {", 1)[1].split("}", 1)[0]
    assert "text-transform: none" in tab
    active = CSS.split(".intel-tab.active {", 1)[1].split("}", 1)[0]
    assert "93, 242, 192" in active


def test_selectors_outrank_desktop_bracket_rule():
    # command_center.css's :is(...) bracket rule is (0,3,1); ours must beat it.
    assert "html.has-dock.has-dock body .intel-hero" in CSS


def test_desktop_only_shortcuts_stay_hidden_on_phone():
    # intel.html hides .intel-desktop-shortcut on phone; the chip rule must not revive them.
    assert ".intel-quicklinks a:not(.intel-desktop-shortcut)" in CSS
