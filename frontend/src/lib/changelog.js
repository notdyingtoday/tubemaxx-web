// TubeMaxx changelog — newest first. Add a new entry at the TOP of this
// list whenever something changes, and mirror it in CHANGELOG.md in the
// repo root so GitHub visitors see the same history.
//
// Each entry: date (YYYY-MM-DD), title, and a list of changes.
// Tag each change with its kind so the screen can label it:
//   "new"   — a feature that was added
//   "fixed" — a bug that was fixed
//   "changed" — something that works differently now

export const CHANGELOG = [
  {
    date: "2026-12-16",
    title: "Open source + changelog",
    changes: [
      {
        kind: "new",
        text: "TubeMaxx is now open source under the AGPL-3.0 license on GitHub (notdyingtoday/tubemaxx-web).",
      },
      {
        kind: "new",
        text: "This changelog screen — see what changed, and when, right inside the app.",
      },
      {
        kind: "new",
        text: "README now explains how to run TubeMaxx locally from the terminal.",
      },
      {
        kind: "changed",
        text: "README now has run instructions for Linux, macOS and Windows.",
      },
      {
        kind: "changed",
        text: "Removed the Powered by IMAGLIN line — TubeMaxx is a personal open-source project now.",
      },
      {
        kind: "changed",
        text: "Added a disclaimer: download only content you have the right to download.",
      },
    ],
  },
  {
    date: "2026-12-14",
    title: "Readable code",
    changes: [
      {
        kind: "changed",
        text: "Frontend code rewritten with clean JSX, separate screens/components and readable names, so anyone can understand and change it.",
      },
    ],
  },
  {
    date: "2026-12-11",
    title: "Own domain",
    changes: [
      {
        kind: "new",
        text: "TubeMaxx got its own domain: tubemaxx.app, with the backend on api.tubemaxx.app.",
      },
      {
        kind: "changed",
        text: "Removed the download-location setting — Save always uses your browser Downloads folder.",
      },
    ],
  },
  {
    date: "2026-12-10",
    title: "TubeMaxx is born",
    changes: [
      {
        kind: "new",
        text: "Flash Downloader renamed to TubeMaxx, running from a server instead of desktop software.",
      },
      {
        kind: "new",
        text: "12 themes with light/dark mode, remembered on your device.",
      },
      {
        kind: "new",
        text: "Built-in FAQ: format guide, privacy and limits.",
      },
      {
        kind: "new",
        text: "Playlist downloads with the approximate total size shown up front.",
      },
      {
        kind: "fixed",
        text: "Size estimates now match the real download size.",
      },
    ],
  },
];
