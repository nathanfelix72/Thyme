import assert from "node:assert/strict";
import { test } from "node:test";

import { addEvents, failedLine, noEventLine } from "../src/modules/plan/addEvents.ts";
import type { PlanMealLike } from "../src/modules/calendar/busyDays.ts";

const dinner = (date: string, name: string): PlanMealLike => ({ date, status: "proposed", meal_name: name, start: `${date}T17:00:00-07:00`, end: `${date}T18:00:00-07:00` });
const prep: PlanMealLike = {
  date: "2030-03-06", status: "busy_day", plan_mode: "make_ahead",
  events: [
    { role: "prep", title: "Prep Soup (30 min)", meal_name: "Soup", start: "2030-03-05T16:00:00-07:00", end: "2030-03-05T16:30:00-07:00", event_type: "prep" },
    { role: "finish", title: "Reheat or bake Soup (20 min)", meal_name: "Soup", start: "2030-03-06T17:00:00-07:00", end: "2030-03-06T17:20:00-07:00", event_type: "cooking" },
  ],
};
const meals = [dinner("2030-03-04", "Tacos"), dinner("2030-03-05", "Pasta"), prep, { date: "2030-03-07", status: "busy_day", plan_mode: "leftovers" as const, events: [] }];

test("every dinner and prep reminder gets its own event", async () => {
  const sent: string[] = [];
  const result = await addEvents(meals, [], async (e) => { sent.push(e.title ?? e.meal_name); return null; });
  assert.deepEqual(sent, ["Tacos", "Pasta", "Prep Soup (30 min)", "Reheat or bake Soup (20 min)"]);
  assert.deepEqual(result.nights, ["2030-03-04", "2030-03-05", "2030-03-06"]);
  assert.deepEqual(result.failed, []);
  assert.equal(noEventLine(meals), "Thursday is leftovers, so there's nothing to cook or add.");
});

test("one failure doesn't stop the rest, is named, and only it is retried", async () => {
  const first = await addEvents(meals, [], async (e) => {
    if (e.meal_name === "Pasta") return "This cooking time conflicts with an existing calendar event.";
    if (e.event_type === "prep") throw new Error("offline");
    return null;
  });
  assert.deepEqual(first.nights, ["2030-03-04"]);
  assert.deepEqual(first.failed.map((f) => f.title), ["Cook: Pasta", "Prep Soup (30 min)"]);
  assert.equal(failedLine(first.failed[0]), "Tuesday: Cook: Pasta. This cooking time conflicts with an existing calendar event.");
  const again: string[] = [];
  const second = await addEvents(meals, first.posted, async (e) => { again.push(e.title ?? e.meal_name); return null; });
  assert.deepEqual(again, ["Pasta", "Prep Soup (30 min)"]);
  assert.deepEqual(second.nights, ["2030-03-04", "2030-03-05", "2030-03-06"]);
  assert.deepEqual(second.failed, []);
});
