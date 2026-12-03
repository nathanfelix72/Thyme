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

export type BudgetMeal = {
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

/** The meter header: "Estimated groceries: $86 of $120 · $34 left" (or "· $12 over"). null when prices are unavailable. */
export function meterHeadline(b: PlanBudget | undefined | null): string | null {
  if (!b || b.status !== "ok" || b.estimated_total == null) return null;
  const head = `Estimated groceries: ${money(b.estimated_total)}`;
  if (!b.budget) return head;
  const tail = b.over_by ? `${money(b.over_by)} over` : `${money(Math.max(b.remaining ?? 0, 0))} left`;
  return `${head} of ${money(b.budget)} · ${tail}`;
}

/** Share of the budget used, 0-100 (capped), for the meter bar. */
export function meterPercent(b: PlanBudget | undefined | null): number {
  if (!b || b.status !== "ok" || !b.budget || b.estimated_total == null) return 0;
  return Math.max(0, Math.min(100, Math.round((b.estimated_total / b.budget) * 100)));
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

/** "+$12": what a meal adds to the grocery bill (ingredients no other meal in the plan buys). */
export function addedCost(b: PlanBudget | undefined | null, date: string): string | null {
  const meal = b?.status === "ok" ? b.meals.find((m) => m.date === date) : undefined;
  if (!meal || meal.marginal_cost == null) return null;
  return `+${money(meal.marginal_cost)}`;
}

export function mealOnSale(b: PlanBudget | undefined | null, date: string): string[] {
  const meal = b?.status === "ok" ? b.meals.find((m) => m.date === date) : undefined;
  return meal && meal.on_sale ? meal.sale_items ?? [] : [];
}
