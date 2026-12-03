import assert from "node:assert/strict";
import { test } from "node:test";

import {
  AIMS, buildRows, cellsFromPrompt, cheaperMessage, defaultAims, defaultCells, fitMessage, freeText, listLine, parsePrompt,
  planError, planSubtitle, plannerPriorities, prepNote, progressLine, requestText, shortlistBody, slotsFrom, unpickedCount, weekSummary,
  whyBullets, addedLine, firstReminder, budgetBadge, overBudgetText, swapMessage,
} from "../src/modules/plan/planView.ts";
import type { Debate, PlanForm, Review, ReviewMeal, WeekDay } from "../src/modules/plan/planView.ts";

// Sunday 2030-03-03 .. Saturday 2030-03-09
const week = (labels: Record<number, WeekDay["label"]> = {}): WeekDay[] =>
  Array.from({ length: 7 }, (_, i) => ({
    date: `2030-03-${String(3 + i).padStart(2, "0")}`, label: labels[i] ?? "open", free_minutes: labels[i] === "busy" ? 10 : 75,
  }));

test("the prompt: days, meals, household and budget are read, the rest is left to the planner", () => {
  const p = parsePrompt("Dinners Monday to Friday for 4. Something light Tuesday, no fish. Use up the spinach.");
  assert.deepEqual(p.weekdays, [1, 2, 3, 4, 5]);
  assert.deepEqual(p.meals, ["dinner"]);
  assert.equal(p.servings, 4);
  assert.equal(p.budget, null);
  assert.equal(parsePrompt("Dinners for the week").weekdays?.length, 7);
  assert.equal(parsePrompt("Keep it under $120").budget, 120);
  assert.deepEqual(parsePrompt("weeknight dinners and lunches").meals, ["lunch", "dinner"]);
  assert.deepEqual(parsePrompt("Friday to Monday").weekdays, [5, 6, 0, 1]);
  assert.deepEqual(parsePrompt("dinners on weekends").weekdays, [6, 0]);
  assert.equal(parsePrompt("something easy").weekdays, null);
  assert.equal(parsePrompt("dinners for 30 minutes").servings, null);
});

test("a single prompt plans dinners on every evening that isn't eating out", () => {
  const days = week({ 0: "eating_out", 3: "busy" });
  const cells = cellsFromPrompt(days, parsePrompt(""));
  assert.deepEqual(Object.keys(cells), ["2-dinner", "3-dinner", "4-dinner", "5-dinner", "6-dinner", "7-dinner"]);
  assert.deepEqual(Object.keys(defaultCells(days)), Object.keys(cells));
  // Named days win, and past days never get a meal
  const named = cellsFromPrompt(days, parsePrompt("Dinners Monday to Wednesday"));
  assert.deepEqual(Object.keys(named), ["2-dinner", "3-dinner", "4-dinner"]);
  const past = week();
  past[0].label = "past";
  assert.equal("1-dinner" in cellsFromPrompt(past, parsePrompt("")), false);
});

test("slots are in day then meal order", () => {
  const slots = slotsFrom({ "3-dinner": { kind: "plan" }, "3-lunch": { kind: "plan" }, "1-dinner": { kind: "plan" } });
  assert.deepEqual(slots, [{ day: 1, meal: "dinner" }, { day: 3, meal: "lunch" }, { day: 3, meal: "dinner" }]);
});

test("'I'm making it' needs a recipe from the list", () => {
  const titles = new Set(["chili"]);
  assert.equal(unpickedCount({ "1-dinner": { kind: "making", title: "Chili" } }, titles), 0);
  assert.equal(unpickedCount({ "1-dinner": { kind: "making", title: "Chil" }, "2-dinner": { kind: "plan" } }, titles), 1);
});

test("aims: coming-soon aims never reach the planner, and it gets at most four of its own", () => {
  assert.deepEqual(AIMS.filter((a) => a.soon).map((a) => a.label), ["My favorites", "Something new", "Kid friendly"]);
  assert.deepEqual(plannerPriorities(["calendar", "budget", "favorites", "perishables", "sale"]), ["fridge", "sale"]);
  assert.equal(plannerPriorities(["perishables", "sale", "pantry", "waste", "variety"]).length, 4);
  assert.deepEqual(defaultAims({ calendar: true, budget: 120 }).slice(0, 2), ["calendar", "budget"]);
  assert.deepEqual(defaultAims({ calendar: false, budget: null }), ["perishables", "sale", "pantry", "waste"]);
});

const form = (over: Partial<PlanForm> = {}): PlanForm => ({
  start: "2030-03-03", servings: 4, budget: 120, maxMinutes: null, leftovers: 0, cells: { "2-dinner": { kind: "plan" }, "3-dinner": { kind: "making", title: "Chili" } },
  aims: ["calendar", "budget", "sale"], prompt: "No fish.", recipeIds: new Map([["chili", "r-chili"]]), timezone: "America/Boise", ...over,
});

test("the shortlist request carries the calendar slots, the recipes already being made and the aims", () => {
  const body = shortlistBody(form(), week({ 3: "busy" })) as Record<string, any>;
  assert.deepEqual(body.slots, [{ day: 2, meal: "dinner" }, { day: 3, meal: "dinner" }]);
  assert.deepEqual(body.fixed, [{ day: 3, meal: "dinner", recipe_id: "r-chili" }]);
  assert.deepEqual(body.priorities, ["sale"]);
  assert.equal(body.start_date, "2030-03-03");
  assert.match(body.request, /No fish\./);
  assert.match(body.request, /Wednesday is busy/);
  assert.match(body.request, /under \$120/);
  assert.equal(shortlistBody(form({ aims: ["calendar"] }), week()).priorities, undefined);
  assert.ok(requestText(form({ prompt: "x".repeat(600) }), week()).length <= 500);
});

test("the strip's wording", () => {
  const days = week({ 0: "eating_out", 3: "busy", 4: "busy" });
  assert.equal(weekSummary(days), "Wednesday and Thursday are busy. You're eating out Sunday.");
  assert.equal(weekSummary(week()), "Your evenings look open.");
  assert.equal(weekSummary(week({ 2: "busy" })), "Tuesday is busy.");
  assert.equal(freeText({ date: "2030-03-04", label: "open", free_minutes: 75 }), "75 min to cook");
  assert.equal(freeText({ date: "2030-03-04", label: "busy", free_minutes: 5 }), "No evening time");
  assert.equal(freeText({ date: "2030-03-03", label: "eating_out", free_minutes: 0 }), "Eating out");
  assert.equal(freeText({ date: "2030-03-03", label: "unknown", free_minutes: null }), "");
});

const debate = (plan: Debate["plan"], over: Partial<Debate> = {}): Debate => ({
  debate_id: "d", status: "done", stage: "", error: null, steps: [], chat: [], groceries: [], plan, summary: "", trade_offs: [], notes: [], cost: 0, ...over,
});
const meal = (day: number, over: Partial<Debate["plan"][number]> = {}) => ({ day, meal: "dinner" as const, recipe_id: `r${day}`, title: `Meal ${day}`, leftovers_from_day: null, batches: 1, why: "", ...over });
const rm = (day: number, over: Partial<ReviewMeal> = {}): ReviewMeal => ({
  day, meal: "dinner", date: `2030-03-${String(2 + day).padStart(2, "0")}`, recipe_id: `r${day}`, title: `Meal ${day}`, leftovers: false,
  cost: 20, marginal_cost: 15, minutes: 30, hands_on_minutes: 20, prep_styles: [], free_minutes: 75, fits: true, ...over,
});
const review = (over: Partial<Review> = {}): Review => ({
  budget: { status: "ok", message: null, budget: 120, estimated_total: 96, over_by: null, reason: null, store_name: "Kroger", grocery: [], in_pantry: [] },
  meals: [rm(2), rm(3)], events: [], skipped: [], misfits: [], calendar_connected: true, ...over,
});

test("one row per meal with cook time, cost and a tag", () => {
  const d = debate([meal(2), meal(3, { leftovers_from_day: 2 }), meal(4), meal(5, { batches: 2 })]);
  const r = review({ meals: [rm(2), rm(4, { fits: false, free_minutes: 10 }), rm(5)] });
  const rows = buildRows(d, r, "2030-03-03");
  assert.equal(rows[0].weekday, "Monday");
  assert.equal(rows[0].note, "30 min to cook");
  assert.equal(rows[0].cost, "$20");
  assert.equal(rows[0].tag, null);
  assert.equal(rows[1].tag, "Leftovers · Mon");
  assert.equal(rows[1].cost, null);
  assert.equal(rows[2].tag, "Busy night");
  assert.equal(rows[3].tag, "Make 2×");
  assert.equal(buildRows(d, null, "2030-03-03").length, 4);
});

test("a prep reminder reads as 'N min prep in the morning'", () => {
  const events = [{ role: "prep", meal_name: "Chili", date: "2030-03-06", serves_date: "2030-03-06", start: "2030-03-06T09:00:00", end: "2030-03-06T09:15:00", event_type: "prep" as const }];
  assert.equal(prepNote(events, "2030-03-06"), "15 min prep in the morning");
  assert.equal(prepNote(events, "2030-03-07"), null);
  assert.deepEqual(firstReminder(events), { weekday: "Wednesday", title: "Chili" });
  assert.equal(addedLine(5, "dinner", { weekday: "Wednesday", title: "Chili" }), "Added 5 dinners to your calendar. I'll remind you Wednesday morning to start the chili.");
  assert.equal(addedLine(1, "dinner", null), "Added 1 dinner to your calendar.");
});

test("the card's subtitle, badge and over-budget text", () => {
  const d = debate([meal(2), meal(3), meal(4, { leftovers_from_day: 2 }), meal(5), meal(6, { leftovers_from_day: 5 })]);
  assert.equal(planSubtitle(d, 4, "2030-03-03"), "3 dinners for 4 · leftovers cover Wed and Fri dinner");
  assert.equal(budgetBadge(review()), "$96 of $120");
  assert.equal(budgetBadge(null), null);
  const over = review({ budget: { ...review().budget, estimated_total: 140, over_by: 20 } });
  assert.equal(overBudgetText(over), "This plan is $20 over your $120 weekly budget");
  assert.equal(overBudgetText(review()), null);
});

test("'Why these meals?' gives three or four plain reasons", () => {
  const d = debate([meal(2), meal(3)], { trade_offs: ["Chicken twice to save on groceries."], notes: ["No fish, as asked."] });
  const r = review({ meals: [rm(2), rm(3, { prep_reminder: true, fits: false })] });
  const bullets = whyBullets(d, r, "2030-03-03");
  assert.ok(bullets.length >= 3 && bullets.length <= 4);
  assert.ok(bullets.some((b) => /busy, so Meal 3 gets a prep reminder/.test(b)));
});

test("changes sent to the planner name the meals and the target", () => {
  const r = review({ meals: [rm(2, { cost: 40, title: "Steak" }), rm(3, { cost: 8, title: "Rice" }), rm(4, { cost: 30, title: "Salmon" })] });
  const m = cheaperMessage(r, "2030-03-03");
  assert.match(m, /Steak/);
  assert.match(m, /Salmon/);
  assert.doesNotMatch(m, /Rice/);
  assert.match(m, /under \$120/);
  const fit = fitMessage(review({ misfits: [{ day: 2, date: "2030-03-04", title: "Roast", minutes: 90, free_minutes: 30 }] }));
  assert.match(fit, /Monday \(Roast needs 90 min but only 30 are free\)/);
  assert.equal(swapMessage({ weekday: "Tuesday", title: "Roast", meal: "dinner" }), "Swap Tuesday dinner (Roast) for something different.");
});

test("progress follows the planner's latest step", () => {
  assert.equal(progressLine({ stage: "Reading your week", steps: [] }), "Reading your week");
  assert.equal(progressLine({ stage: "", steps: [{ tool: "search_recipes", text: "", thought: "" }] }), "Looking through your recipes…");
  assert.equal(progressLine({ stage: "", steps: [{ tool: "request", text: "", thought: "" }] }), "Reading your week…");
});

test("failures: an expired plan, a missing model, anything else", () => {
  assert.deepEqual(planError(404, "Plan not found"), { text: "That plan expired, plan again.", expired: true, needsAi: false });
  assert.equal(planError(400, "No AI model is configured: add an API key").needsAi, true);
  assert.equal(planError(500, "boom").text, "boom");
  assert.match(planError(null, undefined).text, /Try again/);
});

test("the shopping list card line", () => {
  const d = debate([meal(2)], { groceries: [
    { name: "a", recipes: [], need: "", have: "", buy: "1", left: "", on_sale: "", perishable: false },
    { name: "b", recipes: [], need: "", have: "1", buy: "", left: "", on_sale: "", perishable: false },
  ] });
  assert.equal(listLine({ items: 1, cost: "$96", have: 1, store: "Kroger" }), "1 item · about $96 at Kroger · 1 thing you already have is left off");
  assert.ok(d.groceries.length === 2);
});

test("only dinners are tagged as busy nights", () => {
  const d = debate([meal(2, { meal: "lunch" })]);
  const r = review({ meals: [rm(2, { meal: "lunch", fits: false, free_minutes: 0 })] });
  assert.equal(buildRows(d, r, "2030-03-03")[0].tag, null);
});
