// Formatting helpers used by tests and older UI code paths (resolution,
// duration, file size, speed, ETA labels). The current screens use the
// label helpers in displayFormat.js; keep both in sync if wording changes.

const RESOLUTION_LABELS = {
  4320: "8K · 4320p",
  2160: "4K · 2160p",
  1440: "1440p · QHD",
  1080: "1080p · Full HD",
  720: "720p · HD",
  480: "480p",
  360: "360p",
  240: "240p",
  144: "144p",
};

function toNumber(value) {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function formatDuration(totalSeconds) {
  const value = toNumber(totalSeconds);
  if (value === null || value < 0) {
    return null;
  }

  const seconds = Math.round(value);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const remainder = seconds % 60;

  if (hours > 0) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(remainder).padStart(2, "0")}`;
  }
  return `${minutes}:${String(remainder).padStart(2, "0")}`;
}

function compactNumber(value) {
  if (value >= 1_000_000_000) {
    return `${(value / 1_000_000_000).toFixed(1).replace(/\.0$/, "")}B`;
  }
  if (value >= 1_000_000) {
    return `${(value / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
  }
  if (value >= 1_000) {
    return `${(value / 1_000).toFixed(1).replace(/\.0$/, "")}K`;
  }
  return String(value);
}

export function formatViewCount(count) {
  const value = toNumber(count);
  if (value === null || value < 0) {
    return null;
  }
  return `${compactNumber(value)} views`;
}

export function formatFileSize(bytes) {
  const value = toNumber(bytes);
  if (value === null || value <= 0) {
    return null;
  }

  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }

  const digits = unit === 0 || size >= 10 ? 0 : 1;
  return `${size.toFixed(digits)} ${units[unit]}`;
}

export function formatEstimatedFileSize(bytes) {
  const size = formatFileSize(bytes);
  return size ? `~${size} estimated` : "Size unavailable";
}

export function formatActualFileSize(bytes) {
  const size = formatFileSize(bytes);
  return size ? `Actual size ${size}` : "Size unavailable";
}

export function formatByteCount(bytes) {
  const value = toNumber(bytes);
  if (value === null || value < 0) {
    return null;
  }
  if (value === 0) {
    return "0 B";
  }
  return formatFileSize(value);
}

export function formatSpeed(bytesPerSecond) {
  const value = toNumber(bytesPerSecond);
  if (value === null || value <= 0) {
    return null;
  }
  const size = formatFileSize(value);
  return size ? `${size}/s` : null;
}

export function formatEta(totalSeconds) {
  const value = toNumber(totalSeconds);
  if (value === null || value < 0) {
    return null;
  }

  const seconds = Math.ceil(value);
  if (seconds < 60) {
    return `${seconds}s`;
  }
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const remainder = seconds % 60;
  if (hours > 0) {
    return `${hours}h ${minutes}m`;
  }
  return `${minutes}m ${String(remainder).padStart(2, "0")}s`;
}

export function formatResolution(height) {
  const value = toNumber(height);
  if (value === null || value <= 0) {
    return null;
  }
  return RESOLUTION_LABELS[value] ?? `${Math.round(value)}p`;
}
