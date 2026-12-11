"""Shared keyed tile transforms and picture geometry for video puzzles."""

from fractions import Fraction
import hmac

import numpy as np


SAMPLE_RATE = 48_000
PAIR_BORDER = 8
RGB_SWAPS = ((0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0))
PALETTE_SHIFTS = (((0, 2, 1), (False, True, False)),
                  ((0, 1, 2), (False, True, True)),
                  ((0, 2, 1), (False, False, True)))


def chunk_seed(seed, index):
    return hmac.digest(seed, b"chunk" + index.to_bytes(8, "big"), "sha256")


def fit_picture(width, height, bounds):
    scale = min(Fraction(bounds[0], width), Fraction(bounds[1], height))
    return max(2, 2 * round(width * scale / 2)), max(2, 2 * round(height * scale / 2))


def permutation(seed, label, count, paired=False):
    """Order pieces as a keyed cycle or as symmetric pairs."""
    hashes = [hmac.digest(seed, label + i.to_bytes(8, "big"), "sha256") for i in range(count)]
    cycle = sorted(range(count), key=hashes.__getitem__)
    if paired:
        order = list(range(count))
        for a, b in zip(cycle[::2], cycle[1::2]):
            order[a], order[b] = b, a
        return hashes, order
    order = [0] * count
    for i, position in enumerate(cycle):
        order[position] = cycle[(i + 1) % count]
    return hashes, order


def negative_lut(low, high):
    table = np.arange(256, dtype=np.uint8)
    table[low:high + 1] = table[low:high + 1][::-1].copy()
    return table


LUMA_NEGATIVE = negative_lut(16, 235)
CHROMA_NEGATIVE = negative_lut(16, 240)
RECOMPRESSED_LUMA_NEGATIVE = LUMA_NEGATIVE[np.arange(256).clip(16, 235)]
RECOMPRESSED_CHROMA_NEGATIVE = CHROMA_NEGATIVE[np.arange(256).clip(16, 240)]
RGB_NEGATIVE = 255 - np.arange(256, dtype=np.uint8)


def planes(buffer, width, height, rgb=False):
    view = np.frombuffer(buffer, dtype=np.uint8)
    if rgb:
        return view.reshape(3, height, width)
    area = width * height
    chroma = area // 4
    return (view[:area].reshape(height, width),
            view[area:area + chroma].reshape(height // 2, width // 2),
            view[area + chroma:].reshape(height // 2, width // 2))


def tile_view(plane, rows, cols):
    h, w = plane.shape
    return plane.reshape(rows, h // rows, cols, w // cols)


def tile_borders(frame, key, strip=False, *, border_size=PAIR_BORDER):
    """Repeat each tile's edge into disposable guard pixels, or remove them."""
    source, target = (key.canvas, key.content_canvas) if strip else (key.content_canvas, key.canvas)
    result = bytearray(target[0] * target[1] * 3 // (1 if key.rgb else 2))
    for i, (origin, dest) in enumerate(zip(planes(frame, *source, key.rgb), planes(result, *target, key.rgb))):
        border = border_size if i == 0 or key.rgb else border_size // 2
        tiles = tile_view(origin, key.rows, key.cols)
        out = tile_view(dest, key.rows, key.cols)
        if strip:
            out[:] = tiles[:, border:-border, :, border:-border]
        else:
            padding = ((0, 0), (border, border), (0, 0), (border, border))
            out[:] = np.pad(tiles, padding, mode="edge")
    return result


def palette_mapping(key, color, negate, inverse):
    channels, complements = (0, 1, 2), (negate,) * 3
    if key.rgb:
        channels = RGB_SWAPS[color % len(RGB_SWAPS)]
    elif key.palette == "shift":
        channels, shift = PALETTE_SHIFTS[color % len(PALETTE_SHIFTS)]
        complements = tuple(negate ^ value for value in shift)
    if inverse:
        channels = tuple(channels.index(i) for i in range(3))
        complements = tuple(complements[i] for i in channels)
    return channels, complements


def negative_tables(key, clamp):
    if key.rgb:
        return RGB_NEGATIVE, RGB_NEGATIVE
    if clamp:
        return RECOMPRESSED_LUMA_NEGATIVE, RECOMPRESSED_CHROMA_NEGATIVE
    return LUMA_NEGATIVE, CHROMA_NEGATIVE


class TileMap:
    def __init__(self, key, chunk, inverse=False, clamp_negative=False):
        self.key = key
        self.negatives = negative_tables(key, clamp_negative)
        paired = key.version >= 2
        label = b"pairs" if paired else b"tiles"
        hashes, order = permutation(key.chunk_seed(chunk), label, key.rows * key.cols, paired=paired)
        groups = {}
        for dest, src in enumerate(order):
            flags = hashes[min(dest, src) if paired else dest][-1]
            flip_y = -1 if key.flips and flags & 1 else 1
            flip_x = -1 if key.flips and flags & 2 else 1
            negate = key.invert == "all" or (key.invert == "tiles" and bool(flags & 4))
            channels, complements = palette_mapping(key, hashes[src][-2], negate, inverse)
            if inverse:
                dest, src = src, dest
            groups.setdefault((flip_y, flip_x, channels, complements), []).append((dest, src))
        self.groups = []
        for effect, pairs in groups.items():
            dest, src = np.array(pairs).T
            self.groups.append((effect, np.divmod(dest, key.cols), np.divmod(src, key.cols)))

    def tiles(self, plane):
        return tile_view(plane, self.key.rows, self.key.cols).transpose(0, 2, 1, 3)

    def apply(self, frame, *, strip_border=0):
        width, height = self.key.canvas
        sources = tuple(map(self.tiles, planes(frame, width, height, self.key.rgb)))
        if strip_border:
            width -= 2 * self.key.cols * strip_border
            height -= 2 * self.key.rows * strip_border
            borders = (strip_border,) * 3 if self.key.rgb else (strip_border, strip_border // 2, strip_border // 2)
            sources = tuple(tiles[:, :, border:-border, border:-border] if border else tiles
                            for tiles, border in zip(sources, borders))
        result = bytearray(width * height * 3 // (1 if self.key.rgb else 2))
        for i, target in enumerate(planes(result, width, height, self.key.rgb)):
            dst = self.tiles(target)
            lut = self.negatives[0 if i == 0 else 1]
            for (sy, sx, channels, complements), (dy, dx), (oy, ox) in self.groups:
                pieces = sources[channels[i]][oy, ox, ::sy, ::sx]
                dst[dy, dx] = lut[pieces] if complements[i] else pieces
        return result
