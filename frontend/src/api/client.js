// API base URL for the web app, resolved in this order:
// 1. window.__TUBEMAXX_API_BASE__ when a host page sets it (escape hatch),
// 2. VITE_API_BASE_URL baked in at build time (production, e.g. Render),
// 3. empty string — same-origin requests, which the Vite dev server proxies
//    to the backend on 127.0.0.1:8000 (see vite.config.js).
const API_BASE = (
  (typeof window !== "undefined" && window.__TUBEMAXX_API_BASE__) ||
  import.meta.env.VITE_API_BASE_URL ||
  ""
).replace(/\/$/, "");

/**
 * An error raised by the TubeMaxx API or the network layer.
 *
 * `code` mirrors the backend's machine-readable error code so callers can
 * branch on it without parsing messages.
 */
export class ApiError extends Error {
  constructor(message, { code = "unknown_error", status = 0 } = {}) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
  }
}

async function request(path, { method = "GET", body, signal } = {}) {
  let response;

  try {
    response = await fetch(`${API_BASE}${path}`, {
      method,
      // The backend issues a path-scoped HttpOnly capability cookie on job
      // creation. Sending credentials cross-origin keeps the bearer secret out
      // of JavaScript, URLs, history, and referrers.
      credentials: "include",
      headers: {
        Accept: "application/json",
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (error.name === "AbortError") {
      throw error;
    }
    throw new ApiError("Could not reach the TubeMaxx backend. Is it running?", {
      code: "network_error",
    });
  }

  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json")
    ? await response.json().catch(() => null)
    : null;

  if (!response.ok) {
    const details = payload?.error ?? {};
    throw new ApiError(
      details.message || `The request failed (HTTP ${response.status}).`,
      {
        code: details.code || "request_failed",
        status: response.status,
      },
    );
  }

  if (payload === null) {
    throw new ApiError("The backend returned an unexpected response.", {
      code: "invalid_response",
      status: response.status,
    });
  }

  return payload;
}

/**
 * Analyze a YouTube video or playlist.
 *
 * @param {{ url: string, mode: "video" | "playlist", signal?: AbortSignal }} input
 */
export function analyzeMedia({ url, mode, signal }) {
  return request("/api/analyze", {
    method: "POST",
    body: { url, mode },
    signal,
  });
}

/**
 * Start a video download job. Playlist mode downloads every eligible entry.
 *
 * @param {{
 *   url: string,
 *   container: "mp4" | "webm" | "mkv",
 *   maxHeight?: number | null,
 *   maxFps?: number | null,
 *   mode?: "video" | "playlist",
 *   signal?: AbortSignal,
 * }} input
 */
export function createDownload({
  url,
  container,
  maxHeight = null,
  maxFps = null,
  mode = "video",
  signal,
}) {
  return request("/api/downloads", {
    method: "POST",
    body: {
      url,
      mode,
      container,
      max_height: maxHeight,
      max_fps: maxFps,
    },
    signal,
  });
}

/**
 * Start a single-video audio-only download job.
 *
 * ``bitrateKbps`` is omitted when conversion is disabled or the target is
 * lossless; the backend rejects a bitrate it cannot actually apply.
 *
 * @param {{
 *   url: string,
 *   container: "mp3" | "m4a" | "flac",
 *   bitrateKbps?: number | null,
 *   convert?: boolean,
 *   mode?: "video" | "playlist",
 *   signal?: AbortSignal,
 * }} input
 */
export function createAudioDownload({
  url,
  container,
  bitrateKbps = null,
  convert = true,
  mode = "video",
  signal,
}) {
  return request("/api/downloads", {
    method: "POST",
    body: {
      url,
      mode,
      kind: "audio",
      container,
      audio_bitrate: bitrateKbps,
      convert,
    },
    signal,
  });
}

/** Fetch the authoritative job snapshot. */
export function getDownload(jobId, { signal } = {}) {
  return request(`/api/downloads/${encodeURIComponent(jobId)}`, { signal });
}

/** Backend health (status + tool versions). */
export function getHealth() {
  return request("/api/health");
}

/** Request cancellation; the backend terminates the media subprocess. */
export function cancelDownload(jobId, { signal } = {}) {
  return request(`/api/downloads/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
    signal,
  });
}

/** URL for a completed file, served by the backend with safe headers. */
export function downloadFileUrl(jobId, fileId) {
  return `${API_BASE}/api/downloads/${encodeURIComponent(jobId)}/files/${encodeURIComponent(fileId)}`;
}

/** URL for the on-demand archive of a completed playlist job. */
export function downloadArchiveUrl(jobId) {
  return `${API_BASE}/api/downloads/${encodeURIComponent(jobId)}/archive`;
}

/**
 * Fetch a completed file (or playlist archive) as a Blob, sending the
 * backend's capability cookie (credentials: include) exactly like the other
 * API calls do.
 *
 * A plain <a href> to the same URL does NOT work inside the Tauri webview:
 * the webview origin is tauri://localhost, so the top-level navigation is
 * cross-site and the browser withholds the cookie — the backend answers
 * 404 job_not_found and the webview navigates away to a JSON error page
 * instead of downloading anything. Fetching first, then downloading the
 * blob URL, keeps the cookie on the request and lets Tauri's download
 * handler route the file to the user's chosen folder.
 */
export async function downloadBlob(url, fallbackName) {
  let response;
  try {
    response = await fetch(url, {
      credentials: "include",
      headers: { Accept: "*/*" },
    });
  } catch (error) {
    if (error.name === "AbortError") {
      throw error;
    }
    throw new ApiError("Could not reach the TubeMaxx backend. Is it running?", {
      code: "network_error",
    });
  }
  if (!response.ok) {
    let message = `The download failed (HTTP ${response.status}).`;
    try {
      const payload = await response.clone().json();
      if (payload?.error?.message) {
        message = payload.error.message;
      }
    } catch {
      // Not JSON; keep the generic message.
    }
    throw new ApiError(message, {
      code: "download_error",
      status: response.status,
    });
  }
  const blob = await response.blob();
  const disposition = response.headers.get("content-disposition") || "";
  const match = /filename\*=UTF-8''([^;]+)|filename="([^"]+)"/i.exec(
    disposition,
  );
  const fileName = match
    ? decodeURIComponent(match[1] ?? match[2])
    : fallbackName;
  return { blob, fileName };
}

/** WebSocket URL, using the same API base as REST in development/production. */
export function downloadSocketUrl(jobId) {
  const origin =
    typeof window === "undefined" ? "http://localhost" : window.location.origin;
  const url = new URL(
    `${API_BASE || origin}/api/ws/downloads/${encodeURIComponent(jobId)}`,
    origin,
  );
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.toString();
}
