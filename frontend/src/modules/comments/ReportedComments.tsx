import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "../../lib/api";
import { formatCommentDate } from "./commentRules";
import type { RecipeComment } from "./RecipeComments";
import "./comments.css";

/** Admin page: comments that readers reported. Keep one (dismiss the reports) or delete it. */
export function ReportedComments() {
  const [items, setItems] = useState<RecipeComment[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    const res = await apiFetch("/api/admin/comment-reports");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not load reported comments.");
    setItems((data.comments ?? []) as RecipeComment[]);
  }, []);

  useEffect(() => { load().catch((err: Error) => setError(err.message)); }, [load]);

  async function act(comment: RecipeComment, action: "dismiss" | "delete") {
    setBusy(comment.comment_id); setError(null);
    try {
      const id = `${encodeURIComponent(comment.recipe_id)}/${encodeURIComponent(comment.comment_id)}`;
      const res = action === "dismiss"
        ? await apiFetch(`/api/admin/comment-reports/${id}/dismiss`, { method: "POST" })
        : await apiFetch(`/api/recipes/shared/${encodeURIComponent(comment.recipe_id)}/comments/${encodeURIComponent(comment.comment_id)}`, { method: "DELETE" });
      if (!res.ok && res.status !== 404) throw new Error("That didn't work. Try again.");
      setItems((prev) => (prev ?? []).filter((c) => c.comment_id !== comment.comment_id));
    } catch (err) { setError(err instanceof Error ? err.message : "That didn't work."); }
    finally { setBusy(null); }
  }

  return (
    <div className="stub-box" style={{ marginBottom: "1.25rem" }}>
      <p className="stub-label">Reported comments {items ? `(${items.length})` : ""}</p>
      {error ? <p className="settings-status">{error}</p> : null}
      {items && items.length === 0 ? <p>Nothing has been reported.</p> : null}
      <ul className="comment-list">
        {(items ?? []).map((comment) => (
          <li key={comment.comment_id}>
            <div className="comment-head">
              <strong>{comment.author}</strong>
              <span>on {comment.recipe_id}</span>
              <time dateTime={comment.created_at}>{formatCommentDate(comment.created_at)}</time>
              <span className="comment-reports">{comment.reports} {comment.reports === 1 ? "report" : "reports"}</span>
            </div>
            <p className="comment-text">{comment.text}</p>
            <div className="comment-actions">
              <button type="button" className="text-btn" disabled={busy === comment.comment_id} onClick={() => void act(comment, "dismiss")}>Keep it</button>
              <button type="button" className="text-btn" disabled={busy === comment.comment_id} onClick={() => { if (window.confirm("Delete this comment for everyone?")) void act(comment, "delete"); }}>Delete</button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
