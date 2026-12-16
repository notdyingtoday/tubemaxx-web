// Top bar: back button (on options/settings), TubeMaxx logo, and the
// Help/FAQ, Settings (gear) and light/dark toggle buttons.

import {
  ChevronLeft,
  CircleHelp,
  History,
  Moon,
  Settings,
  Sun,
  Zap,
} from "lucide-react";

export default function Header({
  onBack,
  isDarkTheme,
  onToggleTheme,
  onOpenSettings,
  onOpenFaq,
  onOpenChangelog,
}) {
  return (
    <header className="flex items-center gap-2 py-4">
      {onBack ? (
        <button
          type="button"
          aria-label="Back"
          onClick={onBack}
          className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[var(--surface)] text-[var(--text)] shadow-sm ring-1 ring-[var(--border)] active:bg-[var(--violet-tint)]"
        >
          <ChevronLeft className="h-5 w-5" strokeWidth={2.5} />
        </button>
      ) : null}
      <div className="flex items-center gap-1.5">
        <Zap
          className="h-7 w-7 fill-[var(--accent)] text-[var(--accent-text)]"
          aria-hidden
        />
        <span className="text-xl font-black tracking-tight text-[var(--text)]">
          TubeMaxx
        </span>
      </div>
      <button
        type="button"
        aria-label="Help and FAQ"
        onClick={onOpenFaq}
        className="ml-auto flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-[var(--text-soft)] active:bg-[var(--violet-tint)]"
      >
        <CircleHelp className="h-6 w-6" strokeWidth={2} aria-hidden />
      </button>
      <button
        type="button"
        aria-label="Changelog"
        onClick={onOpenChangelog}
        className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-[var(--text-soft)] active:bg-[var(--violet-tint)]"
      >
        <History className="h-6 w-6" strokeWidth={2} aria-hidden />
      </button>
      <button
        type="button"
        aria-label="Settings"
        onClick={onOpenSettings}
        className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-[var(--text-soft)] active:bg-[var(--violet-tint)]"
      >
        <Settings className="h-6 w-6" strokeWidth={2} aria-hidden />
      </button>
      <button
        type="button"
        aria-label={
          isDarkTheme ? "Switch to light mode" : "Switch to dark mode"
        }
        aria-pressed={isDarkTheme}
        onClick={onToggleTheme}
        className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-[var(--text-soft)] active:bg-[var(--violet-tint)]"
      >
        {isDarkTheme ? (
          <Sun className="h-6 w-6" strokeWidth={2} aria-hidden />
        ) : (
          <Moon className="h-6 w-6" strokeWidth={2} aria-hidden />
        )}
      </button>
    </header>
  );
}
