// Rules for Thyme library comments, mirrored from the server (recipes/comments.py), which is the authority:
// the browser only uses them to warn early and to count characters.

export const MAX_COMMENT_CHARS = 1000;
export const MIN_COMMENT_CHARS = 1;
const SHARED_PREFIX = "thyme-";

/** Only Thyme library recipes have comments. */
export const hasComments = (recipeId: string): boolean => recipeId.startsWith(SHARED_PREFIX);

// Control characters (except the line break), line/paragraph separators, soft hyphen, zero-width space,
// direction marks and overrides, word joiner / invisible operators and isolates, and the byte order mark.
// The zero-width joiners emoji sequences need (U+200C, U+200D) are allowed.
const FORBIDDEN = /[\u0000-\u0009\u000B-\u001F\u007F-\u009F\u00AD\u200B\u200E\u200F\u2028\u2029\u202A-\u202E\u2060-\u2069\uFEFF]/;

/** Line endings normalised, trimmed: what the server counts. */
export function normalizeComment(text: string): string {
  return text.replace(/\r\n?/g, "\n").trim();
}

export function commentLength(text: string): number {
  return Array.from(normalizeComment(text)).length;  // characters, not UTF-16 units
}

/** Why this can't be posted, or null. */
export function commentProblem(text: string): string | null {
  const body = normalizeComment(text);
  if (body.length < MIN_COMMENT_CHARS) return "Write a comment.";
  if (FORBIDDEN.test(body)) return "Comments can only contain plain text.";
  const n = commentLength(text);
  return n > MAX_COMMENT_CHARS ? `Comments can be up to ${MAX_COMMENT_CHARS} characters (${n} written).` : null;
}

/** "12/1000" */
export function counterLabel(text: string): string {
  return `${commentLength(text)}/${MAX_COMMENT_CHARS}`;
}

/** "just now", "5 min ago", "3 h ago", "Yesterday", "Mar 5" / "Mar 5, 2029". */
export function formatCommentDate(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "";
  const minutes = Math.floor((now.getTime() - then.getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 24) return `${Math.floor(minutes / 60)} h ago`;
  if (minutes < 60 * 48) return "Yesterday";
  return then.toLocaleDateString("en-US", { month: "short", day: "numeric", ...(then.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }) });
}
