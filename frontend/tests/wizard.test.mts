import assert from "node:assert/strict";
import { test } from "node:test";

import { dayNote, defaultChoices, defaultDates, summaryLine, toRequest } from "../src/modules/plan/wizard.ts";
import type { WeekDay } from "../src/modules/plan/planView.ts";

// Sunday 2030-03-03 .. Saturday 2030-03-09
const days: WeekDay[] = [
  { date: "2030-03-03", label: "past", free_minutes: null },
  { date: "2030-03-04", label: "open", free_minutes: 90, events: [{ event_id: "a", title: "Cook: X", meal_name: "X", event_type: "cooking", start: "", end: "" }] },
  { date: "2030-03-05", label: "busy", free_minutes: 20 },
  { date: "2030-03-06", label: "eating_out", free_minutes: 0 },
  { date: "2030-03-07", label: "open", free_minutes: 90 },
  { date: "2030-03-08", label: "some", free_minutes: 45 },
  { date: "2030-03-09", label: "open", free_minutes: 90 },
];
const defaults = { household: 4, weeklyBudget: 120, spent: 56, calendar: true };

test("days start from the calendar: not past, not already planned, not eating out", () => {
  const choices = defaultChoices(days, defaults);
  assert.deepEqual(choices.dates, ["2030-03-05", "2030-03-07", "2030-03-08", "2030-03-09"]);
  // No budget by default: it slows planning down. The saved one is only suggested.
  assert.equal(choices.budget, "");
  assert.deepEqual(choices.aims, ["calendar"]);
  assert.deepEqual(days.map(dayNote).slice(0, 4), ["Past", "Planned", "Busy · 20 min", "Eating out"]);
});

test("the request carries the choices as hard settings, and never a night that already has a meal", () => {
  const choices = { ...defaultChoices(days, defaults), dates: ["2030-03-04", "2030-03-07"], people: 6, maxMinutes: 45, lunches: true, making: { "2030-03-07": "Chili" } };
  const { settings, message } = toRequest(choices, days, new Map([["chili", "r-chili"]]));
  assert.deepEqual(settings.dates, ["2030-03-07"]);
  assert.deepEqual([settings.servings, settings.max_minutes, settings.budget, settings.lunches, settings.busy_style], [6, 45, undefined, true, "auto"]);
  assert.deepEqual(settings.fixed, [{ date: "2030-03-07", recipe_id: "r-chili" }]);
  assert.equal(message, "Plan my dinners");
  assert.equal(summaryLine(choices), "Planning: dinners Mon, Thu · lunches from leftovers · 6 people · up to 45 min");
  assert.equal(toRequest({ ...choices, budget: "64" }, days, new Map()).settings.budget, 64);
});

test("typed words override the defaults: budget, people and named days", () => {
  const typed = { ...defaultChoices(days, defaults), text: "Dinners Thursday and Friday for 2, under $30" };
  const { settings, message } = toRequest(typed, days, new Map());
  assert.deepEqual(settings.dates, ["2030-03-07", "2030-03-08"]);
  assert.deepEqual([settings.servings, settings.budget, settings.strict_budget], [2, 30, true]);
  assert.equal(message, typed.text);
});

test("one box: a typed time limit holds for every dinner, and no money means no budget", () => {
  const typed = { ...defaultChoices(days, defaults), text: "Nothing over 30 minutes. No fish." };
  const { settings } = toRequest(typed, days, new Map());
  assert.equal(settings.max_minutes, 30);
  assert.equal(settings.budget, undefined);
  assert.equal(summaryLine(typed), "Planning: dinners Tue, Thu, Fri, Sat · 4 people · up to 30 min");
});

test("the step-4 line follows what was typed", () => {
  const choices = { ...defaultChoices(days, defaults), text: "for the remaining days this week, I have no time to cook. lunch and dinner for under $30." };
  assert.equal(summaryLine(choices), "Planning: dinners today through Sunday · lunches from leftovers · no time to cook · 4 people · $30");
});

test("taken evenings are on by default; an eating-out night is off but can be chosen", () => {
  const days = [
    { date: "2030-03-04", label: "busy" as const, free_minutes: 0, busy_times: [{ start: "2030-03-04T17:00:00", end: "2030-03-04T19:00:00" }] },
    { date: "2030-03-05", label: "eating_out" as const, free_minutes: 0, eating_out: { by: "calendar" as const, title: "Dinner at Mom's" } },
  ];
  assert.deepEqual(defaultDates(days), ["2030-03-04"]);
  assert.equal(dayNote(days[0]), "Busy 5:00–7:00 · dinner before or after");
  const choices = { ...defaultChoices(days, { household: 4, weeklyBudget: null, spent: 0, calendar: true }), dates: ["2030-03-04", "2030-03-05"] };
  assert.deepEqual(toRequest(choices, days, new Map()).settings.dates, ["2030-03-04", "2030-03-05"]);
});
