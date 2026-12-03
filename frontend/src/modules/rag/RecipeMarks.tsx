import { useEffect, useRef, useState } from "react";
import { useRecipeMarks } from "./useRecipeMarks";
import { LeftoversPrompt } from "./LeftoversPrompt";

type Owner = "me" | "shared";

const STAR_LABELS = ["1 star", "2 stars", "3 stars", "4 stars", "5 stars"];

/** Read-only stars for cards. Renders nothing when unrated. */
export function RatingBadge({ rating }: { rating: number | null }) {
  if (rating === null) return null;
  if (rating === 0) {
    return (
      <span className="rating-badge is-not-for-me" title="You marked this not for me">
        Not for me
      </span>
    );
  }
  return (
    <span className="rating-badge" role="img" aria-label={`You rated this ${rating} out of 5`}>
      {"★".repeat(rating)}
      <span className="rating-badge-off">{"★".repeat(5 - rating)}</span>
    </span>
  );
}

/** 0-5 star control. Arrow keys move + select; click the chosen star again to clear. */
export function StarRating({
  value,
  onChange,
  disabled = false,
}: {
  value: number | null;
  onChange: (next: number | null) => void;
  disabled?: boolean;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const focusable = value && value > 0 ? value : 1;

  function onKeyDown(event: React.KeyboardEvent, star: number) {
    let next = star;
    if (event.key === "ArrowRight" || event.key === "ArrowUp") next = Math.min(5, star + 1);
    else if (event.key === "ArrowLeft" || event.key === "ArrowDown") next = Math.max(1, star - 1);
    else if (event.key === "Home") next = 1;
    else if (event.key === "End") next = 5;
    else return;
    event.preventDefault();
    refs.current[next - 1]?.focus();
    onChange(next);
  }

  return (
    <div className="star-rating">
      <div role="radiogroup" aria-label="Your rating" className="star-rating-stars">
        {[1, 2, 3, 4, 5].map((star) => {
          const checked = value === star;
          return (
            <button
              key={star}
              ref={(el) => {
                refs.current[star - 1] = el;
              }}
              type="button"
              role="radio"
              aria-checked={checked}
              aria-label={STAR_LABELS[star - 1]}
              tabIndex={star === focusable ? 0 : -1}
              disabled={disabled}
              className={value && value >= star ? "star-btn is-on" : "star-btn"}
              onClick={() => onChange(checked ? null : star)}
              onKeyDown={(e) => onKeyDown(e, star)}
            >
              ★
            </button>
          );
        })}
      </div>
      <button
        type="button"
        className={value === 0 ? "text-btn star-not-for-me is-on" : "text-btn star-not-for-me"}
        aria-pressed={value === 0}
        disabled={disabled}
        onClick={() => onChange(value === 0 ? null : 0)}
        title="Hide this from recommendations"
      >
        Not for me
      </button>
      {value !== null ? (
        <button type="button" className="text-btn" disabled={disabled} onClick={() => onChange(null)}>
          Clear
        </button>
      ) : null}
    </div>
  );
}

function formatMadeDate(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? ""
    : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/** "I made this" with a running count and undo. */
export type MadeRecipe = { recipe_id: string; title: string; servings: number | null; servings_are_people?: boolean };

export function MadeItButton({ recipeId, owner = "me", recipe }: { recipeId: string; owner?: Owner; recipe?: MadeRecipe }) {
  const marks = useRecipeMarks();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [askLeftovers, setAskLeftovers] = useState(false);
  const mark = marks.get(recipeId, owner);
  const count = mark?.made_count ?? 0;

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="made-it">
      <button type="button" disabled={busy} onClick={() => void run(async () => { await marks.madeIt(recipeId, owner); if (recipe) setAskLeftovers(true); })}>
        I made this
      </button>
      {count > 0 ? (
        <span className="made-it-summary">
          Made {count}× · last on {formatMadeDate(mark?.last_made_at ?? null)}
        </span>
      ) : null}
      {count > 0 ? (
        <button
          type="button"
          className="text-btn"
          disabled={busy}
          onClick={() => void run(() => marks.undoMadeIt(recipeId, owner))}
        >
          Undo
        </button>
      ) : null}
      {error ? <span className="assist-error">{error}</span> : null}
      {askLeftovers && recipe ? <LeftoversPrompt recipe={recipe} onDone={() => setAskLeftovers(false)} /> : null}
    </div>
  );
}

const NOTES_MAX = 4000;

/** Private plain-text notes. Only the signed-in user can see them. */
export function MyNotes({ recipeId, owner = "me" }: { recipeId: string; owner?: Owner }) {
  const marks = useRecipeMarks();
  const saved = marks.get(recipeId, owner)?.notes ?? "";
  const [text, setText] = useState(saved);
  const [status, setStatus] = useState<string | null>(null);

  // Reset when the drawer switches recipes (or the saved notes load in).
  useEffect(() => {
    setText(saved);
    setStatus(null);
  }, [recipeId, saved]);

  async function save() {
    setStatus("Saving…");
    try {
      await marks.setNotes(recipeId, text, owner);
      setStatus("Saved");
    } catch (err) {
      setStatus(err instanceof Error ? err.message : "Could not save");
    }
  }

  return (
    <div className="my-notes">
      <label htmlFor={`notes-${recipeId}`}>
        My notes <span className="field-hint">Private — only you can see these.</span>
      </label>
      <textarea
        id={`notes-${recipeId}`}
        value={text}
        maxLength={NOTES_MAX}
        rows={4}
        placeholder="Swaps, timing tweaks, who liked it…"
        onChange={(e) => {
          setText(e.target.value);
          setStatus(null);
        }}
      />
      <div className="my-notes-row">
        <span className="field-hint">
          {text.length}/{NOTES_MAX}
        </span>
        <button type="button" disabled={text.trim() === saved} onClick={() => void save()}>
          Save notes
        </button>
        {status ? <span role="status" className="field-hint">{status}</span> : null}
      </div>
    </div>
  );
}

/** Everything the drawer needs, as one drop-in section. */
export function RecipeMarksPanel({ recipeId, owner = "me", recipe }: { recipeId: string; owner?: Owner; recipe?: MadeRecipe }) {
  const marks = useRecipeMarks();
  const [error, setError] = useState<string | null>(null);
  return (
    <section className="cook-section recipe-marks" aria-label="My rating and notes">
      <h3>My rating</h3>
      <StarRating
        value={marks.ratingOf(recipeId, owner)}
        onChange={(next) => {
          setError(null);
          marks.setRating(recipeId, next, owner).catch((err: Error) => setError(err.message));
        }}
      />
      {error ? <p className="assist-error">{error}</p> : null}
      <MadeItButton recipeId={recipeId} owner={owner} recipe={recipe} />
      <MyNotes recipeId={recipeId} owner={owner} />
    </section>
  );
}
