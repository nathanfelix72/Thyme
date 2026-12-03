import { useState } from "react";
import { apiFetch } from "../../lib/api";
import { RecipePicker } from "../shop/ChooseRecipes";
import "../shop/shop.css";
import { eventRequest } from "../calendar/busyDays";
import { DayCards } from "./WeekCards";
import { asPlan, changes, editState, fromPlan, hasChanges, isEditReply, move, nameDays } from "./editState.ts";
import type { Change, EditMeal, EditState } from "./editState.ts";
import { chatHistory, planFrom, weekdayName, weekdayShort } from "./planView.ts";
import type { WeekDay } from "./planView.ts";
import { sendChat } from "./planApi";
import type { PlanRecipe } from "./planApi";
import type { DayCard } from "./weekView.ts";

type Slot = { recipe_id: string; title: string; minutes: number; start: string; end: string };
type Failed = { date: string; title: string; reason: string };

async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await apiFetch(path, { method: "POST", body: JSON.stringify(body) });
  const data = await res.json().catch(() => null);
  if (!res.ok || !data) throw new Error(typeof data?.detail === "string" ? data.detail : "Couldn't reach your calendar. Try again.");
  return data as T;
}

/** The week in edit mode. Nothing touches the calendar until Done. */
export function EditWeek({ start, days, today, timezone, cards, recipes, onClose, onSaved, onCleared, onEatingOut, addOn }: {
  start: string; days: WeekDay[]; today: string; timezone: string; cards: DayCard[]; recipes: PlanRecipe[];
  onClose: () => void;
  /** Reread the calendar. */
  onSaved: () => void;
  onEatingOut: (date: string, eatingOut: boolean) => void;
  /** Opened from a day's "+ Add a meal": start with that day's picker. */
  addOn?: string | null;
  /** "Clear this week" ran: drop the week's draft. */
  onCleared: () => void;
}) {
  const [original] = useState<EditState>(() => editState(start, days, today, new Set(cards.filter((c) => c.dinner?.draft).map((c) => c.date))));
  const [clearing, setClearing] = useState(false);
  const [state, setState] = useState<EditState>(original);
  const [adding, setAdding] = useState<Record<string, string>>(() => (addOn ? { [addOn]: "" } : {}));
  const [dragged, setDragged] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  /** What's left after a "Done" that partly failed. */
  const [pending, setPending] = useState<Change | null>(null);
  const [failed, setFailed] = useState<Failed[]>([]);

  const names = recipes.map((r) => ({ recipe_id: r.recipe_id, title: r.title })).sort((a, b) => a.title.localeCompare(b.title));
  const locked = busy || pending !== null;
  const dates = Object.keys(state).sort();

  const fresh = (slot: Slot): EditMeal => ({
    key: `new:${slot.recipe_id}:${slot.start}`, title: slot.title, recipeId: slot.recipe_id, minutes: slot.minutes, start: null, end: null, eventIds: [],
  });

  async function pick(date: string, recipeId: string | null) {
    setBusy(true);
    setNote(null);
    try {
      const exclude = Object.values(state).flatMap((m) => (m?.recipeId ? [m.recipeId] : []));
      const slot = await post<Slot>("/api/plan/slot", { date, timezone_name: timezone, recipe_id: recipeId, exclude });
      setState((s) => ({ ...s, [date]: fresh(slot) }));
      setAdding((a) => Object.fromEntries(Object.entries(a).filter(([d]) => d !== date)));
    } catch (err) {
      setNote(err instanceof Error ? err.message : "Couldn't find a time.");
    } finally {
      setBusy(false);
    }
  }

  async function tell() {
    const message = nameDays(text.trim(), state);
    if (!message || locked) return;
    setBusy(true);
    setNote(null);
    const r = await sendChat(message, timezone, chatHistory([], asPlan(state, timezone)), null);
    setBusy(false);
    if (!r.ok) return setNote(r.text);
    const plan = planFrom(r.body);
    if (!isEditReply(r.body)) {
      // A fresh plan (or anything else) isn't a change to these dinners.
      setNote(plan ? "I couldn't turn that into a change to this week, so nothing changed. Try naming a day, like \"Move the lasagna to Thursday\"." : r.body.message);
      return;
    }
    if (plan) {
      setState((s) => fromPlan(s, plan));
      setText("");
    }
    setNote(r.body.message.replace(/ Nothing has been scheduled\./g, "").replace(/\s*Review the proposed plan below\./g, ""));
  }

  /** Delete what changed, then create the new dinners. What fails is named and can be tried again. */
  async function save(todo: Change) {
    setBusy(true);
    setNote(null);
    const problems: Failed[] = [];
    const left: Change = { remove: [], add: [] };
    try {
      for (const item of todo.remove) {
        try {
          const result = await post<{ failed: unknown[] }>("/api/plan/upcoming/clear", { timezone_name: timezone, event_ids: item.eventIds });
          if (result.failed.length) throw new Error("Google Calendar wouldn't delete it.");
        } catch (err) {
          problems.push({ date: item.date, title: `Remove ${item.title}`, reason: err instanceof Error ? err.message : "Failed." });
          left.remove.push(item);
        }
      }
      for (const item of todo.add) {
        try {
          if (left.remove.some((r) => r.date === item.date)) throw new Error("The old dinner is still there.");
          let when: { start: string; end: string };
          if (item.sameTime) {
            when = { start: new Date(new Date(item.sameTime).getTime() - item.meal.minutes * 60000).toISOString(), end: item.sameTime };
          } else {
            when = await post<Slot>("/api/plan/slot", { date: item.date, timezone_name: timezone, recipe_id: item.meal.recipeId });
          }
          const event = { role: "cook", meal_name: item.meal.title, recipe_id: item.meal.recipeId, start: when.start, end: when.end, event_type: "cooking" as const };
          const res = await post<{ success: boolean }>(`/api/calendar/cooking-events?timezone_name=${encodeURIComponent(timezone)}`,
            eventRequest(event, { description: `Prepare ${item.meal.title}.`, buffer_minutes: 15 }));
          if (!res.success) throw new Error("Could not confirm it.");
        } catch (err) {
          problems.push({ date: item.date, title: `Add ${item.meal.title}`, reason: err instanceof Error ? err.message : "Failed." });
          left.add.push(item);
        }
      }
    } finally {
      setBusy(false);
    }
    onSaved();
    if (problems.length) {
      setFailed(problems);
      setPending(left);
    } else {
      onClose();
    }
  }

  function done() {
    const todo = pending ?? changes(original, state);
    if (!hasChanges(todo)) return onClose();
    void save(todo);
  }

  /** The dinners on the calendar from today on, as loaded. */
  const onCalendar = Object.entries(original).flatMap(([date, m]) => (m?.eventIds.length ? [{ date, meal: m }] : []));

  function clearWeek() {
    setClearing(false);
    onCleared();
    if (!onCalendar.length) return onClose();
    void save({ remove: onCalendar.map(({ date, meal }) => ({ date, title: meal.title, eventIds: meal.eventIds })), add: [] });
  }

  const edited: DayCard[] = cards.map((card) => {
    if (!(card.date in state)) return card;
    const meal = state[card.date];
    const untouched = (original[card.date]?.key ?? null) === (meal?.key ?? null);
    return {
      ...card,
      dinner: meal ? (untouched && card.dinner ? card.dinner : { title: meal.title, recipeId: meal.recipeId, note: `${meal.minutes} min`, cost: null, tags: [], draft: true }) : untouched ? card.dinner : null,
    };
  });

  return (
    <>
      <section className="edit-bar" aria-label="Editing this week">
        <p>Editing this week. Swap or remove a meal, add one to an open day, or drag a meal to another day. Your calendar updates when you click Done.</p>
        <div>
          <button type="button" className="plan-btn plan-btn--quiet" disabled={busy} onClick={onClose}>{pending ? "Close" : "Cancel"}</button>
          <button type="button" className="plan-btn" disabled={busy} onClick={done}>{busy ? "Working…" : pending ? "Try again" : "Done"}</button>
        </div>
        {failed.length && pending ? (
          <div className="plan-guard" role="alert">
            <p>These changes didn't reach your calendar:</p>
            <ul>{failed.map((f) => <li key={`${f.date}-${f.title}`}>{weekdayName(f.date)}: {f.title}. {f.reason}</li>)}</ul>
          </div>
        ) : null}
      </section>

      <DayCards
        cards={edited}
        recipes={recipes}
        onOpen={() => undefined}
        onEatingOut={locked ? undefined : onEatingOut}
        itemProps={(card) => (card.date in state && !locked ? {
          draggable: Boolean(state[card.date]),
          onDragStart: (e) => { setDragged(card.date); e.dataTransfer.setData("text/plain", card.date); },
          onDragOver: (e) => e.preventDefault(),
          onDrop: (e) => {
            e.preventDefault();
            const from = dragged ?? e.dataTransfer.getData("text/plain");
            if (from) setState((s) => move(s, from, card.date));
            setDragged(null);
          },
        } : {})}
        extra={(card) => {
          if (!(card.date in state)) return card.dinner?.draft ? <p className="plan-quiet">In your draft: change it there.</p> : null;
          const meal = state[card.date];
          const day = weekdayName(card.date);
          if (meal) {
            return (
              <div className="day-card__draft">
                <div className="day-card__buttons">
                  <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" disabled={locked} aria-label={`Swap ${day}`} onClick={() => void pick(card.date, null)}>Swap</button>
                  <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" disabled={locked} aria-label={`Remove ${day}`} onClick={() => setState((s) => ({ ...s, [card.date]: null }))}>Remove</button>
                </div>
                <select className="day-card__move" value="" disabled={locked} aria-label={`Move ${day}'s dinner to…`} onChange={(e) => e.target.value && setState((s) => move(s, card.date, e.target.value))}>
                  <option value="">Move to…</option>
                  {dates.filter((d) => d !== card.date).map((d) => <option key={d} value={d}>{weekdayShort(d)}{state[d] ? " (swap)" : ""}</option>)}
                </select>
              </div>
            );
          }
          return (
            <div className="day-card__draft">
              {card.date in adding ? (
                <RecipePicker recipes={names} value={adding[card.date]} label={`Recipe for ${day}`} onChange={(title) => {
                  setAdding((a) => ({ ...a, [card.date]: title }));
                  const found = names.find((r) => r.title.toLowerCase() === title.trim().toLowerCase());
                  if (found) void pick(card.date, found.recipe_id);
                }} />
              ) : (
                <button type="button" className="plan-btn plan-btn--quiet plan-btn--small" disabled={locked} onClick={() => setAdding((a) => ({ ...a, [card.date]: "" }))}>+ Add a meal</button>
              )}
            </div>
          );
        }}
      />

      <form className="plan-change" onSubmit={(e) => { e.preventDefault(); void tell(); }}>
        <label htmlFor="edit-tell">Or tell Thyme a change</label>
        <div>
          <input id="edit-tell" placeholder="Move the lasagna to Thursday" value={text} maxLength={500} disabled={locked} onChange={(e) => setText(e.target.value)} />
          <button type="submit" className="plan-btn plan-btn--quiet" disabled={locked || !text.trim()}>Send</button>
        </div>
        {note ? <p className="plan-quiet" role="status">{note}</p> : null}
      </form>

      {clearing ? (
        <div className="plan-guard" role="alertdialog" aria-label="Clear this week">
          <p>
            Clear this week? {onCalendar.length
              ? `This deletes ${onCalendar.length} upcoming dinner${onCalendar.length === 1 ? "" : "s"} and any prep steps from your calendar: ${onCalendar.map(({ date, meal }) => `${weekdayShort(date)} ${meal.title}`).join(", ")}.`
              : "There are no upcoming dinners on your calendar."}
            {cards.some((c) => c.dinner?.draft) ? " Your draft for this week is discarded too." : ""}
          </p>
          <div>
            <button type="button" className="plan-btn plan-btn--quiet" onClick={() => setClearing(false)}>Keep them</button>
            <button type="button" className="plan-btn" onClick={clearWeek}>Clear week</button>
          </div>
        </div>
      ) : (
        <p className="plan-clear">
          <button type="button" className="plan-link" disabled={locked || (!onCalendar.length && !cards.some((c) => c.dinner?.draft))} onClick={() => setClearing(true)}>Clear this week</button>
        </p>
      )}
    </>
  );
}
