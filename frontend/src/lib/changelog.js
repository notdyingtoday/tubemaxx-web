// TubeMaxx changelog — newest first. Only features added or removed go
// here, nothing else. Add a new entry at the TOP whenever a feature
// changes, and mirror it in CHANGELOG.md in the repo root.
//
// Each entry: date (YYYY-MM-DD), title, and a list of changes.
// Tag each change: "new" (feature added) or "removed" (feature removed).

export const CHANGELOG = [
  {
    date: "2026-12-16",
    title: "Changelog + open source",
    changes: [
      { kind: "new", text: "Changelog screen — see new features here." },
      { kind: "new", text: "TubeMaxx is open source on GitHub." },
      { kind: "removed", text: "Telegram and Reddit feedback buttons." },
    ],
  },
  {
    date: "2026-12-10",
    title: "Launch features",
    changes: [
      { kind: "new", text: "Video downloads up to 8K — MP4, MKV and WEBM." },
      { kind: "new", text: "Audio downloads up to 320 kbps — MP3, M4A and FLAC." },
      { kind: "new", text: "Playlist downloads with total size shown up front." },
      { kind: "new", text: "12 themes with light/dark mode." },
      { kind: "new", text: "Built-in FAQ with format guide, limits and privacy." },
    ],
  },
];
