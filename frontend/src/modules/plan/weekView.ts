// The week view's pure logic: what each day card shows (from the Thyme events on the calendar plus any draft),
// the summary numbers and the headings. Free of React so `npm test` covers it.
import { isPostable, optionTitle } from "../calendar/busyDays.ts";
import type { PlanBudget } from "../budget/budgetView.ts";
import { addDays, busyNote, joinNames, labelWord, money, parseDate, shortDate, mondayOf, isoDate, weekdayName, weekdayShort } from "./planView.ts";
import type { DayLabel, MealPlan, PlannedMeal, WeekDay } from "./planView.ts";

export type CardMeal = {
  title: string;
  recipeId: string | null;
  note: string;
  cost: string | null;
  tags: string[];
  /** Not on the calendar yet: dashed. */
  draft: boolean;
};

export type DayCard = {
  date: string;
  weekday: string;
  day: string;
  today: boolean;
  past: boolean;
  label: DayLabel;
  dinner: CardMeal | null;
  lunch: CardMeal | null;
  /** The plan says no dinner that night. */
  skipped?: boolean;
  /** When the evening is taken, and what that means for dinner. */
  note?: string | null;
  eatingOut?: WeekDay["eating_out"];
};

export type BudgetWeek = {
  budget: PlanBudget | null;
  events: { date: string; meal_name: string; recipe_id: string | null; cost: number | null }[];
  time_saved: { minutes_saved: number } | null;
};

const clock = (value: string, timezone: string): string =>
  new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", timeZone: timezone }).format(new Date(value)).replace(/\s/g, " ").toLowerCase();

const minutesBetween = (a: string, b: string): number => Math.max(1, Math.round((new Date(b).getTime() - new Date(a).getTime()) / 60000));

/** The dinner for a night whose events are on the calendar. */
function confirmedDinner(day: WeekDay, previous: WeekDay | undefined, budget: BudgetWeek | null, timezone: string): CardMeal | null {
  const events = day.events ?? [];
  if (!events.length) {
    const kept = day.kept_dinner;
    if (kept) {
      const tag = kept.leftovers ? (previous ? `Leftovers from ${weekdayShort(previous.date)}` : "Leftovers") : "No-cook";
      return { title: kept.title, recipeId: kept.recipe_id ?? null, note: "No cooking", cost: null, tags: [tag], draft: false };
    }
    // A double batch the night before covers this one: leftovers need no event of their own.
    const doubled = previous?.events?.find((e) => e.batch === "double");
    if (!doubled) return null;
    return { title: doubled.meal_name, recipeId: doubled.recipe_id ?? null, note: "No cooking", cost: null, tags: [`Leftovers from ${weekdayShort(previous!.date)}`], draft: false };
  }
  const cook = events.find((e) => e.event_type !== "prep");
  const prep = events.find((e) => e.event_type === "prep");
  const main = cook ?? prep!;
  const priced = budget?.events.find((e) => e.date === day.date);
  const tags: string[] = [];
  if (prep) tags.push(`Prep ${clock(prep.start, timezone)} ✓`);
  if (events.some((e) => e.batch === "double")) tags.push("Double batch");
  return {
    title: main.meal_name,
    recipeId: main.recipe_id ?? priced?.recipe_id ?? null,
    note: cook ? `${minutesBetween(cook.start, cook.end)} min · ${clock(cook.start, timezone)}` : `${minutesBetween(prep!.start, prep!.end)} min prep`,
    cost: priced?.cost ? money(priced.cost) : null,
    tags,
    draft: false,
  };
}

/** The dinner a draft has for a night (null when the draft has none, or the night is already on the calendar). */
function draftDinner(meal: PlannedMeal | undefined, plan: MealPlan, added: boolean): CardMeal | null {
  if (!meal || meal.status === "already_scheduled") return null;
  const cost = plan.budget?.status === "ok" ? plan.budget.meals.find((m) => m.date === meal.date)?.cost : null;
  const base = { recipeId: meal.recipe_id ?? null, cost: cost ? money(cost) : null, draft: !added };
  if (meal.status === "proposed") {
    const tags = [
      ...(meal.fixed ? ["Yours"] : []), ...(meal.saved_pick ? ["From Saved"] : []), ...(meal.batch === "double" ? ["Double batch"] : []),
    ];
    return { ...base, title: meal.meal_name ?? "Dinner", note: meal.duration_minutes ? `${meal.duration_minutes} min` : "", tags };
  }
  if (meal.status !== "busy_day" || !meal.plan_mode || meal.plan_mode === "skip") return null;
  const option = meal.busy_options?.find((o) => o.id === meal.busy_selected);
  const title = meal.meal_name ?? (option ? optionTitle(option) : "Dinner");
  if (meal.plan_mode === "leftovers" || meal.plan_mode === "pantry_leftovers") {
    const from = meal.plan_mode === "leftovers" ? `Leftovers from ${weekdayShort(addDays(meal.date, -1))}` : "Leftovers";
    return { ...base, title, note: "No cooking", cost: null, tags: [from] };
  }
  const events = isPostable(meal) ? meal.events ?? [] : [];
  const prep = events.find((e) => e.event_type === "prep");
  const note = prep ? `${minutesBetween(prep.start, prep.end)} min prep` : meal.duration_minutes ? `${meal.duration_minutes} min` : "No cooking";
  const kind: Record<string, string> = { slow_cooker: "Slow cooker", pressure_cooker: "Pressure cooker", make_ahead: "Make ahead", quick: "Quick", no_cook: "No-cook" };
  return { ...base, title, note, tags: [kind[meal.plan_mode] ?? "Busy night"] };
}

export function buildCards(input: {
  start: string; days: WeekDay[]; plan: MealPlan | null; added: Set<string>; budget: BudgetWeek | null; today: string; timezone: string;
}): DayCard[] {
  const { start, days, plan, added, budget, today, timezone } = input;
  // A draft can hold nights outside the week: those get cards too, never hidden.
  const week = Array.from({ length: 7 }, (_, i) => addDays(start, i));
  const beyond = [...new Set((plan?.meals ?? []).map((m) => m.date).filter((d) => d > week[6] || d < week[0]))].sort();
  return [...week, ...beyond].sort().map((date) => {
    const day: WeekDay = days.find((d) => d.date === date) ?? { date, label: "unknown", free_minutes: null };
    const confirmed = confirmedDinner(day, days.find((d) => d.date === addDays(date, -1)), budget, timezone);
    const drafted = plan ? draftDinner(plan.meals.find((m) => m.date === date), plan, added.has(date)) : null;
    const lunch = day.lunch
      ? { title: day.lunch.meal_name, recipeId: day.lunch.recipe_id ?? null, note: "", cost: null, tags: [], draft: false }
      : plan?.lunches?.filter((l) => l.date === date).map((l) => ({ title: l.meal_name, recipeId: l.recipe_id ?? null, note: "", cost: null, tags: [], draft: !added.has(date) }))[0] ?? null;
    return {
      date, weekday: weekdayShort(date), day: String(parseDate(date).getDate()), today: date === today, past: date < today,
      label: date < today ? "past" : day.label, dinner: confirmed ?? drafted, lunch,
      note: date < today ? null : busyNote(day, timezone),
      eatingOut: date < today ? null : day.eating_out ?? null,
      skipped: plan?.meals.some((m) => m.date === date && (m.status === "removed" || (m.status === "busy_day" && m.plan_mode === "skip"))) ?? false,
    };
  });
}

/** "This week" / "Next week" / "Week of Dec 13". */
export function weekTitle(start: string, today: string): string {
  const current = isoDate(mondayOf(parseDate(today)));
  if (start === current) return "This week";
  if (start === addDays(current, 7)) return "Next week";
  return `Week of ${shortDate(start)}`;
}

export const dateRange = (start: string): string => `${shortDate(start)} – ${shortDate(addDays(start, 6))}`;

/** "Wednesday and Thursday are busy". */
export function busySummary(days: WeekDay[]): string {
  const live = days.filter((d) => d.label !== "past");
  const busy = live.filter((d) => d.label === "busy").map((d) => weekdayName(d.date));
  if (busy.length) return `${joinNames(busy)} ${busy.length === 1 ? "is" : "are"} busy`;
  return live.length && live.every((d) => d.label !== "unknown") ? "Your evenings look open" : "";
}

/** The pill on a day card. Once a night has a dinner, "Busy" or "Eating out" no longer says anything useful. */
export const dayTag = (card: Pick<DayCard, "past" | "dinner" | "label">): string | null =>
  card.past ? "Past" : card.dinner ? null : labelWord(card.label) || null;

/** "3 dinners planned, 2 open": open means today or later, no dinner, not skipped or eating out. */
export function countsLine(cards: DayCard[]): string {
  const planned = cards.filter((c) => c.dinner).length;
  const open = cards.filter((c) => !c.dinner && !c.past && !c.skipped && c.label !== "eating_out").length;
  return `${planned} dinner${planned === 1 ? "" : "s"} planned, ${open} open`;
}

export function spentLine(budget: BudgetWeek | null): string | null {
  const b = budget?.budget;
  if (!b || b.status !== "ok" || b.estimated_total == null) return null;
  return b.budget ? `${money(b.estimated_total)} of ${money(b.budget)}` : `${money(b.estimated_total)} in groceries`;
}

export function savedLine(budget: BudgetWeek | null): string | null {
  const minutes = budget?.time_saved?.minutes_saved;
  return minutes ? `${minutes} min saved this week` : null;
}

export const hasPlanned = (cards: DayCard[]): boolean => cards.some((c) => c.dinner || c.lunch);
