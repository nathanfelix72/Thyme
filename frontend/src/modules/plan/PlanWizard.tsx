import { useEffect, useRef, useState } from "react";
import { Stepper, RecipePicker } from "../shop/ChooseRecipes";
import "../shop/shop.css";
import { useRecipeMarks } from "../rag/useRecipeMarks";
import { AIMS, COMING_SOON, PROMPT_LIMIT, parseDate, weekdayShort } from "./planView.ts";
import type { AimId, WeekDay } from "./planView.ts";
import { BUSY_STYLES, IDEAS, STEPS, budgetHint, dayName, dayNote, defaultChoices, hasMeal, skipStep, summaryLine } from "./wizard.ts";
import type { Choices, Defaults } from "./wizard.ts";
import type { PlanRecipe } from "./planApi";
import "./wizard.css";

const GOALS: AimId[] = ["budget", "calendar", "variety", "saved", "favorites", "quick"];

/** "Plan my week": four steps, every one skippable. A modal <dialog>, so focus stays inside and Esc closes it. */
export function PlanWizard({ days, defaults, recipes, returnTo, onClose, onSubmit }: {
  /** What opened it: focus goes back there. */
  returnTo: HTMLElement | null;
  days: WeekDay[]; defaults: Defaults; recipes: PlanRecipe[]; onClose: () => void; onSubmit: (choices: Choices) => void;
}) {
  const [fresh] = useState(() => defaultChoices(days, defaults));
  const [choices, setChoices] = useState<Choices>(fresh);
  const [step, setStep] = useState(0);
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const anySaved = useRecipeMarks().saved.length > 0;
  const set = (changes: Partial<Choices>) => setChoices((c) => ({ ...c, ...changes }));

  useEffect(() => {
    dialog.current?.showModal();
    return () => {
      // after the dialog has gone, or the browser keeps focus inside it
      window.setTimeout(() => returnTo?.isConnected && returnTo.focus(), 0);
    };
  }, [returnTo]);
  useEffect(() => {
    heading.current?.focus();
  }, [step]);

  const names = recipes.map((r) => ({ recipe_id: r.recipe_id, title: (r as { title: string }).title })).sort((a, b) => a.title.localeCompare(b.title));
  const known = new Set(names.map((r) => r.title.toLowerCase()));
  const unpicked = Object.entries(choices.making).some(([date, title]) => choices.dates.includes(date) && !known.has(title.trim().toLowerCase()));
  const nothing = choices.dates.length === 0;
  const last = step === STEPS.length - 1;
  const submit = () => onSubmit(choices);

  function toggleDay(date: string) {
    const on = choices.dates.includes(date);
    const making = { ...choices.making };
    if (on) delete making[date];
    set({ dates: on ? choices.dates.filter((d) => d !== date) : [...choices.dates, date].sort(), making });
  }

  function toggleGoal(id: AimId) {
    set({ aims: choices.aims.includes(id) ? choices.aims.filter((a) => a !== id) : [...choices.aims, id] });
  }

  return (
    <dialog ref={dialog} className="wizard" aria-labelledby="wizard-title" onCancel={(e) => { e.preventDefault(); onClose(); }}>
      <header className="wizard__head">
        <p id="wizard-title">Plan my week · Step {step + 1} of {STEPS.length}</p>
        <button type="button" className="wizard__x" aria-label="Close" onClick={onClose}>×</button>
        <ol className="wizard__progress">
          {STEPS.map((name, i) => (
            <li key={name} className={i <= step ? "is-done" : ""} aria-current={i === step ? "step" : undefined}>{name}</li>
          ))}
        </ol>
      </header>

      <div className="wizard__body">
        <h2 ref={heading} tabIndex={-1}>
          {["Which days?", "Who's eating, and how much time?", "Budget and goals", "Anything else?"][step]}
        </h2>

        {step === 0 ? (
          <>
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
            <label className="wizard__check">
              <input type="checkbox" checked={choices.lunches} onChange={(e) => set({ lunches: e.target.checked })} />
              Also plan lunches (leftovers first)
            </label>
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
          </>
        ) : null}

        {step === 1 ? (
          <>
            <Stepper label="People" value={choices.people} min={1} max={24} onChange={(people) => set({ people })} />
            <label className="choose-field">
              <span>Most time to cook on a normal night</span>
              <select value={choices.maxMinutes ?? ""} onChange={(e) => set({ maxMinutes: e.target.value ? Number(e.target.value) : null })}>
                <option value="">Any</option>
                <option value="20">20 minutes</option>
                <option value="30">30 minutes</option>
                <option value="45">45 minutes</option>
                <option value="60">1 hour</option>
                <option value="90">1½ hours</option>
              </select>
            </label>
            <fieldset className="wizard__cards">
              <legend>On busy nights…</legend>
              {BUSY_STYLES.map((s) => (
                <label key={s.id} className={choices.busyStyle === s.id ? "is-on" : ""}>
                  <input type="radio" name="busy-style" checked={choices.busyStyle === s.id} onChange={() => set({ busyStyle: s.id })} />
                  <strong>{s.label}</strong>
                  <span>{s.hint}</span>
                </label>
              ))}
            </fieldset>
          </>
        ) : null}

        {step === 2 ? (
          <>
            <label className="choose-field">
              <span>Budget for the rest of the week</span>
              <span className="plan-money">
                <span aria-hidden="true">$</span>
                <input type="number" min={0} inputMode="decimal" value={choices.budget} placeholder="No limit" onChange={(e) => set({ budget: e.target.value })} />
              </span>
              <small>{budgetHint(defaults)}</small>
            </label>
            <div className="plan-aims" role="group" aria-label="Goals">
              {[...GOALS, ...AIMS.filter((a) => a.soon).map((a) => a.id)].map((id) => {
                const aim = AIMS.find((a) => a.id === id)!;
                const why = aim.soon ? COMING_SOON
                  : id === "calendar" && !defaults.calendar ? "Connect your calendar to use this"
                  : id === "budget" && !(Number(choices.budget) > 0) ? "Set a budget first"
                  : id === "saved" && !anySaved ? "Save a recipe first" : null;
                const on = choices.aims.includes(id) && !why;
                return (
                  <span key={id} title={why ?? undefined} className="plan-aim-wrap">
                    <button type="button" className={`plan-chip${on ? " is-on" : ""}`} aria-pressed={on} disabled={Boolean(why)} onClick={() => toggleGoal(id)}>
                      {id === "quick" ? "Quick meals" : aim.label}
                    </button>
                  </span>
                );
              })}
            </div>
          </>
        ) : null}

        {step === 3 ? (
          <>
            <textarea className="wizard__text" rows={4} maxLength={PROMPT_LIMIT} aria-label="Anything else" value={choices.text}
              placeholder="Something light on Friday. No fish. Use up the spinach." onChange={(e) => set({ text: e.target.value })} />
            <div className="plan-aims">
              {IDEAS.map((idea) => (
                <button key={idea} type="button" className="plan-chip"
                  onClick={() => set({ text: choices.text.includes(idea) ? choices.text : `${choices.text.trim()}${choices.text.trim() ? " " : ""}${idea}.`.slice(0, PROMPT_LIMIT) })}>
                  {idea}
                </button>
              ))}
            </div>
            <p className="wizard__summary">{summaryLine(choices)}</p>
          </>
        ) : null}

        {unpicked ? <p className="plan-notice" role="alert">Pick a recipe for each night you're cooking your own.</p> : null}
        {nothing ? <p className="plan-notice" role="alert">Pick at least one day.</p> : null}
      </div>

      <footer className="wizard__foot">
        <button type="button" className="plan-link" disabled={nothing || unpicked} onClick={submit}>Skip the rest and plan now</button>
        <div>
          {step > 0 ? <button type="button" className="plan-btn plan-btn--quiet" onClick={() => setStep(step - 1)}>Back</button> : null}
          {!last ? (
            <>
              <button type="button" className="plan-btn plan-btn--quiet" onClick={() => { setChoices(skipStep(step, choices, fresh)); setStep(step + 1); }}>Skip</button>
              <button type="button" className="plan-btn" disabled={step === 0 && (nothing || unpicked)} onClick={() => setStep(step + 1)}>Next</button>
            </>
          ) : (
            <button type="button" className="plan-btn" disabled={nothing || unpicked} onClick={submit}>Plan my week</button>
          )}
        </div>
      </footer>
    </dialog>
  );
}
