import re

from ctxlens.cli import _parse_window
from ctxlens.markers import MARKER_PREFIX, generate_marker


def test_marker_format():
    marker = generate_marker()
    assert marker.startswith(MARKER_PREFIX)
    assert re.fullmatch(r"CTXLENS-[0-9A-F]{12}", marker)


def test_parse_window():
    assert _parse_window("3m") == 3
    assert _parse_window("2h") == 120
    assert _parse_window("1d") == 1440
    assert _parse_window("45") == 45
    assert _parse_window(None) == 180
    assert _parse_window("999d") == 1440
