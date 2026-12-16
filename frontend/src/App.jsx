// TubeMaxx — download YouTube videos and audio in the format you choose.
//
// This file is the brain of the app: it owns all state (current screen,
// pasted link, analysis result, chosen options, download jobs, theme) and
// every handler. The screens and components under ./screens and
// ./components only render what they are given and call these handlers.
//
// Flow: paste a link on HomeScreen -> analyzeSubmittedLink asks the backend
// what formats exist -> OptionsScreen lets the user pick format/quality ->
// handleDownloadClick starts a backend job -> we poll the job every 1.2s
// until it finishes -> Save downloads the finished file to the device.

import { useEffect, useMemo, useRef, useState } from "react";
import { WifiOff, X } from "lucide-react";
import { downloadBlob } from "./api/client";
import FaqSection from "./components/FaqSection.jsx";
import Footer from "./components/Footer.jsx";
import Header from "./components/Header.jsx";
import {
  formatDurationLabel,
  formatFileSizeLabel,
  formatUploadAgeLabel,
  formatViewCountLabel,
} from "./lib/displayFormat";
import {
  AUDIO_CONTAINER_ORDER,
  VIDEO_CONTAINER_ORDER,
  createInitialSelection,
  getBitrateOptions,
  getResolutionLabel,
  isSupportedContainer,
  sortContainersByPreference,
} from "./lib/downloadOptions";
import { TERMINAL_JOB_STATUSES, mergeJobSnapshot } from "./lib/jobStatus";
import {
  analyzeLink,
  cancelJobById,
  getHealthStatus,
  refreshJob,
  startDownloadJob,
} from "./lib/mediaApi";
import { THEMES, loadSavedTheme } from "./lib/themes";
import HomeScreen from "./screens/HomeScreen.jsx";
import OptionsScreen from "./screens/OptionsScreen.jsx";
import SettingsScreen from "./screens/SettingsScreen.jsx";
import ChangelogScreen from "./screens/ChangelogScreen.jsx";

export function App() {
  // Which screen is showing: "home", "options" or "settings".
  const [screen, setScreen] = useState("home");
  const [screenBeforeSettings, setScreenBeforeSettings] = useState("home");
  const [url, setUrl] = useState("");
  const [urlError, setUrlError] = useState(null);
  const [homeMode, setHomeMode] = useState("video");
  // Analysis results from the backend. Both are kept so the user can flip
  // between "This video" and "Whole playlist" without re-analysing.
  const [videoAnalysis, setVideoAnalysis] = useState(null);
  const [playlistAnalysis, setPlaylistAnalysis] = useState(null);
  const [scope, setScope] = useState("video");
  const [showPlaylistPaste, setShowPlaylistPaste] = useState(false);
  const [playlistLink, setPlaylistLink] = useState("");
  const [playlistError, setPlaylistError] = useState(null);
  // The user's chosen format/quality on the options screen (see
  // createInitialSelection in lib/downloadOptions.js for the shape).
  const [selection, setSelection] = useState(null);
  const [downloadError, setDownloadError] = useState(null);
  // The download job currently shown on the options screen, plus the
  // session history list shown on the home screen.
  const [activeJob, setActiveJob] = useState(null);
  const [historyJobs, setHistoryJobs] = useState([]);
  const [theme, setTheme] = useState(loadSavedTheme);
  const [saveNotice, setSaveNotice] = useState(null);
  const [savingJobId, setSavingJobId] = useState(null);
  const [savedJobIds, setSavedJobIds] = useState(() => new Set());
  const saveNoticeTimerRef = useRef(null);
  const [healthState, setHealthState] = useState(() => {
    const backendError =
      typeof window !== "undefined" ? window.__TUBEMAXX_BACKEND_ERROR__ : null;
    return backendError
      ? {
          online: false,
          ytdlpVersion: null,
          ffmpegVersion: null,
          error: `TubeMaxx backend could not start. ${backendError}`,
        }
      : null;
  });
  const [analyzing, setAnalyzing] = useState(false);
  const [analyzingPlaylist, setAnalyzingPlaylist] = useState(false);
  const [analyzingVideoEntry, setAnalyzingVideoEntry] = useState(false);
  const [startingDownload, setStartingDownload] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const linkInputRef = useRef(null);
  const activeJobRef = useRef(null);
  useEffect(() => {
    activeJobRef.current = activeJob;
  });
  // Poll backend health every 30s so the offline banner stays honest.
  useEffect(() => {
    let cancelled = false;
    async function checkBackendHealth() {
      const status = await getHealthStatus();
      if (!cancelled) setHealthState(status);
    }
    checkBackendHealth();
    const intervalId = window.setInterval(checkBackendHealth, 30000);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
    };
  }, []);
  // Poll the active download job every 1.2s until it reaches a terminal
  // state. mergeJobSnapshot stops a stale poll from flipping a finished
  // job back to "Downloading…" (see lib/jobStatus.js).
  useEffect(() => {
    if (!activeJob || TERMINAL_JOB_STATUSES.has(activeJob.status)) return;
    const intervalId = window.setInterval(async () => {
      try {
        const next = await refreshJob(activeJob.id, activeJob.meta ?? {});
        setActiveJob((current) => mergeJobSnapshot(current, next));
        setHistoryJobs((prev) =>
          prev.map((job) =>
            job.id === next.id ? mergeJobSnapshot(job, next) : job,
          ),
        );
      } catch {
        /* ignore */
      }
    }, 1200);
    return () => window.clearInterval(intervalId);
    // Only restart polling when the job or its status changes — depending
    // on the whole activeJob object would reset the interval every poll.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeJob?.id, activeJob?.status]);
  // Apply the chosen theme: themes.css keys all colours off data-theme.
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);
  useEffect(
    () => () => {
      if (saveNoticeTimerRef.current != null)
        window.clearTimeout(saveNoticeTimerRef.current);
    },
    [],
  );
  function goToScreen(nextScreen) {
    if (nextScreen !== "options" && saveNotice != null) {
      if (saveNoticeTimerRef.current != null) {
        window.clearTimeout(saveNoticeTimerRef.current);
        saveNoticeTimerRef.current = null;
      }
      setSaveNotice(null);
    }
    setScreen(nextScreen);
  }
  const currentTheme =
    THEMES.find((option) => option.id === theme) ?? THEMES[0];
  function selectTheme(nextThemeId) {
    setTheme(nextThemeId);
    try {
      localStorage.setItem("tubemaxx-theme", nextThemeId);
    } catch {
      /* ignore */
    }
  }
  function toggleTheme() {
    selectTheme(currentTheme.pair);
  }
  function openSettings() {
    if (screen !== "settings") setScreenBeforeSettings(screen);
    goToScreen("settings");
    window.scrollTo({
      top: 0,
    });
  }
  function openChangelog() {
    goToScreen("changelog");
    window.scrollTo({ top: 0 });
  }
  function openFaq() {
    goToScreen("home");
    // Wait for the home screen to render, then scroll to the FAQ section.
    // Instant scroll when the user prefers reduced motion.
    window.setTimeout(() => {
      document.getElementById("faq")?.scrollIntoView({
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
          ? "auto"
          : "smooth",
        block: "start",
      });
    }, 60);
  }
  // Save a finished job: fetch the file from the backend as a blob, then
  // trigger a normal browser download so it lands in Downloads. The
  // "Saved" state + notice stop the button being clicked twice.
  async function saveJobToDownloads(job) {
    if (!job.saveUrl || savingJobId != null || savedJobIds.has(job.id)) return;
    const fileName = (job.fileName ?? `${job.title}.${job.container}`).replace(
      /[\\/:*?"<>|]/g,
      "_",
    );
    if (saveNoticeTimerRef.current != null) {
      window.clearTimeout(saveNoticeTimerRef.current);
      saveNoticeTimerRef.current = null;
    }
    setSaveNotice(null);
    setSavingJobId(job.id);
    try {
      const { blob, fileName: resolvedName } = await downloadBlob(
        job.saveUrl,
        fileName,
      );
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = resolvedName || fileName;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 5000);
      const savedName = resolvedName || fileName;
      const folderName = "Downloads";
      setSavedJobIds((prev) => {
        const next = new Set(prev);
        next.add(job.id);
        return next;
      });
      setSaveNotice({
        kind: "success",
        text: `Saved “${savedName}” to ${folderName}.`,
      });
      saveNoticeTimerRef.current = window.setTimeout(() => {
        setSaveNotice(null);
        saveNoticeTimerRef.current = null;
      }, 6000);
    } catch {
      setSaveNotice({
        kind: "error",
        text: "The file could not be saved. Try again.",
      });
    } finally {
      setSavingJobId(null);
    }
  }
  // Analyse the link submitted from the home screen. The backend decides
  // whether it is a single video or a playlist; we jump to options either
  // way with a sensible default selection.
  async function analyzeSubmittedLink(link, mode) {
    setAnalyzing(true);
    try {
      const data = await analyzeLink(link, mode);
      if (data.kind === "playlist") {
        setPlaylistAnalysis(data);
        setVideoAnalysis(null);
        setScope("playlist");
      } else {
        setVideoAnalysis(data);
        setPlaylistAnalysis(null);
        setScope("video");
      }
      setSelection(createInitialSelection(data.capabilities));
      setActiveJob(null);
      setDownloadError(null);
      setShowPlaylistPaste(false);
      setPlaylistLink("");
      setPlaylistError(null);
      setScreen("options");
      window.scrollTo({
        top: 0,
      });
    } catch (error) {
      setUrlError(
        error instanceof Error ? error.message : "Could not analyze that link.",
      );
    } finally {
      setAnalyzing(false);
    }
  }
  async function analyzePlaylistLink(link) {
    setAnalyzingPlaylist(true);
    try {
      const data = await analyzeLink(link, "playlist");
      setPlaylistAnalysis(data);
      setScope("playlist");
      setSelection((prev) => ({
        ...createInitialSelection(data.capabilities),
        kind: prev?.kind ?? "video",
      }));
      setActiveJob(null);
      setDownloadError(null);
      setShowPlaylistPaste(false);
      setPlaylistLink("");
      setPlaylistError(null);
    } catch (error) {
      setPlaylistError(
        error instanceof Error
          ? error.message
          : "Could not load that playlist.",
      );
      setShowPlaylistPaste(true);
    } finally {
      setAnalyzingPlaylist(false);
    }
  }
  async function analyzeSingleVideo(link) {
    setAnalyzingVideoEntry(true);
    try {
      const data = await analyzeLink(link, "video");
      setVideoAnalysis(data);
      setScope("video");
      setSelection((prev) => ({
        ...createInitialSelection(data.capabilities),
        kind: prev?.kind ?? "video",
      }));
      setActiveJob(null);
      setDownloadError(null);
    } catch (error) {
      setDownloadError(
        error instanceof Error ? error.message : "Could not load that video.",
      );
    } finally {
      setAnalyzingVideoEntry(false);
    }
  }
  async function startDownload(args) {
    setStartingDownload(true);
    try {
      const job = await startDownloadJob(args);
      setActiveJob(job);
      setHistoryJobs((prev) => [
        job,
        ...prev.filter((entry) => entry.id !== job.id),
      ]);
      setDownloadError(null);
    } catch (error) {
      setDownloadError(
        error instanceof Error
          ? error.message
          : "Could not start the download.",
      );
    } finally {
      setStartingDownload(false);
    }
  }
  async function cancelDownloadJob(id) {
    setCancelling(true);
    try {
      const job = activeJobRef.current;
      const next = await cancelJobById(id, job?.meta ?? {});
      setActiveJob((current) => mergeJobSnapshot(current, next));
      setHistoryJobs((prev) =>
        prev.map((entry) =>
          entry.id === next.id ? mergeJobSnapshot(entry, next) : entry,
        ),
      );
    } catch (error) {
      setDownloadError(
        error instanceof Error
          ? error.message
          : "Could not cancel the download.",
      );
    } finally {
      setCancelling(false);
    }
  }
  function deleteHistoryJob(id) {
    setHistoryJobs((prev) => prev.filter((entry) => entry.id !== id));
    if (activeJobRef.current?.id === id) setActiveJob(null);
  }
  function handleLinkSubmit(event) {
    event.preventDefault();
    const link = url.trim();
    if (!link) {
      setUrlError(
        homeMode === "playlist"
          ? "Paste a playlist link first."
          : "Paste a video link first.",
      );
      linkInputRef.current?.focus();
      return;
    }
    setUrlError(null);
    analyzeSubmittedLink(link, homeMode);
  }
  async function pasteFromClipboard() {
    try {
      const text = await navigator.clipboard.readText();
      if (text.trim()) {
        setUrl(text.trim());
        setUrlError(null);
        return;
      }
    } catch {
      /* ignore */
    }
    linkInputRef.current?.focus();
  }
  // Flip between "This video" and "Whole playlist" on the options screen,
  // analysing whichever side we do not have yet (or asking for a playlist
  // link when the video link has no playlist in it).
  function switchDownloadScope(next) {
    if (next === scope) return;
    setDownloadError(null);
    setPlaylistError(null);
    if (next === "video") {
      if (videoAnalysis) {
        setScope("video");
        setSelection((prev) => ({
          ...createInitialSelection(videoAnalysis.capabilities),
          kind: prev?.kind ?? "video",
        }));
      } else {
        const firstEntryUrl = playlistAnalysis?.entries[0]?.url;
        if (firstEntryUrl) analyzeSingleVideo(firstEntryUrl);
      }
      return;
    }
    if (playlistAnalysis) {
      setScope("playlist");
      setSelection((prev) => ({
        ...createInitialSelection(playlistAnalysis.capabilities),
        kind: prev?.kind ?? "video",
      }));
    } else if (videoAnalysis?.playlistUrl) {
      analyzePlaylistLink(videoAnalysis.playlistUrl);
    } else {
      setShowPlaylistPaste(true);
    }
  }
  function handlePlaylistLinkSubmit(event) {
    event.preventDefault();
    const link = playlistLink.trim();
    if (!link) {
      setPlaylistError("Paste the playlist link first.");
      return;
    }
    setPlaylistError(null);
    analyzePlaylistLink(link);
  }
  const analysis =
    scope === "playlist"
      ? (playlistAnalysis ?? videoAnalysis)
      : (videoAnalysis ?? playlistAnalysis);
  const isPlaylist = scope === "playlist" && analysis?.kind === "playlist";
  const capabilities = analysis?.capabilities ?? null;
  const videoFormats = useMemo(
    () =>
      capabilities
        ? sortContainersByPreference(
            capabilities.videoContainers,
            VIDEO_CONTAINER_ORDER,
          )
        : [],
    [capabilities],
  );
  const audioFormats = useMemo(
    () =>
      capabilities
        ? sortContainersByPreference(
            capabilities.audioContainers,
            AUDIO_CONTAINER_ORDER,
          )
        : [],
    [capabilities],
  );
  const resolutions = useMemo(
    () =>
      capabilities ? [...capabilities.resolutions].sort((a, b) => b - a) : [],
    [capabilities],
  );
  const frameRates = useMemo(
    () =>
      capabilities ? [...capabilities.frameRates].sort((a, b) => b - a) : [],
    [capabilities],
  );
  const bitrates = useMemo(
    () =>
      capabilities && selection
        ? getBitrateOptions(capabilities, selection.audioFormat)
        : [],
    [capabilities, selection],
  );
  // Playlist size estimates: the backend samples one video, so chip sizes
  // are scaled up by total/sample duration (or by entry count) to show an
  // approximate whole-playlist size.
  const sizeScale =
    isPlaylist && analysis
      ? analysis.totalDurationSeconds != null &&
        analysis.sampleDurationSeconds != null &&
        analysis.sampleDurationSeconds > 0
        ? analysis.totalDurationSeconds / analysis.sampleDurationSeconds
        : (analysis.entryCount ?? 1)
      : 1;
  function formatScaledSize(bytes) {
    if (bytes == null) return null;
    const formatted = formatFileSizeLabel(Math.round(bytes * sizeScale));
    return formatted ? `~${formatted}` : null;
  }
  function getVideoOptionSize(container, height, fps) {
    if (!analysis || height == null) return null;
    const exact = analysis.sizes.video.find(
      (s) => s.container === container && s.height === height && s.fps === fps,
    );
    const fallback = analysis.sizes.video.find(
      (s) => s.container === container && s.height === height,
    );
    return formatScaledSize((exact ?? fallback)?.bytes);
  }
  function getAudioOptionSize(format, bitrate) {
    if (!analysis) return null;
    if (format === "flac") return formatScaledSize(analysis.sizes.flacBytes);
    if (bitrate == null) return null;
    return formatScaledSize(
      analysis.sizes.audio.find((s) => s.bitrate === bitrate)?.bytes,
    );
  }
  const selectedOptionSize =
    selection == null
      ? null
      : selection.kind === "video"
        ? getVideoOptionSize(
            selection.videoFormat,
            selection.resolution,
            selection.fps,
          )
        : getAudioOptionSize(selection.audioFormat, selection.bitrate);
  function getAudioFormatSize(format) {
    if (!capabilities || !selection) return null;
    if (format === "flac") return getAudioOptionSize("flac", null);
    const options = getBitrateOptions(capabilities, format);
    const bitrate =
      selection.bitrate != null && options.includes(selection.bitrate)
        ? selection.bitrate
        : (options[0] ?? null);
    return getAudioOptionSize(format, bitrate);
  }
  const downloadKind = selection?.kind ?? "video";
  const canDownload =
    analysis != null &&
    selection != null &&
    (downloadKind === "video"
      ? isSupportedContainer(selection.videoFormat) &&
        selection.resolution != null
      : isSupportedContainer(selection.audioFormat) &&
        (selection.audioFormat === "flac" || selection.bitrate != null));
  const downloadSummary =
    selection == null
      ? ""
      : [
          ...(downloadKind === "video"
            ? [
                selection.videoFormat?.toUpperCase(),
                selection.resolution != null
                  ? getResolutionLabel(selection.resolution).short
                  : null,
                selection.fps != null ? `${selection.fps} fps` : null,
              ]
            : [
                selection.audioFormat?.toUpperCase(),
                selection.audioFormat === "flac"
                  ? "Lossless"
                  : selection.bitrate != null
                    ? `${selection.bitrate} kbps`
                    : null,
              ]),
          isPlaylist && analysis?.entryCount != null
            ? `${analysis.entryCount} videos`
            : null,
          selectedOptionSize,
        ]
          .filter(Boolean)
          .join(" • ");
  // Start the download job on the backend with the chosen options. The
  // job then appears in the progress card and the home history list.
  function handleDownloadClick() {
    if (!analysis || !selection || !canDownload) return;
    setDownloadError(null);
    const qualityLabel =
      downloadKind === "video"
        ? `${selection.resolution ?? ""}p${selection.fps != null && selection.fps > 30 ? ` · ${selection.fps} fps` : ""}`
        : selection.audioFormat === "flac"
          ? "Lossless"
          : `${selection.bitrate ?? ""} kbps`;
    startDownload({
      url: analysis.url,
      mode: isPlaylist ? "playlist" : "video",
      kind: downloadKind,
      container:
        downloadKind === "video"
          ? selection.videoFormat
          : selection.audioFormat,
      maxHeight:
        downloadKind === "video" && selection.resolution != null
          ? Math.min(4320, Math.max(144, selection.resolution))
          : null,
      maxFps:
        downloadKind === "video" && selection.fps != null
          ? Math.min(120, Math.max(1, selection.fps))
          : null,
      audioBitrate:
        downloadKind === "audio" && selection.audioFormat !== "flac"
          ? selection.bitrate
          : null,
      convert: selection.convert,
      title: analysis.title.slice(0, 500),
      thumbnail:
        analysis.thumbnail && analysis.thumbnail.length <= 2048
          ? analysis.thumbnail
          : null,
      qualityLabel,
    });
  }
  const backendOffline = healthState != null && !healthState.online;
  const analysisMetaLine = analysis
    ? isPlaylist
      ? [
          analysis.channel,
          analysis.entryCount != null ? `${analysis.entryCount} videos` : null,
          analysis.totalDurationSeconds != null
            ? `${formatDurationLabel(analysis.totalDurationSeconds)} total`
            : null,
        ]
          .filter(Boolean)
          .join(" • ")
      : [
          analysis.channel,
          formatViewCountLabel(analysis.viewCount),
          formatUploadAgeLabel(analysis.uploadDate),
        ]
          .filter(Boolean)
          .join(" • ")
    : "";
  const durationBadge = isPlaylist
    ? analysis?.entryCount != null
      ? `${analysis.entryCount} videos`
      : null
    : formatDurationLabel(analysis?.durationSeconds ?? null);

  // Handlers passed down to the screens. They live here because all state
  // lives in App; the screens only render and call these.
  function handleHomeModeChange(mode) {
    setHomeMode(mode);
    setUrlError(null);
  }
  function handleUrlChange(value) {
    setUrl(value);
    if (urlError) setUrlError(null);
  }
  function handleClearLink() {
    setUrl("");
    setUrlError(null);
    linkInputRef.current?.focus();
  }
  function handlePlaylistLinkChange(value) {
    setPlaylistLink(value);
    if (playlistError) setPlaylistError(null);
  }

  return (
    <div className="min-h-dvh bg-[var(--bg)] transition-colors duration-300">
      <div className="mx-auto w-full max-w-md px-5 sm:max-w-2xl lg:max-w-[1440px] lg:px-10 xl:max-w-[1680px] xl:px-14 2xl:max-w-[1920px] 2xl:px-20">
        <a
          href="#main-content"
          className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:rounded-full focus:bg-[var(--surface)] focus:px-4 focus:py-2 focus:font-bold focus:text-[var(--text)] focus:ring-2 focus:ring-[var(--accent)]"
        >
          Skip to main content
        </a>
        <Header
          onBack={
            screen === "options"
              ? () => goToScreen("home")
              : screen === "settings"
                ? () => goToScreen(screenBeforeSettings)
                : screen === "changelog"
                  ? () => goToScreen("home")
                : null
          }
          isDarkTheme={currentTheme.mode === "dark"}
          onToggleTheme={toggleTheme}
          onOpenSettings={openSettings}
          onOpenFaq={openFaq}
          onOpenChangelog={openChangelog}
        />
        {saveNotice ? (
          <div
            role={saveNotice.kind === "error" ? "alert" : "status"}
            className={`mb-4 flex items-start gap-2.5 rounded-2xl px-4 py-3 text-sm font-medium ring-1 ${saveNotice.kind === "error" ? "bg-[var(--red-tint)] text-[var(--danger)] ring-[var(--red-border)]" : saveNotice.kind === "success" ? "bg-[var(--emerald-tint)] text-[var(--success)] ring-[var(--border)]" : "bg-[var(--violet-tint)] text-[var(--text-soft)] ring-[var(--border)]"}`}
          >
            <p className="min-w-0 flex-1">{saveNotice.text}</p>
            <button
              type="button"
              aria-label="Dismiss message"
              onClick={() => setSaveNotice(null)}
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full active:bg-[var(--violet-tint-strong)]"
            >
              <X className="h-4 w-4" strokeWidth={2.5} aria-hidden />
            </button>
          </div>
        ) : null}
        {backendOffline ? (
          <div
            role="status"
            className="mb-4 flex items-start gap-2.5 rounded-2xl bg-[var(--amber-tint)] px-4 py-3 text-sm font-medium text-[var(--amber-text)] ring-1 ring-[var(--amber-border)]"
          >
            <WifiOff className="mt-0.5 h-5 w-5 shrink-0" aria-hidden />
            <p>{healthState?.error ?? "Download backend is offline."}</p>
          </div>
        ) : null}
        {screen === "changelog" ? (
          <ChangelogScreen />
        ) : screen === "settings" ? (
          <SettingsScreen selectedThemeId={theme} onSelectTheme={selectTheme} />
        ) : screen === "home" ? (
          <HomeScreen
            homeMode={homeMode}
            onHomeModeChange={handleHomeModeChange}
            url={url}
            onUrlChange={handleUrlChange}
            urlError={urlError}
            onSubmitLink={handleLinkSubmit}
            analyzing={analyzing}
            linkInputRef={linkInputRef}
            onPasteLink={() => void pasteFromClipboard()}
            onClearLink={handleClearLink}
            historyJobs={historyJobs}
            onDeleteJob={deleteHistoryJob}
            onSaveJob={(job) => void saveJobToDownloads(job)}
            savingJobId={savingJobId}
            savedJobIds={savedJobIds}
          />
        ) : analysis && selection ? (
          <OptionsScreen
            analysis={analysis}
            selection={selection}
            onSelectionChange={setSelection}
            isPlaylist={isPlaylist}
            playlistAnalysis={playlistAnalysis}
            scope={scope}
            onSwitchScope={switchDownloadScope}
            analyzingPlaylist={analyzingPlaylist}
            analyzingVideoEntry={analyzingVideoEntry}
            showPlaylistPaste={showPlaylistPaste}
            playlistLink={playlistLink}
            onPlaylistLinkChange={handlePlaylistLinkChange}
            playlistError={playlistError}
            onLoadPlaylistLink={handlePlaylistLinkSubmit}
            capabilities={capabilities}
            videoFormats={videoFormats}
            audioFormats={audioFormats}
            resolutions={resolutions}
            frameRates={frameRates}
            bitrates={bitrates}
            getVideoOptionSize={getVideoOptionSize}
            getAudioOptionSize={getAudioOptionSize}
            getAudioFormatSize={getAudioFormatSize}
            selectedOptionSize={selectedOptionSize}
            downloadSummary={downloadSummary}
            canDownload={canDownload}
            startingDownload={startingDownload}
            onDownloadClick={handleDownloadClick}
            downloadError={downloadError}
            activeJob={activeJob}
            cancelling={cancelling}
            onCancelJob={(id) => void cancelDownloadJob(id)}
            onSaveJob={(job) => void saveJobToDownloads(job)}
            savingJobId={savingJobId}
            savedJobIds={savedJobIds}
            analysisMetaLine={analysisMetaLine}
            durationBadge={durationBadge}
          />
        ) : null}
        {screen === "home" ? <FaqSection /> : null}
        <Footer />
      </div>
    </div>
  );
}

export default App;
