import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { isoDate, money, openNights, thisWeek, weekStart } from "./exploreView";
import type { WeekData } from "./exploreView";

/** "3 dinners planned, 2 open · $86 of $120" with a thin bar, from the Budget page's week endpoint (no new API). */
export function ThisWeekCard() {
  const [week, setWeek] = useState<WeekData | null | undefined>(undefined);
  const [today] = useState(() => isoDate(new Date()));

  useEffect(() => {
    let cancelled = false;
    const tz = encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone);
    apiFetch(`/api/budget/week?start=${weekStart()}&timezone_name=${tz}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => { if (!cancelled) setWeek(data as WeekData | null); })
      .catch(() => { if (!cancelled) setWeek(null); });
    return () => { cancelled = true; };
  }, []);

  if (week === undefined) return null;  // still loading: nothing to flash
  const summary = thisWeek(week);
  return (
    <section className="budget-card explore-week" aria-label="This week">
      <p className="explore-week__title">This week</p>
      {summary.kind === "empty" ? (
        <Link className="budget-link explore-week__link" to="/plan">Start this week's plan →</Link>
      ) : (
        <>
          <strong>{summary.dinners} {summary.dinners === 1 ? "dinner" : "dinners"} planned, {openNights(week?.events ?? [], today)} open</strong>
          {summary.spent != null && summary.budget != null ? <span>{money(summary.spent)} of {money(summary.budget)}</span> : null}
          {summary.percent != null ? (
            <div className="explore-week__bar" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={summary.percent} aria-label="Share of this week's budget">
              <span style={{ width: `${summary.percent}%` }} className={summary.percent >= 100 ? "is-over" : ""} />
            </div>
          ) : null}
          <Link className="budget-link explore-week__link" to="/plan">Open plan →</Link>
        </>
      )}
    </section>
  );
}
