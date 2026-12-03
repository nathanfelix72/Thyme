// The Plan page's pure logic: reading the prompt, choosing which nights to plan, the conversation sent to the
// planner (/api/calendar/chat), and every sentence the plan card shows. Free of React so `npm test` covers it.
import { busyIntent, forChat, isPlanned, isPostable, optionTitle, optionWhen } from "../calendar/busyDays.ts";
import type { BusyKind, LeftoverOffer, PlanEvent, PlanMealLike } from "../calendar/busyDays.ts";
import type { PlanBudget } from "../budget/budgetView.ts";

export type Meal = "breakfast" | "lunch" | "dinner";
export const MEALS: Meal[] = ["breakfast", "lunch", "dinner"];

export type DayLabel = "open" | "some" | "busy" | "eating_out" | "unknown" | "past";

export type WeekDay = {
  date: string; label: DayLabel; free_minutes: number | null; longest_minutes?: number | null;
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

export function sundayOf(d: Date): Date {
  const copy = new Date(d);
  copy.setDate(copy.getDate() - copy.getDay());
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

/** "75 min to cook" / "No evening time" / "Eating out"; nothing when the calendar can't be read. */
export function freeText(day: WeekDay): string {
  if (day.label === "eating_out") return "Eating out";
  if (day.label === "past" || day.free_minutes == null) return "";
  if (day.free_minutes < 20) return "No evening time";
  return `${day.free_minutes} min to cook`;
}

/** The one line under the strip, before a plan exists. */
export function weekSummary(days: WeekDay[]): string {
  const live = days.filter((d) => d.label !== "past");
  const busy = live.filter((d) => d.label === "busy").map((d) => weekdayName(d.date));
  const out = live.filter((d) => d.label === "eating_out").map((d) => weekdayName(d.date));
  const parts: string[] = [];
  if (busy.length) parts.push(`${joinNames(busy)} ${busy.length === 1 ? "is" : "are"} busy.`);
  if (out.length) parts.push(`You're eating out ${joinNames(out)}.`);
  if (!parts.length) {
    if (live.length && live.every((d) => d.label === "unknown")) return "";
    return live.length ? "Your evenings look open." : "";
  }
  return parts.join(" ");
}

export const DRAFT_NOTE = "Dashed meals are a draft. Nothing is on your calendar yet.";

// ---------------------------------------------------------------------------------------- reading the prompt

export type ParsedPrompt = {
  /** Weekday numbers (Sunday = 0) the person named; null when they didn't say. */
  weekdays: number[] | null;
  meals: Meal[] | null;
  servings: number | null;
  budget: number | null;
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

  return {
    weekdays,
    meals: meals.length ? meals : null,
    servings: servings && servings >= 1 && servings <= 24 ? servings : null,
    budget: budget && budget > 0 ? budget : null,
  };
}

// ---------------------------------------------------------------------------------------- which nights to plan

export type Cell = { kind: "plan" } | { kind: "making"; title: string };

/** Day n (1-based, day 1 = the strip's first day) -> the meals to plan, from a typed prompt and the calendar.
 *  Dinners on days that are not "Eating out" and not in the past, unless the prompt said otherwise. */
export function cellsFromPrompt(days: WeekDay[], parsed: ParsedPrompt): Record<string, Cell> {
  const cells: Record<string, Cell> = {};
  days.forEach((day, n) => {
    if (day.label === "past") return;
    const weekday = parseDate(day.date).getDay();
    if (parsed.weekdays) {
      if (!parsed.weekdays.includes(weekday)) return;
    } else if (day.label === "eating_out") {
      return;
    }
    cells[`${n + 1}-dinner`] = { kind: "plan" };
  });
  return cells;
}

/** The Customize grid starts from the calendar: dinners every evening that isn't eating out. */
export function defaultCells(days: WeekDay[]): Record<string, Cell> {
  return cellsFromPrompt(days, { weekdays: null, meals: null, servings: null, budget: null });
}

/** The dates of the grid's dinners, in order. */
export function dinnerDates(cells: Record<string, Cell>, start: string): string[] {
  return Object.keys(cells)
    .filter((key) => key.endsWith("-dinner"))
    .map((key) => Number(key.split("-")[0]))
    .sort((a, b) => a - b)
    .map((day) => addDays(start, day - 1));
}

/** Named nights that have already gone by, to say so instead of silently dropping them. */
export function passedNights(days: WeekDay[], parsed: ParsedPrompt): string[] {
  if (!parsed.weekdays) return [];
  return days.filter((d) => d.label === "past" && parsed.weekdays!.includes(parseDate(d.date).getDay())).map((d) => weekdayName(d.date));
}

export const wantsNextWeek = (prompt: string): boolean => /\bnext week\b/i.test(prompt);

/** Her validation, kept: every "I'm making it" meal needs a recipe picked from the list. */
export function unpickedCount(cells: Record<string, Cell>, titles: Set<string>): number {
  return Object.values(cells).filter((c) => c.kind === "making" && !titles.has(c.title.trim().toLowerCase())).length;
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

/** Pre-selected: the calendar when it's connected and the budget when one is set. */
export function defaultAims(opts: { calendar: boolean; budget: number | null }): AimId[] {
  return [...(opts.calendar ? ["calendar" as const] : []), ...(opts.budget ? ["budget" as const] : [])];
}

/** The Customize panel's choices as the planner takes them. */
export function customSettings(form: {
  start: string; cells: Record<string, Cell>; servings: number; budget: string; maxMinutes: string; leftovers: boolean;
  aims: AimId[]; recipeIds: Map<string, string>;
}): PlanSettings {
  const fixed = Object.entries(form.cells).flatMap(([key, cell]) => {
    if (cell.kind !== "making" || !key.endsWith("-dinner")) return [];
    const id = form.recipeIds.get(cell.title.trim().toLowerCase());
    return id ? [{ date: addDays(form.start, Number(key.split("-")[0]) - 1), recipe_id: id }] : [];
  });
  const cap = Number(form.budget);
  const offered = new Set(AIMS.filter((a) => !a.soon).map((a) => a.id));
  return {
    dates: dinnerDates(form.cells, form.start),
    servings: form.servings,
    ...(cap > 0 ? { budget: cap } : {}),
    ...(Number(form.maxMinutes) > 0 ? { max_minutes: Number(form.maxMinutes) } : {}),
    leftovers: form.leftovers,
    fixed,
    aims: form.aims.filter((a) => offered.has(a) && (a !== "budget" || cap > 0)),
  };
}

// ---------------------------------------------------------------------------------------- the request sent to the planner

export const PROMPT_LIMIT = 500;
/** Sent when nothing was typed: the planner recognises it and plans without asking the model. */
export const PLAIN_REQUEST = "Plan my dinners";

/** What the page fixes by code (backend: calendar/plan_settings.py). */
export type PlanSettings = {
  dates: string[];
  servings?: number;
  budget?: number;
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
  if (planFrom(reply) && reply.decision?.action !== "edit_plan" && !reply.pantry_updates?.length) return null;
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

export type RowKind = "meal" | "busy" | "scheduled" | "empty";

export type Row = {
  date: string; weekday: string; kind: RowKind; title: string; recipe_id: string | null;
  note: string; cost: string | null; tag: string | null; meal: PlannedMeal;
};

export function money(value: number): string {
  const rounded = Math.round(value * 100) / 100;
  return Number.isInteger(rounded) ? `$${rounded.toLocaleString("en-US")}` : `$${rounded.toFixed(2)}`;
}

function clock(value: string, timezone: string): string {
  return new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", timeZone: timezone }).format(new Date(value));
}

/** "Already scheduled: Chili (5:00 PM–6:00 PM)" -> "Chili". */
function scheduledTitle(reason: string | undefined): string {
  return reason?.match(/^Already scheduled: (.+?) \(/)?.[1] ?? "Already planned";
}

export function buildRows(plan: MealPlan): Row[] {
  const costs = plan.budget?.status === "ok" ? plan.budget.meals : [];
  return [...plan.meals]
    .sort((a, b) => a.date.localeCompare(b.date))
    .map((meal) => {
      const base = { date: meal.date, weekday: weekdayName(meal.date), recipe_id: meal.recipe_id ?? null, meal };
      const found = costs.find((c) => c.date === meal.date)?.cost;
      const cost = found != null && found > 0 ? money(found) : null;
      if (meal.status === "proposed") {
        const note = [meal.duration_minutes ? `${meal.duration_minutes} min` : "", meal.start ? `start ${clock(meal.start, plan.timezone)}` : ""].filter(Boolean).join(" · ");
        const tag = meal.fixed ? "You're making it" : meal.saved_pick ? "From Saved" : meal.batch === "double" ? "Double batch" : meal.makes_dinners ? `Makes ${meal.makes_dinners} dinners` : null;
        return { ...base, kind: "meal" as const, title: meal.meal_name ?? "Dinner", note, cost, tag };
      }
      if (meal.status === "busy_day") {
        const option = meal.busy_options?.find((o) => o.id === meal.busy_selected);
        const skipped = meal.plan_mode === "skip" || !meal.plan_mode;
        const title = skipped ? "No meal planned" : option ? optionTitle(option) : meal.meal_name ?? "Busy night";
        const tag = meal.plan_mode === "leftovers" || meal.plan_mode === "pantry_leftovers" ? "Leftovers" : "Busy night";
        return { ...base, kind: "busy" as const, title, note: option ? optionWhen(option, plan.timezone) : "", cost: skipped ? null : cost, tag };
      }
      if (meal.status === "already_scheduled") {
        return { ...base, kind: "scheduled" as const, title: scheduledTitle(meal.reason), note: "Already on your calendar", cost: null, tag: null };
      }
      if (meal.status === "unavailable") {  // no cooking time, and no busy-night way fits either
        return { ...base, kind: "busy" as const, title: "No dinner yet", note: meal.reason ?? "", cost: null, tag: "Busy night" };
      }
      return { ...base, kind: "empty" as const, title: "No dinner", note: meal.reason ?? "", cost: null, tag: null };
    });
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

/** "5 dinners for 4 · 1 busy night". */
export function planSubtitle(plan: MealPlan, household: number): string {
  const count = plan.meals.filter(isPlanned).length;
  const people = plan.servings ?? household;
  const parts = [`${count} dinner${count === 1 ? "" : "s"} for ${people}`];
  if (plan.busy_days) parts.push(`${plan.busy_days} busy night${plan.busy_days === 1 ? "" : "s"}`);
  return parts.join(" · ");
}

/** "$96 of $120", or just "$96" without a budget; null when prices are unavailable. */
export function budgetBadge(plan: MealPlan | null): string | null {
  const b = plan?.budget;
  if (!b || b.status !== "ok" || b.estimated_total == null) return null;
  return b.budget ? `${money(b.estimated_total)} of ${money(b.budget)}` : money(b.estimated_total);
}

/** The short reasons under "Why these meals?". */
export function whyBullets(plan: MealPlan): string[] {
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

/** date -> the meal shown on the week strip: dashed while a draft, solid once it's on the calendar. */
export function stripMeals(plan: MealPlan | null, added: Set<string>, days: WeekDay[] = []): Map<string, { title: string; solid: boolean }> {
  const map = new Map<string, { title: string; solid: boolean }>();
  const confirm = () => {
    for (const d of days) if (d.dinner) map.set(d.date, { title: d.dinner, solid: true });
    return map;
  };
  if (!plan) return confirm();
  for (const row of buildRows(plan)) {
    if (row.kind === "scheduled") map.set(row.date, { title: row.title, solid: true });
    else if (row.kind !== "empty" && isPlanned(row.meal)) map.set(row.date, { title: row.title, solid: added.has(row.date) });
  }
  return confirm();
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
