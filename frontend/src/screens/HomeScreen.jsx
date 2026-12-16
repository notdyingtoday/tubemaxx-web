// Home screen: headline, feature badges, the paste-a-link form (single
// video / whole playlist), the feature tiles, and the Downloads history
// list. All state lives in App.jsx; this screen only renders it and calls
// the handlers it is given.

import {
  ClipboardPaste,
  Download,
  EighthNote,
  EyeOff,
  FilePlay,
  Link as LinkIcon,
  ListVideo,
  LoaderCircle,
  ShieldCheck,
  Video,
  X,
  Zap,
} from "lucide-react";
import heroImage from "../assets/hero.svg";
import DownloadHistoryRow from "../components/DownloadHistoryRow";

export default function HomeScreen({
  homeMode,
  onHomeModeChange,
  url,
  onUrlChange,
  urlError,
  onSubmitLink,
  analyzing,
  linkInputRef,
  onPasteLink,
  onClearLink,
  historyJobs,
  onDeleteJob,
  onSaveJob,
  savingJobId,
  savedJobIds,
}) {
  return (
    <main id="main-content" className="screen-transition">
      <div className="lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] lg:items-center lg:gap-x-16 xl:gap-x-20 2xl:gap-x-28">
        <div className="lg:col-start-1">
          <h1 className="text-[clamp(2.6rem,4.5vw,4rem)] leading-[1.05] font-black tracking-tight text-[var(--text)] lg:text-6xl xl:text-7xl 2xl:text-[84px]">
            Download
            <br />
            Videos from
            <br />
            <span className="gradient-headline-text">Anywhere</span>
          </h1>
          <div className="mt-5 flex flex-wrap gap-2">
            <span className="flex items-center gap-1.5 rounded-full bg-[var(--violet-tint)] px-3 py-1.5 text-[13px] font-bold text-[var(--text-soft)]">
              <ShieldCheck
                className="h-4 w-4 text-[var(--accent-text)]"
                aria-hidden
              />
              {" No Login"}
            </span>
            <span className="flex items-center gap-1.5 rounded-full bg-[var(--violet-tint)] px-3 py-1.5 text-[13px] font-bold text-[var(--text-soft)]">
              <EyeOff
                className="h-4 w-4 text-[var(--accent-text)]"
                aria-hidden
              />
              {" No Tracking"}
            </span>
            <span className="flex items-center gap-1.5 rounded-full bg-[var(--orange-tint)] px-3 py-1.5 text-[13px] font-bold text-[var(--text-soft)]">
              <Zap
                className="h-4 w-4 fill-[var(--secondary)] text-[var(--secondary)]"
                aria-hidden
              />
              {" Fast & Free"}
            </span>
          </div>
        </div>
        <div className="mt-6 lg:col-start-2 lg:row-span-2 lg:row-start-1 lg:mt-0">
          <img
            src={heroImage}
            alt=""
            className="h-72 w-full rounded-[28px] object-cover object-[center_18%] ring-1 ring-[var(--border)] lg:h-auto lg:max-h-[560px] xl:max-h-[640px] 2xl:max-h-[760px]"
          />
        </div>
        <div className="lg:col-start-1 lg:row-start-2">
          <form
            onSubmit={onSubmitLink}
            noValidate
            className="mt-6 rounded-[28px] border border-[var(--border)] bg-[var(--surface)] p-4 shadow-xl lg:mt-8"
          >
            <div
              role="tablist"
              aria-label="Download scope"
              className="mb-3.5 grid grid-cols-2 gap-1.5 rounded-[20px] bg-[var(--track)] p-1.5"
            >
              <button
                type="button"
                role="tab"
                aria-selected={homeMode === "video"}
                onClick={() => onHomeModeChange("video")}
                className={`flex min-h-12 items-center justify-center gap-2 rounded-2xl text-[15px] font-extrabold transition-colors ${homeMode === "video" ? "video-download-button text-[var(--on-accent)]" : "text-[var(--text-soft)] active:bg-[var(--tab-hover)]"}`}
              >
                <Video className="h-5 w-5" aria-hidden />
                {" Single video"}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={homeMode === "playlist"}
                onClick={() => onHomeModeChange("playlist")}
                className={`flex min-h-12 items-center justify-center gap-2 rounded-2xl text-[15px] font-extrabold transition-colors ${homeMode === "playlist" ? "video-download-button text-[var(--on-accent)]" : "text-[var(--text-soft)] active:bg-[var(--tab-hover)]"}`}
              >
                <ListVideo className="h-5 w-5" aria-hidden />
                {" Whole playlist"}
              </button>
            </div>
            <div className="flex items-center gap-2.5 rounded-2xl bg-[var(--surface-alt)] px-4 ring-1 ring-[var(--border)] focus-within:ring-2 focus-within:ring-[var(--accent)]">
              <label htmlFor="video-link-input" className="sr-only">
                Video or playlist link
              </label>
              <LinkIcon
                className="h-5 w-5 shrink-0 text-[var(--dim)]"
                aria-hidden
              />
              <input
                ref={linkInputRef}
                id="video-link-input"
                type="text"
                inputMode="url"
                autoComplete="off"
                autoCapitalize="off"
                spellCheck={false}
                placeholder={
                  homeMode === "playlist"
                    ? "Paste the playlist link..."
                    : "Paste any video link..."
                }
                value={url}
                onChange={(event) => onUrlChange(event.target.value)}
                className="min-h-14 min-w-0 flex-1 bg-transparent text-base font-medium text-[var(--text)] outline-none placeholder:text-[var(--dim-soft)]"
              />
              {url ? (
                <button
                  type="button"
                  aria-label="Clear link"
                  onClick={onClearLink}
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--border)] text-[var(--dim)] active:bg-[var(--violet-tint-strong)]"
                >
                  <X className="h-4.5 w-4.5" strokeWidth={2.5} aria-hidden />
                </button>
              ) : (
                <button
                  type="button"
                  aria-label="Paste link from clipboard"
                  onClick={onPasteLink}
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--violet-tint)] text-[var(--accent-text)] active:bg-[var(--violet-tint-strong)]"
                >
                  <ClipboardPaste className="h-4.5 w-4.5" aria-hidden />
                </button>
              )}
            </div>
            {urlError ? (
              <p
                role="alert"
                className="mt-2.5 px-1 text-sm font-medium text-[var(--danger)]"
              >
                {urlError}
              </p>
            ) : null}
            <button
              type="submit"
              disabled={analyzing}
              className="video-download-button mt-3.5 flex min-h-14 w-full items-center justify-center gap-2.5 rounded-2xl text-lg font-extrabold text-[var(--on-accent)]"
            >
              {analyzing ? (
                <>
                  <LoaderCircle className="h-6 w-6 animate-spin" aria-hidden />
                  Getting options…
                </>
              ) : (
                <>
                  <Download className="h-6 w-6" strokeWidth={2.5} aria-hidden />
                  Get Download Options
                </>
              )}
            </button>
          </form>
          <div className="mt-7 grid grid-cols-4 gap-2 lg:mt-9 xl:gap-4 2xl:gap-6">
            {[
              {
                badge: (
                  <span className="rounded-md bg-[var(--secondary)] px-1.5 py-0.5 text-[11px] font-black text-[var(--on-accent)]">
                    8K
                  </span>
                ),
                box: "bg-[var(--pink-tint)]",
                label: "Up to 8K Resolution",
              },
              {
                badge: (
                  <span className="rounded-md bg-[var(--accent-2)] px-1.5 py-0.5 text-[11px] font-black text-[var(--on-accent)]">
                    120
                  </span>
                ),
                box: "bg-[var(--emerald-tint)]",
                label: "Up to 120 FPS",
              },
              {
                badge: (
                  <FilePlay
                    className="h-6 w-6 text-[var(--accent-text)]"
                    aria-hidden
                  />
                ),
                box: "bg-[var(--blue-tint)]",
                label: "MP4 / MKV Video",
              },
              {
                badge: (
                  <EighthNote
                    className="h-6 w-6 text-[var(--secondary-text)]"
                    aria-hidden
                  />
                ),
                box: "bg-[var(--orange-tint)]",
                label: "320 kbps Audio",
              },
            ].map((feature) => (
              <div
                key={feature.label}
                className="flex flex-col items-center text-center"
              >
                <div
                  className={`flex h-14 w-14 items-center justify-center rounded-2xl ${feature.box}`}
                >
                  {feature.badge}
                </div>
                <p className="mt-2 text-[11px] leading-tight font-bold text-[var(--text-soft)] lg:text-xs">
                  {feature.label}
                </p>
              </div>
            ))}
          </div>
        </div>
      </div>
      {historyJobs.length > 0 ? (
        <section aria-label="Downloads" className="mt-10 lg:mt-14">
          <h2 className="mb-3 text-lg font-black text-[var(--text)]">
            Downloads
          </h2>
          <ul className="space-y-2.5 lg:grid lg:grid-cols-2 lg:gap-3 lg:space-y-0 xl:grid-cols-3">
            {historyJobs.map((job) => (
              <DownloadHistoryRow
                key={job.id}
                job={job}
                onDelete={() => onDeleteJob(job.id)}
                onSave={() => onSaveJob(job)}
                saving={savingJobId === job.id}
                saved={savedJobIds.has(job.id)}
              />
            ))}
          </ul>
        </section>
      ) : null}
    </main>
  );
}
