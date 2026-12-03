import { NavIcon } from "../../components/NavIcon";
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
    <section className="explore-leftovers" aria-label="Leftovers to use up">
      <ul>
        {shown.map((line) => (
          <li key={line.id}>
            <span aria-hidden="true"><NavIcon name="leftovers" size={22} /></span>
            <span className="explore-leftover-text">{line.text}</span>
            <Link className="explore-leftover-btn" to="/plan">Plan it</Link>
          </li>
        ))}
      </ul>
      {more > 0 ? <Link className="explore-leftover-more" to="/pantry">+{more} more</Link> : null}
    </section>
  );
}
