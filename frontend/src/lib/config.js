// Optional public links (feedback / support / socials) read from Vite
// environment variables at build time. Anything not configured resolves
// to null so the UI can show a "Soon" placeholder instead of a fake link.

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

function trimmed(value) {
  return String(value ?? "").trim();
}

function httpUrl(value) {
  const candidate = trimmed(value);
  if (!candidate) {
    return "";
  }
  try {
    const url = new URL(candidate);
    return ["http:", "https:"].includes(url.protocol) ? url.toString() : "";
  } catch {
    return "";
  }
}

function emailAddress(value) {
  const candidate = trimmed(value);
  return EMAIL_PATTERN.test(candidate) ? candidate : "";
}

function mailtoHref(email, subject) {
  return `mailto:${email}?subject=${encodeURIComponent(subject)}`;
}

function firstHttpUrl(env, keys) {
  for (const key of keys) {
    const url = httpUrl(env?.[key]);
    if (url) {
      return url;
    }
  }
  return "";
}

/**
 * Resolve the configured feedback destination.
 *
 * A URL takes precedence over an email address. Invalid or missing values
 * return null so the footer can disable the button instead of inventing a
 * destination.
 */
export function getFeedbackDestination(env = import.meta.env) {
  const url = firstHttpUrl(env, [
    "VITE_FEEDBACK_URL",
    "VITE_FEEDBACK_FORM_URL",
  ]);
  if (url) {
    return { href: url, external: true };
  }
  const email = emailAddress(env?.VITE_FEEDBACK_EMAIL);
  return email
    ? { href: mailtoHref(email, "TubeMaxx feedback"), external: false }
    : null;
}

/**
 * Resolve the configured support or donation destination.
 *
 * Accepts a support/donation URL first, then a support email address. Invalid
 * or missing values return null so the footer can disable the button.
 */
export function getSupportDestination(env = import.meta.env) {
  const url = firstHttpUrl(env, [
    "VITE_SUPPORT_URL",
    "VITE_DONATION_URL",
    "VITE_BUY_ME_A_COFFEE_URL",
  ]);
  if (url) {
    return { href: url, external: true };
  }
  const email = emailAddress(env?.VITE_SUPPORT_EMAIL);
  return email
    ? { href: mailtoHref(email, "TubeMaxx support"), external: false }
    : null;
}

/**
 * Resolve the configured social profile URLs.
 *
 * Missing or invalid values return null so the footer can show a clear
 * "not configured" placeholder instead of linking to an invented profile.
 */
export function getSocialDestinations(env = import.meta.env) {
  const telegram = firstHttpUrl(env, [
    "VITE_TELEGRAM_URL",
    "VITE_TELEGRAM_CHANNEL_URL",
  ]);
  const reddit = firstHttpUrl(env, ["VITE_REDDIT_URL"]);

  const destination = (href) => (href ? { href, external: true } : null);

  return {
    telegram: destination(telegram),
    reddit: destination(reddit),
  };
}
