// The week view while a draft is showing: progress, the yellow draft bar, each draft card's controls, and the
// "Change something" box with "Why these meals?" below the cards.
import { useEffect, useState } from "react";
import { overBudgetNotice } from "../budget/budgetView";
import { TimeSavedNote } from "../budget/TimeSavedNote";
import { BusyDayChoices } from "../calendar/BusyDayChoices";
import { isPostable, weekdayName } from "../calendar/busyDays";
import { BookmarkButton } from "../rag/BookmarkButton";
import { ownerOf } from "../rag/savedView";
import { ShoppingCard } from "./ShoppingCard";
import { failedLine } from "./addEvents.ts";
import { draftTotal, extraMeals, money, nightChoices, whyBullets } from "./planView.ts";
import type { MealPlan } from "./planView.ts";
import type { usePlanFlow } from "./usePlanFlow";

type Flow = ReturnType<typeof usePlanFlow>;

export function Progress() {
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

/** The yellow bar above the cards (or, once added, the confirmation). */
export function DraftBar({ flow, plan }: { flow: Flow; plan: MealPlan }) {
  const run = flow.run!;
  const added = flow.added;
  const over = overBudgetNotice(plan.budget);
  const total = draftTotal(plan);
  const nothing = !plan.meals.some(isPostable) && !extraMeals(plan).length;
  const offers = flow.locked ? [] : plan.leftover_offers ?? [];

  if (added) {
    return (
      <section className="plan-done" role="status">
        <p className="plan-done__line">{added.line}</p>
        <TimeSavedNote approved stat={added.stat} />
        <ShoppingCard date={run.settings.dates[0]} timezone={plan.timezone} />
        <p><button type="button" className="plan-link" onClick={flow.startOver}>Done</button></p>
      </section>
    );
  }
  return (
    <section className="draft-bar" aria-label="Your draft" aria-busy={flow.planning}>
      <div className="draft-bar__text">
        <h2>Here's your draft for the rest of the week</h2>
        <p>Dashed meals are new. Nothing is on your calendar until you add it.{total ? ` ${total}.` : ""}</p>
        {plan.cheapest_total ? <p className="draft-bar__note" role="status">The cheapest plan I can make is {money(plan.cheapest_total)}.</p> : null}
        {run.note ? <p className="draft-bar__note" role="status">{run.note.replace(/^The cheapest plan I can make is \$[\d,.]+\.\s*/, "")}</p> : null}
        {plan.budget?.status === "unavailable" ? <p>{plan.budget.message || "Prices unavailable"}</p> : null}
        {plan.saved_requested && !plan.meals.some((m) => m.saved_pick) ? <p>None of your saved recipes fit this week's time and budget.</p> : null}
        {flow.planning ? <p role="status">Updating your plan…</p> : null}
      </div>
      <div className="draft-bar__actions">
        <button type="button" className="plan-btn plan-btn--quiet" disabled={flow.planning || flow.adding} onClick={flow.startOver}>Discard</button>
        {!flow.locked && plan.budget?.status === "ok" ? (
          <button type="button" className="plan-btn plan-btn--quiet" disabled={flow.planning} onClick={() => void flow.cheaper()}>Make it cheaper</button>
        ) : null}
        <button type="button" className="plan-btn" disabled={flow.planning || flow.adding || nothing} onClick={() => void flow.addToCalendar(flow.locked)}>
          {flow.adding ? "Adding…" : flow.locked ? "Try again" : "Add to calendar"}
        </button>
      </div>
      {flow.overGuard && over ? (
        <div className="plan-guard" role="alert">
          <p>{over}</p>
          <div>
            <button type="button" className="plan-btn plan-btn--quiet" onClick={() => void flow.cheaper()}>Make it cheaper</button>
            <button type="button" className="plan-btn" onClick={() => void flow.addToCalendar(true)}>Add to calendar anyway</button>
          </div>
        </div>
      ) : null}
      {flow.failedEvents.length ? (
        <div className="plan-guard" role="alert">
          <p>{flow.failedEvents.length === 1 ? "This event wasn't" : `These ${flow.failedEvents.length} events weren't`} added to your calendar:</p>
          <ul>{flow.failedEvents.map((f) => <li key={`${f.date}-${f.title}`}>{failedLine(f)}</li>)}</ul>
        </div>
      ) : null}
      {flow.failure ? <p className="plan-notice" role="alert">{flow.failure}</p> : null}
      {offers.map((offer) => (
        <div className="plan-notice plan-offer" key={offer.item_id}>
          <span>You have <strong>{offer.name}</strong> ({offer.servings} servings, use by {offer.use_by}). Use it on {weekdayName(offer.date)}?</span>
          <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" disabled={flow.planning} onClick={() => void flow.revise(`use leftovers on ${weekdayName(offer.date)}`)}>
            Use leftovers
          </button>
        </div>
      ))}
    </section>
  );
}

/** Under a draft card: Swap, the bookmark and, on a busy night, the other ways to handle it. */
export function DraftCardActions({ flow, plan, date }: { flow: Flow; plan: MealPlan; date: string }) {
  const meal = plan.meals.find((m) => m.date === date);
  if (flow.added) return null;
  if (!meal || meal.status === "already_scheduled") return null;
  const canSwap = !flow.locked && meal.status === "proposed" && !meal.fixed;
  const choices = !flow.locked && meal.status !== "proposed" ? nightChoices(meal, plan.timezone) : [];
  if (meal.status === "removed" || meal.status === "no_matching_recipe") return <p className="day-card__why">{meal.reason}</p>;
  return (
    <div className="day-card__draft">
      <div className="day-card__buttons">
        {canSwap ? (
          <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" disabled={flow.planning} onClick={() => void flow.swap(meal)} aria-label={`Swap ${weekdayName(date)}`}>
            Swap
          </button>
        ) : null}
        {meal.recipe_id ? <BookmarkButton recipeId={meal.recipe_id} owner={ownerOf(meal.recipe_id)} title={meal.meal_name} className="is-small" /> : null}
        {flow.scheduled.has(date) ? <span className="day-card__why">✓ On your calendar</span> : null}
      </div>
      {choices.length ? (
        <BusyDayChoices
          title={meal.status === "unavailable" ? "Nothing fits" : "Busy night: pick one"}
          note={null}
          choices={choices}
          disabled={flow.planning}
          onChoose={(text) => void flow.revise(text)}
        />
      ) : null}
    </div>
  );
}

/** Below the cards: change something in words, and why these meals. */
export function DraftNotes({ flow, plan }: { flow: Flow; plan: MealPlan }) {
  const [text, setText] = useState("");
  const bullets = whyBullets(plan);
  if (flow.added) return null;
  return (
    <section className="draft-notes">
      {!flow.locked ? (
        <form className="plan-change" onSubmit={(e) => {
          e.preventDefault();
          const message = text.trim();
          if (!message || flow.planning) return;
          void flow.revise(message).then((ok) => ok && setText(""));
        }}>
          <label htmlFor="plan-change-text">Change something</label>
          <div>
            <input id="plan-change-text" value={text} maxLength={500} placeholder="Swap Thursday for something with chicken" onChange={(e) => setText(e.target.value)} />
            <button type="submit" className="plan-btn plan-btn--quiet" disabled={!text.trim() || flow.planning}>Send</button>
          </div>
        </form>
      ) : null}
      {bullets.length ? (
        <details className="plan-why">
          <summary>Why these meals?</summary>
          <ul>{bullets.map((b) => <li key={b}>{b}</li>)}</ul>
        </details>
      ) : null}
    </section>
  );
}
