import assert from "node:assert/strict";
import { test } from "node:test";

import { CONTEXT_CHARS, CONTEXT_TURNS, SUGGESTIONS, chatHistory, clearOldFindChats, firstName, greeting, leftoversStrip, openNights, thisWeek, useByDay, weekStart } from "../src/modules/explore/exploreView.ts";
import type { PantryEntry } from "../src/modules/explore/exploreView.ts";

test("greeting uses the first name when there is one", () => {
  assert.equal(greeting("McKenna Brown"), "What sounds good tonight, McKenna?");
  assert.equal(greeting("  Sam  "), "What sounds good tonight, Sam?");
  assert.equal(greeting(""), "What sounds good tonight?");
  assert.equal(greeting(null), "What sounds good tonight?");
  assert.equal(firstName(undefined), null);
});

test("weeks start on Monday, like the Plan and Budget pages", () => {
  assert.equal(weekStart(new Date(2030, 2, 6)), "2030-03-04");  // Wednesday
  assert.equal(weekStart(new Date(2030, 2, 4)), "2030-03-04");  // Monday itself
  assert.equal(weekStart(new Date(2030, 2, 10)), "2030-03-04");  // Sunday ends the week
  assert.equal(weekStart(new Date(2030, 0, 1)), "2029-12-31");  // across a year
});

const week = (n: number, budget?: object | null) => ({ events: Array.from({ length: n }, () => ({})), budget });

test("the This week card: dinners, spend of budget, and the bar", () => {
  assert.deepEqual(thisWeek(week(3, { status: "ok", budget: 120, estimated_total: 86 })), { kind: "planned", dinners: 3, label: "3 dinners planned · $86 of $120", spent: 86, budget: 120, percent: 72 });
  assert.equal(thisWeek(week(1, { status: "ok", budget: 120, estimated_total: 86.5 })).kind === "planned" && (thisWeek(week(1, { status: "ok", budget: 120, estimated_total: 86.5 })) as { label: string }).label, "1 dinner planned · $86.50 of $120");
  const over = thisWeek(week(5, { status: "ok", budget: 100, estimated_total: 140 }));
  assert.equal(over.kind === "planned" && over.percent, 100);  // the bar never overflows
});

test("no budget: just the count and no bar; no prices: the same", () => {
  assert.deepEqual(thisWeek(week(4, { status: "ok", budget: null, estimated_total: 50 })), { kind: "planned", dinners: 4, label: "4 dinners planned", spent: null, budget: null, percent: null });
  assert.deepEqual(thisWeek(week(2, { status: "unavailable", budget: 100, estimated_total: null })), { kind: "planned", dinners: 2, label: "2 dinners planned", spent: null, budget: null, percent: null });
  assert.deepEqual(thisWeek(week(2, null)), { kind: "planned", dinners: 2, label: "2 dinners planned", spent: null, budget: null, percent: null });
});

test("nothing planned (or nothing loaded) asks you to start the plan", () => {
  assert.deepEqual(thisWeek(week(0, { status: "ok", budget: 100, estimated_total: 0 })), { kind: "empty" });
  assert.deepEqual(thisWeek(null), { kind: "empty" });
  assert.deepEqual(thisWeek({ events: [] }), { kind: "empty" });
});

const left = (over: Partial<PantryEntry>): PantryEntry => ({ id: "x", name: "Leftover Soup", kind: "leftover", servings: 4, use_by: "2030-03-08", ...over });
const TODAY = "2030-03-05";

test("leftovers: still good, soonest first, two shown and the rest counted", () => {
  const items: PantryEntry[] = [
    left({ id: "c", name: "Leftover Chili", use_by: "2030-03-09" }),
    left({ id: "a", name: "Leftover Zuppa Toscana", use_by: "2030-03-06", servings: 3 }),
    left({ id: "b", name: "Leftover Pasta", use_by: "2030-03-08" }),
    left({ id: "old", name: "Leftover Old", use_by: "2030-03-02", expired: true }),
    left({ id: "soon", name: "Leftover Later", use_by: "2030-03-12", expected: true }),
    { id: "rice", name: "Rice", kind: null },
  ];
  const strip = leftoversStrip(items, TODAY);
  assert.deepEqual(strip.shown.map((s) => s.id), ["a", "b"]);
  assert.equal(strip.shown[0].text, "Leftover Zuppa Toscana · 3 servings · use by tomorrow");
  assert.equal(strip.shown[1].text, "Leftover Pasta · 4 servings · use by Fri");
  assert.deepEqual([strip.shown[0].soon, strip.shown[1].soon, strip.shown[0].detail], [true, false, "3 servings · use by tomorrow"]);
  assert.equal(strip.more, 1);
});

test("leftovers: nothing to show hides the strip", () => {
  assert.deepEqual(leftoversStrip([], TODAY), { shown: [], more: 0 });
  assert.deepEqual(leftoversStrip([left({ expired: true }), { id: "r", name: "Rice" }], TODAY), { shown: [], more: 0 });
  assert.equal(leftoversStrip([left({ use_by: "2030-03-04" })], TODAY).shown.length, 0);  // past its date even if not flagged
  assert.equal(leftoversStrip([left({ servings: 1, use_by: TODAY })], TODAY).shown[0].text, "Leftover Soup · 1 serving · use by today");
});

test("use-by wording", () => {
  assert.equal(useByDay("2030-03-05", TODAY), "today");
  assert.equal(useByDay("2030-03-06", TODAY), "tomorrow");
  assert.equal(useByDay("2030-03-09", TODAY), "Sat");
});

test("the chat sends the same context the Find chat did: the last 12 turns, each cut at 12,000 characters", () => {
  const turns = Array.from({ length: 15 }, (_, i) => ({ role: (i % 2 ? "assistant" : "user") as "user" | "assistant", text: `turn ${i}` }));
  const sent = chatHistory(turns);
  assert.equal(CONTEXT_TURNS, 12);
  assert.equal(sent.length, 12);
  assert.deepEqual(sent[0], { role: "assistant", content: "turn 3" });
  assert.deepEqual(sent.at(-1), { role: "user", content: "turn 14" });
  assert.equal(chatHistory([{ role: "user", text: "x".repeat(CONTEXT_CHARS + 50) }])[0].content.length, CONTEXT_CHARS);
  assert.deepEqual(chatHistory([]), []);
});

test("old saved chats are cleared for every user, and nothing else is touched", () => {
  const data = new Map<string, string>([
    ["thyme.find.conversations.user-1", "[]"], ["thyme.find.conversations.local", "[]"], ["thyme-sidebar-collapsed", "1"], ["thyme.setup", "{}"],
  ]);
  const fake = {
    get length() { return data.size; },
    key: (i: number) => [...data.keys()][i] ?? null,
    removeItem: (k: string) => { data.delete(k); },
  };
  assert.equal(clearOldFindChats(fake), 2);
  assert.deepEqual([...data.keys()], ["thyme-sidebar-collapsed", "thyme.setup"]);
  assert.equal(clearOldFindChats(fake), 0);
});

test("the suggestion chips", () => {
  assert.deepEqual([...SUGGESTIONS], ["Use up my leftovers", "Meatless dinner", "Something cozy", "Kid friendly"]);
});

test("open nights: today to Sunday without a dinner; lunches don't fill a night", () => {
  const events = [{ date: "2030-03-04" }, { date: "2030-03-06" }, { date: "2030-03-07", extra: "lunch" }];
  assert.equal(openNights(events, "2030-03-05"), 5);  // Tue, Thu, Fri, Sat, Sun
  assert.equal(openNights(events, "2030-03-10"), 1);  // Sunday itself
});
