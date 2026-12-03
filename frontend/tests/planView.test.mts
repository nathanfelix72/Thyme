import assert from "node:assert/strict";
import { test } from "node:test";

import {
  AIMS, addedLine, budgetBadge, chatHistory, firstReminder, listLine, nightChoices, parsePrompt,
  planError, planFrom, replyNote, swapMessage, whyBullets,
} from "../src/modules/plan/planView.ts";
import type { MealPlan } from "../src/modules/plan/planView.ts";

const plan = (over: Partial<MealPlan> = {}): MealPlan => ({
  timezone: "America/Boise", buffer_minutes: 15, planned_meals: 1, busy_days: 1,
  meals: [
    { date: "2030-03-04", status: "proposed", recipe_id: "a", meal_name: "Lemon Chicken", duration_minutes: 40, start: "2030-03-04T17:20:00-07:00", end: "2030-03-04T18:00:00-07:00" },
    {
      date: "2030-03-05", status: "busy_day", plan_mode: "slow_cooker", recipe_id: "b", meal_name: "Chili", busy_selected: "slow_cooker:b", busy_note: "No time that evening.",
      busy_options: [{ id: "slow_cooker:b", kind: "slow_cooker", recipe_id: "b", meal_name: "Chili", minutes: 20, start: "2030-03-05T09:00:00-07:00" }],
      events: [{ role: "prep", meal_name: "Chili", start: "2030-03-05T09:00:00-07:00", end: "2030-03-05T09:20:00-07:00", event_type: "prep" }],
    },
    { date: "2030-03-06", status: "already_scheduled", reason: "Already scheduled: Tacos (5:30 PM–6:00 PM)" },
    { date: "2030-03-07", status: "unavailable", reason: "No available cooking time." },
  ],
  budget: {
    status: "ok", reason: null, message: null, budget: 120, budget_source: "settings", estimated_total: 96, remaining: 24, over_by: null, state: "green",
    meals: [{ date: "2030-03-04", cost: 20, marginal_cost: 15, on_sale: false }], sale_items: [], unpriced: [], grocery: [], in_pantry: [], store_name: "Kroger",
  },
  ...over,
});

test("the prompt: days, household and budget are read, the rest is left to the planner", () => {
  const p = parsePrompt("Dinners Monday to Friday for 4. Something light Tuesday, no fish. Use up the spinach.");
  assert.deepEqual(p.weekdays, [1, 2, 3, 4, 5]);
  assert.equal(p.servings, 4);
  assert.equal(p.budget, null);
  assert.equal(parsePrompt("Dinners for the week").weekdays?.length, 7);
  assert.equal(parsePrompt("Keep it under $120").budget, 120);
  assert.equal(parsePrompt("Keep it under $120").minutes, null);
  assert.equal(parsePrompt("Nothing over 30 minutes please").minutes, 30);
  assert.equal(parsePrompt("20-minute dinners for 3").minutes, 20);
  assert.equal(parsePrompt("20-minute dinners for 3").servings, 3);
  assert.deepEqual(parsePrompt("Friday to Monday").weekdays, [5, 6, 0, 1]);
  assert.deepEqual(parsePrompt("dinners on weekends").weekdays, [6, 0]);
  assert.equal(parsePrompt("something easy").weekdays, null);
  assert.equal(parsePrompt("dinners for 30 minutes").servings, null);
});

test("a wish for one night doesn't narrow the week to that night", () => {
  assert.equal(parsePrompt("Plan dinners, something light Tuesday").weekdays, null);
  assert.equal(parsePrompt("Dinners please. Something with chicken on Friday").weekdays, null);
  assert.deepEqual(parsePrompt("Dinners Monday and Wednesday").weekdays, [1, 3]);
});

test("the conversation sent with a change ends with the draft, without its budget", () => {
  const turns = Array.from({ length: 20 }, (_, i) => ({ role: i % 2 ? "assistant" as const : "user" as const, content: `turn ${i}` }));
  const history = chatHistory(turns, plan());
  assert.equal(history.length, 12);
  assert.equal(history.at(-1)!.role, "assistant");
  assert.match(history.at(-1)!.content, /^\nCurrent editable plan: \{/);
  assert.doesNotMatch(history.at(-1)!.content, /estimated_total/);
  assert.equal(chatHistory([], null).length, 0);
  assert.equal(swapMessage({ date: "2030-03-05" }), "Swap Tuesday's dinner for something different");
});

test("replies: a plan is picked out; only changes and answers are repeated to the person", () => {
  const fresh = { message: "I found 5 meals. Review the proposed plan below. Nothing has been scheduled.", action: "generate_plan", data: plan() };
  assert.ok(planFrom(fresh));
  assert.equal(replyNote(fresh), null);
  assert.equal(replyNote({ ...fresh, message: "Updated Tuesday. Nothing has been scheduled.", decision: { action: "edit_plan" } }), "Updated Tuesday.");
  const ask = { message: "What would you like to change?", action: "respond", data: null };
  assert.equal(planFrom(ask), null);
  assert.equal(replyNote(ask), "What would you like to change?");
});

test("failures and the line after adding", () => {
  assert.equal(planError(500, "boom"), "boom");
  assert.match(planError(null, undefined), /Could not reach/);
  assert.equal(addedLine(5, { weekday: "Wednesday", title: "Chili" }), "Added 5 dinners to your calendar. I'll remind you Wednesday to start the chili.");
  assert.equal(addedLine(1, null), "Added 1 dinner to your calendar.");
  assert.deepEqual(firstReminder(plan().meals[1].events!), { weekday: "Tuesday", title: "Chili" });
});

test("the shopping list card line", () => {
  const budget = { ...plan().budget!, grocery: [{ ingredient_id: "a", name: "a", product: null, size: null, price: 2, regular_price: null, on_sale: false, meals: [] }], in_pantry: [{ name: "oil", meals: [] }] };
  assert.equal(listLine(budget), "1 item · about $96 at Kroger · 1 thing you already have is left off");
  assert.equal(listLine({ ...budget, status: "unavailable", message: "Prices unavailable — choose a store" }), "Prices unavailable — choose a store");
  assert.match(listLine(null), /Budget page/);
});

test("a busy night shows its choices as buttons, and each sends the command that picks that recipe", () => {
  const meal = {
    date: "2030-03-07", status: "busy_day", plan_mode: "make_ahead" as const, busy_selected: "make_ahead:a",
    busy_options: [
      { id: "make_ahead:a", kind: "make_ahead" as const, recipe_id: "a", meal_name: "Soup", minutes: 20, start: "2030-03-06T17:00:00-07:00" },
      { id: "make_ahead:b", kind: "make_ahead" as const, recipe_id: "b", meal_name: "Stew", minutes: 20, start: "2030-03-06T17:00:00-07:00" },
      { id: "skip", kind: "skip" as const, recipe_id: null, meal_name: null, minutes: null, start: null },
    ],
  };
  const choices = nightChoices(meal, "America/Boise");
  assert.deepEqual(choices.map((c) => [c.title, c.selected, c.command]), [
    ["Soup", true, null], ["Stew", false, "make-ahead for Thursday (Stew)"], ["Skip: no meal planned", false, "skip Thursday"],
  ]);
});

test("a night where nothing fits still shows every way, greyed with what it needs", () => {
  const choices = nightChoices({ date: "2030-03-07", status: "unavailable", reason: "No available cooking time." }, "America/Boise");
  assert.deepEqual(choices.map((c) => c.title), ["Slow cooker", "Leftovers", "Make ahead", "Quick meal", "No dinner planned"]);
  assert.ok(choices.every((c) => c.command === null && c.when));
  assert.deepEqual(choices.filter((c) => c.selected).map((c) => c.id), ["skip"]);
  assert.deepEqual(nightChoices({ date: "2030-03-07", status: "proposed" }, "America/Boise"), []);
});
test("the card's badge and reasons", () => {
  assert.equal(budgetBadge(plan()), "$96 of $120");
  assert.equal(budgetBadge(null), null);
  assert.ok(whyBullets(plan()).some((b) => b === "Tuesday: No time that evening."));
});

test("only the aims the planner can honor are offered", () => {
  assert.deepEqual(AIMS.filter((a) => !a.soon).map((a) => a.label), ["Fit my calendar", "Stay under budget", "Variety", "My favorites", "Quick", "Try a saved recipe"]);
});

test("an agent plan explains itself with its summary and each meal's reason, not the clock", () => {
  const p = plan({ planner: "agent", summary: "Kid-friendly dinners that use up the spinach." });
  p.meals[0] = { ...p.meals[0], why: "Mild and kid-friendly." };
  const bullets = whyBullets(p);
  assert.equal(bullets[0], "Kid-friendly dinners that use up the spinach.");
  assert.ok(bullets.includes("Monday, Lemon Chicken: Mild and kid-friendly."));
  assert.ok(!bullets.some((b) => b.includes("fits the time")));
});
