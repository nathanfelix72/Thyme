// Run with `npm test`: wording and rules for the plan card's budget meter and the over-budget guard.
import assert from "node:assert/strict";
import { test } from "node:test";

import { budgetLines, meterHeadline, meterPercent, money, overBudgetNotice, unavailableNote } from "../src/modules/budget/budgetView.ts";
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

test("the meter headline reads like the spec", () => {
  assert.equal(meterHeadline(base), "Estimated groceries: $86 of $120 · $34 left");
  assert.equal(meterHeadline({ ...base, estimated_total: 132, remaining: -12, over_by: 12, state: "red" }), "Estimated groceries: $132 of $120 · $12 over");
  assert.equal(meterHeadline({ ...base, budget: null, remaining: null, state: null }), "Estimated groceries: $86");
});

test("the bar fills with the share of the budget and never overflows", () => {
  assert.equal(meterPercent(base), 72);
  assert.equal(meterPercent({ ...base, estimated_total: 500 }), 100);
  assert.equal(meterPercent({ ...base, budget: null }), 0);
});

test("unavailable prices get a quiet note, not a meter", () => {
  const off: PlanBudget = { ...base, status: "unavailable", reason: "no_store", message: "x", estimated_total: null, meals: [] };
  assert.equal(meterHeadline(off), null);
  assert.equal(unavailableNote(off), "Prices unavailable — choose a store");
  assert.equal(unavailableNote({ ...off, reason: "not_configured", message: "Kroger price lookups aren't configured on this server." }), "Kroger price lookups aren't configured on this server.");
  assert.equal(unavailableNote(base), null);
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
