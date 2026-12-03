// The Plan page's requests. The planner is the shop planner (/api/shop/plan/*); the calendar layer is /api/plan/*.
import { apiFetch } from "../../lib/api";
import type { ImageSource } from "../rag/RecipeImage";
import { planError } from "./planView.ts";
import type { Debate, Review, WeekOverview } from "./planView.ts";

export type Reply<T> = { ok: true; body: T } | { ok: false; status: number | null; text: string; expired: boolean; needsAi: boolean };

async function call<T>(path: string, init?: RequestInit): Promise<Reply<T>> {
  try {
    const res = await apiFetch(path, init);
    const body = await res.json().catch(() => null);
    if (res.ok && body) return { ok: true, body: body as T };
    const err = planError(res.status, body?.detail);
    return { ok: false, status: res.status, ...err };
  } catch {
    return { ok: false, status: null, text: "Could not reach Thyme. Check your connection and try again.", expired: false, needsAi: false };
  }
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const getWeek = (start: string, timezone: string) =>
  call<WeekOverview>(`/api/plan/week?start=${encodeURIComponent(start)}&timezone_name=${encodeURIComponent(timezone)}`);

export const reviewPlan = (body: unknown) => call<Review>("/api/plan/review", post(body));

export const startShortlist = (body: unknown) => call<{ shortlist_id: string }>("/api/shop/plan/shortlist", post(body));

export const startDebate = (shortlistId: string, request: string) =>
  call<Debate>("/api/shop/plan/debate", post({ shortlist_id: shortlistId, request }));

export const pollDebate = (id: string) => call<Debate>(`/api/shop/plan/debate/${encodeURIComponent(id)}`);

export const reviseDebate = (id: string, message: string) =>
  call<Debate>(`/api/shop/plan/debate/${encodeURIComponent(id)}/revise`, post({ message }));

export type PlanRecipe = ImageSource & { recipe_id: string };

export async function listRecipes(): Promise<PlanRecipe[]> {
  const res = await call<{ recipes: PlanRecipe[] }>("/api/recipes/list");
  return res.ok ? res.body.recipes : [];
}

export type PriorityOption = { id: string; label: string; group: string; available: boolean };
export const getOptions = () => call<{ priorities: PriorityOption[]; default_servings: number }>("/api/shop/plan/options");
