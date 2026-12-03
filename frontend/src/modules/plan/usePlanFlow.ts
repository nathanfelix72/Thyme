// The Plan page's flow: prompt (or Customize) -> the conversational planner (/api/calendar/chat) -> changes sent
// back with the conversation -> "Add to calendar" (cooking and prep events, pantry leftovers, time saved).
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { overBudgetNotice } from "../budget/budgetView";
import { localDate } from "../budget/timeSaved";
import type { TimeSavedStat } from "../budget/timeSaved";
import { eventRequest, eventsFor, isPlanned, isPostable, leftoverActions } from "../calendar/busyDays";
import { addEvents, noEventLine } from "./addEvents.ts";
import { getBudgetWeek, getWeek, listRecipes, sendChat, warmUp } from "./planApi";
import type { BudgetWeek } from "./weekView.ts";
import type { PlanRecipe } from "./planApi";
import { draftKey, draftWeeks, moveSundayDrafts, parseDraft, writeDraft } from "./planDraft.ts";
import type { Draft, Run } from "./planDraft.ts";
import { addedLine, chatHistory, extraMeals, firstReminder, isoDate, parseDate, planFrom, replyNote, swapMessage } from "./planView.ts";
import type { MealPlan, PlanSettings, PlannedMeal, WeekOverview } from "./planView.ts";

export type { Run };

export type Added = { line: string; stat: TimeSavedStat | null };

// What's being worked on, outside the component: a request still running when you leave the page keeps going,
// saves its answer to the draft, and shows as running if you come back before it finishes.
const working = new Map<string, "planning" | "adding">();
const CHANGED = "thyme:plan-draft";

function subscribe(onChange: () => void): () => void {
  window.addEventListener(CHANGED, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(CHANGED, onChange);
    window.removeEventListener("storage", onChange);
  };
}

function setWorking(key: string, what: "planning" | "adding" | null) {
  if (what) working.set(key, what);
  else working.delete(key);
  window.dispatchEvent(new Event(CHANGED));
}

function saveDraft(key: string, draft: Draft | null) {
  writeDraft(window.localStorage, key, draft);
  window.dispatchEvent(new Event(CHANGED));
}

const readDraft = (key: string): Draft | null => parseDraft(window.localStorage.getItem(key), isoDate(new Date()));

/** Plans whose pantry leftovers have been settled, so it happens once. */
const settledPlans = new Set<string>();

export function usePlanFlow(weekStart: Date, showWeek: (start: Date) => void) {
  const timezone = useMemo(() => Intl.DateTimeFormat().resolvedOptions().timeZone, []);
  const start = isoDate(weekStart);
  const [loaded, setLoaded] = useState<{ start: string; week: WeekOverview } | null>(null);
  const [recipes, setRecipes] = useState<PlanRecipe[]>([]);
  const [failure, setFailure] = useState<string | null>(null);
  /** The plan just added, still on screen (its draft is gone: the calendar has it now). */
  const [done, setDone] = useState<{ week: string; draft: Draft; added: Added } | null>(null);
  const [overGuard, setOverGuard] = useState(false);
  const [refresh, setRefresh] = useState(0);

  const { userId } = useAuth();
  const user = userId ?? "local";
  const key = draftKey(user, start);
  const raw = useSyncExternalStore(subscribe, () => window.localStorage.getItem(key));
  const activity = useSyncExternalStore(subscribe, () => working.get(key) ?? "");
  const [today] = useState(() => isoDate(new Date()));
  const saved = useMemo(() => parseDraft(raw, today), [raw, today]);
  // A first plan that never arrived (the app was reloaded meanwhile) isn't worth showing.
  const draft = saved && (saved.run.plan || activity === "planning") ? saved : null;
  const finished = done && done.week === start && !draft ? done : null;
  const shown = draft ?? finished?.draft ?? null;
  const run = shown?.run ?? null;
  const scheduled = useMemo(() => new Set(shown?.scheduled ?? []), [shown]);
  const locked = shown?.locked ?? false;
  const added = finished?.added ?? null;
  const planning = activity === "planning";
  const adding = activity === "adding";
  const failedEvents = adding ? [] : shown?.failed ?? [];

  // The week strip: each evening's free time and the saved defaults.
  useEffect(() => {
    let live = true;
    void getWeek(start, timezone).then((r) => {
      if (live && r.ok) setLoaded({ start, week: r.body });
    });
    return () => {
      live = false;
    };
  }, [start, timezone, refresh]);
  useEffect(() => {
    void listRecipes().then(setRecipes);
    if (!working.size) warmUp(); // never queue one behind a plan that is being made
  }, []);

  // Coming back to the page: if the plan in progress is for another week, show that week.
  const lookedFor = useRef<string | null>(null);
  useEffect(() => {
    if (!userId || lookedFor.current === userId) return;
    lookedFor.current = userId;
    moveSundayDrafts(window.localStorage, userId);
    window.dispatchEvent(new Event(CHANGED));
    const weeks = draftWeeks(window.localStorage, userId, isoDate(new Date()), (k) => working.has(k));
    if (weeks.length && !weeks.includes(start)) showWeek(parseDate(weeks[0]));
  }, [userId, start, showWeek]);

  // What's on the calendar this week, priced (the same figures as the Budget page).
  const [priced, setPriced] = useState<{ start: string; week: BudgetWeek } | null>(null);
  useEffect(() => {
    let live = true;
    void getBudgetWeek(start, timezone).then((r) => {
      if (live && r.ok) setPriced({ start, week: r.body });
    });
    return () => {
      live = false;
    };
  }, [start, timezone, refresh]);
  const budgetWeek = priced?.start === start ? priced.week : null;

  const week = loaded?.week ?? null;
  const days = useMemo(() => (loaded?.start === start ? loaded.week.days : []), [loaded, start]);
  function reset() {
    setFailure(null);
    setDone(null);
    setOverGuard(false);
  }

  /** Plan my week, with what the popup collected. Replaces any draft; nights with meals aren't in `settings`. */
  async function planWith(settings: PlanSettings, message: string, said: string) {
    if (working.has(key)) return;
    setWorking(key, "planning");
    reset();
    try {
      const fresh: Draft = {
        run: { said, plan: null, turns: [], settings, note: null, startedAt: Date.now() },
        planId: crypto.randomUUID(), scheduled: [], posted: [], locked: false,
      };
      saveDraft(key, fresh);
      const r = await sendChat(message, timezone, [], settings);
      const found = r.ok ? planFrom(r.body) : null;
      if (!r.ok || !found) {
        saveDraft(key, null);
        return setFailure(r.ok ? r.body.message : r.text);
      }
      saveDraft(key, {
        ...fresh,
        run: { ...fresh.run, plan: found, note: replyNote(r.body), turns: [{ role: "user", content: message }, { role: "assistant", content: r.body.message }] },
      });
    } finally {
      setWorking(key, null);
    }
  }

  /** Send a change (Swap, Make it cheaper, a busy-night choice, "Change something") with the conversation so far. */
  async function revise(message: string): Promise<boolean> {
    const current = readDraft(key);
    if (!current?.run.plan || working.has(key) || current.locked) return false;
    setWorking(key, "planning");
    setFailure(null);
    setOverGuard(false);
    try {
      const r = await sendChat(message, timezone, chatHistory(current.run.turns, current.run.plan), current.run.settings);
      if (!r.ok) {
        setFailure(r.text);
        return false;
      }
      saveDraft(key, {
        ...current,
        run: {
          ...current.run, plan: planFrom(r.body) ?? current.run.plan, note: replyNote(r.body),
          turns: [...current.run.turns, { role: "user", content: message }, { role: "assistant", content: r.body.message }],
        },
      });
      return true;
    } finally {
      setWorking(key, null);
    }
  }

  const swap = (meal: PlannedMeal) => revise(swapMessage(meal));
  const cheaper = () => revise("Make it cheaper");

  function startOver() {
    reset();
    saveDraft(key, null);
  }

  const reread = () => setRefresh((n) => n + 1);

  /** "Mark as eating out" / "Undo": kept by Thyme for that date. */
  async function markEatingOut(date: string, eatingOut: boolean) {
    const res = await apiFetch("/api/plan/eating-out", { method: "POST", body: JSON.stringify({ date, eating_out: eatingOut }) }).catch(() => null);
    if (!res?.ok) setFailure("Couldn't save that. Try again.");
    reread();
  }

  /** The plan is on the calendar: leftovers nights use up their pantry item; recipes that make extra add leftovers. */
  async function settleLeftovers(current: MealPlan, planId: string) {
    if (settledPlans.has(planId)) return;
    settledPlans.add(planId);
    const { use, expect } = leftoverActions(current);
    try {
      for (const id of use) await apiFetch(`/api/pantry/leftovers/${encodeURIComponent(id)}/use`, { method: "POST", body: JSON.stringify({}) });
      for (const item of expect) await apiFetch("/api/pantry/leftovers/expected", { method: "POST", body: JSON.stringify(item) });
    } catch {
      /* the pantry is a nicety; the meals are already scheduled */
    }
  }

  async function logSession(current: MealPlan, planId: string, startedAt: number): Promise<TimeSavedStat | null> {
    try {
      const res = await apiFetch("/api/budget/planning-sessions", {
        method: "POST",
        body: JSON.stringify({
          client_id: planId,
          meals_planned: Math.max(1, current.meals.filter(isPlanned).length),
          // a draft can be picked up again days later; the log takes at most a day
          seconds_taken: Math.min(86399, Math.max(0, (Date.now() - startedAt) / 1000)),
          first_meal_date: current.meals.filter(isPlanned).map((m) => m.date).sort()[0] ?? start,
          approved_on: localDate(),
          priced: current.budget?.status === "ok",
        }),
      });
      return res.ok ? ((await res.json()) as TimeSavedStat) : null;
    } catch {
      return null; // the stat is a nicety; the meals are on the calendar
    }
  }

  /** Put the plan on the calendar. Over budget, ask first. What fails is named and can be tried again. */
  async function addToCalendar(skipGuard = false) {
    const held = readDraft(key);
    const current = held?.run.plan;
    if (!held || !current || working.has(key)) return;
    if (overBudgetNotice(current.budget) && !skipGuard) {
      setOverGuard(true);
      return;
    }
    setOverGuard(false);
    setFailure(null);
    setWorking(key, "adding");
    let latest: Draft = { ...held, locked: true, failed: [] };
    const keep = (changes: Partial<Draft>) => saveDraft(key, (latest = { ...latest, ...changes }));
    keep({});
    const pending = current.meals.filter(isPostable);
    try {
      const result = await addEvents(
        pending,
        held.posted,
        async (event, meal) => {
          const res = await apiFetch(`/api/calendar/cooking-events?timezone_name=${encodeURIComponent(current.timezone)}`, {
            method: "POST",
            body: JSON.stringify(eventRequest(event, {
              description: meal.source_url ? `Recipe: ${meal.source_url}` : `Prepare ${event.meal_name}.`,
              buffer_minutes: current.buffer_minutes,
            })),
          });
          const data = await res.json().catch(() => null);
          if (res.ok && data?.success) return null;
          return typeof data?.detail === "string" ? data.detail : "Could not confirm it. Check your calendar before retrying.";
        },
        ({ nights, posted }) => keep({ scheduled: nights, posted }),
      );
      if (result.failed.length) {
        keep({ scheduled: result.nights, posted: result.posted, failed: result.failed });
        return;
      }
      const extra = extraMeals(current);
      if (extra.length) {
        const res = await apiFetch("/api/plan/extras", { method: "POST", body: JSON.stringify({ items: extra }) }).catch(() => null);
        if (!res?.ok) {
          setFailure("Your calendar is updated, but the lunches and no-cook dinners couldn't be saved. Try again.");
          return;
        }
      }
      const stat = await logSession(current, held.planId, held.run.startedAt);
      await settleLeftovers(current, held.planId);
      const lunchCount = current.lunches?.length ?? 0;
      const line = [
        addedLine(result.nights.length, firstReminder(pending.flatMap(eventsFor))),
        noEventLine(current.meals),
        lunchCount ? `${lunchCount} lunch${lunchCount === 1 ? "" : "es"} saved to your week.` : null,
      ].filter(Boolean).join(" ");
      setDone({ week: start, draft: { ...latest, scheduled: result.nights, posted: result.posted }, added: { line, stat } });
      saveDraft(key, null);
    } finally {
      setWorking(key, null);
      setRefresh((n) => n + 1); // the week strip reads the calendar again
    }
  }

  return {
    timezone, start, week, recipes, days, budgetWeek,
    run, failure, planning, adding, added, locked, scheduled, failedEvents, overGuard, setOverGuard,
    planWith, revise, swap, cheaper, startOver, addToCalendar, reread, markEatingOut,
  };
}
