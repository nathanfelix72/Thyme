import { useState } from "react";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "./helpers";
import { STICKER_KINDS, STICKER_LABELS } from "./illustrations/kinds.ts";
import { placeholderKind, StickerIcon } from "./Placeholders";
import type { PlaceholderKind } from "./Placeholders";
import type { Recipe } from "./types";

/**
 * "Change illustration" for recipes I own: a grid of the 15 stickers. Choosing one saves it as the
 * recipe's own choice (dish_type_user, which beats the AI's pick); "Reset to automatic" clears it.
 */
export function IllustrationPicker({ recipe, onChanged }: { recipe: Recipe; onChanged: (next: Recipe) => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = placeholderKind(recipe);
  const chosen = Boolean(recipe.dish_type_user);

  async function save(value: PlaceholderKind | null) {
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/api/recipes/${encodeURIComponent(recipe.recipe_id)}`, {
        method: "PUT",
        body: JSON.stringify({ dish_type_user: value }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not change the illustration"));
      onChanged(data as Recipe);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not change the illustration");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="illustration-picker">
      <button
        type="button"
        className="text-btn"
        aria-expanded={open}
        aria-controls="illustration-grid"
        onClick={() => setOpen((v) => !v)}
      >
        {open ? "Hide illustrations" : "Change illustration"}
      </button>
      {open ? (
        <div id="illustration-grid" role="group" aria-label="Choose an illustration">
          <div className="illustration-grid">
            {STICKER_KINDS.map((kind) => (
              <button
                key={kind}
                type="button"
                className="illustration-option"
                aria-pressed={kind === current}
                disabled={busy}
                onClick={() => void save(kind)}
              >
                <StickerIcon kind={kind} />
                <span>{STICKER_LABELS[kind]}</span>
              </button>
            ))}
          </div>
          <div className="illustration-footer">
            <span className="field-hint">{chosen ? "You chose this illustration." : "Picked automatically."}</span>
            {chosen ? (
              <button type="button" className="text-btn" disabled={busy} onClick={() => void save(null)}>
                Reset to automatic
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
      {error ? (
        <p className="assist-error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
