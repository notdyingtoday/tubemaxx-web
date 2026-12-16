# Docker

The backend image is self-contained. It includes Python 3.15 (the version the
backend is developed and tested against), the pinned Python dependencies,
yt-dlp, yt-dlp-ejs, FFmpeg, FFprobe, and Deno (the JavaScript runtime yt-dlp
uses for YouTube player challenges). It does not read `backend/.env`; configure
it with environment variables instead.

## Build

From the repository root:

```bash
docker build -t tubemax-backend:local ./backend
```

## Run

```bash
docker run --rm \
  --name tubemax-backend \
  -p 127.0.0.1:8000:8000 \
  -v tubemax-data:/var/lib/tubemax \
  tubemax-backend:local
```

Health check: <http://127.0.0.1:8000/api/health>

The image sets these container defaults:

| Variable | Value |
| --- | --- |
| `TUBEMAX_HOST` | `0.0.0.0` |
| `TUBEMAX_PORT` | `8000` |
| `TUBEMAX_DATA_DIR` | `/var/lib/tubemax` |
| `TUBEMAX_YTDLP_PATH` | `yt-dlp` |
| `TUBEMAX_FFMPEG_PATH` | `ffmpeg` |
| `TUBEMAX_FFPROBE_PATH` | `ffprobe` |

`TUBEMAX_ENVIRONMENT` is left at the application default (`development`).
Set it explicitly for any non-local deployment.

## Compose

From the repository root:

```bash
docker compose up --build -d
docker compose ps
docker compose logs -f backend
```

Stop without deleting downloads:

```bash
docker compose down
```

Stop and delete the data volume:

```bash
docker compose down -v
```

The compose file publishes the API on `127.0.0.1:8000` by default. To expose it
on a VPS, set `TUBEMAX_BIND_ADDRESS=0.0.0.0` and put a TLS reverse proxy in
front of it.

These compose values can be overridden from the shell or a project `.env` file:

| Variable | Default |
| --- | --- |
| `TUBEMAX_ENVIRONMENT` | `development` |
| `TUBEMAX_HOST` | `0.0.0.0` (inside the container) |
| `TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS` | `["http://localhost:5173","http://127.0.0.1:5173"]` |
| `TUBEMAX_BIND_ADDRESS` | `127.0.0.1` (host side) |
| `TUBEMAX_PUBLISHED_PORT` | `8000` (host side) |
| `TUBEMAX_LOG_LEVEL` | `info` |

## Verify the tools

```bash
docker run --rm --entrypoint ffmpeg tubemax-backend:local -version
docker run --rm --entrypoint ffprobe tubemax-backend:local -version
docker run --rm --entrypoint yt-dlp tubemax-backend:local --version
docker run --rm --entrypoint deno tubemax-backend:local --version
docker run --rm --entrypoint python tubemax-backend:local -c "import yt_dlp_ejs; print(yt_dlp_ejs.version)"
```

Inside a running container:

```bash
docker compose exec backend ffmpeg -version
docker compose exec backend ffprobe -version
docker compose exec backend yt-dlp --version
docker compose exec backend deno --version
docker compose exec backend python -c "import yt_dlp_ejs; print(yt_dlp_ejs.version)"
```

`/api/health` must report `"status": "ok"` and all three media tools as
available. If it reports `degraded`, check the container logs and the tool
commands above.

## Verified image

The current pins were built and exercised on 2026-10-28:

| Component | Version |
| --- | --- |
| Python | 3.15.2 |
| FFmpeg / FFprobe | 7.1.5-0+deb13u1 |
| yt-dlp | 2026.08.19 |
| yt-dlp-ejs | 0.8.0 |
| Deno | 2.9.8 |

Checks performed: container health, real YouTube analysis, a real MP3 download
through the API, MP3/M4A/FLAC encoding with the bundled FFmpeg, a writable data
volume, a read-only root filesystem, and graceful shutdown through `tini`.
Repeat these checks after changing the base image or any pinned version.

## Data and persistence

`/var/lib/tubemax` contains the job lock, the downloads root marker, and
completed downloads. Compose uses the named volume `tubemax-data`. Keep it
mounted; without it, downloads disappear when the container is recreated.

To use a host directory instead of a named volume, create it with the same UID
and GID as the container user (default `10001:10001`):

```bash
sudo install -d -o 10001 -g 10001 -m 0700 /srv/tubemax
```

Then use a compose override:

```yaml
services:
  backend:
    volumes:
      - /srv/tubemax:/var/lib/tubemax
```

Back up the data while the container is stopped. Do not point two containers at
the same data directory.

## Single instance only

Job state and capabilities are process-local. The application takes an OS-level
lock on the data directory, and the image runs one Uvicorn process. Do not:

- run `docker compose up --scale backend=2`;
- run two containers against the same volume;
- put a load balancer in front of multiple replicas.

The second process fails at startup by design.

## Hosting notes

- The hosting platform must run OCI/Docker images and allow long-lived
  WebSocket connections (the frontend uses WebSockets for progress).
- The image listens on port `8000`. Configure the platform's internal container
  port to `8000`, or set `TUBEMAX_PORT` to the port the platform expects when
  running the image directly.
- Set `TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS` to the exact public HTTPS origin,
  for example `'["https://tubemax.example.com"]'`. Wildcards and missing
  origins are rejected.
- Give the container a persistent volume or disk mounted at
  `/var/lib/tubemax`. Ephemeral filesystems lose completed downloads and the
  single-instance lock.
- The application expects a reverse proxy to overwrite `X-Real-IP` and
  `X-Forwarded-For`. `python -m app.main` disables Uvicorn proxy-header
  processing; the app trusts those headers only from
  `TUBEMAX_TRUSTED_PROXY_IPS`.
- Set `TUBEMAX_ENVIRONMENT=production` only after reading the next section.

### Production-mode caveat

The application's production mode is written for the systemd + same-host Nginx
layout in `deploy/`:

- `TUBEMAX_HOST` must be a loopback IP, not `0.0.0.0`.
- `TUBEMAX_TRUSTED_PROXY_IPS` must contain only loopback addresses.
- `TUBEMAX_ENFORCE_SINGLE_WORKER` must remain `true`.
- `TUBEMAX_COOKIE_SECURE` must be `true` (the production default).
- `TUBEMAX_DOWNLOAD_RATE_LIMIT` must be a positive value.
- `TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS` must contain only `https://` origins.
- `TUBEMAX_FFMPEG_APPROVED_VERSIONS` and
  `TUBEMAX_FFPROBE_APPROVED_VERSIONS` must match the exact installed versions.

A single container behind a platform router normally has to bind `0.0.0.0` and
sees the router's address instead of loopback, so production startup rejects
that layout. The supported options are:

1. Run Nginx in the same network namespace as the backend (for example a
   sidecar using `network_mode: "service:..."`) and bind the backend to
   `127.0.0.1`; or
2. change the production bind/trust policy only after a security review.

The compose file therefore runs in `development` mode for local use. Do not
expose development mode directly to the public internet: it disables Secure
capability cookies and the production validation checks.

For production, populate the approved FFmpeg/FFprobe version lists from the
actual image:

```bash
docker compose exec backend ffmpeg -version | head -n 1
docker compose exec backend ffprobe -version | head -n 1
```

Use the exact version strings reported by `/api/health`, not the package name.
For the verified image above, both values are `7.1.5-0+deb13u1`:

```bash
TUBEMAX_FFMPEG_APPROVED_VERSIONS='["7.1.5-0+deb13u1"]'
TUBEMAX_FFPROBE_APPROVED_VERSIONS='["7.1.5-0+deb13u1"]'
```

Re-check these values after every rebuild; the Debian package version changes
with security updates.

## Updating

- Python dependencies and yt-dlp are pinned in `backend/requirements.txt`.
- FFmpeg/FFprobe come from the Debian base image; rebuild regularly to pick up
  security updates.
- Deno is pinned with the `DENO_VERSION` build argument in
  `backend/Dockerfile`.
- YouTube changes frequently. Rebuild after updating yt-dlp and run a real
  analysis plus a download before deploying.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `status: degraded` | `docker compose exec backend ffmpeg -version`, `ffprobe -version`, `yt-dlp --version`, `deno --version` |
| `permission denied` on the data volume | ownership must be `10001:10001` for bind mounts; named volumes inherit it |
| WebSocket closes with 403 | exact `TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS` match |
| YouTube asks for verification / formats missing | confirm Deno is present and yt-dlp is current |
| Container restarts immediately in production | expected if `TUBEMAX_HOST` is not loopback or approved versions are missing |
