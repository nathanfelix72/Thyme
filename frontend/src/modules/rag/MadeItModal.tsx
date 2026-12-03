import { useState } from "react";
import { createPortal } from "react-dom";
import { StarRating } from "./RecipeMarks";
import type { MadeRecipe } from "./RecipeMarks";

type Difficulty = "easy" | "medium" | "hard";

export function MadeItModal({
  recipe,
  showDifficulty = false,
  showTime = false,
  showRating = false,
  onSubmit,
  onClose,
  busy,
}: {
  recipe: MadeRecipe;
  /** Only offered when the recipe doesn't already have that field (or a rating). */
  showDifficulty?: boolean;
  showTime?: boolean;
  showRating?: boolean;
  onSubmit: (data: {
    servings?: number | null;
    notes?: string;
    difficulty?: Difficulty;
    total_time_minutes?: number;
    rating?: number;
  }) => Promise<void>;
  onClose: () => void;
  busy: boolean;
}) {
  const [servings, setServings] = useState<string>(
    recipe.servings_are_people && recipe.servings ? String(recipe.servings) : ""
  );
  const [notes, setNotes] = useState("");
  const [difficulty, setDifficulty] = useState<"" | Difficulty>("");
  const [totalTimeMinutes, setTotalTimeMinutes] = useState("");
  const [rating, setRating] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await onSubmit({
        servings: servings ? Number(servings) : null,
        notes: notes.trim() || undefined,
        difficulty: showDifficulty && difficulty ? difficulty : undefined,
        total_time_minutes: showTime && totalTimeMinutes ? Number(totalTimeMinutes) : undefined,
        rating: showRating && rating != null ? rating : undefined,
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
          {showRating ? (
            <div className="modal-field">
              Your rating
              <StarRating value={rating} onChange={setRating} disabled={busy} />
            </div>
          ) : null}

          {showDifficulty ? (
            <label className="modal-field">
              Difficulty
              <select
                value={difficulty}
                onChange={(e) => setDifficulty(e.target.value as "" | Difficulty)}
                disabled={busy}
              >
                <option value="">—</option>
                <option value="easy">Easy</option>
                <option value="medium">Medium</option>
                <option value="hard">Hard</option>
              </select>
            </label>
          ) : null}

          {showTime ? (
            <label className="modal-field">
              Total time (minutes)
              <input
                type="number"
                min={1}
                max={1440}
                value={totalTimeMinutes}
                onChange={(e) => setTotalTimeMinutes(e.target.value)}
                placeholder="Optional"
                disabled={busy}
              />
            </label>
          ) : null}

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
