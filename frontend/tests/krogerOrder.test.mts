import assert from "node:assert/strict";
import { test } from "node:test";

import { batchState, batchesFor, cartMarks, missingModel, orderLines } from "../src/modules/budget/krogerOrder.ts";
import type { PlanBudget } from "../src/modules/budget/budgetView.ts";

const line = (name: string, meals = ["Chili"], multiplier = 1) => ({ ingredient_id: name, name, product: null, size: null, price: 1, regular_price: null, on_sale: false, meals, multiplier });
const budget = (grocery: ReturnType<typeof line>[], unpriced: string[] = []): PlanBudget => ({
  status: "ok", reason: null, message: null, budget: 100, budget_source: "settings", estimated_total: 5, remaining: 95, over_by: null, state: "green",
  meals: [], sale_items: [], unpriced: unpriced.map((name) => ({ name, reason: "No match", meal: "Chili" })), grocery, in_pantry: [{ name: "salt", meals: ["Chili"] }], store_name: "S",
});

test("calendar and draft ingredients are ordered once each, pantry items never", () => {
  const lines = orderLines(budget([line("onions"), line("beans")], ["saffron"]), budget([line("Onions", ["Tacos"], 2), line("limes", ["Tacos"])]));
  assert.deepEqual(lines.map((l) => [l.name, l.packages, l.draft]), [["beans", 1, false], ["limes", 1, true], ["onions", 2, false], ["saffron", 1, false]]);
  assert.deepEqual(lines[2].meals, ["Chili", "Tacos"]);
  assert.deepEqual(orderLines(null, { ...budget([line("x")]), status: "unavailable" }), []);
});

test("orders of at most 40, a new id when the list changes", () => {
  const lines = orderLines(budget(Array.from({ length: 85 }, (_, i) => line(`item ${String(i).padStart(2, "0")}`))), null);
  const batches = batchesFor(lines, "2030-03-03");
  assert.deepEqual(batches.map((b) => [b.n, b.from, b.lines.length]), [[1, 1, 40], [2, 41, 40], [3, 81, 5]]);
  assert.notEqual(batchesFor(lines.slice(1), "2030-03-03")[0].id, batches[0].id);
});

test("progress and what's in the cart", () => {
  const run = { items: [{ ingredient: "1 package green onions", status: "added" }, { ingredient: "1 package beans", status: "pending" }] };
  assert.equal(batchState(run, 3).label, "1 of 3 added so far");
  // looked up but nothing added: not started
  assert.deepEqual(batchState({ items: [run.items[1]] }, 3), { label: "Not ordered yet", done: false, started: false });
  assert.equal(batchState({ items: [run.items[0]] }, 2).label, "Done: 1 added to your cart");
  assert.equal(batchState(null, 2).label, "Not ordered yet");
  const batches = batchesFor(orderLines(budget([line("onions"), line("green onions"), line("beans")]), null), "2030-03-03");
  const marks = cartMarks(batches, { [batches[0].id]: run }, ["beans"]);
  assert.deepEqual([marks.get("green onions"), marks.get("onions"), marks.get("beans")], ["added", undefined, "added"]);
});

test("a provider with no key is named; a local model needs none", () => {
  assert.equal(missingModel({ provider: "ollama" }), null);
  assert.equal(missingModel({ provider: "ollama", task_providers: { shop_agent: "anthropic" }, has_anthropic_key: false }), "Anthropic");
  assert.equal(missingModel({ provider: "openai", has_openai_key: true }), null);
  assert.equal(missingModel({ provider: "openai", has_openai_key: false }), "OpenAI");
});
