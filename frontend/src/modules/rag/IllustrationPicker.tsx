import { useEffect, useRef, useState } from "react";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "./helpers";
import { STICKER_KINDS, STICKER_LABELS } from "./illustrations/kinds.ts";
import { placeholderKind, StickerIcon } from "./Placeholders";
import { RecipeImage } from "./RecipeImage";
import type { PlaceholderKind } from "./Placeholders";
import type { Recipe } from "./types";

const MAX_BYTES = 10 * 1024 * 1024;
const ACCEPT = "image/jpeg,image/png,image/webp,image/heic,image/heif,.jpg,.jpeg,.png,.webp,.heic,.heif";
const OK_EXT = /\.(jpe?g|png|webp|heic|heif)$/i;

/** One artwork control for a recipe's illustration or uploaded photo. */
export function IllustrationPicker({ recipe, onChanged }: { recipe: Recipe; onChanged: (next: Recipe) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = placeholderKind(recipe);
  const chosen = Boolean(recipe.dish_type_user);
  const hasPhoto = Boolean(recipe.image_key || recipe.image_url);

  useEffect(() => {
    if (!open) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open]);

  async function saveIllustration(value: PlaceholderKind | null) {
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
      setOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not change the illustration");
    } finally {
      setBusy(false);
    }
  }

  async function uploadPhoto(file?: File) {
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
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/api/recipes/${encodeURIComponent(recipe.recipe_id)}/image`, { method: "POST", body: form });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not upload the photo"));
      onChanged(data as Recipe);
      setOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not upload the photo");
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }

  return (
    <>
      <button
        type="button"
        className="recipe-artwork-trigger"
        aria-label="Change recipe image or illustration"
        title="Change image or illustration"
        onClick={() => {
          setError(null);
          setOpen(true);
        }}
      >
        <RecipeImage recipe={recipe} variant="hero" />
        <span className="recipe-artwork-pencil" aria-hidden="true">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none">
            <path d="M4 20h4L19 9l-4-4L4 16v4Z" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
            <path d="m13 7 4 4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
          </svg>
        </span>
      </button>
      {open ? (
        <div className="artwork-modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setOpen(false); }}>
          <section className="artwork-modal" role="dialog" aria-modal="true" aria-labelledby="artwork-modal-title">
            <div className="artwork-modal-header">
              <h2 id="artwork-modal-title">Recipe image</h2>
              <button type="button" className="drawer-action-btn" onClick={() => setOpen(false)}>Close</button>
            </div>
            <h3>Choose an illustration</h3>
            <div className="illustration-grid" role="group" aria-label="Choose an illustration">
              {STICKER_KINDS.map((kind) => (
                <button
                  key={kind}
                  type="button"
                  className="illustration-option"
                  aria-pressed={kind === current}
                  disabled={busy}
                  onClick={() => void saveIllustration(kind)}
                >
                  <StickerIcon kind={kind} />
                  <span>{STICKER_LABELS[kind]}</span>
                </button>
              ))}
            </div>
            <div className="illustration-footer">
              <span className="field-hint">{chosen ? "You chose this illustration." : "Picked automatically."}</span>
              {chosen ? (
                <button type="button" className="text-btn" disabled={busy} onClick={() => void saveIllustration(null)}>
                  Reset to automatic
                </button>
              ) : null}
            </div>
            <div className="artwork-upload">
              <h3>{hasPhoto ? "Replace photo" : "Add a photo"}</h3>
              <p>Use a JPG, PNG, WebP or HEIC image up to 10 MB.</p>
              <input ref={input} type="file" accept={ACCEPT} hidden onChange={(event) => void uploadPhoto(event.target.files?.[0])} />
              <button type="button" className="drawer-action-btn" disabled={busy} onClick={() => input.current?.click()}>
                {busy ? "Working…" : hasPhoto ? "Choose a new photo" : "Choose a photo"}
              </button>
            </div>
            {error ? <p className="assist-error" role="alert">{error}</p> : null}
          </section>
        </div>
      ) : null}
    </>
  );
}
