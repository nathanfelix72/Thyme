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
import { draftKey, draftWeeks, parseDraft, writeDraft } from "./planDraft.ts";
import type { Draft, Run } from "./planDraft.ts";
import {
  addDays, addedLine, cellsFromPrompt, chatHistory, customSettings, defaultAims, defaultCells, dinnerDates, firstReminder, isoDate, joinNames,
  parseDate, parsePrompt, passedNights, planFrom, replyNote, stripMeals, sundayOf, swapMessage, unpickedCount, wantsNextWeek, PLAIN_REQUEST,
} from "./planView.ts";
import type { AimId, Cell, MealPlan, PlanSettings, PlannedMeal, WeekOverview } from "./planView.ts";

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
  const [prompt, setPrompt] = useState("");
  const [custom, setCustom] = useState(false);
  const [cells, setCells] = useState<Record<string, Cell> | null>(null);
  const [servings, setServings] = useState<number | null>(null);
  const [budget, setBudget] = useState<string | null>(null);
  const [maxMinutes, setMaxMinutes] = useState("");
  const [leftovers, setLeftovers] = useState(true);
  const [aims, setAims] = useState<AimId[] | null>(null);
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
  const weeklyBudget = week?.defaults.weekly_budget ?? null;
  const calendarOn = week?.calendar_connected ?? false;
  // What's shown in Customize: the person's edits, else the calendar-based defaults.
  const shownCells = cells ?? defaultCells(days);
  const shownServings = servings ?? week?.defaults.household ?? 4;
  const shownBudget = budget ?? (weeklyBudget ? String(Math.round(weeklyBudget)) : "");
  const shownAims = aims ?? defaultAims({ calendar: calendarOn, budget: weeklyBudget });
  const titles = useMemo(() => new Map(recipes.map((r) => [r.title.toLowerCase(), r.recipe_id])), [recipes]);
  const unpicked = custom ? unpickedCount(shownCells, new Set(titles.keys())) : 0;

  function reset() {
    setFailure(null);
    setDone(null);
    setOverGuard(false);
  }

  /** Plan my week. */
  async function plan() {
    if (working.has(key) || !days.length) return;
    let busyKey = key;
    setWorking(busyKey, "planning");
    reset();
    const startedAt = Date.now();
    try {
      const typed = parsePrompt(prompt);
      let first = start;
      let nights = days;
      // "next week" while this week is on screen: move the strip along and plan that one.
      if (!custom && wantsNextWeek(prompt) && start === isoDate(sundayOf(new Date()))) {
        first = addDays(start, 7);
        const r = await getWeek(first, timezone);
        if (!r.ok) return setFailure(r.text);
        nights = r.body.days;
        setWorking(busyKey, null);
        busyKey = draftKey(user, first);
        setWorking(busyKey, "planning");
        showWeek(parseDate(first));
      }
      const chosen: PlanSettings | null = custom
        ? customSettings({ start: first, cells: shownCells, servings: shownServings, budget: shownBudget, maxMinutes, leftovers, aims: shownAims, recipeIds: titles })
        : null;
      const dates = chosen ? chosen.dates : dinnerDates(cellsFromPrompt(nights, typed), first);
      const passed = custom ? [] : passedNights(nights, typed);
      if (!dates.length) {
        return setFailure(passed.length
          ? `${joinNames(passed)} ${passed.length === 1 ? "has" : "have"} already passed. Move to next week, or name other days.`
          : "There's no dinner to plan. Pick at least one night.");
      }
      const settings: PlanSettings = chosen
        ?? { dates, ...(typed.servings ? { servings: typed.servings } : {}), ...(typed.budget ? { budget: typed.budget } : {}) };
      const message = prompt.trim() || PLAIN_REQUEST;
      const said = prompt.trim() || `Plan ${dates.length} dinner${dates.length === 1 ? "" : "s"}.`;
      const fresh: Draft = {
        run: { said, plan: null, turns: [], settings, note: null, startedAt },
        planId: crypto.randomUUID(), scheduled: [], posted: [], locked: false,
      };
      saveDraft(busyKey, fresh);
      const r = await sendChat(message, timezone, [], settings);
      const found = r.ok ? planFrom(r.body) : null;
      if (!r.ok || !found) {
        saveDraft(busyKey, null);
        return setFailure(r.ok ? r.body.message : r.text);
      }
      const skipped = passed.length ? `${joinNames(passed)} ${passed.length === 1 ? "has" : "have"} passed, so I planned the rest.` : null;
      saveDraft(busyKey, {
        ...fresh,
        run: {
          ...fresh.run, plan: found, note: [skipped, replyNote(r.body)].filter(Boolean).join(" ") || null,
          turns: [{ role: "user", content: message }, { role: "assistant", content: r.body.message }],
        },
      });
    } finally {
      setWorking(busyKey, null);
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
    setPrompt("");
  }

  const draftCount = () => draftWeeks(window.localStorage, user, isoDate(new Date())).length;

  /** After "Clear upcoming plans": drop every unfinished draft and read the calendar again. */
  function cleared() {
    for (const week of draftWeeks(window.localStorage, user, isoDate(new Date()))) saveDraft(draftKey(user, week), null);
    startOver();
    setRefresh((n) => n + 1);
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
      const stat = await logSession(current, held.planId, held.run.startedAt);
      await settleLeftovers(current, held.planId);
      const line = [addedLine(result.nights.length, firstReminder(pending.flatMap(eventsFor))), noEventLine(current.meals)].filter(Boolean).join(" ");
      setDone({ week: start, draft: { ...latest, scheduled: result.nights, posted: result.posted }, added: { line, stat } });
      saveDraft(key, null);
    } finally {
      setWorking(key, null);
      setRefresh((n) => n + 1); // the week strip reads the calendar again
    }
  }

  /** Meals for the week strip: dashed while a draft, solid once on the calendar. */
  const planned = useMemo(() => stripMeals(run?.plan ?? null, scheduled, days), [run, scheduled, days]);

  return {
    timezone, start, week, recipes, days,
    prompt, setPrompt, custom, setCustom,
    cells: shownCells, setCells, servings: shownServings, setServings, budget: shownBudget, setBudget,
    maxMinutes, setMaxMinutes, leftovers, setLeftovers, aims: shownAims, setAims, unpicked,
    run, failure, planning, adding, added, locked, scheduled, failedEvents, overGuard, setOverGuard, planned,
    plan, revise, swap, cheaper, startOver, addToCalendar, draftCount, cleared, budgetWeek,
  };
}
