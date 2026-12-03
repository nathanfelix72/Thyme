import { useState } from "react";
import { TimeSavedNote } from "../budget/TimeSavedNote";
import { RecipeImage } from "../rag/RecipeImage";
import { ShoppingCard } from "./ShoppingDrawer";
import { budgetBadge, buildRows, overBudgetText, planSubtitle, progressLine, whyBullets } from "./planView.ts";
import type { Row } from "./planView.ts";
import type { usePlanFlow } from "./usePlanFlow";

type Flow = ReturnType<typeof usePlanFlow>;

function Steps({ flow }: { flow: Flow }) {
  const steps = flow.run?.debate.steps ?? [];
  if (!steps.length) return null;
  return (
    <details className="plan-steps">
      <summary>See how Thyme planned this</summary>
      <ol>
        {steps.map((s, n) => (
          <li key={n}>
            {s.thought ? <p className="plan-steps__thought">{s.thought}</p> : null}
            <p>{s.text}</p>
          </li>
        ))}
      </ol>
    </details>
  );
}

function Failure({ flow }: { flow: Flow }) {
  if (!flow.failure) return null;
  return (
    <p className="plan-notice" role="alert">
      {flow.failure.text}
    </p>
  );
}

function MealRow({ row, flow }: { row: Row; flow: Flow }) {
  const recipe = flow.recipes.find((r) => r.recipe_id === row.recipe_id);
  const locked = Boolean(flow.added);
  return (
    <li className={`plan-row${row.leftovers ? " is-leftovers" : ""}${locked ? " is-solid" : ""}`}>
      <span className="plan-row__day">{row.weekday.slice(0, 3)}</span>
      <span className="plan-row__pic" aria-hidden="true">
        <RecipeImage recipe={recipe ?? { title: row.title }} variant="thumb" />
      </span>
      <span className="plan-row__main">
        <strong>{row.title}</strong>
        <span className="plan-row__meta">
          {row.meal !== "dinner" ? <span>{row.meal}</span> : null}
          {row.note ? <span>{row.note}</span> : null}
          {row.tag ? <span className={`plan-tag${row.tag === "Busy night" ? " is-busy" : ""}`}>{row.tag}</span> : null}
        </span>
      </span>
      <span className="plan-row__cost">{row.cost ?? ""}</span>
      {!locked ? (
        <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" disabled={flow.planning} onClick={() => void flow.swap(row)} aria-label={`Swap ${row.weekday}: ${row.title}`}>
          Swap
        </button>
      ) : (
        <span />
      )}
    </li>
  );
}

function ChangeBox({ flow }: { flow: Flow }) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  return (
    <form
      className="plan-change"
      onSubmit={(e) => {
        e.preventDefault();
        const message = text.trim();
        if (!message || sending) return;
        setSending(true);
        void flow.revise(message).then((ok) => ok && setText("")).finally(() => setSending(false));
      }}
    >
      <label htmlFor="plan-change-text">Change something</label>
      <div>
        <input id="plan-change-text" value={text} maxLength={500} placeholder="Swap Thursday for something with chicken" onChange={(e) => setText(e.target.value)} />
        <button type="submit" className="plan-btn plan-btn--quiet" disabled={sending || !text.trim() || flow.planning}>Send</button>
      </div>
    </form>
  );
}

function Result({ flow }: { flow: Flow }) {
  const run = flow.run!;
  const rows = buildRows(run.debate, run.review, run.start);
  const badge = budgetBadge(run.review);
  const over = overBudgetText(run.review);
  const bullets = whyBullets(run.debate, run.review, run.start);
  const note = run.debate.chat.filter((t) => t.role === "planner").at(-1)?.text;
  const misfits = run.review?.misfits ?? [];
  const added = flow.added;
  return (
    <section className="plan-card" aria-label="Your week's plan">
      <header className="plan-card__head">
        <div>
          <h2>Here's your week</h2>
          <p>{planSubtitle(run.debate, run.servings, run.start)}</p>
        </div>
        {badge ? <span className="plan-card__badge" title="Estimated groceries, lowest price per item">{badge}</span> : null}
      </header>
      {run.review?.budget.status === "unavailable" ? <p className="plan-quiet">{run.review.budget.message || "Prices unavailable"}</p> : null}
      {run.debate.error ? <p className="plan-notice" role="alert">{run.debate.error} Your plan is unchanged.</p> : null}
      {note ? <p className="plan-card__note">{note}</p> : null}
      <ul className="plan-rows">{rows.map((r) => <MealRow key={`${r.day}-${r.meal}`} row={r} flow={flow} />)}</ul>
      {misfits.length ? (
        <p className="plan-notice" role="status">
          {misfits.map((m) => `${new Date(`${m.date}T12:00:00`).toLocaleDateString("en-US", { weekday: "long" })}'s ${m.title} needs ${m.minutes} min and you have ${m.free_minutes}`).join(". ")}. It stays off your calendar unless you swap it.
        </p>
      ) : null}
      {bullets.length ? (
        <details className="plan-why">
          <summary>Why these meals?</summary>
          <ul>{bullets.map((b) => <li key={b}>{b}</li>)}</ul>
        </details>
      ) : null}
      <Steps flow={flow} />
      <Failure flow={flow} />

      {added ? (
        <div className="plan-done" role="status">
          <p className="plan-done__line">{added.line}</p>
          {added.partial ? <p className="plan-quiet">{added.partial}</p> : null}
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
              <button type="button" className="plan-btn plan-btn--quiet" disabled={flow.planning || flow.adding} onClick={() => void flow.cheaper()}>Make it cheaper</button>
              <button type="button" className="plan-btn" disabled={flow.planning || flow.adding || !run.review?.events.length} onClick={() => void flow.addToCalendar()}>
                {flow.adding ? "Adding…" : "Add to calendar"}
              </button>
            </>
          )}
        </div>
      )}
      {!added && run.review && !run.review.events.length ? (
        <p className="plan-quiet">{run.review.calendar_connected ? "Nothing to put on your calendar yet." : "Connect your Google Calendar to add these as events."}</p>
      ) : null}
      {!added ? <ChangeBox flow={flow} /> : null}
      {added ? <ShoppingCard debate={run.debate} review={run.review} start={run.start} /> : null}
      <p className="plan-card__again"><button type="button" className="plan-link" onClick={flow.startOver}>Start over</button></p>
    </section>
  );
}

/** What follows the prompt: the person's request, Thyme's progress, then the plan card. */
export function PlanThread({ flow }: { flow: Flow }) {
  const run = flow.run;
  if (!run) return null;
  const working = run.debate.status === "running";
  return (
    <div className="plan-thread">
      <p className="plan-bubble">{run.said}</p>
      {working ? (
        <div className="plan-progress" role="status" aria-live="polite">
          <span className="plan-progress__dots" aria-hidden="true"><i /><i /><i /></span>
          <span>{run.note ?? progressLine(run.debate)}</span>
          <Steps flow={flow} />
        </div>
      ) : (
        <Result flow={flow} />
      )}
      {working ? <Failure flow={flow} /> : null}
    </div>
  );
}
