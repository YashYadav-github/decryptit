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

## Publish the page on GitHub Pages

1. Put this folder's contents in the root of your repository on `main`, including `.github/workflows/pages.yml`.
2. In **Settings → Pages → Build and deployment**, choose **GitHub Actions**. The **Publish decoder page** workflow publishes `viewer-ui/` as the site. Run it from the Actions tab if it has already run before Pages was enabled.
3. Deploy the Dockerfile on a host with an HTTPS public URL. Set `VIEWER_PAGES_ORIGIN` to your site's origin, such as `https://yourname.github.io`. Leave off the repository path. Set `VIEWER_REVEAL_CODE` as a private environment variable on the decoder host to enable the wrong-code prompt.
4. In the GitHub repository, open **Settings → Secrets and variables → Actions → Variables** and add `DECODER_API_URL` with the decoder host's HTTPS URL. Run **Publish decoder page** again to connect the page.

The decoder listens on `PORT` (8766 by default) and exposes `/healthz`. The host needs enough disk for temporary frames and must be able to fetch video from YouTube. Decodes currently run one at a time. The hosted decoder keeps up to eight recent jobs in a temporary playback cache and writes logs to standard output. Viewers play the result in the page.

You can set `VIEWER_CHALLENGE_URL` on the decoder if you want the site to accept just your puzzle's YouTube video.

[GitHub Pages publishing settings](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)
