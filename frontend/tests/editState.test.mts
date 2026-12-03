import assert from "node:assert/strict";
import { test } from "node:test";

import { asPlan, changes, editState, fromPlan, hasChanges, isEditReply, move, nameDays } from "../src/modules/plan/editState.ts";
import type { WeekDay } from "../src/modules/plan/planView.ts";

const ev = (date: string, id: string, name: string) => ({ event_id: id, title: `Cook: ${name}`, meal_name: name, recipe_id: `r-${id}`, event_type: "cooking" as const, start: `${date}T17:00:00-07:00`, end: `${date}T18:00:00-07:00` });
const days: WeekDay[] = [
  { date: "2030-03-04", label: "open", free_minutes: 90, events: [ev("2030-03-04", "a", "Veggie Lasagna")] },
  { date: "2030-03-05", label: "open", free_minutes: 90, events: [ev("2030-03-05", "b", "Tacos")] },
];
const original = editState("2030-03-03", days, "2030-03-04");

test("only today onwards can be edited", () => {
  assert.deepEqual(Object.keys(original), ["2030-03-04", "2030-03-05", "2030-03-06", "2030-03-07", "2030-03-08", "2030-03-09"]);
  assert.equal(original["2030-03-04"]!.minutes, 60);
  assert.equal(hasChanges(changes(original, original)), false);
});

test("Done changes only what changed: a move is one delete and one add, a removal one delete", () => {
  let state = move(original, "2030-03-04", "2030-03-07");
  state = { ...state, "2030-03-05": null };
  const todo = changes(original, state);
  assert.deepEqual(todo.remove.map((r) => [r.date, r.eventIds]), [["2030-03-04", ["a"]], ["2030-03-05", ["b"]]]);
  assert.deepEqual(todo.add.map((a) => [a.date, a.meal.title, a.sameTime]), [["2030-03-07", "Veggie Lasagna", null]]);
  const swapped = { ...original, "2030-03-05": { ...original["2030-03-05"]!, key: "new", title: "Soup", eventIds: [] } };
  assert.equal(changes(original, swapped).add[0].sameTime, "2030-03-05T18:00:00-07:00");
});

test("'move the lasagna to Thursday' is turned into days the planner understands", () => {
  assert.equal(nameDays("move the lasagna to Thursday", original), "move Monday's meal to Thursday");
  assert.equal(nameDays("move Tuesday's meal to Friday", original), "move Tuesday's meal to Friday");
  const plan = asPlan(original, "America/Boise");
  assert.equal(plan.planned_meals, 2);
  const answer = { ...plan, meals: plan.meals.map((m) => m.date === "2030-03-04" ? { ...m, status: "removed" } : m.date === "2030-03-07" ? { ...plan.meals[0], date: "2030-03-07" } : m) };
  const next = fromPlan(original, answer);
  assert.equal(next["2030-03-04"], null);
  assert.equal(next["2030-03-07"]!.key, original["2030-03-04"]!.key);
});

test("a fresh plan is not an edit, and never removes what is on the calendar", () => {
  assert.equal(isEditReply({ decision: { action: "generate_plan" } }), false);
  assert.equal(isEditReply({ decision: { action: "edit_plan" } }), true);
  // nights it calls "already scheduled" (or anything but "removed") stay as they are
  const answer = { ...asPlan(original, "America/Boise") };
  answer.meals = answer.meals.map((m) => ({ ...m, status: "already_scheduled" }));
  assert.equal(hasChanges(changes(original, fromPlan(original, answer))), false);
});

test("Done can't delete a dinner that wasn't loaded", () => {
  const unloaded = editState("2030-03-03", [], "2030-03-04");
  assert.equal(hasChanges(changes(unloaded, unloaded)), false);
  assert.deepEqual(changes(unloaded, { ...unloaded, "2030-03-04": original["2030-03-04"] }).remove, []);
});

test("nights the draft holds are left out of the edit", () => {
  const state = editState("2030-03-03", days, "2030-03-04", new Set(["2030-03-06"]));
  assert.equal("2030-03-06" in state, false);
  assert.equal(state["2030-03-04"]!.title, "Veggie Lasagna");
});
