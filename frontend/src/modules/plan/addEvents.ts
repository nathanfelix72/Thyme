// "Add to calendar": every event is tried, each failure is kept by name, and a retry only sends what's missing.
// Free of React so `npm test` covers it.
import { eventKey, eventsFor, isPostable, weekdayName } from "../calendar/busyDays.ts";
import type { PlanEvent, PlanMealLike } from "../calendar/busyDays.ts";

export type FailedEvent = { date: string; title: string; reason: string };

export type AddResult = {
  /** Nights whose events are all on the calendar. */
  nights: string[];
  /** Events created, by eventKey. */
  posted: string[];
  failed: FailedEvent[];
};

export const eventTitle = (event: PlanEvent): string => event.title || `Cook: ${event.meal_name}`;

export async function addEvents<M extends PlanMealLike>(
  meals: M[],
  alreadyPosted: string[],
  /** Creates one event; resolves to null, or to why it couldn't. */
  post: (event: PlanEvent, meal: M) => Promise<string | null>,
  /** Called after each event that's created, to save progress. */
  progress: (state: { nights: string[]; posted: string[] }) => void = () => {},
): Promise<AddResult> {
  const posted = new Set(alreadyPosted);
  const nights: string[] = [];
  const failed: FailedEvent[] = [];
  for (const meal of meals.filter(isPostable)) {
    let whole = true;
    for (const event of eventsFor(meal)) {
      const id = eventKey(event);
      if (posted.has(id)) continue;
      let why: string | null;
      try {
        why = await post(event, meal);
      } catch {
        why = "Could not reach Thyme. Check your connection.";
      }
      if (why) {
        whole = false;
        failed.push({ date: meal.date, title: eventTitle(event), reason: why });
      } else {
        posted.add(id);
        progress({ nights: [...nights], posted: [...posted] });
      }
    }
    if (whole) {
      nights.push(meal.date);
      progress({ nights: [...nights], posted: [...posted] });
    }
  }
  return { nights, posted: [...posted], failed };
}

/** "Thursday: Prep Soup (30 min). This cooking time conflicts…" */
export const failedLine = (f: FailedEvent): string => `${weekdayName(f.date)}: ${f.title}. ${f.reason}`;

/** Planned nights that need no event of their own (leftovers), so they don't look forgotten. */
export function noEventLine(meals: PlanMealLike[]): string | null {
  const days = meals.filter((m) => m.status === "busy_day" && m.plan_mode?.endsWith("leftovers") && !isPostable(m)).map((m) => weekdayName(m.date));
  return days.length ? `${days.join(" and ")} ${days.length === 1 ? "is" : "are"} leftovers, so there's nothing to cook or add.` : null;
}
