import { describe, expect, it } from "vitest";
import {
  formatActualFileSize,
  formatByteCount,
  formatDuration,
  formatEstimatedFileSize,
  formatEta,
  formatFileSize,
  formatResolution,
  formatSpeed,
  formatViewCount,
} from "./format";

describe("formatDuration", () => {
  it("formats minutes and seconds", () => {
    expect(formatDuration(213)).toBe("3:33");
  });

  it("formats hours", () => {
    expect(formatDuration(3723)).toBe("1:02:03");
  });

  it("returns null when no duration is available", () => {
    expect(formatDuration(null)).toBeNull();
    expect(formatDuration(undefined)).toBeNull();
  });
});

describe("formatViewCount", () => {
  it("compacts billions", () => {
    expect(formatViewCount(1_828_218_539)).toBe("1.8B views");
  });

  it("compacts millions", () => {
    expect(formatViewCount(1_500_000)).toBe("1.5M views");
  });

  it("keeps small counts readable", () => {
    expect(formatViewCount(42)).toBe("42 views");
  });

  it("returns null when the count is missing", () => {
    expect(formatViewCount(undefined)).toBeNull();
  });
});

describe("formatResolution", () => {
  it("labels common heights", () => {
    expect(formatResolution(2160)).toBe("4K · 2160p");
    expect(formatResolution(1080)).toBe("1080p · Full HD");
  });

  it("falls back for uncommon heights", () => {
    expect(formatResolution(180)).toBe("180p");
  });

  it("returns null for invalid heights", () => {
    expect(formatResolution(0)).toBeNull();
  });
});

describe("formatFileSize", () => {
  it("formats megabytes and gigabytes", () => {
    expect(formatFileSize(1_500_000)).toBe("1.4 MB");
    expect(formatFileSize(1_500_000_000)).toBe("1.4 GB");
  });

  it("returns null for missing sizes", () => {
    expect(formatFileSize(null)).toBeNull();
  });
});

describe("file size labels", () => {
  it("marks selection-time sizes as estimates", () => {
    expect(formatEstimatedFileSize(1_500_000)).toBe("~1.4 MB estimated");
  });

  it("uses an explicit unavailable label", () => {
    expect(formatEstimatedFileSize(null)).toBe("Size unavailable");
    expect(formatActualFileSize(null)).toBe("Size unavailable");
  });

  it("labels completed sizes as actual measurements", () => {
    expect(formatActualFileSize(1_500_000)).toBe("Actual size 1.4 MB");
  });
});

describe("download formatters", () => {
  it("shows a real zero byte count", () => {
    expect(formatByteCount(0)).toBe("0 B");
    expect(formatByteCount(1_500_000)).toBe("1.4 MB");
  });

  it("formats transfer speed", () => {
    expect(formatSpeed(1_048_576)).toBe("1.0 MB/s");
    expect(formatSpeed(0)).toBeNull();
  });

  it("formats short and long ETAs", () => {
    expect(formatEta(6)).toBe("6s");
    expect(formatEta(65)).toBe("1m 05s");
    expect(formatEta(3723)).toBe("1h 2m");
    expect(formatEta(null)).toBeNull();
  });
});
