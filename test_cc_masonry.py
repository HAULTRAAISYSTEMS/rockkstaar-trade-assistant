"""Command Center cards stack without row gaps on laptop and desktop widths."""
from pathlib import Path


def test_intel_cards_use_columns_not_rows():
    css = Path("static/css/command_center_picture.css").read_text()
    tail = css[css.rindex("Columns stack each card"):]
    assert "column-count: 2" in tail and "break-inside: avoid" in tail and "column-count: 3" in tail
    assert "@media (min-width: 761px)" in tail          # phones keep their single column
