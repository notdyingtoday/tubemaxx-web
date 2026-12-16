import { useState } from "react";
import { Bug, ChevronDown, MessageCircle, Send } from "lucide-react";

// FAQ section shown at the bottom of the home screen: format guide,
// privacy, limits, plus the Telegram/Reddit feedback buttons.
//
// Community links for feedback and bug reports. Fill these in once the
// Telegram group/channel and subreddit exist; until then the compact
// buttons show "Soon" instead of linking nowhere. Do NOT invent URLs here.
const TELEGRAM_URL = null;
const REDDIT_URL = null;

function FormatGuideRow({ badge, isAudio, children }) {
  return (
    <li className="flex items-start gap-3">
      <span
        className={`mt-0.5 w-14 shrink-0 rounded-lg px-1.5 py-1 text-center text-xs font-black ${
          isAudio
            ? "bg-[var(--pink-tint)] text-[var(--pink-on-tint)]"
            : "bg-[var(--violet-tint)] text-[var(--violet-on-tint)]"
        }`}
      >
        {badge}
      </span>
      <p className="min-w-0 flex-1">{children}</p>
    </li>
  );
}

const FAQ_ITEMS = [
  {
    question: "Which video format should I choose?",
    answer: (
      <>
        <p>
          Not sure? Pick <strong className="text-[var(--text)]">MP4</strong> —
          it plays almost everywhere.
        </p>
        <ul className="mt-3 space-y-3">
          <FormatGuideRow badge="MP4">
            <strong className="text-[var(--text)]">
              Best for most people.
            </strong>{" "}
            Plays on phones, TVs, WhatsApp and social media, and works in every
            video editor. Choose this if you just want to watch or share the
            video.
          </FormatGuideRow>
          <FormatGuideRow badge="MKV">
            <strong className="text-[var(--text)]">
              Best for top quality on a computer.
            </strong>{" "}
            Keeps the highest quality and can hold multiple audio and subtitle
            tracks — play it with an app like VLC. Some phones and TVs
            can&apos;t open MKV files.
          </FormatGuideRow>
          <FormatGuideRow badge="WEBM">
            <strong className="text-[var(--text)]">
              Smallest file size, made for the web.
            </strong>{" "}
            Great for browsers and saving storage, but WhatsApp, some TVs and
            video editors may not support it.
          </FormatGuideRow>
        </ul>
      </>
    ),
  },
  {
    question: "Which audio format should I choose?",
    answer: (
      <>
        <ul className="space-y-3">
          <FormatGuideRow badge="MP3" isAudio>
            <strong className="text-[var(--text)]">Plays everywhere</strong> —
            phones, cars and old music players. 320 kbps is the best quality;
            128 kbps makes a much smaller file.
          </FormatGuideRow>
          <FormatGuideRow badge="M4A" isAudio>
            <strong className="text-[var(--text)]">
              Best for iPhone and iPad.
            </strong>{" "}
            Works perfectly with Apple Music and is slightly smaller than MP3 at
            similar quality.
          </FormatGuideRow>
          <FormatGuideRow badge="FLAC" isAudio>
            <strong className="text-[var(--text)]">
              Lossless, biggest files.
            </strong>{" "}
            For archiving your collection or listening on high-end headphones.
            It can&apos;t add quality the original video didn&apos;t have, so
            only pick it if you really want lossless.
          </FormatGuideRow>
        </ul>
        <p className="mt-3">
          Higher kbps means clearer sound and a bigger file. For everyday
          listening, MP3 at 320 kbps is the sweet spot.
        </p>
      </>
    ),
  },
  {
    question: "Which quality should I pick?",
    answer: (
      <>
        <ul className="space-y-3">
          <FormatGuideRow badge="720p">
            <strong className="text-[var(--text)]">HD, small file.</strong>{" "}
            Looks good on phones and saves data and storage.
          </FormatGuideRow>
          <FormatGuideRow badge="1080p">
            <strong className="text-[var(--text)]">
              Full HD — best balance.
            </strong>{" "}
            Sharp on phones and laptops; the right choice for most downloads.
          </FormatGuideRow>
          <FormatGuideRow badge="4K / 8K">
            <strong className="text-[var(--text)]">
              For big TVs and editing.
            </strong>{" "}
            Maximum detail, but files get very large and you need a screen that
            supports it to see the difference.
          </FormatGuideRow>
          <FormatGuideRow badge="FPS">
            <strong className="text-[var(--text)]">Frame rate.</strong> 30 fps
            is normal for most videos; 60 or 120 fps looks smoother for gaming
            and sports, when the original video has it.
          </FormatGuideRow>
        </ul>
        <p className="mt-3">
          The options you see depend on the video itself — TubeMaxx only shows
          the qualities the source actually offers.
        </p>
      </>
    ),
  },
  {
    question: "How many videos can I download? Is there a limit?",
    answer: (
      <p>
        TubeMaxx is free with generous limits: up to{" "}
        <strong className="text-[var(--text)]">100 downloads per day</strong>{" "}
        and up to{" "}
        <strong className="text-[var(--text)]">
          5 downloads running at the same time
        </strong>
        . A whole playlist counts as a single download and can contain up to{" "}
        <strong className="text-[var(--text)]">500 videos</strong>. These limits
        keep TubeMaxx fast and free for everyone — if you ever hit one, just
        wait a little and try again.
      </p>
    ),
  },
  {
    question: "Do I need an account? What about my privacy?",
    answer: (
      <>
        <p>
          <strong className="text-[var(--text)]">
            No sign-up, no login, no account
          </strong>{" "}
          — paste a link and download. That&apos;s it.
        </p>
        <p className="mt-3">
          TubeMaxx does not track you: no ads, no analytics trackers, and we
          never sell or share your data. The link you paste is used only to
          fetch the file you asked for. Your theme choice stays on your own
          device.
        </p>
      </>
    ),
  },
];

function FeedbackButton({ href, icon, iconBoxClassName, title }) {
  const body = (
    <>
      <span
        className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full ${iconBoxClassName}`}
      >
        {icon}
      </span>
      <span className="min-w-0 truncate">{title}</span>
      {href ? null : (
        <span className="shrink-0 rounded-full bg-[var(--track)] px-1.5 py-0.5 text-[11px] font-bold text-[var(--dim)]">
          Soon
        </span>
      )}
    </>
  );
  const className =
    "flex min-h-11 min-w-0 items-center justify-center gap-1.5 rounded-full bg-[var(--surface)] px-3 py-2 text-sm font-extrabold text-[var(--text)] ring-1 ring-[var(--border)]";
  return href ? (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      aria-label={`Open ${title}`}
      className={`${className} active:bg-[var(--violet-tint)]`}
    >
      {body}
    </a>
  ) : (
    <button
      type="button"
      disabled
      aria-label={`${title} link coming soon`}
      className={`${className} cursor-not-allowed opacity-80`}
    >
      {body}
    </button>
  );
}

export default function FaqSection() {
  const [openIndex, setOpenIndex] = useState(0);
  return (
    <section
      id="faq"
      aria-label="Frequently asked questions"
      className="mt-12 scroll-mt-6 lg:mt-16"
    >
      <div className="mx-auto w-full max-w-3xl">
        <h2 className="text-2xl font-black tracking-tight text-[var(--text)] lg:text-3xl">
          Frequently asked questions
        </h2>
        <p className="mt-1.5 text-sm text-[var(--dim)]">
          Which format to pick, download limits, and how your privacy is
          handled.
        </p>

        <div className="mt-5 space-y-3">
          {FAQ_ITEMS.map((item, index) => {
            const isOpen = openIndex === index;
            return (
              <div
                key={item.question}
                className="overflow-hidden rounded-3xl bg-[var(--surface)] ring-1 ring-[var(--border)]"
              >
                <button
                  type="button"
                  aria-expanded={isOpen}
                  aria-controls={`faq-panel-${index}`}
                  id={`faq-button-${index}`}
                  onClick={() => setOpenIndex(isOpen ? null : index)}
                  className="flex min-h-14 w-full items-center gap-3 px-5 py-3.5 text-left active:bg-[var(--violet-tint)]"
                >
                  <span className="min-w-0 flex-1 text-[15px] font-extrabold text-[var(--text)]">
                    {item.question}
                  </span>
                  <span
                    className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[var(--violet-tint)] text-[var(--accent-text)] transition-transform duration-300 ${
                      isOpen ? "rotate-180" : ""
                    }`}
                  >
                    <ChevronDown
                      className="h-5 w-5"
                      strokeWidth={2.5}
                      aria-hidden
                    />
                  </span>
                </button>
                {isOpen ? (
                  <div
                    id={`faq-panel-${index}`}
                    role="region"
                    aria-labelledby={`faq-button-${index}`}
                    className="px-5 pb-5 text-sm leading-relaxed text-[var(--text-soft)]"
                  >
                    {item.answer}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>

        <h3 className="mt-9 flex items-center gap-2 text-lg font-black text-[var(--text)]">
          <Bug className="h-5 w-5 text-[var(--accent-text)]" aria-hidden />
          Feedback &amp; bug reports
        </h3>
        <p className="mt-1.5 text-sm text-[var(--dim)]">
          Found a bug or have an idea? Tell us on Telegram or Reddit — it helps
          make TubeMaxx better.
        </p>
        <div className="mt-4 grid max-w-md grid-cols-2 gap-2.5">
          <FeedbackButton
            href={TELEGRAM_URL}
            icon={<Send className="h-4 w-4 text-[#229ed9]" aria-hidden />}
            iconBoxClassName="bg-[var(--blue-tint)]"
            title="Telegram"
          />
          <FeedbackButton
            href={REDDIT_URL}
            icon={
              <MessageCircle className="h-4 w-4 text-[#ff4500]" aria-hidden />
            }
            iconBoxClassName="bg-[var(--orange-tint)]"
            title="Reddit"
          />
        </div>
      </div>
    </section>
  );
}
