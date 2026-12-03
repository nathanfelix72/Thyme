// Leftovers in the pantry (backend: pantry.py). Pure helpers for defaults, grouping and wording.

export const LEFTOVER_USE_BY_DAYS = 3;  // keep in step with pantry.LEFTOVER_USE_BY_DAYS

export type PantryEntry = {
  id: string;
  name: string;
  quantity: string | null;
  category: string | null;
  kind?: string | null;
  servings?: number | null;
  use_by?: string | null;
  available_on?: string | null;
  recipe_id?: string | null;
  expired?: boolean;
  expected?: boolean;
};

export const isLeftover = (item: PantryEntry): boolean => item.kind === "leftover";

function parse(date: string): Date {
  const [y, m, d] = date.split("-").map(Number);
  return new Date(y, m - 1, d);
}
function iso(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
export function addDays(date: string, days: number): string {
  const d = parse(date);
  d.setDate(d.getDate() + days);
  return iso(d);
}
export function localToday(now: Date = new Date()): string {
  return iso(now);
}

/** "Any leftovers?" starts at recipe servings minus the household, when that's positive (and the servings count people). */
export function defaultLeftoverServings(recipeServings: number | null | undefined, household: number | null | undefined, people = true): number | null {
  if (!recipeServings || !household || !people) return null;
  return recipeServings > household ? recipeServings - household : null;
}

/** Use-by default: made today, good for LEFTOVER_USE_BY_DAYS more days. */
export function defaultUseBy(madeOn: string): string {
  return addDays(madeOn, LEFTOVER_USE_BY_DAYS);
}

/** Leftovers sorted by soonest use-by (then name); everything else is the ingredient list. */
export function splitPantry(items: PantryEntry[]): { ingredients: PantryEntry[]; leftovers: PantryEntry[] } {
  const leftovers = items
    .filter(isLeftover)
    .sort((a, b) => (a.use_by ?? "9999").localeCompare(b.use_by ?? "9999") || a.name.localeCompare(b.name));
  return { ingredients: items.filter((i) => !isLeftover(i)), leftovers };
}

function short(date: string): string {
  return parse(date).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}

/** "Use by Fri, Mar 8 (2 days left)", "Expired Mar 2", "Ready Tue, Mar 5". */
export function expiryLabel(item: PantryEntry, today: string): string {
  if (item.expected && item.available_on) return `Ready ${short(item.available_on)}`;
  if (!item.use_by) return "";
  if (item.expired || item.use_by < today) return `Expired ${short(item.use_by)}`;
  const left = Math.round((parse(item.use_by).getTime() - parse(today).getTime()) / 86400000);
  return `Use by ${short(item.use_by)} (${left === 0 ? "today" : left === 1 ? "1 day left" : `${left} days left`})`;
}
