import assert from "node:assert/strict";
import { test } from "node:test";

import { assumptionLines, localDate, localMonth, minutesLabel, monthLine, showTimeSaved, timeSavedLine } from "../src/modules/budget/timeSaved.ts";

const assumptions = [
  { label: "Choosing each dinner", minutes: 10, per: "meal" },
  { label: "Writing the week's grocery list", minutes: 15, per: "plan" },
  { label: "Checking prices at your store", minutes: 5, per: "plan, only when Thyme priced it" },
];
const stat = { minutes_planned: 4, minutes_saved: 66, assumptions };

test("the line reads like the spec", () => {
  assert.equal(timeSavedLine(stat), "Thyme planned your week in 4 min (about 66 min saved)");
  assert.equal(timeSavedLine({ ...stat, minutes_planned: 0.3 }), "Thyme planned your week in 1 min (about 66 min saved)");
  assert.equal(timeSavedLine({ ...stat, minutes_saved: 0 }), "Thyme planned your week in 4 min");
});

test("nothing shows without a stat, and nothing shows before the plan is approved", () => {
  assert.equal(timeSavedLine(null), null);
  assert.equal(showTimeSaved(false, stat), false);
  assert.equal(showTimeSaved(true, null), false);
  assert.equal(showTimeSaved(true, undefined), false);
  assert.equal(showTimeSaved(true, stat), true);
});

test("the tooltip lists every assumption", () => {
  assert.deepEqual(assumptionLines(assumptions), [
    "Choosing each dinner: 10 min per meal",
    "Writing the week's grocery list: 15 min per plan",
    "Checking prices at your store: 5 min per plan, only when Thyme priced it",
  ]);
});

test("month total", () => {
  const totals = { month: "2030-03", sessions: 3, meals_planned: 12, minutes_planned: 9, minutes_saved: 120, assumptions };
  assert.equal(monthLine(totals), "Time saved this month: about 120 min across 3 plans");
  assert.equal(monthLine({ ...totals, sessions: 1 }), "Time saved this month: about 120 min across 1 plan");
  assert.equal(monthLine({ ...totals, sessions: 0 }), null);
  assert.equal(monthLine(null), null);
});

test("minutes and local dates", () => {
  assert.equal(minutesLabel(2.4), "2 min");
  assert.equal(minutesLabel(0), "1 min");
  assert.equal(localDate(new Date(2030, 2, 5, 23, 59)), "2030-03-05");
  assert.equal(localMonth(new Date(2030, 0, 1)), "2030-01");
});
