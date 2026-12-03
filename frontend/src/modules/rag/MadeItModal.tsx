import { useState } from "react";
import { createPortal } from "react-dom";
import type { MadeRecipe } from "./RecipeMarks";

export function MadeItModal({
  recipe,
  onSubmit,
  onClose,
  busy,
}: {
  recipe: MadeRecipe;
  onSubmit: (data: { servings?: number | null; notes?: string }) => Promise<void>;
  onClose: () => void;
  busy: boolean;
}) {
  const [servings, setServings] = useState<string>(
    recipe.servings_are_people && recipe.servings ? String(recipe.servings) : ""
  );
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await onSubmit({
        servings: servings ? Number(servings) : null,
        notes: notes.trim() || undefined,
      });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save");
    }
  }

  const content = (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-content" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h3>I made this</h3>
          <button
            type="button"
            className="text-btn"
            onClick={onClose}
            disabled={busy}
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)}>
          <label className="modal-field">
            Servings made
            <input
              type="number"
              min={1}
              max={99}
              value={servings}
              onChange={(e) => setServings(e.target.value)}
              placeholder="Optional"
              disabled={busy}
            />
            <span className="field-hint">How many people/servings did you make?</span>
          </label>

          <label className="modal-field">
            Notes
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="How did it go? Any changes you made?"
              rows={3}
              disabled={busy}
              maxLength={500}
            />
            <span className="field-hint">{notes.length}/500</span>
          </label>

          {error && <p className="assist-error">{error}</p>}

          <div className="modal-actions">
            <button
              type="button"
              className="text-btn"
              onClick={onClose}
              disabled={busy}
            >
              Cancel
            </button>
            <button type="submit" className="primary-btn" disabled={busy}>
              {busy ? "Saving…" : "Mark as made"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );

  return createPortal(content, document.body);
}
