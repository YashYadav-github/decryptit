FROM node:22-bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg python3-venv \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN python3 -m venv /opt/decoder \
    && /opt/decoder/bin/pip install --no-cache-dir -r requirements.txt
COPY viewer_web.py frame_shuffle.py media_io.py scramble_core.py ./

ENV PORT=8766 VIEWER_HOST=0.0.0.0 VIEWER_OUTPUT_DIR=/tmp/decoder-output
EXPOSE 8766
USER node
CMD ["/opt/decoder/bin/python", "-B", "viewer_web.py"]
