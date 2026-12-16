// A selectable option chip (format / quality / frame-rate / bitrate).
// `tone` is "video" (violet) or "audio" (pink) to match the active tab.

export default function Chip({
  selected,
  tone,
  onClick,
  children,
  accessibleLabel,
}) {
  const selectedClasses =
    tone === "video"
      ? "border-[var(--accent)] bg-[var(--violet-tint)] text-[var(--violet-on-tint)] ring-1 ring-[var(--accent)]"
      : "border-[var(--secondary)] bg-[var(--pink-tint)] text-[var(--pink-on-tint)] ring-1 ring-[var(--secondary)]";
  return (
    <button
      type="button"
      aria-label={accessibleLabel}
      aria-pressed={selected}
      onClick={onClick}
      className={`min-h-11 rounded-2xl border px-2 py-2.5 text-center whitespace-nowrap transition-colors ${selected ? selectedClasses : "border-[var(--border)] bg-[var(--surface-alt)] text-[var(--text)] active:bg-[var(--violet-tint)]"}`}
    >
      {children}
    </button>
  );
}
