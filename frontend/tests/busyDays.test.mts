import assert from "node:assert/strict";
import { test } from "node:test";

import { eventKey, eventRequest } from "../src/modules/calendar/busyDays.ts";
import type { PlanEvent } from "../src/modules/calendar/busyDays.ts";

const prep: PlanEvent = { role: "prep", title: "Prep Chili (20 min)", meal_name: "Chili", recipe_id: "sc", date: "2030-03-05", serves_date: "2030-03-05", start: "2030-03-05T12:00:00-07:00", end: "2030-03-05T12:20:00-07:00", event_type: "prep" };
const finish: PlanEvent = { ...prep, role: "finish", title: "Reheat or bake Chili (40 min)", event_type: "cooking", start: "2030-03-05T17:00:00-07:00", end: "2030-03-05T17:40:00-07:00" };
const double: PlanEvent = { role: "cook", title: "Cook Lemon Chicken (double batch)", meal_name: "Lemon Chicken", recipe_id: "n1", date: "2030-03-04", serves_date: "2030-03-04", start: "2030-03-04T17:10:00-07:00", end: "2030-03-04T18:00:00-07:00", event_type: "cooking", batch: "double" };

test("the request body carries what the backend needs, and plain meals stay as they were", () => {
  const extra = { description: "Prepare it.", buffer_minutes: 15 };
  assert.deepEqual(eventRequest(prep, extra), {
    meal_name: "Chili", start: prep.start, end: prep.end, ...extra, confirmed: true, recipe_id: "sc", title: "Prep Chili (20 min)", event_type: "prep", serves_date: "2030-03-05",
  });
  assert.equal((eventRequest(finish, extra) as Record<string, unknown>).serves_date, "2030-03-05");
  assert.equal((eventRequest(finish, extra) as Record<string, unknown>).event_type, undefined);  // the reheat is the day's meal
  assert.equal((eventRequest(double, extra) as Record<string, unknown>).batch, "double");
  const normal: PlanEvent = { role: "cook", title: null, meal_name: "Tacos", recipe_id: "t", start: "s", end: "e", event_type: "cooking" };
  assert.deepEqual(Object.keys(eventRequest(normal, extra)).sort(), ["buffer_minutes", "confirmed", "description", "end", "meal_name", "recipe_id", "start"]);
  assert.notEqual(eventKey(prep), eventKey(finish));
});
