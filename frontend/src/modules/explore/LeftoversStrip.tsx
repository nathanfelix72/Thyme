import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { leftoversStrip } from "./exploreView";
import type { PantryEntry } from "./exploreView";

function localToday(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** Leftovers in the pantry that are still good, soonest use-by first (at most two, then "+N more"). Hidden when there are none. */
export function LeftoversStrip() {
  const [items, setItems] = useState<PantryEntry[]>([]);
  const today = localToday();

  useEffect(() => {
    let cancelled = false;
    apiFetch(`/api/pantry?today=${today}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => { if (!cancelled && data) setItems((data.items ?? []) as PantryEntry[]); })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [today]);

  const { shown, more } = leftoversStrip(items, today);
  if (shown.length === 0) return null;
  return (
    <section className="budget-card explore-card explore-leftovers" aria-labelledby="explore-leftovers-title">
      <div className="budget-card__head">
        <h2 id="explore-leftovers-title">Leftovers to use up</h2>
        <strong>{shown.length + more}</strong>
      </div>
      <ul className="budget-rows">
        {shown.map((line) => (
          <li key={line.id} className="budget-line">
            <span>
              <strong>{line.name}</strong>
              {line.soon ? <span className="budget-badge explore-soon">Use soon</span> : null}
              <span className="budget-sub">{line.detail}</span>
            </span>
            <Link className="budget-btn budget-btn--quiet explore-plan-it" to="/plan">Plan it</Link>
          </li>
        ))}
      </ul>
      {more > 0 ? <Link className="budget-link" to="/pantry">+{more} more</Link> : null}
    </section>
  );
}
