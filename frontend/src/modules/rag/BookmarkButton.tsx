import { showToast } from "./toast";
import { useRecipeMarks } from "./useRecipeMarks";
import "./saved.css";

/** "Save for later". A line drawing in the style of components/NavIcon.tsx: outline when off, citrus when on. */
export function BookmarkButton({ recipeId, owner = "me", title, className = "" }: {
  recipeId: string; owner?: "me" | "shared"; title?: string; className?: string;
}) {
  const marks = useRecipeMarks();
  const on = marks.isSaved(recipeId, owner);
  const label = on ? "Saved" : "Save for later";

  function set(saved: boolean, announce: boolean) {
    marks.setSaved(recipeId, saved, owner)
      .then(() => {
        if (announce) showToast(saved ? "Saved for later" : "Removed from Saved", () => set(!saved, false));
      })
      .catch((err: Error) => showToast(err.message));
  }

  return (
    <button
      type="button"
      className={`bookmark-btn${on ? " is-on" : ""}${className ? ` ${className}` : ""}`}
      aria-pressed={on}
      aria-label={title ? `${label}: ${title}` : label}
      title={label}
      onClick={(e) => {
        e.stopPropagation();
        set(!on, true);
      }}
    >
      <svg width="20" height="20" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
        <path d="M20 9 H44 C47.5 9 50 11.5 50 15 V55 L32 43 L14 55 V15 C14 11.5 16.5 9 20 9 Z" strokeWidth={4.5} strokeLinejoin="round" />
        <path d="M23 19 H41" fill="none" strokeWidth={4.5} strokeLinecap="round" />
      </svg>
    </button>
  );
}
