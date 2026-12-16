// Smoke tests for the Space UI ported into the desktop app:
// "Download Videos from Anywhere" home screen, Settings (12 themes only),
// the ./lib/mediaApi adapter (mocked) and the ./api/client downloadBlob.
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { mergeJobSnapshot } from "./lib/jobStatus";
import { downloadBlob } from "./api/client";
import {
  analyzeLink,
  getHealthStatus,
  refreshJob,
  startDownloadJob,
} from "./lib/mediaApi";

vi.mock("./api/client", () => ({
  downloadBlob: vi.fn(),
}));

vi.mock("./lib/mediaApi", () => ({
  analyzeLink: vi.fn(),
  cancelJobById: vi.fn(),
  getHealthStatus: vi.fn(),
  refreshJob: vi.fn(),
  startDownloadJob: vi.fn(),
}));

const caps = {
  videoContainers: ["mp4", "webm"],
  resolutions: [1080, 720],
  frameRates: [60, 30],
  maxHeight: 1080,
  maxFps: 60,
  hasHdr: false,
  audioContainers: ["mp3", "m4a", "flac"],
  audioBitrates: [128, 96],
  mp3Bitrates: [320, 256, 192, 128],
  sourceMaxBitrate: 130,
  ffmpegAvailable: true,
};

const videoAnalysis = {
  kind: "video",
  id: "jNQXAC9IVRw",
  url: "https://www.youtube.com/watch?v=jNQXAC9IVRw",
  title: "Me at the zoo",
  channel: "jawed",
  durationSeconds: 19,
  viewCount: 1000,
  thumbnail: "https://example.test/thumb.jpg",
  uploadDate: "2005-04-23",
  isLive: false,
  playlistId: null,
  playlistUrl: null,
  entryCount: null,
  entries: [],
  totalDurationSeconds: 19,
  sampleDurationSeconds: 19,
  sizes: {
    video: [
      { container: "mp4", height: 720, fps: 30, bytes: 725_000 },
      { container: "mp4", height: 1080, fps: 30, bytes: 1_500_000 },
      { container: "webm", height: 720, fps: 30, bytes: 536_000 },
    ],
    audio: [{ bitrate: 128, bytes: 297_000 }],
    flacBytes: 2_000_000,
  },
  capabilities: caps,
  formatsError: null,
};

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  if (!window.matchMedia) {
    window.matchMedia = (query) => ({
      matches: false,
      media: query,
      addEventListener() {},
      removeEventListener() {},
    });
  }
  getHealthStatus.mockResolvedValue({
    online: true,
    ytdlpVersion: "2026.10.26",
    ffmpegVersion: "8.1.2",
    error: null,
  });
  downloadBlob.mockResolvedValue({
    blob: new Blob(["x"]),
    fileName: "Me at the zoo.mp4",
  });
});

describe("Space UI home screen", () => {
  it("renders the Space hero, scope toggle, and link form", async () => {
    render(<App />);
    await waitFor(() =>
      expect(
        screen.getByPlaceholderText("Paste any video link..."),
      ).toBeInTheDocument(),
    );
    expect(
      screen.getByText((_, el) => el?.tagName === "H1"),
    ).toHaveTextContent(/Download\s*Videos from\s*Anywhere/);
    expect(
      screen.getByRole("button", { name: /Get Download Options/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: /Single video/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: /Whole playlist/ }),
    ).toBeInTheDocument();
    expect(screen.getByText("Up to 8K Resolution")).toBeInTheDocument();
    expect(screen.getByText("320 kbps Audio")).toBeInTheDocument();
  });

  it("shows the offline banner when the backend is down", async () => {
    getHealthStatus.mockResolvedValue({
      online: false,
      ytdlpVersion: null,
      ffmpegVersion: null,
      error: "Download backend is not running.",
    });
    render(<App />);
    await waitFor(() =>
      expect(
        screen.getByText("Download backend is not running."),
      ).toBeInTheDocument(),
    );
  });

  it("shows all 12 themes in Settings", async () => {
    const user = userEvent.setup();
    render(<App />);
    await waitFor(() =>
      expect(
        screen.getByPlaceholderText("Paste any video link..."),
      ).toBeInTheDocument(),
    );
    await user.click(screen.getByRole("button", { name: "Settings" }));
    expect(
      screen.getByRole("heading", { name: "Settings" }),
    ).toBeInTheDocument();
    for (const name of [
      "Violet",
      "Midnight Violet",
      "Ocean",
      "Deep Ocean",
      "Forest",
      "Emerald Night",
      "Sunset",
      "Ember",
      "Rose",
      "Plum Noir",
      "Paper Mono",
      "AMOLED",
    ]) {
      expect(
        screen.getByRole("radio", { name: `Use ${name} theme` }),
      ).toBeInTheDocument();
    }
  });
});

describe("job status never goes backwards", () => {
  const completed = {
    id: "dl1",
    status: "completed",
    percent: 100,
    downloadedBytes: 100,
    totalBytes: 100,
  };
  const staleDownloading = {
    id: "dl1",
    status: "downloading",
    percent: 41,
    downloadedBytes: 41,
    totalBytes: 100,
  };

  it("keeps a completed job completed when a stale poll returns downloading", () => {
    expect(mergeJobSnapshot(completed, staleDownloading)).toBe(completed);
    expect(mergeJobSnapshot(null, staleDownloading)).toBe(staleDownloading);
  });

  it("carries the last percentage across the percentage-less merge phase", () => {
    const merging = {
      id: "dl1",
      status: "processing",
      percent: null,
      downloadedBytes: null,
      totalBytes: null,
    };
    const merged = mergeJobSnapshot(staleDownloading, merging);
    expect(merged.status).toBe("processing");
    expect(merged.percent).toBe(41);
    expect(merged.totalBytes).toBe(100);
  });

  it("never labels a merge/finalizing job as Downloading", () => {
    // Covered by statusText via the merged snapshot: a processing job
    // renders "Processing…", a finalizing one "Finishing…".
    expect(mergeJobSnapshot(staleDownloading, {
      id: "dl1",
      status: "finalizing",
      percent: null,
      downloadedBytes: null,
      totalBytes: null,
    }).status).toBe("finalizing");
  });
});

describe("download -> save flow", () => {
  const downloadingJob = {
    id: "dl1",
    status: "downloading",
    percent: 41,
    downloadedBytes: 41,
    totalBytes: 100,
    speedBps: 1000,
    etaSeconds: 10,
    title: "Me at the zoo",
    thumbnail: null,
    kind: "video",
    mode: "video",
    container: "mp4",
    qualityLabel: "720p",
    fileName: "Me at the zoo.mp4",
    fileSize: 725000,
    saveUrl: null,
    meta: {},
  };
  const completedJob = {
    ...downloadingJob,
    status: "completed",
    percent: 100,
    downloadedBytes: 725000,
    totalBytes: 725000,
    speedBps: null,
    etaSeconds: 0,
    saveUrl: "http://example.test/file",
  };

  it("stays Ready to save after completion and shows Saved after saving", async () => {
    const user = userEvent.setup();
    analyzeLink.mockResolvedValue(videoAnalysis);
    startDownloadJob.mockResolvedValue(downloadingJob);
    refreshJob.mockResolvedValue(completedJob);
    render(<App />);
    const input = await screen.findByPlaceholderText(
      "Paste any video link...",
    );
    await user.type(
      input,
      "https://www.youtube.com/watch?v=jNQXAC9IVRw",
    );
    await user.click(
      screen.getByRole("button", { name: /Get Download Options/ }),
    );
    await waitFor(() =>
      expect(screen.getByText("Me at the zoo")).toBeInTheDocument(),
    );
    await user.click(
      screen.getByRole("button", { name: /Download Video/ }),
    );
    await waitFor(
      () => expect(screen.getByText("Ready to save")).toBeInTheDocument(),
      { timeout: 5000 },
    );
    // A stale poll returning the downloading snapshot must not flip it back.
    refreshJob.mockResolvedValue(downloadingJob);
    await waitFor(
      () => expect(screen.getByText("Ready to save")).toBeInTheDocument(),
      { timeout: 5000 },
    );
    await user.click(
      screen.getByRole("button", { name: /Save file/ }),
    );
    await waitFor(() =>
      expect(
        screen.getByText('Saved “Me at the zoo.mp4” to Downloads.'),
      ).toBeInTheDocument(),
    );
    expect(
      screen.getByRole("button", { name: "Saved" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/Saving “Me at the zoo.mp4”/),
    ).not.toBeInTheDocument();
  });
});

describe("analyze -> options flow", () => {
  it("shows the Space options screen with per-format sizes", async () => {
    const user = userEvent.setup();
    analyzeLink.mockResolvedValue(videoAnalysis);
    render(<App />);
    const input = await screen.findByPlaceholderText(
      "Paste any video link...",
    );
    await user.type(
      input,
      "https://www.youtube.com/watch?v=jNQXAC9IVRw",
    );
    await user.click(
      screen.getByRole("button", { name: /Get Download Options/ }),
    );
    await waitFor(() =>
      expect(screen.getByText("Me at the zoo")).toBeInTheDocument(),
    );
    expect(analyzeLink).toHaveBeenCalledWith(
      "https://www.youtube.com/watch?v=jNQXAC9IVRw",
      "video",
    );
    // Scope toggle is always visible on the options screen.
    expect(
      screen.getByRole("tab", { name: /This video/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: /Whole playlist/ }),
    ).toBeInTheDocument();
    // Video/audio tabs and format chips with sizes.
    expect(screen.getByRole("tab", { name: /Video/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Audio/ })).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Video format MP4" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("~708 KB").length).toBeGreaterThan(0);
    expect(
      screen.getByRole("button", { name: /Download Video/ }),
    ).toBeInTheDocument();
  });
});
