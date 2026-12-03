import assert from "node:assert/strict";
import { test } from "node:test";

import { PREP_STYLES, draftFromPlanning, planningPayload, toggleStyle } from "../src/modules/rag/prepStyles.ts";

test("the editor starts from what the planner would use", () => {
  assert.deepEqual(draftFromPlanning({ prep_styles: ["slow_cooker"], hands_on_minutes: 20, automatic: true }), { auto: true, styles: ["slow_cooker"], handsOn: "20" });
  assert.deepEqual(draftFromPlanning({ prep_styles: [], hands_on_minutes: null, automatic: false }), { auto: false, styles: [], handsOn: "" });
  assert.deepEqual(draftFromPlanning(undefined), { auto: true, styles: [], handsOn: "" });
});

test("automatic saves nulls; manual saves exactly what is ticked, in canonical order", () => {
  assert.deepEqual(planningPayload({ auto: true, styles: ["quick"], handsOn: "10" }), { prep_styles: null, hands_on_minutes: null });
  assert.deepEqual(planningPayload({ auto: false, styles: ["freezer", "slow_cooker"], handsOn: " 25 " }), { prep_styles: ["slow_cooker", "freezer"], hands_on_minutes: 25 });
  assert.deepEqual(planningPayload({ auto: false, styles: [], handsOn: "" }), { prep_styles: [], hands_on_minutes: null });
  assert.equal(planningPayload({ auto: false, styles: [], handsOn: "0" }).hands_on_minutes, null);
  assert.equal(planningPayload({ auto: false, styles: [], handsOn: "99999" }).hands_on_minutes, 1440);
});

test("toggling keeps canonical order", () => {
  assert.deepEqual(toggleStyle(["freezer"], "slow_cooker"), ["slow_cooker", "freezer"]);
  assert.deepEqual(toggleStyle(["slow_cooker", "freezer"], "slow_cooker"), ["freezer"]);
  assert.equal(PREP_STYLES.length, 5);
});
