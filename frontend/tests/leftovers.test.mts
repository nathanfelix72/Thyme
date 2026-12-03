import assert from "node:assert/strict";
import { test } from "node:test";

import { addDays, defaultLeftoverServings, defaultUseBy, localToday, splitPantry, expiryLabel } from "../src/modules/pantry/leftovers.ts";
import type { PantryEntry } from "../src/modules/pantry/leftovers.ts";

test("the servings default is what's left after the household eats, when positive", () => {
  assert.equal(defaultLeftoverServings(8, 4), 4);
  assert.equal(defaultLeftoverServings(6, 4), 2);
  assert.equal(defaultLeftoverServings(4, 4), null);
  assert.equal(defaultLeftoverServings(3, 4), null);
  assert.equal(defaultLeftoverServings(null, 4), null);
  assert.equal(defaultLeftoverServings(8, null), null);
  assert.equal(defaultLeftoverServings(24, 4, false), null);  // 24 cookies are not 20 leftover dinners
});

test("use-by defaults to three days after it was made", () => {
  assert.equal(defaultUseBy("2030-03-01"), "2030-03-04");
  assert.equal(defaultUseBy("2030-02-27"), "2030-03-02");
  assert.equal(addDays("2030-12-30", 3), "2031-01-02");
  assert.equal(localToday(new Date(2030, 2, 5, 23, 59)), "2030-03-05");
});

const item = (over: Partial<PantryEntry>): PantryEntry => ({ id: "x", name: "Leftover Soup", quantity: "4 servings", category: "leftovers", kind: "leftover", servings: 4, use_by: "2030-03-08", ...over });

test("leftovers get their own group, soonest use-by first; ingredients stay as they were", () => {
  const rice: PantryEntry = { id: "r", name: "Rice", quantity: null, category: null };
  const { ingredients, leftovers } = splitPantry([
    item({ id: "b", name: "Leftover Chili", use_by: "2030-03-09" }), rice, item({ id: "a", name: "Leftover Zuppa", use_by: "2030-03-06" }), item({ id: "c", name: "Leftover Apple", use_by: "2030-03-09" }),
  ]);
  assert.deepEqual(ingredients, [rice]);
  assert.deepEqual(leftovers.map((l) => l.id), ["a", "c", "b"]);  // by date, then name
});

test("use-by wording, with expired and not-yet-made ones called out", () => {
  assert.equal(expiryLabel(item({}), "2030-03-06"), "Use by Fri, Mar 8 (2 days left)");
  assert.equal(expiryLabel(item({}), "2030-03-07"), "Use by Fri, Mar 8 (1 day left)");
  assert.equal(expiryLabel(item({}), "2030-03-08"), "Use by Fri, Mar 8 (today)");
  assert.equal(expiryLabel(item({ expired: true }), "2030-03-10"), "Expired Fri, Mar 8");
  assert.equal(expiryLabel(item({}), "2030-03-10"), "Expired Fri, Mar 8");  // even if the server's flag is stale
  assert.equal(expiryLabel(item({ expected: true, available_on: "2030-03-05" }), "2030-03-02"), "Ready Tue, Mar 5");
});
