"""The standalone five-digit video puzzle. Keep the opening marker intact."""

import argparse
from dataclasses import dataclass
from fractions import Fraction
from getpass import getpass
import hashlib
import mmap
from pathlib import Path
import re
import secrets
import shutil
import struct
import sys
import tempfile
import zlib

import numpy as np

from media_io import (binary, display_size, ffmpeg, fit_samples, fraction, frame_from, frame_rate,
                      job_log, media_pipe, probe, publish, run)
from scramble_core import SAMPLE_RATE, TileMap, chunk_seed, fit_picture, permutation, planes, tile_borders


WIDTH, HEIGHT = 1280, 720
COLS, ROWS = 40, 24
BORDER = 4
CORE = (WIDTH - 2 * BORDER * COLS, HEIGHT - 2 * BORDER * ROWS)
FPS = 60
LEADER = 16
LAYOUTS = 12
LAYOUT_SPAN = 10
MAX_FRAMES = 10_800
MARKER_COLS, MARKER_ROWS = 32, 16
MAGIC = b"VSP1"
HEADER = struct.Struct(">4s8sIHHII")
CRC = struct.Struct(">I")
CODE = re.compile(r"[0-9]{5}\Z")


@dataclass(frozen=True)
class Carrier:
    frames: int
    width: int
    height: int
    rate: Fraction
    salt: bytes


@dataclass(frozen=True)
class ViewerGrid:
    seed: bytes
    cols, rows = COLS, ROWS
    version = 3
    invert = "tiles"
    flips = True
    rgb = False
    palette = "shift"

    @property
    def canvas(self):
        return WIDTH, HEIGHT

    @property
    def content_canvas(self):
        return CORE

    def chunk_seed(self, index):
        return chunk_seed(self.seed, index)


def validate_code(code):
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError("Enter exactly five digits, including any leading zeros.")
    return code


def puzzle_seed(code, salt):
    return hashlib.sha256(b"viewer frame shuffle v1\0" + salt + validate_code(code).encode("ascii")).digest()


def marker(carrier):
    body = HEADER.pack(MAGIC, carrier.salt, carrier.frames, carrier.width, carrier.height,
                       carrier.rate.numerator, carrier.rate.denominator)
    raw = (body + CRC.pack(zlib.crc32(body))).ljust(MARKER_COLS * MARKER_ROWS // 8, b"\0")
    bits = np.unpackbits(np.frombuffer(raw, dtype=np.uint8)).reshape(MARKER_ROWS, MARKER_COLS)
    frame = bytearray([128]) * (WIDTH * HEIGHT * 3 // 2)
    luma, _, _ = planes(frame, WIDTH, HEIGHT)
    luma[:] = 32 + 184 * bits[(np.arange(HEIGHT) * MARKER_ROWS // HEIGHT)[:, None],
                              np.arange(WIDTH) * MARKER_COLS // WIDTH]
    return frame


def read_marker(raw):
    body = raw[:HEADER.size]
    if not body.startswith(MAGIC) or raw[HEADER.size:HEADER.size + CRC.size] != CRC.pack(zlib.crc32(body)):
        return None
    _, salt, count, width, height, num, den = HEADER.unpack(body)
    if (not 1 <= count <= MAX_FRAMES or not 2 <= width <= CORE[0] or not 2 <= height <= CORE[1]
            or width % 2 or height % 2 or not den or not 1 <= Fraction(num, den) <= FPS):
        return None
    return Carrier(count, width, height, Fraction(num, den), salt)


def find_marker(source, video):
    command = ffmpeg("-threads", 3, "-i", source, "-map", f"0:{video['index']}", "-an",
                     "-vf", f"scale={MARKER_COLS}:{MARKER_ROWS}:flags=area,format=gray",
                     "-frames:v", LEADER + 8, "-fps_mode", "passthrough", "-threads", 2,
                     "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1")
    carrier, last = None, 0
    with media_pipe(command, False) as reader:
        for index in range(LEADER + 8):
            frame = frame_from(reader, MARKER_COLS * MARKER_ROWS)
            if not frame:
                break
            raw = np.packbits(np.frombuffer(frame, dtype=np.uint8) > 124).tobytes()
            candidate = read_marker(raw)
            if candidate is not None and carrier in (None, candidate):
                carrier, last = candidate, index + 1
    return carrier, max(last, LEADER) if carrier else 0


def spooling_limit(work):
    # Store the smaller active picture and leave space for the final MP4 and audio.
    return min(MAX_FRAMES, (shutil.disk_usage(work).free - 768 * 1024**2) // (CORE[0] * CORE[1] * 3 // 2))


def read_frames(source, video, rate, size, limit, skip=0, picture=None):
    fps = [f"fps={rate}:round=near"]
    if skip:
        fps.append(f"trim=start_frame={skip}")
    width, height = picture or size
    filters = fps + [f"scale={width}:{height}:flags=lanczos:out_color_matrix=bt709:out_range=tv", "format=yuv420p"]
    if picture and picture != size:
        filters.append(f"pad={size[0]}:{size[1]}:0:0")
    command = ffmpeg("-threads", 3, "-i", source, "-map", f"0:{video['index']}", "-an", "-sn", "-dn",
                     "-vf", ",".join(filters), "-frames:v", limit, "-fps_mode", "passthrough",
                     "-threads", 2, "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1")
    return media_pipe(command, False)


def tile_maps(seed, inverse):
    grid = ViewerGrid(seed)
    return grid, [TileMap(grid, index, inverse=inverse, clamp_negative=True) for index in range(LAYOUTS)]


def frame_order(seed, count):
    return permutation(seed, b"viewer frame order", count)[1]


def collect_frames(source, video, raw_path, rate, carrier, picture, maps, skip, limit, log, progress=None):
    decode = maps is not None
    if carrier and carrier.frames > limit:
        raise ValueError("Free more disk space before decoding this video.")
    if limit < 1:
        raise ValueError("Free more disk space for the video frames.")
    size = (WIDTH, HEIGHT) if decode else CORE
    read_limit = carrier.frames if carrier else limit + 1
    with raw_path.open("wb") as raw, read_frames(source, video, rate, size, read_limit, skip,
                                                  None if decode else picture) as reader:
        count = 0
        while data := frame_from(reader, size[0] * size[1] * 3 // 2):
            if decode:
                mapping = maps[(count // LAYOUT_SPAN) % LAYOUTS]
                data = mapping.apply(data, strip_border=BORDER)
            raw.write(data)
            count += 1
            if count % 300 == 0:
                log(f"Prepared {count:,} picture frames")
            if progress and count % 100 == 0:
                progress(count)
    if not count or count > limit:
        raise ValueError("This clip is empty, too long, or needs more temporary disk space.")
    if carrier and count != carrier.frames:
        raise ValueError(f"The rendition contains {count:,} of {carrier.frames:,} puzzle frames. Use the complete 60 fps video.")
    return count


def write_picture(raw_path, destination, carrier, seed, grid, maps, encode, log, progress=None):
    size = (WIDTH, HEIGHT) if encode else CORE
    if encode:
        order = frame_order(seed, carrier.frames)
        filters = []
    else:
        order = np.argsort(frame_order(seed, carrier.frames))
        filters = ["-vf", f"crop={carrier.width}:{carrier.height}:0:0,setsar=1"]
    command = ffmpeg("-f", "rawvideo", "-pixel_format", "yuv420p", "-video_size", f"{size[0]}x{size[1]}",
                     "-color_range", "tv", "-colorspace", "bt709", "-framerate", FPS if encode else carrier.rate,
                     "-i", "pipe:0", *filters, "-an", "-c:v", "libx264", "-preset", "ultrafast" if encode else "veryfast",
                     "-crf", 16 if encode else 18, "-threads", 4, "-pix_fmt", "yuv420p", "-colorspace", "bt709",
                     "-color_primaries", "bt709", "-color_trc", "bt709", destination)
    frame_bytes = CORE[0] * CORE[1] * 3 // 2
    with raw_path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as raw, media_pipe(command, True) as writer:
        if encode:
            writer.write(marker(carrier) * LEADER)
        for position, index in enumerate(order):
            start = index * frame_bytes
            frame = raw[start:start + frame_bytes]
            if encode:
                frame = tile_borders(frame, grid, border_size=BORDER)
                frame = maps[(position // LAYOUT_SPAN) % LAYOUTS].apply(frame)
            writer.write(frame)
            if (position + 1) % 300 == 0:
                log(f"Rendered {position + 1:,}/{carrier.frames:,} picture frames")
            if progress and (position + 1) % 100 == 0:
                progress(position + 1)


def shuffle_sound(samples, seed, inverse=False, fade=True):
    # Reverse and shuffle 230 ms pieces, including the short final piece.
    step = round(SAMPLE_RATE * 0.23)
    length = len(samples)
    count = (length + step - 1) // step
    _, order = permutation(seed, b"viewer audio order", count)
    output = np.empty_like(samples)
    position = 0
    for original in order:
        start = original * step
        size = min(step, length - start)
        if inverse:
            output[start:start + size] = samples[position:position + size][::-1]
        else:
            piece = output[position:position + size]
            piece[:] = samples[start:start + size][::-1]
            # Keep the cuts from popping. Leave the decoded waveform alone on recovery.
            edge = min(144, size // 2)
            if fade and edge:
                ramp = np.linspace(0, 1, edge)[:, None]
                piece[:edge] = (piece[:edge] * ramp).astype(np.int16)
                piece[-edge:] = (piece[-edge:] * ramp[::-1]).astype(np.int16)
        position += size
    return output


def write_sound(source, video, audio, carrier, seed, work, encode, tagged, skip):
    offset = fraction(audio.get("start_time")) - fraction(video.get("start_time"))
    want = round(carrier.frames * SAMPLE_RATE / carrier.rate)
    filters = [f"asetpts=PTS-STARTPTS+({float(offset):.9f})/TB", f"aresample={SAMPLE_RATE}:async=1:first_pts=0"]
    if not encode and tagged:
        filters += [f"atrim=start_sample={round(skip * SAMPLE_RATE / FPS)}", "asetpts=PTS-STARTPTS",
                    f"asetrate={round(SAMPLE_RATE * carrier.rate / FPS)}", f"aresample={SAMPLE_RATE}"]
    samples = run(ffmpeg("-i", source, "-map", f"0:{audio['index']}", "-vn", "-af", ",".join(filters),
                         "-t", float(carrier.frames / carrier.rate) + 0.1, "-ac", 2, "-ar", SAMPLE_RATE,
                         "-f", "s16le", "pipe:1"))
    pcm = fit_samples(np.frombuffer(samples, dtype="<i2").reshape(-1, 2), want)
    result = shuffle_sound(pcm, seed, inverse=not encode)
    destination = work / "audio.m4a"
    effects = []
    if encode:
        effects = ["-af", f"asetrate={round(SAMPLE_RATE * FPS / carrier.rate)},aresample={SAMPLE_RATE},"
                   f"adelay={round(LEADER * SAMPLE_RATE / FPS)}S:all=1"]
    with media_pipe(ffmpeg("-f", "s16le", "-ar", SAMPLE_RATE, "-ac", 2, "-i", "pipe:0", *effects,
                           "-c:a", "aac", "-b:a", "192k", destination), True) as writer:
        writer.write(result.tobytes())
    return destination


def render(source, destination, code, log, *, encode=False, report=None):
    code = validate_code(code)
    source = source.resolve(strict=True)
    destination = destination.absolute()
    if destination.exists():
        raise ValueError("Choose a new file for the output.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    video, audio = probe(source)
    if not video:
        raise ValueError("The input has no video track.")
    rate = min(Fraction(FPS), frame_rate(video))
    picture = fit_picture(*display_size(video), CORE)
    carrier, skip = (None, 0) if encode else find_marker(source, video)
    tagged = carrier is not None
    if tagged:
        if frame_rate(video) < Fraction(59):
            raise ValueError("Use the complete 60 fps rendition of this puzzle.")
        rate = Fraction(FPS)
        picture = (carrier.width, carrier.height)
    salt = secrets.token_bytes(8) if encode else carrier.salt if tagged else bytes(8)
    seed = puzzle_seed(code, salt)
    grid, maps = tile_maps(seed, not encode)
    with tempfile.TemporaryDirectory(prefix=".viewer-shuffle-", dir=destination.parent) as directory:
        work = Path(directory)
        raw = work / "picture.yuv"
        limit = spooling_limit(work)
        duration = fraction(video.get("duration"))
        if not tagged and (not encode or report) and not duration:
            duration = fraction(run([binary("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                                     "-of", "default=noprint_wrappers=1:nokey=1", str(source)]).decode().strip())
        if not encode and not tagged:
            # An ordinary video becomes a glitch preview. Keep its lifetime and use fewer frames if needed.
            rate = min(rate, Fraction(30))
            if duration and limit > 0 and duration * rate > limit - 2:
                rate = min(rate, Fraction(max(1, int((limit - 2) / duration))))
                if round(duration * rate) > limit:
                    raise ValueError("Free more temporary space or use a shorter video.")
            log(f"No puzzle marker found. Rendering a glitch preview at {rate} fps.")
        expected = carrier.frames if carrier else round(duration * rate) if duration else None
        if report:
            report("reading", 0, expected)
        log("Preparing source frames" if encode else "Reading the video and undoing tile colors")
        count = collect_frames(source, video, raw, rate, carrier, picture, None if encode else maps,
                               skip, limit, log, (lambda done: report("reading", done, expected)) if report else None)
        carrier = carrier or Carrier(count, *picture, rate, salt)
        log(f"Rendering {count:,} frames · {COLS}×{ROWS} grid · {'global frame shuffle' if encode else 'inverse frame shuffle'}")
        picture_path = work / "picture.mp4"
        if report:
            report("rendering", 0, count)
        write_picture(raw, picture_path, carrier, seed, grid, maps, encode, log,
                      (lambda done: report("rendering", done, count)) if report else None)
        raw.unlink()
        inputs, streams = ["-i", picture_path], ["-map", "0:v:0"]
        if audio:
            log("Shuffling short stereo pieces" if encode else "Restoring stereo piece order")
            if report:
                report("audio", 0, None)
            sound = write_sound(source, video, audio, carrier, seed, work, encode, tagged, skip)
            inputs += ["-i", sound]
            streams += ["-map", "1:a:0"]
        staged = work / "result.mp4"
        if report:
            report("finishing", 0, None)
        run(ffmpeg(*inputs, *streams, "-c", "copy", "-movflags", "+faststart", staged))
        output_video, _ = probe(staged)
        if not output_video or int(output_video.get("nb_frames", 0)) != count + (LEADER if encode else 0):
            raise RuntimeError("The output video did not pass its frame count check.")
        publish(staged, destination)
    log(f"Saved {destination.name} · {destination.stat().st_size:,} bytes")
    return tagged


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("encode", "decode"))
    cli.add_argument("input", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--code-stdin", action="store_true", help="read one five-digit code line from stdin")
    args = cli.parse_args()
    try:
        code = sys.stdin.readline().removesuffix("\n") if args.code_stdin else getpass("Five-digit code: ")
        with job_log(args.output.absolute().parent / "logs", f"viewer-{args.mode}") as log:
            render(args.input, args.output, code, log, encode=args.mode == "encode")
    except (EOFError, ValueError, RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
