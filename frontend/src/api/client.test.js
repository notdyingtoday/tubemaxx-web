import { afterEach, describe, expect, it, vi } from "vitest";
import {
  analyzeMedia,
  ApiError,
  cancelDownload,
  createAudioDownload,
  createDownload,
  downloadArchiveUrl,
  downloadBlob,
  downloadFileUrl,
  downloadSocketUrl,
  getDownload,
} from "./client";

function jsonResponse(payload, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get: (name) => (name.toLowerCase() === "content-type" ? "application/json" : null),
    },
    json: async () => payload,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("analyzeMedia", () => {
  it("posts the url and mode and returns the payload", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ kind: "video", id: "abc" }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await analyzeMedia({
      url: "https://www.youtube.com/watch?v=abc",
      mode: "video",
    });

    expect(result).toEqual({ kind: "video", id: "abc" });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/api/analyze");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect(init.headers["Content-Type"]).toBe("application/json");
    expect(JSON.parse(init.body)).toEqual({
      url: "https://www.youtube.com/watch?v=abc",
      mode: "video",
    });
  });

  it("maps backend error payloads to ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse(
          {
            error: {
              code: "video_unavailable",
              message: "This video is unavailable.",
            },
          },
          404,
        ),
      ),
    );

    await expect(
      analyzeMedia({ url: "https://youtu.be/abc", mode: "video" }),
    ).rejects.toMatchObject({
      name: "ApiError",
      code: "video_unavailable",
      status: 404,
      message: "This video is unavailable.",
    });
  });

  it("maps network failures to a network_error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("failed to fetch")));

    const error = await analyzeMedia({
      url: "https://youtu.be/abc",
      mode: "video",
    }).catch((caught) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("network_error");
    expect(error.message).toContain("backend");
  });

  it("rethrows AbortError unchanged", async () => {
    const abortError = new DOMException("Aborted", "AbortError");
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(abortError));

    await expect(
      analyzeMedia({ url: "https://youtu.be/abc", mode: "video" }),
    ).rejects.toBe(abortError);
  });

  it("rejects a successful response that is not JSON", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        headers: { get: () => "text/html" },
        json: async () => null,
      }),
    );

    await expect(
      analyzeMedia({ url: "https://youtu.be/abc", mode: "video" }),
    ).rejects.toMatchObject({ code: "invalid_response" });
  });
});

describe("download API", () => {
  it("creates a job with snake_case quality bounds", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ job_id: "dl_1" }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await createDownload({
      url: "https://www.youtube.com/watch?v=abc",
      container: "webm",
      maxHeight: 1080,
      maxFps: 30,
    });

    expect(result).toEqual({ job_id: "dl_1" });
    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/api/downloads");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect(JSON.parse(init.body)).toEqual({
      url: "https://www.youtube.com/watch?v=abc",
      mode: "video",
      container: "webm",
      max_height: 1080,
      max_fps: 30,
    });
  });

  it("creates an audio job with conversion options", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ job_id: "dl_audio" }));
    vi.stubGlobal("fetch", fetchMock);

    await createAudioDownload({
      url: "https://www.youtube.com/watch?v=abc",
      container: "mp3",
      bitrateKbps: 128,
      convert: true,
    });

    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/api/downloads");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({
      url: "https://www.youtube.com/watch?v=abc",
      mode: "video",
      kind: "audio",
      container: "mp3",
      audio_bitrate: 128,
      convert: true,
    });
  });

  it("creates a playlist job with the requested mode", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ job_id: "dl_pl" }));
    vi.stubGlobal("fetch", fetchMock);

    await createDownload({
      url: "https://www.youtube.com/playlist?list=PLx",
      mode: "playlist",
      container: "mp4",
    });

    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      url: "https://www.youtube.com/playlist?list=PLx",
      mode: "playlist",
      container: "mp4",
      max_height: null,
      max_fps: null,
    });
  });

  it("omits a bitrate for source-copy audio jobs", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ job_id: "dl_audio" }));
    vi.stubGlobal("fetch", fetchMock);

    await createAudioDownload({
      url: "https://www.youtube.com/watch?v=abc",
      container: "m4a",
      convert: false,
    });

    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      url: "https://www.youtube.com/watch?v=abc",
      mode: "video",
      kind: "audio",
      container: "m4a",
      audio_bitrate: null,
      convert: false,
    });
  });

  it("fetches and cancels jobs with the encoded job id", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ job_id: "dl 1" }))
      .mockResolvedValueOnce(jsonResponse({ job_id: "dl 1", status: "cancelled" }));
    vi.stubGlobal("fetch", fetchMock);

    await getDownload("dl 1");
    await cancelDownload("dl 1");

    expect(fetchMock.mock.calls[0][0]).toBe("/api/downloads/dl%201");
    expect(fetchMock.mock.calls[0][1].method).toBe("GET");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/downloads/dl%201");
    expect(fetchMock.mock.calls[1][1].method).toBe("DELETE");
  });

  it("builds opaque file, archive, and WebSocket URLs", () => {
    expect(downloadFileUrl("dl_1", "f_abc")).toBe(
      "/api/downloads/dl_1/files/f_abc",
    );
    expect(downloadArchiveUrl("dl_1")).toBe("/api/downloads/dl_1/archive");

    const socket = new URL(downloadSocketUrl("dl_1"));
    expect(socket.protocol).toBe("ws:");
    expect(socket.pathname).toBe("/api/ws/downloads/dl_1");
  });
});

describe("downloadBlob", () => {
  it("fetches with credentials and takes the file name from content-disposition", async () => {
    const blob = new Blob(["video"], { type: "video/mp4" });
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: {
        get: (name) =>
          name.toLowerCase() === "content-disposition"
            ? 'attachment; filename="Me at the zoo [jNQXAC9IVRw].mp4"'
            : null,
      },
      clone: () => {
        throw new Error("clone must not be called on success");
      },
      blob: async () => blob,
    });
    vi.stubGlobal("fetch", fetchMock);

    const result = await downloadBlob("/api/downloads/dl_1/files/f_1", "fallback.mp4");

    expect(result.blob).toBe(blob);
    expect(result.fileName).toBe("Me at the zoo [jNQXAC9IVRw].mp4");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/downloads/dl_1/files/f_1");
    expect(fetchMock.mock.calls[0][1].credentials).toBe("include");
  });

  it("falls back to the given name and surfaces the backend error on failure", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ...jsonResponse({
        error: { code: "job_not_found", message: "That download job does not exist." },
      }, 404),
      clone() {
        return jsonResponse({
          error: { code: "job_not_found", message: "That download job does not exist." },
        }, 404);
      },
      blob: async () => {
        throw new Error("blob must not be called on failure");
      },
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      downloadBlob("/api/downloads/dl_1/files/f_1", "fallback.mp4"),
    ).rejects.toMatchObject({
      message: "That download job does not exist.",
      status: 404,
    });
    expect(fetchMock.mock.calls[0][1].credentials).toBe("include");
  });
});
