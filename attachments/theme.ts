// The cards' look: message-ui's own (zinc, Inter), with the panel's accents for data.
export const T = {
  bg: "#18181b",
  panel: "#27272a",
  border: "#3f3f46",
  text: "#fafafa",
  muted: "#a1a1aa",
  faint: "#71717a",
  ok: "#4ade80",
  warn: "#fbbf24",
  bad: "#f87171",
  busy: "#60a5fa",
  palette: ["#7aa2ff", "#2dd4bf", "#bc8cff", "#34d399", "#f472b6", "#fbbf24", "#60a5fa", "#fb7185"],
};
export const card = { padding: 24, backgroundColor: T.bg, borderRadius: 24, width: "100%", height: "100%" } as const;
// withUnit: a value with its unit as people write them, "180 tickets", "2100 USD", "49%". A model sends the unit bare
// ("tickets", "USD"), so a unit that starts with a letter gets a space; one that brings its own (" GB") is kept as is.
export const withUnit = (v: string | number, unit = "") => `${v}${/^\p{L}/u.test(unit) ? " " : ""}${unit}`;
