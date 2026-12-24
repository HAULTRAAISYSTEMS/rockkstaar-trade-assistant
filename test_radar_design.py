"""Radar layout guards: the scan comes before the news panels, rows show which
pillar failed, the catalyst gets room, and one accent colour is used."""
import pathlib
import re

ROOT = pathlib.Path(__file__).parent
HTML = (ROOT / "templates/radar.html").read_text()
JS = (ROOT / "static/js/radar.js").read_text()
CSS = (ROOT / "static/css/radar.css").read_text()


def test_scan_and_running_now_come_before_the_news_panels():
    order = [HTML.index(f'id="{i}"') for i in ("rd-run", "rd-rows", "rd-before", "rd-feed", "rd-perf")]
    assert order == sorted(order)


def test_every_section_id_still_exists_once():
    for i in ("rd-run", "rd-run-list", "rd-rows", "rd-before-list", "rd-feed-list", "rd-perf-rows",
              "rd-sources", "rd-halts", "rd-top", "rd-risk", "rd-criteria", "rd-alert-settings"):
        assert HTML.count(f'id="{i}"') == 1, i


def test_pillars_are_lettered_so_a_failed_one_is_obvious():
    assert "PILLETTER = {price: 'P', gain: 'G', rvol: 'V', float: 'F', catalyst: 'C'}" in JS
    assert "el('span', 'rd-pill is-' + st, PILLETTER[k])" in JS
    assert "NAMES[k] + ': ' + WORD[st]" in JS          # the full name stays on hover and for screen readers


def test_unknown_never_renders_as_a_pass():
    assert re.search(r"\.rd-pill\.is-nodata\{[^}]*dashed", CSS)
    assert re.search(r"\.rd-pill\.is-pass\{[^}]*var\(--rd-up\)", CSS)


def test_catalyst_is_clamped_to_two_lines_not_one_word_per_line():
    assert "-webkit-line-clamp:2" in CSS
    assert re.search(r"\.rd-cat\{[^}]*min-width:260px", CSS)
    assert "rd-cat-h" in JS and "rd-cat-box" in JS


def test_one_accent_colour():
    assert ".rd{--rd-mag:var(--rd-cyan)}" in CSS


def test_phone_layout_stacks_rows_without_sideways_scroll():
    block = CSS[CSS.index("@media (max-width:760px){\n  .rd-table,.rd-table tbody"):]
    assert "display:none" in block and "grid-template-columns:1fr auto auto" in block
    assert ".rd-table-wrap{overflow:visible}" in block


def test_huge_relative_volume_is_abbreviated_not_cut_off():
    assert "function rvolText" in JS and "'K'" in JS
