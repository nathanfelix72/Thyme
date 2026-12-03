import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import type { PlanBudget } from "../budget/budgetView";
import { isoDate, listLine, parseDate, sundayOf } from "./planView.ts";

/** After "Add to calendar": the grocery list for the week's confirmed dinners, the same one the Budget page shows. */
export function ShoppingCard({ date, timezone }: { date: string; timezone: string }) {
  const week = isoDate(sundayOf(parseDate(date)));
  const [budget, setBudget] = useState<PlanBudget | null>(null);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    let live = true;
    void apiFetch(`/api/budget/week?start=${week}&timezone_name=${encodeURIComponent(timezone)}`)
      .then((r) => (r.ok ? (r.json() as Promise<{ budget: PlanBudget }>) : null))
      .then((body) => live && setBudget(body?.budget ?? null))
      .catch(() => undefined)
      .finally(() => live && setLoaded(true));
    return () => {
      live = false;
    };
  }, [week, timezone]);

  return (
    <section className="plan-list-card" aria-label="Shopping list">
      <div>
        <h3>{loaded ? "Shopping list ready" : "Building your shopping list…"}</h3>
        <p>{loaded ? listLine(budget) : "Reading this week's dinners from your calendar."}</p>
      </div>
      <div className="plan-list-card__actions">
        <Link className="plan-btn plan-btn--quiet" to={`/budget?week=${week}#grocery-list`}>See the list</Link>
      </div>
    </section>
  );
}
