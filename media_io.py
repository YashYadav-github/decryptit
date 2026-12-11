"""Shared FFmpeg, file output, and run logging helpers."""

from contextlib import contextmanager
from datetime import datetime
import errno
from fractions import Fraction
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time

import numpy as np


HERE = Path(__file__).resolve().parent


def binary(name):
    candidates = [os.environ.get(name.upper()), shutil.which(name), HERE / "tools" / name,
                  HERE.parent / "PROJ3-TranslatedLyrics" / "tools" / name]
    for candidate in filter(None, candidates):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return str(candidate)
    raise ValueError(f"Install FFmpeg with libx264 or set {name.upper()} to the {name} executable.")


def ffmpeg(*args):
    return [binary("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
            "-filter_threads", "2", *map(str, args)]


def run(command):
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip() or "Media command failed.")
    return result.stdout


@contextmanager
def media_pipe(command, writing):
    # Capture diagnostics on disk so a full stderr pipe cannot stall a long render.
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stderr=errors,
                                   stdin=subprocess.PIPE if writing else subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL if writing else subprocess.PIPE)
        stream = process.stdin if writing else process.stdout
        try:
            try:
                yield stream
                stream.close()
            except BrokenPipeError:
                pass
            if process.wait():
                errors.seek(0)
                raise RuntimeError(errors.read().decode(errors="replace").strip() or "FFmpeg failed.")
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            try:
                stream.close()
            except BrokenPipeError:
                pass


def probe(path):
    data = json.loads(run([binary("ffprobe"), "-v", "error", "-show_streams", "-show_format",
                           "-of", "json", str(path)]))
    streams = data["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    return video, audio


def fraction(value, default=0):
    try:
        return Fraction(value)
    except (ValueError, TypeError, ZeroDivisionError):
        return Fraction(default)


def frame_rate(video):
    nominal = fraction(video.get("r_frame_rate"))
    average = fraction(video.get("avg_frame_rate"))
    if 1 <= nominal <= 240 and (not average or nominal <= max(average * 1.1, average + 1)):
        return nominal
    if 1 <= average <= 240:
        return average.limit_denominator(1001)
    raise ValueError("Cannot determine the frame rate. Supply --fps when encrypting.")


def display_size(video):
    sar = fraction(video.get("sample_aspect_ratio", "1:1").replace(":", "/")) or 1
    width, height = round(video["width"] * sar), video["height"]
    rotation = next((d["rotation"] for d in video.get("side_data_list", []) if "rotation" in d),
                    video.get("tags", {}).get("rotate", 0))
    angle = round(float(rotation)) % 360
    if angle not in (0, 90, 180, 270):
        raise ValueError("Export the arbitrary-angle rotation into the picture before processing.")
    return (height, width) if angle in (90, 270) else (width, height)


def frame_from(stream, size):
    data = stream.read(size)
    if data and len(data) != size:
        raise ValueError("The decoder returned an incomplete video frame.")
    return data


def fit_samples(samples, count):
    if len(samples) < count:
        return np.pad(samples, ((0, count - len(samples)), (0, 0)))
    return samples[:count]


def publish(staged, destination):
    """Publish a verified file without replacing an earlier run, including on removable volumes."""
    try:
        os.link(staged, destination)
        return
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.ENOSYS):
            raise
    # Filesystems such as exFAT lack hard links. Claim the name before the same-volume rename.
    with destination.open("xb"):
        pass
    try:
        os.replace(staged, destination)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


@contextmanager
def job_log(directory, operation):
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    path = directory / f"{stamp}-{operation}-{secrets.token_hex(3)}.log"
    with path.open("x", encoding="utf-8") as handle:
        def log(message):
            stamp = datetime.now().astimezone().isoformat(timespec="seconds")
            print(f"{stamp}  {message}", file=handle, flush=True)
            print(message, flush=True)

        start = time.monotonic()
        log(f"Run log {path}")
        try:
            yield log
        except (OSError, RuntimeError, ValueError) as exc:
            log(f"Failed: {exc}")
            raise
        else:
            log(f"Completed in {time.monotonic() - start:.1f}s")
