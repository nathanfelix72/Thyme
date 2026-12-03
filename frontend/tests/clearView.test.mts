import assert from "node:assert/strict";
import { test } from "node:test";

import { clearLabel, upcomingLine } from "../src/modules/plan/clearView.ts";

test("what will be cleared is spelled out", () => {
  const line = upcomingLine({ event_id: "a", title: "Cook: Tacos", start: "2030-03-04T17:30:00-07:00", date: "2030-03-04", event_type: "cooking" }, "America/Boise");
  assert.equal(line.replace(/\s/g, " "), "Mon, Mar 4, 5:30 PM: Cook: Tacos");
  assert.match(clearLabel(3, 1), /Delete these from your Google Calendar and discard 1 unfinished draft\?/);
  assert.doesNotMatch(clearLabel(3, 0), /draft/);
  assert.equal(clearLabel(0, 2), "Discard 2 unfinished drafts? Nothing is on your calendar.");
});
