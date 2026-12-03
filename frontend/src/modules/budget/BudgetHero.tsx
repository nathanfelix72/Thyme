import { Link } from "react-router-dom";
import { HowEstimated } from "./TimeSavedNote";
import { ESTIMATE_NOTE, STATE_WORDS, duration, heroNumber, meterLabel, money, segments, unavailableNote } from "./budgetView";
import type { Hero, PlanBudget } from "./budgetView";
import type { MonthTotals, TimeSavedStat } from "./timeSaved";

/** The one clear picture: what's left, one stacked bar, its key, and a quiet note. */
export function BudgetHero({ hero, budget, calendarConnected }: { hero: Hero; budget: PlanBudget | null; calendarConnected: boolean }) {
  const parts = segments(hero);
  const quiet = unavailableNote(budget);
  return (
    <section className="budget-card budget-hero" aria-label="This week's budget">
      <div className="budget-hero__top">
        <div>
          <p className={`budget-hero__number${hero.state === "over" ? " is-over" : ""}`}>{heroNumber(hero)}</p>
          <p className="budget-muted">{hero.budget ? `of your ${money(hero.budget)} budget this week` : "Set a budget to see what's left."}</p>
        </div>
        {hero.state !== "none" ? <span className={`budget-pill is-${hero.state}`}>{STATE_WORDS[hero.state]}</span> : null}
      </div>
      {hero.budget ? (
        <div className="budget-bar" role="meter" aria-valuemin={0} aria-valuemax={hero.budget} aria-valuenow={Math.min(hero.committed, hero.budget)}
          aria-valuetext={meterLabel(hero)} aria-label={`Weekly budget: ${meterLabel(hero)}`}>
          {parts.filter((p) => p.id !== "left" && p.percent > 0).map((p) => <span key={p.id} className={`is-${p.id}`} style={{ width: `${p.percent}%` }} />)}
        </div>
      ) : null}
      <ul className="budget-key">
        {parts.filter((p) => p.id !== "left" || hero.budget).map((p) => (
          <li key={p.id}><i className={`is-${p.id}`} aria-hidden="true" />{p.label} <strong>{money(p.value)}</strong></li>
        ))}
      </ul>
      <p className="budget-hero__note">
        {!calendarConnected ? <>{budget?.message} <Link to="/plan">Open Plan</Link></>
          : quiet ? <>{quiet}, so planned meals aren't counted.{budget?.reason === "no_store" ? <> <Link to="/kroger-settings">Choose a store</Link></> : null}</>
          : ESTIMATE_NOTE}
      </p>
    </section>
  );
}

export function BudgetTiles({ planned, plannedNote, sales, weekSaved, month }: {
  planned: number | null; plannedNote: string; sales: number | null; weekSaved: TimeSavedStat | null; month: MonthTotals | null;
}) {
  const monthMinutes = month?.minutes_saved ?? 0;
  const assumptions = weekSaved?.assumptions ?? month?.assumptions;
  return (
    <div className="budget-tiles">
      <div className="budget-card budget-tile">
        <h2>Planned meals</h2>
        <p className="budget-tile__number">{planned == null ? "—" : money(planned)}</p>
        <p className="budget-muted">{plannedNote}</p>
      </div>
      {sales != null ? (
        <div className="budget-card budget-tile">
          <h2>Saved with sales</h2>
          <p className="budget-tile__number">{money(sales)}</p>
          <p className="budget-muted">against regular prices</p>
        </div>
      ) : null}
      <div className="budget-card budget-tile">
        <h2>Time saved</h2>
        <p className="budget-tile__number">{duration(weekSaved?.minutes_saved ?? 0)}</p>
        <p className="budget-muted">
          this week{month ? ` · ${duration(monthMinutes)} this month` : ""}
          {assumptions ? <> <HowEstimated assumptions={assumptions} /></> : null}
        </p>
      </div>
    </div>
  );
}
