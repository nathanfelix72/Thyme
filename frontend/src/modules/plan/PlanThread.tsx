import { useEffect, useState } from "react";
import { overBudgetNotice } from "../budget/budgetView";
import { TimeSavedNote } from "../budget/TimeSavedNote";
import { BusyDayChoices } from "../calendar/BusyDayChoices";
import { isPostable, weekdayName } from "../calendar/busyDays";
import { RecipeImage } from "../rag/RecipeImage";
import { BookmarkButton } from "../rag/BookmarkButton";
import { ownerOf } from "../rag/savedView";
import { ShoppingCard } from "./ShoppingCard";
import { failedLine } from "./addEvents.ts";
import { budgetBadge, buildRows, nightChoices, planSubtitle, whyBullets } from "./planView.ts";
import type { MealPlan, Row } from "./planView.ts";
import type { usePlanFlow } from "./usePlanFlow";

type Flow = ReturnType<typeof usePlanFlow>;

function Failure({ flow }: { flow: Flow }) {
  if (!flow.failure) return null;
  return (
    <p className="plan-notice" role="alert">
      {flow.failure}
    </p>
  );
}

function Progress() {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setSlow(true), 5000);
    return () => window.clearTimeout(timer);
  }, []);
  return (
    <div className="plan-progress" role="status" aria-live="polite">
      <span className="plan-progress__dots" aria-hidden="true"><i /><i /><i /></span>
      <span>{slow ? "Fitting dinners to your calendar and budget…" : "Reading your week…"}</span>
    </div>
  );
}

function MealRow({ row, plan, flow }: { row: Row; plan: MealPlan; flow: Flow }) {
  const recipe = flow.recipes.find((r) => r.recipe_id === row.recipe_id);
  const onCalendar = flow.scheduled.has(row.date) || row.kind === "scheduled";
  const canChange = !flow.locked && row.kind === "meal" && !row.meal.fixed;
  const choices = !flow.locked && row.kind === "busy" ? nightChoices(row.meal, plan.timezone) : [];
  const stuck = row.meal.status === "unavailable";
  const pictured = row.kind === "meal" || (row.kind === "busy" && row.recipe_id);
  return (
    <li className={`plan-row${row.kind === "empty" ? " is-empty" : ""}${onCalendar ? " is-solid" : ""}`}>
      <span className="plan-row__day">{row.weekday.slice(0, 3)}</span>
      <span className="plan-row__pic" aria-hidden="true">
        {pictured ? <RecipeImage recipe={recipe ?? { title: row.title }} variant="thumb" /> : null}
      </span>
      <span className="plan-row__main">
        <span className="plan-row__title">
          <strong>{row.title}</strong>
          {pictured && row.recipe_id ? <BookmarkButton recipeId={row.recipe_id} owner={ownerOf(row.recipe_id)} title={row.title} className="is-small" /> : null}
        </span>
        <span className="plan-row__meta">
          {row.note ? <span>{row.note}</span> : null}
          {row.tag ? <span className={`plan-tag${row.tag === "Busy night" ? " is-busy" : ""}`}>{row.tag}</span> : null}
          {flow.scheduled.has(row.date) ? <span>✓ On your calendar</span> : null}
          {row.meal.source_url && /^https?:/.test(row.meal.source_url) ? <a href={row.meal.source_url} target="_blank" rel="noopener noreferrer">Recipe</a> : null}
        </span>
      </span>
      <span className="plan-row__cost">{row.cost ?? ""}</span>
      {canChange ? (
        <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" disabled={flow.planning} onClick={() => void flow.swap(row.meal)} aria-label={`Swap ${row.weekday}: ${row.title}`}>
          Swap
        </button>
      ) : (
        <span />
      )}
      {choices.length ? (
        <div className="plan-row__choices">
          <BusyDayChoices
            title={stuck ? `Nothing fits ${row.weekday}` : `No time to cook ${row.weekday}: pick one`}
            note={stuck ? "Your calendar has no time for any of these." : row.meal.busy_note ?? null}
            choices={choices}
            disabled={flow.planning}
            onChoose={(text) => void flow.revise(text)}
          />
        </div>
      ) : null}
    </li>
  );
}

function ChangeBox({ flow }: { flow: Flow }) {
  const [text, setText] = useState("");
  return (
    <form
      className="plan-change"
      onSubmit={(e) => {
        e.preventDefault();
        const message = text.trim();
        if (!message || flow.planning) return;
        void flow.revise(message).then((ok) => ok && setText(""));
      }}
    >
      <label htmlFor="plan-change-text">Change something</label>
      <div>
        <input id="plan-change-text" value={text} maxLength={500} placeholder="Swap Thursday for something with chicken" onChange={(e) => setText(e.target.value)} />
        <button type="submit" className="plan-btn plan-btn--quiet" disabled={!text.trim() || flow.planning}>Send</button>
      </div>
    </form>
  );
}

function Result({ flow, plan }: { flow: Flow; plan: MealPlan }) {
  const run = flow.run!;
  const rows = buildRows(plan);
  const badge = budgetBadge(plan);
  const over = overBudgetNotice(plan.budget);
  const bullets = whyBullets(plan);
  const added = flow.added;
  const nothing = !plan.meals.some(isPostable);
  const offers = flow.locked ? [] : plan.leftover_offers ?? [];
  return (
    <section className="plan-card" aria-label="Your week's plan" aria-busy={flow.planning}>
      <header className="plan-card__head">
        <div>
          <h2>Here's your week</h2>
          <p>{planSubtitle(plan, flow.week?.defaults.household ?? 4)}</p>
        </div>
        {badge ? <span className="plan-card__badge" title="Estimated groceries, lowest price per item">{badge}</span> : null}
      </header>
      {plan.budget?.status === "unavailable" ? <p className="plan-quiet">{plan.budget.message || "Prices unavailable"}</p> : null}
      {run.note ? <p className="plan-card__note" role="status">{run.note}</p> : null}
      {offers.map((offer) => (
        <div className="plan-notice plan-offer" key={offer.item_id}>
          <span>You have <strong>{offer.name}</strong> ({offer.servings} servings, use by {offer.use_by}). Use it on {weekdayName(offer.date)}?</span>
          <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" disabled={flow.planning} onClick={() => void flow.revise(`use leftovers on ${weekdayName(offer.date)}`)}>
            Use leftovers
          </button>
        </div>
      ))}
      {plan.saved_requested && !plan.meals.some((m) => m.saved_pick) ? (
        <p className="plan-quiet">None of your saved recipes fit this week's time and budget.</p>
      ) : null}
      <ul className="plan-rows">{rows.map((r) => <MealRow key={r.date} row={r} plan={plan} flow={flow} />)}</ul>
      {flow.planning ? <p className="plan-quiet" role="status">Updating your plan…</p> : null}
      {bullets.length ? (
        <details className="plan-why">
          <summary>Why these meals?</summary>
          <ul>{bullets.map((b) => <li key={b}>{b}</li>)}</ul>
        </details>
      ) : null}
      <Failure flow={flow} />
      {!added && flow.failedEvents.length ? (
        <div className="plan-guard" role="alert">
          <p>{flow.failedEvents.length === 1 ? "This event wasn't" : `These ${flow.failedEvents.length} events weren't`} added to your calendar:</p>
          <ul>{flow.failedEvents.map((f) => <li key={`${f.date}-${f.title}`}>{failedLine(f)}</li>)}</ul>
        </div>
      ) : null}

      {added ? (
        <div className="plan-done" role="status">
          <p className="plan-done__line">{added.line}</p>
          <TimeSavedNote approved stat={added.stat} />
        </div>
      ) : (
        <div className="plan-card__actions">
          {flow.overGuard && over ? (
            <div className="plan-guard" role="alert">
              <p>{over}</p>
              <div>
                <button type="button" className="plan-btn plan-btn--quiet" onClick={() => void flow.cheaper()}>Make it cheaper</button>
                <button type="button" className="plan-btn" onClick={() => void flow.addToCalendar(true)}>Add to calendar anyway</button>
              </div>
            </div>
          ) : (
            <>
              {!flow.locked && plan.budget?.status === "ok" ? (
                <button type="button" className="plan-btn plan-btn--quiet" disabled={flow.planning} onClick={() => void flow.cheaper()}>Make it cheaper</button>
              ) : null}
              <button type="button" className="plan-btn" disabled={flow.planning || flow.adding || nothing} onClick={() => void flow.addToCalendar(flow.locked)}>
                {flow.adding ? "Adding…" : flow.locked ? "Try again" : "Add to calendar"}
              </button>
            </>
          )}
        </div>
      )}
      {!added && nothing ? <p className="plan-quiet">Nothing to put on your calendar yet.</p> : null}
      {!flow.locked ? <ChangeBox flow={flow} /> : null}
      {added ? <ShoppingCard date={run.settings.dates[0]} timezone={plan.timezone} /> : null}
      <p className="plan-card__again"><button type="button" className="plan-link" onClick={flow.startOver} disabled={flow.planning || flow.adding}>Start over</button></p>
    </section>
  );
}

/** What follows the prompt: the person's request, Thyme's progress, then the plan card. */
export function PlanThread({ flow }: { flow: Flow }) {
  const run = flow.run;
  if (!run) return null;
  return (
    <div className="plan-thread">
      <p className="plan-bubble">{run.said}</p>
      {run.plan ? <Result flow={flow} plan={run.plan} /> : <Progress />}
    </div>
  );
}
