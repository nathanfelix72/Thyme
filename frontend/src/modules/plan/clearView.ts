// The wording of "Clear upcoming plans". Free of React so `npm test` covers it.
export type UpcomingEvent = { event_id: string; title: string; start: string; date: string; event_type: string };

export function upcomingLine(event: UpcomingEvent, timezone: string): string {
  const when = new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone: timezone })
    .format(new Date(event.start));
  return `${when}: ${event.title}`;
}

export function clearLabel(events: number, drafts: number): string {
  const draft = drafts ? `${drafts} unfinished draft${drafts === 1 ? "" : "s"}` : "";
  if (!events) return `Discard ${draft}? Nothing is on your calendar.`;
  return `Delete these from your Google Calendar${draft ? ` and discard ${draft}` : ""}? This can't be undone. Your other events aren't touched.`;
}
