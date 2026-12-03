import { useEffect, useRef, useState } from "react";
import { RecipePicker } from "../shop/ChooseRecipes";
import "../shop/shop.css";
import { PROMPT_LIMIT, parseDate, weekdayShort } from "./planView.ts";
import type { WeekDay } from "./planView.ts";
import { BUDGET_SLOWER, IDEAS, dayName, dayNote, defaultChoices, hasMeal, summaryLine } from "./wizard.ts";
import type { Choices, Defaults } from "./wizard.ts";
import type { PlanRecipe } from "./planApi";
import "./wizard.css";

/** "Plan my week": the days, then one box saying what the week needs. The planner agent reads goals, budget,
 *  people and time limits from the words. A modal <dialog>, so focus stays inside and Esc closes it. */
export function PlanWizard({ days, defaults, recipes, returnTo, onClose, onSubmit }: {
  /** What opened it: focus goes back there. */
  returnTo: HTMLElement | null;
  days: WeekDay[]; defaults: Defaults; recipes: PlanRecipe[]; onClose: () => void; onSubmit: (choices: Choices) => void;
}) {
  const [choices, setChoices] = useState<Choices>(() => defaultChoices(days, defaults));
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const set = (changes: Partial<Choices>) => setChoices((c) => ({ ...c, ...changes }));

  useEffect(() => {
    dialog.current?.showModal();
    heading.current?.focus();
    return () => {
      // after the dialog has gone, or the browser keeps focus inside it
      window.setTimeout(() => returnTo?.isConnected && returnTo.focus(), 0);
    };
  }, [returnTo]);

  const names = recipes.map((r) => ({ recipe_id: r.recipe_id, title: r.title })).sort((a, b) => a.title.localeCompare(b.title));
  const known = new Set(names.map((r) => r.title.toLowerCase()));
  const unpicked = Object.entries(choices.making).some(([date, title]) => choices.dates.includes(date) && !known.has(title.trim().toLowerCase()));
  const nothing = choices.dates.length === 0;

  function toggleDay(date: string) {
    const on = choices.dates.includes(date);
    const making = { ...choices.making };
    if (on) delete making[date];
    set({ dates: on ? choices.dates.filter((d) => d !== date) : [...choices.dates, date].sort(), making });
  }

  function addIdea(idea: string) {
    const text = choices.text.trim();
    if (text.includes(idea)) return;
    set({ text: `${text}${text ? " " : ""}${idea}.`.slice(0, PROMPT_LIMIT) });
  }

  return (
    <dialog ref={dialog} className="wizard" aria-labelledby="wizard-title" onCancel={(e) => { e.preventDefault(); onClose(); }}>
      <header className="wizard__head">
        <p id="wizard-title">Plan my week</p>
        <button type="button" className="wizard__x" aria-label="Close" onClick={onClose}>×</button>
      </header>

      <div className="wizard__body">
        <h2 ref={heading} tabIndex={-1}>Which days?</h2>
        <div className="wizard__days">
          {days.map((d) => {
            const locked = d.label === "past" || hasMeal(d);
            const on = choices.dates.includes(d.date);
            return (
              <button key={d.date} type="button" className="wizard__day" aria-pressed={on} disabled={locked} onClick={() => toggleDay(d.date)}>
                <strong>{weekdayShort(d.date)} {parseDate(d.date).getDate()}</strong>
                <span>{dayNote(d)}</span>
              </button>
            );
          })}
        </div>
        {choices.dates.length ? (
          <details className="wizard__making">
            <summary>Cooking something of your own one night?</summary>
            {choices.dates.map((date) => (
              <div key={date}>
                <label className="wizard__check">
                  <input type="checkbox" checked={date in choices.making}
                    onChange={(e) => {
                      const making = { ...choices.making };
                      if (e.target.checked) making[date] = "";
                      else delete making[date];
                      set({ making });
                    }} />
                  {dayName(date)}
                </label>
                {date in choices.making ? (
                  <RecipePicker recipes={names} value={choices.making[date]} label={`Recipe you're making ${dayName(date)}`}
                    onChange={(title) => set({ making: { ...choices.making, [date]: title } })} />
                ) : null}
              </div>
            ))}
          </details>
        ) : null}

        <h2>What do you want this week?</h2>
        <textarea className="wizard__text" rows={4} maxLength={PROMPT_LIMIT} aria-label="What do you want this week?" value={choices.text}
          placeholder="Quick meals on busy nights. Keep it under $60. No fish. 3 people." onChange={(e) => set({ text: e.target.value })} />
        <div className="plan-aims">
          {IDEAS.map((idea) => (
            <button key={idea} type="button" className="plan-chip" onClick={() => addIdea(idea)}>{idea}</button>
          ))}
        </div>
        <small className="wizard__hint">{BUDGET_SLOWER}</small>
        <p className="wizard__summary">{summaryLine(choices)}</p>

        {unpicked ? <p className="plan-notice" role="alert">Pick a recipe for each night you're cooking your own.</p> : null}
        {nothing ? <p className="plan-notice" role="alert">Pick at least one day.</p> : null}
      </div>

      <footer className="wizard__foot">
        <div>
          <button type="button" className="plan-btn plan-btn--quiet" onClick={onClose}>Cancel</button>
          <button type="button" className="plan-btn" disabled={nothing || unpicked} onClick={() => onSubmit(choices)}>Plan my week</button>
        </div>
      </footer>
    </dialog>
  );
}
