// The draft plan and its conversation, kept in this browser (per account, per week) until it's added to the
// calendar or "Start over" is clicked, so leaving the Plan page doesn't lose it. Free of React for `npm test`.
import type { FailedEvent } from "./addEvents.ts";
import type { ChatTurn, MealPlan, PlanSettings } from "./planView.ts";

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

export type Draft = {
  run: Run;
  planId: string;
  /** Dates whose calendar events were all created. */
  scheduled: string[];
  /** Calendar events already created (eventKey), so a retry never repeats one. */
  posted: string[];
  /** Adding to the calendar has been attempted: the plan can't be edited any more. */
  locked: boolean;
  /** Events the last attempt couldn't create. */
  failed?: FailedEvent[];
};

export type DraftStore = Pick<Storage, "getItem" | "setItem" | "removeItem" | "key" | "length">;

const PREFIX = "thyme.plan.draft.";

export const draftKey = (user: string, week: string): string => `${PREFIX}${user}.${week}`;

/** The saved text as a draft; null when there's none, it's unreadable, or every night in it has gone by. */
export function parseDraft(raw: string | null, today: string): Draft | null {
  if (!raw) return null;
  try {
    const draft = JSON.parse(raw) as Draft;
    const dates = draft.run.settings.dates;
    if (!Array.isArray(draft.run.turns) || !Array.isArray(draft.scheduled) || !Array.isArray(draft.posted)) return null;
    if (draft.run.plan && !Array.isArray(draft.run.plan.meals)) return null;
    return dates.some((d) => d >= today) ? draft : null;
  } catch {
    return null;
  }
}

export function writeDraft(store: DraftStore, key: string, draft: Draft | null): void {
  try {
    if (draft) store.setItem(key, JSON.stringify(draft));
    else store.removeItem(key);
  } catch {
    /* storage full or blocked: the draft just won't survive leaving the page */
  }
}

/** Weeks (their Sunday) with a plan waiting, or being made right now, soonest first. */
export function draftWeeks(store: DraftStore, user: string, today: string, inFlight: (key: string) => boolean = () => false): string[] {
  const prefix = draftKey(user, "");
  const weeks: string[] = [];
  try {
    for (let i = 0; i < store.length; i++) {
      const key = store.key(i);
      const draft = key?.startsWith(prefix) ? parseDraft(store.getItem(key), today) : null;
      if (key && draft && (draft.run.plan || inFlight(key))) weeks.push(key.slice(prefix.length));
    }
  } catch {
    return [];
  }
  return weeks.sort();
}
