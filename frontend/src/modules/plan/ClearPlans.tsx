import { useState } from "react";
import { apiFetch } from "../../lib/api";
import { clearLabel, upcomingLine } from "./clearView.ts";
import type { UpcomingEvent } from "./clearView.ts";

/** "Clear upcoming plans": shows what would go, then deletes those calendar events and any unfinished drafts. */
export function ClearPlans({ timezone, drafts, onCleared, disabled }: {
  timezone: string;
  /** How many weeks have an unfinished draft. */
  drafts: () => number;
  /** Drop the drafts and reread the calendar. */
  onCleared: () => void;
  disabled: boolean;
}) {
  const [events, setEvents] = useState<UpcomingEvent[] | null>(null);
  const [draftCount, setDraftCount] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function request<T>(path: string, init?: RequestInit): Promise<T> {
    const res = await apiFetch(path, init);
    const body = await res.json().catch(() => null);
    if (!res.ok || !body) throw new Error(typeof body?.detail === "string" ? body.detail : "Couldn't reach your calendar. Try again.");
    return body as T;
  }

  async function ask() {
    setBusy(true);
    setMessage(null);
    try {
      const body = await request<{ events: UpcomingEvent[] }>(`/api/plan/upcoming?timezone_name=${encodeURIComponent(timezone)}`);
      const waiting = drafts();
      if (!body.events.length && !waiting) setMessage("There's nothing upcoming to clear.");
      else {
        setDraftCount(waiting);
        setEvents(body.events);
      }
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Couldn't reach your calendar.");
    } finally {
      setBusy(false);
    }
  }

  async function confirm() {
    if (!events) return;
    setBusy(true);
    setMessage(null);
    try {
      let failed: UpcomingEvent[] = [];
      let deleted = 0;
      if (events.length) {
        const body = await request<{ deleted: string[]; failed: { event_id: string }[] }>("/api/plan/upcoming/clear", {
          method: "POST", body: JSON.stringify({ timezone_name: timezone, event_ids: events.map((e) => e.event_id) }),
        });
        deleted = body.deleted.length;
        failed = events.filter((e) => body.failed.some((f) => f.event_id === e.event_id));
      }
      await request("/api/plan/extras/clear", { method: "POST", body: JSON.stringify({ timezone_name: timezone }) });
      onCleared();
      setDraftCount(0);
      if (failed.length) {
        setEvents(failed);
        setMessage(`Removed ${deleted}. These couldn't be deleted:`);
      } else {
        setEvents(null);
        setMessage(deleted ? `Removed ${deleted} event${deleted === 1 ? "" : "s"} from your calendar.` : "Drafts discarded.");
      }
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Couldn't reach your calendar.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="plan-clear">
      {events ? (
        <div className="plan-guard" role="alertdialog" aria-label="Clear upcoming plans">
          <p>{message ?? clearLabel(events.length, draftCount)}</p>
          {events.length ? <ul>{events.map((e) => <li key={e.event_id}>{upcomingLine(e, timezone)}</li>)}</ul> : null}
          <div>
            <button type="button" className="plan-btn plan-btn--quiet" disabled={busy} onClick={() => { setEvents(null); setMessage(null); }}>Keep them</button>
            <button type="button" className="plan-btn" disabled={busy} onClick={() => void confirm()}>
              {busy ? "Removing…" : events.length ? `Delete ${events.length} event${events.length === 1 ? "" : "s"}` : "Discard drafts"}
            </button>
          </div>
        </div>
      ) : (
        <>
          <button type="button" className="plan-link" disabled={busy || disabled} onClick={() => void ask()}>
            {busy ? "Checking your calendar…" : "Clear upcoming plans"}
          </button>
          {message ? <p className="plan-quiet" role="status">{message}</p> : null}
        </>
      )}
    </div>
  );
}
