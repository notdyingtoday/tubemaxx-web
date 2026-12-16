# syntax=docker/dockerfile:1

# yt-dlp enables Deno by default for YouTube's JavaScript player challenges.
# The "bin" image contains only the statically linked /deno binary.
ARG DENO_VERSION=2.9.8
FROM denoland/deno:bin-${DENO_VERSION} AS deno

FROM python:3.15-slim-trixie AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    DENO_DIR=/tmp/deno \
    TMPDIR=/tmp \
    TUBEMAX_HOST=0.0.0.0 \
    TUBEMAX_PORT=8000 \
    TUBEMAX_DATA_DIR=/var/lib/tubemax \
    TUBEMAX_YTDLP_PATH=yt-dlp \
    TUBEMAX_FFMPEG_PATH=ffmpeg \
    TUBEMAX_FFPROBE_PATH=ffprobe

# FFmpeg and FFprobe are installed from the distribution so they receive
# security updates with the base image. tini is PID 1 and forwards signals to
# Uvicorn. ca-certificates is required for HTTPS downloads. Package versions
# intentionally follow the base image rather than being pinned here.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        tini \
    && rm -rf /var/lib/apt/lists/*

# Run as an unprivileged user. /var/lib/tubemax is the only writable
# application path; compose mounts a named volume there.
RUN groupadd --gid 10001 tubemax \
    && useradd --uid 10001 --gid 10001 \
        --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin tubemax \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/tubemax

WORKDIR /app

# Install dependencies before copying the application so source-only changes
# do not invalidate the pip layer.
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY --from=deno /deno /usr/local/bin/deno

COPY --chown=tubemax:tubemax app ./app

# Fail the build if any media tool is missing or not executable.
RUN ffmpeg -version >/dev/null \
    && ffprobe -version >/dev/null \
    && yt-dlp --version \
    && deno --version \
    && python -c "import yt_dlp_ejs; print(yt_dlp_ejs.version)"

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import json, os, urllib.request; port = os.environ.get('TUBEMAX_PORT', '8000'); response = json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=4)); raise SystemExit(0 if response.get('status') == 'ok' else 1)"]

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "app.main"]
