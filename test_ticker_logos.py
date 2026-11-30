"""Company symbol beside every ticker: one site-wide script, loaded on every page."""
import pathlib

JS = pathlib.Path(__file__).with_name("static") / "js" / "ticker_logos.js"


def test_script_is_loaded_site_wide():
    base = pathlib.Path(__file__).with_name("templates").joinpath("base.html").read_text()
    assert "js/ticker_logos.js" in base


def test_script_finds_tickers_and_falls_back_quietly():
    src = JS.read_text()
    assert "assets.parqet.com/logos/symbol/" in src           # same source as the market tape
    assert "financialmodelingprep.com/image-stock/" in src    # second try
    assert "MutationObserver" in src                          # live-drawn lists get logos too
    assert ".cmd27-chip[data-ticker]" in src and "[data-tk-logo]" in src
    assert "te-ticker-row" in src                             # watchlist rows keep their own mark
    for fut in ("ES:", "NQ:", "VIX:"):                        # futures/indices: a wrong logo is worse than none
        assert fut in src


def test_globe_tower_tags_draw_the_symbol():
    src = (JS.parent / "command_center_3d.js").read_text()
    assert "function logoFor(sym)" in src and "drawLogo(ctx, lg" in src
    assert "assets.parqet.com/logos/symbol/" in src


def test_terminal_stock_and_research_labels_are_covered():
    src = JS.read_text()
    for cls in (".tw-sym-ticker", ".tw-wl-sym", ".detail-ticker", ".th-symbol", ".setup-tkr", ".cr-symbol", ".lab-symbol"):
        assert cls in src
    assert ".tw-tape" in src          # scrolling tapes keep their measured widths
    assert "[data-ticker]" in src     # rows tagged with their ticker


def test_redrawn_lists_show_known_logos_instantly():
    src = JS.read_text()
    assert "tkLogoOk" in src and "is-instant" in src      # known logos skip the fade-in
    assert "window.TkLogo = { mark: mark }" in src
    picture = (JS.parent / "command_center_picture.js").read_text()
    assert "window.TkLogo.mark(el.firstChild, sym)" in picture   # orbit chips get the logo before they're measured
