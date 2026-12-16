# TubeMaxx

**Download YouTube videos — up to 8K video, up to 120 fps, 320 kbps audio. No sign-up, no tracking, free.**

TubeMaxx is a YouTube downloader with a clean, modern UI. Paste a link, pick a
format and quality, download. No account, no login, no ads.

**Open source** under the [AGPL-3.0](LICENSE) license — read the code, run
it yourself, or help improve it. See the [changelog](CHANGELOG.md) for
what changed and when.

---

## Features

- 🎬 **Video up to 8K (4320p)** — MP4, MKV and WEBM, up to 120 fps
- 🎵 **Audio up to 320 kbps** — MP3, M4A and FLAC (lossless)
- 📃 **Playlists** — download a single video or the whole playlist, with the
  approximate total size shown up front
- 📏 **Real sizes** — an approximate size on every format, quality and
  frame-rate option, so you know what you're getting before you download
- 🎨 **12 themes** — Violet, Midnight Violet, Ocean, Deep Ocean, Forest,
  Emerald Night, Sunset, Ember, Rose, Plum Noir, Paper Mono, AMOLED (saved on
  your device, with a light/dark toggle)
- 📱 **Responsive** — the same UI on phone and desktop, full-width on large
  screens
- ❓ **Built-in FAQ** — format guide, limits, and privacy
- ♿ **Accessible** — keyboard-operable controls, visible focus styles, screen
  reader labels and live download-status announcements, reduced-motion support
- 🔒 **Private by design** — no sign-up, no tracking, no data sold or shared

## Which format should I download?

### Video

| Format | Best for |
| ------ | -------- |
| **MP4** | Almost everything — phones, TVs, WhatsApp, editing apps. The safest choice if you are unsure. |
| **MKV** | Highest quality archiving on PC, multiple audio tracks and subtitles. Bigger files, not every phone plays it. |
| **WEBM** | Small files for the web and browsers. Good quality for its size, but less compatible with TVs and old devices. |

**Quality tip:** 1080p is the sweet spot for phones and laptops. 4K / 8K looks
best on big screens but the files are much larger.

### Audio

| Format | Best for |
| ------ | -------- |
| **MP3** | Music on any device — phones, cars, speakers. Small files, works everywhere. |
| **M4A** | Best quality for Apple devices (iPhone, Mac) at a small size. |
| **FLAC** | Lossless, studio-quality sound for music lovers. Largest files — only pick it if you can hear the difference and have the storage. |

## Limits

- **How many videos?** Up to 100 downloads per day per user.
- **How many at once?** Up to 5 downloads running at the same time.
- **Playlists:** up to 500 videos in one playlist download.
- **Platforms:** YouTube only. Instagram, Reddit and Facebook links are not
  supported.

## Privacy

- No sign-up and no login — ever.
- No ads and no analytics trackers. We do not store your watch history or
  sell/share your data.
- The link you paste is used only to fetch the file you asked for.
- Your theme choice stays on your own device (localStorage).

## Run it yourself (locally, from the terminal)

This repo is the **web/server version** — no desktop software needed.
You run two things on your own machine: the backend and the frontend,
each in its own terminal window.

**You need first:** Python 3.11+, Node.js 18+, FFmpeg, and git.

### Install the tools

**Linux** (Debian/Ubuntu):

```bash
sudo apt update
sudo apt install python3 python3-venv nodejs npm ffmpeg git
```

Fedora: `sudo dnf install python3 nodejs npm ffmpeg git` ·
Arch: `sudo pacman -S python nodejs npm ffmpeg git`

**macOS** (with [Homebrew](https://brew.sh)):

```bash
brew install python node ffmpeg git
```

**Windows** (PowerShell, with winget):

```powershell
winget install Python.Python.3.12 OpenJS.NodeJS.LTS Gyan.FFmpeg Git.Git
```

Close and reopen the terminal after installing on Windows, so the new
commands are found.

### Get the code

```bash
git clone https://github.com/notdyingtoday/tubemaxx-web.git
cd tubemaxx-web
```

### 1. Backend — FastAPI + yt-dlp + FFmpeg (port 8000)

In the first terminal:

**Linux / macOS:**

```bash
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**Windows (PowerShell):**

```powershell
cd backend
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Health check: <http://127.0.0.1:8000/api/health> — `status` is `ok` when yt-dlp
and FFmpeg are available, otherwise `degraded`.

### 2. Frontend — React + Vite (port 5173)

In a second terminal (leave the backend running in the first one).
Same commands on Linux, macOS and Windows:

```bash
cd frontend
npm install
npm run dev
```

Open <http://localhost:5173>. In dev mode `/api` is proxied to the backend on
port 8000 (see `frontend/vite.config.js`).

### 3. Tests

```bash
cd frontend && npm test        # Vitest + Testing Library
cd frontend && npm run lint    # ESLint
cd backend && python -m pytest tests -m "not integration"   # fast unit tests
```

Integration tests in `backend/tests/integration/` hit the real YouTube
network and are skipped by default in the command above.

## Project structure

```
tubemaxx-web/
├── frontend/                 # React 19 + Vite + Tailwind CSS 4 UI
│   └── src/
│       ├── App.jsx           # App state + handlers; composes the screens
│       ├── screens/          # HomeScreen, OptionsScreen, SettingsScreen
│       ├── components/       # Header, Footer, Chip, download cards, FAQ
│       ├── themes.css        # 12 themes (fonts via Fontshare CDN)
│       ├── api/client.js     # Backend API client
│       └── lib/              # mediaApi adapter, themes, download options,
│                             # display formatting, job status merging
├── backend/                  # Python FastAPI backend
│   ├── app/
│   │   ├── api/              # analyze / downloads / health endpoints
│   │   ├── core/             # config, client limits, observability
│   │   ├── models/           # request/response models
│   │   └── services/         # yt-dlp, download selection, progress, storage
│   ├── tests/                # unit + integration tests (pytest)
│   ├── Dockerfile
│   ├── DOCKER.md
│   └── .env.example
└── README.md
```

## Tech stack

- **Frontend:** React 19, Vite, Tailwind CSS 4, lucide-react
- **Backend:** Python, FastAPI, yt-dlp, FFmpeg
- **Fonts:** Satoshi + Chillax (Fontshare CDN)
- **Tests:** Vitest + Testing Library (frontend), pytest (backend)

## Feedback & bug reports

Found a bug or want a feature? Open an issue on
[GitHub](https://github.com/notdyingtoday/tubemaxx-web/issues).

## Disclaimer

TubeMaxx is a personal project for downloading content you have the right to
download — your own uploads, Creative Commons material, or anything you have
permission for. Please respect copyright law and the terms of the source
platform. The author is not responsible for misuse of this tool.

## License

AGPL-3.0 — see the [LICENSE](LICENSE) file for the full text. The original
TubeMaxx project this builds on was MIT-licensed.
