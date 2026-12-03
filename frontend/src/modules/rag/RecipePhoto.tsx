import { useRef, useState } from "react";
import type { DragEvent } from "react";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "./helpers";
import { IllustrationPicker } from "./IllustrationPicker";
import { RecipeImage } from "./RecipeImage";
import type { Recipe } from "./types";

const MAX_BYTES = 10 * 1024 * 1024;
const ACCEPT = "image/jpeg,image/png,image/webp,image/heic,image/heif,.jpg,.jpeg,.png,.webp,.heic,.heif";
const OK_EXT = /\.(jpe?g|png|webp|heic|heif)$/i;

/**
 * The drawer's hero picture. For recipes I own it also offers Add / Change / Remove photo and
 * drag-and-drop; the server re-checks everything (type, size, ownership) and strips metadata.
 */
export function RecipeHero({
  recipe,
  editable,
  illustrationEditable = editable,
  onChanged,
}: {
  recipe: Recipe;
  editable: boolean;
  illustrationEditable?: boolean;
  onChanged: (next: Recipe) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hasPhoto = Boolean(recipe.image_key || recipe.image_url);

  async function send(path: string, init: RequestInit, fallback: string) {
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(path, init);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, fallback));
      onChanged(data as Recipe);
    } catch (err) {
      setError(err instanceof Error ? err.message : fallback);
    } finally {
      setBusy(false);
    }
  }

  function upload(file: File | undefined) {
    if (!file) return;
    if (!OK_EXT.test(file.name) && !file.type.startsWith("image/")) {
      setError("Use a JPG, PNG, WebP or HEIC photo.");
      return;
    }
    if (file.size > MAX_BYTES) {
      setError("That photo is larger than 10 MB.");
      return;
    }
    const form = new FormData();
    form.append("file", file);
    void send(`/api/recipes/${encodeURIComponent(recipe.recipe_id)}/image`, { method: "POST", body: form }, "Could not upload the photo");
  }

  function onDrop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    if (editable && !busy) upload(event.dataTransfer.files[0]);
  }

  return (
    <div
      className={`recipe-hero${dragging ? " is-dragging" : ""}`}
      onDragOver={(e) => {
        if (!editable) return;
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={onDrop}
    >
      <RecipeImage recipe={recipe} variant="hero" />
      {editable ? (
        <div className="recipe-hero-actions">
          <input
            ref={input}
            type="file"
            accept={ACCEPT}
            hidden
            onChange={(e) => {
              upload(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
          <button type="button" className="drawer-action-btn" disabled={busy} onClick={() => input.current?.click()}>
            {busy ? "Working…" : hasPhoto ? "Change photo" : "Add photo"}
          </button>
          {hasPhoto ? (
            <button
              type="button"
              className="text-btn danger"
              disabled={busy}
              onClick={() =>
                void send(`/api/recipes/${encodeURIComponent(recipe.recipe_id)}/image`, { method: "DELETE" }, "Could not remove the photo")
              }
            >
              Remove photo
            </button>
          ) : (
            <span className="field-hint">or drop a photo here</span>
          )}
        </div>
      ) : null}
      {/* The illustration only shows while there is no photo, so offer the choice then. */}
      {illustrationEditable && !hasPhoto ? <IllustrationPicker recipe={recipe} onChanged={onChanged} /> : null}
      {error ? (
        <p className="assist-error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
