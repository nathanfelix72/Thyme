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

/** Ideas for the one box: the planner reads goals, budget, people and time limits from the words. */
export const IDEAS = ["Keep it under $60", "Quick meals on busy nights", "Use what's on sale", "Use up what's in my pantry",
  "Leftovers for a busy night", "No fish", "Include something I saved"];

export type Defaults = { household: number; weeklyBudget: number | null; spent: number; calendar: boolean };

/** What a step starts as: every coming evening that has nothing planned and isn't "Eating out". */
export function defaultDates(days: WeekDay[]): string[] {
  return days.filter((d) => d.label !== "past" && d.label !== "eating_out" && !hasMeal(d)).map((d) => d.date);
}

export const hasMeal = (d: WeekDay): boolean => Boolean(d.events?.length || d.dinner);

/** Pricing every recipe at the store is the slowest part of planning, so it only happens when money is mentioned. */
export const BUDGET_SLOWER = "Mentioning a budget or saving money makes planning slower: Thyme checks store prices for every recipe.";

/** No budget by default (it slows planning); the saved one is suggested in the hint. */
export function defaultChoices(days: WeekDay[], defaults: Defaults): Choices {
  return {
    dates: defaultDates(days), making: {}, lunches: false, people: defaults.household, maxMinutes: null, busyStyle: "auto",
    budget: "", aims: defaults.calendar ? ["calendar"] : [], text: "",
  };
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
  const maxMinutes = typed.minutes ?? choices.maxMinutes;
  const fixed = Object.entries(choices.making).flatMap(([date, title]) => {
    const id = recipeIds.get(title.trim().toLowerCase());
    return id && dates.includes(date) ? [{ date, recipe_id: id }] : [];
  });
  const settings: PlanSettings = {
    dates,
    servings: typed.servings ?? choices.people,
    // A budget typed into the box is meant: code holds the plan to it.
    ...(budget ? { budget, strict_budget: typed.budget !== null } : {}),
    ...(maxMinutes ? { max_minutes: maxMinutes } : {}),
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
  const minutes = typed.minutes ?? choices.maxMinutes;
  const parts = [
    remaining ? "dinners today through Sunday" : choices.dates.length ? `dinners ${choices.dates.map(weekdayShort).join(", ")}` : "no days chosen",
    ...(lunches ? ["lunches from leftovers"] : []),
    ...(/\bno time (?:to|for) cook/i.test(choices.text) ? ["no time to cook"] : []),
    `${people} ${people === 1 ? "person" : "people"}`,
    ...(minutes ? [`up to ${minutes} min`] : []),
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
