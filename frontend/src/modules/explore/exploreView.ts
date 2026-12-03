// Pure helpers for the Explore page: greeting, "This week" card wording, the leftovers strip, the chat's
// context, and clearing the old saved-chats key. Kept free of React so `npm test` covers them.

export function firstName(displayName: string | null | undefined): string | null {
  const first = (displayName ?? "").trim().split(/\s+/)[0];
  return first || null;
}

export function greeting(displayName: string | null | undefined): string {
  const name = firstName(displayName);
  return name ? `What sounds good tonight, ${name}?` : "What sounds good tonight?";
}

// ---- the week ------------------------------------------------------------------------------------------------

export function isoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** The Monday on or before `d`: the Plan and Budget pages' weeks run Monday to Sunday. */
export function weekStart(d: Date = new Date()): string {
  const out = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  out.setDate(out.getDate() - ((out.getDay() + 6) % 7));
  return isoDate(out);
}

export type WeekData = {
  events: unknown[];
  budget?: { status?: string; budget?: number | null; estimated_total?: number | null } | null;
};

export type ThisWeek =
  | { kind: "empty" }
  | { kind: "planned"; dinners: number; label: string; spent: number | null; budget: number | null; percent: number | null };

export function money(value: number): string {
  const rounded = Math.round(value * 100) / 100;
  return Number.isInteger(rounded) ? `$${rounded.toLocaleString("en-US")}` : `$${rounded.toFixed(2)}`;
}

/** "3 dinners planned · $86 of $120" with a bar share; just the count when there's no budget; "empty" with no dinners. */
export function thisWeek(week: WeekData | null | undefined): ThisWeek {
  const dinners = week?.events?.length ?? 0;
  if (dinners === 0) return { kind: "empty" };
  const noun = `${dinners} ${dinners === 1 ? "dinner" : "dinners"} planned`;
  const b = week?.budget;
  const budget = b && b.budget && b.budget > 0 ? b.budget : null;
  const spent = b && b.status === "ok" && b.estimated_total != null ? b.estimated_total : null;
  if (budget && spent != null) {
    return { kind: "planned", dinners, label: `${noun} · ${money(spent)} of ${money(budget)}`, spent, budget, percent: Math.max(0, Math.min(100, Math.round((spent / budget) * 100))) };
  }
  return { kind: "planned", dinners, label: noun, spent: null, budget: null, percent: null };
}

// ---- leftovers strip -------------------------------------------------------------------------------------------

export type PantryEntry = { id: string; name: string; kind?: string | null; servings?: number | null; use_by?: string | null; expired?: boolean; expected?: boolean };
export const LEFTOVER_STRIP_MAX = 2;

function parse(date: string): Date {
  const [y, m, d] = date.split("-").map(Number);
  return new Date(y, m - 1, d);
}

/** "today", "tomorrow", or the weekday ("Fri"). */
export function useByDay(useBy: string, today: string): string {
  const days = Math.round((parse(useBy).getTime() - parse(today).getTime()) / 86400000);
  if (days <= 0) return "today";
  if (days === 1) return "tomorrow";
  return parse(useBy).toLocaleDateString("en-US", { weekday: "short" });
}

/** Coming days of this week (today to Sunday) with no dinner. Lunches don't count. */
export function openNights(events: unknown[], today: string): number {
  const taken = new Set((events as { date?: string; extra?: string | null }[]).filter((e) => e.extra !== "lunch").map((e) => e.date));
  const [y, m, d] = today.split("-").map(Number);
  const day = new Date(y, m - 1, d);
  const sunday = (7 - day.getDay()) % 7;
  return Array.from({ length: sunday + 1 }, (_, i) => isoDate(new Date(y, m - 1, d + i))).filter((date) => !taken.has(date)).length;
}

/** A use-by date this many days away (or fewer) says "Use soon". */
export const USE_SOON_DAYS = 2;

export type LeftoverLine = { id: string; text: string; name: string; detail: string; soon: boolean };

/** Leftovers still good (not expired, already made), soonest use-by first: at most two shown, the rest counted. */
export function leftoversStrip(items: PantryEntry[], today: string): { shown: LeftoverLine[]; more: number } {
  const usable = items
    .filter((i) => i.kind === "leftover" && !i.expired && !i.expected && i.use_by && i.use_by >= today)
    .sort((a, b) => (a.use_by as string).localeCompare(b.use_by as string) || a.name.localeCompare(b.name));
  const shown = usable.slice(0, LEFTOVER_STRIP_MAX).map((i) => {
    const detail = `${i.servings ?? "?"} ${i.servings === 1 ? "serving" : "servings"} · use by ${useByDay(i.use_by as string, today)}`;
    const soon = (parse(i.use_by as string).getTime() - parse(today).getTime()) / 86400000 <= USE_SOON_DAYS;
    return { id: i.id, text: `${i.name} · ${detail}`, name: i.name, detail, soon };
  });
  return { shown, more: Math.max(0, usable.length - shown.length) };
}

// ---- the conversation ----------------------------------------------------------------------------------------------

export type ChatTurn = { role: "user" | "assistant"; text: string };
export const CONTEXT_TURNS = 12;
export const CONTEXT_CHARS = 12000;

/** The earlier turns the backend gets as context: exactly the Find chat's: the last 12, each cut at 12,000 characters. */
export function chatHistory(turns: ChatTurn[]): { role: "user" | "assistant"; content: string }[] {
  return turns.slice(-CONTEXT_TURNS).map(({ role, text }) => ({ role, content: text.slice(0, CONTEXT_CHARS) }));
}

export const OLD_CHAT_KEY_PREFIX = "thyme.find.conversations.";

/** Delete the saved Find conversations (any user) the old page left in the browser. Returns how many were removed. */
export function clearOldFindChats(storage: Pick<Storage, "length" | "key" | "removeItem">): number {
  const stale: string[] = [];
  for (let i = 0; i < storage.length; i += 1) {
    const key = storage.key(i);
    if (key && key.startsWith(OLD_CHAT_KEY_PREFIX)) stale.push(key);
  }
  stale.forEach((key) => storage.removeItem(key));
  return stale.length;
}

export const SUGGESTIONS = ["Use up my leftovers", "Meatless dinner", "Something cozy", "Kid friendly"] as const;
