// The Plan page's flow: prompt (or Customize) -> the conversational planner (/api/calendar/chat) -> changes sent
// back with the conversation -> "Add to calendar" (cooking and prep events, pantry leftovers, time saved).
import { useEffect, useMemo, useRef, useState } from "react";
import { apiFetch } from "../../lib/api";
import { overBudgetNotice } from "../budget/budgetView";
import { localDate } from "../budget/timeSaved";
import type { TimeSavedStat } from "../budget/timeSaved";
import { eventKey, eventRequest, eventsFor, isPlanned, isPostable, leftoverActions } from "../calendar/busyDays";
import { getWeek, listRecipes, sendChat, warmUp } from "./planApi";
import type { PlanRecipe } from "./planApi";
import {
  addDays, addedLine, cellsFromPrompt, chatHistory, customSettings, defaultAims, defaultCells, dinnerDates, firstReminder, isoDate, joinNames,
  parsePrompt, passedNights, planFrom, replyNote, stripMeals, sundayOf, swapMessage, unpickedCount, wantsNextWeek, PLAIN_REQUEST,
} from "./planView.ts";
import type { AimId, Cell, ChatTurn, MealPlan, PlanSettings, PlannedMeal, WeekOverview } from "./planView.ts";

export type Run = {
  /** The words shown in the person's bubble. */
  said: string;
  /** null until the first plan arrives. */
  plan: MealPlan | null;
  turns: ChatTurn[];
  settings: PlanSettings;
  /** Thyme's words about the last change. */
  note: string | null;
  startedAt: number;
};

export type Added = { line: string; stat: TimeSavedStat | null };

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
  const [run, setRun] = useState<Run | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [planning, setPlanning] = useState(false);
  const [adding, setAdding] = useState(false);
  /** Dates whose events were created. Once adding starts the draft is locked: a lost reply may still mean an event exists. */
  const [scheduled, setScheduled] = useState<Set<string>>(new Set());
  const [locked, setLocked] = useState(false);
  const [added, setAdded] = useState<Added | null>(null);
  const [overGuard, setOverGuard] = useState(false);
  const planId = useRef(crypto.randomUUID());
  const posted = useRef<Set<string>>(new Set());
  const settled = useRef(false);
  const sending = useRef(false);

  // The week strip: each evening's free time and the saved defaults.
  useEffect(() => {
    let live = true;
    void getWeek(start, timezone).then((r) => {
      if (live && r.ok) setLoaded({ start, week: r.body });
    });
    return () => {
      live = false;
    };
  }, [start, timezone]);
  useEffect(() => {
    void listRecipes().then(setRecipes);
    warmUp();
  }, []);

  const week = loaded?.week ?? null;
  const days = loaded?.start === start ? loaded.week.days : [];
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
    setScheduled(new Set());
    setLocked(false);
    setAdded(null);
    setOverGuard(false);
    posted.current = new Set();
    settled.current = false;
    planId.current = crypto.randomUUID();
  }

  /** Plan my week. */
  async function plan() {
    if (sending.current || !days.length) return;
    sending.current = true;
    setPlanning(true);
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
        const d = new Date(weekStart);
        d.setDate(d.getDate() + 7);
        showWeek(d);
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
      setRun({ said, plan: null, turns: [], settings, note: null, startedAt });
      const r = await sendChat(message, timezone, [], settings);
      const found = r.ok ? planFrom(r.body) : null;
      if (!r.ok || !found) {
        setRun(null);
        return setFailure(r.ok ? r.body.message : r.text);
      }
      const skipped = passed.length ? `${joinNames(passed)} ${passed.length === 1 ? "has" : "have"} passed, so I planned the rest.` : null;
      setRun({
        said, plan: found, settings, startedAt, note: [skipped, replyNote(r.body)].filter(Boolean).join(" ") || null,
        turns: [{ role: "user", content: message }, { role: "assistant", content: r.body.message }],
      });
    } finally {
      sending.current = false;
      setPlanning(false);
    }
  }

  /** Send a change (Swap, Make it cheaper, a busy-night choice, "Change something") with the conversation so far. */
  async function revise(message: string): Promise<boolean> {
    if (!run?.plan || sending.current || locked) return false;
    sending.current = true;
    setPlanning(true);
    setFailure(null);
    setOverGuard(false);
    try {
      const r = await sendChat(message, timezone, chatHistory(run.turns, run.plan), run.settings);
      if (!r.ok) {
        setFailure(r.text);
        return false;
      }
      setRun({
        ...run, plan: planFrom(r.body) ?? run.plan, note: replyNote(r.body),
        turns: [...run.turns, { role: "user", content: message }, { role: "assistant", content: r.body.message }],
      });
      return true;
    } finally {
      sending.current = false;
      setPlanning(false);
    }
  }

  const swap = (meal: PlannedMeal) => revise(swapMessage(meal));
  const cheaper = () => revise("Make it cheaper");

  function startOver() {
    reset();
    setRun(null);
    setPrompt("");
  }

  /** The plan is on the calendar: leftovers nights use up their pantry item; recipes that make extra add leftovers. */
  async function settleLeftovers(current: MealPlan) {
    if (settled.current) return;
    settled.current = true;
    const { use, expect } = leftoverActions(current);
    try {
      for (const id of use) await apiFetch(`/api/pantry/leftovers/${encodeURIComponent(id)}/use`, { method: "POST", body: JSON.stringify({}) });
      for (const item of expect) await apiFetch("/api/pantry/leftovers/expected", { method: "POST", body: JSON.stringify(item) });
    } catch {
      /* the pantry is a nicety; the meals are already scheduled */
    }
  }

  async function logSession(current: MealPlan, startedAt: number): Promise<TimeSavedStat | null> {
    try {
      const res = await apiFetch("/api/budget/planning-sessions", {
        method: "POST",
        body: JSON.stringify({
          client_id: planId.current,
          meals_planned: Math.max(1, current.meals.filter(isPlanned).length),
          seconds_taken: Math.max(0, (Date.now() - startedAt) / 1000),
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

  /** Put the plan on the calendar. Over budget, ask first. A failed night can be retried without repeating events. */
  async function addToCalendar(skipGuard = false) {
    const current = run?.plan;
    if (!run || !current || adding || added || sending.current) return;
    if (overBudgetNotice(current.budget) && !skipGuard) {
      setOverGuard(true);
      return;
    }
    setOverGuard(false);
    setAdding(true);
    setLocked(true);
    setFailure(null);
    const done = new Set(scheduled);
    let problem: string | null = null;
    const pending = current.meals.filter(isPostable);
    try {
      for (const meal of pending) {
        if (done.has(meal.date)) continue;
        try {
          for (const event of eventsFor(meal)) {
            const key = eventKey(event);
            if (posted.current.has(key)) continue;
            const res = await apiFetch(`/api/calendar/cooking-events?timezone_name=${encodeURIComponent(current.timezone)}`, {
              method: "POST",
              body: JSON.stringify(eventRequest(event, {
                description: meal.source_url ? `Recipe: ${meal.source_url}` : `Prepare ${event.meal_name}.`,
                buffer_minutes: current.buffer_minutes,
              })),
            });
            const data = await res.json().catch(() => null);
            if (!res.ok || !data?.success) throw new Error(typeof data?.detail === "string" ? data.detail : "Could not confirm scheduling. Check your calendar before retrying.");
            posted.current.add(key);
          }
          done.add(meal.date);
          setScheduled(new Set(done));
        } catch (err) {
          problem = err instanceof Error ? err.message : "Could not add everything to your calendar.";
        }
      }
    } finally {
      setAdding(false);
    }
    if (problem) {
      setFailure(`${done.size} of ${pending.length} nights were added. ${problem}`);
      return;
    }
    const stat = await logSession(current, run.startedAt);
    await settleLeftovers(current);
    setAdded({ line: addedLine(done.size, firstReminder(pending.flatMap(eventsFor))), stat });
  }

  /** Meals for the week strip: dashed while a draft, solid once on the calendar. */
  const planned = useMemo(() => stripMeals(run?.plan ?? null, scheduled), [run, scheduled]);

  return {
    timezone, start, week, recipes, days,
    prompt, setPrompt, custom, setCustom,
    cells: shownCells, setCells, servings: shownServings, setServings, budget: shownBudget, setBudget,
    maxMinutes, setMaxMinutes, leftovers, setLeftovers, aims: shownAims, setAims, unpicked,
    run, failure, planning, adding, added, locked, scheduled, overGuard, setOverGuard, planned,
    plan, revise, swap, cheaper, startOver, addToCalendar,
  };
}
