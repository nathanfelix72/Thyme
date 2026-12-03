import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { thisWeek, weekStart } from "./exploreView";
import type { WeekData } from "./exploreView";

/** "3 dinners planned · $86 of $120" with a thin bar, from the Budget page's week endpoint (no new API). */
export function ThisWeekCard() {
  const [week, setWeek] = useState<WeekData | null | undefined>(undefined);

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
    <aside className="explore-week" aria-label="This week">
      <p className="explore-week-title">This week</p>
      {summary.kind === "empty" ? (
        <Link className="explore-week-link" to="/plan">Start this week's plan →</Link>
      ) : (
        <>
          <p className="explore-week-line">{summary.label}</p>
          {summary.percent != null ? (
            <div className="explore-week-bar" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={summary.percent} aria-label="Share of this week's budget">
              <span style={{ width: `${summary.percent}%` }} className={summary.percent >= 100 ? "is-over" : ""} />
            </div>
          ) : null}
          <Link className="explore-week-link" to="/plan">Open plan →</Link>
        </>
      )}
    </aside>
  );
}
