// Wording for the "time saved" stat. The numbers come from the server (budget/timesaved.py), which is
// the one place the baseline assumptions live; these helpers only turn them into sentences.

export type Assumption = { label: string; minutes: number; per: string };
export type TimeSavedStat = { minutes_planned: number; minutes_saved: number; assumptions: Assumption[] };
export type MonthTotals = { month: string; sessions: number; meals_planned: number; minutes_planned: number; minutes_saved: number; assumptions: Assumption[] };

/** Whole minutes, at least 1 ("under a minute" would read oddly next to "saved"). */
export function minutesLabel(minutes: number): string {
  return `${Math.max(1, Math.round(minutes))} min`;
}

/** "Thyme planned your week in 4 min (about 66 min saved)". null without a stat; no "saved" part when nothing was saved. */
export function timeSavedLine(stat: TimeSavedStat | null | undefined): string | null {
  if (!stat) return null;
  const planned = `Thyme planned your week in ${minutesLabel(stat.minutes_planned)}`;
  return stat.minutes_saved > 0 ? `${planned} (about ${stat.minutes_saved} min saved)` : planned;
}

/** Only after a plan has actually been approved (and the server has logged it). */
export function showTimeSaved(approved: boolean, stat: TimeSavedStat | null | undefined): boolean {
  return approved && timeSavedLine(stat) !== null;
}

/** The tooltip lines: "Choosing each dinner: 10 min per meal". */
export function assumptionLines(assumptions: Assumption[]): string[] {
  return assumptions.map((a) => `${a.label}: ${a.minutes} min per ${a.per}`);
}

/** "Time saved this month: about 120 min across 3 plans". null when nothing has been planned. */
export function monthLine(totals: MonthTotals | null | undefined): string | null {
  if (!totals || totals.sessions === 0) return null;
  const plans = `${totals.sessions} ${totals.sessions === 1 ? "plan" : "plans"}`;
  return `Time saved this month: about ${totals.minutes_saved} min across ${plans}`;
}

/** The browser's local calendar date and month, as the server logs them. */
export function localDate(now: Date = new Date()): string {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}
export function localMonth(now: Date = new Date()): string {
  return localDate(now).slice(0, 7);
}
