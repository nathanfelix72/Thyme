import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";
import { useSearchParams } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "../rag/AuthGate";

import { GoogleSetupGuide } from "./GoogleSetupGuide";
import { eventsFor, isPostable } from "./busyDays";
import { DraftBar, DraftCardActions, DraftNotes, Progress } from "../plan/DraftReview";
import { EditWeek } from "../plan/EditWeek";
import { PlanWizard } from "../plan/PlanWizard";
import { toRequest } from "../plan/wizard.ts";
import { DayCards, EmptyWeek, SummaryBar, WeekHeader } from "../plan/WeekCards";
import { buildCards, hasPlanned } from "../plan/weekView.ts";
import { isoDate, mondayOf } from "../plan/planView.ts";
import { ownerOf } from "../rag/savedView";
import { RecipeDrawer } from "../rag/RecipeDrawer";
import type { Recipe } from "../rag/types";
import { usePlanFlow } from "../plan/usePlanFlow";
import "./plan-workspace.css";
import "../plan/plan.css";

type GoogleStatus = {
  configured: boolean;
  connected: boolean;
  email: string | null;
  redirect_uri: string;
  can_configure: boolean;
};

type CalendarEvent = {
  id: string;
  title: string;
  start: string;
  end: string | null;
  all_day: boolean;
  proposed?: boolean;
  calendar_id?: string | null;
  calendar_name?: string | null;
  calendar_color?: string | null;
};

type WeekPlan = {
  connected: boolean;
  start: string;
  end: string;
  email: string | null;
  events: CalendarEvent[];
};

const DAY_START_HOUR = 6;
const DAY_END_HOUR = 22;
const PX_PER_HOUR = 56;
const HIDDEN_CALS_KEY = "thyme.plan.hiddenCalendars";

function readLocalHiddenCalendars(): Set<string> {
  try {
    const raw = localStorage.getItem(HIDDEN_CALS_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((x): x is string => typeof x === "string"));
  } catch {
    return new Set();
  }
}

function writeLocalHiddenCalendars(hidden: Set<string>) {
  try {
    localStorage.setItem(HIDDEN_CALS_KEY, JSON.stringify([...hidden]));
  } catch {
    /* ignore */
  }
}

async function persistInactiveCalendars(hidden: Set<string>): Promise<void> {
  writeLocalHiddenCalendars(hidden);
  const res = await apiFetch("/api/settings", {
    method: "PUT",
    body: JSON.stringify({ inactive_calendar_ids: [...hidden] }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(data.detail || "Could not save calendar visibility");
  }
}

function toIsoDate(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function addDays(d: Date, n: number): Date {
  const copy = new Date(d);
  copy.setDate(copy.getDate() + n);
  return copy;
}

function parseLocalDate(iso: string): Date {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
}

function eventDayKey(ev: CalendarEvent): string {
  if (ev.all_day) return ev.start.slice(0, 10);
  const dt = new Date(ev.start);
  if (Number.isNaN(dt.getTime())) return ev.start.slice(0, 10);
  return toIsoDate(dt);
}

function minutesSinceMidnight(iso: string): number {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return 0;
  return dt.getHours() * 60 + dt.getMinutes();
}

function formatDayHeading(iso: string): string {
  return parseLocalDate(iso).toLocaleDateString([], {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

function formatHourLabel(hour: number): string {
  const dt = new Date();
  dt.setHours(hour, 0, 0, 0);
  return dt.toLocaleTimeString([], { hour: "numeric" });
}

function formatEventTime(ev: CalendarEvent): string {
  if (ev.all_day) return "All day";
  const start = new Date(ev.start);
  if (Number.isNaN(start.getTime())) return "";
  const startLabel = start.toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
  });
  if (!ev.end) return startLabel;
  const end = new Date(ev.end);
  if (Number.isNaN(end.getTime())) return startLabel;
  return `${startLabel} – ${end.toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
  })}`;
}

type TimedLayout = {
  event: CalendarEvent;
  top: number;
  height: number;
  leftPct: number;
  widthPct: number;
  color: string;
};

function eventRangeMinutes(ev: CalendarEvent): { start: number; end: number } {
  const startMin = minutesSinceMidnight(ev.start);
  const endMin = ev.end ? minutesSinceMidnight(ev.end) : startMin + 30;
  const gridStart = DAY_START_HOUR * 60;
  const gridEnd = DAY_END_HOUR * 60;
  const clampedStart = Math.max(startMin, gridStart);
  const clampedEnd = Math.min(Math.max(endMin, clampedStart + 20), gridEnd);
  return { start: clampedStart, end: clampedEnd };
}

/** Pack overlapping timed events into side-by-side columns. */
function layoutTimedEvents(events: CalendarEvent[]): TimedLayout[] {
  const sorted = events
    .map((event) => {
      const range = eventRangeMinutes(event);
      return { event, ...range };
    })
    .sort((a, b) => a.start - b.start || b.end - a.end);

  type Placed = (typeof sorted)[number] & { column: number };
  const placed: Placed[] = [];
  const columnEnds: number[] = [];

  for (const item of sorted) {
    let column = columnEnds.findIndex((end) => end <= item.start);
    if (column === -1) {
      column = columnEnds.length;
      columnEnds.push(item.end);
    } else {
      columnEnds[column] = item.end;
    }
    placed.push({ ...item, column });
  }

  const clusters: Placed[][] = [];
  let cluster: Placed[] = [];
  let clusterEnd = -1;
  for (const item of placed) {
    if (cluster.length === 0 || item.start < clusterEnd) {
      cluster.push(item);
      clusterEnd = Math.max(clusterEnd, item.end);
    } else {
      clusters.push(cluster);
      cluster = [item];
      clusterEnd = item.end;
    }
  }
  if (cluster.length) clusters.push(cluster);

  const gridStart = DAY_START_HOUR * 60;
  const layouts: TimedLayout[] = [];
  for (const group of clusters) {
    const colCount = Math.max(...group.map((g) => g.column)) + 1;
    for (const item of group) {
      layouts.push({
        event: item.event,
        top: ((item.start - gridStart) / 60) * PX_PER_HOUR,
        height: Math.max(((item.end - item.start) / 60) * PX_PER_HOUR, 22),
        leftPct: (item.column / colCount) * 100,
        widthPct: 100 / colCount,
        color: item.event.calendar_color || "#3f6b45",
      });
    }
  }
  return layouts;
}

function timedEventStyle(layout: TimedLayout): CSSProperties {
  return {
    top: `${layout.top}px`,
    height: `${layout.height}px`,
    left: `calc(${layout.leftPct}% + 2px)`,
    width: `calc(${layout.widthPct}% - 4px)`,
    background: layout.color,
    borderColor: "rgba(255, 255, 255, 0.55)",
  };
}

export function CalendarPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const timetableRef = useRef<HTMLDivElement>(null);
  const timetableBodyRef = useRef<HTMLDivElement>(null);
  const initializedCalendar = useRef<HTMLDivElement | null>(null);
  const [status, setStatus] = useState<GoogleStatus | null>(null);
  const [week, setWeek] = useState<WeekPlan | null>(null);
  const [weekStart, setWeekStart] = useState(() => mondayOf(new Date()));
  const flow = usePlanFlow(weekStart, setWeekStart);
  const [showFull, setShowFull] = useState(false);
  const [planOpen, setPlanOpen] = useState<HTMLElement | null>(null);
  const [opened, setOpened] = useState<Recipe | null>(null);
  /** The week being edited (its Monday), or null. */
  const [editing, setEditing] = useState<string | null>(null);
  const [addOn, setAddOn] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showSetup, setShowSetup] = useState(true);
  const [hiddenCalendars, setHiddenCalendars] = useState<Set<string>>(() =>
    readLocalHiddenCalendars(),
  );

  const startIso = useMemo(() => toIsoDate(weekStart), [weekStart]);
  const todayIso = useMemo(() => toIsoDate(new Date()), []);

  useEffect(() => {
    let cancelled = false;
    apiFetch("/api/settings")
      .then(async (res) => {
        if (!res.ok) return;
        const data = await res.json();
        const fromProfile: string[] = Array.isArray(data.inactive_calendar_ids)
          ? data.inactive_calendar_ids.filter(
              (x: unknown): x is string => typeof x === "string" && !!x.trim(),
            )
          : [];
        const local = readLocalHiddenCalendars();
        // Prefer saved profile; if empty, migrate any local-only hides once.
        const merged: Set<string> =
          fromProfile.length > 0
            ? new Set<string>(fromProfile)
            : local.size > 0
              ? local
              : new Set<string>();
        if (cancelled) return;
        setHiddenCalendars(merged);
        writeLocalHiddenCalendars(merged);
        if (fromProfile.length === 0 && local.size > 0) {
          void persistInactiveCalendars(merged).catch(() => {
            /* keep local cache if profile save fails */
          });
        }
      })
      .catch(() => {
        /* keep local cache */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const loadSequence = useRef(0);
  const wantWeek = useRef(false);
  const load = useCallback(async () => {
    const sequence = ++loadSequence.current;
    setBusy(true);
    setError(null);
    try {
      const statusRes = await apiFetch("/api/calendar/google/status");
      if (!statusRes.ok) {
        setShowSetup(true);
        throw new Error(
          statusRes.status === 404
            ? "Calendar API routes missing — restart the backend (uvicorn)."
            : await statusRes.text(),
        );
      }
      const nextStatus = (await statusRes.json()) as GoogleStatus;
      if (sequence !== loadSequence.current) return;
      setStatus(nextStatus);
      setShowSetup(!nextStatus.configured);

      // The week's events only feed the full calendar, which is collapsed until asked for.
      if (!wantWeek.current) return;
      const weekRes = await apiFetch(
        `/api/calendar/week?start=${encodeURIComponent(startIso)}`,
      );
      if (!weekRes.ok) {
        const body = await weekRes.json().catch(() => null);
        throw new Error(body?.detail || (await weekRes.text()));
      }
      const nextWeek = (await weekRes.json()) as WeekPlan;
      if (sequence === loadSequence.current) setWeek(nextWeek);
    } catch (err) {
      if (sequence !== loadSequence.current) return;
      setError(err instanceof Error ? err.message : "Failed to load calendar");
    } finally {
      if (sequence === loadSequence.current) setBusy(false);
    }
  }, [startIso]);

  useEffect(() => {
    wantWeek.current = showFull;
    void load();
  }, [load, showFull]);

  useEffect(() => {
    const flag = searchParams.get("google");
    if (!flag) return;
    if (flag === "connected") {
      setMessage("Google Calendar connected.");
    } else if (flag === "error") {
      setError(
        searchParams.get("detail") ||
          "Google Calendar connection failed. Try again.",
      );
    }
    setSearchParams({}, { replace: true });
  }, [searchParams, setSearchParams]);

  useEffect(() => {
    if (flow.added) void load();
  }, [flow.added, load]);

  const connected = Boolean(status?.connected || week?.connected);
  const configured = status?.configured ?? false;
  const setupVisible = showSetup || !configured;
  const redirectUri =
    status?.redirect_uri ||
    "http://127.0.0.1:8765/api/calendar/google/callback";

  async function onConnect() {
    if (!configured) {
      setShowSetup(true);
      setMessage("Finish the one-time Google setup below, then connect.");
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const res = await apiFetch("/api/calendar/google/auth-url");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setShowSetup(true);
        throw new Error(
          typeof data.detail === "string"
            ? data.detail
            : "Google Calendar isn’t set up yet.",
        );
      }
      window.location.href = data.url as string;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Connect failed");
      setBusy(false);
    }
  }

  async function onDisconnect() {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const res = await apiFetch("/api/calendar/google", { method: "DELETE" });
      if (!res.ok) throw new Error(await res.text());
      setMessage("Disconnected Google Calendar.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Disconnect failed");
      setBusy(false);
    }
  }

  const days = useMemo(() => {
    return Array.from({ length: 7 }, (_, i) =>
      toIsoDate(addDays(weekStart, i)),
    );
  }, [weekStart]);

  const hours = useMemo(
    () =>
      Array.from(
        { length: DAY_END_HOUR - DAY_START_HOUR },
        (_, i) => DAY_START_HOUR + i,
      ),
    [],
  );

  const calendarLegend = useMemo(() => {
    const seen = new Map<
      string,
      { id: string; name: string; color: string; visible: boolean }
    >();
    for (const ev of week?.events || []) {
      const id = ev.calendar_id || ev.calendar_name || "calendar";
      if (seen.has(id)) continue;
      seen.set(id, {
        id,
        name: ev.calendar_name || "Calendar",
        color: ev.calendar_color || "#3f6b45",
        visible: !hiddenCalendars.has(id),
      });
    }
    return [...seen.values()].sort((a, b) => a.name.localeCompare(b.name));
  }, [week, hiddenCalendars]);

  // Focus the dinner hours without hiding morning events or resetting manual scrolling.
  useLayoutEffect(() => {
    const scroller = timetableRef.current;
    const body = timetableBodyRef.current;
    if (!scroller || !body || !connected || !week) {
      initializedCalendar.current = null;
      return;
    }
    const headerHeight = scroller.querySelector<HTMLElement>(".plan-timetable-head")?.offsetHeight ?? 0;
    const bodyTop = body.getBoundingClientRect().top - scroller.getBoundingClientRect().top
      - scroller.clientTop + scroller.scrollTop;
    const positionAt = (minutes: number) => bodyTop + (minutes - DAY_START_HOUR * 60) * PX_PER_HOUR / 60;
    const scrollToMinute = (minutes: number) => {
      scroller.scrollTop = Math.max(0, positionAt(Math.max(DAY_START_HOUR * 60, minutes)) - headerHeight);
    };

    if (initializedCalendar.current !== scroller) {
      initializedCalendar.current = scroller;
      scrollToMinute(14 * 60);
    }
  }, [connected, week, showFull]);

  const byDay = useMemo(() => {
    const map = new Map<
      string,
      { allDay: CalendarEvent[]; timed: CalendarEvent[] }
    >();
    for (const day of days) map.set(day, { allDay: [], timed: [] });
    for (const ev of week?.events || []) {
      const calId = ev.calendar_id || ev.calendar_name || "calendar";
      if (hiddenCalendars.has(calId)) continue;
      const key = eventDayKey(ev);
      const bucket = map.get(key);
      if (!bucket) continue;
      if (ev.all_day) bucket.allDay.push(ev);
      else bucket.timed.push(ev);
    }
    // Draft: what "Add to calendar" would create (dashed on the calendar until it's added).
    const draft = flow.added ? [] : (flow.run?.plan?.meals ?? []).filter((m) => isPostable(m) && !flow.scheduled.has(m.date)).flatMap(eventsFor);
    for (const [n, e] of draft.entries()) {
      const event: CalendarEvent = { id: `draft:${n}`, title: e.title || `Cook: ${e.meal_name}`, start: e.start, end: e.end, all_day: false, proposed: true };
      map.get(eventDayKey(event))?.timed.push(event);
    }
    return map;
  }, [days, week, hiddenCalendars, flow.run, flow.added, flow.scheduled]);

  function toggleCalendar(id: string) {
    setHiddenCalendars((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      writeLocalHiddenCalendars(next);
      void persistInactiveCalendars(next).catch((err: Error) => {
        setError(err.message || "Could not save calendar visibility");
      });
      return next;
    });
  }

  const gridHeight = (DAY_END_HOUR - DAY_START_HOUR) * PX_PER_HOUR;

  const settingsMenu = (
    <details className="plan-settings-menu">
      <summary>Calendar settings <span aria-hidden="true">▾</span></summary>
      <div className="plan-settings-popover">
        <strong>{connected ? "Google Calendar connected" : "Google Calendar not connected"}</strong>
        {connected && (status?.email || week?.email) && (
    <p className="plan-connected-hint">
      Connected as {status?.email || week?.email}
      {busy ? " · Refreshing…" : ""}
    </p>
        )}

        {calendarLegend.length > 0 && (
    <div className="plan-legend-block">
      <p className="plan-legend-hint">
        Click a calendar to mark it inactive — stays saved on your profile
      </p>
      <ul className="plan-legend">
        {calendarLegend.map((cal) => (
          <li key={cal.id}>
            <button
              type="button"
              className={`plan-legend-toggle${cal.visible ? "" : " is-off"}`}
              onClick={() => toggleCalendar(cal.id)}
              aria-pressed={cal.visible}
            >
              <span
                className="plan-legend-swatch"
                style={{ background: cal.color }}
              />
              {cal.name}
            </button>
          </li>
        ))}
      </ul>
    </div>
        )}

    <div className="settings-actions">
      {!connected ? (
        <button
          type="button"
          disabled={busy}
          onClick={() => void onConnect()}
        >
          Connect Google Calendar
        </button>
      ) : (
        <button
          type="button"
          className="text-btn danger"
          disabled={busy}
          onClick={() => void onDisconnect()}
        >
          Disconnect
        </button>
      )}
      {!setupVisible && (
        <button
          type="button"
          className="text-btn"
          disabled={busy}
          onClick={() => setShowSetup(true)}
        >
          One-time Google setup
        </button>
      )}
    </div>            </div>
    </details>
  );

  const today = isoDate(new Date());
  const draft = flow.run?.plan ?? null;
  const inEdit = editing === flow.start && flow.days.length > 0;
  // Never edit a week whose meals couldn't be read: it would look empty.
  const unread = flow.week?.events_loaded === false;
  const canEdit = connected && !inEdit && !unread && !flow.planning && !flow.adding && flow.days.some((d) => d.date >= today && (d.events?.length ?? 0) > 0);
  const cards = buildCards({ start: flow.start, days: flow.days, plan: flow.run?.plan ?? null, added: flow.scheduled, budget: flow.budgetWeek, today, timezone: flow.timezone });
  const empty = flow.days.length > 0 && !hasPlanned(cards) && !flow.run;
  const planButton = (
    <button type="button" className="plan-btn plan-btn--big" onClick={(e) => setPlanOpen(e.currentTarget)}
      disabled={flow.planning || flow.adding || !connected || !flow.days.some((d) => d.label !== "past")}
      title={connected ? undefined : "Connect your calendar first"}>
      {flow.run?.plan && !flow.added ? "Plan again" : "Plan my week"}
    </button>
  );

  async function openRecipe(recipeId: string) {
    const path = ownerOf(recipeId) === "shared" ? `/api/recipes/shared/${encodeURIComponent(recipeId)}` : `/api/recipes/${encodeURIComponent(recipeId)}`;
    const res = await apiFetch(path);
    if (res.ok) setOpened((await res.json()) as Recipe);
    else setError("That recipe isn't in your library any more.");
  }

  return (
    <AuthGate eyebrow="Plan" title="This week">
      <section className="page-panel plan-page">

        {setupVisible && (
          <GoogleSetupGuide
            id="google-setup"
            redirectUri={redirectUri}
            configured={configured}
            busy={busy}
            onBusyChange={setBusy}
            onSaved={(next) => {
              setStatus(next);
              setShowSetup(false);
              setMessage("Google app setup saved. You can connect your calendar now.");
            }}
            onError={(msg) => {
              setError(msg);
              if (msg === null) setMessage(null);
            }}
            onCancel={() => setShowSetup(false)}
          />
        )}

        {message && <p className="settings-status">{message}</p>}
        {error && <p className="inline-notice">{error}</p>}

        <div className="plan-flow plan-flow--wide">
          <WeekHeader
            start={flow.start}
            today={today}
            days={flow.days}
            busy={flow.planning || flow.adding}
            onPrev={() => setWeekStart((d) => addDays(d, -7))}
            onNext={() => setWeekStart((d) => addDays(d, 7))}
            actions={<>{settingsMenu}{canEdit ? <button type="button" className="plan-btn plan-btn--quiet" onClick={() => { setAddOn(null); setEditing(flow.start); }}>Edit week</button> : null}{inEdit ? null : planButton}</>}
          />
          {unread ? <p className="plan-notice" role="alert">Thyme couldn't read the meals on your calendar, so this week may look empty and editing is off. Reload to try again.</p> : null}
          <SummaryBar cards={cards} budget={flow.budgetWeek} week={flow.start} draft={draft?.budget ?? null} showFull={showFull} onToggleFull={() => setShowFull(!showFull)}>
          {showFull ? (
          <section id="plan-full-calendar" className="plan-calendar-pane" aria-label="Weekly calendar">
        <div className="plan-toolbar">
          <div className="plan-week-nav">
            <button
              type="button"
              className="text-btn"
              disabled={busy}
              onClick={() => setWeekStart((d) => addDays(d, -7))}
            >
              ← Prev
            </button>
            <span className="plan-week-label">
              Week of {formatDayHeading(startIso)}
            </span>
            <button
              type="button"
              className="text-btn"
              disabled={busy}
              onClick={() => setWeekStart((d) => addDays(d, 7))}
            >
              Next →
            </button>
            <button
              type="button"
              className="text-btn"
              disabled={busy}
              onClick={() => setWeekStart(mondayOf(new Date()))}
            >
              Today
            </button>
          </div>


        </div>

        {configured && !connected && !setupVisible && (
          <p className="plan-connected-hint">
            Click Connect, choose your Google account, and allow calendar
            access.
          </p>
        )}

        {connected && week && (
          <div ref={timetableRef} className="plan-timetable" tabIndex={0} aria-label="Scrollable weekly calendar">
            <div className="plan-timetable-head">
              <div className="plan-time-gutter" />
              {days.map((day) => (
                <div
                  key={day}
                  className={`plan-day-head${day === todayIso ? " is-today" : ""}`}
                >
                  {formatDayHeading(day)}
                </div>
              ))}
            </div>

            <div className="plan-allday-row">
              <div className="plan-time-gutter">
                <span>All day</span>
              </div>
              {days.map((day) => {
                const allDay = byDay.get(day)?.allDay || [];
                return (
                  <div key={day} className="plan-allday-cell">
                    {allDay.map((ev) => (
                      <div
                        key={ev.id}
                        className="plan-allday-event"
                        style={{
                          background: ev.calendar_color || "#3f6b45",
                        }}
                        title={`${ev.title}${ev.calendar_name ? ` · ${ev.calendar_name}` : ""}`}
                      >
                        {ev.title}
                      </div>
                    ))}
                  </div>
                );
              })}
            </div>

            <div ref={timetableBodyRef} className="plan-timetable-body">
              <div className="plan-time-gutter" style={{ height: gridHeight }}>
                {hours.map((hour) => (
                  <div
                    key={hour}
                    className="plan-hour-label"
                    style={{ height: PX_PER_HOUR }}
                  >
                    {formatHourLabel(hour)}
                  </div>
                ))}
              </div>

              {days.map((day) => {
                const timed = layoutTimedEvents(byDay.get(day)?.timed || []);
                return (
                  <div
                    key={day}
                    className={`plan-day-column${day === todayIso ? " is-today" : ""}`}
                    style={{ height: gridHeight }}
                  >
                    {hours.map((hour) => (
                      <div
                        key={hour}
                        className="plan-hour-line"
                        style={{ top: (hour - DAY_START_HOUR) * PX_PER_HOUR }}
                      />
                    ))}
                    {timed.map((layout) => {
                      const ev = layout.event;
                      return (
                        <div
                          key={ev.id}
                          className={`plan-timed-event${ev.proposed ? " is-proposed" : ev.title.startsWith("Cook: ") ? " is-cooking" : ""}`}
                          style={timedEventStyle(layout)}
                          title={`${formatEventTime(ev)} · ${ev.title}${ev.calendar_name ? ` · ${ev.calendar_name}` : ""}`}
                        >
                          <span className="plan-timed-event-time">
                            {formatEventTime(ev)}
                          </span>
                          <span className="plan-timed-event-title">
                            {ev.title}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                );
              })}
            </div>
          </div>
        )}
            <div className="plan-preview-key"><span><i className="key-proposed" /> Proposed meals</span><span><i className="key-cooking" /> Scheduled cooking</span><span>Other events use calendar colors</span></div>
          </section>
          ) : null}
          </SummaryBar>
          {empty && !inEdit ? (
            <EmptyWeek actions={<>{planButton}{connected && !unread ? <p className="week-empty__yourself"><button type="button" className="plan-link" onClick={() => { setAddOn(null); setEditing(flow.start); }}>or add meals yourself</button></p> : null}</>} />
          ) : null}
          {inEdit ? (
            <EditWeek key={flow.start} start={flow.start} days={flow.days} today={today} timezone={flow.timezone} cards={cards} recipes={flow.recipes}
              onClose={() => setEditing(null)} onSaved={() => { flow.reread(); void load(); }} onCleared={flow.startOver}
              onEatingOut={(date, out) => void flow.markEatingOut(date, out)} addOn={addOn} />
          ) : (<>
          {flow.run && !draft ? <Progress /> : null}
          {draft ? <DraftBar flow={flow} plan={draft} /> : null}
          <DayCards cards={cards} recipes={flow.recipes} onOpen={(id) => void openRecipe(id)}
            onEatingOut={!flow.days.length || flow.planning || flow.adding ? undefined : (date, out) => void flow.markEatingOut(date, out)}
            onAdd={connected && !unread && !flow.planning && !flow.adding ? (date) => { setAddOn(date); setEditing(flow.start); } : undefined}
            extra={draft ? (card) => <DraftCardActions flow={flow} plan={draft} date={card.date} /> : undefined} />
          {draft ? <DraftNotes flow={flow} plan={draft} /> : null}
          </>)}
          {flow.failure && !flow.run ? <p className="plan-notice" role="alert">{flow.failure}</p> : null}
          {planOpen && flow.days.length ? (
            <PlanWizard
              days={flow.days}
              defaults={{ household: flow.week?.defaults.household ?? 4, weeklyBudget: flow.week?.defaults.weekly_budget ?? null,
                spent: flow.budgetWeek?.budget?.estimated_total ?? 0, calendar: connected }}
              recipes={flow.recipes}
              returnTo={planOpen}
              onClose={() => setPlanOpen(null)}
              onSubmit={(choices) => {
                setPlanOpen(null);
                const ids = new Map(flow.recipes.map((r) => [r.title.toLowerCase(), r.recipe_id]));
                const { settings, message: text, said } = toRequest(choices, flow.days, ids);
                void flow.planWith(settings, text, said);
              }}
            />
          ) : null}
          {!connected ? (
            <p className="plan-quiet">
              <button type="button" className="plan-link" onClick={() => {
                setShowSetup(true);
                window.setTimeout(() => document.getElementById("google-setup")?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
              }}>Connect your calendar to plan around busy nights</button>
            </p>
          ) : null}
        </div>
        <RecipeDrawer recipe={opened} onClose={() => setOpened(null)} marksEnabled marksOwner={opened ? ownerOf(opened.recipe_id) : "me"}
          readOnly={opened ? ownerOf(opened.recipe_id) === "shared" : false} onUpdated={setOpened} />
      </section>
    </AuthGate>
  );
}
