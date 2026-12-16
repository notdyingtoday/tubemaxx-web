// Small helpers that turn raw numbers into the labels shown in the UI
// (durations, view counts, file sizes, download speed / ETA, upload age).
// Every helper returns null for missing input so callers can simply hide
// the label instead of showing "NaN" or "undefined".

export function formatDurationLabel(totalSeconds) {
  if (totalSeconds == null || !Number.isFinite(totalSeconds)) return null;
  const total = Math.round(totalSeconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const mm = hours > 0 ? String(minutes).padStart(2, "0") : String(minutes);
  const ss = String(seconds).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}
export function formatViewCountLabel(viewCount) {
  if (viewCount == null) return null;
  if (viewCount >= 1e9) return `${trimDecimal(viewCount / 1e9)}B viewCount`;
  if (viewCount >= 1e6) return `${trimDecimal(viewCount / 1e6)}M viewCount`;
  if (viewCount >= 1000) return `${trimDecimal(viewCount / 1000)}K viewCount`;
  return `${viewCount} viewCount`;
}
function trimDecimal(value) {
  return value >= 100
    ? String(Math.round(value))
    : value.toFixed(1).replace(/\.0$/, "");
}
export function formatUploadAgeLabel(uploadDate) {
  if (!uploadDate) return null;
  const then = new Date(`${uploadDate}T00:00:00`);
  if (Number.isNaN(then.getTime())) return null;
  const days = Math.floor((Date.now() - then.getTime()) / 86400000);
  if (days < 1) return "today";
  if (days < 30) return `${days} day${days === 1 ? "" : "s"} ago`;
  if (days < 365) {
    const months = Math.max(1, Math.floor(days / 30));
    return `${months} month${months === 1 ? "" : "s"} ago`;
  }
  const years = Math.floor(days / 365);
  return `${years} year${years === 1 ? "" : "s"} ago`;
}
export function formatFileSizeLabel(bytes) {
  if (bytes == null || !Number.isFinite(bytes)) return null;
  if (bytes >= 1073741824) return `${(bytes / 1073741824).toFixed(2)} GB`;
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}
export function formatSpeedLabel(bytesPerSecond) {
  if (bytesPerSecond == null || bytesPerSecond <= 0) return null;
  return `${formatFileSizeLabel(bytesPerSecond)}/s`;
}
export function formatEtaLabel(seconds) {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null;
  if (seconds < 60) return `${Math.ceil(seconds)}s left`;
  const minutes = Math.floor(seconds / 60);
  const restSeconds = Math.ceil(seconds % 60);
  return restSeconds > 0
    ? `${minutes}m ${restSeconds}s left`
    : `${minutes}m left`;
}
