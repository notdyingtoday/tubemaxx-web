// Adapter between the UI data model and the backend client (./api/client).
// The backend returns raw analysis/download payloads; this module
// normalizes them into the shapes the UI components expect.
//
// Size estimation (estimateSizes) and the playlist sampling fallback are
// ported from the original TubeMaxx Space server so per-option sizes match
// what the Space UI shows.

import {
  analyzeMedia,
  cancelDownload,
  createAudioDownload,
  createDownload,
  downloadArchiveUrl,
  downloadFileUrl,
  getDownload,
  getHealth,
} from "../api/client";

/* ---------- link parsing (ported from the Space server) ---------- */

const PLAYLIST_ID_PATTERN = /^[A-Za-z0-9_-]{10,100}$/;
const VIDEO_ID_PATTERN = /^[A-Za-z0-9_-]{11}$/;

export function extractLink(raw) {
  const text = String(raw ?? "").trim();
  const withScheme = text.match(/https?:\/\/[^\s<>"']+/i)?.[0];
  const bare = text.match(
    /(?:www\.|m\.|music\.)?(?:youtube\.com|youtube-nocookie\.com|youtu\.be)\/[^\s<>"']+/i,
  )?.[0];
  const found = withScheme ?? bare;
  if (!found) return text;
  const cleaned = found.replace(/[)\].,;]+$/, "");
  return /^https?:\/\//i.test(cleaned) ? cleaned : `https://${cleaned}`;
}

export function parseLinkIds(raw) {
  try {
    const parsed = new URL(extractLink(raw));
    const list = parsed.searchParams.get("list")?.trim() ?? null;
    const playlistId = list && PLAYLIST_ID_PATTERN.test(list) ? list : null;
    const segments = parsed.pathname.split("/").filter(Boolean);
    const host = parsed.hostname.toLowerCase();
    let videoId = null;
    if (host === "youtu.be" || host === "www.youtu.be") {
      videoId = segments[0] ?? null;
    } else if (segments[0] === "watch") {
      videoId = parsed.searchParams.get("v");
    } else if (["shorts", "embed", "live", "v"].includes(segments[0] ?? "")) {
      videoId = segments[1] ?? null;
    }
    return {
      hasVideo: videoId != null && VIDEO_ID_PATTERN.test(videoId),
      playlistId,
    };
  } catch {
    return { hasVideo: false, playlistId: null };
  }
}

/* ---------- capabilities + size estimates (ported from the Space server) ---------- */

function asPlainObject(value) {
  return typeof value === "object" && value !== null ? value : {};
}
function asStringOrNull(value) {
  return typeof value === "string" && value ? value : null;
}
function asNumberOrNull(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}
function asNumberArray(value) {
  return Array.isArray(value) ? value.filter((v) => typeof v === "number") : [];
}
function asStringArray(value) {
  return Array.isArray(value) ? value.filter((v) => typeof v === "string") : [];
}

export function normalizeCapabilities(formats) {
  const capabilities = asPlainObject(formats.capabilities);
  if (!capabilities.video && !capabilities.audio) return null;
  const video = asPlainObject(capabilities.video);
  const audio = asPlainObject(capabilities.audio);
  return {
    videoContainers: asStringArray(video.containers),
    resolutions: asNumberArray(video.resolutions),
    frameRates: asNumberArray(video.frame_rates),
    maxHeight: asNumberOrNull(video.max_height),
    maxFps: asNumberOrNull(video.max_fps),
    hasHdr: video.has_hdr === true,
    audioContainers: asStringArray(audio.containers),
    audioBitrates: asNumberArray(audio.bitrates),
    mp3Bitrates: asNumberArray(audio.mp3_bitrates),
    sourceMaxBitrate: asNumberOrNull(audio.source_max_bitrate),
    ffmpegAvailable: capabilities.ffmpeg_available === true,
  };
}

const VIDEO_COPY_CODECS = {
  mp4: new Set([
    "avc1",
    "avc3",
    "h264",
    "hev1",
    "hvc1",
    "hevc",
    "h265",
    "av01",
    "av1",
  ]),
  webm: new Set(["vp8", "vp9", "vp09", "av01", "av1"]),
  mkv: null,
};
const AUDIO_COPY_CODECS = {
  mp4: new Set(["mp4a", "aac", "mp3"]),
  webm: new Set(["opus", "vorbis"]),
  mkv: null,
};

function getCodecFamily(codec) {
  return (
    (asStringOrNull(codec) ?? "")
      .split(".", 1)[0]
      ?.trim()
      .toLowerCase()
      .replace(/-/g, "") ?? ""
  );
}
function canCopyCodec(table, codec, container) {
  const allowed = table[container];
  return allowed == null || allowed.has(getCodecFamily(codec));
}
function formatBytesEstimate(format, durationSeconds) {
  const exact =
    asNumberOrNull(format.filesize) ?? asNumberOrNull(format.filesize_approx);
  if (exact != null) return exact;
  const kbps =
    asNumberOrNull(format.tbr) ??
    asNumberOrNull(format.vbr) ??
    asNumberOrNull(format.abr);
  if (kbps != null && durationSeconds != null) {
    return Math.round((kbps * 1000 * durationSeconds) / 8);
  }
  return null;
}
function isHlsFormat(format) {
  return (asStringOrNull(format.protocol) ?? "").startsWith("m3u8");
}
function preferDirectFormats(formats) {
  const direct = formats.filter((f) => !isHlsFormat(f));
  return direct.length ? direct : formats;
}

/**
 * Approximate download size for every option the UI can offer, mirroring
 * the backend's stream choice per container. HLS variants are ignored when
 * an https twin exists: their tbr is peak bandwidth, not average, and
 * sizing from it inflates the estimate ~2x (93.3 MB shown vs 52.8 MB
 * downloaded).
 */
export function estimateSizes(formats, capabilities, durationSeconds) {
  if (!capabilities) return { video: [], audio: [], flacBytes: null };
  const videoFormats = (
    Array.isArray(formats.video) ? formats.video.map(asPlainObject) : []
  ).filter((f) => f.has_video === true);
  const audioFormats = preferDirectFormats(
    (Array.isArray(formats.audio)
      ? formats.audio.map(asPlainObject)
      : []
    ).filter((f) => f.has_audio === true && f.has_video !== true),
  );
  const bestAudio = [...audioFormats].sort(
    (a, b) =>
      (asNumberOrNull(b.abr) ?? asNumberOrNull(b.tbr) ?? 0) -
      (asNumberOrNull(a.abr) ?? asNumberOrNull(a.tbr) ?? 0),
  )[0];
  const bestAudioBytes = bestAudio
    ? formatBytesEstimate(bestAudio, durationSeconds)
    : null;

  function pairedAudioBytes(container) {
    const ranked = [...audioFormats].sort((a, b) => {
      const byCompat =
        Number(canCopyCodec(AUDIO_COPY_CODECS, b.acodec, container)) -
        Number(canCopyCodec(AUDIO_COPY_CODECS, a.acodec, container));
      if (byCompat !== 0) return byCompat;
      const byBitrate =
        (asNumberOrNull(b.abr) ?? asNumberOrNull(b.tbr) ?? 0) -
        (asNumberOrNull(a.abr) ?? asNumberOrNull(a.tbr) ?? 0);
      if (byBitrate !== 0) return byBitrate;
      const bySize =
        (asNumberOrNull(b.filesize) ?? asNumberOrNull(b.filesize_approx) ?? 0) -
        (asNumberOrNull(a.filesize) ?? asNumberOrNull(a.filesize_approx) ?? 0);
      if (bySize !== 0) return bySize;
      return (
        Number(asStringOrNull(b.ext)?.toLowerCase() === container) -
        Number(asStringOrNull(a.ext)?.toLowerCase() === container)
      );
    });
    for (const candidate of ranked) {
      const estimate = formatBytesEstimate(candidate, durationSeconds);
      if (estimate != null) return estimate;
    }
    return null;
  }

  const fpsOptions = capabilities.frameRates.length
    ? capabilities.frameRates
    : [null];
  const containers = capabilities.videoContainers.length
    ? capabilities.videoContainers
    : ["mp4"];
  const video = [];
  for (const container of containers) {
    const audioBytes = pairedAudioBytes(container);
    for (const height of capabilities.resolutions) {
      for (const fps of fpsOptions) {
        let candidates = videoFormats.filter(
          (f) =>
            asNumberOrNull(f.height) != null &&
            (asNumberOrNull(f.height) ?? Infinity) <= height &&
            (fps == null ||
              (asNumberOrNull(f.fps) != null &&
                (asNumberOrNull(f.fps) ?? Infinity) <= fps)),
        );
        if (!candidates.length && fps != null) {
          candidates = videoFormats.filter(
            (f) =>
              asNumberOrNull(f.height) != null &&
              (asNumberOrNull(f.height) ?? Infinity) <= height,
          );
        }
        const ranked = [...preferDirectFormats(candidates)].sort((a, b) => {
          const byHeight =
            (asNumberOrNull(b.height) ?? 0) - (asNumberOrNull(a.height) ?? 0);
          if (byHeight !== 0) return byHeight;
          const byFps =
            (asNumberOrNull(b.fps) ?? 0) - (asNumberOrNull(a.fps) ?? 0);
          if (byFps !== 0) return byFps;
          const byCompat =
            Number(canCopyCodec(VIDEO_COPY_CODECS, b.vcodec, container)) -
            Number(canCopyCodec(VIDEO_COPY_CODECS, a.vcodec, container));
          if (byCompat !== 0) return byCompat;
          const byBitrate =
            (asNumberOrNull(b.tbr) ??
              asNumberOrNull(b.vbr) ??
              asNumberOrNull(b.abr) ??
              0) -
            (asNumberOrNull(a.tbr) ??
              asNumberOrNull(a.vbr) ??
              asNumberOrNull(a.abr) ??
              0);
          if (byBitrate !== 0) return byBitrate;
          const bySize =
            (asNumberOrNull(b.filesize) ??
              asNumberOrNull(b.filesize_approx) ??
              0) -
            (asNumberOrNull(a.filesize) ??
              asNumberOrNull(a.filesize_approx) ??
              0);
          if (bySize !== 0) return bySize;
          return (
            Number(asStringOrNull(b.ext)?.toLowerCase() === container) -
            Number(asStringOrNull(a.ext)?.toLowerCase() === container)
          );
        });
        let best;
        let bytes = null;
        for (const candidate of ranked) {
          const estimate = formatBytesEstimate(candidate, durationSeconds);
          if (estimate != null) {
            best = candidate;
            bytes = estimate;
            break;
          }
        }
        if (
          bytes != null &&
          best &&
          best.has_audio !== true &&
          audioBytes != null
        ) {
          bytes += audioBytes;
        }
        video.push({ container, height, fps, bytes });
      }
    }
  }

  const bitrates = [
    ...new Set([...capabilities.audioBitrates, ...capabilities.mp3Bitrates]),
  ];
  const bestAudioBitrate = bestAudio
    ? (asNumberOrNull(bestAudio.abr) ?? asNumberOrNull(bestAudio.tbr))
    : null;
  const audio = bitrates.map((bitrate) => ({
    bitrate,
    bytes:
      durationSeconds != null
        ? Math.round((bitrate * 1000 * durationSeconds) / 8)
        : bestAudioBytes != null &&
            bestAudioBitrate != null &&
            bestAudioBitrate > 0
          ? Math.round(bestAudioBytes * (bitrate / bestAudioBitrate))
          : null,
  }));
  const flacBytes =
    durationSeconds != null
      ? Math.round((847_000 * durationSeconds) / 8)
      : bestAudioBytes != null &&
          bestAudioBitrate != null &&
          bestAudioBitrate > 0
        ? Math.round(bestAudioBytes * (847 / bestAudioBitrate))
        : null;
  return { video, audio, flacBytes };
}

/* ---------- analysis normalization (Space shape) ---------- */

export function normalizeAnalysis(raw, link) {
  const isPlaylist = raw.kind === "playlist";
  const formats = asPlainObject(raw.formats);
  const capabilities = normalizeCapabilities(formats);
  const formatsError = asStringOrNull(raw.formats_error);
  const entries = (Array.isArray(raw.entries) ? raw.entries : []).map(
    (entry, i) => {
      const e = asPlainObject(entry);
      return {
        index: asNumberOrNull(e.index) ?? i + 1,
        title: asStringOrNull(e.title) ?? "Untitled",
        durationSeconds: asNumberOrNull(e.duration_seconds),
        url: asStringOrNull(e.url),
      };
    },
  );
  const entryDurations = entries
    .map((entry) => entry.durationSeconds)
    .filter((d) => d != null);
  const totalDurationSeconds = isPlaylist
    ? entryDurations.length
      ? entryDurations.reduce((sum, d) => sum + d, 0)
      : null
    : asNumberOrNull(raw.duration_seconds);
  const sampleDurationSeconds = isPlaylist
    ? (entries[0]?.durationSeconds ?? null)
    : asNumberOrNull(raw.duration_seconds);
  const { playlistId } = parseLinkIds(link);
  const resolvedPlaylistId = isPlaylist
    ? (asStringOrNull(raw.id) ?? playlistId)
    : playlistId;
  return {
    kind: isPlaylist ? "playlist" : "video",
    id: asStringOrNull(raw.id) ?? "",
    url: asStringOrNull(raw.url) ?? link,
    title: asStringOrNull(raw.title) ?? "Untitled",
    channel: asStringOrNull(raw.channel),
    durationSeconds: asNumberOrNull(raw.duration_seconds),
    viewCount: asNumberOrNull(raw.view_count),
    thumbnail: asStringOrNull(raw.thumbnail),
    uploadDate: asStringOrNull(raw.upload_date),
    isLive: raw.is_live === true,
    playlistId: resolvedPlaylistId,
    playlistUrl: resolvedPlaylistId
      ? `https://www.youtube.com/playlist?list=${resolvedPlaylistId}`
      : null,
    entryCount: isPlaylist
      ? (asNumberOrNull(raw.entry_count) ?? entries.length)
      : null,
    entries,
    totalDurationSeconds,
    sampleDurationSeconds,
    sizes: estimateSizes(formats, capabilities, sampleDurationSeconds),
    capabilities,
    formatsError,
  };
}

/**
 * Analyze a link exactly like the Space's analyze action: resolve the
 * scope (auto/video/playlist), and when a playlist's sampled first entry
 * yields no format options, sample the next entries instead.
 */
export async function analyzeLink(link, mode) {
  const clean = extractLink(link);
  const { hasVideo, playlistId } = parseLinkIds(clean);
  if (mode === "playlist" && !playlistId) {
    throw new Error(
      "That link doesn't contain a playlist. Paste a playlist link (the one with list= in it), or switch to Single video.",
    );
  }
  if (mode === "video" && !hasVideo) {
    throw new Error(
      "That link doesn't contain a single video. Switch to Whole playlist for playlist links.",
    );
  }
  const resolvedMode =
    mode === "auto" ? (!hasVideo && playlistId ? "playlist" : "video") : mode;
  const raw = await analyzeMedia({ url: clean, mode: resolvedMode });
  let analysis = normalizeAnalysis(raw, clean);
  if (analysis.kind === "playlist" && !analysis.capabilities) {
    for (const entry of analysis.entries.slice(1, 4)) {
      if (!entry.url) continue;
      try {
        const sample = await analyzeMedia({ url: entry.url, mode: "video" });
        const sampleFormats = asPlainObject(sample.formats);
        const sampleCaps = normalizeCapabilities(sampleFormats);
        if (sampleCaps) {
          analysis = normalizeAnalysis(
            { ...raw, formats: sampleFormats },
            clean,
          );
          analysis.sampleDurationSeconds =
            entry.durationSeconds ??
            asNumberOrNull(sample.duration_seconds) ??
            analysis.sampleDurationSeconds;
          analysis.sizes = estimateSizes(
            sampleFormats,
            sampleCaps,
            analysis.sampleDurationSeconds,
          );
          analysis.formatsError = null;
          break;
        }
      } catch {
        // Try the next entry.
      }
    }
  }
  if (analysis.formatsError && !analysis.capabilities) {
    analysis.formatsError =
      "No download options could be loaded for this playlist. Try again, or open one of its videos instead.";
  }
  return analysis;
}

/* ---------- job normalization (Space shape) ---------- */

export function normalizeJob(raw, meta = {}) {
  const progress = asPlainObject(raw.progress);
  const error = asPlainObject(raw.error);
  const files = Array.isArray(raw.files) ? raw.files.map(asPlainObject) : [];
  const options = asPlainObject(raw.options);
  const playlist = asPlainObject(raw.playlist);
  const counts = asPlainObject(playlist.counts);
  const isPlaylist = (options.mode ?? meta.mode) === "playlist";
  const kind = options.kind ?? meta.kind ?? "video";
  const container = options.container ?? meta.container ?? "mp4";
  const title =
    asStringOrNull(playlist.title) ??
    asStringOrNull(asPlainObject(raw.video).title) ??
    meta.title ??
    "Untitled";
  const thumbnail =
    asStringOrNull(playlist.thumbnail) ??
    asStringOrNull(asPlainObject(raw.video).thumbnail) ??
    meta.thumbnail ??
    null;
  const file = files[0] ?? null;
  const completed = raw.status === "completed";
  const archiveAvailable = playlist.archive_available === true;
  return {
    id: raw.job_id,
    status: raw.status,
    percent: asNumberOrNull(progress.percent),
    downloadedBytes: asNumberOrNull(progress.downloaded_bytes),
    totalBytes: asNumberOrNull(progress.total_bytes),
    speedBps: asNumberOrNull(progress.speed_bps),
    etaSeconds: asNumberOrNull(progress.eta_seconds),
    canCancel: raw.can_cancel === true,
    error: asStringOrNull(error.message),
    title,
    thumbnail,
    kind,
    mode: isPlaylist ? "playlist" : "video",
    playlistTotal: asNumberOrNull(counts.total),
    playlistCompleted: asNumberOrNull(counts.completed),
    container,
    qualityLabel: meta.qualityLabel ?? "",
    fileName: asStringOrNull(file?.display_name),
    fileSize: asNumberOrNull(file?.size_bytes),
    saveUrl: completed
      ? isPlaylist
        ? archiveAvailable
          ? downloadArchiveUrl(raw.job_id)
          : null
        : file
          ? downloadFileUrl(raw.job_id, file.file_id)
          : null
      : null,
    createdAt: asStringOrNull(raw.created_at) ?? new Date().toISOString(),
    // Kept for polling/cancelling; the Space UI only reads the fields above.
    meta: {
      ...meta,
      jobId: raw.job_id,
      fileId: asStringOrNull(file?.file_id),
    },
  };
}

export async function startDownloadJob(args) {
  const meta = {
    title: args.title,
    thumbnail: args.thumbnail,
    kind: args.kind,
    mode: args.mode,
    container: args.container,
    qualityLabel: args.qualityLabel,
  };
  const raw =
    args.kind === "video"
      ? await createDownload({
          url: args.url,
          mode: args.mode,
          container: args.container,
          maxHeight: args.maxHeight,
          maxFps: args.maxFps,
        })
      : await createAudioDownload({
          url: args.url,
          mode: args.mode,
          container: args.container,
          bitrateKbps: args.audioBitrate,
          convert: args.convert,
        });
  return normalizeJob(raw, meta);
}

export async function refreshJob(jobId, meta) {
  return normalizeJob(await getDownload(jobId), meta);
}

export async function cancelJobById(jobId, meta) {
  return normalizeJob(await cancelDownload(jobId), meta);
}

/* ---------- health ---------- */

export async function getHealthStatus() {
  try {
    const data = await getHealth();
    const tools = asPlainObject(data.tools);
    return {
      online: data.status === "ok",
      ytdlpVersion: asStringOrNull(asPlainObject(tools.ytdlp).version),
      ffmpegVersion: asStringOrNull(asPlainObject(tools.ffmpeg).version),
      error: null,
    };
  } catch (error) {
    return {
      online: false,
      ytdlpVersion: null,
      ffmpegVersion: null,
      error:
        error instanceof Error
          ? error.message
          : "Download backend is not running.",
    };
  }
}
