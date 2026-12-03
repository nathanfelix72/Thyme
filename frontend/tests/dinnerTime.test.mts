import assert from "node:assert/strict";
import { test } from "node:test";

import { DEFAULT_DINNER_TIME, dinnerTimeLabel, dinnerTimeOptions } from "../src/lib/dinnerTime.ts";

test("labels are 12-hour", () => {
  assert.equal(dinnerTimeLabel("18:00"), "6:00 PM");
  assert.equal(dinnerTimeLabel("19:15"), "7:15 PM");
  assert.equal(dinnerTimeLabel("12:30"), "12:30 PM");
  assert.equal(dinnerTimeLabel("00:45"), "12:45 AM");
});

test("options step by 15 minutes and always include the default and the current value", () => {
  const values = dinnerTimeOptions().map((o) => o.value);
  assert.equal(values[0], "15:00");
  assert.equal(values.at(-1), "22:00");
  assert.ok(values.includes(DEFAULT_DINNER_TIME));
  assert.ok(values.every((v) => ["00", "15", "30", "45"].includes(v.slice(3))));
  assert.ok(dinnerTimeOptions("12:30").map((o) => o.value).includes("12:30"));
});
