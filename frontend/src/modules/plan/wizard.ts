// "Plan my week": the popup's choices, their defaults, and what they become for the planner. Free of React.
import { busyNote, money, parseDate, parsePrompt, weekdayName, weekdayShort, PLAIN_REQUEST } from "./planView.ts";
import type { AimId, PlanSettings, WeekDay } from "./planView.ts";

export type BusyStyle = "auto" | "slow_make_ahead" | "leftovers" | "quick";

export type Choices = {
  dates: string[];
  /** Nights the person is cooking something of their own: date -> recipe title as typed. */
  making: Record<string, string>;
  lunches: boolean;
  people: number;
  maxMinutes: number | null;
  busyStyle: BusyStyle;
  budget: string;
  aims: AimId[];
  text: string;
};

export const STEPS = ["Days", "People & time", "Budget & goals", "Anything else"] as const;

export const BUSY_STYLES: { id: BusyStyle; label: string; hint: string }[] = [
  { id: "auto", label: "Let Thyme choose", hint: "Whatever fits the evening best" },
  { id: "slow_make_ahead", label: "Slow cooker or make-ahead", hint: "Prep earlier, eat later" },
  { id: "leftovers", label: "Leftovers", hint: "Cook extra the night before" },
  { id: "quick", label: "Quick or no-cook", hint: "On the table in minutes" },
];

export const IDEAS = ["Something light on Friday", "No fish", "Use up the spinach", "Include something I saved"];

export type Defaults = { household: number; weeklyBudget: number | null; spent: number; calendar: boolean };

/** What a step starts as: every coming evening that has nothing planned and isn't "Eating out". */
export function defaultDates(days: WeekDay[]): string[] {
  return days.filter((d) => d.label !== "past" && d.label !== "eating_out" && !hasMeal(d)).map((d) => d.date);
}

export const hasMeal = (d: WeekDay): boolean => Boolean(d.events?.length || d.dinner);

export function remainingBudget(defaults: Defaults): number | null {
  return defaults.weeklyBudget ? Math.max(0, Math.round(defaults.weeklyBudget - defaults.spent)) : null;
}

export function budgetHint(defaults: Defaults): string {
  if (!defaults.weeklyBudget) return "No weekly budget saved. Leave this empty for no limit.";
  const week = `${money(Math.round(defaults.weeklyBudget))} a week`;
  return defaults.spent ? `${week}, ${money(Math.round(defaults.spent))} already planned` : week;
}

export function defaultChoices(days: WeekDay[], defaults: Defaults): Choices {
  const left = remainingBudget(defaults);
  return {
    dates: defaultDates(days), making: {}, lunches: false, people: defaults.household, maxMinutes: null, busyStyle: "auto",
    budget: left ? String(left) : "", aims: [...(defaults.calendar ? ["calendar" as const] : []), ...(defaults.weeklyBudget ? ["budget" as const] : [])], text: "",
  };
}

/** "Skip": the step goes back to the saved settings. */
export function skipStep(step: number, choices: Choices, fresh: Choices): Choices {
  if (step === 0) return { ...choices, dates: fresh.dates, making: {}, lunches: false };
  if (step === 1) return { ...choices, people: fresh.people, maxMinutes: null, busyStyle: "auto" };
  if (step === 2) return { ...choices, budget: fresh.budget, aims: fresh.aims };
  return { ...choices, text: "" };
}

/** The settings and message for /api/calendar/chat. What was typed wins over the defaults. Nights that already
 *  have a meal are never sent. */
export function toRequest(choices: Choices, days: WeekDay[], recipeIds: Map<string, string>): { settings: PlanSettings; message: string; said: string } {
  const typed = parsePrompt(choices.text);
  const taken = new Set(days.filter(hasMeal).map((d) => d.date));
  const defaults = defaultDates(days);
  let dates = choices.dates;
  // Days named in the text count when the day buttons were left alone.
  if (typed.weekdays && dates.join() === defaults.join()) {
    dates = days.filter((d) => d.label !== "past" && typed.weekdays!.includes(parseDate(d.date).getDay())).map((d) => d.date);
  }
  dates = dates.filter((d) => !taken.has(d));
  const budget = typed.budget ?? (Number(choices.budget) > 0 ? Number(choices.budget) : null);
  const fixed = Object.entries(choices.making).flatMap(([date, title]) => {
    const id = recipeIds.get(title.trim().toLowerCase());
    return id && dates.includes(date) ? [{ date, recipe_id: id }] : [];
  });
  const settings: PlanSettings = {
    dates,
    servings: typed.servings ?? choices.people,
    ...(budget ? { budget } : {}),
    ...(choices.maxMinutes ? { max_minutes: choices.maxMinutes } : {}),
    busy_style: choices.busyStyle,
    lunches: choices.lunches,
    ...(fixed.length ? { fixed } : {}),
    aims: choices.aims.filter((a) => a !== "budget" || budget),
  };
  const message = choices.text.trim() || PLAIN_REQUEST;
  const said = choices.text.trim() || `Plan ${dates.length} dinner${dates.length === 1 ? "" : "s"}.`;
  return { settings, message, said };
}

/** "Planning: dinners Thu, Fri, Sat · lunches from leftovers · 4 people · up to 45 min · $64". */
export function summaryLine(choices: Choices): string {
  // What was typed wins, so the line says what will really happen.
  const typed = parsePrompt(choices.text);
  const remaining = /\b(?:remaining days|rest of (?:the |this )?(?:days|week))\b/i.test(choices.text);
  const lunches = choices.lunches || /\blunch(?:es)?\b/i.test(choices.text);
  const people = typed.servings ?? choices.people;
  const budget = typed.budget ?? Number(choices.budget);
  const parts = [
    remaining ? "dinners today through Sunday" : choices.dates.length ? `dinners ${choices.dates.map(weekdayShort).join(", ")}` : "no days chosen",
    ...(lunches ? ["lunches from leftovers"] : []),
    ...(/\bno time (?:to|for) cook/i.test(choices.text) ? ["no time to cook"] : []),
    `${people} ${people === 1 ? "person" : "people"}`,
    ...(choices.maxMinutes ? [`up to ${choices.maxMinutes} min`] : []),
    ...(budget > 0 ? [money(budget)] : []),
  ];
  return `Planning: ${parts.join(" · ")}`;
}

/** The small note under a day button. */
export function dayNote(day: WeekDay): string {
  if (day.label === "past") return "Past";
  if (hasMeal(day)) return "Planned";
  if (day.label === "eating_out") return "Eating out";
  const taken = busyNote(day);
  if (taken) return taken;
  if (day.label === "busy") return day.free_minutes ? `Busy · ${day.free_minutes} min` : "Busy";
  if (day.label === "some") return `${day.free_minutes} min free`;
  return day.label === "open" ? "Open" : "";
}

export const dayName = weekdayName;
