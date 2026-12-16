# TubeMax Backend

FastAPI service for YouTube media analysis and downloads. Stage 5 provides
health reporting, external tool detection, real video/playlist analysis,
single-video video downloads, audio-only MP3/M4A/FLAC downloads, and bounded
playlist downloads with authoritative job snapshots, live WebSocket progress,
cancellation, per-item failure isolation, and safe file/ZIP delivery.

## Requirements

- Python 3.15 (tested locally on Windows 11)
- yt-dlp and FFmpeg on `PATH` (FFprobe is recommended)
- Deno on `PATH` for YouTube JavaScript challenges (recommended; yt-dlp
  enables Deno by default)

## Docker

The backend can run as a self-contained container with yt-dlp, FFmpeg,
FFprobe, and Deno installed inside the image. See [DOCKER.md](DOCKER.md) for
details. From the repository root:

```bash
docker compose up --build
```

The API is then available at <http://127.0.0.1:8000>.

## Windows setup

```powershell
cd C:\Users\User\Desktop\TubeMax\backend

# Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install dependencies
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt

# Optional: create a local environment file
Copy-Item .env.example .env
```

If PowerShell blocks activation, run:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

## Run the API

```powershell
cd C:\Users\User\Desktop\TubeMax\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --loop none --host 127.0.0.1 --port 8000 --no-proxy-headers
```

On Windows, `--loop none` is required when using `--reload`: Uvicorn 0.54
selects `SelectorEventLoop` for reload mode, and that loop cannot start
subprocesses (`NotImplementedError` from `asyncio.create_subprocess_exec`).
Without `--reload`, Uvicorn already uses `ProactorEventLoop` and the flag is
optional.

Alternatively:

```powershell
.\.venv\Scripts\python.exe -m app.main
```

Health check: <http://127.0.0.1:8000/api/health>

Always keep `--no-proxy-headers` when launching Uvicorn: the application
inspects forwarding headers itself and trusts them only from
`TUBEMAX_TRUSTED_PROXY_IPS`. `python -m app.main` already disables Uvicorn's
proxy-header processing.

```json
{
  "status": "ok",
  "service": "tubemax-api",
  "version": "0.1.0",
  "environment": "development",
  "tools": {
    "ytdlp": { "available": true, "version": "2026.08.19", "error": null },
    "ffmpeg": { "available": true, "version": "9.0.2-essentials_build-www.gyan.dev", "error": null },
    "ffprobe": { "available": true, "version": "9.0.2-essentials_build-www.gyan.dev", "error": null }
  }
}
```

`status` is `ok` when yt-dlp and FFmpeg are both available, otherwise `degraded`.
Executable paths and environment variables are never returned.

## Analyze a video or playlist

`POST /api/analyze` validates the URL server-side, runs yt-dlp without
downloading, and returns normalized metadata and the formats that actually
exist for the item.

```http
POST /api/analyze
Content-Type: application/json

{ "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "mode": "video" }
```

`mode` is `video` or `playlist`:

- `video` analyzes exactly one video. A `list=` parameter is ignored.
- `playlist` enumerates entries with `--flat-playlist` and does not download
  them. A watch URL with `list=` is treated as a playlist.

Only `youtube.com`, `m.youtube.com`, `music.youtube.com`, `youtu.be`, and
`youtube-nocookie.com` URLs with supported paths are accepted. Channel, feed,
search, and non-YouTube links are rejected before the media engine runs. The
engine always receives a canonical `https://www.youtube.com/...` URL.

Abbreviated video response:

```json
{
  "kind": "video",
  "id": "dQw4w9WgXcQ",
  "title": "Example video",
  "channel": "Example channel",
  "duration_seconds": 213,
  "view_count": 1500000,
  "thumbnail": "https://i.ytimg.com/...",
  "upload_date": "2009-10-25",
  "live_status": "not_live",
  "is_live": false,
  "formats": {
    "video": [
      {
        "format_id": "137",
        "ext": "mp4",
        "vcodec": "avc1.640028",
        "acodec": "none",
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "filesize": 80000000,
        "has_video": true,
        "has_audio": false
      }
    ],
    "audio": [],
    "capabilities": {
      "video": {
        "containers": ["mkv", "mp4", "webm"],
        "resolutions": [1080, 720],
        "frame_rates": [30],
        "max_height": 1080,
        "max_fps": 30,
        "has_hdr": false
      },
      "audio": {
        "containers": ["mp3", "m4a", "flac"],
        "bitrates": [128, 96, 64],
        "mp3_bitrates": [320, 256, 192, 128],
        "source_max_bitrate": 130,
        "channels": [2]
      },
      "ffmpeg_available": true
    }
  }
}
```

`formats.video` contains video-only and progressive streams; `formats.audio`
contains audio-only streams (or progressive streams when no audio-only stream
exists). File sizes are exact when yt-dlp reports `filesize` and estimates when
it reports `filesize_approx`.

`capabilities` is derived from the returned formats and is what the frontend
uses to populate its controls. `audio.bitrates` contains source-matched targets
for conversion containers such as M4A and is capped at the best source bitrate.
`audio.mp3_bitrates` contains the standard MP3 encoder targets (128, 192, 256,
and 320 kbps) independently of the source bitrate; a target above the source
changes the output bitrate but does not add source detail. `mkv` is only listed
when FFmpeg is available for muxing. No option is offered unless the backend can
actually produce it.

A playlist response has `kind: "playlist"`, `entry_count` (total reported by
YouTube), `returned_count`, `truncated`, `limit`, `skipped_entries`, and
`entries`. Enumeration is bounded by `TUBEMAX_PLAYLIST_ENTRY_LIMIT` (default
500). `skipped_entries` counts raw entries without a usable video id (for
example, deleted or malformed entries); they remain visible in the snapshot
counts but are not scheduled. Live, upcoming, and otherwise unavailable items
with a video id are retained as skipped job items so clients can see why. The
first entry is analyzed once to
provide representative format options; this is reported as
`formats_source: "first_entry"`. If that sample fails, the playlist still
succeeds with `formats: null` and a `formats_error` code.

## Download a single video, audio track, or playlist

A job downloads either one item (`mode: "video"`, the default) or every
eligible item in a playlist (`mode: "playlist"`). Playlist jobs never silently
download a prefix. If the source exceeds `TUBEMAX_PLAYLIST_ENTRY_LIMIT`, the job
starts with HTTP `202` and then terminates with `playlist_too_large` in its
snapshot.

### Create a job

Single video request:

```http
POST /api/downloads
Content-Type: application/json

{
  "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
  "mode": "video",
  "kind": "video",
  "container": "mp4",
  "max_height": 1080,
  "max_fps": 30
}
```

Playlist request (the same video or audio options apply to every item):

```http
POST /api/downloads
Content-Type: application/json

{
  "url": "https://www.youtube.com/playlist?list=PLexample1234567890",
  "mode": "playlist",
  "kind": "audio",
  "container": "mp3",
  "audio_bitrate": 128,
  "convert": true
}
```

Video mode ignores a `list=` parameter and downloads only the selected video.
Playlist mode requires a playlist URL or a watch URL with `list=`.

Audio-only request:

```http
POST /api/downloads
Content-Type: application/json

{
  "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
  "kind": "audio",
  "container": "mp3",
  "audio_bitrate": 128,
  "convert": true
}
```

| Field | Required | Rules |
| --- | --- | --- |
| `url` | yes | A supported YouTube URL, validated and canonicalized server-side |
| `mode` | no | `video` (default) downloads one video; `playlist` downloads every eligible entry |
| `kind` | no | `video` (default) or `audio` |
| `container` | no | Video: `mp4` (default), `webm`, `mkv`. Audio: `mp3` (default for audio), `m4a`, `flac` |
| `max_height` | no | Video only. Integer 144–4320; best stream at or below this height |
| `max_fps` | no | Video only. Integer 1–120; best stream at or below this frame rate |
| `audio_bitrate` | no | Audio only. MP3: one of 128, 192, 256, or 320 kbps. M4A: one of the source-matched `capabilities.audio.bitrates`; values above the source are rejected. FLAC: omit. |
| `convert` | no | Audio only. Default `true`; see conversion semantics below |

The endpoint returns `202 Accepted` with a `Location: /api/downloads/{job_id}`
header and the initial job snapshot. It also returns a one-time 256-bit
per-job capability in `X-TubeMax-Capability` and sets two path-scoped
`HttpOnly`/`SameSite=Strict` cookies for the browser: one for
`/api/downloads/{job_id}` and one for `/api/ws/downloads/{job_id}`. In
production the cookies are also `Secure`. The job id is not a credential.

The capability authorizes status, cancellation, file, archive, and WebSocket
access for that job only. Send it as `Authorization: Bearer <capability>` from
non-browser clients, or let the browser send its cookie. Missing, malformed,
expired, and cross-job capabilities all return the same
`404 job_not_found` response, so the API does not disclose whether a job
exists. The capability is not accepted in a URL/query string and is not logged.
It is stored in memory only as a SHA-256 digest, lives as long as the job, and
expires with the job retention window. Recreating or restarting the process
invalidates all capabilities.

The server re-analyzes the source and chooses concrete yt-dlp format ids;
clients cannot supply a format expression. A container or quality is rejected
when the fresh analysis cannot provide it. Separate video/audio streams are
merged, and codecs are converted only when the requested container requires it.
FFmpeg is required for merging and conversion.

### Playlist jobs

Playlist jobs enumerate the source once, build one item per eligible entry, then
run at most `TUBEMAX_PLAYLIST_DOWNLOAD_CONCURRENCY` item downloads at a time
(default 2). Each item uses the same requested video/audio options as a
single-video job. Item failures are isolated: the rest of the playlist continues.
A playlist is `completed` when at least one item succeeds, even if others fail;
it is `failed` when no item succeeds and `cancelled` when cancelled. Completed
files are retained on cancellation.

The snapshot adds a `playlist` object with `title`, `entry_count`,
`returned_count`, `limit`, `counts` (`total`, `eligible`, `completed`, `active`,
`pending`, `failed`, `skipped`, `cancelled`), `current_item_index`,
`current_item_id`, measured `eta_seconds`, `eta_is_estimate`, and
`archive_available`/`archive_partial`. The top-level `items` array records each
entry's index, video id, title, URL, status, per-item progress, effective media
metadata, files, and error. Aggregate `progress` is computed only from measured
item values. While an item is merging or converting, its percent is `null` and
its stage is `processing`.

### Audio conversion semantics

- `convert: true` produces the selected `mp3`, `m4a`, or `flac` output. MP3
  accepts the standard 128, 192, 256, and 320 kbps targets even when the source
  is lower; the selected value is an output bitrate and does not restore source
  detail. M4A accepts only the source-matched targets in
  `capabilities.audio.bitrates`; values above the source are rejected.
  `audio_bitrate` is rejected for FLAC because FLAC is lossless. When no
  bitrate is supplied, MP3 defaults to the highest standard target at or below
  the source (128 kbps for typical YouTube audio), and M4A defaults to the
  highest source-matched target. Conversion runs through yt-dlp's FFmpeg
  `ExtractAudio` post-processor with `--audio-quality` (`<bitrate>K`). When
  yt-dlp would skip re-encoding because the source codec already matches the
  target container (for example AAC to M4A), the executor encodes that audio
  with explicit FFmpeg `-b:a <bitrate>k` arguments so the requested bitrate is
  actually applied.
- `convert: false` copies a compatible source audio stream without re-encoding.
  A bitrate is rejected in this mode because no new bitrate is applied. The
  request fails with `conversion_required` when the selected container cannot
  hold the available source codec (for example Opus into MP3, or AAC into
  FLAC). When the source extension already matches the requested container, the
  audio-only stream is downloaded directly with no FFmpeg invocation.
- Only audio-only streams are selected for audio jobs. A progressive video
  stream is never downloaded merely to discard its picture. If no audio-only
  stream exists, the job fails with `audio_unavailable`.
- The completed `effective` metadata is measured with FFprobe. It reports the
  actual codec, bitrate, channel count, and sample rate rather than echoing the
  request.

### Endpoints

| Method and path | Purpose |
| --- | --- |
| `POST /api/downloads` | Validate the request, create a job, return `202` |
| `GET /api/downloads/{job_id}` | Return the authoritative snapshot |
| `DELETE /api/downloads/{job_id}` | Cancel the job and its subprocess |
| `GET /api/downloads/{job_id}/files/{file_id}` | Download one completed item file |
| `GET /api/downloads/{job_id}/archive` | Stream a ZIP of successful files from a completed playlist |
| `WS /api/ws/downloads/{job_id}` | Receive snapshot, progress, and terminal events |

Every route except creation requires the per-job capability described above.
`POST /api/downloads` is still anonymous and remains subject to client/window
and daily quotas.

`DELETE` returns the resulting snapshot. It is idempotent for an already
cancelled job and returns `409` for a completed or failed job. Cancellation
terminates the process tree and removes partial files. Running jobs are bounded
by `TUBEMAX_DOWNLOAD_CONCURRENCY`; queued plus running jobs are bounded globally
by `TUBEMAX_DOWNLOAD_MAX_ACTIVE_JOBS` and per client by
`TUBEMAX_DOWNLOAD_MAX_ACTIVE_JOBS_PER_CLIENT`. Excess requests return `429`
with `Retry-After`, using `too_many_jobs` for the global cap and
`client_job_limit` for the per-client cap. Download creation is also bounded by
the per-client request window (`rate_limited`) and
`TUBEMAX_DOWNLOAD_MAX_JOBS_PER_CLIENT_PER_DAY` (`client_daily_quota`).

### Job snapshot

Abbreviated while downloading:

```json
{
  "job_id": "dl_1f0c9a5b3d4e7a8c9b0d1e2f3a4b5c6d",
  "status": "downloading",
  "progress": {
    "stage": "downloading",
    "percent": 42.1,
    "downloaded_bytes": 33554432,
    "total_bytes": 79691776,
    "speed_bps": 5242880.0,
    "eta_seconds": 9
  },
  "options": {
    "mode": "video",
    "kind": "video",
    "container": "mp4",
    "max_height": 1080,
    "max_fps": 30,
    "audio_bitrate": null,
    "convert": true
  },
  "video": {
    "id": "dQw4w9WgXcQ",
    "title": "Example video",
    "channel": "Example channel",
    "duration_seconds": 213,
    "thumbnail": "https://i.ytimg.com/...",
    "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
  },
  "effective": null,
  "files": [],
  "error": null,
  "created_at": "2026-10-21T10:00:00Z",
  "updated_at": "2026-10-21T10:00:12Z",
  "started_at": "2026-10-21T10:00:03Z",
  "completed_at": null,
  "can_cancel": true
}
```

Abbreviated after completion:

```json
{
  "status": "completed",
  "progress": {
    "stage": "completed",
    "percent": 100.0,
    "downloaded_bytes": 79691776,
    "total_bytes": 79691776,
    "speed_bps": null,
    "eta_seconds": 0
  },
  "effective": {
    "container": "mp4",
    "width": 1920,
    "height": 1080,
    "fps": 25.0,
    "video_codec": "h264",
    "audio_codec": "aac",
    "audio_bitrate_kbps": 128,
    "channels": 2,
    "sample_rate_hz": 44100,
    "duration_seconds": 213,
    "transcoded": false
  },
  "files": [
    {
      "file_id": "f_9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d",
      "display_name": "Example video [dQw4w9WgXcQ].mp4",
      "size_bytes": 79691776,
      "content_type": "video/mp4",
      "created_at": "2026-10-21T10:00:21Z"
    }
  ],
  "error": null,
  "completed_at": "2026-10-21T10:00:21Z",
  "can_cancel": false
}
```

Audio snapshots use the same shape. A converted MP3, for example, reports:

```json
{
  "options": {
    "kind": "audio",
    "container": "mp3",
    "max_height": null,
    "max_fps": null,
    "audio_bitrate": 128,
    "convert": true
  },
  "effective": {
    "container": "mp3",
    "width": null,
    "height": null,
    "fps": null,
    "video_codec": null,
    "audio_codec": "mp3",
    "audio_bitrate_kbps": 128,
    "channels": 2,
    "sample_rate_hz": 44100,
    "duration_seconds": 213,
    "transcoded": true
  },
  "files": [
    {
      "file_id": "f_9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d",
      "display_name": "Example video [dQw4w9WgXcQ].mp3",
      "size_bytes": 3400000,
      "content_type": "audio/mpeg",
      "created_at": "2026-10-21T10:00:21Z"
    }
  ]
}
```

Statuses:

| Status | Meaning |
| --- | --- |
| `queued` | Waiting for a concurrency slot |
| `analyzing` | Re-reading metadata and choosing source formats |
| `downloading` | yt-dlp is transferring media |
| `processing` | FFmpeg is merging, remuxing, or converting; no percent is invented |
| `cancelling` | Cancellation requested |
| `completed` | The file is ready to download |
| `failed` | See `error` for the safe machine-readable reason |
| `cancelled` | The job was cancelled and partial files were removed |

`progress.percent` is `null` whenever yt-dlp has not reported a reliable total.
`effective` is measured with FFprobe when it is available and otherwise remains
`null` or contains only values that were actually observed. `files` is populated
only on completion.

### Progress WebSocket

Connect to `/api/ws/downloads/{job_id}` with a matching `Origin` header and the
job's capability. Browsers send the path-scoped cookie automatically; other
clients may send `Authorization: Bearer`. A missing, opaque, or non-allowlisted
`Origin` is rejected before acceptance, as is a missing or wrong capability.
The application rejects any application data from the client. The only accepted
control message is `{"type":"pong"}` in reply to a server heartbeat.

The first frame is always the current snapshot, so a reconnect cannot miss
state:

```json
{ "type": "snapshot", "job": { "...": "complete snapshot" } }
```

Intermediate frames use `type: "progress"`, the terminal frame uses
`type: "state"`, and every frame carries the full authoritative snapshot in
`job`. The server then closes the socket. While a job is still active, the
server sends `{"type":"heartbeat"}` at the configured interval; clients must
reply with `{"type":"pong"}` or the idle timeout closes the socket. If a socket
disconnects before the job is terminal, clients should reconnect or call the
`GET` endpoint to resync. Missing, unknown, or cross-job credentials are closed
with a policy code rather than a snapshot.

### Files and storage

Each job uses a workspace under `TUBEMAX_DATA_DIR/downloads/<job_id>`. Completed
files are stored under an opaque `f_...` name and recorded in `manifest.json`
along with the sanitized display name. File requests are resolved through the
manifest and validated against the workspace, so traversal attempts and unknown
ids return `404 file_not_found`. Downloads are served as attachments with
`Cache-Control: private, no-store`. Partial files are removed on cancellation,
failure, timeout, and application shutdown. Completed jobs and their files are
removed after `TUBEMAX_DOWNLOAD_RETENTION_SECONDS`. On startup, the manager
removes every workspace that is not owned by a live in-process job before it
seeds aggregate storage accounting, so a crash cannot leave recent orphan
directories outside the quota indefinitely.

A completed playlist job also exposes an on-demand ZIP archive. The archive is
written with stored (uncompressed) ZIP members and streamed from disk rather
than assembled in memory. It contains only files recorded as successful in the
manifest; partial files, arbitrary paths, and local storage paths are never
included. Member names are sanitized and made collision-free. The response sets
`X-TubeMax-Archive-Files`, `X-TubeMax-Archive-Skipped`, and
`X-TubeMax-Archive-Partial` so clients can report partial success. Archives are
available only for completed playlist jobs; a cancelled playlist keeps its
completed individual files but does not offer an archive. Archive creation is
bounded by `TUBEMAX_ARCHIVE_MAX_CONCURRENT` and waits at most
`TUBEMAX_ARCHIVE_WAIT_TIMEOUT_SECONDS`; a saturated gate returns `429`
`archive_busy` with `Retry-After`. Concurrent requests for the same playlist
share one generation task. If an HTTP client disconnects, the request lease is
released but the worker keeps the job's archive slot until its ZIP thread has
actually stopped; retention eviction waits for that worker to finish.

Playlist item finalization is transactional: a moved file, manifest entry, item
status, and storage accounting are rolled back together if manifest writing or
storage commit fails. The final playlist manifest is written before the job is
marked completed. If finalization cannot record a trustworthy manifest, all
unpublished files are removed and the job reaches a terminal failure state even
when the failure manifest itself cannot be written.

Known expected sizes are reserved against `TUBEMAX_DOWNLOAD_MAX_JOB_BYTES` and
`TUBEMAX_DOWNLOAD_MAX_TOTAL_BYTES` before a download starts, and actual sizes are
committed afterward. Because yt-dlp can report no usable size, active jobs are
also polled every `TUBEMAX_DOWNLOAD_STORAGE_WATCH_INTERVAL_SECONDS`. If payload
bytes in a job workspace exceed its job cap, or the sum of active workspaces and
committed storage exceeds the aggregate cap, the job is cancelled, its
subprocess tree is stopped, and partial files are removed. Creation checks count
active uncommitted workspace bytes as well as committed and reserved storage.
Repeated watchdog scan failures (for example, permission or I/O errors) are
treated as a controlled `storage_unavailable` failure instead of silently
disabling enforcement. This is a safe bounded cap, not an exact byte-level
filesystem quota: a short overshoot up to the write rate times the poll interval
is possible. Before creating an archive, the server checks the disk reserve
(`TUBEMAX_DOWNLOAD_MIN_FREE_BYTES`); insufficient space returns `507
storage_quota_exceeded`.

The job state is in memory. Run one Uvicorn worker. The application also takes
an OS-level lock in `TUBEMAX_DATA_DIR`, so a second process sharing that data
directory fails at startup instead of silently splitting job state.

## Errors

All errors use one stable shape:

```json
{
  "error": {
    "code": "video_unavailable",
    "message": "This video is unavailable."
  }
}
```

Analysis codes include `invalid_url`, `unsupported_url`, `invalid_video_id`,
`video_id_required`, `playlist_id_required`, `video_unavailable`,
`private_video`, `age_restricted`, `members_only`, `playlist_not_found`,
`playlist_empty`, `rate_limited`, `bot_check`, `analysis_timeout`,
`media_engine_unavailable`, `network_error`, and `analysis_failed`.

Download creation can additionally return `invalid_container`,
`invalid_request`, `too_many_jobs`, `client_job_limit`,
`client_daily_quota`, `rate_limited`, `request_too_large`, or
`storage_quota_exceeded`. A job that fails after creation reports
its error inside the snapshot with one of `no_video_format`,
`container_unavailable`, `resolution_unavailable`, `frame_rate_unavailable`,
`audio_unavailable`, `conversion_required`, `bitrate_not_applicable`,
`bitrate_unavailable`, `live_unsupported`, `ffmpeg_unavailable`,
`insufficient_disk_space`, `storage_quota_exceeded`, `storage_unavailable`,
`download_timeout`,
`download_failed`, `processing_failed`, `playlist_too_large`,
`playlist_no_eligible_items`, `playlist_download_failed`, or the shared YouTube
error codes above. File, archive, and job lookups use `job_not_found`,
`job_not_complete`, `job_not_cancellable`, `archive_unavailable`,
`archive_busy`, and `file_not_found`.

Raw stderr, executable paths, environment variables, and tracebacks are never
returned.

## Tests

```powershell
cd C:\Users\User\Desktop\TubeMax\backend
.\.venv\Scripts\python.exe -m pytest
```

Tests do not spawn media tools or access the network. URL validation, format
normalization, playlist bounds and skipped entries, error mapping, analysis
endpoints, download job state transitions, video and audio format selection,
copy-vs-convert semantics, bitrate validation, progress parsing, cancellation,
timeouts, file access, path traversal, playlist worker concurrency, duplicate
scheduling, per-item failure isolation, aggregate progress, ZIP safety and
partial success, and WebSocket/reconnect snapshots are covered with in-memory
fakes. P0 request windows, per-client active/daily download limits, archive
concurrency, the cross-process data-directory lock, the unknown-size storage
watchdog, request-body boundaries, and the deployment templates' trust/limit
settings are covered by deterministic local tests. Phase 3E adds regression
coverage for cancelled/concurrent archives, transactional playlist manifest and
storage failures, startup orphan reconciliation, watchdog scan failures, bounded
client-key maps, and delivery-lease cleanup when response construction fails.
Phase 3F adds capability issuance/verification, missing/malformed/expired and
cross-job substitution tests, capability non-disclosure, WebSocket exact-Origin
and capability rejection, global/client/job connection caps, heartbeat/idle and
cleanup behavior, control-message size rejection, and deployment-template
resource/header invariants.

Network checks against real YouTube content are opt-in:

```powershell
$env:TUBEMAX_RUN_INTEGRATION = "1"
.\.venv\Scripts\python.exe -m pytest tests/integration -v
```

The playlist check uses a public three-part series by default and downloads
audio only. Set `TUBEMAX_REAL_PLAYLIST_URL` to test another public playlist.

## Frontend integration

The Vite dev server proxies `/api` (including WebSockets) to
`http://127.0.0.1:8000`. Start the backend before the frontend, then:

```powershell
cd C:\Users\User\Desktop\TubeMax\frontend
npm run dev
```

## Configuration

All settings use the `TUBEMAX_` prefix and may be provided as environment
variables or in `backend/.env`. See `.env.example`. The defaults below are
enforced by `app.config.Settings`; invalid ranges fail startup.

### Client identity and request controls

| Variable | Default | Purpose |
| --- | --- | --- |
| `TUBEMAX_TRUSTED_PROXY_IPS` | `["127.0.0.1","::1"]` | Direct peers whose `X-Real-IP` is trusted. Uvicorn must run with `--no-proxy-headers`; the app checks the peer once. |
| `TUBEMAX_MAX_REQUEST_BODY_BYTES` | `65536` | Application request-body cap (64 KiB, 1024–16 MiB). Keep Nginx `client_max_body_size` equal. |
| `TUBEMAX_CLIENT_RATE_WINDOW_SECONDS` | `60` | Sliding window for per-client analysis/download creation requests. |
| `TUBEMAX_CLIENT_ANALYSIS_REQUESTS` | `30` | Analysis requests allowed per client per window. |
| `TUBEMAX_CLIENT_DOWNLOAD_REQUESTS` | `20` | Download-creation requests allowed per client per window. |
| `TUBEMAX_CLIENT_MAX_TRACKED_KEYS` | `10000` | Hard cap on per-client limiter and daily-quota keys. Unique keys beyond the cap evict the oldest state. |
| `TUBEMAX_RETRY_AFTER_SECONDS` | `5` | `Retry-After` value on `429` responses. |

### WebSocket controls

| Variable | Default | Purpose |
| --- | --- | --- |
| `TUBEMAX_WEBSOCKET_ALLOWED_ORIGINS` | Vite dev origins | Exact `scheme://host[:port]` allowlist. Wildcards, paths, opaque/missing origins are rejected. Production requires explicit HTTPS origins. |
| `TUBEMAX_WEBSOCKET_MAX_CONNECTIONS` | `100` | Global accepted WebSocket cap. |
| `TUBEMAX_WEBSOCKET_MAX_CONNECTIONS_PER_CLIENT` | `5` | Per resolved client-IP cap; must not exceed the global cap. |
| `TUBEMAX_WEBSOCKET_MAX_CONNECTIONS_PER_JOB` | `3` | Per-job subscriber cap; must not exceed the global cap. |
| `TUBEMAX_WEBSOCKET_HEARTBEAT_SECONDS` | `30` | Server heartbeat interval. The browser test client must answer with `pong`. |
| `TUBEMAX_WEBSOCKET_IDLE_TIMEOUT_SECONDS` | `90` | Close a peer with no pong for this long; must exceed the heartbeat interval. |
| `TUBEMAX_WEBSOCKET_MAX_MESSAGE_BYTES` | `4096` | Maximum incoming text/binary control frame; larger frames close with `1009`. |
| `TUBEMAX_WEBSOCKET_SEND_TIMEOUT_SECONDS` | `10` | Slow-consumer send bound; a timed-out send closes the socket. |

The Nginx template forwards the browser `Origin` unchanged and runs Uvicorn
with a matching `--ws-max-size`, protocol ping interval, and single-worker
constraint.

### Analysis controls

| Variable | Default | Purpose |
| --- | --- | --- |
| `TUBEMAX_ANALYSIS_TIMEOUT_SECONDS` | `60` | Single-video analysis timeout. |
| `TUBEMAX_PLAYLIST_TIMEOUT_SECONDS` | `120` | Playlist enumeration timeout. |
| `TUBEMAX_ANALYSIS_MAX_CONCURRENCY` | `4` | Simultaneous analyses; excess requests wait briefly or return `429`. |
| `TUBEMAX_ANALYSIS_QUEUE_TIMEOUT_SECONDS` | `2` | Maximum wait for an analysis concurrency slot. |
| `TUBEMAX_PLAYLIST_ENTRY_LIMIT` | `500` | Maximum playlist entries analyzed or downloaded (1–1000). |

### Download job controls

| Variable | Default | Purpose |
| --- | --- | --- |
| `TUBEMAX_DOWNLOAD_CONCURRENCY` | `2` | Simultaneous running single jobs (1–8). |
| `TUBEMAX_DOWNLOAD_MAX_ACTIVE_JOBS` | `20` | Queued plus running jobs before `429 too_many_jobs` (1–100). |
| `TUBEMAX_DOWNLOAD_MAX_ACTIVE_JOBS_PER_CLIENT` | `5` | Queued plus running jobs per client before `429 client_job_limit` (1–100). |
| `TUBEMAX_DOWNLOAD_MAX_JOBS_PER_CLIENT_PER_DAY` | `100` | Jobs created per client in a rolling day before `429 client_daily_quota`. |
| `TUBEMAX_DOWNLOAD_MAX_RETAINED_JOBS` | `200` | Retained terminal jobs; excess terminal jobs are evicted safely (1–5000). |
| `TUBEMAX_DOWNLOAD_QUEUE_TIMEOUT_SECONDS` | `120` | Maximum wait for a running slot before `queue_timeout` (1–3600). |
| `TUBEMAX_DOWNLOAD_TIMEOUT_SECONDS` | `1800` | Per single-video/audio job timeout. |
| `TUBEMAX_PLAYLIST_DOWNLOAD_CONCURRENCY` | `2` | Simultaneous item downloads per playlist job (1–8). |
| `TUBEMAX_PLAYLIST_DOWNLOAD_TIMEOUT_SECONDS` | `21600` | Per-playlist-job timeout (6 hours). |
| `TUBEMAX_DOWNLOAD_MAX_PLAYLIST_ITEMS` | `500` | Maximum scheduled playlist items (1–1000). |

### Storage and archive controls

| Variable | Default | Purpose |
| --- | --- | --- |
| `TUBEMAX_DOWNLOAD_MAX_JOB_BYTES` | `8589934592` | Per-job storage budget (8 GiB); `0` disables the job byte budget. |
| `TUBEMAX_DOWNLOAD_MAX_TOTAL_BYTES` | `34359738368` | Aggregate storage budget (32 GiB); `0` disables the aggregate byte budget. |
| `TUBEMAX_DOWNLOAD_STORAGE_WATCH_INTERVAL_SECONDS` | `0.25` | Active-workspace poll interval for unknown/oversized downloads (0.05–10). A short overshoot is possible. |
| `TUBEMAX_DOWNLOAD_STORAGE_WATCH_MAX_FAILURES` | `3` | Consecutive watchdog scan failures before the job is failed safely with `storage_unavailable` (1–10). |
| `TUBEMAX_DOWNLOAD_MIN_FREE_BYTES` | `536870912` | Disk reserve kept free (512 MiB); archive creation returns `507` if it would break the reserve. |
| `TUBEMAX_DOWNLOAD_RETENTION_SECONDS` | `86400` | Retention for completed files (60–604800). |
| `TUBEMAX_ARCHIVE_MAX_CONCURRENT` | `2` | Simultaneous ZIP generations (1–8). |
| `TUBEMAX_ARCHIVE_WAIT_TIMEOUT_SECONDS` | `5` | Maximum wait for the archive gate before `429 archive_busy`. |
| `TUBEMAX_ENFORCE_SINGLE_WORKER` | `true` | Refuse a second process sharing `TUBEMAX_DATA_DIR`; keep one Uvicorn worker. |

### Server and tools

| Variable | Default | Purpose |
| --- | --- | --- |
| `TUBEMAX_HOST` | `127.0.0.1` | Bind address. Keep loopback behind Nginx. |
| `TUBEMAX_PORT` | `8000` | Bind port. |
| `TUBEMAX_LOG_LEVEL` | `info` | Uvicorn log level. |
| `TUBEMAX_ENVIRONMENT` | `development` | `development`, `test`, or `production`. |
| `TUBEMAX_YTDLP_PATH` | `yt-dlp` | Executable name or absolute path. |
| `TUBEMAX_FFMPEG_PATH` | `ffmpeg` | Executable name or absolute path. |
| `TUBEMAX_FFPROBE_PATH` | `ffprobe` | Executable name or absolute path. |
| `TUBEMAX_TOOL_TIMEOUT_SECONDS` | `5` | Version probe timeout. |
| `TUBEMAX_DATA_DIR` | `backend/data` | Generated download data; must be private and writable only by the service account. |

## Production deployment

The repository includes reviewed templates under `deploy/`:

- Nginx with host/default-vhost rejection, HTTPS redirect, HSTS/security
  headers, API and WebSocket proxying, body/rate/connection/bandwidth limits,
  and overwritten client-IP headers.
- A systemd unit with `--workers 1`, `--no-proxy-headers`, loopback binding, a
  dedicated non-root account, private `StateDirectory`, read-only system paths,
  and cgroup CPU/memory/task/file-descriptor limits. The defaults assume at
  least 2 vCPU and 4 GiB RAM and must be tuned on the target VPS.
- A production environment template with no secrets, including the exact HTTPS
  WebSocket Origin allowlist.

See `deploy/README.md` for placeholders, install steps, the exact proxy-trust
boundary, and checks that require a real Linux VPS. Do not expose Uvicorn
directly; public deployment requires the Nginx and systemd configuration to be
installed and validated on the host. `deploy/PUBLIC_PRODUCTION.md` records the
implemented controls, compatibility changes, remaining secret-lifecycle and
native-validation limitations, and the go/no-go decision.

## Notes

- Run a single Uvicorn worker; job state is in-memory.
- Tool versions are detected once at startup. Restart after installing or
  upgrading yt-dlp or FFmpeg.
- Playlist downloads enumerate first, then run a bounded item worker pool. A
  playlist above `TUBEMAX_PLAYLIST_ENTRY_LIMIT` fails with `playlist_too_large`
  instead of downloading a prefix. Skipped, failed, and cancelled items are
  reported separately from successful items.
- Playlist archives are generated on demand from the job manifest and contain
  only successful files. Cancelled playlists retain completed individual files
  but do not offer a ZIP archive.
- MP4 output favors broadly compatible H.264/AAC. When the chosen stream uses
  another codec, FFmpeg encodes it at a fixed quality rather than claiming a
  byte-identical remux.
- Audio conversion uses yt-dlp's `ExtractAudio` post-processor and a concrete
  audio-only source format id. Source-copy mode never silently falls back to a
  different container or bitrate.
- Files are retained per `TUBEMAX_DOWNLOAD_RETENTION_SECONDS`; clients must
  save them before the server removes them.
- The process launcher is shell-free and supports Windows process-tree
  termination; Linux deployment uses the same code path with POSIX signals.
