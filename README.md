# Decode Video

Paste the YouTube link and enter the five-digit puzzle code. The recovered video plays in the page.

## Run locally

Install Python, Node.js 22 or newer, and FFmpeg with FFprobe and libx264. Put `node`, `ffmpeg`, and `ffprobe` on your PATH. The setup was tested with Python 3.11.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -B viewer_web.py
```

Open [the local decoder](http://127.0.0.1:8766). On macOS, you can also run `./Decode\ Video.command` from the activated environment to open the page automatically. The server saves run logs and playback files under `viewer-output/`.

To enable the wrong-code confirmation, set `VIEWER_REVEAL_CODE` in the server environment or put the five digits in a private `.viewer-code` file. Keep that file out of the repository.

## GitHub

Upload this folder's contents to your repository. GitHub Pages serves static files. A public decoder needs a host that runs the Python backend, yt-dlp and FFmpeg. This package runs on localhost by default for local use. [GitHub Pages documentation](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages)
