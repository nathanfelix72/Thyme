// Prep styles on a recipe (backend: recipes/prep_style.py). The busy-day planner uses them.

export const PREP_STYLES = ["slow_cooker", "pressure_cooker", "make_ahead", "quick", "freezer"] as const;
export type PrepStyle = (typeof PREP_STYLES)[number];

export const PREP_STYLE_LABELS: Record<PrepStyle, string> = {
  slow_cooker: "Slow cooker",
  pressure_cooker: "Pressure cooker",
  make_ahead: "Make ahead",
  quick: "Quick",
  freezer: "Freezer-friendly",
};

export const PREP_STYLE_HINTS: Record<PrepStyle, string> = {
  slow_cooker: "Cooks by itself for hours: only the prep needs you",
  pressure_cooker: "Instant Pot or similar",
  make_ahead: "Can be prepared a day ahead, then reheated or baked",
  quick: "Up to 15 minutes of your time, little or no cooking",
  freezer: "Freezes well",
};

export type Planning = { prep_styles: PrepStyle[]; hands_on_minutes: number | null; automatic: boolean };

/** What the editor starts with, from the server's `planning` (stored values, or the derived ones when automatic). */
export function draftFromPlanning(planning: Planning | undefined): { auto: boolean; styles: PrepStyle[]; handsOn: string } {
  return {
    auto: planning?.automatic ?? true,
    styles: [...(planning?.prep_styles ?? [])],
    handsOn: planning?.hands_on_minutes != null ? String(planning.hands_on_minutes) : "",
  };
}

/** The fields to PUT: automatic sends nulls (back to derived); otherwise exactly what's ticked (an empty list means "none apply"). */
export function planningPayload(draft: { auto: boolean; styles: PrepStyle[]; handsOn: string }): { prep_styles: PrepStyle[] | null; hands_on_minutes: number | null } {
  if (draft.auto) return { prep_styles: null, hands_on_minutes: null };
  const minutes = Number.parseInt(draft.handsOn.trim(), 10);
  return {
    prep_styles: PREP_STYLES.filter((s) => draft.styles.includes(s)),
    hands_on_minutes: Number.isFinite(minutes) && minutes >= 1 ? Math.min(minutes, 1440) : null,
  };
}

export function toggleStyle(styles: PrepStyle[], style: PrepStyle): PrepStyle[] {
  return PREP_STYLES.filter((s) => (s === style ? !styles.includes(s) : styles.includes(s)));
}
