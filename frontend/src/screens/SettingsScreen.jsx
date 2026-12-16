// Settings screen. For now it only contains the theme picker: all 12
// themes as preview cards. Tapping one applies it everywhere and the
// choice is remembered (see lib/themes.js). There is deliberately no
// download-location setting — Save always uses the browser Downloads
// folder.

import { Check } from "lucide-react";
import { THEMES } from "../lib/themes";

export default function SettingsScreen({ selectedThemeId, onSelectTheme }) {
  return (
    <main id="main-content" className="screen-transition">
      <h1 className="text-3xl font-black tracking-tight text-[var(--text)]">
        Settings
      </h1>
      <section aria-label="Theme" className="mt-7">
        <h2 className="text-lg font-black text-[var(--text)]">Theme</h2>
        <p className="mt-1 text-sm font-medium text-[var(--dim)]">
          {THEMES.length}
          {" themes \u2014 tap one to apply it everywhere."}
        </p>
        <div
          role="radiogroup"
          aria-label="Theme"
          className="mt-3.5 grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6"
        >
          {THEMES.map((option) => {
            const selected = option.id === selectedThemeId;
            return (
              <button
                key={option.id}
                type="button"
                role="radio"
                aria-checked={selected}
                aria-label={`Use ${option.name} theme`}
                onClick={() => onSelectTheme(option.id)}
                className={`overflow-hidden rounded-3xl border bg-[var(--surface)] text-left shadow-sm transition-colors ${selected ? "border-[var(--accent)] ring-2 ring-[var(--accent)]" : "border-[var(--border)]"}`}
              >
                <span
                  data-theme={option.id}
                  className="block bg-[var(--bg)] p-3"
                >
                  <span className="flex items-center gap-1.5">
                    <span className="h-3.5 w-3.5 rounded-full bg-[var(--accent)]" />
                    <span className="h-2 w-10 rounded-full bg-[var(--text)]" />
                    {selected ? (
                      <span className="ml-auto flex h-5 w-5 items-center justify-center rounded-full bg-[var(--accent)] text-[var(--on-accent)]">
                        <Check
                          className="h-3.5 w-3.5"
                          strokeWidth={3}
                          aria-hidden
                        />
                      </span>
                    ) : null}
                  </span>
                  <span className="mt-2.5 block rounded-xl bg-[var(--surface)] p-2 ring-1 ring-[var(--border)]">
                    <span className="block h-2 w-3/4 rounded-full bg-[var(--track)]" />
                    <span className="mt-1.5 block h-2 w-1/2 rounded-full bg-[var(--track)]" />
                    <span className="mt-2.5 flex gap-1.5">
                      <span className="h-4 flex-1 rounded-md bg-[var(--accent)]" />
                      <span className="h-4 flex-1 rounded-md bg-[var(--secondary)]" />
                    </span>
                  </span>
                </span>
                <span className="flex items-baseline justify-between gap-2 px-3.5 py-2.5">
                  <span className="truncate text-sm font-bold text-[var(--text)]">
                    {option.name}
                  </span>
                  <span className="shrink-0 text-[11px] font-bold text-[var(--dim)] uppercase">
                    {option.mode}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </section>
    </main>
  );
}
