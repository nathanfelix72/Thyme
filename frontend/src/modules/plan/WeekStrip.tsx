import type { ReactNode } from "react";
import { DRAFT_NOTE, freeText, labelWord, parseDate, shortDate, weekSummary, weekdayShort } from "./planView.ts";
import type { WeekDay } from "./planView.ts";

/** The week at a glance: each evening's free time, and the meals once there's a plan (dashed = draft, solid = on the calendar). */
export function WeekStrip({
  start, days, connected, planned, onPrev, onNext, onToday, settings, onHelp, busy,
}: {
  start: string;
  days: WeekDay[];
  connected: boolean;
  /** date -> the meal planned that night; solid once it's on the calendar, dashed while it's a draft. */
  planned: Map<string, { title: string; solid: boolean }>;
  onPrev: () => void;
  onNext: () => void;
  onToday: () => void;
  settings: ReactNode;
  onHelp: () => void;
  busy: boolean;
}) {
  const tiles: WeekDay[] = days.length
    ? days
    : Array.from({ length: 7 }, (_, i) => {
        const d = parseDate(start);
        d.setDate(d.getDate() + i);
        const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
        return { date: iso, label: "unknown" as const, free_minutes: null };
      });
  const summary = weekSummary(days);
  const hasDraft = [...planned.values()].some((m) => !m.solid);
  return (
    <section className="plan-strip" aria-label="Your week">
      <div className="plan-strip__head">
        <div className="plan-strip__title">
          <h2>Week of {shortDate(start)}</h2>
          <div className="plan-strip__nav">
            <button type="button" aria-label="Previous week" onClick={onPrev} disabled={busy}>←</button>
            <button type="button" aria-label="Next week" onClick={onNext} disabled={busy}>→</button>
            <button type="button" className="plan-strip__today" onClick={onToday} disabled={busy}>Today</button>
          </div>
        </div>
        {settings}
      </div>
      <ol className="plan-strip__days">
        {tiles.map((d) => {
          const entry = planned.get(d.date);
          const meal = entry?.title;
          const word = labelWord(d.label);
          const free = freeText(d);
          return (
            <li
              key={d.date}
              className={`plan-tile is-${d.label}${entry ? (entry.solid ? " has-meal is-solid" : " has-meal is-draft") : ""}`}
              aria-label={`${parseDate(d.date).toLocaleDateString("en-US", { weekday: "long" })}${word ? `, ${word}` : ""}${meal ? `, ${meal}` : ""}`}
            >
              <span className="plan-tile__day">{weekdayShort(d.date)}</span>
              {word ? <span className="plan-tile__label">{word}</span> : null}
              {free ? <span className="plan-tile__free">{free}</span> : null}
              {meal ? <span className="plan-tile__meal" title={meal}>{meal}</span> : null}
            </li>
          );
        })}
      </ol>
      <p className="plan-strip__summary">
        {summary}
        {hasDraft ? ` ${DRAFT_NOTE}` : ""}
      </p>
      {!connected ? (
        <p className="plan-strip__connect">
          <button type="button" className="plan-link" onClick={onHelp}>Connect your calendar to plan around busy nights</button>
        </p>
      ) : null}
    </section>
  );
}
