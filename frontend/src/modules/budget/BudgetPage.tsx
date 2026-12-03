import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "../rag/AuthGate";
import { BudgetMeter } from "./BudgetMeter";
import { MonthTimeSaved, TimeSavedNote } from "./TimeSavedNote";
import { localMonth } from "./timeSaved";
import type { MonthTotals, TimeSavedStat } from "./timeSaved";
import { money } from "./budgetView";
import type { PlanBudget } from "./budgetView";
import "./budget.css";

type Settings = { amount: number | null; period: "weekly" | "monthly" };
type WeekEvent = {
  date: string; meal_name: string; recipe_id: string | null; matched_by: "event" | "title" | null;
  cost: number | null; marginal_cost: number | null; on_sale: boolean; batch?: "double" | null;
};
type Week = { week_start: string; week_end: string; calendar_connected: boolean; events: WeekEvent[]; budget: PlanBudget; time_saved: TimeSavedStat | null };

const WEEKS_PER_MONTH = 4.33;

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
function dayLabel(value: string) {
  return parseDate(value).toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" });
}

export function BudgetPage() {
  const { ready, signedIn } = useAuth();
  const [weekStart, setWeekStart] = useState(() => isoDate(sundayOf(new Date())));
  const [week, setWeek] = useState<Week | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [month, setMonth] = useState<MonthTotals | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [amount, setAmount] = useState("");
  const [period, setPeriod] = useState<"weekly" | "monthly">("weekly");
  const [saving, setSaving] = useState(false);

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

  useEffect(() => {
    if (!ready || !signedIn) return;
    setWeek(null);
    loadWeek(weekStart).catch((err: Error) => setError(err.message));
  }, [ready, signedIn, weekStart, loadWeek]);

  function shiftWeek(days: number) {
    const d = parseDate(weekStart);
    d.setDate(d.getDate() + days);
    setWeekStart(isoDate(d));
  }

  function startEditing() {
    setAmount(settings?.amount != null ? String(settings.amount) : "");
    setPeriod(settings?.period ?? "weekly");
    setEditing(true);
  }

  async function saveBudget(event: FormEvent) {
    event.preventDefault();
    const value = Number(amount);
    if (!Number.isFinite(value) || value < 0) { setError("Enter a budget of $0 or more."); return; }
    setSaving(true); setError(null);
    try {
      const res = await apiFetch("/api/budget/settings", { method: "PUT", body: JSON.stringify({ amount: value, period }) });
      if (!res.ok) throw new Error("Could not save your budget.");
      setSettings((await res.json()) as Settings);
      setEditing(false);
      await loadWeek(weekStart);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save your budget.");
    } finally { setSaving(false); }
  }

  const weekly = settings?.amount ? (settings.period === "monthly" ? settings.amount / WEEKS_PER_MONTH : settings.amount) : null;
  const label = week ? `${parseDate(week.week_start).toLocaleDateString([], { month: "short", day: "numeric" })} – ${parseDate(week.week_end).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })}` : "";
  const thisWeek = isoDate(sundayOf(new Date()));
  const budget = week?.budget;

  return (
    <AuthGate eyebrow="Budget" title="Your grocery budget">
      <section className="page-panel budget-page">
        <div className="page-header-row">
          <div>
            <p className="eyebrow">Budget</p>
            <h1>Your grocery budget</h1>
            <p className="lede">See what this week's planned meals will cost at your Kroger store, and what's left in your grocery budget.</p>
          </div>
        </div>
        {error ? <p className="assist-error" role="alert">{error}</p> : null}

        <div className="budget-card">
          <div className="budget-head-row">
            <div>
              <h2>Your budget</h2>
              {settings ? (
                settings.amount ? (
                  <p>
                    <strong>{money(settings.amount)}</strong> {settings.period}
                    {settings.period === "monthly" && weekly ? ` · about ${money(Math.round(weekly * 100) / 100)} a week` : ""}
                  </p>
                ) : <p className="budget-unpriced">No budget set yet.</p>
              ) : null}
            </div>
            {!editing ? <button type="button" className="text-btn" onClick={startEditing}>{settings?.amount ? "Edit budget" : "Set a budget"}</button> : null}
          </div>
          {editing ? (
            <form className="budget-edit-form" onSubmit={saveBudget}>
              <label>Amount ($)<input type="number" min={0} step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} autoFocus /></label>
              <label>Per
                <select value={period} onChange={(e) => setPeriod(e.target.value as "weekly" | "monthly")}>
                  <option value="weekly">week</option>
                  <option value="monthly">month</option>
                </select>
              </label>
              <button type="submit" disabled={saving}>{saving ? "Saving…" : "Save"}</button>
              <button type="button" className="text-btn" onClick={() => setEditing(false)} disabled={saving}>Cancel</button>
            </form>
          ) : null}
        </div>

        <div className="budget-card">
          <div className="budget-head-row">
            <div className="budget-week-nav">
              <button type="button" className="text-btn" onClick={() => shiftWeek(-7)} aria-label="Previous week">‹ Prev</button>
              <strong>{label || "Loading…"}</strong>
              <button type="button" className="text-btn" onClick={() => shiftWeek(7)} aria-label="Next week">Next ›</button>
              {weekStart !== thisWeek ? <button type="button" className="text-btn" onClick={() => setWeekStart(thisWeek)}>This week</button> : null}
            </div>
            <Link to="/plan">Plan this week</Link>
          </div>
          {budget ? <BudgetMeter budget={budget} /> : null}
          <TimeSavedNote approved={Boolean(week?.time_saved)} stat={week?.time_saved} />
          {week && !week.calendar_connected ? (
            <p className="budget-unpriced">{budget?.message} <Link to="/plan">Open Plan</Link></p>
          ) : null}
        </div>

        {week && week.calendar_connected ? (
          <div className="budget-card">
            <h2>Meals this week</h2>
            {week.events.length === 0 ? (
              <p className="budget-unpriced">No meals are on your calendar for this week yet. <Link to="/plan">Plan this week</Link></p>
            ) : (
              <ul className="budget-meals">
                {week.events.map((event, idx) => (
                  <li key={`${event.date}-${idx}`}>
                    <span>
                      <span className="budget-meal-date">{dayLabel(event.date)}</span>
                      {event.meal_name}
                      {event.on_sale ? <span className="budget-badge sale">On sale</span> : null}
                      {event.batch === "double" ? <span className="budget-sub">Double batch: covers a second dinner</span> : null}
                      {event.matched_by === "title" ? <span className="budget-sub">Matched to your recipe by name</span> : null}
                      {!event.recipe_id ? <span className="budget-sub">Not matched to a recipe, so it isn't priced</span> : null}
                    </span>
                    <span className="budget-price">{event.cost != null ? money(event.cost) : "—"}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : null}

        {budget?.status === "ok" && budget.grocery.length > 0 ? (
          <div className="budget-card">
            <h2>Grocery list{budget.store_name ? ` · ${budget.store_name}` : ""}</h2>
            <ul className="budget-grocery">
              {budget.grocery.map((line) => (
                <li key={line.ingredient_id}>
                  <span>
                    {line.name}
                    {line.on_sale ? <span className="budget-badge sale">Sale</span> : null}
                    {line.multiplier && line.multiplier > 1 ? <span className="budget-badge added" title="A double batch buys a second package">×{line.multiplier}</span> : null}
                    <span className="budget-sub">{[line.product, line.size].filter(Boolean).join(" · ")}{line.meals.length ? ` — for ${line.meals.join(", ")}` : ""}</span>
                  </span>
                  <span className="budget-price">
                    {money(line.price)}
                    {line.on_sale && line.regular_price ? <span className="budget-sub">was {money(line.regular_price)}</span> : null}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}

        {budget?.status === "ok" && budget.in_pantry.length > 0 ? (
          <div className="budget-card">
            <h2>Already have</h2>
            <p className="budget-unpriced">Pantry items aren't counted in the total.</p>
            <ul className="budget-grocery">
              {budget.in_pantry.map((item) => (
                <li key={item.name}><span>{item.name}<span className="budget-sub">for {item.meals.join(", ")}</span></span><span className="budget-price">in pantry</span></li>
              ))}
            </ul>
          </div>
        ) : null}

        {budget?.status === "ok" && budget.unpriced.length > 0 ? (
          <div className="budget-card">
            <h2>Couldn't be priced</h2>
            <ul className="budget-grocery">
              {budget.unpriced.map((item, idx) => (
                <li key={`${item.name}-${idx}`}><span>{item.name}<span className="budget-sub">{item.reason}{item.meal ? ` — for ${item.meal}` : ""}</span></span></li>
              ))}
            </ul>
          </div>
        ) : null}

        <div className="budget-card">
          <h2>Time saved</h2>
          <MonthTimeSaved totals={month} />
        </div>

        <p className="budget-later">Bank syncing is coming later.</p>
      </section>
    </AuthGate>
  );
}
