import assert from "node:assert/strict";
import { test } from "node:test";

import { busyIntent, eventKey, eventRequest, eventsFor, forChat, isPlanned, isPostable, optionTitle, optionWhen, weekdayName } from "../src/modules/calendar/busyDays.ts";
import type { BusyOption, PlanEvent, PlanMealLike } from "../src/modules/calendar/busyDays.ts";

const TZ = "America/Boise";
const plain = (s: string) => s.replace(/\s/g, " ");  // newer ICU uses a narrow no-break space before AM/PM

test("each choice sends the chat command the server understands", () => {
  assert.equal(busyIntent("leftovers", "2030-03-05"), "make Tuesday leftovers");
  assert.equal(busyIntent("slow_cooker", "2030-03-06"), "slow cooker for Wednesday");
  assert.equal(busyIntent("pressure_cooker", "2030-03-06"), "instant pot for Wednesday");
  assert.equal(busyIntent("make_ahead", "2030-03-07"), "make-ahead for Thursday");
  assert.equal(busyIntent("quick", "2030-03-04"), "quick meal for Monday");
  assert.equal(busyIntent("skip", "2030-03-08"), "skip Friday");
  assert.equal(weekdayName("2030-03-10"), "Sunday");
});

const opt = (over: Partial<BusyOption>): BusyOption => ({ id: "x", kind: "slow_cooker", recipe_id: "r", meal_name: "Chili", minutes: 20, start: "2030-03-05T12:00:00-07:00", ...over });

test("when the hands-on time happens", () => {
  assert.equal(plain(optionWhen(opt({}), TZ)), "Prep 20 min · 12:00 PM");
  assert.equal(plain(optionWhen(opt({ kind: "quick", minutes: 15, start: "2030-03-05T17:45:00-07:00" }), TZ)), "Cook 15 min · 5:45 PM");
  assert.equal(plain(optionWhen(opt({ kind: "leftovers", minutes: 50, start: "2030-03-04T17:10:00-07:00", when_date: "2030-03-04" }), TZ)), "Double batch on Monday · 5:10 PM");
  assert.equal(plain(optionWhen(opt({ kind: "make_ahead", start: "2030-03-04T17:40:00-07:00", when_date: "2030-03-04", finish_start: "2030-03-05T17:15:00-07:00" }), TZ)), "Prep 20 min Monday · 5:40 PM, then reheat 5:15 PM");
  assert.equal(plain(optionWhen(opt({ kind: "make_ahead", start: "2030-03-04T17:40:00-07:00", when_date: "2030-03-04" }), TZ)), "Prep 20 min Monday · 5:40 PM");
  assert.equal(optionWhen(opt({ kind: "skip", start: null, minutes: null }), TZ), "Eating out or other plans");
  assert.equal(optionWhen(opt({ kind: "leftovers", natural: true, start: null, minutes: null }), TZ), "No extra cooking: the day before already makes enough");
});

test("titles", () => {
  assert.equal(optionTitle(opt({})), "Chili");
  assert.equal(optionTitle(opt({ kind: "leftovers", meal_name: "Lemon Chicken" })), "Leftovers of Lemon Chicken");
  assert.equal(optionTitle(opt({ kind: "skip", meal_name: null })), "Skip: no meal planned");
});

const prep: PlanEvent = { role: "prep", title: "Prep Chili (20 min)", meal_name: "Chili", recipe_id: "sc", date: "2030-03-05", serves_date: "2030-03-05", start: "2030-03-05T12:00:00-07:00", end: "2030-03-05T12:20:00-07:00", event_type: "prep" };
const finish: PlanEvent = { ...prep, role: "finish", title: "Reheat or bake Chili (40 min)", event_type: "cooking", start: "2030-03-05T17:00:00-07:00", end: "2030-03-05T17:40:00-07:00" };
const double: PlanEvent = { role: "cook", title: "Cook Lemon Chicken (double batch)", meal_name: "Lemon Chicken", recipe_id: "n1", date: "2030-03-04", serves_date: "2030-03-04", start: "2030-03-04T17:10:00-07:00", end: "2030-03-04T18:00:00-07:00", event_type: "cooking", batch: "double" };

test("approval creates the events each choice carries, and nothing for skip or leftovers themselves", () => {
  const normal: PlanMealLike = { date: "2030-03-04", status: "proposed", recipe_id: "n1", meal_name: "Lemon Chicken", start: "2030-03-04T17:20:00-07:00", end: "2030-03-04T18:00:00-07:00" };
  assert.deepEqual(eventsFor(normal).map((e) => [e.role, e.title, e.event_type]), [["cook", null, "cooking"]]);
  const slow: PlanMealLike = { date: "2030-03-05", status: "busy_day", plan_mode: "slow_cooker", events: [prep] };
  assert.deepEqual(eventsFor(slow), [prep]);
  const makeAhead: PlanMealLike = { date: "2030-03-05", status: "busy_day", plan_mode: "make_ahead", events: [prep, finish] };
  assert.equal(eventsFor(makeAhead).length, 2);
  const doubled: PlanMealLike = { ...normal, batch: "double", events: [double] };
  assert.deepEqual(eventsFor(doubled), [double]);
  const leftovers: PlanMealLike = { date: "2030-03-05", status: "busy_day", plan_mode: "leftovers", events: [] };
  const skip: PlanMealLike = { date: "2030-03-05", status: "busy_day", plan_mode: "skip", events: [] };
  assert.deepEqual([normal, slow, makeAhead, doubled, leftovers, skip].map(isPostable), [true, true, true, true, false, false]);
  assert.deepEqual([normal, slow, leftovers, skip, { date: "d", status: "unavailable" }].map(isPlanned), [true, true, true, false, false]);
});

test("the request body carries what the backend needs, and plain meals stay as they were", () => {
  const extra = { description: "Prepare it.", buffer_minutes: 15 };
  assert.deepEqual(eventRequest(prep, extra), {
    meal_name: "Chili", start: prep.start, end: prep.end, ...extra, confirmed: true, recipe_id: "sc", title: "Prep Chili (20 min)", event_type: "prep", serves_date: "2030-03-05",
  });
  assert.equal((eventRequest(finish, extra) as Record<string, unknown>).serves_date, "2030-03-05");
  assert.equal((eventRequest(finish, extra) as Record<string, unknown>).event_type, undefined);  // the reheat is the day's meal
  assert.equal((eventRequest(double, extra) as Record<string, unknown>).batch, "double");
  const normal = eventsFor({ date: "d", status: "proposed", meal_name: "Tacos", recipe_id: "t", start: "s", end: "e" })[0];
  assert.deepEqual(Object.keys(eventRequest(normal, extra)).sort(), ["buffer_minutes", "confirmed", "description", "end", "meal_name", "recipe_id", "start"]);
  assert.notEqual(eventKey(prep), eventKey(finish));
});

test("the budget summary is not sent back with each chat message", () => {
  const sent = forChat({ meals: [1], budget: { grocery: ["lots"] }, busy_days: 1 });
  assert.deepEqual(sent, { meals: [1], busy_days: 1 });
});

import { leftoverActions } from "../src/modules/calendar/busyDays.ts";

test("a leftovers night from the pantry is worded and sent as its own command", () => {
  const pantryOption: BusyOption = { id: "pantry_leftovers:i1", kind: "pantry_leftovers", recipe_id: null, meal_name: "Leftover Zuppa Toscana", minutes: null, start: null, servings: 4, use_by: "2030-03-08" };
  assert.equal(busyIntent("pantry_leftovers", "2030-03-05"), "use leftovers on Tuesday");
  assert.equal(optionTitle(pantryOption), "Leftover Zuppa Toscana");
  assert.equal(plain(optionWhen(pantryOption, TZ)), "4 servings · no cooking, no groceries · use by Fri, Mar 8");
});

test("approving a plan updates the pantry: leftovers nights eat their item, big recipes leave leftovers", () => {
  const plan = {
    meals: [
      { date: "2030-03-04", status: "proposed", recipe_id: "chili", makes_dinners: 2 },  // makes extra, nothing planned for it
      { date: "2030-03-05", status: "proposed", recipe_id: "stew", makes_dinners: 2, natural_leftovers: true, leftovers_for: "2030-03-06" },  // its leftovers night is planned
      { date: "2030-03-06", status: "busy_day", plan_mode: "leftovers" as const, leftovers_of: "stew", events: [] },
      { date: "2030-03-07", status: "proposed", recipe_id: "bake", batch: "double" as const, leftovers_for: "2030-03-08", events: [] },  // a double batch is eaten by its own night
      { date: "2030-03-08", status: "busy_day", plan_mode: "pantry_leftovers" as const, pantry_item_id: "i1", events: [] },
      { date: "2030-03-09", status: "proposed", recipe_id: "small" },
    ],
  };
  assert.deepEqual(leftoverActions(plan), { use: ["i1"], expect: [{ recipe_id: "chili", meal_date: "2030-03-04" }] });
  assert.deepEqual(leftoverActions({ meals: [] }), { use: [], expect: [] });
});
