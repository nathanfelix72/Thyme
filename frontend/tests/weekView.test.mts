import assert from "node:assert/strict";
import { test } from "node:test";

import { buildCards, busySummary, countsLine, dayTag, spentLine, weekTitle } from "../src/modules/plan/weekView.ts";
import { busyNote } from "../src/modules/plan/planView.ts";
import type { MealPlan, WeekDay } from "../src/modules/plan/planView.ts";

const TZ = "America/Boise";
const at = (d: string, t: string) => `${d}T${t}:00-07:00`;
const ev = (d: string, from: string, to: string, name: string, over = {}) => ({ event_id: `${d}-${name}`, title: `Cook: ${name}`, meal_name: name, recipe_id: "r1", event_type: "cooking" as const, start: at(d, from), end: at(d, to), ...over });

const days: WeekDay[] = [
  { date: "2030-03-03", label: "past", free_minutes: null },
  { date: "2030-03-04", label: "open", free_minutes: 90, events: [ev("2030-03-04", "17:00", "18:00", "Lasagna", { batch: "double" })] },
  { date: "2030-03-05", label: "busy", free_minutes: 0, events: [] },
  { date: "2030-03-06", label: "busy", free_minutes: 0, events: [ev("2030-03-06", "07:30", "07:45", "Chili", { event_type: "prep" })] },
  { date: "2030-03-07", label: "eating_out", free_minutes: 0 },
  { date: "2030-03-08", label: "open", free_minutes: 90 },
  { date: "2030-03-09", label: "open", free_minutes: 90 },
];
const draft = {
  timezone: TZ, buffer_minutes: 15, planned_meals: 1,
  meals: [{ date: "2030-03-08", status: "proposed", meal_name: "Tacos", duration_minutes: 30, fixed: true }, { date: "2030-03-04", status: "already_scheduled" }],
  lunches: [{ date: "2030-03-08", meal_name: "Leftover lasagna" }],
} as MealPlan;
const cards = buildCards({ start: "2030-03-03", days, plan: draft, added: new Set(), budget: null, today: "2030-03-04", timezone: TZ });

test("cards show what's on the calendar, leftovers of a double batch, prep steps and the draft", () => {
  assert.equal(cards.length, 7);
  assert.ok(cards[0].past && cards[1].today);
  assert.deepEqual([cards[1].dinner!.title, cards[1].dinner!.draft, cards[1].dinner!.note], ["Lasagna", false, "60 min · 5:00 pm"]);
  assert.deepEqual(cards[2].dinner!.tags, ["Leftovers from Mon"]);
  assert.deepEqual([cards[3].dinner!.note, cards[3].dinner!.tags], ["15 min prep", ["Prep 7:30 am ✓"]]);
  assert.equal(cards[4].dinner, null);
  assert.deepEqual([cards[5].dinner!.title, cards[5].dinner!.draft, cards[5].dinner!.tags], ["Tacos", true, ["Yours"]]);
  assert.equal(cards[5].lunch!.title, "Leftover lasagna");
  assert.equal(cards[6].dinner, null);
});

test("headings and the summary numbers", () => {
  assert.equal(countsLine(cards), "4 dinners planned, 1 open");
  assert.equal(busySummary(days), "Tuesday and Wednesday are busy");
  assert.equal(weekTitle("2030-03-04", "2030-03-10"), "This week"); // Sunday still belongs to Monday's week
  assert.equal(weekTitle("2030-03-11", "2030-03-04"), "Next week");
  assert.equal(weekTitle("2030-03-18", "2030-03-04"), "Week of Mar 18");
  assert.equal(spentLine(null), null);
});

test("kept no-cook dinners and drafts past Saturday show on cards", () => {
  const kept: WeekDay[] = [{ date: "2030-03-04", label: "busy", free_minutes: 0, kept_dinner: { title: "Wraps" } }];
  const plan = { timezone: TZ, buffer_minutes: 15, planned_meals: 1, meals: [{ date: "2030-03-10", status: "busy_day", plan_mode: "no_cook" as const, meal_name: "Salad" }] } as MealPlan;
  const all = buildCards({ start: "2030-03-03", days: kept, plan, added: new Set(), budget: null, today: "2030-03-04", timezone: TZ });
  assert.deepEqual(all[1].dinner!.tags, ["No-cook"]);
  assert.equal(all.length, 8);
  assert.deepEqual([all[7].date, all[7].dinner!.title, all[7].dinner!.tags], ["2030-03-10", "Salad", ["No-cook"]]);
});

test("open nights are the coming ones with no dinner that aren't skipped or eaten out", () => {
  const card = (over: object) => ({ date: "", weekday: "", day: "", today: false, past: false, label: "open" as const, dinner: null, lunch: null, ...over });
  const dinner = { title: "Soup", recipeId: null, note: "", cost: null, tags: [], draft: false };
  assert.equal(countsLine([card({ past: true }), card({ dinner }), card({ skipped: true }), card({ label: "eating_out" }), card({})]), "1 dinner planned, 1 open");
});

test("a taken evening says when, and that dinner moves around it", () => {
  const busy_times = [{ start: "2030-03-05T16:30:00-07:00", end: "2030-03-05T20:30:00-07:00" }];
  assert.equal(busyNote({ busy_times }, TZ), "Busy 4:30–8:30 · dinner before or after");
  assert.equal(busyNote({ busy_times, room_near_dinner: false }, TZ), "Busy 4:30–8:30 · busy-night ideas");
  assert.equal(busyNote({ busy_times: [] }, TZ), null);
});

test("a busy block that starts in the morning says am", () => {
  assert.equal(busyNote({ busy_times: [{ start: "2030-03-05T06:00:00-07:00", end: "2030-03-05T17:30:00-07:00" }] }, TZ), "Busy 6:00 am–5:30 · dinner before or after");
});

test("a night with a dinner drops its Busy or Eating out tag", () => {
  const dinner = { title: "Soup", recipeId: null, note: "", cost: null, tags: [], draft: false };
  assert.equal(dayTag({ past: false, dinner: null, label: "eating_out" }), "Eating out");
  assert.equal(dayTag({ past: false, dinner, label: "eating_out" }), null);
  assert.equal(dayTag({ past: false, dinner: { ...dinner, draft: true }, label: "busy" }), null);
  assert.equal(dayTag({ past: true, dinner, label: "past" }), "Past");
});
