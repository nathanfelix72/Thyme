// Busy-day choices on the plan card (backend: calendar/busy_days.py). Pure helpers, so `npm test` covers
// the wording, the chat commands the choices send, and which calendar events approval creates.

export type BusyKind = "slow_cooker" | "pressure_cooker" | "leftovers" | "pantry_leftovers" | "make_ahead" | "quick" | "no_cook" | "skip";

export type BusyOption = {
  id: string;
  kind: BusyKind;
  recipe_id: string | null;
  meal_name: string | null;
  minutes: number | null;
  start: string | null;
  when_date?: string | null;
  finish_start?: string;
  /** Leftovers of a recipe that already makes enough for two dinners: no doubling, no extra cooking. */
  natural?: boolean;
  /** A leftovers night from the pantry: how many servings, and the use-by date. */
  servings?: number;
  use_by?: string;
};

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

export type PlanMealLike = {
  date: string;
  day?: string;
  status: string;
  recipe_id?: string;
  meal_name?: string;
  start?: string;
  end?: string;
  events?: PlanEvent[];
  plan_mode?: BusyKind;
  busy_options?: BusyOption[];
  busy_selected?: string;
  busy_note?: string;
  batch?: "double";
  leftovers_for?: string;
  leftovers_of?: string;
  /** The recipe serves at least twice the household: it covers this many dinners. */
  makes_dinners?: number;
  natural_leftovers?: boolean;
  /** A leftovers night eats this pantry item (it is used up when the plan is approved). */
  pantry_item_id?: string;
};

export type LeftoverOffer = { item_id: string; name: string; servings: number | null; use_by: string; date: string };

export const BUSY_ICONS: Record<BusyKind, string> = {
  slow_cooker: "🍲",
  pressure_cooker: "⚡",
  leftovers: "♻️",
  pantry_leftovers: "🥣",
  make_ahead: "📅",
  quick: "⏱️",
  no_cook: "🥗",
  skip: "🚫",
};

export const BUSY_LABELS: Record<BusyKind, string> = {
  slow_cooker: "Slow cooker",
  pressure_cooker: "Pressure cooker",
  leftovers: "Leftovers",
  pantry_leftovers: "Leftovers night",
  make_ahead: "Make ahead",
  quick: "Quick meal",
  no_cook: "No-cook",
  skip: "Skip",
};

/** "2030-03-05" -> "Tuesday" (local, no time zone surprises). */
export function weekdayName(date: string): string {
  const [y, m, d] = date.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-US", { weekday: "long" });
}

/** The chat command a choice sends; the server handles it exactly like the typed phrase. */
export function busyIntent(kind: BusyKind, date: string): string {
  const day = weekdayName(date);
  switch (kind) {
    case "leftovers": return `make ${day} leftovers`;
    case "pantry_leftovers": return `use leftovers on ${day}`;
    case "slow_cooker": return `slow cooker for ${day}`;
    case "pressure_cooker": return `instant pot for ${day}`;
    case "make_ahead": return `make-ahead for ${day}`;
    case "quick": return `quick meal for ${day}`;
    case "no_cook": return `no-cook for ${day}`;
    case "skip": return `skip ${day}`;
  }
}

function shortDate(date: string): string {
  const [y, m, d] = date.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}

function clock(value: string, timezone: string): string {
  return new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", timeZone: timezone }).format(new Date(value));
}

export function optionTitle(option: BusyOption): string {
  if (option.kind === "skip") return "Skip: no meal planned";
  if (option.kind === "pantry_leftovers") return option.meal_name ?? "Leftovers from the pantry";
  if (option.kind === "leftovers") return `Leftovers of ${option.meal_name ?? "the day before"}`;
  return option.meal_name ?? BUSY_LABELS[option.kind];
}

/** When the hands-on time happens, e.g. "Prep 20 min · 9:30 AM". */
export function optionWhen(option: BusyOption, timezone: string): string {
  if (option.kind === "pantry_leftovers") {
    const by = option.use_by ? shortDate(option.use_by) : "";
    return `${option.servings ?? ""} servings · no cooking, no groceries${by ? ` · use by ${by}` : ""}`.trim();
  }
  if (option.kind === "leftovers" && option.natural) return "No extra cooking: the day before already makes enough";
  if (option.kind === "no_cook") return "No cooking";
  if (option.kind === "skip" || !option.start) return option.kind === "skip" ? "Eating out or other plans" : "";
  const at = clock(option.start, timezone);
  const minutes = option.minutes != null ? `${option.minutes} min` : "";
  const before = option.when_date ? weekdayName(option.when_date) : "";
  switch (option.kind) {
    case "slow_cooker":
    case "pressure_cooker": return `Prep ${minutes} · ${at}`;
    case "quick": return `Cook ${minutes} · ${at}`;
    case "leftovers": return `Double batch ${before ? `on ${before}` : "the day before"} · ${at}`;
    case "make_ahead":
      return `Prep ${minutes} ${before ? `${before} ` : ""}· ${at}${option.finish_start ? `, then reheat ${clock(option.finish_start, timezone)}` : ""}`;
  }
}

/** The calendar events approving this meal creates (nothing for skip or leftovers: the double batch is the earlier day's event). */
export function eventsFor(meal: PlanMealLike): PlanEvent[] {
  if (meal.events && meal.events.length > 0) return meal.events;
  if (meal.status === "proposed" && meal.meal_name && meal.start && meal.end) {
    return [{ role: "cook", title: null, meal_name: meal.meal_name, recipe_id: meal.recipe_id ?? null, start: meal.start, end: meal.end, event_type: "cooking" }];
  }
  return [];
}

/** Has something to put on the calendar. */
export function isPostable(meal: PlanMealLike): boolean {
  const events = eventsFor(meal);
  return (meal.status === "proposed" || meal.status === "busy_day") && events.length > 0 && events.every(event => Boolean(event.recipe_id));
}

/** Counts as a planned meal (leftovers do; skip and unfilled days don't). */
export function isPlanned(meal: PlanMealLike): boolean {
  return meal.status === "proposed" || (meal.status === "busy_day" && !!meal.plan_mode && meal.plan_mode !== "skip");
}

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

/** The plan as it travels with each chat message: without the budget summary (the server recomputes it),
 *  which would otherwise push the history past its per-message limit. */
export function forChat<T extends object>(plan: T): Omit<T, "budget"> {
  const { budget: _budget, ...rest } = plan as T & { budget?: unknown };
  return rest;
}

/** What approving a plan does to the pantry: leftovers nights eat their item; a recipe that makes more than the
 *  household needs (and has no leftovers night planned) leaves leftovers that become available on its day. */
export function leftoverActions(plan: { meals: PlanMealLike[] }): { use: string[]; expect: { recipe_id: string; meal_date: string }[] } {
  const use = plan.meals.filter((m) => m.status === "busy_day" && m.plan_mode === "pantry_leftovers" && m.pantry_item_id).map((m) => m.pantry_item_id as string);
  const expect = plan.meals
    .filter((m) => m.status === "proposed" && m.recipe_id && m.makes_dinners && !m.leftovers_for && !m.batch)
    .map((m) => ({ recipe_id: m.recipe_id as string, meal_date: m.date }));
  return { use, expect };
}
