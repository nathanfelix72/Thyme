// Run with `npm test`: wording and rules for the plan card's budget meter and the over-budget guard.
import assert from "node:assert/strict";
import { test } from "node:test";

import { budgetLines, duration, heroNumber, heroSummary, meterLabel, money, overBudgetNotice, plannedLine, salesSaved, segments, unavailableNote } from "../src/modules/budget/budgetView.ts";
import type { PlanBudget } from "../src/modules/budget/budgetView.ts";

const base: PlanBudget = {
  status: "ok", reason: null, message: null, budget: 120, budget_source: "settings", estimated_total: 86,
  remaining: 34, over_by: null, state: "green", sale_items: [], unpriced: [], grocery: [], in_pantry: [], store_name: "Test Market",
  meals: [{ date: "2030-03-04", recipe_id: "a", meal_name: "Alpha", cost: 15, marginal_cost: 12, on_sale: true, sale_items: ["onion"] }],
};

test("money drops .00 and keeps cents otherwise", () => {
  assert.equal(money(86), "$86");
  assert.equal(money(86.5), "$86.50");
  assert.equal(money(1234), "$1,234");
});

test("over-budget guard: only warns when over, and names the cap when one is set", () => {
  assert.equal(overBudgetNotice(base), null);
  const over = { ...base, estimated_total: 132, remaining: -12, over_by: 12, state: "red" as const };
  assert.equal(overBudgetNotice(over), "This plan is $12 over your $120 weekly budget");
  assert.equal(overBudgetNotice({ ...over, budget_source: "cap" }), "This plan is $12 over your $120 cap for this plan");
  assert.equal(overBudgetNotice(undefined), null);
  assert.equal(overBudgetNotice({ ...over, status: "unavailable" }), null);
});

test("the header box shows the weekly budget, or the monthly one with its weekly share", () => {
  assert.deepEqual(budgetLines(120, "weekly"), { title: "Weekly budget", amount: "$120", weekly: null });
  assert.deepEqual(budgetLines(200, "monthly"), { title: "Monthly budget", amount: "$200", weekly: "about $46.19 a week" });
});

test("still to buy never counts twice, and left is what remains after all three", () => {
  const hero = heroSummary({ budget: 120, planned: 96, spent: 42, inCart: 18 });
  assert.deepEqual([hero.toBuy, hero.committed, hero.left, hero.state], [36, 96, 24, "on-track"]);
  assert.equal(heroNumber(hero), "$24 left");
  assert.deepEqual(segments(hero).map((s) => [s.label, s.value, s.percent]), [["Spent", 42, 35], ["In cart", 18, 15], ["Still to buy", 36, 30], ["Left", 24, 20]]);
  assert.equal(meterLabel(hero), "Spent $42, In cart $18, Still to buy $36, Left $24, of $120");
  // more already bought than the meals are estimated at: nothing left to buy, nothing subtracted twice
  assert.deepEqual([heroSummary({ budget: 120, planned: 50, spent: 60, inCart: 10 }).toBuy, heroSummary({ budget: 120, planned: 50, spent: 60, inCart: 10 }).left], [0, 50]);
});

test("the pill: amber from 85%, red when over; without prices or a budget it stays honest", () => {
  assert.equal(heroSummary({ budget: 100, planned: 85, spent: 0, inCart: 0 }).state, "close");
  const over = heroSummary({ budget: 100, planned: 112, spent: 0, inCart: 0 });
  assert.deepEqual([over.state, heroNumber(over)], ["over", "$12 over"]);
  assert.equal(segments(over).reduce((sum, s) => sum + s.percent, 0), 100);
  assert.equal(heroSummary({ budget: 100, planned: null, spent: 20, inCart: 0 }).toBuy, 0);
  assert.equal(heroNumber(heroSummary({ budget: null, planned: 40, spent: 0, inCart: 0 })), "$40 planned");
});

test("tiles: sale savings only with sale data, and plain wording", () => {
  const line = { ingredient_id: "a", name: "a", product: null, size: null, price: 3, regular_price: 5, on_sale: true, meals: [] };
  assert.equal(salesSaved([line, { ...line, on_sale: false }]), 2);
  assert.equal(salesSaved([{ ...line, regular_price: null }]), null);
  assert.equal(plannedLine(5, 0, 4), "5 dinners for 4, at Kroger prices");
  assert.equal(plannedLine(1, 2, null), "1 dinner and 2 lunches, at Kroger prices");
  assert.equal(plannedLine(0, 0, 4), "Nothing planned yet");
  assert.equal(duration(37), "37 min");
  assert.equal(duration(150), "2.5 hr");
});

test("unavailable prices get a quiet note", () => {
  const off: PlanBudget = { ...base, status: "unavailable", reason: "no_store" };
  assert.equal(unavailableNote(off), "Prices unavailable — choose a store");
  assert.equal(unavailableNote(base), null);
});
