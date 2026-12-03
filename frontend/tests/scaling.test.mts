import assert from "node:assert/strict";
import { test } from "node:test";

import { formatFactor, formatQuantity, parseQuantity, scaleFactor, scaleIngredient, scaleQuantity, scaledLabel } from "../src/modules/rag/scaling.ts";

test("quantities in every form the matcher produces are read", () => {
  const read = (s: string) => parseQuantity(s)?.values;
  assert.deepEqual(read("2"), [2]);
  assert.deepEqual(read("1.5"), [1.5]);
  assert.deepEqual(read("1/2"), [0.5]);
  assert.deepEqual(read("1 1/2"), [1.5]);
  assert.deepEqual(read("1½"), [1.5]);
  assert.deepEqual(read("1 ½"), [1.5]);
  assert.deepEqual(read("½"), [0.5]);
  assert.deepEqual(read("¾"), [0.75]);
  assert.deepEqual(read("1-1/2"), [1.5]);
  assert.deepEqual(read("2-3"), [2, 3]);
  assert.deepEqual(read("2 to 3"), [2, 3]);
  for (const text of ["a pinch", "to taste", "1 (14 oz)", "", "some", "3-1"]) assert.equal(parseQuantity(text), null, text);
});

test("fractions are shown nicely", () => {
  assert.equal(formatQuantity(0.5), "½");
  assert.equal(formatQuantity(0.75), "¾");
  assert.equal(formatQuantity(1 / 3), "⅓");
  assert.equal(formatQuantity(4 / 3), "1⅓");
  assert.equal(formatQuantity(5 / 3), "1⅔");
  assert.equal(formatQuantity(2.5), "2½");
  assert.equal(formatQuantity(3.75), "3¾");
  assert.equal(formatQuantity(0.125), "⅛");
  assert.equal(formatQuantity(2), "2");
  assert.equal(formatQuantity(1.97), "2");  // close enough to 2 to say 2
  assert.equal(formatQuantity(0.04), "⅛");  // a real amount is never shown as zero
  assert.equal(formatQuantity(12.4), "12½");
  assert.equal(formatQuantity(25.4), "25");
});

test("scaling", () => {
  assert.equal(scaleQuantity("1", 1.5), "1½");
  assert.equal(scaleQuantity("½", 1.5), "¾");
  assert.equal(scaleQuantity("1/3", 2), "⅔");
  assert.equal(scaleQuantity("1", 4 / 3), "1⅓");
  assert.equal(scaleQuantity("2", 6 / 4), "3");
  assert.equal(scaleQuantity("1 1/2", 2), "3");
  assert.equal(scaleQuantity("1½", 2 / 3), "1");
  assert.equal(scaleQuantity("2-3", 1.5), "3–4½");
  assert.equal(scaleQuantity("2 to 3", 2), "4 to 6");
  assert.equal(scaleQuantity("1", 0.5), "½");
  assert.equal(scaleQuantity("3", 5 / 4), "3¾");
});

test("lines without a readable quantity stay as written", () => {
  assert.equal(scaleQuantity("a pinch", 3), "a pinch");
  assert.equal(scaleQuantity("1 (14 oz)", 2), "1 (14 oz)");
  assert.equal(scaleQuantity(null, 2), null);
  assert.equal(scaleQuantity("2", 1), "2");
});

test("whole ingredients scale their alternate measurement and substitutes, never touching the original", () => {
  const original = { name: "flour", quantity: "1 1/2", unit: "cups", alternate_quantity: "180", alternate_unit: "g", alternatives: [{ name: "spelt", quantity: "1" }, { name: "rye", quantity: "to taste" }] };
  const copy = structuredClone(original);
  const scaled = scaleIngredient(original, 2);
  assert.deepEqual([scaled.quantity, scaled.alternate_quantity, scaled.alternatives.map((a) => a.quantity)], ["3", "360", ["2", "to taste"]]);
  assert.deepEqual(original, copy);  // display only
  assert.equal(scaleIngredient(original, 1), original);
  assert.equal(scaleIngredient({ name: "salt", quantity: null }, 2).quantity, null);
});

test("labels", () => {
  assert.equal(scaleFactor(6, 4), 1.5);
  assert.equal(scaleFactor(6, null), 1);
  assert.equal(scaleFactor(null, 4), 1);
  assert.equal(formatFactor(1.5), "×1.5");
  assert.equal(formatFactor(2), "×2");
  assert.equal(formatFactor(0.5), "×0.5");
  assert.equal(formatFactor(4 / 3), "×1.33");
  assert.equal(scaledLabel(6, 4), "Scaled for 6 (×1.5)");
  assert.equal(scaledLabel(4, 4), null);
  assert.equal(scaledLabel(2, 4), "Scaled for 2 (×0.5)");
  assert.equal(scaledLabel(6, null), null);
});
