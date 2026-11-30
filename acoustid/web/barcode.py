# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

"""Fingerprint barcodes, drawn as SVG.

Each frame of a Chromaprint fingerprint packs 16 filter outputs, each
quantized to 4 levels and stored as 2 Gray-coded bits. Averaging the decoded
levels over windows of about 10 seconds gives one 16-value summary per
window, which barely changes with bit errors, small offsets or remastering,
but does change with the music. The summaries are projected onto 3 fixed
directions, which become a color, so the same song gets the same colors on
every page.

The barcode is one square cell per window step, centered on its window, and
under it a line of how much each frame differs from the one before, which
shows the song's structure. In front, a swatch: the color of the mean of all
the windows, the color of the whole song. It depends on this fingerprint
alone, so it can be compared across pages and stored.

The constants are fitted by scripts/barcode/fit.py, which mirrors the color
code below to score it; keep the two in sync.
"""

import array
import math
import sys
from collections.abc import Sequence
from typing import NamedTuple

# Bump when the drawing changes: it is part of the image URLs, which are
# cached for a year.
BARCODE_VERSION = 1

# The drawings show the first two minutes of a fingerprint.
BARCODE_FRAMES = 948

# BEGIN BARCODE_BASIS (written by scripts/barcode/fit.py)
BARCODE_BASIS = {
    "window": 80,
    "step": 40,
    "mean": [1.45249, 1.47820, 1.33808, 1.42064, 1.38322, 1.54985, 1.59962, 1.44106, 1.52650, 1.59431, 1.36587, 1.40155, 1.32332, 1.56010, 1.57039, 1.67342],
    "std": [0.77579, 0.76463, 0.76067, 0.15713, 0.12583, 0.71967, 0.73410, 0.10596, 0.17159, 0.10299, 0.43195, 0.14014, 0.15436, 0.11289, 0.75149, 0.17131],
    "axes": [
        [-0.12790, 0.97715, -0.04887, 0.00408, -0.00214, 0.00854, -0.01250, -0.00025, -0.00837, -0.00605, 0.13743, 0.02502, 0.01756, 0.00734, 0.07878, -0.00135],
        [-0.12767, 0.09924, 0.91401, 0.00100, -0.00080, 0.28279, -0.01397, -0.00148, 0.00102, 0.00622, -0.23652, 0.00568, 0.01176, 0.00418, -0.04153, -0.01943],
        [0.96013, 0.09248, 0.07818, -0.02276, -0.01578, -0.16098, -0.12212, 0.00493, 0.01678, -0.02319, -0.13909, -0.00420, -0.02300, 0.01881, -0.02700, -0.00856],
    ],
    "quantiles": [
        [-2.5118, -1.8518, -1.6110, -1.4049, -1.2272, -1.0761, -0.9461, -0.8339, -0.7311, -0.6338, -0.5401, -0.4508, -0.3637, -0.2767, -0.1905, -0.1051, -0.0201, 0.0647, 0.1497, 0.2367, 0.3250, 0.4135, 0.5059, 0.6026, 0.7083, 0.8242, 0.9512, 1.0942, 1.2580, 1.4487, 1.6703, 1.9196, 2.8324],
        [-3.5672, -1.7729, -1.4608, -1.2523, -1.0916, -0.9578, -0.8392, -0.7318, -0.6319, -0.5375, -0.4512, -0.3698, -0.2923, -0.2144, -0.1389, -0.0627, 0.0121, 0.0874, 0.1615, 0.2376, 0.3149, 0.3941, 0.4754, 0.5609, 0.6508, 0.7455, 0.8498, 0.9669, 1.0985, 1.2536, 1.4369, 1.6832, 3.6397],
        [-3.1633, -1.8005, -1.5554, -1.3740, -1.2177, -1.0758, -0.9492, -0.8295, -0.7202, -0.6160, -0.5164, -0.4212, -0.3305, -0.2440, -0.1586, -0.0743, 0.0103, 0.0948, 0.1801, 0.2669, 0.3549, 0.4456, 0.5403, 0.6342, 0.7275, 0.8321, 0.9404, 1.0569, 1.1868, 1.3389, 1.5276, 1.7832, 2.7842],
    ],
}  # fmt: skip
# END BARCODE_BASIS

WINDOW: int = BARCODE_BASIS["window"]  # type: ignore[assignment]
STEP: int = BARCODE_BASIS["step"]  # type: ignore[assignment]
assert WINDOW % STEP == 0

GRAY_LEVEL = (0, 1, 3, 2)
# For each of the four filters in a byte, first one in the top bits, a
# translation table from the byte's value to that filter's level.
LEVEL_TABLES = [
    bytes(GRAY_LEVEL[(b >> (6 - 2 * k)) & 3] for b in range(256)) for k in range(4)
]

# The drawing, in frames: a square swatch, then cells STEP frames wide and
# tall, and the line under them.
CELL = STEP
GAP = 3
LINE = 24
HEIGHT = CELL + GAP + LINE
SWATCH = HEIGHT
X0 = SWATCH + 10
WIDTH = X0 + BARCODE_FRAMES
# Frames per point of the line, about one second.
LINE_STEP = 8
LINE_COLOR = "#4a5463"
LINE_FILL = "#d5dae1"


def to_unsigned(fingerprint: Sequence[int]) -> list[int]:
    """The stored fingerprint is int4[]; the bits are what matter."""
    return [x & 0xFFFFFFFF for x in fingerprint[:BARCODE_FRAMES]]


def frame_bytes(frames: Sequence[int]) -> bytes:
    """The frames as big-endian bytes, so byte 0 of each holds filters 0-3."""
    data = array.array("I", frames)
    if sys.byteorder == "little":
        data.byteswap()
    return data.tobytes()


def block_sums(raw: bytes) -> list[int]:
    """The 16 filter levels summed over the frames in `raw`. Translating each
    byte to a level and summing the bytes keeps the per-frame work in C."""
    sums = []
    for byte in range(4):
        column = raw[byte::4]
        for table in LEVEL_TABLES:
            sums.append(sum(column.translate(table)))
    return sums


def barcode_windows(frames: Sequence[int]) -> list[list[float]]:
    """One 16-value summary per window, a window every STEP frames."""
    raw = frame_bytes(frames)
    size = 4 * STEP
    blocks = []
    for start in range(0, len(raw) - size + 1, size):
        end = start + size
        blocks.append(block_sums(raw[start:end]))
    per_window = WINDOW // STEP
    windows = []
    for i in range(len(blocks) - per_window + 1):
        end = i + per_window
        inside = blocks[i:end]
        windows.append([sum(b[k] for b in inside) / WINDOW for k in range(16)])
    return windows


def mean_window(windows: Sequence[Sequence[float]]) -> list[float]:
    return [sum(w[k] for w in windows) / len(windows) for k in range(16)]


def project(w: Sequence[float]) -> list[float]:
    mean, std, axes = BARCODE_BASIS["mean"], BARCODE_BASIS["std"], BARCODE_BASIS["axes"]
    return [
        sum(a * (w[k] - mean[k]) / std[k] for k, a in enumerate(axis))  # type: ignore[index]
        for axis in axes  # type: ignore[attr-defined]
    ]


def quantile_rank(x: float, q: Sequence[float]) -> float:
    """Where x falls in a sorted table of quantiles, from 0 to 1."""
    if x <= q[0]:
        return 0.0
    if x >= q[-1]:
        return 1.0
    i = 1
    while q[i] < x:
        i += 1
    return (i - 1 + (x - q[i - 1]) / (q[i] - q[i - 1])) / (len(q) - 1)


class BarcodePoint(NamedTuple):
    """A window summary's rank, 0 to 1, on each of the color directions."""

    lightness: float
    u: float
    v: float


def barcode_point(w: Sequence[float]) -> BarcodePoint:
    quantiles = BARCODE_BASIS["quantiles"]
    return BarcodePoint(
        *(quantile_rank(x, quantiles[c]) for c, x in enumerate(project(w)))  # type: ignore[index]
    )


def oklab_to_linear(L: float, a: float, b: float) -> tuple[float, float, float]:
    l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (
        4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
        -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
        -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_,
    )


def max_chroma(L: float, hue: float) -> float:
    """The largest OKLab chroma that sRGB can show at this lightness and hue."""
    lo, hi = 0.0, 0.4
    for _ in range(20):
        mid = (lo + hi) / 2
        c = oklab_to_linear(L, mid * math.cos(hue), mid * math.sin(hue))
        if all(-1e-6 <= x <= 1 + 1e-6 for x in c):
            lo = mid
        else:
            hi = mid
    return lo


def point_color(p: BarcodePoint) -> str:
    """The first direction sets the OKLab lightness, the other two a point in
    a square that becomes hue and chroma, with chroma scaled to what the
    screen can show there, so no color gets clipped into another."""
    u, v = 2 * p.u - 1, 2 * p.v - 1
    hue = math.atan2(v, u)
    L = 0.45 + 0.43 * p.lightness
    C = max_chroma(L, hue) * (0.25 + 0.75 * min(1.0, max(abs(u), abs(v))))
    rgb = []
    for c in oklab_to_linear(L, C * math.cos(hue), C * math.sin(hue)):
        c = max(0.0, min(1.0, c))
        s = 1.055 * c ** (1 / 2.4) - 0.055 if c > 0.0031308 else 12.92 * c
        rgb.append(round(255 * s))
    return "#%02x%02x%02x" % tuple(rgb)


def barcode_swatch(fingerprint: Sequence[int]) -> BarcodePoint | None:
    """The color of the whole song, or None if it is too short for a window."""
    windows = barcode_windows(to_unsigned(fingerprint))
    return barcode_point(mean_window(windows)) if windows else None


def popcount(x: int) -> int:
    return bin(x).count("1")


def change_line(frames: Sequence[int]) -> list[float]:
    """How much each frame differs from the one before, one value per
    LINE_STEP frames, lightly smoothed and scaled to 0..1 between its 5th
    and 95th percentile, so a single spike does not flatten the rest."""
    changes = [popcount(a ^ b) / 32 for a, b in zip(frames, frames[1:])]
    n = len(changes) // LINE_STEP
    values = []
    for i in range(n):
        start = i * LINE_STEP
        end = start + LINE_STEP
        values.append(sum(changes[start:end]) / LINE_STEP)
    smoothed = []
    for i in range(n):
        start, end = max(0, i - 1), i + 2
        near = values[start:end]
        smoothed.append(sum(near) / len(near))
    if not smoothed:
        return []
    lo, hi = percentile(smoothed, 5), percentile(smoothed, 95)
    span = hi - lo or 1.0
    return [min(1.0, max(0.0, (x - lo) / span)) for x in smoothed]


def percentile(values: Sequence[float], p: float) -> float:
    """Linear interpolation between the closest ranks, like numpy's default."""
    s = sorted(values)
    pos = (len(s) - 1) * p / 100
    i = int(pos)
    j = min(i + 1, len(s) - 1)
    return s[i] + (s[j] - s[i]) * (pos - i)


def barcode_svg(fingerprint: Sequence[int]) -> str:
    frames = to_unsigned(fingerprint)
    windows = barcode_windows(frames)
    parts = []
    if windows:
        swatch = point_color(barcode_point(mean_window(windows)))
        parts.append(f'<rect width="{SWATCH}" height="{HEIGHT}" fill="{swatch}"/>')
    for i, w in enumerate(windows):
        x = X0 + i * STEP + (WINDOW - STEP) // 2
        color = point_color(barcode_point(w))
        parts.append(f'<rect x="{x}" width="{CELL}" height="{CELL}" fill="{color}"/>')
    line = change_line(frames)
    if len(line) >= 2:
        top, bottom = CELL + GAP + 1, HEIGHT - 0.5
        points = " ".join(
            "%d,%.1f"
            % (X0 + LINE_STEP * i + LINE_STEP // 2, bottom - t * (bottom - top))
            for i, t in enumerate(line)
        )
        first = X0 + LINE_STEP // 2
        last = X0 + LINE_STEP * (len(line) - 1) + LINE_STEP // 2
        parts.append(
            f'<polygon points="{first},{bottom} {points} {last},{bottom}" fill="{LINE_FILL}"/>'
        )
        parts.append(
            f'<polyline points="{points}" fill="none" stroke="{LINE_COLOR}" '
            'stroke-width="1.25" stroke-linejoin="round" '
            'vector-effect="non-scaling-stroke" shape-rendering="geometricPrecision"/>'
        )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}" '
        'shape-rendering="crispEdges">' + "".join(parts) + "</svg>"
    )
