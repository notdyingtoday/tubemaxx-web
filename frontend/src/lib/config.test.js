import { describe, expect, it } from "vitest";
import {
  getFeedbackDestination,
  getSocialDestinations,
  getSupportDestination,
} from "./config";

describe("footer destinations", () => {
  it("uses configured HTTP URLs and marks them as external", () => {
    expect(
      getFeedbackDestination({ VITE_FEEDBACK_URL: "https://example.test/feedback" }),
    ).toEqual({ href: "https://example.test/feedback", external: true });
    expect(
      getSupportDestination({ VITE_SUPPORT_URL: "https://example.test/support" }),
    ).toEqual({ href: "https://example.test/support", external: true });
  });

  it("falls back to configured email addresses", () => {
    expect(
      getFeedbackDestination({ VITE_FEEDBACK_EMAIL: "feedback@example.test" }),
    ).toEqual({
      href: "mailto:feedback@example.test?subject=TubeMaxx%20feedback",
      external: false,
    });
    expect(
      getSupportDestination({ VITE_SUPPORT_EMAIL: "support@example.test" }),
    ).toEqual({
      href: "mailto:support@example.test?subject=TubeMaxx%20support",
      external: false,
    });
  });

  it("accepts the prior Buy Me a Coffee environment variable", () => {
    expect(
      getSupportDestination({
        VITE_BUY_ME_A_COFFEE_URL: "https://example.test/coffee",
      }),
    ).toEqual({ href: "https://example.test/coffee", external: true });
  });

  it("resolves social URLs without inventing missing profiles", () => {
    expect(
      getSocialDestinations({
        VITE_TELEGRAM_URL: "https://t.me/example",
        VITE_REDDIT_URL: "https://reddit.com/r/example",
      }),
    ).toEqual({
      telegram: { href: "https://t.me/example", external: true },
      reddit: { href: "https://reddit.com/r/example", external: true },
    });

    expect(
      getSocialDestinations({
        VITE_TELEGRAM_URL: "javascript:alert(1)",
      }),
    ).toEqual({ telegram: null, reddit: null });
    expect(getSocialDestinations({})).toEqual({
      telegram: null,
      reddit: null,
    });
  });

  it("rejects unsupported protocols, malformed URLs, and invalid emails", () => {
    expect(
      getFeedbackDestination({ VITE_FEEDBACK_URL: "javascript:alert(1)" }),
    ).toBeNull();
    expect(
      getSupportDestination({ VITE_SUPPORT_URL: "not a url" }),
    ).toBeNull();
    expect(
      getFeedbackDestination({ VITE_FEEDBACK_EMAIL: "not-an-email" }),
    ).toBeNull();
    expect(getSupportDestination({})).toBeNull();
  });
});
