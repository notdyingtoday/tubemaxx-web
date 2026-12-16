// Download option logic: which containers/qualities exist, in what order
// they are shown, and what the default selection is after a link is
// analysed. The `capabilities` object comes from the backend analysis
// (see mediaApi.js); this module only shapes it for the options screen.

export const VIDEO_CONTAINER_ORDER = ["mp4", "mkv", "webm"];
export const AUDIO_CONTAINER_ORDER = ["mp3", "m4a", "flac"];

export function getResolutionLabel(height) {
  switch (height) {
    case 4320:
      return {
        main: "4320p",
        sub: "8K",
        short: "8K",
      };
    case 2160:
      return {
        main: "2160p",
        sub: "4K",
        short: "4K",
      };
    case 1440:
      return {
        main: "1440p",
        sub: "2K",
        short: "2K",
      };
    case 1080:
      return {
        main: "1080p",
        sub: "FHD",
        short: "1080p",
      };
    case 720:
      return {
        main: "720p",
        sub: "HD",
        short: "720p",
      };
    case 480:
      return {
        main: "480p",
        sub: "SD",
        short: "480p",
      };
    default:
      return {
        main: `${height}p`,
        sub: null,
        short: `${height}p`,
      };
  }
}
export function getBitrateQualityLabel(bitrate) {
  switch (bitrate) {
    case 320:
      return "Best Quality";
    case 256:
      return "High";
    case 192:
      return "Standard";
    case 128:
      return "Small Size";
    default:
      return null;
  }
}
export function sortContainersByPreference(available, order) {
  const known = order.filter((c) => available.includes(c));
  const rest = available.filter((c) => !order.includes(c));
  return [...known, ...rest];
}
export function pickDefaultOption(options, preferred) {
  if (options.length === 0) return null;
  if (preferred != null && options.includes(preferred)) return preferred;
  return options[0] ?? null;
}

export const SUPPORTED_CONTAINERS = [
  "mp4",
  "webm",
  "mkv",
  "mp3",
  "m4a",
  "flac",
];
export function isSupportedContainer(value) {
  return value != null && SUPPORTED_CONTAINERS.includes(value);
}
export function getBitrateOptions(capabilities, format) {
  if (format === "flac") return [];
  const list =
    format === "mp3" ? capabilities.mp3Bitrates : capabilities.audioBitrates;
  return [...list].sort((a, b) => b - a);
}
export function createInitialSelection(capabilities) {
  if (!capabilities) {
    return {
      kind: "video",
      videoFormat: null,
      resolution: null,
      fps: null,
      audioFormat: null,
      bitrate: null,
      convert: true,
    };
  }
  const videoFormats = sortContainersByPreference(
    capabilities.videoContainers,
    VIDEO_CONTAINER_ORDER,
  );
  const resolutions = [...capabilities.resolutions].sort((a, b) => b - a);
  const frameRates = [...capabilities.frameRates].sort((a, b) => b - a);
  const audioFormats = sortContainersByPreference(
    capabilities.audioContainers,
    AUDIO_CONTAINER_ORDER,
  );
  const audioFormat = pickDefaultOption(audioFormats, "mp3");
  return {
    kind: "video",
    videoFormat: pickDefaultOption(videoFormats, "mp4"),
    resolution: resolutions[0] ?? null,
    fps: frameRates[0] ?? null,
    audioFormat,
    bitrate: pickDefaultOption(
      getBitrateOptions(capabilities, audioFormat),
      null,
    ),
    convert: true,
  };
}
