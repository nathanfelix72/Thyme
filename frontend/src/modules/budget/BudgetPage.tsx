import { useCallback, useEffect, useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { draftKey, parseDraft } from "../plan/planDraft.ts";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "../rag/AuthGate";
import { BudgetHero, BudgetTiles } from "./BudgetHero";
import { localMonth } from "./timeSaved";
import type { MonthTotals, TimeSavedStat } from "./timeSaved";
import { heroSummary, plannedLine, salesSaved } from "./budgetView";
import type { BudgetPeriod, PlanBudget } from "./budgetView";
import { BudgetHeader } from "./BudgetHeader";
import { MealsCard, OrdersCard, ShoppingListCard } from "./BudgetColumns";
import type { Spent, WeekEvent } from "./BudgetColumns";
import type { BudgetSettings as Settings } from "./BudgetHeader";
import "./budget.css";

type Week = { week_start: string; week_end: string; calendar_connected: boolean; events: WeekEvent[]; budget: PlanBudget; time_saved: TimeSavedStat | null };

function isoDate(d: Date) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function parseDate(value: string) {
  const [y, m, d] = value.split("-").map(Number);
  return new Date(y, m - 1, d);
}
/** The Sunday on or before `d` (the Plan page's weeks start on Sunday). */
function sundayOf(d: Date) {
  const out = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  out.setDate(out.getDate() - out.getDay());
  return out;
}
/** The unconfirmed plan for that week (saved by the Plan page), so its ingredients can be ordered too. */
function draftBudget(user: string, week: string): PlanBudget | null {
  try {
    const today = isoDate(new Date());
    return parseDraft(window.localStorage.getItem(draftKey(user, week)), today)?.run.plan?.budget ?? null;
  } catch {
    return null;
  }
}

export function BudgetPage() {
  const { ready, signedIn, userId } = useAuth();
  // "?week=2030-03-03#grocery-list" (the Plan page's "See the list") opens that week's list.
  const [query] = useSearchParams();
  const { hash } = useLocation();
  const [weekStart, setWeekStart] = useState(() => {
    const asked = query.get("week");
    return isoDate(sundayOf(asked && /^\d{4}-\d{2}-\d{2}$/.test(asked) ? parseDate(asked) : new Date()));
  });
  const [week, setWeek] = useState<Week | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [month, setMonth] = useState<MonthTotals | null>(null);
  const [spentData, setSpent] = useState<Spent | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [people, setPeople] = useState<number | null>(null);
  useEffect(() => {
    if (!ready || !signedIn) return;
    apiFetch("/api/settings")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setPeople(data?.default_servings ?? null))
      .catch(() => undefined);
  }, [ready, signedIn]);

  const loadSettings = useCallback(async () => {
    const res = await apiFetch("/api/budget/settings");
    if (!res.ok) throw new Error("Could not load your budget.");
    setSettings((await res.json()) as Settings);
  }, []);

  const loadWeek = useCallback(async (start: string) => {
    const tz = encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone);
    const res = await apiFetch(`/api/budget/week?start=${start}&timezone_name=${tz}`);
    if (!res.ok) throw new Error("Could not load this week.");
    setWeek((await res.json()) as Week);
  }, []);

  useEffect(() => {
    if (!ready || !signedIn) return;
    apiFetch(`/api/budget/time-saved?month=${localMonth()}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setMonth(data as MonthTotals | null))
      .catch(() => undefined);  // an evaluation nicety; the page works without it
  }, [ready, signedIn]);

  useEffect(() => {
    if (!ready || !signedIn) return;
    loadSettings().catch((err: Error) => setError(err.message));
  }, [ready, signedIn, loadSettings]);

  const loadSpent = useCallback(async (start: string) => {
    const tz = encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone);
    const res = await apiFetch(`/api/budget/spent?start=${start}&timezone_name=${tz}`);
    if (!res.ok) throw new Error("Could not load what you spent this week.");
    setSpent((await res.json()) as Spent);
  }, []);

  useEffect(() => {
    if (!ready || !signedIn) return;
    setWeek(null);
    loadWeek(weekStart).catch((err: Error) => setError(err.message));
  }, [ready, signedIn, weekStart, loadWeek]);

  useEffect(() => {
    if (!ready || !signedIn) return;
    loadSpent(weekStart).catch((err: Error) => setError(err.message));
  }, [ready, signedIn, weekStart, loadSpent]);

  useEffect(() => {
    if (week && hash === "#grocery-list") document.getElementById("grocery-list")?.scrollIntoView({ block: "start" });
  }, [week, hash]);

  function shiftWeek(days: number) {
    const d = parseDate(weekStart);
    d.setDate(d.getDate() + days);
    setWeekStart(isoDate(d));
  }

  async function saveBudget(amount: number, period: BudgetPeriod) {
    const res = await apiFetch("/api/budget/settings", { method: "PUT", body: JSON.stringify({ amount, period }) });
    if (!res.ok) throw new Error("Could not save your budget.");
    setSettings((await res.json()) as Settings);
    await Promise.all([loadWeek(weekStart), loadSpent(weekStart)]);
  }

  const thisWeek = isoDate(sundayOf(new Date()));
  // Until the shown week's numbers arrive, show nothing rather than the last week's.
  const shown = week?.week_start === weekStart ? week : null;
  const spent = spentData?.week_start === weekStart ? spentData : null;
  const budget = shown?.budget ?? null;
  const planned = budget?.status === "ok" ? budget.estimated_total : null;
  const weekly = spent?.budget ?? null; // the saved weekly budget, as in the header box
  const hero = shown && spent ? heroSummary({ budget: weekly, planned, spent: spent.spent, inCart: spent.in_cart }) : null;
  const lunches = shown?.events.filter((e) => e.extra === "lunch").length ?? 0;
  const dinners = (shown?.events.length ?? 0) - lunches;

  return (
    <AuthGate eyebrow="Budget" title="This week">
      <section className="page-panel budget-page">
        <BudgetHeader weekStart={weekStart} today={isoDate(new Date())} thisWeek={thisWeek} onShift={shiftWeek}
          onThisWeek={() => setWeekStart(thisWeek)} settings={settings} onSave={saveBudget} />
        {error ? <p className="assist-error" role="alert">{error}</p> : null}

        {hero && shown ? (
          <>
            <BudgetHero hero={hero} budget={budget} calendarConnected={shown.calendar_connected} />
            <BudgetTiles planned={planned} plannedNote={plannedLine(dinners, lunches, people)} sales={budget?.status === "ok" ? salesSaved(budget.grocery) : null}
              weekSaved={shown.time_saved} month={month} />
          </>
        ) : (
          <p className="budget-muted" role="status">Loading…</p>
        )}

        {shown && spent ? (
          <div className="budget-columns">
            <div className="budget-column">
              <MealsCard events={shown.events} total={planned} connected={shown.calendar_connected} message={budget?.message ?? null} />
              <OrdersCard spent={spent} />
            </div>
            <div className="budget-column">
              <ShoppingListCard key={shown.week_start} budget={budget} events={shown.events} expanded={hash === "#grocery-list"} week={shown.week_start}
                draft={draftBudget(userId ?? "local", shown.week_start)} />
            </div>
          </div>
        ) : null}
      </section>
    </AuthGate>
  );
}
