import type { LiHTMLAttributes, ReactNode } from "react";
import { Link } from "react-router-dom";
import { RecipeImage } from "../rag/RecipeImage";
import { AddToKrogerCart } from "../budget/KrogerCartButton";
import { useWeekOrder } from "../budget/useWeekOrder.ts";
import { orderLines } from "../budget/krogerOrder.ts";
import type { PlanBudget } from "../budget/budgetView";
import { labelWord } from "./planView.ts";
import { busySummary, countsLine, dateRange, savedLine, spentLine, weekTitle } from "./weekView.ts";
import type { BudgetWeek, CardMeal, DayCard } from "./weekView.ts";
import type { PlanRecipe } from "./planApi";
import type { WeekDay } from "./planView.ts";
import "./week.css";

export function WeekHeader({ start, today, days, busy, onPrev, onNext, actions }: {
  start: string; today: string; days: WeekDay[]; busy: boolean; onPrev: () => void; onNext: () => void; actions: ReactNode;
}) {
  const summary = busySummary(days);
  return (
    <header className="week-head">
      <p className="eyebrow">Plan</p>
      <div className="week-head__row">
        <div className="week-head__title">
          <h1>{weekTitle(start, today)}</h1>
          <button type="button" aria-label="Previous week" onClick={onPrev} disabled={busy}>‹</button>
          <button type="button" aria-label="Next week" onClick={onNext} disabled={busy}>›</button>
        </div>
        <div className="week-head__actions">{actions}</div>
      </div>
      <p className="week-head__sub">{dateRange(start)}{summary ? ` · ${summary}` : ""}</p>
    </header>
  );
}

export function SummaryBar({ cards, budget, week, draft, showFull, onToggleFull, children }: {
  cards: DayCard[]; budget: BudgetWeek | null; week: string; showFull: boolean; onToggleFull: () => void;
  draft: PlanBudget | null;
  /** The full calendar, when it's open. */
  children: ReactNode;
}) {
  const spent = spentLine(budget);
  const saved = savedLine(budget);
  const lines = orderLines(budget?.budget, draft);
  const items = lines.length; // the same lines "Add to Kroger cart" sends
  const order = useWeekOrder(lines, week);
  return (
    <section className="week-summary" aria-label="Week summary">
      <div className="week-summary__row">
        <span className="week-summary__stats">
          <strong>{countsLine(cards)}</strong>
          {spent ? <span>{spent}</span> : null}
          {saved ? <span>{saved}</span> : null}
        </span>
        <span className="week-summary__links">
          <Link className="plan-link" to={`/budget?week=${week}#grocery-list`}>
            Shopping list{items ? ` (${items} item${items === 1 ? "" : "s"})` : ""} →
          </Link>
          <AddToKrogerCart key={week} order={order} />
          <button type="button" className="plan-link" aria-expanded={showFull} aria-controls="plan-full-calendar" onClick={onToggleFull}>
            Show full calendar <span aria-hidden="true">{showFull ? "▴" : "▾"}</span>
          </button>
        </span>
      </div>
      {children}
    </section>
  );
}

export function MealTile({ meal, recipes, onOpen }: { meal: CardMeal; recipes: PlanRecipe[]; onOpen: (recipeId: string) => void }) {
  const recipe = recipes.find((r) => r.recipe_id === meal.recipeId);
  const id = meal.recipeId;
  const body = (
    <>
      <span className="day-meal__pic" aria-hidden="true"><RecipeImage recipe={recipe ?? { title: meal.title }} variant="thumb" /></span>
      <strong>{meal.title}</strong>
      <span className="day-meal__meta">{[meal.note, meal.cost].filter(Boolean).join(" · ")}</span>
    </>
  );
  return (
    <div className="day-meal">
      {id ? <button type="button" className="day-meal__open" onClick={() => onOpen(id)} aria-label={`Open ${meal.title}`}>{body}</button> : <div className="day-meal__open">{body}</div>}
      {meal.tags.length ? <span className="day-meal__tags">{meal.tags.map((t) => <span key={t} className="plan-tag">{t}</span>)}</span> : null}
    </div>
  );
}

/** Seven day cards. `extra` adds the draft's or the editor's controls under a card. */
export function DayCards({ cards, recipes, onOpen, extra, itemProps, onEatingOut, onAdd }: {
  cards: DayCard[]; recipes: PlanRecipe[]; onOpen: (recipeId: string) => void; extra?: (card: DayCard) => ReactNode;
  /** "Mark as eating out" / "Undo" on coming days. */
  onEatingOut?: (date: string, eatingOut: boolean) => void;
  /** "+ Add a meal" on an eating-out day, outside edit mode. */
  onAdd?: (date: string) => void;
  /** Drag and drop, in edit mode. */
  itemProps?: (card: DayCard) => LiHTMLAttributes<HTMLLIElement>;
}) {
  return (
    <ol className="day-cards">
      {cards.map((card) => {
        const word = card.past ? "Past" : labelWord(card.label);
        return (
          <li key={card.date} data-date={card.date} {...itemProps?.(card)}
            className={`day-card${card.today ? " is-today" : ""}${card.past ? " is-past" : ""}${card.dinner ? (card.dinner.draft ? " is-draft" : " is-solid") : ""}`}>
            <p className="day-card__date">
              <span>{card.weekday} <strong>{card.day}</strong></span>
              {card.today ? <span className="day-card__today">Today</span> : null}
            </p>
            {word ? <span className={`day-pill is-${card.label}`} title={card.note ?? undefined}>{word}</span> : null}
            {card.dinner ? (
              <MealTile meal={card.dinner} recipes={recipes} onOpen={onOpen} />
            ) : card.past ? null : (
              <p className="day-card__none">None planned{card.eatingOut?.title ? <span>{card.eatingOut.title}</span> : null}</p>
            )}
            {card.note && !card.dinner ? <p className="day-card__why">{card.note}</p> : null}
            {card.lunch ? <p className={`day-card__lunch${card.lunch.draft ? " is-draft" : ""}`}>Lunch: {card.lunch.title}</p> : null}
            {extra?.(card)}
            {!card.past && (card.label === "eating_out" || (!card.dinner && onEatingOut)) ? (
              <div className="day-card__out">
                {card.label === "eating_out" && !card.dinner && onAdd ? (
                  <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" onClick={() => onAdd(card.date)}>+ Add a meal</button>
                ) : null}
                {onEatingOut ? (
                  <button type="button" className="plan-link" aria-label={card.label === "eating_out" ? `Undo eating out on ${card.weekday}` : `Mark ${card.weekday} as eating out`}
                    onClick={() => onEatingOut(card.date, card.label !== "eating_out")}>
                    {card.label === "eating_out" ? "Undo" : "Mark as eating out"}
                  </button>
                ) : null}
              </div>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}

export function EmptyWeek({ actions }: { actions: ReactNode }) {
  return (
    <section className="week-empty">
      <span className="week-empty__art" aria-hidden="true"><RecipeImage recipe={{ title: "Vegetable soup" }} variant="thumb" /></span>
      <h2>No meals planned this week</h2>
      <p>Thyme will plan around your calendar, pantry and budget. Takes about a minute, and every question is optional.</p>
      {actions}
    </section>
  );
}
