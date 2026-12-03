// The calendar events the Plan page creates when a plan is added (backend: calendar/week_plan.py builds them).
// Pure helpers, so `npm test` covers the request body.

export type PlanEvent = {
  role: string;
  title?: string | null;
  meal_name: string;
  recipe_id?: string | null;
  date?: string;
  serves_date?: string | null;
  start: string;
  end: string;
  event_type: "cooking" | "prep";
  batch?: "double" | null;
};

export function eventKey(event: PlanEvent): string {
  return `${event.event_type}|${event.start}|${event.title ?? event.meal_name}`;
}

/** The POST body for one event (the fields the confirm endpoint accepts). */
export function eventRequest(event: PlanEvent, extra: { description: string; buffer_minutes: number }): Record<string, unknown> {
  return {
    meal_name: event.meal_name, start: event.start, end: event.end, ...extra, confirmed: true,
    ...(event.recipe_id ? { recipe_id: event.recipe_id } : {}),
    ...(event.title ? { title: event.title } : {}),
    ...(event.event_type !== "cooking" ? { event_type: event.event_type } : {}),
    ...(event.serves_date && (event.event_type === "prep" || event.role === "finish") ? { serves_date: event.serves_date } : {}),
    ...(event.batch ? { batch: event.batch } : {}),
  };
}
