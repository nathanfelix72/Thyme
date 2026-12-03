import assert from "node:assert/strict";
import { test } from "node:test";

import { moveSundayDrafts, draftKey, draftWeeks, parseDraft, writeDraft } from "../src/modules/plan/planDraft.ts";
import type { Draft, DraftStore } from "../src/modules/plan/planDraft.ts";

function memory(): DraftStore {
  const map = new Map<string, string>();
  return {
    getItem: (k) => map.get(k) ?? null, setItem: (k, v) => void map.set(k, v), removeItem: (k) => void map.delete(k),
    key: (i) => [...map.keys()][i] ?? null, get length() { return map.size; },
  };
}

const draft = (dates: string[], over: Partial<Draft> = {}): Draft => ({
  run: {
    said: "Dinners please", note: "Swapped Monday.", startedAt: 1, settings: { dates },
    plan: { timezone: "America/Boise", buffer_minutes: 15, planned_meals: 1, meals: [{ date: dates[0], status: "proposed", meal_name: "Tacos" }] },
    turns: [{ role: "user", content: "Dinners please" }, { role: "assistant", content: "I found 1 meal." }],
  },
  planId: "p1", scheduled: [], posted: ["cooking|x|Tacos"], locked: true, ...over,
});

test("a draft comes back whole: the plan, the conversation and what was already added", () => {
  const store = memory();
  const key = draftKey("u1", "2030-03-03");
  const saved = draft(["2030-03-04", "2030-03-05"]);
  writeDraft(store, key, saved);
  assert.deepEqual(parseDraft(store.getItem(key), "2030-03-05"), saved);
  writeDraft(store, key, null);  // Start over, or added to the calendar
  assert.equal(parseDraft(store.getItem(key), "2030-03-01"), null);
});

test("a draft whose nights have all gone by, or that is unreadable, is ignored", () => {
  assert.equal(parseDraft(JSON.stringify(draft(["2030-03-04"])), "2030-03-05"), null);
  assert.equal(parseDraft("{not json", "2030-03-01"), null);
  assert.equal(parseDraft('{"run":{}}', "2030-03-01"), null);
});

test("the weeks with a plan waiting are per account, soonest first", () => {
  const store = memory();
  writeDraft(store, draftKey("u1", "2030-03-10"), draft(["2030-03-11"]));
  writeDraft(store, draftKey("u1", "2030-03-03"), draft(["2030-03-04"]));
  writeDraft(store, draftKey("u2", "2030-03-17"), draft(["2030-03-18"]));
  assert.deepEqual(draftWeeks(store, "u1", "2030-03-01"), ["2030-03-03", "2030-03-10"]);
  assert.deepEqual(draftWeeks(store, "u1", "2030-03-06"), ["2030-03-10"]);
  // a first plan still being made counts only while it really is
  const pending = draft(["2030-03-25"]);
  pending.run.plan = null;
  writeDraft(store, draftKey("u1", "2030-03-24"), pending);
  assert.deepEqual(draftWeeks(store, "u1", "2030-03-12"), []);
  assert.deepEqual(draftWeeks(store, "u1", "2030-03-12", (k) => k === draftKey("u1", "2030-03-24")), ["2030-03-24"]);
});

test("a draft saved under an old Sunday week moves to the Monday after", () => {
  const held = new Map([[draftKey("u", "2030-03-03"), "a"], [draftKey("u", "2030-03-11"), "b"], [draftKey("other", "2030-03-03"), "c"]]);
  const store = {
    get length() { return held.size; }, key: (i: number) => [...held.keys()][i] ?? null, getItem: (k: string) => held.get(k) ?? null,
    setItem: (k: string, v: string) => void held.set(k, v), removeItem: (k: string) => void held.delete(k),
  };
  moveSundayDrafts(store, "u");
  assert.deepEqual([held.get(draftKey("u", "2030-03-04")), held.has(draftKey("u", "2030-03-03")), held.get(draftKey("u", "2030-03-11")), held.get(draftKey("other", "2030-03-03"))], ["a", false, "b", "c"]);
});
