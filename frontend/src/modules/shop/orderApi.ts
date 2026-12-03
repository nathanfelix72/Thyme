import { apiFetch } from "../../lib/api";
import { errorDetail } from "../rag/helpers";

export type Product = {
  upc: string;
  name: string;
  brand: string;
  size: string;
  price: number | null;
  in_stock: boolean | null;
  image_url: string | null;
  unit_price: string | null;
  store_brand: boolean;
  excluded_because: string | null;
  /** "On sale: Kroger Cheese $2.99 with card" when it's on this week's ad. */
  on_sale?: string | null;
};

export type ItemStatus =
  | "queued"
  | "searching"
  | "pending"
  | "approved"
  | "skipped"
  | "adding"
  | "added"
  | "unknown";

export type Coverage = {
  enough: boolean;
  packages_needed: number;
  share: number;
  total_price: number | null;
  need: string;
  have: string;
  estimate: boolean;
};

export type Need = {
  food: string;
  form: string;
  amount: number | null;
  unit: string;
  must_have: string[];
  uncertain: string;
};

export type OrderItem = {
  pos: number;
  ingredient: string;
  status: ItemStatus;
  version: number;
  agent_status: "proposed" | "no_match" | "needs_choice" | "failed" | null;
  reason: string;
  note: string | null;
  product: Product | null;
  quantity: number;
  alternatives: Product[];
  retries_left: number;
  need: Need | null;
  coverage: Coverage | null;
  confidence: "high" | "medium" | "low" | null;
  quantity_reason: string;
  tradeoff: string;
  better_deal: string;
  alternative_notes: Record<string, string>;
  steps: { tool: string; detail: string; error: boolean }[];
};

export type Run = {
  id: string;
  title: string;
  modality: "PICKUP" | "DELIVERY";
  searching: boolean;
  approved_total: number;
  items: OrderItem[];
  /** False: this week's sales hadn't been checked when the order started. */
  sales_checked: boolean;
};

export type AddResult = {
  added: number;
  sent_back: number;
  unknown: number;
  message: string;
  run: Run;
};

export type KrogerStatus = {
  configured: boolean;
  connected: boolean;
  store: { location_id: string; name: string; address: string } | null;
};

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export async function shopRequest<T>(path: string, body?: unknown): Promise<T> {
  const res = await apiFetch(
    path,
    body === undefined
      ? undefined
      : { method: "POST", body: JSON.stringify(body) },
  );
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    throw new ApiError(
      errorDetail(data, "Something went wrong. Try again."),
      res.status,
    );
  }
  return data as T;
}

export function money(value: number | null): string {
  return value == null ? "Price unknown" : `$${value.toFixed(2)}`;
}

// Remembers the run for a recipe so closing the popup keeps your decisions.
const runKey = (recipeId: string) => `thyme-order-${recipeId}`;

export function rememberedRun(recipeId: string): string | null {
  try {
    return sessionStorage.getItem(runKey(recipeId));
  } catch {
    return null;
  }
}

export function rememberRun(recipeId: string, runId: string | null): void {
  try {
    if (runId) sessionStorage.setItem(runKey(recipeId), runId);
    else sessionStorage.removeItem(runKey(recipeId));
  } catch {
    /* private window: the run just isn't remembered */
  }
}

/** Checkable: found, and not added yet. */
export function isCheckable(item: OrderItem): boolean {
  return ["pending", "approved"].includes(item.status) && item.product != null;
}

/** Checked unless the agent isn't sure or it matches an excluded ingredient. */
export function checkedByDefault(item: OrderItem): boolean {
  return item.confidence !== "low" && !item.product?.excluded_because;
}
