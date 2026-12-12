"""YouTube-link viewer for the standalone five-digit frame puzzle."""

import argparse
from contextlib import nullcontext
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit
import webbrowser

from frame_shuffle import render, validate_code
from media_io import binary, job_log


HERE = Path(__file__).resolve().parent
ASSETS = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"), "/hacker.png": ("hacker.png", "image/png")}
VIDEO_ID = re.compile(r"[0-9A-Za-z_-]{11}\Z")
STATUS = re.compile(r"/job/([0-9a-f]{24})\Z")
VIDEO = re.compile(r"/video/([0-9a-f]{24})\.mp4\Z")
BYTE_RANGE = re.compile(r"bytes=(\d*)-(\d*)\Z")
WRONG_CODE_PROMPT = "This code is wrong. Do you wish to waste time and still proceed?\n\n(Find the real code hint in the pinned comment.)"
HOSTED_CACHE_SIZE = 8


def configured_code():
    value = os.environ.get("VIEWER_REVEAL_CODE")
    local = HERE / ".viewer-code"
    if value is None and local.is_file():
        value = local.read_text(encoding="ascii").rstrip("\r\n")
    return validate_code(value) if value is not None else None


def youtube_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Enter a YouTube video link.")
    text = value.strip()
    parsed = urlsplit(text if "://" in text else "https://" + text)
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password or parsed.port:
        raise ValueError("Enter a YouTube video link.")
    host, parts = parsed.hostname, parsed.path.strip("/").split("/")
    video_id = ""
    if host in ("youtu.be", "www.youtu.be") and len(parts) == 1:
        video_id = parts[0]
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        if parts == ["watch"]:
            video_id = parse_qs(parsed.query).get("v", [""])[0]
        elif len(parts) == 2 and parts[0] in ("shorts", "embed", "live"):
            video_id = parts[1]
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError("Enter a single YouTube video link.")
    return f"https://www.youtube.com/watch?v={video_id}"


def fetch_youtube(url, work):
    env = os.environ.copy()
    dependencies = HERE / ".viewer-runtime"
    if dependencies.is_dir():
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(dependencies), env.get("PYTHONPATH"))))
    node = shutil.which("node")
    runtime = ["--js-runtimes", f"node:{node}"] if node else []
    command = [sys.executable, "-B", "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-cache-dir",
               "--quiet", "--no-progress", "--socket-timeout", "20", "--retries", "1",
               "--abort-on-unavailable-fragments", "--max-filesize", "512M", *runtime,
               "--ffmpeg-location", str(Path(binary("ffmpeg")).parent),
               "-f", "bv*[height<=720][fps>=59]+ba/b[height<=720][fps>=59]/bv*[height<=720]+ba/b[height<=720]",
               "--merge-output-format", "mkv", "--print", "after_move:filepath", "--no-simulate",
               "-o", str(work / "input.%(ext)s"), "--", url]
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True, errors="replace", timeout=480)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("The YouTube download timed out.") from exc
    if result.returncode:
        errors = result.stderr.splitlines()
        if any("No module named yt_dlp" in line for line in errors):
            raise RuntimeError("Install the viewer's yt-dlp dependency before loading a YouTube link.")
        message = next((line for line in reversed(errors) if line.startswith("ERROR:")), "YouTube download failed.")
        raise RuntimeError(message[:400])
    paths = result.stdout.splitlines()
    if not paths:
        raise RuntimeError("YouTube did not return a downloadable video rendition.")
    path = Path(paths[-1]).resolve()
    if path.parent != work.resolve() or not path.is_file():
        raise RuntimeError("The video download did not finish.")
    return path


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, port, output, fetch=fetch_youtube, *, expected_code=None, host="127.0.0.1",
                 pages_origin=None, challenge_url=None):
        self.output = output
        self.fetch = fetch
        self.processing = Lock()
        self.request_lock = Lock()
        self.request_salt = secrets.token_bytes(16)
        self.requests = {}
        self.jobs = {}
        self.expected_code = expected_code
        self.pages_origin = pages_origin
        self.challenge_url = challenge_url
        super().__init__((host, port), ViewerHandler)

    def start_job(self, url, code):
        fingerprint = hmac.digest(self.request_salt, f"{url}\0{code}".encode("ascii"), "sha256")
        with self.request_lock:
            token = self.requests.get(fingerprint)
            if token is not None:
                state = self.jobs[token]["state"]
                if state == "working" or (state == "ready" and (self.output / f"{token}.mp4").is_file()):
                    return token
            if not self.processing.acquire(blocking=False):
                return None
            if self.pages_origin:
                try:
                    if token is not None or len(self.requests) >= HOSTED_CACHE_SIZE:
                        old_request = fingerprint if token is not None else next(iter(self.requests))
                        old_token = self.requests[old_request]
                        (self.output / f"{old_token}.mp4").unlink(missing_ok=True)
                        del self.requests[old_request]
                        self.jobs.pop(old_token, None)
                except OSError:
                    self.processing.release()
                    raise
            token = secrets.token_hex(12)
            self.requests[fingerprint] = token
            self.jobs[token] = {"state": "working", "message": "Loading the YouTube video…", "progress": None}
            Thread(target=self.decode, args=(token, url, code), daemon=False).start()
            return token

    def decode(self, token, url, code):
        def status(message):
            self.jobs[token] = {**self.jobs[token], "message": message}

        def report(stage, done, total):
            if stage == "reading":
                progress = 2 + 48 * min(done / total, 1) if total else None
            elif stage == "rendering":
                progress = 50 + 45 * min(done / total, 1)
            else:
                progress = 96 if stage == "audio" else 98
            self.jobs[token] = {**self.jobs[token], "progress": round(progress) if progress is not None else None}

        try:
            logger = nullcontext(partial(print, flush=True)) if self.pages_origin else job_log(
                self.output / "logs", "viewer-link")
            with logger as log:
                def progress(message):
                    log(message)
                    status(message)

                with tempfile.TemporaryDirectory(prefix=".viewer-link-", dir=self.output) as directory:
                    work = Path(directory)
                    progress("Loading the YouTube video…")
                    source = self.fetch(url, work)
                    staged = work / "result.mp4"
                    tagged = render(source, staged, code, progress, report=report)
                    staged.rename(self.output / f"{token}.mp4")
            message = "Playback ready." if tagged else "Unmarked video processed as a puzzle."
            self.jobs[token] = {"state": "ready", "message": message, "progress": 100, "url": f"/video/{token}.mp4"}
        except (OSError, ValueError, RuntimeError) as exc:
            if self.pages_origin:
                print(f"Decoder job {token} failed: {exc}", flush=True)
            self.jobs[token] = {"state": "error", "message": str(exc)}
        finally:
            self.processing.release()


class ViewerHandler(BaseHTTPRequestHandler):
    def is_local_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def allows_requests(self):
        return self.server.pages_origin is not None or self.is_local_host()

    def end_headers(self):
        origin = self.server.pages_origin
        if origin:
            self.send_header("Vary", "Origin")
            if self.headers.get("Origin") == origin:
                self.send_header("Access-Control-Allow-Origin", origin)
        super().end_headers()

    def do_OPTIONS(self):
        origin = self.server.pages_origin
        if not origin or self.headers.get("Origin") != origin:
            self.send_error(403)
            return
        if self.path != "/decode" and not VIDEO.fullmatch(self.path) and not STATUS.fullmatch(self.path):
            self.send_error(404)
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Range")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def send_body(self, status, content_type, size):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'")
        self.end_headers()

    def json_response(self, status, **data):
        response = json.dumps(data).encode("utf-8")
        self.send_body(status, "application/json; charset=utf-8", len(response))
        self.wfile.write(response)

    def serve_video(self, handle, headers_only=False):
        size = os.fstat(handle.fileno()).st_size
        first, last = 0, size - 1
        requested = self.headers.get("Range")
        if requested:
            match = BYTE_RANGE.fullmatch(requested)
            if not match or not (match[1] or match[2]) or max(map(len, match.groups())) > 20:
                first = size
            elif match[1]:
                first = int(match[1])
                if match[2]:
                    last = min(last, int(match[2]))
            else:
                first = max(0, size - int(match[2]))
        if not 0 <= first <= last < size:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        length = last - first + 1
        self.send_response(206 if requested else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if requested:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        if headers_only:
            return
        handle.seek(first)
        while length:
            data = handle.read(min(length, 1 << 20))
            if not data:
                break
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                break
            length -= len(data)

    def do_GET(self):
        if not self.allows_requests():
            self.send_error(403)
            return
        if self.server.pages_origin and self.path in ("/", "/healthz"):
            self.json_response(200, state="ready")
            return
        if not self.server.pages_origin and (asset := ASSETS.get(self.path)):
            filename, content_type = asset
            data = (HERE / "viewer-ui" / filename).read_bytes()
            self.send_body(200, content_type + "; charset=utf-8" if content_type.startswith("text/") else content_type,
                           len(data))
            self.wfile.write(data)
            return
        if match := STATUS.fullmatch(self.path):
            if job := self.server.jobs.get(match[1]):
                self.json_response(200, **job)
            elif (self.server.output / f"{match[1]}.mp4").is_file():
                self.json_response(200, state="ready", message="Playback ready.", progress=100,
                                   url=f"/video/{match[1]}.mp4")
            else:
                self.json_response(404, message="This decoding run has ended.")
            return
        self.do_HEAD(headers_only=False)

    def do_HEAD(self, headers_only=True):
        if not self.allows_requests():
            self.send_error(403)
            return
        if match := VIDEO.fullmatch(self.path):
            path = self.server.output / f"{match[1]}.mp4"
            try:
                handle = path.open("rb")
            except FileNotFoundError:
                pass
            else:
                with handle:
                    self.serve_video(handle, headers_only=headers_only)
                return
        self.send_error(404)

    def do_POST(self):
        origin = self.server.pages_origin or f"http://{self.headers.get('Host')}"
        if not self.allows_requests() or self.headers.get("Origin") != origin:
            self.json_response(403, message="Open the decoder page to submit a video.")
            return
        if self.path != "/decode":
            self.json_response(404, message="Unknown operation.")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise ValueError("Enter a YouTube link and five-digit code.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Enter a YouTube link and five-digit code.")
            url = youtube_url(payload.get("url"))
            code = validate_code(payload.get("code"))
            if self.server.challenge_url and url != self.server.challenge_url:
                raise ValueError("Use the YouTube link for this puzzle.")
        except ValueError as exc:
            self.json_response(400, message=str(exc))
            return
        expected = self.server.expected_code
        if expected and not hmac.compare_digest(code, expected) and payload.get("confirm_wrong") is not True:
            self.json_response(422, confirm_wrong=True, message=WRONG_CODE_PROMPT)
            return
        try:
            token = self.server.start_job(url, code)
        except OSError:
            self.json_response(503, message="Decoder storage is unavailable. Try again in a bit.")
            return
        if token is None:
            self.json_response(409, message="A video is already being decoded.")
            return
        self.json_response(202, status_url=f"/job/{token}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", "8766"))
    parser.add_argument("--host", default=os.environ.get("VIEWER_HOST", "127.0.0.1"))
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    pages_origin = os.environ.get("VIEWER_PAGES_ORIGIN", "").rstrip("/") or None
    challenge_url = os.environ.get("VIEWER_CHALLENGE_URL")
    try:
        if pages_origin:
            origin = urlsplit(pages_origin)
            if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                    or origin.port is not None or origin.path or origin.query or origin.fragment):
                raise ValueError("Set VIEWER_PAGES_ORIGIN to your Pages origin, such as https://yourname.github.io.")
            pages_origin = f"https://{origin.hostname}"
        elif args.host != "127.0.0.1":
            raise ValueError("Set VIEWER_PAGES_ORIGIN before using a public listener.")
        if challenge_url:
            challenge_url = youtube_url(challenge_url)
    except ValueError as exc:
        parser.error(str(exc))
    output_root = os.environ.get("VIEWER_OUTPUT_DIR", str(HERE / "viewer-output"))
    output = Path(output_root)
    output.mkdir(exist_ok=True, parents=True)
    # Hosted playback is disposable. Keep a fresh cache for each server process.
    cache = tempfile.TemporaryDirectory(prefix="view-", dir=output) if pages_origin else nullcontext(output)
    with cache as directory, ViewerServer(args.port, Path(directory), expected_code=configured_code(),
                                         host=args.host, pages_origin=pages_origin, challenge_url=challenge_url) as server:
        url = f"http://{args.host}:{server.server_port}"
        print(f"Video decoder is running at {url}", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
