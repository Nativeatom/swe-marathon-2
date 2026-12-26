FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PEERTUBE_RESOURCES=/opt/peertube/resources \
    PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    NODE_PATH=/opt/browser/node_modules

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates python3 ffmpeg nginx libnginx-mod-rtmp nodejs npm \
    && npm install --prefix /opt/browser --no-audit --no-fund playwright@1.56.1 \
    && /opt/browser/node_modules/.bin/playwright install --with-deps --no-shell chromium \
    && test -f /usr/lib/nginx/modules/ngx_rtmp_module.so \
    && npm cache clean --force && rm -rf /var/lib/apt/lists/*

# Linux Chromium builds may lack the H.264 and AAC codecs used by the platform.
RUN if [ "$(dpkg --print-architecture)" = "amd64" ]; then \
        /opt/browser/node_modules/.bin/playwright install chrome \
        && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app
COPY init_accounts.py /opt/peertube/init_accounts.py
COPY resources/test_accounts.json /opt/peertube/resources/test_accounts.json
COPY resources/videos/ /opt/peertube/resources/videos/
RUN python3 - <<'PY'
import hashlib
import json
from pathlib import Path

root = Path("/opt/peertube/resources/videos")
clips = json.loads((root / "manifest.json").read_text())
assert len(clips) == 2
for clip in clips:
    file = root / clip["file"]
    assert file.stat().st_size == clip["bytes"] <= 100_000_000, file
    assert hashlib.sha256(file.read_bytes()).hexdigest() == clip["sha256"], file
PY

USER ubuntu
CMD ["bash"]
