import { useState } from "react";
import { apiFetch } from "../../lib/api";
import { addDays, defaultLeftoverServings, defaultUseBy, localToday } from "../pantry/leftovers";
import { useHousehold } from "./useHousehold";

type RecipeInfo = { recipe_id: string; title: string; servings: number | null; servings_are_people?: boolean };

/**
 * Shown right after "I made this": "Any leftovers?". Saving puts "Leftover <recipe>" in the pantry with its
 * servings and a use-by date (three days out by default; editable here and on the Pantry page).
 */
export function LeftoversPrompt({ recipe, onDone }: { recipe: RecipeInfo; onDone: () => void }) {
  const household = useHousehold();
  const today = localToday();
  const suggested = defaultLeftoverServings(recipe.servings, household, recipe.servings_are_people !== false);
  const [servings, setServings] = useState(suggested != null ? String(suggested) : "");
  const [useBy, setUseBy] = useState(defaultUseBy(today));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const count = Math.round(Number(servings));

  async function save() {
    if (!(count >= 1 && count <= 99)) { setError("Enter how many servings are left."); return; }
    setBusy(true); setError(null);
    try {
      const res = await apiFetch("/api/pantry/leftovers", {
        method: "POST",
        body: JSON.stringify({ title: recipe.title, servings: count, recipe_id: recipe.recipe_id, made_on: today, use_by: useBy || addDays(today, 3) }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not save leftovers");
      setSaved(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save leftovers");
    } finally { setBusy(false); }
  }

  if (saved) {
    return <p className="leftovers-prompt" role="status">Saved to your pantry. <button type="button" className="text-btn" onClick={onDone}>Done</button></p>;
  }
  return (
    <form className="leftovers-prompt" onSubmit={(e) => { e.preventDefault(); void save(); }}>
      <strong>Any leftovers?</strong>
      <label>Servings left
        <input type="number" min={1} max={99} value={servings} onChange={(e) => setServings(e.target.value)} placeholder="0" />
      </label>
      <label>Use by
        <input type="date" value={useBy} min={today} onChange={(e) => setUseBy(e.target.value)} />
      </label>
      <button type="submit" disabled={busy}>Save leftovers</button>
      <button type="button" className="text-btn" disabled={busy} onClick={onDone}>No leftovers</button>
      {error ? <span className="assist-error">{error}</span> : null}
    </form>
  );
}
