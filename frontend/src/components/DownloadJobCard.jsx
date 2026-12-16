// Card for the currently running / just finished download: title, status,
// progress bar with speed + ETA, Cancel while running, and the big Save
// button once the file is ready. Saving downloads the finished file from
// the backend into the browser's Downloads folder (handled in App.jsx).

import { CircleCheck, Download, LoaderCircle } from "lucide-react";
import {
  formatEtaLabel,
  formatFileSizeLabel,
  formatSpeedLabel,
} from "../lib/displayFormat";
import { TERMINAL_JOB_STATUSES, getJobStatusLabel } from "../lib/jobStatus";

export default function DownloadJobCard({
  job,
  onCancel,
  cancelling,
  onSave,
  saving,
  saveLabel,
  saved,
}) {
  const isActive = !TERMINAL_JOB_STATUSES.has(job.status);
  const progressPercent =
    job.progressPercent != null
      ? Math.min(100, Math.max(0, job.percent))
      : null;
  const progressDetails = [
    formatSpeedLabel(job.speedBps),
    formatEtaLabel(job.etaSeconds),
    job.downloadedBytes != null && job.totalBytes != null
      ? `${formatFileSizeLabel(job.downloadedBytes)} of ${formatFileSizeLabel(job.totalBytes)}`
      : null,
  ].filter(Boolean);
  return (
    <section
      aria-label="Download progress"
      aria-live="polite"
      className="rounded-3xl border border-[var(--border)] bg-[var(--surface)] p-4 shadow-sm"
    >
      <div className="flex items-start gap-3">
        {job.thumbnail ? (
          <img
            src={job.thumbnail}
            alt=""
            className="aspect-video w-20 shrink-0 rounded-xl object-cover"
          />
        ) : null}
        <div className="min-w-0 flex-1">
          <p className="line-clamp-2 text-sm font-bold text-[var(--text)]">
            {job.title}
          </p>
          <p className="mt-0.5 text-xs font-medium text-[var(--dim)]">
            {job.mode === "playlist" ? "Playlist · " : ""}
            {job.container.toUpperCase()}
            {" \xB7 "}
            {job.qualityLabel}
            {job.fileSize != null
              ? ` · ${formatFileSizeLabel(job.fileSize)}`
              : ""}
            {job.mode === "playlist" && job.playlistTotal != null
              ? ` · ${job.playlistCompleted ?? 0}/${job.playlistTotal} videos done`
              : ""}
          </p>
          <p
            className={`mt-1 flex items-center gap-1 text-xs font-bold ${job.status === "completed" ? "text-[var(--success)]" : job.status === "failed" ? "text-[var(--danger)]" : "text-[var(--accent-text)]"}`}
          >
            {job.status === "completed" ? (
              <CircleCheck className="h-3.5 w-3.5" aria-hidden />
            ) : null}
            {getJobStatusLabel(job)}
            {isActive && progressPercent != null
              ? ` ${Math.floor(progressPercent)}%`
              : ""}
          </p>
        </div>
      </div>
      {isActive ? (
        <>
          <div
            className="mt-3 h-2.5 overflow-hidden rounded-full bg-[var(--track)]"
            role="progressbar"
            aria-valuenow={
              progressPercent != null ? Math.floor(progressPercent) : undefined
            }
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label="Download progress"
          >
            <div
              className={`h-full rounded-full transition-[width] duration-500 ${job.kind === "audio" ? "audio-gradient" : "video-gradient"} ${progressPercent == null ? "w-1/3 animate-pulse" : ""}`}
              style={
                progressPercent != null
                  ? {
                      width: `${progressPercent}%`,
                    }
                  : undefined
              }
            />
          </div>
          <div className="mt-2 flex items-center justify-between gap-3">
            <p className="text-xs font-medium text-[var(--dim)]">
              {progressDetails.join(" · ")}
            </p>
            <button
              type="button"
              onClick={onCancel}
              disabled={cancelling}
              className="shrink-0 rounded-full bg-[var(--red-tint)] px-3.5 py-1.5 text-xs font-bold text-[var(--danger)] active:bg-[var(--red-tint-strong)] disabled:opacity-50"
            >
              {cancelling ? "Cancelling…" : "Cancel"}
            </button>
          </div>
        </>
      ) : null}
      {job.error ? (
        <p className="mt-2 text-xs font-medium text-[var(--danger)]">
          {job.error}
        </p>
      ) : null}
      {job.status === "completed" && job.saveUrl ? (
        <button
          type="button"
          onClick={onSave}
          disabled={saving || saved}
          aria-label={saved ? "Saved" : undefined}
          className={`mt-3 flex min-h-12 w-full items-center justify-center gap-2 rounded-2xl px-4 text-base font-extrabold text-[var(--on-accent)] ${job.kind === "audio" ? "audio-download-button" : "video-download-button"}`}
        >
          {saving ? (
            <LoaderCircle className="h-5 w-5 animate-spin" aria-hidden />
          ) : saved ? (
            <CircleCheck className="h-5 w-5" aria-hidden />
          ) : (
            <Download className="h-5 w-5" strokeWidth={2.5} aria-hidden />
          )}
          <span className="truncate">
            {saving
              ? "Saving…"
              : saved
                ? "Saved"
                : job.mode === "playlist"
                  ? `Save playlist ZIP${saveLabel}`
                  : `Save file${saveLabel}`}
          </span>
        </button>
      ) : null}
    </section>
  );
}
