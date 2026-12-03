// The Plan page's pure logic: reading the prompt, choosing which nights to plan, the conversation sent to the
// planner (/api/calendar/chat), and every sentence the plan card shows. Free of React so `npm test` covers it.
import { busyIntent, forChat, isPostable, optionTitle, optionWhen } from "../calendar/busyDays.ts";
import type { BusyKind, LeftoverOffer, PlanEvent, PlanMealLike } from "../calendar/busyDays.ts";
import type { PlanBudget } from "../budget/budgetView.ts";

export type Meal = "breakfast" | "lunch" | "dinner";
export const MEALS: Meal[] = ["breakfast", "lunch", "dinner"];

export type DayLabel = "open" | "some" | "busy" | "eating_out" | "unknown" | "past";

export type WeekDay = {
  date: string; label: DayLabel; free_minutes: number | null; longest_minutes?: number | null;
  /** Other events around the usual dinner time. */
  busy_times?: { start: string; end: string }[];
  /** false: nothing is free near dinner, before or after. */
  room_near_dinner?: boolean | null;
  /** Set when the night is a meal out: an event says so, or you marked it. */
  eating_out?: { by: "you" | "calendar"; title: string | null } | null;
  /** The Thyme dinner already on the calendar that night. */
  dinner?: string | null;
  /** The Thyme events for that night. */
  events?: DayEvent[];
  /** A no-cook or leftover dinner Thyme kept for that night (no calendar event). */
  kept_dinner?: { title: string; recipe_id?: string | null; leftovers?: boolean } | null;
  /** A lunch planned for that day (kept by Thyme; lunches aren't calendar events). */
  lunch?: PlannedLunch | null;
};

export type DayEvent = {
  event_id: string; title: string; meal_name: string; recipe_id?: string | null; event_type: "cooking" | "prep";
  start: string; end: string; batch?: "double" | null; serves_date?: string | null;
};

export type PlannedLunch = { date: string; meal_name: string; recipe_id?: string | null; leftovers_of?: string | null };

export type WeekOverview = {
  calendar_connected: boolean;
  /** false: the meals on the calendar couldn't be read. */
  events_loaded?: boolean;
  dinner_time: string;
  days: WeekDay[];
  defaults: { household: number; weekly_budget: number | null; shopping_preference: string | null; allergies: string[] };
};

// ---------------------------------------------------------------------------------------- dates

export function isoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export function parseDate(iso: string): Date {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
}

export function addDays(iso: string, n: number): string {
  const d = parseDate(iso);
  d.setDate(d.getDate() + n);
  return isoDate(d);
}

/** The Monday on or before `d`: weeks run Monday to Sunday. */
export function mondayOf(d: Date): Date {
  const copy = new Date(d);
  copy.setDate(copy.getDate() - ((copy.getDay() + 6) % 7));
  copy.setHours(0, 0, 0, 0);
  return copy;
}

const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
export const weekdayName = (iso: string): string => WEEKDAYS[parseDate(iso).getDay()];
export const weekdayShort = (iso: string): string => weekdayName(iso).slice(0, 3);

/** "Wednesday and Thursday" / "Monday, Tuesday and Friday". */
export function joinNames(names: string[]): string {
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** "Dec 7" for the heading. */
export function shortDate(iso: string): string {
  return parseDate(iso).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

// ---------------------------------------------------------------------------------------- the week strip

const LABEL_WORDS: Record<DayLabel, string> = {
  open: "Open", some: "Some time", busy: "Busy", eating_out: "Eating out", unknown: "", past: "",
};

export function labelWord(label: DayLabel): string {
  return LABEL_WORDS[label];
}

/** "Busy 4:30–8:30 · dinner before or after"; null when nothing is in dinner's way. */
export function busyNote(day: Pick<WeekDay, "busy_times" | "room_near_dinner">, timezone?: string): string | null {
  if (!day.busy_times?.length) return null;
  // Evening times need no "pm"; a block that starts in the morning says so.
  const clock = (value: string) =>
    new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", timeZone: timezone }).format(new Date(value))
      .replace(/\s*PM$/i, "").replace(/\s*AM$/i, " am");
  const times = day.busy_times.map((t) => `${clock(t.start)}–${clock(t.end)}`).join(", ");
  return `Busy ${times} · ${day.room_near_dinner === false ? "busy-night ideas" : "dinner before or after"}`;
}

// ---------------------------------------------------------------------------------------- reading the prompt

export type ParsedPrompt = {
  /** Weekday numbers (Sunday = 0) the person named; null when they didn't say. */
  weekdays: number[] | null;
  meals: Meal[] | null;
  servings: number | null;
  budget: number | null;
  /** "nothing over 30 minutes": the most time to cook a dinner. */
  minutes: number | null;
};

const DAY_INDEX: Record<string, number> = {
  sunday: 0, sun: 0, monday: 1, mon: 1, tuesday: 2, tue: 2, tues: 2, wednesday: 3, wed: 3,
  thursday: 4, thu: 4, thur: 4, thurs: 4, friday: 5, fri: 5, saturday: 6, sat: 6,
};
const DAY_WORD = "(sunday|sun|monday|mon|tuesday|tues|tue|wednesday|wed|thursday|thurs|thur|thu|friday|fri|saturday|sat)";

function range(from: number, to: number): number[] {
  const out: number[] = [];
  for (let d = from; ; d = (d + 1) % 7) {
    out.push(d);
    if (d === to || out.length >= 7) break;
  }
  return out;
}

/** Pulls the plain facts out of what was typed (days, meals, household, budget). Everything else (no fish,
 *  something light, use the spinach) is left for the planner, which gets the whole sentence. */
export function parsePrompt(raw: string): ParsedPrompt {
  // A wish for one day ("something light Tuesday") says what to cook that night, not which nights to plan.
  const text = raw.toLowerCase().replace(new RegExp(`\\b(?:something (?:with )?[a-z]+|light|lighter|quick|easy|simple|healthy|hearty|vegetarian|vegan|meatless)\\s+(?:on\\s+|for\\s+)?${DAY_WORD}\\b`, "g"), " ");
  let weekdays: number[] | null = null;

  const span = text.match(new RegExp(`\\b${DAY_WORD}\\s*(?:to|through|thru|-|–|until)\\s*${DAY_WORD}\\b`));
  if (span) {
    weekdays = range(DAY_INDEX[span[1]], DAY_INDEX[span[2]]);
  } else if (/\b(weeknights?|weekdays?)\b/.test(text)) {
    weekdays = [1, 2, 3, 4, 5];
  } else if (/\bweekends?\b/.test(text)) {
    weekdays = [6, 0];
  } else if (/\b(every day|each day|all week|seven days|7 days|whole week|the week)\b/.test(text) && !/\bnot\b/.test(text)) {
    weekdays = [0, 1, 2, 3, 4, 5, 6];
  }
  // Days named "only": "just Monday and Wednesday" / "Monday, Wednesday and Friday dinners".
  if (!weekdays || !span) {
    const named = [...text.matchAll(new RegExp(`\\b${DAY_WORD}\\b`, "g"))].map((m) => DAY_INDEX[m[1]]);
    const picky = /\b(only|just)\b/.test(text) || /\b(dinners?|lunch(es)?|breakfasts?|meals?)\b/.test(text);
    const skipping = /\b(no|not|skip|except|without|off|out|busy|eating out)\b[^.]*\b(sunday|monday|tuesday|wednesday|thursday|friday|saturday)\b/.test(text);
    if (!weekdays && named.length && picky && !skipping) weekdays = [...new Set(named)];
  }

  const meals: Meal[] = [];
  if (/\bbreakfasts?\b/.test(text)) meals.push("breakfast");
  if (/\blunch(es)?\b/.test(text)) meals.push("lunch");
  if (/\b(dinners?|suppers?)\b/.test(text)) meals.push("dinner");

  const people = text.match(/\bfor\s+(\d{1,2})\b(?!\s*(?:minutes?|min|dollars?))/) ?? text.match(/\b(\d{1,2})\s+(?:people|of us|adults|servings|portions)\b/);
  const servings = people ? Number(people[1]) : null;

  const money = text.match(/\$\s?(\d{1,5}(?:\.\d{1,2})?)/) ?? text.match(/\b(\d{2,5})\s*(?:dollars|bucks)\b/);
  const budget = money ? Number(money[1]) : null;

  const limit = text.match(/\b(?:under|within|in|no more than|at most|max(?:imum)?|less than|nothing over|not over|up to)\s+(\d{1,3})\s*(?:minutes?|mins?)\b/)
    ?? text.match(/\b(\d{1,3})[- ]?(?:minute|min)\s+(?:meals?|dinners?|recipes?)\b/);
  const minutes = limit ? Number(limit[1]) : null;

  return {
    weekdays,
    meals: meals.length ? meals : null,
    servings: servings && servings >= 1 && servings <= 24 ? servings : null,
    budget: budget && budget > 0 ? budget : null,
    minutes: minutes && minutes >= 5 && minutes <= 240 ? minutes : null,
  };
}

// ---------------------------------------------------------------------------------------- aims

export type AimId =
  | "calendar" | "budget" | "variety" | "favorites" | "quick" | "saved"
  | "sale" | "waste" | "perishables" | "pantry" | "kids";

export type Aim = { id: AimId; label: string; soon?: boolean };

/** The chips under "Aim for". The ones marked `soon` are shown greyed out: the planner can't honor them yet. */
export const AIMS: Aim[] = [
  { id: "calendar", label: "Fit my calendar" },
  { id: "budget", label: "Stay under budget" },
  { id: "variety", label: "Variety" },
  { id: "favorites", label: "My favorites" },
  { id: "quick", label: "Quick" },
  { id: "saved", label: "Try a saved recipe" },
  { id: "sale", label: "Use what's on sale", soon: true },
  { id: "waste", label: "Little waste (whole packages)", soon: true },
  { id: "perishables", label: "Use perishables first", soon: true },
  { id: "pantry", label: "Use pantry staples", soon: true },
  { id: "kids", label: "Kid friendly", soon: true },
];

export const COMING_SOON = "Coming soon";

// ---------------------------------------------------------------------------------------- the request sent to the planner

export const PROMPT_LIMIT = 500;
/** Sent when nothing was typed: the planner recognises it and plans without asking the model. */
export const PLAIN_REQUEST = "Plan my dinners";

/** What the page fixes by code (backend: calendar/plan_settings.py). */
export type PlanSettings = {
  dates: string[];
  servings?: number;
  budget?: number;
  /** A budget the person typed: code holds the plan to it. */
  strict_budget?: boolean;
  max_minutes?: number;
  leftovers?: boolean;
  /** Recipes the person is making on a given night. */
  fixed?: { date: string; recipe_id: string }[];
  aims?: string[];
  busy_style?: "auto" | "slow_make_ahead" | "leftovers" | "quick";
  lunches?: boolean;
};

// ---------------------------------------------------------------------------------------- the planner's answer

export type PlannedMeal = PlanMealLike & {
  /** A recipe the person said they're making: it isn't swapped. */
  fixed?: boolean;
  /** Chosen because it was saved for later. */
  saved_pick?: boolean;
  duration_minutes?: number;
  servings?: number | null;
  source_url?: string | null;
  reason?: string;
  /** The planner agent's reason for this meal. */
  why?: string;
};

export type MealPlan = {
  timezone: string;
  buffer_minutes: number;
  planned_meals: number;
  meals: PlannedMeal[];
  budget?: PlanBudget;
  budget_cap?: number;
  servings?: number;
  busy_days?: number;
  saved_requested?: boolean;
  lunches?: PlannedLunch[];
  cheapest_total?: number;
  leftover_offers?: LeftoverOffer[];
  planner?: "agent"; // made by the planner agent (changes go back to it by debate_id)
  debate_id?: string;
  /** The planner agent's own words: how the plan answers what the person asked. */
  summary?: string;
  trade_offs?: string[];
};

export type ChatReply = {
  message: string;
  action: string;
  data: unknown;
  decision?: { action?: string };
  pantry_updates?: { name: string; operation: string }[];
};

export type ChatTurn = { role: "user" | "assistant"; content: string };

export function planFrom(reply: ChatReply): MealPlan | null {
  const data = reply.data as MealPlan | null;
  return reply.action === "generate_plan" && data && typeof data === "object" && Array.isArray(data.meals) ? data : null;
}

/** The line Thyme says about a reply: edits and answers in its own words; a fresh plan needs none, except a
 *  pantry change. */
export function replyNote(reply: ChatReply): string | null {
  const plan = planFrom(reply);
  if (plan?.planner === "agent") return reply.message.trim() || null; // the planner agent's summary, always worth reading
  if (plan && reply.decision?.action !== "edit_plan" && !reply.pantry_updates?.length) return null;
  return reply.message.replace(/ Nothing has been scheduled\./g, "").replace(/\bReview the proposed plan below\.\s*/g, "").trim() || null;
}

const HISTORY_LIMIT = 12;
const MARKER_LIMIT = 11990;
const MARKER = "Current editable plan: ";

/** The conversation as the planner expects it: the last turns, then the current draft as structured data. */
export function chatHistory(turns: ChatTurn[], plan: MealPlan | null): ChatTurn[] {
  const history = turns.slice(-HISTORY_LIMIT).map(({ role, content }) => ({ role, content: content.slice(0, 12000) }));
  if (plan) {
    const marker = MARKER + JSON.stringify(forChat(plan));
    if (marker.length <= MARKER_LIMIT) {
      history.push({ role: "assistant", content: "\n" + marker });
      if (history.length > HISTORY_LIMIT) history.shift();
    }
  }
  return history;
}

export const swapMessage = (meal: Pick<PlannedMeal, "date">): string => `Swap ${weekdayName(meal.date)}'s dinner for something different`;

// ---------------------------------------------------------------------------------------- the result card

export function money(value: number): string {
  const rounded = Math.round(value * 100) / 100;
  return Number.isInteger(rounded) ? `$${rounded.toLocaleString("en-US")}` : `$${rounded.toFixed(2)}`;
}

export type NightChoice = {
  id: string; kind: BusyKind; title: string; when: string; selected: boolean;
  /** The chat message choosing it sends; null when it can't be chosen. */
  command: string | null;
};

const NEEDS: [BusyKind, string, string][] = [
  ["slow_cooker", "Slow cooker", "Needs free time to prep that day"],
  ["leftovers", "Leftovers", "Needs a dinner the night before to double"],
  ["make_ahead", "Make ahead", "Needs prep time the day before"],
  ["quick", "Quick meal", "Needs 15 free minutes just before dinner"],
];

/** The buttons under a busy night: what fits your calendar, or (when nothing does) what each way would need. */
export function nightChoices(meal: PlannedMeal, timezone: string): NightChoice[] {
  if (meal.status === "unavailable") {
    return [
      ...NEEDS.map(([kind, title, when]) => ({ id: kind, kind, title, when, selected: false, command: null })),
      { id: "skip", kind: "skip" as const, title: "No dinner planned", when: "Eating out or other plans", selected: true, command: null },
    ];
  }
  if (meal.status !== "busy_day") return [];
  return (meal.busy_options ?? []).map((option) => {
    const selected = option.id === meal.busy_selected;
    // Naming the recipe picks that one when two choices are the same kind.
    const named = option.meal_name && option.kind !== "skip" ? ` (${option.meal_name})` : "";
    return {
      id: option.id, kind: option.kind, title: optionTitle(option), when: optionWhen(option, timezone), selected,
      command: selected ? null : busyIntent(option.kind, meal.date) + named,
    };
  });
}

/** "$96 of $120", or just "$96" without a budget; null when prices are unavailable. */
export function budgetBadge(plan: MealPlan | null): string | null {
  const b = plan?.budget;
  if (!b || b.status !== "ok" || b.estimated_total == null) return null;
  return b.budget ? `${money(b.estimated_total)} of ${money(b.budget)}` : money(b.estimated_total);
}

/** The short reasons under "Why these meals?". */
export function whyBullets(plan: MealPlan): string[] {
  if (plan.planner === "agent") return agentWhy(plan);
  const out: string[] = [];
  for (const m of plan.meals) if (m.status === "busy_day" && m.busy_note) out.push(`${weekdayName(m.date)}: ${m.busy_note}`);
  if (plan.meals.some((m) => m.status === "proposed" && !m.fixed)) out.push("Each recipe fits the time you have that evening.");
  const b = plan.budget;
  if (b?.status === "ok" && b.estimated_total != null) {
    out.push(`Groceries come to about ${budgetBadge(plan)}${b.store_name ? ` at ${b.store_name}` : ""}, with shared ingredients bought once and pantry items left off.`);
    if (b.sale_items.length) out.push(`On sale this week: ${joinNames(b.sale_items.slice(0, 3))}.`);
  }
  return [...new Set(out)].slice(0, 4);
}

/** An agent plan explains itself: its summary, then each night's own reason (what was asked, not just the clock). */
function agentWhy(plan: MealPlan): string[] {
  const out: string[] = [];
  if (plan.summary?.trim()) out.push(plan.summary.trim());
  for (const m of plan.meals) {
    const why = m.why?.trim();
    if (why && m.meal_name) out.push(`${weekdayName(m.date)}, ${m.meal_name}: ${why}`);
    else if (m.status === "busy_day" && m.busy_note) out.push(`${weekdayName(m.date)}: ${m.busy_note}`);
  }
  for (const t of plan.trade_offs ?? []) if (t.trim()) out.push(t.trim());
  if (plan.budget?.status === "ok" && plan.budget.estimated_total != null) out.push(`Groceries come to about ${budgetBadge(plan)}.`);
  return [...new Set(out)];
}

// ---------------------------------------------------------------------------------------- failures

export function planError(status: number | null, detail: unknown): string {
  const text = typeof detail === "string" ? detail : "";
  if (status === null) return "Could not reach Thyme. Check your connection and try again.";
  return text || "Something went wrong while planning. Try again.";
}

// ---------------------------------------------------------------------------------------- after "Add to calendar"

export function addedLine(count: number, remind: { weekday: string; title: string } | null): string {
  const base = `Added ${count} dinner${count === 1 ? "" : "s"} to your calendar.`;
  return remind ? `${base} I'll remind you ${remind.weekday} to start the ${remind.title.toLowerCase()}.` : base;
}

/** The first prep reminder among the events: "Wednesday", "chili". */
export function firstReminder(events: PlanEvent[]): { weekday: string; title: string } | null {
  const prep = events.filter((e) => e.event_type === "prep" && e.role !== "finish").sort((a, b) => a.start.localeCompare(b.start))[0];
  return prep ? { weekday: weekdayName(prep.start.slice(0, 10)), title: prep.meal_name } : null;
}

// ---------------------------------------------------------------------------------------- the shopping list card

/** "12 items · about $86 at Kroger · 2 things you already have are left off". */
export function listLine(budget: PlanBudget | null): string {
  if (!budget || budget.status !== "ok") return budget?.message || "Open the Budget page to see this week's list.";
  const items = budget.grocery.length;
  const have = budget.in_pantry.length;
  const parts = [`${items} item${items === 1 ? "" : "s"}`];
  if (budget.estimated_total != null) parts.push(`about ${money(budget.estimated_total)}${budget.store_name ? ` at ${budget.store_name}` : ""}`);
  if (have) parts.push(`${have} thing${have === 1 ? "" : "s"} you already have ${have === 1 ? "is" : "are"} left off`);
  return parts.join(" · ");
}

/** "Draft total $38 of $46". */
export function draftTotal(plan: MealPlan): string | null {
  const badge = budgetBadge(plan);
  return badge ? `Draft total ${badge}` : null;
}

export type ExtraMeal = { date: string; slot: "lunch" | "dinner"; title: string; recipe_id: string | null; leftovers: boolean };

/** What an accepted plan has besides calendar events: lunches, and dinners that need none (no-cook, leftovers). */
export function extraMeals(plan: MealPlan): ExtraMeal[] {
  const dinners: ExtraMeal[] = plan.meals
    .filter((m) => m.status === "busy_day" && m.plan_mode && m.plan_mode !== "skip" && !isPostable(m))
    .map((m) => ({ date: m.date, slot: "dinner", title: m.meal_name ?? "No-cook dinner", recipe_id: m.recipe_id ?? null, leftovers: m.plan_mode!.endsWith("leftovers") }));
  const lunches: ExtraMeal[] = (plan.lunches ?? []).map((l) => ({
    date: l.date, slot: "lunch", title: l.meal_name, recipe_id: l.recipe_id ?? null, leftovers: Boolean(l.leftovers_of),
  }));
  return [...dinners, ...lunches];
}
