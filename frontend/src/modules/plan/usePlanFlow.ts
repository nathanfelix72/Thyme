// The Plan page's flow: prompt (or Customize) -> the shop planner -> my review (budget, fit, events) -> "Add to calendar".
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiFetch } from "../../lib/api";
import { localDate } from "../budget/timeSaved";
import type { TimeSavedStat } from "../budget/timeSaved";
import { eventKey, eventRequest } from "../calendar/busyDays";
import { getOptions, getWeek, listRecipes, pollDebate, reviewPlan, reviseDebate, startDebate, startShortlist } from "./planApi";
import type { PlanRecipe } from "./planApi";
import {
  addedLine, cellsFromPrompt, cheaperMessage, defaultAims, defaultCells, fitMessage, firstReminder, parsePrompt, planError, reviewBody,
  shortlistBody, isoDate, swapMessage, unpickedCount, addDays,
} from "./planView.ts";
import type { AimId, Cell, Debate, PlanForm, Review, Row, WeekOverview } from "./planView.ts";

const POLL_MS = 2500;
const LOST_TRIES = 24; // about a minute of a server being away before giving up
const BUFFER_MINUTES = 15;

export type Failure = { text: string; expired: boolean; needsAi: boolean };

export type Run = {
  /** The words shown in the person's bubble. */
  said: string;
  debate: Debate;
  review: Review | null;
  start: string;
  servings: number;
  budget: number | null;
  aims: AimId[];
  startedAt: number;
  /** "Fitting dinners to your calendar…" while the page asks for a fix on its own. */
  note: string | null;
};

export type Added = { count: number; line: string; stat: TimeSavedStat | null; partial: string | null };

export function usePlanFlow(weekStart: Date) {
  const timezone = useMemo(() => Intl.DateTimeFormat().resolvedOptions().timeZone, []);
  const start = isoDate(weekStart);
  const [week, setWeek] = useState<WeekOverview | null>(null);
  const [recipes, setRecipes] = useState<PlanRecipe[]>([]);
  const [prompt, setPrompt] = useState("");
  const [custom, setCustom] = useState(false);
  const [cells, setCells] = useState<Record<string, Cell> | null>(null);
  const [servings, setServings] = useState<number | null>(null);
  const [budget, setBudget] = useState<string | null>(null);
  const [maxMinutes, setMaxMinutes] = useState("");
  const [leftovers, setLeftovers] = useState(0);
  const [aims, setAims] = useState<AimId[] | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [added, setAdded] = useState<Added | null>(null);
  const [overGuard, setOverGuard] = useState(false);
  // Bumped when a change is sent for a plan that is already being watched, so the poll starts again.
  const [pollTick, setPollTick] = useState(0);
  const planId = useRef(crypto.randomUUID());
  const posted = useRef<Set<string>>(new Set());
  const fixed = useRef({ fit: false, budget: false });

  // The week strip: each evening's free time, the saved defaults, and whether an AI model is set up.
  useEffect(() => {
    let live = true;
    void getWeek(start, timezone).then((r) => {
      if (live && r.ok) setWeek(r.body);
    });
    return () => {
      live = false;
    };
  }, [start, timezone]);
  useEffect(() => {
    void listRecipes().then(setRecipes);
  }, []);
  const [priorityIds, setPriorityIds] = useState<Set<string> | null>(null);
  useEffect(() => {
    void getOptions().then((r) => {
      if (r.ok) setPriorityIds(new Set(r.body.priorities.filter((p) => p.available).map((p) => p.id)));
    });
  }, []);

  const days = week?.days ?? [];
  const weeklyBudget = week?.defaults.weekly_budget ?? null;
  const calendarOn = week?.calendar_connected ?? false;
  // What's shown in Customize: the person's edits, else the calendar-based defaults.
  const shownCells = cells ?? defaultCells(days);
  const shownServings = servings ?? week?.defaults.household ?? 4;
  const shownBudget = budget ?? (weeklyBudget ? String(Math.round(weeklyBudget)) : "");
  const shownAims = aims ?? defaultAims({ calendar: calendarOn, budget: weeklyBudget });
  const titles = useMemo(() => new Map(recipes.map((r) => [r.title.toLowerCase(), r.recipe_id])), [recipes]);
  const unpicked = custom ? unpickedCount(shownCells, new Set(titles.keys())) : 0;

  const running = run?.debate.status === "running" ? run.debate.debate_id : null;

  const fail = useCallback((f: Failure) => {
    setFailure(f);
    if (f.expired) setRun(null);
  }, []);

  /** Look at a finished plan with the calendar layer; fix it once on its own if the aims ask for that. */
  const review = useCallback(
    async (debate: Debate, current: Run) => {
      const r = await reviewPlan(
        reviewBody(debate, { start: current.start, servings: current.servings, budget: current.budget, timezone }),
      );
      const rev = r.ok ? r.body : null;
      if (rev && current.aims.includes("calendar") && rev.misfits.length && !fixed.current.fit) {
        fixed.current.fit = true;
        const sent = await reviseDebate(debate.debate_id, fitMessage(rev));
        if (sent.ok) {
          setRun({ ...current, debate: sent.body, review: rev, note: "Fitting dinners to your calendar…" });
          setPollTick((t) => t + 1);
          return;
        }
      }
      if (rev && current.aims.includes("budget") && rev.budget.over_by && !fixed.current.budget) {
        fixed.current.budget = true;
        const sent = await reviseDebate(debate.debate_id, cheaperMessage(rev, current.start));
        if (sent.ok) {
          setRun({ ...current, debate: sent.body, review: rev, note: "Bringing it under budget…" });
          setPollTick((t) => t + 1);
          return;
        }
      }
      setRun({ ...current, debate, review: rev, note: null });
    },
    [timezone],
  );

  // While the planner works, ask how it's going; wait for each answer before asking again.
  useEffect(() => {
    if (!running || !run) return;
    let stopped = false;
    let timer: number | undefined;
    const current = run;
    let lost = 0;
    async function check() {
      const r = await pollDebate(running as string);
      if (stopped) return;
      if (!r.ok) {
        // A dropped connection or a server that's restarting: keep asking for a while. When it's back, a plan it
        // no longer has comes back as 404 ("That plan expired").
        if ((r.status === null || r.status >= 500) && (lost += 1) <= LOST_TRIES) {
          timer = window.setTimeout(check, POLL_MS);
          return;
        }
        fail(r);
        return;
      }
      lost = 0;
      if (r.body.status === "running") {
        setRun({ ...current, debate: r.body });
        timer = window.setTimeout(check, POLL_MS);
        return;
      }
      if (r.body.status === "failed") {
        setFailure(planError(500, r.body.error ?? "Planning stopped."));
        setRun(null);
        return;
      }
      await review(r.body, current);
    }
    timer = window.setTimeout(check, POLL_MS);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
    // `run` changes on every poll; the loop restarts only when the plan being waited on changes.
  }, [running, pollTick]);

  /** Plan my week: shortlist, then the planner. */
  async function plan() {
    if (busy || running) return;
    setBusy(true);
    setFailure(null);
    setAdded(null);
    setOverGuard(false);
    fixed.current = { fit: false, budget: false };
    posted.current = new Set();
    planId.current = crypto.randomUUID();
    const typed = parsePrompt(prompt);
    const form: PlanForm = {
      start,
      servings: custom ? shownServings : (typed.servings ?? shownServings),
      budget: custom ? (Number(shownBudget) > 0 ? Number(shownBudget) : null) : (typed.budget ?? weeklyBudget),
      maxMinutes: custom && maxMinutes ? Number(maxMinutes) : null,
      leftovers: custom ? leftovers : 0,
      cells: custom ? shownCells : cellsFromPrompt(days, typed),
      aims: !custom && typed.budget && !shownAims.includes("budget") ? [...shownAims, "budget"] : shownAims,
      prompt,
      recipeIds: titles,
      timezone,
    };
    if (!Object.keys(form.cells).length) {
      setBusy(false);
      setFailure({ text: "There's no meal to plan. Pick at least one in Customize, or name the days in your request.", expired: false, needsAi: false });
      return;
    }
    const startedAt = Date.now();
    const slots = Object.keys(form.cells).length;
    const said = prompt.trim() || `Plan ${slots} meal${slots === 1 ? "" : "s"} for ${form.servings}.`;
    try {
      const short = await startShortlist(shortlistBody(form, days));
      if (!short.ok) return setFailure(short);
      const started = await startDebate(short.body.shortlist_id, shortlistBody(form, days).request as string);
      if (!started.ok) return setFailure(started);
      setRun({ said, debate: started.body, review: null, start, servings: form.servings, budget: form.budget, aims: form.aims, startedAt, note: null });
    } finally {
      setBusy(false);
    }
  }

  /** Send a change to the planner (Swap, Make it cheaper, "Change something"). */
  async function revise(message: string, opts: { fit?: boolean } = {}): Promise<boolean> {
    if (!run || run.debate.status === "running") return false;
    setFailure(null);
    setOverGuard(false);
    fixed.current = { fit: opts.fit === false, budget: true };
    const r = await reviseDebate(run.debate.debate_id, message);
    if (!r.ok) {
      fail(r);
      return false;
    }
    setRun({ ...run, debate: r.body, note: null });
    setPollTick((t) => t + 1);
    return true;
  }

  const swap = (row: Row) => revise(swapMessage(row));
  const cheaper = () => run && revise(cheaperMessage(run.review, run.start), { fit: false });

  function startOver() {
    setRun(null);
    setFailure(null);
    setAdded(null);
    setOverGuard(false);
    setPrompt("");
  }

  /** Put the plan on the calendar. Over budget, ask first. */
  async function addToCalendar(skipGuard = false) {
    if (!run?.review || adding || added) return;
    const rev = run.review;
    if (rev.budget.over_by && !skipGuard) {
      setOverGuard(true);
      return;
    }
    setOverGuard(false);
    setAdding(true);
    setFailure(null);
    let ok = true;
    try {
      for (const event of rev.events) {
        const key = eventKey(event as never);
        if (posted.current.has(key)) continue;
        const res = await apiFetch(`/api/calendar/cooking-events?timezone_name=${encodeURIComponent(timezone)}`, {
          method: "POST",
          body: JSON.stringify(eventRequest(event as never, { description: `Prepare ${event.meal_name}.`, buffer_minutes: BUFFER_MINUTES })),
        });
        const data = await res.json().catch(() => null);
        if (!res.ok || !data?.success) {
          ok = false;
          setFailure({ text: typeof data?.detail === "string" ? data.detail : "Could not add everything to your calendar. Check it, then try again.", expired: false, needsAi: false });
          break;
        }
        posted.current.add(key);
      }
    } finally {
      setAdding(false);
    }
    if (!ok) return;
    const cooked = rev.events.filter((e) => e.event_type === "cooking" && e.role !== "finish").length;
    const count = Math.max(cooked, rev.events.filter((e) => e.event_type === "prep").length);
    let stat: TimeSavedStat | null = null;
    const dates = run.debate.plan.map((p) => p.day).sort((a, b) => a - b);
    try {
      const res = await apiFetch("/api/budget/planning-sessions", {
        method: "POST",
        body: JSON.stringify({
          client_id: planId.current,
          meals_planned: Math.max(1, run.debate.plan.filter((p) => !p.leftovers_from_day).length),
          seconds_taken: Math.max(0, (Date.now() - run.startedAt) / 1000),
          first_meal_date: rev.meals.find((m) => m.day === dates[0])?.date ?? start,
          approved_on: localDate(),
          priced: rev.budget.status === "ok",
        }),
      });
      if (res.ok) stat = (await res.json()) as TimeSavedStat;
    } catch {
      /* the stat is a nicety; the meals are on the calendar */
    }
    const skipped = rev.skipped.length ? `Left off your calendar: ${rev.skipped.map((s) => `${s.title} (${s.reason.replace(/\.$/, "")})`).join("; ")}.` : null;
    setAdded({ count, line: addedLine(count, "dinner", firstReminder(rev.events)), stat, partial: skipped });
  }

  /** Meals for the week strip: title by date, solid once they're on the calendar. */
  const planned = useMemo(() => {
    const map = new Map<string, { title: string; solid: boolean }>();
    if (!run || run.start !== start) return map;
    // Solid once it's on the calendar: only the dinners that got an event.
    const onCalendar = new Set((run.review?.events ?? []).map((e) => e.serves_date ?? e.date ?? e.start.slice(0, 10)));
    for (const p of run.debate.plan) {
      if (p.meal !== "dinner") continue;
      const date = addDays(start, p.day - 1);
      map.set(date, { title: p.title, solid: Boolean(added) && onCalendar.has(date) });
    }
    return map;
  }, [run, start, added]);

  return {
    timezone, start, week, recipes, days, priorityIds,
    prompt, setPrompt, custom, setCustom,
    cells: shownCells, setCells, servings: shownServings, setServings, budget: shownBudget, setBudget,
    maxMinutes, setMaxMinutes, leftovers, setLeftovers, aims: shownAims, setAims, unpicked,
    run, failure, busy, adding, added, overGuard, setOverGuard, planned,
    planning: busy || running !== null,
    plan, revise, swap, cheaper, startOver, addToCalendar, dismissFailure: () => setFailure(null),
  };
}
