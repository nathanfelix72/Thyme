// The Plan page's pure logic: reading the prompt, turning the week into planner slots, the aims, and every
// sentence the plan card shows. Free of React so `npm test` covers it. The planner itself is the shop
// planner (/api/shop/plan/*); the calendar layer is /api/plan/* (backend: calendar/week_plan.py).

export type Meal = "breakfast" | "lunch" | "dinner";
export const MEALS: Meal[] = ["breakfast", "lunch", "dinner"];

export type DayLabel = "open" | "some" | "busy" | "eating_out" | "unknown" | "past";

export type WeekDay = { date: string; label: DayLabel; free_minutes: number | null; longest_minutes?: number | null };

export type WeekOverview = {
  calendar_connected: boolean;
  dinner_time: string;
  days: WeekDay[];
  defaults: { household: number; weekly_budget: number | null; shopping_preference: string | null; allergies: string[] };
  ai: { ready: boolean; provider: string | null; message: string | null };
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
  const text = raw.toLowerCase();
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

// ---------------------------------------------------------------------------------------- slots

export type Cell = { kind: "plan" } | { kind: "making"; title: string };

/** Day n (1-based, day 1 = the strip's first day) -> the meals to plan, from a typed prompt and the calendar.
 *  Dinners on days that are not "Eating out" and not in the past, unless the prompt said otherwise. */
export function cellsFromPrompt(days: WeekDay[], parsed: ParsedPrompt): Record<string, Cell> {
  const meals = parsed.meals ?? ["dinner"];
  const cells: Record<string, Cell> = {};
  days.forEach((day, n) => {
    if (day.label === "past") return;
    const weekday = parseDate(day.date).getDay();
    if (parsed.weekdays) {
      if (!parsed.weekdays.includes(weekday)) return;
    } else if (day.label === "eating_out") {
      return;
    }
    for (const meal of meals) {
      // Lunch and breakfast have no evening to read; only dinner is skipped for "Eating out".
      if (meal === "dinner" && day.label === "eating_out" && !parsed.weekdays) continue;
      cells[`${n + 1}-${meal}`] = { kind: "plan" };
    }
  });
  return cells;
}

/** The Customize grid starts from the calendar: dinners every evening that isn't eating out. */
export function defaultCells(days: WeekDay[]): Record<string, Cell> {
  return cellsFromPrompt(days, { weekdays: null, meals: null, servings: null, budget: null });
}

export type Slot = { day: number; meal: Meal };

export function slotsFrom(cells: Record<string, Cell>): Slot[] {
  return Object.keys(cells)
    .map((key) => {
      const [day, meal] = key.split("-");
      return { day: Number(day), meal: meal as Meal };
    })
    .sort((a, b) => a.day - b.day || MEALS.indexOf(a.meal) - MEALS.indexOf(b.meal));
}

/** Her validation, kept: every "I'm making it" meal needs a recipe picked from the list. */
export function unpickedCount(cells: Record<string, Cell>, titles: Set<string>): number {
  return Object.values(cells).filter((c) => c.kind === "making" && !titles.has(c.title.trim().toLowerCase())).length;
}

// ---------------------------------------------------------------------------------------- aims

export type AimId =
  | "calendar" | "budget" | "perishables" | "sale" | "pantry" | "waste" | "variety"
  | "favorites" | "new" | "kids";

export type Aim = { id: AimId; label: string; soon?: boolean; planner?: string };

/** The chips under "Aim for". `planner` is the id the shop planner knows; calendar and budget are enforced
 *  by the Plan page itself (the planner takes at most 4 of its own). */
export const AIMS: Aim[] = [
  { id: "calendar", label: "Fit my calendar" },
  { id: "budget", label: "Stay under budget" },
  { id: "perishables", label: "Use perishables first", planner: "fridge" },
  { id: "sale", label: "Use what's on sale", planner: "sale" },
  { id: "pantry", label: "Use pantry staples", planner: "pantry" },
  { id: "waste", label: "Little waste (whole packages)", planner: "use_up" },
  { id: "variety", label: "Variety", planner: "variety" },
  { id: "favorites", label: "My favorites", soon: true },
  { id: "new", label: "Something new", soon: true },
  { id: "kids", label: "Kid friendly", soon: true },
];

export const COMING_SOON = "Coming soon";

/** What's pre-selected: her usual aims, plus the calendar when it's connected and the budget when one is set. */
export function defaultAims(opts: { calendar: boolean; budget: number | null }): AimId[] {
  const aims: AimId[] = ["perishables", "sale", "pantry", "waste"];
  if (opts.calendar) aims.unshift("calendar");
  if (opts.budget) aims.splice(opts.calendar ? 1 : 0, 0, "budget");
  return aims;
}

/** The shop planner's ids for the chosen aims; the planner takes at most 4, in the order they appear above. */
export function plannerPriorities(aims: AimId[]): string[] {
  return AIMS.filter((a) => a.planner && !a.soon && aims.includes(a.id)).map((a) => a.planner as string).slice(0, 4);
}

// ---------------------------------------------------------------------------------------- the request sent to the planner

export type PlanForm = {
  start: string;
  servings: number;
  budget: number | null;
  maxMinutes: number | null;
  leftovers: number;
  cells: Record<string, Cell>;
  aims: AimId[];
  prompt: string;
  /** Recipes the person is making: title (typed) -> id. */
  recipeIds: Map<string, string>;
  timezone: string;
};

export const PROMPT_LIMIT = 500;

/** Words the planner gets besides the prompt: the aims it can't be given as ids. */
export function requestText(form: PlanForm, days: WeekDay[]): string {
  const parts: string[] = [form.prompt.trim()];
  if (form.aims.includes("calendar")) {
    const tight = days.filter((d) => d.label === "busy").map((d) => weekdayName(d.date));
    if (tight.length) parts.push(`${joinNames(tight)} ${tight.length === 1 ? "is" : "are"} busy: choose quick meals or ones that cook themselves.`);
  }
  if (form.budget && form.aims.includes("budget")) parts.push(`Keep groceries under $${Math.round(form.budget)}.`);
  return parts.filter(Boolean).join(" ").slice(0, PROMPT_LIMIT);
}

export function shortlistBody(form: PlanForm, days: WeekDay[]): Record<string, unknown> {
  const fixed = Object.entries(form.cells).flatMap(([key, cell]) => {
    if (cell.kind !== "making") return [];
    const id = form.recipeIds.get(cell.title.trim().toLowerCase());
    const [day, meal] = key.split("-");
    return id ? [{ day: Number(day), meal, recipe_id: id }] : [];
  });
  const priorities = plannerPriorities(form.aims);
  return {
    slots: slotsFrom(form.cells),
    servings: form.servings,
    max_minutes: form.maxMinutes,
    leftovers: form.leftovers,
    start_date: form.start,
    timezone: form.timezone,
    fixed,
    request: requestText(form, days),
    ...(priorities.length ? { priorities } : {}),
  };
}

// ---------------------------------------------------------------------------------------- the planner's answer

export type PlannedMeal = {
  day: number; meal: Meal; recipe_id: string; title: string;
  leftovers_from_day: number | null; batches: number; why: string;
};

export type Debate = {
  debate_id: string;
  status: "running" | "done" | "failed";
  stage: string;
  error: string | null;
  steps: { tool: string; text: string; thought: string }[];
  chat: { role: "person" | "planner"; text: string }[];
  groceries: { name: string; recipes: string[]; need: string; have: string; buy: string; left: string; on_sale: string; perishable: boolean }[];
  plan: PlannedMeal[];
  summary: string;
  trade_offs: string[];
  notes: string[];
  cost: number;
};

/** One short line while the planner works, from its latest step. */
export function progressLine(debate: Pick<Debate, "stage" | "steps">): string {
  const from = debate.steps.map((s) => s.tool).lastIndexOf("request");
  const last = debate.steps.slice(from + 1).at(-1);
  if (!last) return debate.stage || "Reading your week…";
  if (/problem/i.test(last.text)) return "Fixing a few things…";
  switch (last.tool) {
    case "search_recipes": return "Looking through your recipes…";
    case "recipe_details": return "Checking a recipe…";
    case "plan_with": return "Checking the plan…";
    case "set_plan": return "Adjusting the plan…";
    case "finish": return "Writing it up…";
    default: return "Planning your week…";
  }
}

// ---------------------------------------------------------------------------------------- reviewing the plan (my /api/plan/review)

export type ReviewMeal = {
  day: number; meal: Meal; date: string; recipe_id: string; title: string; leftovers: boolean;
  cost: number | null; marginal_cost: number | null; minutes: number | null; hands_on_minutes: number | null;
  prep_styles: string[]; free_minutes: number | null; fits: boolean | null; prep_reminder?: boolean;
};

export type ReviewEvent = {
  role: string; title?: string | null; meal_name: string; recipe_id?: string | null; date?: string;
  serves_date?: string | null; start: string; end: string; event_type: "cooking" | "prep"; batch?: "double" | null;
};

export type Review = {
  budget: {
    status: "ok" | "unavailable"; message: string | null; budget: number | null; estimated_total: number | null;
    over_by: number | null; reason: string | null; store_name: string | null;
    grocery: { name: string; price: number }[]; in_pantry: { name: string; meals: string[] }[];
  };
  meals: ReviewMeal[];
  events: ReviewEvent[];
  skipped: { date: string; title: string; reason: string }[];
  misfits: { day: number; date: string; title: string; minutes: number; free_minutes: number }[];
  calendar_connected: boolean;
};

export function money(value: number): string {
  const rounded = Math.round(value * 100) / 100;
  return Number.isInteger(rounded) ? `$${rounded.toLocaleString("en-US")}` : `$${rounded.toFixed(2)}`;
}

export function reviewBody(debate: Debate, form: Pick<PlanForm, "start" | "servings" | "budget" | "timezone">): Record<string, unknown> {
  return {
    start_date: form.start,
    timezone_name: form.timezone,
    servings: form.servings,
    budget: form.budget,
    meals: debate.plan.map((p) => ({
      day: p.day, meal: p.meal, recipe_id: p.recipe_id, title: p.title,
      batches: p.batches, ...(p.leftovers_from_day ? { leftovers_from_day: p.leftovers_from_day } : {}),
    })),
  };
}

// ---------------------------------------------------------------------------------------- the result card

export type Row = {
  day: number; date: string; weekday: string; meal: Meal; recipe_id: string; title: string;
  note: string; cost: string | null; tag: string | null; leftovers: boolean;
};

function plainMinutes(m: number): string {
  return m >= 60 && m % 60 === 0 ? `${m / 60} hr` : `${m} min`;
}

/** "15 min prep in the morning" when the review made a prep reminder for that day's meal. */
export function prepNote(events: ReviewEvent[], date: string): string | null {
  const prep = events.find((e) => e.event_type === "prep" && (e.serves_date ?? e.date) === date && e.role !== "finish");
  if (!prep) return null;
  const minutes = Math.max(5, Math.round((new Date(prep.end).getTime() - new Date(prep.start).getTime()) / 60000));
  const hour = new Date(prep.start).getHours();
  const when = hour < 12 ? "in the morning" : hour < 17 ? "in the afternoon" : "before dinner";
  const early = prep.date && prep.date < date ? `the day before` : when;
  return `${plainMinutes(minutes)} prep ${early}`;
}

export function buildRows(debate: Debate, review: Review | null, start: string): Row[] {
  return [...debate.plan]
    .sort((a, b) => a.day - b.day || MEALS.indexOf(a.meal) - MEALS.indexOf(b.meal))
    .map((p) => {
      const date = addDays(start, p.day - 1);
      const r = review?.meals.find((m) => m.day === p.day && m.meal === p.meal);
      const prep = review ? prepNote(review.events, date) : null;
      const minutes = r?.minutes ?? null;
      let note = prep ?? (minutes ? `${plainMinutes(minutes)} to cook` : "");
      if (p.leftovers_from_day) note = "No cooking";
      const tight = r && r.fits === false;
      const busyNight = p.meal === "dinner" && !p.leftovers_from_day && (tight || prep != null || (r?.free_minutes != null && r.free_minutes < 20));
      const tag = p.leftovers_from_day
        ? `Leftovers · ${weekdayShort(addDays(start, p.leftovers_from_day - 1))}`
        : busyNight
          ? "Busy night"
          : p.batches > 1
            ? `Make ${p.batches}×`
            : null;
      return {
        day: p.day, date, weekday: weekdayName(date), meal: p.meal, recipe_id: p.recipe_id, title: p.title, note,
        cost: !p.leftovers_from_day && r?.cost != null ? money(r.cost) : null, tag, leftovers: !!p.leftovers_from_day,
      };
    });
}

/** "5 dinners for 4 · leftovers cover Tue and Thu lunch". */
export function planSubtitle(debate: Debate, servings: number, start: string): string {
  const cooked = debate.plan.filter((p) => !p.leftovers_from_day);
  const left = debate.plan.filter((p) => p.leftovers_from_day);
  const kinds = [...new Set(cooked.map((p) => p.meal))];
  const noun = kinds.length === 1 ? kinds[0] : "meal";
  const base = `${cooked.length} ${noun}${cooked.length === 1 ? "" : "s"} for ${servings}`;
  if (!left.length) return base;
  const days = left.map((p) => weekdayShort(addDays(start, p.day - 1)));
  const mealKinds = [...new Set(left.map((p) => p.meal))];
  return `${base} · leftovers cover ${joinNames(days)}${mealKinds.length === 1 ? ` ${mealKinds[0]}` : ""}`;
}

/** "$96 of $120", or just "$96" without a budget; null when prices are unavailable. */
export function budgetBadge(review: Review | null): string | null {
  const b = review?.budget;
  if (!b || b.status !== "ok" || b.estimated_total == null) return null;
  return b.budget ? `${money(b.estimated_total)} of ${money(b.budget)}` : money(b.estimated_total);
}

export function overBudgetText(review: Review | null): string | null {
  const b = review?.budget;
  if (!b || b.status !== "ok" || !b.over_by || !b.budget) return null;
  return `This plan is ${money(b.over_by)} over your ${money(b.budget)} weekly budget`;
}

/** The 3-4 bullets under "Why these meals?": the planner's trade-offs and notes, then the busy-day and budget reasons. */
export function whyBullets(debate: Debate, review: Review | null, start: string): string[] {
  const out: string[] = [];
  for (const line of [...debate.trade_offs, ...debate.notes]) if (line.trim()) out.push(line.trim());
  const tight = (review?.meals ?? []).filter((m) => m.prep_reminder);
  for (const m of tight) out.push(`${weekdayName(m.date)} is busy, so ${m.title} gets a prep reminder you can do ahead.`);
  const fit = (review?.meals ?? []).filter((m) => m.meal === "dinner" && m.fits === true && m.free_minutes != null && m.free_minutes < 60 && !m.leftovers);
  if (fit.length) out.push(`${joinNames(fit.map((m) => weekdayName(m.date)))} ${fit.length === 1 ? "has" : "have"} less time, so ${fit.length === 1 ? "that dinner is" : "those dinners are"} quick.`);
  const badge = budgetBadge(review);
  if (badge && review?.budget.budget) out.push(`Groceries come to about ${badge} at ${review.budget.store_name ?? "your store"}.`);
  for (const p of debate.plan) if (p.why?.trim() && out.length < 6) out.push(`${weekdayName(addDays(start, p.day - 1))}: ${p.why.trim()}`);
  return [...new Set(out)].slice(0, 4);
}

// ---------------------------------------------------------------------------------------- change messages (sent to the planner's revise)

/** "Make it cheaper": name the priciest dinners and the target, so the planner swaps those. */
export function cheaperMessage(review: Review | null, start: string): string {
  const meals = (review?.meals ?? []).filter((m) => m.cost != null && !m.leftovers).sort((a, b) => (b.cost ?? 0) - (a.cost ?? 0));
  const top = meals.slice(0, 2).map((m) => `${weekdayName(m.date || start)} (${m.title}, about ${money(m.cost ?? 0)})`);
  const b = review?.budget;
  const target = b?.budget ? ` Keep the groceries under ${money(b.budget)}${b.estimated_total ? `; it's about ${money(b.estimated_total)} now` : ""}.` : "";
  return `Make it cheaper.${top.length ? ` The priciest are ${joinNames(top)}: swap those for cheaper meals.` : ""}${target}`.slice(0, PROMPT_LIMIT);
}

/** Dinners that don't fit their night: ask for something that does. */
export function fitMessage(review: Review | null): string {
  const bits = (review?.misfits ?? []).map((m) => `${weekdayName(m.date)} (${m.title} needs ${m.minutes} min but only ${m.free_minutes} are free)`);
  return `Some dinners don't fit the calendar: ${joinNames(bits)}. Swap each for a meal that takes less time or cooks itself.`.slice(0, PROMPT_LIMIT);
}

export function swapMessage(row: Pick<Row, "weekday" | "title" | "meal">): string {
  return `Swap ${row.weekday} ${row.meal} (${row.title}) for something different.`.slice(0, PROMPT_LIMIT);
}

// ---------------------------------------------------------------------------------------- failures

export const AI_NEEDED = "Planning needs an AI model. Set one up in AI settings.";
export const EXPIRED = "That plan expired, plan again.";

/** How a failed planner call reads: a missing/expired plan (404 after a restart) says so; a missing model points to settings. */
export function planError(status: number | null, detail: unknown): { text: string; expired: boolean; needsAi: boolean } {
  if (status === 404) return { text: EXPIRED, expired: true, needsAi: false };
  const text = typeof detail === "string" ? detail : "";
  if (status === 409) return { text: text || "Thyme is already planning. Give it a moment.", expired: false, needsAi: false };
  if (/api key|model|provider|not configured|set up/i.test(text) && /(ai|model|key|provider)/i.test(text)) {
    return { text: AI_NEEDED, expired: false, needsAi: true };
  }
  return { text: text || "Something went wrong while planning. Try again.", expired: false, needsAi: false };
}

// ---------------------------------------------------------------------------------------- after "Add to calendar"

export function addedLine(count: number, kind: string, remind: { weekday: string; title: string } | null): string {
  const noun = `${count} ${kind}${count === 1 ? "" : "s"}`;
  const base = `Added ${noun} to your calendar.`;
  return remind ? `${base} I'll remind you ${remind.weekday} morning to start the ${remind.title.toLowerCase()}.` : base;
}

/** The first prep reminder that happens in the morning: "Wednesday", "chili". */
export function firstReminder(events: ReviewEvent[]): { weekday: string; title: string } | null {
  const prep = events
    .filter((e) => e.event_type === "prep" && e.role !== "finish")
    .sort((a, b) => a.start.localeCompare(b.start))[0];
  if (!prep) return null;
  return { weekday: weekdayName(prep.start.slice(0, 10)), title: prep.meal_name };
}

export function listCard(debate: Debate, review: Review | null): { items: number; cost: string | null; have: number; store: string | null } {
  const toBuy = debate.groceries.filter((g) => g.buy);
  const have = debate.groceries.length - toBuy.length;
  const total = review?.budget.status === "ok" ? review.budget.estimated_total : null;
  return { items: toBuy.length, cost: total != null ? money(total) : null, have, store: review?.budget.store_name ?? null };
}

export function listLine(card: ReturnType<typeof listCard>): string {
  const parts = [`${card.items} item${card.items === 1 ? "" : "s"}`];
  if (card.cost) parts.push(`about ${card.cost}${card.store ? ` at ${card.store}` : ""}`);
  if (card.have) parts.push(`${card.have} thing${card.have === 1 ? "" : "s"} you already have ${card.have === 1 ? "is" : "are"} left off`);
  return parts.join(" · ");
}
