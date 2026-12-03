import { useEffect, useState } from "react";
import { apiFetch } from "../../lib/api";
import { money } from "./budgetView";
import "./budget.css";

type CostResponse = { status: "ok" | "unavailable"; total: number | null; cost_per_serving: number | null };

/**
 * "Estimated cost: $X ($Y/serving)" for the recipe drawer. Loads when the drawer opens and
 * stays completely quiet when prices aren't available (no store, Kroger off, unsaved recipe).
 */
export function RecipeCostLine({ recipeId }: { recipeId: string }) {
  const [cost, setCost] = useState<CostResponse | null>(null);

  useEffect(() => {
    let cancelled = false;
    setCost(null);
    (async () => {
      try {
        const res = await apiFetch(`/api/budget/recipe/${encodeURIComponent(recipeId)}/cost`);
        if (!res.ok) return;
        const data = (await res.json()) as CostResponse;
        if (!cancelled) setCost(data);
      } catch {
        /* quiet */
      }
    })();
    return () => { cancelled = true; };
  }, [recipeId]);

  if (!cost || cost.status !== "ok" || cost.total == null) return null;
  return (
    <p className="recipe-cost-line">
      Estimated cost: <strong>{money(cost.total)}</strong>
      {cost.cost_per_serving != null ? ` (${money(cost.cost_per_serving)}/serving)` : ""}
    </p>
  );
}
