// Options screen, shown after a link has been analysed: thumbnail and
// title (plus the playlist entry list), the This video / Whole playlist
// scope tabs, Video/Audio tabs, format + quality + frame-rate/bitrate
// chips with an estimated size on every chip, the big Download button,
// and the live download progress card.
//
// The size helpers (getVideoOptionSize / getAudioOptionSize /
// getAudioFormatSize) are computed in App.jsx because they depend on the
// analysis and, for playlists, on scaling one sampled video's size up to
// the whole playlist.

import {
  Download,
  EighthNote,
  ListVideo,
  LoaderCircle,
  Video,
} from "lucide-react";
import Chip from "../components/Chip";
import DownloadJobCard from "../components/DownloadJobCard";
import SectionLabel from "../components/SectionLabel";
import { formatDurationLabel } from "../lib/displayFormat";
import {
  getBitrateOptions,
  getBitrateQualityLabel,
  getResolutionLabel,
  pickDefaultOption,
} from "../lib/downloadOptions";

export default function OptionsScreen({
  analysis,
  selection,
  onSelectionChange,
  isPlaylist,
  playlistAnalysis,
  scope,
  onSwitchScope,
  analyzingPlaylist,
  analyzingVideoEntry,
  showPlaylistPaste,
  playlistLink,
  onPlaylistLinkChange,
  playlistError,
  onLoadPlaylistLink,
  capabilities,
  videoFormats,
  audioFormats,
  resolutions,
  frameRates,
  bitrates,
  getVideoOptionSize,
  getAudioOptionSize,
  getAudioFormatSize,
  selectedOptionSize,
  downloadSummary,
  canDownload,
  startingDownload,
  onDownloadClick,
  downloadError,
  activeJob,
  cancelling,
  onCancelJob,
  onSaveJob,
  savingJobId,
  savedJobIds,
  analysisMetaLine,
  durationBadge,
}) {
  const downloadKind = selection.kind;
  return (
    <main id="main-content" className="screen-transition">
      <div className="lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)] lg:items-start lg:gap-x-14 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] xl:gap-x-20 2xl:gap-x-24">
        <div className="min-w-0">
          <div className="relative overflow-hidden rounded-[24px] bg-[var(--violet-tint-strong)] ring-1 ring-[var(--border)]">
            {analysis.thumbnail ? (
              <img
                src={analysis.thumbnail}
                alt=""
                className="aspect-video w-full object-cover"
              />
            ) : (
              <div className="flex aspect-video w-full items-center justify-center bg-gradient-to-br from-[var(--violet-tint-strong)] to-[var(--pink-tint-strong)] text-[var(--accent-text)]">
                <Video className="h-14 w-14" aria-hidden />
              </div>
            )}
            {durationBadge ? (
              <span className="absolute right-3 bottom-3 rounded-md bg-black/80 px-1.5 py-0.5 text-xs font-bold text-white">
                {durationBadge}
              </span>
            ) : null}
          </div>
          <h1 className="mt-4 text-xl leading-snug font-extrabold text-[var(--text)] lg:text-2xl xl:text-3xl">
            {analysis.title}
          </h1>
          {analysisMetaLine ? (
            <p className="mt-1 text-sm font-medium text-[var(--dim)]">
              {analysisMetaLine}
            </p>
          ) : null}
          {analysis.isLive ? (
            <p className="mt-2 inline-block rounded-full bg-[var(--red-tint)] px-2.5 py-1 text-xs font-bold text-[var(--danger)]">
              Live stream
            </p>
          ) : null}
          {isPlaylist && analysis.entries.length > 0 ? (
            <div className="mt-4">
              <h2 className="mb-2 flex items-center gap-1.5 text-[15px] font-bold text-[var(--text)]">
                <ListVideo
                  className="h-5 w-5 text-[var(--accent-text)]"
                  aria-hidden
                />
                Playlist videos
              </h2>
              <ol className="max-h-72 space-y-1 overflow-y-auto rounded-3xl border border-[var(--border)] bg-[var(--surface)] p-2 shadow-sm">
                {analysis.entries.map((entry) => (
                  <li
                    key={entry.index}
                    className="flex items-center gap-3 rounded-2xl px-2.5 py-2"
                  >
                    <span className="w-6 shrink-0 text-center text-sm font-black text-[var(--dim-soft)]">
                      {entry.index}
                    </span>
                    <span className="min-w-0 flex-1 truncate text-sm font-semibold text-[var(--text)]">
                      {entry.title}
                    </span>
                    {entry.durationSeconds != null ? (
                      <span className="shrink-0 text-xs font-medium text-[var(--dim)]">
                        {formatDurationLabel(entry.durationSeconds)}
                      </span>
                    ) : null}
                  </li>
                ))}
              </ol>
              {analysis.entryCount != null &&
              analysis.entryCount > analysis.entries.length ? (
                <p className="mt-1.5 text-xs font-medium text-[var(--dim)]">
                  {"Showing "}
                  {analysis.entries.length}
                  {" of "}
                  {analysis.entryCount}
                  {" videos"}
                </p>
              ) : null}
            </div>
          ) : null}
        </div>
        <div className="mt-6 min-w-0 lg:mt-0">
          <div
            role="tablist"
            aria-label="Download scope"
            className="mb-4 grid grid-cols-2 gap-1.5 rounded-[20px] bg-[var(--track)] p-1.5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={scope === "video"}
              disabled={analyzingVideoEntry}
              onClick={() => onSwitchScope("video")}
              className={`flex min-h-12 items-center justify-center gap-2 rounded-2xl text-[15px] font-extrabold transition-colors disabled:opacity-60 ${scope === "video" ? "bg-[var(--surface)] text-[var(--text)] shadow-sm ring-1 ring-[var(--border)]" : "text-[var(--text-soft)] active:bg-[var(--tab-hover)]"}`}
            >
              {analyzingVideoEntry ? (
                <LoaderCircle className="h-5 w-5 animate-spin" aria-hidden />
              ) : (
                <Video className="h-5 w-5" aria-hidden />
              )}
              This video
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={scope === "playlist"}
              disabled={analyzingPlaylist}
              onClick={() => onSwitchScope("playlist")}
              className={`flex min-h-12 items-center justify-center gap-2 rounded-2xl text-[15px] font-extrabold transition-colors disabled:opacity-60 ${scope === "playlist" ? "bg-[var(--surface)] text-[var(--text)] shadow-sm ring-1 ring-[var(--border)]" : "text-[var(--text-soft)] active:bg-[var(--tab-hover)]"}`}
            >
              {analyzingPlaylist ? (
                <LoaderCircle className="h-5 w-5 animate-spin" aria-hidden />
              ) : (
                <ListVideo className="h-5 w-5" aria-hidden />
              )}
              Whole playlist
              {playlistAnalysis?.entryCount != null
                ? ` (${playlistAnalysis.entryCount})`
                : ""}
            </button>
          </div>
          {showPlaylistPaste && scope === "video" ? (
            <form
              onSubmit={onLoadPlaylistLink}
              noValidate
              className="mb-4 rounded-3xl border border-[var(--border)] bg-[var(--surface)] p-4 shadow-sm"
            >
              <p className="text-sm font-bold text-[var(--text)]">
                This link has no playlist in it.
              </p>
              <p className="mt-1 text-[13px] font-medium text-[var(--dim)]">
                Paste the playlist link (the one with list= in it) to download
                the whole playlist.
              </p>
              <div className="mt-3 flex items-center gap-2.5 rounded-2xl bg-[var(--surface-alt)] px-4 ring-1 ring-[var(--border)] focus-within:ring-2 focus-within:ring-[var(--accent)]">
                <label htmlFor="playlist-link-input" className="sr-only">
                  Playlist link
                </label>
                <ListVideo
                  className="h-5 w-5 shrink-0 text-[var(--dim)]"
                  aria-hidden
                />
                <input
                  id="playlist-link-input"
                  type="text"
                  inputMode="url"
                  autoComplete="off"
                  autoCapitalize="off"
                  spellCheck={false}
                  placeholder="Paste the playlist link..."
                  value={playlistLink}
                  onChange={(event) => onPlaylistLinkChange(event.target.value)}
                  className="min-h-12 min-w-0 flex-1 bg-transparent text-base font-medium text-[var(--text)] outline-none placeholder:text-[var(--dim-soft)]"
                />
              </div>
              {playlistError ? (
                <p
                  role="alert"
                  className="mt-2 text-sm font-medium text-[var(--danger)]"
                >
                  {playlistError}
                </p>
              ) : null}
              <button
                type="submit"
                disabled={analyzingPlaylist}
                className="video-download-button mt-3 flex min-h-12 w-full items-center justify-center gap-2 rounded-2xl text-base font-extrabold text-[var(--on-accent)]"
              >
                {analyzingPlaylist ? (
                  <>
                    <LoaderCircle
                      className="h-5 w-5 animate-spin"
                      aria-hidden
                    />
                    Loading playlist…
                  </>
                ) : (
                  <>
                    <ListVideo className="h-5 w-5" aria-hidden />
                    Load whole playlist
                  </>
                )}
              </button>
            </form>
          ) : null}
          <div
            role="tablist"
            aria-label="Download type"
            className="grid grid-cols-2 gap-1.5 rounded-[20px] bg-[var(--track)] p-1.5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={downloadKind === "video"}
              onClick={() =>
                onSelectionChange({
                  ...selection,
                  kind: "video",
                })
              }
              className={`flex min-h-12 items-center justify-center gap-2 rounded-2xl text-base font-extrabold transition-colors ${downloadKind === "video" ? "video-download-button text-[var(--on-accent)]" : "text-[var(--text-soft)] active:bg-[var(--tab-hover)]"}`}
            >
              <Video className="h-5 w-5" aria-hidden />
              {" Video"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={downloadKind === "audio"}
              onClick={() =>
                onSelectionChange({
                  ...selection,
                  kind: "audio",
                })
              }
              className={`flex min-h-12 items-center justify-center gap-2 rounded-2xl text-base font-extrabold transition-colors ${downloadKind === "audio" ? "audio-download-button text-[var(--on-accent)]" : "text-[var(--text-soft)] active:bg-[var(--tab-hover)]"}`}
            >
              <EighthNote className="h-5 w-5" aria-hidden />
              {" Audio"}
            </button>
          </div>
          {!capabilities ? (
            <p
              role="alert"
              className="mt-5 rounded-2xl bg-[var(--red-tint)] px-4 py-3 text-sm font-medium text-[var(--danger)] ring-1 ring-[var(--red-border)]"
            >
              {analysis.formatsError ??
                "No download options are available for this video."}
            </p>
          ) : downloadKind === "video" ? (
            <div className="mt-6 space-y-6">
              <div>
                <SectionLabel>Format</SectionLabel>
                <div
                  className={`grid gap-2.5 ${videoFormats.length >= 3 ? "grid-cols-3" : "grid-cols-2"}`}
                >
                  {videoFormats.map((format) => (
                    <Chip
                      key={format}
                      accessibleLabel={`Video format ${format.toUpperCase()}`}
                      tone="video"
                      selected={selection.videoFormat === format}
                      onClick={() =>
                        onSelectionChange({
                          ...selection,
                          videoFormat: format,
                        })
                      }
                    >
                      <span className="block font-bold uppercase">
                        {format}
                      </span>
                      {getVideoOptionSize(
                        format,
                        selection.resolution,
                        selection.fps,
                      ) ? (
                        <span
                          className={`block text-xs font-bold ${selection.videoFormat === format ? "text-[var(--violet-on-tint)]" : "text-[var(--dim)]"}`}
                        >
                          {getVideoOptionSize(
                            format,
                            selection.resolution,
                            selection.fps,
                          )}
                        </span>
                      ) : null}
                    </Chip>
                  ))}
                </div>
              </div>
              <div>
                <SectionLabel>Quality</SectionLabel>
                <div className="grid grid-cols-3 gap-2.5 sm:grid-cols-4 xl:grid-cols-4 2xl:grid-cols-5">
                  {resolutions.map((height) => {
                    const resolution = getResolutionLabel(height);
                    return (
                      <Chip
                        key={height}
                        accessibleLabel={`Quality ${resolution.main}${resolution.sub ? ` ${resolution.sub}` : ""}`}
                        tone="video"
                        selected={selection.resolution === height}
                        onClick={() =>
                          onSelectionChange({
                            ...selection,
                            resolution: height,
                          })
                        }
                      >
                        <span className="block font-bold">
                          {resolution.main}
                        </span>
                        {resolution.sub ? (
                          <span
                            className={`block text-[11px] font-semibold ${selection.resolution === height ? "text-[var(--violet-sub)]" : "text-[var(--dim-soft)]"}`}
                          >
                            {resolution.sub}
                          </span>
                        ) : null}
                        {getVideoOptionSize(
                          selection.videoFormat,
                          height,
                          selection.fps,
                        ) ? (
                          <span
                            className={`block text-xs font-extrabold ${selection.resolution === height ? "text-[var(--violet-on-tint)]" : "text-[var(--dim)]"}`}
                          >
                            {getVideoOptionSize(
                              selection.videoFormat,
                              height,
                              selection.fps,
                            )}
                          </span>
                        ) : null}
                      </Chip>
                    );
                  })}
                </div>
              </div>
              {frameRates.length > 0 ? (
                <div>
                  <SectionLabel>Frame rate</SectionLabel>
                  <div className="grid grid-cols-4 gap-2.5">
                    {frameRates.map((fps) => (
                      <Chip
                        key={fps}
                        accessibleLabel={`Frame rate ${fps} fps`}
                        tone="video"
                        selected={selection.fps === fps}
                        onClick={() =>
                          onSelectionChange({
                            ...selection,
                            fps,
                          })
                        }
                      >
                        <span className="block font-bold">
                          {fps}
                          {" fps"}
                        </span>
                        {getVideoOptionSize(
                          selection.videoFormat,
                          selection.resolution,
                          fps,
                        ) ? (
                          <span
                            className={`block text-xs font-extrabold ${selection.fps === fps ? "text-[var(--violet-on-tint)]" : "text-[var(--dim)]"}`}
                          >
                            {getVideoOptionSize(
                              selection.videoFormat,
                              selection.resolution,
                              fps,
                            )}
                          </span>
                        ) : null}
                      </Chip>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="mt-6 space-y-6">
              <div>
                <SectionLabel>Format</SectionLabel>
                <div className="grid grid-cols-3 gap-2.5">
                  {audioFormats.map((format) => (
                    <Chip
                      key={format}
                      accessibleLabel={`Audio format ${format.toUpperCase()}`}
                      tone="audio"
                      selected={selection.audioFormat === format}
                      onClick={() =>
                        onSelectionChange({
                          ...selection,
                          audioFormat: format,
                          bitrate: pickDefaultOption(
                            getBitrateOptions(capabilities, format),
                            selection.bitrate,
                          ),
                        })
                      }
                    >
                      <span className="block font-bold uppercase">
                        {format}
                      </span>
                      {getAudioFormatSize(format) ? (
                        <span
                          className={`block text-xs font-bold ${selection.audioFormat === format ? "text-[var(--pink-on-tint)]" : "text-[var(--dim)]"}`}
                        >
                          {getAudioFormatSize(format)}
                        </span>
                      ) : null}
                    </Chip>
                  ))}
                </div>
              </div>
              <div>
                <SectionLabel>Quality</SectionLabel>
                {selection.audioFormat === "flac" ? (
                  <p className="rounded-2xl bg-[var(--pink-tint)] px-4 py-3.5 text-sm font-bold text-[var(--pink-on-tint)] ring-1 ring-[var(--pink-border)]">
                    Lossless — full source quality, larger file.
                    {selectedOptionSize ? ` ${selectedOptionSize}` : ""}
                  </p>
                ) : (
                  <div className="grid grid-cols-4 gap-2.5">
                    {bitrates.map((bitrate) => {
                      const qualityLabel = getBitrateQualityLabel(bitrate);
                      return (
                        <Chip
                          key={bitrate}
                          accessibleLabel={`Quality ${bitrate} kbps${qualityLabel ? ` ${qualityLabel}` : ""}`}
                          tone="audio"
                          selected={selection.bitrate === bitrate}
                          onClick={() =>
                            onSelectionChange({
                              ...selection,
                              bitrate,
                            })
                          }
                        >
                          <span className="block text-sm font-bold">
                            {bitrate}
                            {" kbps"}
                          </span>
                          {qualityLabel ? (
                            <span
                              className={`block text-[10px] leading-tight font-semibold ${selection.bitrate === bitrate ? "text-[var(--pink-sub)]" : "text-[var(--dim-soft)]"}`}
                            >
                              {qualityLabel}
                            </span>
                          ) : null}
                          {getAudioOptionSize(
                            selection.audioFormat,
                            bitrate,
                          ) ? (
                            <span
                              className={`block text-xs font-extrabold ${selection.bitrate === bitrate ? "text-[var(--pink-on-tint)]" : "text-[var(--dim)]"}`}
                            >
                              {getAudioOptionSize(
                                selection.audioFormat,
                                bitrate,
                              )}
                            </span>
                          ) : null}
                        </Chip>
                      );
                    })}
                  </div>
                )}
              </div>
              <div className="flex items-center gap-3.5 rounded-3xl bg-[var(--pink-tint)] p-4 ring-1 ring-[var(--pink-border)]">
                <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-[var(--pink-tint-strong)] text-[var(--pink-sub)]">
                  <EighthNote className="h-6 w-6" aria-hidden />
                </div>
                <div className="min-w-0 flex-1">
                  <p className="font-bold text-[var(--text)]">
                    Convert video to audio
                  </p>
                  <p className="text-[13px] font-medium text-[var(--dim)]">
                    Extract high quality audio from video
                  </p>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={selection.convert}
                  aria-label="Convert video to audio"
                  onClick={() =>
                    onSelectionChange({
                      ...selection,
                      convert: !selection.convert,
                    })
                  }
                  className={`relative h-8 w-14 shrink-0 rounded-full transition-colors ${selection.convert ? "audio-gradient" : "bg-[var(--switch-off)]"}`}
                >
                  <span
                    className={`absolute top-1 h-6 w-6 rounded-full bg-white shadow transition-all ${selection.convert ? "left-7" : "left-1"}`}
                  />
                </button>
              </div>
            </div>
          )}
          {downloadError ? (
            <p
              role="alert"
              className="mt-4 text-sm font-medium text-[var(--danger)]"
            >
              {downloadError}
            </p>
          ) : null}
          <button
            type="button"
            onClick={onDownloadClick}
            disabled={!canDownload || startingDownload}
            className={`mt-6 flex w-full items-center justify-center gap-3 rounded-[20px] px-5 py-4 text-[var(--on-accent)] ${downloadKind === "audio" ? "audio-download-button" : "video-download-button"}`}
          >
            {startingDownload ? (
              <LoaderCircle className="h-7 w-7 animate-spin" aria-hidden />
            ) : (
              <Download className="h-7 w-7" strokeWidth={2.5} aria-hidden />
            )}
            <span className="text-left">
              <span className="block text-lg leading-tight font-extrabold">
                {startingDownload
                  ? "Starting…"
                  : isPlaylist
                    ? downloadKind === "audio"
                      ? "Download Playlist Audio"
                      : "Download Whole Playlist"
                    : downloadKind === "audio"
                      ? "Download Audio"
                      : "Download Video"}
              </span>
              {downloadSummary ? (
                <span className="block text-[15px] font-bold text-[var(--on-accent)] opacity-90">
                  {downloadSummary}
                </span>
              ) : null}
            </span>
          </button>
          {activeJob ? (
            <div className="mt-5">
              <DownloadJobCard
                job={activeJob}
                cancelling={cancelling}
                onCancel={() => onCancelJob(activeJob.id)}
                onSave={() => onSaveJob(activeJob)}
                saving={savingJobId === activeJob.id}
                saved={savedJobIds.has(activeJob.id)}
                saveLabel=""
              />
            </div>
          ) : null}
        </div>
      </div>
    </main>
  );
}
