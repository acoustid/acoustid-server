# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import xml.etree.ElementTree as ET

from acoustid.web.barcode import (
    BARCODE_FRAMES,
    CELL,
    HEIGHT,
    STEP,
    WIDTH,
    WINDOW,
    barcode_point,
    barcode_svg,
    barcode_swatch,
    barcode_windows,
    point_color,
    to_unsigned,
)
from tests import TEST_1A_FP_RAW

SVG = "{http://www.w3.org/2000/svg}"


def test_levels_are_gray_decoded_per_filter() -> None:
    # Filter 0 in the top two bits; codes 00, 01, 10, 11 are levels 0, 1, 3, 2.
    frame = 0b00_01_10_11 << 24
    [w] = barcode_windows([frame] * WINDOW)
    assert w[:4] == [0, 1, 3, 2]
    assert w[4:] == [0] * 12


def test_windows_every_step() -> None:
    frames = [0] * STEP + [0xFFFFFFFF] * STEP + [0] * STEP
    windows = barcode_windows(frames)
    assert len(windows) == 2
    # All ones is code 11, level 2, in half of each window.
    assert windows[0] == [1.0] * 16
    assert windows[1] == [1.0] * 16


def test_stored_fingerprints_are_signed() -> None:
    assert to_unsigned([-1, 5]) == [0xFFFFFFFF, 5]
    assert len(to_unsigned(list(range(2000)))) == BARCODE_FRAMES


def test_colors_match_the_fitted_reference() -> None:
    """Computed with scripts/barcode/fit.py from the same constants; the two
    must stay in sync."""
    windows = barcode_windows(to_unsigned(TEST_1A_FP_RAW))
    assert len(windows) == 7
    colors = [point_color(barcode_point(w)) for w in windows[:3]]
    assert colors == ["#e78113", "#d47d13", "#9b7211"]
    swatch = barcode_swatch(TEST_1A_FP_RAW)
    assert swatch is not None
    assert point_color(swatch) == "#9d670f"


def test_too_short_for_a_swatch() -> None:
    assert barcode_swatch([0] * (WINDOW - 1)) is None


def test_svg() -> None:
    root = ET.fromstring(barcode_svg(TEST_1A_FP_RAW))
    assert root.get("viewBox") == f"0 0 {WIDTH} {HEIGHT}"
    rects = root.findall(f"{SVG}rect")
    swatch, cells = rects[0], rects[1:]
    assert swatch.get("width") == swatch.get("height") == str(HEIGHT)
    assert len(cells) == 7
    # One square cell per window step.
    assert all(r.get("width") == r.get("height") == str(CELL) for r in cells)
    xs = [int(r.get("x") or 0) for r in cells]
    assert all(b - a == STEP for a, b in zip(xs, xs[1:]))
    assert root.find(f"{SVG}polyline") is not None
    assert root.find(f"{SVG}polygon") is not None


def test_svg_of_an_empty_fingerprint() -> None:
    root = ET.fromstring(barcode_svg([]))
    assert list(root) == []
