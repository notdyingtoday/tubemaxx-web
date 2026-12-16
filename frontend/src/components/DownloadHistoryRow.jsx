// One row in the "Downloads" history list on the home screen: thumbnail,
// title, status, plus Save (when finished) and Delete buttons.

import {
  CircleCheck,
  Download,
  EighthNote,
  LoaderCircle,
  Trash,
  Video,
} from "lucide-react";
import { formatFileSizeLabel } from "../lib/displayFormat";
import { TERMINAL_JOB_STATUSES, getJobStatusLabel } from "../lib/jobStatus";

export default function DownloadHistoryRow({
  job,
  onDelete,
  onSave,
  saving,
  saved,
}) {
  const isActive = !TERMINAL_JOB_STATUSES.has(job.status);
  return (
    <li className="flex items-center gap-3 rounded-3xl border border-[var(--border)] bg-[var(--surface)] p-3 shadow-sm">
      {job.thumbnail ? (
        <img
          src={job.thumbnail}
          alt=""
          className="aspect-video w-20 shrink-0 rounded-xl object-cover"
        />
      ) : (
        <div className="flex aspect-video w-20 shrink-0 items-center justify-center rounded-xl bg-[var(--violet-tint)] text-[var(--accent-text)]">
          {job.kind === "audio" ? (
            <EighthNote className="h-6 w-6" aria-hidden />
          ) : (
            <Video className="h-6 w-6" aria-hidden />
          )}
        </div>
      )}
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
            ? ` · ${job.playlistCompleted ?? 0}/${job.playlistTotal} done`
            : ""}
        </p>
        <p
          className={`mt-0.5 text-xs font-bold ${job.status === "completed" ? "text-[var(--success)]" : job.status === "failed" ? "text-[var(--danger)]" : "text-[var(--accent-text)]"}`}
        >
          {getJobStatusLabel(job)}
          {isActive && job.percent != null
            ? ` ${Math.floor(job.percent)}%`
            : ""}
        </p>
        {job.error && job.status !== "completed" ? (
          <p className="mt-0.5 line-clamp-2 text-xs text-[var(--danger)]">
            {job.error}
          </p>
        ) : null}
      </div>
      <div className="flex shrink-0 flex-col gap-1.5">
        {job.status === "completed" && job.saveUrl ? (
          <button
            type="button"
            onClick={onSave}
            disabled={saving || saved}
            aria-label={saved ? `Saved ${job.title}` : `Save ${job.title}`}
            className={`flex h-10 w-10 items-center justify-center rounded-full text-[var(--on-accent)] ${job.kind === "audio" ? "audio-download-button" : "video-download-button"}`}
          >
            {saving ? (
              <LoaderCircle className="h-5 w-5 animate-spin" aria-hidden />
            ) : saved ? (
              <CircleCheck className="h-5 w-5" aria-hidden />
            ) : (
              <Download className="h-5 w-5" strokeWidth={2.5} aria-hidden />
            )}
          </button>
        ) : null}
        <button
          type="button"
          aria-label={`Delete ${job.title}`}
          onClick={onDelete}
          className="flex h-10 w-10 items-center justify-center rounded-full bg-[var(--surface-alt)] text-[var(--dim)] ring-1 ring-[var(--border)] active:bg-[var(--red-tint)] active:text-[var(--danger)] disabled:opacity-50"
        >
          <Trash className="h-4.5 w-4.5" aria-hidden />
        </button>
      </div>
    </li>
  );
}
