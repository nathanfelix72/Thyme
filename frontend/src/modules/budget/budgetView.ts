// Pure helpers for showing a plan's budget summary (backend: budget/planning.py).
// Kept free of React so `npm test` can cover the wording and the over-budget rule.

export type GroceryLine = {
  ingredient_id: string;
  name: string;
  product: string | null;
  size: string | null;
  price: number;
  regular_price: number | null;
  on_sale: boolean;
  meals: string[];
  /** 2 when a double batch buys a second package (shown as ×2); the price is already for all of them. */
  multiplier?: number;
};

type BudgetMeal = {
  date?: string | null;
  recipe_id?: string | null;
  meal_name?: string;
  cost: number | null;
  marginal_cost: number | null;
  on_sale: boolean;
  sale_items?: string[];
};

export type PlanBudget = {
  status: "ok" | "unavailable";
  reason: "not_configured" | "no_store" | "lookup_failed" | "no_calendar" | null;
  message: string | null;
  budget: number | null;
  budget_source: "settings" | "cap" | null;
  estimated_total: number | null;
  remaining: number | null;
  over_by: number | null;
  state: "green" | "amber" | "red" | null;
  meals: BudgetMeal[];
  sale_items: string[];
  unpriced: { name: string; reason: string; meal?: string }[];
  grocery: GroceryLine[];
  in_pantry: { name: string; meals: string[] }[];
  store_name: string | null;
};

export const ESTIMATE_NOTE = "Estimate uses the lowest price for each item; your cart follows your shopping preference.";

/** "$86" for whole dollars, "$86.50" otherwise. */
export function money(value: number): string {
  const rounded = Math.round(value * 100) / 100;
  return Number.isInteger(rounded)
    ? `$${rounded.toLocaleString("en-US")}`
    : `$${rounded.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** The quiet note shown instead of a meter when prices can't be looked up. */
export function unavailableNote(b: PlanBudget | undefined | null): string | null {
  if (!b || b.status !== "unavailable") return null;
  if (b.reason === "no_store") return "Prices unavailable — choose a store";
  return b.message || "Prices unavailable";
}

/** The warning shown at confirmation when the plan is over budget; null when it's fine (or unknown). */
export function overBudgetNotice(b: PlanBudget | undefined | null): string | null {
  if (!b || b.status !== "ok" || !b.over_by || !b.budget) return null;
  const what = b.budget_source === "cap" ? "cap for this plan" : "weekly budget";
  return `This plan is ${money(b.over_by)} over your ${money(b.budget)} ${what}`;
}

export type BudgetPeriod = "weekly" | "monthly";
export const WEEKS_PER_MONTH = 4.33;

/** The header box: "Weekly budget $120", or the monthly amount plus "about $X a week". */
export function budgetLines(amount: number, period: BudgetPeriod): { title: string; amount: string; weekly: string | null } {
  return period === "monthly"
    ? { title: "Monthly budget", amount: money(amount), weekly: `about ${money(Math.round((amount / WEEKS_PER_MONTH) * 100) / 100)} a week` }
    : { title: "Weekly budget", amount: money(amount), weekly: null };
}

// ---- the hero card ---------------------------------------------------------------------------------

export const CLOSE_FRACTION = 0.85; // the amber point, as in budget/planning.py

export type HeroState = "on-track" | "close" | "over" | "none";

export type Hero = {
  budget: number | null;
  spent: number;
  inCart: number;
  /** The planned estimate not yet covered by what's spent or in the cart (never counted twice). */
  toBuy: number;
  committed: number;
  /** Budget minus everything above; negative when over. null without a budget. */
  left: number | null;
  state: HeroState;
};

const cents = (value: number): number => Math.round(value * 100) / 100;

export function heroSummary(input: { budget: number | null; planned: number | null; spent: number; inCart: number }): Hero {
  const { budget, planned, spent, inCart } = input;
  const toBuy = planned == null ? 0 : cents(Math.max(0, planned - spent - inCart));
  const committed = cents(spent + inCart + toBuy);
  const left = budget ? cents(budget - committed) : null;
  const state: HeroState = !budget ? "none" : committed > budget + 0.004 ? "over" : committed >= budget * CLOSE_FRACTION ? "close" : "on-track";
  return { budget: budget || null, spent: cents(spent), inCart: cents(inCart), toBuy, committed, left, state };
}

export const STATE_WORDS: Record<Exclude<HeroState, "none">, string> = {
  "on-track": "On track", close: "Close to your budget", over: "Over budget",
};

/** The big number: "$24 left", "$12 over", or "$86 planned" without a budget. */
export function heroNumber(hero: Hero): string {
  if (hero.left == null) return `${money(hero.committed)} planned`;
  return hero.left < 0 ? `${money(-hero.left)} over` : `${money(hero.left)} left`;
}

export type Segment = { id: "spent" | "cart" | "buy" | "left"; label: string; value: number; percent: number };

/** The one stacked bar, and its key. When over budget the bar is the whole of what's committed. */
export function segments(hero: Hero): Segment[] {
  const total = Math.max(hero.budget ?? 0, hero.committed) || 1;
  const parts: Omit<Segment, "percent">[] = [
    { id: "spent", label: "Spent", value: hero.spent },
    { id: "cart", label: "In cart", value: hero.inCart },
    { id: "buy", label: "Still to buy", value: hero.toBuy },
    { id: "left", label: "Left", value: Math.max(0, hero.left ?? 0) },
  ];
  return parts.map((p) => ({ ...p, percent: cents((p.value / total) * 100) }));
}

export const meterLabel = (hero: Hero): string =>
  `${segments(hero).map((s) => `${s.label} ${money(s.value)}`).join(", ")}${hero.budget ? `, of ${money(hero.budget)}` : ""}`;

/** What on-sale items save against their regular price; null when there's no sale data. */
export function salesSaved(grocery: GroceryLine[]): number | null {
  const saved = grocery.reduce((sum, line) => (line.on_sale && line.regular_price ? sum + Math.max(0, line.regular_price - line.price) : sum), 0);
  return saved > 0.004 ? cents(saved) : null;
}

/** "5 dinners for 4, at Kroger prices" (lunches too when there are any). */
export function plannedLine(dinners: number, lunches: number, people: number | null): string {
  if (!dinners && !lunches) return "Nothing planned yet";
  const meals = [`${dinners} dinner${dinners === 1 ? "" : "s"}`, ...(lunches ? [`${lunches} lunch${lunches === 1 ? "" : "es"}`] : [])].join(" and ");
  return `${meals}${people ? ` for ${people}` : ""}, at Kroger prices`;
}

/** "45 min", "2.5 hr". */
export function duration(minutes: number): string {
  return minutes < 60 ? `${Math.round(minutes)} min` : `${Math.round((minutes / 60) * 10) / 10} hr`;
}

// ---- the two columns -------------------------------------------------------------------------------

export const SHOWN_ITEMS = 6;

/** "for Mon, Tue": the days of the meals that need an ingredient (its meal names when a day isn't known). */
export function neededFor(mealNames: string[], events: { date: string; meal_name: string }[]): string {
  const days = events.filter((e) => mealNames.includes(e.meal_name)).map((e) => e.date).sort();
  const words = [...new Set(days)].map((d) => {
    const [y, m, day] = d.split("-").map(Number);
    return new Date(y, m - 1, day).toLocaleDateString("en-US", { weekday: "short" });
  });
  const list = words.length ? words : [...new Set(mealNames)];
  return list.length ? `for ${list.join(", ")}` : "";
}

/** True when the meals' own costs add up to more than the total, because shared ingredients are bought once. */
export function sharesIngredients(costs: (number | null)[], total: number | null): boolean {
  return total != null && costs.reduce<number>((sum, c) => sum + (c ?? 0), 0) > total + 0.05;
}
