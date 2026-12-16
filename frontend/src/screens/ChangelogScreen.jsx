// Changelog screen: what changed in TubeMaxx, and when. The entries live
// in lib/changelog.js (newest first) and are mirrored in CHANGELOG.md in
// the repo root. Opened from the clock/history button in the header.

import { CHANGELOG } from "../lib/changelog";

// Small coloured label for each kind of change.
const KIND_LABELS = {
  new: "New",
  fixed: "Fixed",
  changed: "Changed",
};

function formatDate(isoDate) {
  return new Date(`${isoDate}T00:00:00`).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

export default function ChangelogScreen() {
  return (
    <main id="main-content" className="screen-transition">
      <h1 className="text-3xl font-black tracking-tight text-[var(--text)]">
        Changelog
      </h1>
      <p className="mt-1 text-sm font-medium text-[var(--dim)]">
        What we added, fixed and changed — newest first.
      </p>

      <div className="mt-7 space-y-4">
        {CHANGELOG.map((entry) => (
          <article
            key={`${entry.date}-${entry.title}`}
            className="rounded-3xl bg-[var(--surface)] p-5 shadow-sm ring-1 ring-[var(--border)]"
          >
            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <h2 className="text-lg font-black text-[var(--text)]">
                {entry.title}
              </h2>
              <time
                dateTime={entry.date}
                className="text-xs font-bold uppercase tracking-wide text-[var(--dim)]"
              >
                {formatDate(entry.date)}
              </time>
            </div>
            <ul className="mt-3 space-y-2.5">
              {entry.changes.map((change) => (
                <li
                  key={change.text}
                  className="flex items-start gap-2.5 text-sm font-medium text-[var(--text-soft)]"
                >
                  <span className="mt-0.5 shrink-0 rounded-full bg-[var(--violet-tint)] px-2 py-0.5 text-[11px] font-black uppercase tracking-wide text-[var(--accent-text)]">
                    {KIND_LABELS[change.kind] ?? change.kind}
                  </span>
                  <span>{change.text}</span>
                </li>
              ))}
            </ul>
          </article>
        ))}
      </div>
    </main>
  );
}
