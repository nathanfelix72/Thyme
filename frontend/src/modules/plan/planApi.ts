// The Plan page's requests. The planner is the conversational planner (/api/calendar/chat); the week strip is
// /api/plan/week.
import { apiFetch } from "../../lib/api";
import type { ImageSource } from "../rag/RecipeImage";
import { planError } from "./planView.ts";
import type { BudgetWeek } from "./weekView.ts";
import type { ChatReply, ChatTurn, PlanSettings, WeekOverview } from "./planView.ts";

export type Reply<T> = { ok: true; body: T } | { ok: false; text: string };

async function call<T>(path: string, init?: RequestInit): Promise<Reply<T>> {
  try {
    const res = await apiFetch(path, init);
    const body = await res.json().catch(() => null);
    if (res.ok && body) return { ok: true, body: body as T };
    return { ok: false, text: planError(res.status, body?.detail) };
  } catch {
    return { ok: false, text: planError(null, null) };
  }
}

export const getWeek = (start: string, timezone: string) =>
  call<WeekOverview>(`/api/plan/week?start=${encodeURIComponent(start)}&timezone_name=${encodeURIComponent(timezone)}`);

export const sendChat = (message: string, timezone: string, history: ChatTurn[], settings: PlanSettings | null) =>
  call<ChatReply>("/api/calendar/chat", { method: "POST", body: JSON.stringify({ message, timezone_name: timezone, history, settings }) });

export type PlanRecipe = ImageSource & { recipe_id: string };

export async function listRecipes(): Promise<PlanRecipe[]> {
  const res = await call<{ recipes: PlanRecipe[] }>("/api/recipes/list");
  return res.ok ? res.body.recipes : [];
}

let warmedAt = 0;
const WARM_FOR_MS = 5 * 60 * 1000;

/** Load the local model before the first request (best effort). Once per visit: React runs mount effects twice in
 *  development, and a recent warm-up is still good. */
export function warmUp(): void {
  if (Date.now() - warmedAt < WARM_FOR_MS) return;
  warmedAt = Date.now();
  void call("/api/plan/warmup", { method: "POST" });
}

export const getBudgetWeek = (start: string, timezone: string) =>
  call<BudgetWeek>(`/api/budget/week?start=${encodeURIComponent(start)}&timezone_name=${encodeURIComponent(timezone)}`);
