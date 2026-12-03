import { useState, useRef, useEffect } from "react";
import type { FormEvent } from "react";
import ReactMarkdown from "react-markdown";
import { apiFetch } from "../../lib/api";
import { BudgetMeter } from "../budget/BudgetMeter";
import { TimeSavedNote } from "../budget/TimeSavedNote";
import { localDate } from "../budget/timeSaved";
import type { TimeSavedStat } from "../budget/timeSaved";
import { addedCost, mealOnSale, overBudgetNotice } from "../budget/budgetView";
import type { PlanBudget } from "../budget/budgetView";
import { BusyDayChoices } from "./BusyDayChoices";
import { eventKey, eventRequest, eventsFor, forChat, isPlanned, isPostable, leftoverActions, weekdayName } from "./busyDays";
import type { BusyKind, BusyOption, LeftoverOffer, PlanEvent } from "./busyDays";

type ChatMessage = { role: "user" | "assistant"; content: string };
type PlannedMeal = {
  date: string; day: string; status: string;
  recipe_id?: string; meal_name?: string; duration_minutes?: number;
  start?: string; end?: string; servings?: number | null;
  source_url?: string | null; reason?: string;
  // Busy days (no time to cook): the chosen way to cope, the other ways, and the calendar events the choice creates.
  plan_mode?: BusyKind; busy_options?: BusyOption[]; busy_selected?: string; busy_note?: string;
  events?: PlanEvent[]; batch?: "double"; leftovers_for?: string; makes_dinners?: number; natural_leftovers?: boolean; pantry_item_id?: string;
};
export type MealPlan = {
  timezone: string; buffer_minutes: number; planned_meals: number;
  total_cooking_minutes: number; meals: PlannedMeal[];
  budget?: PlanBudget; budget_cap?: number; busy_days?: number; leftover_offers?: LeftoverOffer[];
};
// startedAt: when the request that produced this plan was sent (edits keep the original time), for the time-saved stat.
type DisplayMessage = ChatMessage & { plan?: MealPlan; lockedPlan?: boolean; startedAt?: number };
type AgentChatResponse = { message: string; action: string; data: unknown; decision?: { action?: string }; requires_confirmation: boolean };

function formatDate(value: string) {
  const [y, m, d] = value.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" });
}
function formatTime(value: string, timezone: string) {
  return new Date(value).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZone: timezone });
}
function safeRecipeUrl(value?: string | null) {
  try { const url = new URL(value || ""); return ["https:", "http:"].includes(url.protocol) ? url.href : undefined; }
  catch { return undefined; }
}

// Plan preview and approval. The approval controls are outside the meal loop.
function MealPlanPreview({ plan, active, startedAt, onAsk, onScheduled, onMealScheduled, beginScheduling, endScheduling }: {
  plan: MealPlan; active: boolean; startedAt?: number; onAsk: (text: string) => void; onScheduled?: () => void;
  onMealScheduled?: (day: string) => void;
  beginScheduling: () => boolean; endScheduling: () => void;
}) {
  const [scheduling, setScheduling] = useState(false);
  const [scheduledDates, setScheduledDates] = useState<string[]>([]);
  const [failedDates, setFailedDates] = useState<Record<string, string>>({});
  const [overGuard, setOverGuard] = useState(false);
  const [timeSaved, setTimeSaved] = useState<TimeSavedStat | null>(null);
  const planId = useRef<string>(crypto.randomUUID());  // one id per plan, so a retry never double-counts
  const posted = useRef<Set<string>>(new Set());  // events already created, so a retry never repeats them
  const settled = useRef(false);  // the pantry was updated for this plan (leftovers eaten / expected), once
  const existingCount = plan.meals.filter(m => m.status === "already_scheduled").length;
  // Meals with something to put on the calendar: normal meals, double batches, and busy-day choices that cook or prep.
  const proposed = plan.meals.filter(isPostable);
  const plannedCount = plan.meals.filter(isPlanned).length;
  const pending = proposed.filter(m => !scheduledDates.includes(m.date));
  const allScheduled = proposed.length > 0 && pending.length === 0;

  const overNotice = overBudgetNotice(plan.budget);

  async function approvePlan(skipOverGuard = false) {
    if (!active || scheduling || !pending.length) return;
    // Over budget: a clear choice first (the inline panel replaces the usual confirm).
    if (overNotice && !skipOverGuard) { setOverGuard(true); return; }
    setOverGuard(false);
    if (!overNotice && !window.confirm(`Add ${pending.length} cooking events to your Google Calendar?`)) return;
    if (!beginScheduling()) return;
    setScheduling(true);
    setFailedDates({});
    let attempted = false;
    const added: string[] = [];
    try {
      for (const meal of pending) {
        try {
          const events = eventsFor(meal);
          if (!events.length) throw new Error("Missing meal scheduling information.");
          attempted = true;
          for (const event of events) {  // a busy-day choice can be several steps (prep, then reheat)
            const key = eventKey(event);
            if (posted.current.has(key)) continue;
            const response = await apiFetch(`/api/calendar/cooking-events?timezone_name=${encodeURIComponent(plan.timezone)}`, {
              method: "POST",
              body: JSON.stringify(eventRequest(event, {
                description: meal.source_url ? `Recipe: ${meal.source_url}` : `Prepare ${event.meal_name}.`,
                buffer_minutes: plan.buffer_minutes,
              })),
            });
            const data = await response.json().catch(() => null);
            if (!response.ok || !data?.success) throw new Error(typeof data?.detail === "string" ? data.detail : "Could not confirm scheduling. Check your calendar before retrying.");
            posted.current.add(key);
          }
          setScheduledDates(previous => [...previous, meal.date]);
          added.push(meal.date);
          onMealScheduled?.(meal.date);
        } catch (err) {
          setFailedDates(previous => ({ ...previous, [meal.date]: err instanceof Error ? err.message : "Scheduling failed. Check your calendar before retrying." }));
        }
      }
    } finally {
      setScheduling(false);
      endScheduling();
      if (attempted) onScheduled?.();
    }
    // The whole plan is on the calendar: log how long planning took (request -> approval) for the time-saved stat.
    if (added.length > 0 && scheduledDates.length + added.length >= proposed.length) {
      void logPlanningSession();
      void settleLeftovers();
    }
  }

  // The plan is on the calendar: leftovers nights use up their pantry item, and recipes that make extra add leftovers
  // (available on the meal's day).
  async function settleLeftovers() {
    if (settled.current) return;
    settled.current = true;
    const { use, expect } = leftoverActions(plan);
    try {
      for (const id of use) await apiFetch(`/api/pantry/leftovers/${encodeURIComponent(id)}/use`, { method: "POST", body: JSON.stringify({}) });
      for (const item of expect) await apiFetch("/api/pantry/leftovers/expected", { method: "POST", body: JSON.stringify(item) });
    } catch { /* the pantry is a nicety; the meals are already scheduled */ }
  }

  async function logPlanningSession() {
    if (!startedAt) return;
    try {
      const response = await apiFetch("/api/budget/planning-sessions", {
        method: "POST",
        body: JSON.stringify({
          client_id: planId.current,
          meals_planned: Math.max(1, plannedCount),
          seconds_taken: Math.max(0, (Date.now() - startedAt) / 1000),
          first_meal_date: plan.meals.filter(isPlanned).map(m => m.date).sort()[0] ?? proposed.map(m => m.date).sort()[0],
          approved_on: localDate(),
          priced: plan.budget?.status === "ok",
        }),
      });
      if (response.ok) setTimeSaved(await response.json() as TimeSavedStat);
    } catch { /* the stat is a nicety; scheduling already succeeded */ }
  }

  return (
    <div className="thyme-chat-plan">
      <div className="thyme-chat-plan-header">
        <h3>Proposed meal plan</h3>
        <span>{allScheduled || (existingCount > 0 && proposed.length === 0) ? "Scheduled" : scheduling ? "Scheduling" : scheduledDates.length ? "Partially scheduled" : "Not scheduled"}</span>
      </div>
      <p className="thyme-chat-plan-summary">{plan.planned_meals} {plan.planned_meals === 1 ? "meal" : "meals"} · {plan.total_cooking_minutes} minutes of new cooking{(plan.busy_days ?? 0) > 0 && ` · ${plan.busy_days} busy ${plan.busy_days === 1 ? "day" : "days"}`}{existingCount > 0 && ` · ${existingCount} already scheduled ${existingCount === 1 ? "day" : "days"}`}</p>
      <BudgetMeter budget={plan.budget} compact />
      {active && !allScheduled && (plan.leftover_offers ?? []).map(offer => <div className="leftover-offer" key={offer.item_id}>
        <span>You have <strong>{offer.name}</strong> ({offer.servings} servings, use by {formatDate(offer.use_by)}). Use it on {weekdayName(offer.date)}?</span>
        <button type="button" className="thyme-chat-cheaper-btn" disabled={scheduling} onClick={() => onAsk(`use leftovers on ${weekdayName(offer.date)}`)}>Use leftovers on {weekdayName(offer.date)}</button>
      </div>)}
      {active && proposed.length > 0 && !allScheduled && plan.budget?.status === "ok" && <button type="button" className="thyme-chat-cheaper-btn" disabled={scheduling} onClick={() => onAsk("Make it cheaper")}>Make it cheaper</button>}
      {plan.meals.map(meal => {
        const url = safeRecipeUrl(meal.source_url);
        const added = addedCost(plan.budget, meal.date);
        const sales = mealOnSale(plan.budget, meal.date);
        return (
          <div className="thyme-chat-meal" key={meal.date}>
            <div className="thyme-chat-meal-date">{formatDate(meal.date)}</div>
            {meal.status === "busy_day" ? <>
              <BusyDayChoices meal={meal} timezone={plan.timezone} disabled={!active || scheduling || allScheduled} onChoose={onAsk} />
              {scheduledDates.includes(meal.date) && <div className="thyme-chat-schedule-success">✓ Added to calendar</div>}
              {failedDates[meal.date] && <div className="thyme-chat-error" role="alert">{failedDates[meal.date]}</div>}
            </> : meal.status === "proposed" ? <>
              <strong>{meal.meal_name}</strong>
              {added && <span className="budget-badge added" title="What this meal adds to the grocery bill">{added}</span>}
              {sales.length > 0 && <span className="budget-badge sale" title={`On sale: ${sales.join(", ")}`}>On sale</span>}
              <div className="thyme-chat-meal-time">
                {meal.start && formatTime(meal.start, plan.timezone)}{" – "}{meal.end && formatTime(meal.end, plan.timezone)}{" · "}{meal.duration_minutes} min
              </div>
              {meal.makes_dinners && meal.batch !== "double" && <p className="busy-double-note">Makes enough for {meal.makes_dinners} dinners{meal.natural_leftovers && meal.leftovers_for ? ` (${weekdayName(meal.leftovers_for)} is leftovers)` : ""}</p>}
              {meal.batch === "double" && <p className="busy-double-note">Double batch: this covers {meal.leftovers_for ? `${weekdayName(meal.leftovers_for)}'s` : "the next day's"} leftovers</p>}
              {url && <a href={url} target="_blank" rel="noopener noreferrer">View recipe</a>}
              {scheduledDates.includes(meal.date) && <div className="thyme-chat-schedule-success">✓ Added to calendar</div>}
              {failedDates[meal.date] && <div className="thyme-chat-error" role="alert">{failedDates[meal.date]}</div>}
            </> : <p className="thyme-chat-unavailable">{meal.reason || "No meal planned."}</p>}
          </div>
        );
      })}
      <div className="thyme-chat-approval">
        {overGuard && overNotice && <div className="budget-over-guard" role="alert">
          <p>{overNotice}</p>
          <div className="budget-over-actions">
            <button type="button" className="thyme-chat-cheaper-btn" onClick={() => { setOverGuard(false); onAsk("Make it cheaper"); }}>Make it cheaper</button>
            <button type="button" className="thyme-chat-cheaper-btn" onClick={() => void approvePlan(true)}>Add to calendar anyway</button>
          </div>
        </div>}
        {proposed.length > 0 && <button type="button" className="thyme-chat-approve-btn" onClick={() => void approvePlan()} disabled={!active || scheduling || allScheduled}>
          {scheduling ? "Scheduling meals..." : allScheduled ? "All meals scheduled" : !active ? "Plan not currently active" : scheduledDates.length ? `Retry ${pending.length} remaining meals` : `Approve & Schedule ${pending.length} ${pending.length === 1 ? "Meal" : "Meals"}`}
        </button>}
        <TimeSavedNote approved={allScheduled} stat={timeSaved} />
        {scheduledDates.length > 0 && <p className="thyme-chat-schedule-success" role="status">{scheduledDates.length} of {proposed.length} meals successfully added to Google Calendar.</p>}
        <p className="thyme-chat-plan-note">{allScheduled ? "Your cooking events are on your calendar." : scheduling ? "Checking availability and creating events." : !active ? "Only the latest active meal plan can be approved." : Object.keys(failedDates).length ? "Review your calendar and any errors before retrying." : proposed.length ? "Approving this plan will add cooking events to your Google Calendar." : "No cooking events to schedule."}</p>
      </div>
    </div>
  );
}

// Main chat. A shared lock prevents overlapping requests and approvals.
export function MealPlannerChat({ onScheduled, onPlanChanged, onMealScheduled }: { onScheduled?: () => void; onPlanChanged?: (plan: MealPlan | null) => void; onMealScheduled?: (day: string) => void }) {
  const [messages, setMessages] = useState<DisplayMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [scheduling, setScheduling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lock = useRef(false);
  const bottomRef = useRef<HTMLDivElement>(null);
  const busy = loading || scheduling;
  const latestPlanIndex = messages.reduce((last, item, index) => item.plan ? index : last, -1);

  useEffect(() => { const area = bottomRef.current?.parentElement; if (area) area.scrollTop = area.scrollHeight; }, [messages, loading]);

  function beginScheduling(index: number) {
    if (lock.current) return false;
    lock.current = true;
    setScheduling(true);
    // Once an approval is attempted, never edit that draft: a network failure
    // might mean a real event was created even if the response was lost.
    setMessages(previous => previous.map((item, i) => i === index ? { ...item, lockedPlan: true } : item));
    return true;
  }
  function endScheduling() { lock.current = false; setScheduling(false); }

  async function sendMessage(text: string) {
    const content = text.trim();
    if (!content || lock.current) return;
    lock.current = true;
    const draft = latestPlanIndex >= 0 ? messages[latestPlanIndex] : undefined;
    const history = messages.slice(-12).map(({ role, content }) => ({ role, content: content.slice(0, 12000) }));
    if (draft?.plan && !draft.lockedPlan) {
      const marker = "Current editable plan: " + JSON.stringify(forChat(draft.plan));
      if (marker.length <= 11990) {
        // Keep the structured draft separate from normal conversational text.
        history.push({ role: "assistant", content: "\n" + marker });
        if (history.length > 12) history.shift();
      }
    }
    setMessages(previous => [...previous, { role: "user", content }]);
    setInput(""); setLoading(true); setError(null);
    const requestedAt = Date.now();
    try {
      const response = await apiFetch("/api/calendar/chat", { method: "POST", body: JSON.stringify({ message: content, timezone_name: Intl.DateTimeFormat().resolvedOptions().timeZone, history }) });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not complete your request.");
      const result = data as AgentChatResponse;
      const plan = result.action === "generate_plan" && result.data && typeof result.data === "object" && "meals" in result.data && Array.isArray(result.data.meals) ? result.data as MealPlan : undefined;
      const reply = plan ? result.decision?.action === "edit_plan" ? result.message : plan.planned_meals > 0 ? `I found ${plan.planned_meals} ${plan.planned_meals === 1 ? "meal" : "meals"} that fit your schedule. Review the proposed plan below. You can ask me to make changes.` : plan.meals.some(m => m.status === "already_scheduled") ? "Your existing scheduled meals are shown below. No new meals were proposed." : "I couldn't find meals that fit your requested schedule and preferences." : result.message;
      // A fresh plan starts the clock at its request; edits to a draft keep the original start.
      const startedAt = plan && result.decision?.action === "edit_plan" && draft?.startedAt ? draft.startedAt : requestedAt;
      setMessages(previous => [...previous, { role: "assistant", content: reply, plan, startedAt: plan ? startedAt : undefined }]);
      if (plan) onPlanChanged?.(plan);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
      setInput(content);
      setMessages(previous => previous.slice(0, -1));
    } finally { setLoading(false); lock.current = false; }
  }
  function handleSubmit(event: FormEvent) { event.preventDefault(); void sendMessage(input); }
  function clearChat() { if (lock.current) return; setMessages([]); setInput(""); setError(null); onPlanChanged?.(null); }

  return (
    <section className="thyme-chat">
      <div className="thyme-chat-header">
        <div><h2>Ask Thyme</h2><p>Your calendar-aware meal planning assistant</p></div>
        <button type="button" className="text-btn" onClick={clearChat} disabled={busy}>New chat</button>
      </div>
      <div className="thyme-chat-messages" aria-live="polite">
        {messages.length === 0 && <div className="thyme-chat-welcome">
          <h3>What are we cooking?</h3><p>Tell me what you'd like to eat, and I'll help find meals that fit your schedule.</p>
          <div className="thyme-chat-suggestions">
            {["Plan my dinners for next week.", "When am I free to cook tomorrow?", "Find chicken dinners under 30 minutes.", "Plan easy dinners without mushrooms."].map(suggestion => <button key={suggestion} type="button" disabled={busy} onClick={() => void sendMessage(suggestion)}>{suggestion}</button>)}
          </div>
        </div>}
        {messages.map((message, index) => <div className={`thyme-chat-message ${message.role}`} key={index}>
          <div className="thyme-chat-message-label">{message.role === "user" ? "You" : "Thyme"}</div>
          <div className="thyme-chat-message-content">
            {message.role === "assistant" ? <ReactMarkdown>{message.content}</ReactMarkdown> : message.content}
          </div>
          {message.plan && <MealPlanPreview plan={message.plan} active={!loading && index === latestPlanIndex} startedAt={message.startedAt} onAsk={text => void sendMessage(text)} onScheduled={onScheduled} onMealScheduled={onMealScheduled} beginScheduling={() => beginScheduling(index)} endScheduling={endScheduling} />}
        </div>)}
        {loading && <div className="thyme-chat-message assistant" role="status"><div className="thyme-chat-message-label">Thyme</div><div className="thyme-chat-thinking">Working on your request...</div></div>}
        <div ref={bottomRef} />
      </div>
      {error && <div className="thyme-chat-error" role="alert">{error}</div>}
      <form className="thyme-chat-form" onSubmit={handleSubmit}>
        <textarea value={input} onChange={event => setInput(event.target.value)} placeholder="Ask Thyme to plan your meals..." rows={2} maxLength={12000} disabled={busy} aria-label="Message Thyme" onKeyDown={event => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void sendMessage(input); }
        }} />
        <button type="submit" disabled={busy || !input.trim()}>{scheduling ? "Scheduling..." : loading ? "Planning..." : "Send"}</button>
      </form>
      <p className="thyme-chat-footer">Thyme will not add events to your calendar without your approval.</p>
    </section>
  );
}
