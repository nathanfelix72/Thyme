import { useState } from "react";
import type { FormEvent } from "react";
import { dateRange, weekTitle } from "../plan/weekView.ts";
import { budgetLines } from "./budgetView.ts";
import type { BudgetPeriod } from "./budgetView.ts";

export type BudgetSettings = { amount: number | null; period: BudgetPeriod };

/** "Weekly budget $120 · Edit", or "Set a budget"; Edit opens the amount and period form in the same box. */
function BudgetBox({ settings, onSave }: { settings: BudgetSettings | null; onSave: (amount: number, period: BudgetPeriod) => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [amount, setAmount] = useState("");
  const [period, setPeriod] = useState<BudgetPeriod>("weekly");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!settings) return null;

  function start() {
    setAmount(settings!.amount != null ? String(settings!.amount) : "");
    setPeriod(settings!.period);
    setError(null);
    setEditing(true);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    const value = Number(amount);
    if (amount.trim() === "" || !Number.isFinite(value) || value < 0) return setError("Enter a budget of $0 or more.");
    setSaving(true);
    setError(null);
    try {
      await onSave(value, period);
      setEditing(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save your budget.");
    } finally {
      setSaving(false);
    }
  }

  if (editing) {
    return (
      <form className="budget-box budget-box--edit" onSubmit={save} onKeyDown={(e) => e.key === "Escape" && setEditing(false)}>
        <label>Amount ($)<input type="number" min={0} step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} autoFocus /></label>
        <label>Per
          <select value={period} onChange={(e) => setPeriod(e.target.value as BudgetPeriod)}>
            <option value="weekly">week</option>
            <option value="monthly">month</option>
          </select>
        </label>
        <button type="submit" className="budget-btn" disabled={saving}>{saving ? "Saving…" : "Save"}</button>
        <button type="button" className="budget-btn budget-btn--quiet" disabled={saving} onClick={() => setEditing(false)}>Cancel</button>
        {error ? <p className="budget-error" role="alert">{error}</p> : null}
      </form>
    );
  }
  if (!settings.amount) {
    return <button type="button" className="budget-btn" onClick={start}>Set a budget</button>;
  }
  const lines = budgetLines(settings.amount, settings.period);
  return (
    <div className="budget-box">
      <div>
        <span>{lines.title} <strong>{lines.amount}</strong></span>
        {lines.weekly ? <span className="budget-muted">{lines.weekly}</span> : null}
      </div>
      <button type="button" className="budget-btn budget-btn--quiet" onClick={start}>Edit</button>
    </div>
  );
}

export function BudgetHeader({ weekStart, today, thisWeek, onShift, onThisWeek, settings, onSave }: {
  weekStart: string; today: string; thisWeek: string; onShift: (days: number) => void; onThisWeek: () => void;
  settings: BudgetSettings | null; onSave: (amount: number, period: BudgetPeriod) => Promise<void>;
}) {
  return (
    <header className="budget-header">
      <div>
        <p className="eyebrow">Budget</p>
        <div className="budget-header__title">
          <h1>{weekTitle(weekStart, today)}</h1>
          <button type="button" aria-label="Previous week" onClick={() => onShift(-7)}>‹</button>
          <button type="button" aria-label="Next week" onClick={() => onShift(7)}>›</button>
        </div>
        <p className="budget-header__sub">
          {dateRange(weekStart)}
          {weekStart !== thisWeek ? <> · <button type="button" className="budget-link" onClick={onThisWeek}>Back to this week</button></> : null}
        </p>
      </div>
      <BudgetBox settings={settings} onSave={onSave} />
    </header>
  );
}
