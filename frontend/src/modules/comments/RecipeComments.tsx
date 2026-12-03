import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { apiFetch } from "../../lib/api";
import { MAX_COMMENT_CHARS, commentLength, commentProblem, counterLabel, formatCommentDate, normalizeComment } from "./commentRules";
import "./comments.css";

export type RecipeComment = {
  comment_id: string; recipe_id: string; author: string; text: string; created_at: string;
  mine: boolean; can_delete: boolean; reports?: number | null;
};
type Page = { comments: RecipeComment[]; next: string | null };

async function detail(res: Response, fallback: string): Promise<string> {
  const data = await res.json().catch(() => ({}));
  return typeof data.detail === "string" ? data.detail : fallback;
}

/**
 * Public comments on a Thyme library recipe (the drawer only shows this for library recipes). Everything a
 * comment contains is rendered as text, never HTML. Newest first, "Load more" for older ones.
 */
export function RecipeComments({ recipeId }: { recipeId: string }) {
  const base = `/api/recipes/shared/${encodeURIComponent(recipeId)}/comments`;
  const [comments, setComments] = useState<RecipeComment[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [text, setText] = useState("");
  const [posting, setPosting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (before?: string) => {
    const res = await apiFetch(before ? `${base}?before=${encodeURIComponent(before)}` : base);
    if (!res.ok) throw new Error(await detail(res, "Could not load comments."));
    return (await res.json()) as Page;
  }, [base]);

  useEffect(() => {
    let cancelled = false;
    setComments([]); setNext(null); setLoaded(false); setError(null); setText("");
    load().then((page) => { if (!cancelled) { setComments(page.comments); setNext(page.next); setLoaded(true); } })
      .catch((err: Error) => { if (!cancelled) { setError(err.message); setLoaded(true); } });
    return () => { cancelled = true; };
  }, [load]);

  async function loadMore() {
    if (!next) return;
    setLoadingMore(true); setError(null);
    try {
      const page = await load(next);
      setComments((prev) => [...prev, ...page.comments.filter((c) => !prev.some((p) => p.comment_id === c.comment_id))]);
      setNext(page.next);
    } catch (err) { setError(err instanceof Error ? err.message : "Could not load comments."); }
    finally { setLoadingMore(false); }
  }

  const problem = text ? commentProblem(text) : null;

  async function post(event: FormEvent) {
    event.preventDefault();
    const bad = commentProblem(text);
    if (bad) { setError(bad); return; }
    setPosting(true); setError(null);
    try {
      const res = await apiFetch(base, { method: "POST", body: JSON.stringify({ text: normalizeComment(text) }) });
      if (!res.ok) throw new Error(await detail(res, "Could not post your comment."));
      const created = (await res.json()) as RecipeComment;
      setComments((prev) => [created, ...prev]);
      setText("");
    } catch (err) { setError(err instanceof Error ? err.message : "Could not post your comment."); }
    finally { setPosting(false); }
  }

  async function remove(comment: RecipeComment) {
    if (!window.confirm(comment.mine ? "Delete your comment?" : `Delete ${comment.author}'s comment?`)) return;
    setError(null);
    try {
      const res = await apiFetch(`${base}/${encodeURIComponent(comment.comment_id)}`, { method: "DELETE" });
      if (!res.ok && res.status !== 404) throw new Error(await detail(res, "Could not delete that comment."));
      setComments((prev) => prev.filter((c) => c.comment_id !== comment.comment_id));
    } catch (err) { setError(err instanceof Error ? err.message : "Could not delete that comment."); }
  }

  async function report(comment: RecipeComment) {
    if (!window.confirm("Report this comment? It will be hidden for you and flagged for the Thyme admins.")) return;
    setError(null);
    try {
      const res = await apiFetch(`${base}/${encodeURIComponent(comment.comment_id)}/report`, { method: "POST" });
      if (!res.ok && res.status !== 404) throw new Error(await detail(res, "Could not report that comment."));
      setComments((prev) => prev.filter((c) => c.comment_id !== comment.comment_id));
    } catch (err) { setError(err instanceof Error ? err.message : "Could not report that comment."); }
  }

  const over = commentLength(text) > MAX_COMMENT_CHARS;
  return (
    <section className="cook-section recipe-comments" aria-label="Comments">
      <h3>Comments</h3>
      <p className="field-hint">Visible to everyone who uses Thyme. Plain text only.</p>
      <form className="comment-form" onSubmit={(e) => void post(e)}>
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={3}
          placeholder="Share a tip, a swap, or how it turned out…"
          aria-label="Write a comment"
          disabled={posting}
        />
        <div className="comment-form-row">
          <span className={`comment-counter${over ? " is-over" : ""}`} aria-live="polite">{counterLabel(text)}</span>
          <button type="submit" disabled={posting || !text.trim() || Boolean(problem)}>{posting ? "Posting…" : "Post comment"}</button>
        </div>
        {problem && text.trim() ? <p className="assist-error" role="alert">{problem}</p> : null}
      </form>
      {error ? <p className="assist-error" role="alert">{error}</p> : null}
      {!loaded ? <p className="field-hint">Loading comments…</p> : null}
      {loaded && comments.length === 0 && !error ? <p className="field-hint">No comments yet. Be the first.</p> : null}
      <ul className="comment-list">
        {comments.map((comment) => (
          <li key={comment.comment_id} className={comment.mine ? "is-mine" : ""}>
            <div className="comment-head">
              <strong>{comment.author}</strong>
              <time dateTime={comment.created_at} title={new Date(comment.created_at).toLocaleString()}>{formatCommentDate(comment.created_at)}</time>
              <span className="comment-actions">
                {!comment.mine ? <button type="button" className="text-btn" onClick={() => void report(comment)}>Report</button> : null}
                {comment.can_delete ? <button type="button" className="text-btn" onClick={() => void remove(comment)} aria-label={`Delete comment by ${comment.author}`}>Delete</button> : null}
              </span>
            </div>
            <p className="comment-text">{comment.text}</p>
          </li>
        ))}
      </ul>
      {next ? <button type="button" className="text-btn" disabled={loadingMore} onClick={() => void loadMore()}>{loadingMore ? "Loading…" : "Load more"}</button> : null}
    </section>
  );
}
