// The 12 colour themes and remembering the user's choice.
//
// Each theme has a light/dark `pair`: the header sun/moon button flips to
// the pair, so Violet <-> Midnight Violet, Ocean <-> Deep Ocean, and so on.
// The actual colours live in ../themes.css under [data-theme="<id>"].

export const THEMES = [
  {
    id: "violet-light",
    name: "Violet",
    mode: "light",
    pair: "violet-dark",
  },
  {
    id: "violet-dark",
    name: "Midnight Violet",
    mode: "dark",
    pair: "violet-light",
  },
  {
    id: "ocean-light",
    name: "Ocean",
    mode: "light",
    pair: "ocean-dark",
  },
  {
    id: "ocean-dark",
    name: "Deep Ocean",
    mode: "dark",
    pair: "ocean-light",
  },
  {
    id: "forest-light",
    name: "Forest",
    mode: "light",
    pair: "forest-dark",
  },
  {
    id: "forest-dark",
    name: "Emerald Night",
    mode: "dark",
    pair: "forest-light",
  },
  {
    id: "sunset-light",
    name: "Sunset",
    mode: "light",
    pair: "sunset-dark",
  },
  {
    id: "sunset-dark",
    name: "Ember",
    mode: "dark",
    pair: "sunset-light",
  },
  {
    id: "rose-light",
    name: "Rose",
    mode: "light",
    pair: "rose-dark",
  },
  {
    id: "rose-dark",
    name: "Plum Noir",
    mode: "dark",
    pair: "rose-light",
  },
  {
    id: "mono-light",
    name: "Paper Mono",
    mode: "light",
    pair: "mono-dark",
  },
  {
    id: "mono-dark",
    name: "AMOLED",
    mode: "dark",
    pair: "mono-light",
  },
];

export function isThemeId(value) {
  return value != null && THEMES.some((theme) => theme.id === value);
}
export function loadSavedTheme() {
  try {
    const saved = localStorage.getItem("tubemaxx-theme");
    if (isThemeId(saved)) return saved;
    const legacy = localStorage.getItem("flash-downloader-theme");
    if (legacy === "dark") return "violet-dark";
    if (legacy === "light") return "violet-light";
  } catch {
    /* ignore */
  }
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches
    ? "violet-dark"
    : "violet-light";
}
