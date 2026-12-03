// "Add to Kroger cart" for a week's shopping list: the lines to buy, split into orders of at most 40, each order
// handed to the shop module's order window as a recipe-like object. Free of React so `npm test` covers it.
import type { PlanBudget } from "./budgetView";

/** Most items one order can take (the order window's limit). */
export const ORDER_SIZE = 40;

export type OrderLine = { name: string; packages: number; meals: string[]; draft: boolean };
export type Batch = { n: number; from: number; lines: OrderLine[]; id: string };

/** What to buy: the week's priced and unpriced ingredients (pantry items are already left out), from the meals on
 *  the calendar plus any draft. An ingredient both need is ordered once, with the larger number of packages. */
export function orderLines(confirmed: PlanBudget | null | undefined, draft: PlanBudget | null | undefined): OrderLine[] {
  const lines = new Map<string, OrderLine>();
  for (const [budget, isDraft] of [[confirmed, false], [draft, true]] as const) {
    if (budget?.status !== "ok") continue;
    const found = [
      ...budget.grocery.map((g) => ({ name: g.name, packages: g.multiplier ?? 1, meals: g.meals })),
      ...budget.unpriced.map((u) => ({ name: u.name, packages: 1, meals: u.meal ? [u.meal] : [] })),
    ];
    for (const item of found) {
      const key = item.name.trim().toLowerCase();
      const had = lines.get(key);
      if (!had) lines.set(key, { ...item, meals: [...new Set(item.meals)], draft: isDraft });
      else {
        had.packages = Math.max(had.packages, item.packages);
        had.meals = [...new Set([...had.meals, ...item.meals])];
      }
    }
  }
  return [...lines.values()].sort((a, b) => a.name.localeCompare(b.name));
}

/** A short, stable hash, so a changed list starts a new order. */
function listKey(names: string[]): string {
  let h = 0;
  for (const ch of names.join("|")) h = (h * 31 + ch.charCodeAt(0)) | 0;
  return (h >>> 0).toString(36);
}

export function batchesFor(lines: OrderLine[], week: string): Batch[] {
  const out: Batch[] = [];
  for (let i = 0; i < lines.length; i += ORDER_SIZE) {
    const part = lines.slice(i, i + ORDER_SIZE);
    out.push({ n: out.length + 1, from: i + 1, lines: part, id: `week-${week}-${out.length + 1}-${listKey(part.map((l) => l.name))}` });
  }
  return out;
}

type RunLike = { items: { ingredient: string; status: string }[] } | null | undefined;

/** `total`: the lines in the order. The order window leaves staples (and your exclusions) unchecked, so the run can
 *  hold fewer. Nothing added or skipped yet means the order hasn't started, even if products were looked up. */
export function batchState(run: RunLike, total: number): { label: string; done: boolean; started: boolean } {
  const idle = { label: "Not ordered yet", done: false, started: false };
  if (!run) return idle;
  const added = run.items.filter((i) => i.status === "added").length;
  const settled = run.items.filter((i) => i.status === "added" || i.status === "skipped").length;
  if (run.items.length && settled === run.items.length) return { label: `Done: ${added} added to your cart`, done: true, started: true };
  return settled ? { label: `${added} of ${total} added so far`, done: false, started: true } : idle;
}

/** Ingredient name (lower case) -> "added" or "skipped". An order shows each line as "quantity unit name", so match on
 *  how it ends; what the Thyme cart already holds counts as added too. */
export function cartMarks(batches: Batch[], runs: Record<string, RunLike>, cartIngredients: string[]): Map<string, "added" | "skipped"> {
  const marks = new Map<string, "added" | "skipped">();
  for (const name of cartIngredients) marks.set(name.trim().toLowerCase(), "added");
  for (const batch of batches) {
    for (const item of runs[batch.id]?.items ?? []) {
      if (item.status !== "added" && item.status !== "skipped") continue;
      const text = item.ingredient.toLowerCase();
      // the longest name that fits, so "green onions" isn't marked as "onions"
      const line = batch.lines.filter((l) => text.endsWith(l.name.toLowerCase())).sort((a, b) => b.name.length - a.name.length)[0];
      if (line && !(item.status === "skipped" && marks.get(line.name.toLowerCase()) === "added")) marks.set(line.name.toLowerCase(), item.status);
    }
  }
  return marks;
}

export type ModelSettings = { provider: string; task_providers?: Record<string, string | null>; has_openai_key?: boolean; has_anthropic_key?: boolean };

/** The name of the provider the shopping agent would use but has no key for; null when it can run. */
export function missingModel(settings: ModelSettings | null | undefined): "OpenAI" | "Anthropic" | null {
  if (!settings) return null;
  const provider = settings.task_providers?.shop_agent ?? settings.provider;
  if (provider === "openai" && !settings.has_openai_key) return "OpenAI";
  if (provider === "anthropic" && !settings.has_anthropic_key) return "Anthropic";
  return null;
}
