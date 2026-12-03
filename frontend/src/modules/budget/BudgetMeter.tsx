import { Link } from "react-router-dom";
import { ESTIMATE_NOTE, meterHeadline, meterPercent, unavailableNote } from "./budgetView";
import type { PlanBudget } from "./budgetView";
import "./budget.css";

/**
 * The budget meter: headline, bar (green / amber / red) and the estimate note. When prices
 * can't be looked up it's one quiet line instead. Used on the plan card and the Budget page.
 */
export function BudgetMeter({ budget, compact = false }: { budget: PlanBudget | undefined | null; compact?: boolean }) {
  if (!budget) return null;
  const quiet = unavailableNote(budget);
  if (quiet) {
    return (
      <p className="budget-quiet">
        {quiet}
        {budget.reason === "no_store" ? <> · <Link to="/kroger-settings">Choose a store</Link></> : null}
      </p>
    );
  }
  const headline = meterHeadline(budget);
  if (!headline) return null;
  return (
    <div className={`budget-meter${compact ? " is-compact" : ""}`}>
      <p className={`budget-meter-headline state-${budget.state ?? "none"}`}>{headline}</p>
      {budget.budget ? (
        <div
          className={`budget-meter-bar state-${budget.state ?? "none"}`}
          role="meter"
          aria-valuemin={0}
          aria-valuemax={budget.budget}
          aria-valuenow={Math.min(budget.estimated_total ?? 0, budget.budget)}
          aria-label="Estimated groceries against budget"
        >
          <span style={{ width: `${meterPercent(budget)}%` }} />
        </div>
      ) : (
        <p className="budget-meter-hint"><Link to="/budget">Set a budget</Link> to see how this compares.</p>
      )}
      {budget.budget_source === "cap" ? <p className="budget-meter-hint">Using the cap you set for this plan.</p> : null}
      <p className="budget-meter-note">{ESTIMATE_NOTE}</p>
    </div>
  );
}
