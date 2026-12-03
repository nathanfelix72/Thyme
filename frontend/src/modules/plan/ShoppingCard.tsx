import { Link } from "react-router-dom";
import type { MealPlan } from "./planView.ts";

/** After "Add to calendar": the Budget page builds the week's grocery list from the confirmed meals. */
export function ShoppingCard({ plan, start }: { plan: MealPlan; start: string }) {
  const items = plan.budget?.status === "ok" ? plan.budget.grocery.length : 0;
  return (
    <section className="plan-list-card" aria-label="Shopping list">
      <div>
        <h3>Shopping list ready</h3>
        <p>{items ? `${items} item${items === 1 ? "" : "s"} for the week of ${start}` : "Built from the dinners on your calendar"}</p>
      </div>
      <div className="plan-list-card__actions">
        <Link className="plan-btn plan-btn--quiet" to="/budget">See the list</Link>
      </div>
    </section>
  );
}
