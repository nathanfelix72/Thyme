// "Edit week": the dinners being edited, and the calendar changes "Done" has to make. Free of React.
import { addDays, parseDate, weekdayName } from "./planView.ts";
import type { MealPlan, WeekDay } from "./planView.ts";

export type EditMeal = {
  /** Changes whenever the meal is replaced; a meal left alone keeps its key on its date. */
  key: string;
  title: string;
  recipeId: string | null;
  minutes: number;
  /** Its time on the calendar, when it has one. */
  start: string | null;
  end: string | null;
  /** The Thyme events behind it. */
  eventIds: string[];
};

export type EditState = Record<string, EditMeal | null>;

const minutesBetween = (a: string, b: string): number => Math.max(1, Math.round((new Date(b).getTime() - new Date(a).getTime()) / 60000));

/** The editable days (today on) with the dinners on the calendar. Nights the draft holds are left out, so
 *  nothing done here can touch them. */
export function editState(start: string, days: WeekDay[], today: string, drafted: ReadonlySet<string> = new Set()): EditState {
  const state: EditState = {};
  for (let i = 0; i < 7; i++) {
    const date = addDays(start, i);
    if (date < today || drafted.has(date)) continue;
    const events = days.find((d) => d.date === date)?.events ?? [];
    const main = events.find((e) => e.event_type !== "prep") ?? events[0];
    state[date] = main
      ? {
          key: events.map((e) => e.event_id).join("+"), title: main.meal_name, recipeId: main.recipe_id ?? null,
          minutes: minutesBetween(main.start, main.end), start: main.start, end: main.end, eventIds: events.map((e) => e.event_id),
        }
      : null;
  }
  return state;
}

/** Drag or "Move to…": the two days trade places (usually one of them is empty). */
export function move(state: EditState, from: string, to: string): EditState {
  if (from === to || !(from in state) || !(to in state)) return state;
  return { ...state, [from]: state[to], [to]: state[from] };
}

export type Change = {
  /** Events to delete, by night. */
  remove: { date: string; title: string; eventIds: string[] }[];
  /** Dinners to create. `sameTime`: a swap keeps the old dinner's end time. */
  add: { date: string; meal: EditMeal; sameTime: string | null }[];
};

export function changes(original: EditState, edited: EditState): Change {
  const out: Change = { remove: [], add: [] };
  for (const date of Object.keys(edited).sort()) {
    const before = original[date] ?? null;
    const after = edited[date] ?? null;
    if ((before?.key ?? null) === (after?.key ?? null)) continue;
    if (before?.eventIds.length) out.remove.push({ date, title: before.title, eventIds: before.eventIds });
    if (after) {
      // A meal that came from another day gets a new time there; a replacement keeps this day's dinner time.
      const moved = Object.values(original).some((m) => m?.key === after.key);
      out.add.push({ date, meal: after, sameTime: moved ? null : before?.end ?? null });
    }
  }
  return out;
}

export const hasChanges = (c: Change): boolean => c.remove.length + c.add.length > 0;

/** "move the lasagna to Thursday" -> "move Tuesday's meal to Thursday", which the planner understands. */
export function nameDays(text: string, state: EditState): string {
  let out = text;
  for (const [date, meal] of Object.entries(state)) {
    if (!meal) continue;
    const words = meal.title.toLowerCase().match(/[a-z]{4,}/g) ?? [];
    const named = words.find((w) => new RegExp(`\\bthe ${w}s?\\b`, "i").test(out))
      ?? [...words].reverse().find((w) => new RegExp(`\\bthe [a-z ]{0,30}?${w}s?\\b`, "i").test(out));
    if (named) out = out.replace(new RegExp(`\\bthe [a-z ]{0,30}?${named}s?\\b`, "i"), `${weekdayName(date)}'s meal`);
  }
  return out;
}

/** The edit state as the "editable draft" the planner's chat understands. */
export function asPlan(state: EditState, timezone: string): MealPlan {
  const meals = Object.entries(state).map(([date, m]) => {
    const day = weekdayName(date);
    if (!m) return { date, day, status: "removed", reason: "No dinner." };
    const end = m.end ?? new Date(parseDate(date).setHours(18, 0, 0, 0)).toISOString();
    const start = new Date(new Date(end).getTime() - m.minutes * 60000).toISOString();
    return { date, day, status: "proposed", recipe_id: m.recipeId ?? undefined, meal_name: m.title, duration_minutes: m.minutes, start: m.start ?? start, end };
  });
  return { timezone, buffer_minutes: 15, planned_meals: meals.filter((m) => m.status === "proposed").length, meals };
}

/** Only an edit of the dinners we sent may change them. A fresh plan ("I found 3 meals") calls nights with
 *  dinners "already scheduled", which must never read as "remove them". */
export const isEditReply = (reply: { decision?: { action?: string } | null }): boolean => reply.decision?.action === "edit_plan";

/** The planner's edit back onto the edit state. A meal it moved keeps its identity, so only the move is saved.
 *  A night is emptied only when the planner says it removed it. */
export function fromPlan(state: EditState, plan: MealPlan): EditState {
  const next: EditState = { ...state };
  for (const meal of plan.meals) {
    if (!(meal.date in state)) continue;
    if (meal.status === "removed") next[meal.date] = null;
    if (meal.status !== "proposed") continue;
    const same = Object.values(state).find((m) => m && m.recipeId === (meal.recipe_id ?? null) && m.title === meal.meal_name);
    next[meal.date] = same ?? {
      key: `new:${meal.recipe_id}:${meal.date}`, title: meal.meal_name ?? "Dinner", recipeId: meal.recipe_id ?? null,
      minutes: meal.duration_minutes ?? 45, start: null, end: null, eventIds: [],
    };
  }
  return next;
}
