// Job status state machine (shared by the App and its tests).
//
// A job that has reached a terminal state (completed/failed/cancelled) must
// never flip back to an active state: a poll started before completion can
// land after it with a stale pre-completion snapshot, and the backend's
// processing/finalizing phases report no percentage at all, which used to
// reset the bar to an indeterminate "Downloading…" after it had shown 41%.
// Terminal snapshots win; otherwise the last known percentage and byte
// counts are carried across the percentage-less phases.

export const TERMINAL_JOB_STATUSES = new Set([
  "completed",
  "failed",
  "cancelled",
]);

export function mergeJobSnapshot(current, next) {
  if (!current) return next;
  if (TERMINAL_JOB_STATUSES.has(current.status)) return current;
  if (next == null) return current;
  if (TERMINAL_JOB_STATUSES.has(next.status)) return next;
  if (next.percent == null && current.percent != null) {
    return {
      ...next,
      percent: current.percent,
      downloadedBytes: next.downloadedBytes ?? current.downloadedBytes,
      totalBytes: next.totalBytes ?? current.totalBytes,
    };
  }
  return next;
}

// Human-readable status line for a download job, e.g. "Downloading… 41%"
// is built by the card from this label plus the percentage.
export function getJobStatusLabel(job) {
  switch (job.status) {
    case "completed":
      return job.saveUrl ? "Ready to save" : "Completed";
    case "failed":
      return "Failed";
    case "cancelled":
      return "Cancelled";
    case "queued":
      return "Queued…";
    case "analyzing":
      return "Analyzing…";
    case "preparing":
      return "Preparing…";
    case "processing":
    case "converting":
      return "Processing…";
    case "finalizing":
      return "Finishing…";
    case "downloading":
      return "Downloading…";
    default:
      return "Working…";
  }
}
