import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "../rag/AuthGate";
import { useIngredientOptions } from "../rag/IngredientTypeahead";
import { RecipeIngredientSelect } from "../rag/RecipeIngredientSelect";

import { localToday, splitPantry, expiryLabel } from "./leftovers";
import type { PantryEntry as PantryItem } from "./leftovers";
import "../budget/budget.css"; // the cards, rows and badges of the shopping list
import "./pantry.css";

export function PantryPage() {
  const { ready, signedIn } = useAuth();
  const [items, setItems] = useState<PantryItem[]>([]);
  const [ingredient, setIngredient] = useState<{ name: string; ingredient_id: string | null }>({ name: "", ingredient_id: null });
  const [quantity, setQuantity] = useState("");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ingredientOptions = useIngredientOptions();
  const name = ingredient.name;

  const load = useCallback(async () => {
    const response = await apiFetch(`/api/pantry?today=${localToday()}`);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Could not load your pantry.");
    setItems(data.items || []);
  }, []);

  useEffect(() => {
    if (ready && signedIn) load().catch((err: Error) => setError(err.message));
  }, [ready, signedIn, load]);

  const { ingredients, leftovers } = useMemo(() => splitPantry(items), [items]);

  const filtered = useMemo(() => {
    const term = query.trim().toLowerCase();
    return ingredients.filter((item) => !term || `${item.name} ${item.quantity || ""}`.toLowerCase().includes(term));
  }, [ingredients, query]);

  async function addItem(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true); setError(null);
    try {
      const response = await apiFetch("/api/pantry", {
        method: "POST",
        body: JSON.stringify({ name: name.trim(), quantity: quantity.trim() || null, category: null }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "Could not add ingredient.");
      setItems((current) => [...current.filter((item) => item.id !== data.id), data].sort((a, b) => a.name.localeCompare(b.name)));
      setIngredient({ name: "", ingredient_id: null }); setQuantity("");
    } catch (err) { setError(err instanceof Error ? err.message : "Could not add ingredient."); }
    finally { setBusy(false); }
  }

  async function updateLeftover(item: PantryItem, patch: { servings?: number; use_by?: string }) {
    setBusy(true); setError(null);
    try {
      const response = await apiFetch(`/api/pantry/${encodeURIComponent(item.id)}`, { method: "PATCH", body: JSON.stringify(patch) });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not update leftovers.");
      setItems((current) => current.map((entry) => (entry.id === item.id ? (data as PantryItem) : entry)));
    } catch (err) { setError(err instanceof Error ? err.message : "Could not update leftovers."); }
    finally { setBusy(false); }
  }

  async function removeItem(item: PantryItem) {
    setBusy(true); setError(null);
    try {
      const response = await apiFetch(`/api/pantry/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "Could not remove ingredient.");
      setItems((current) => current.filter((entry) => entry.id !== item.id));
    } catch (err) { setError(err instanceof Error ? err.message : "Could not remove ingredient."); }
    finally { setBusy(false); }
  }

  return (
    <AuthGate eyebrow="My pantry" title="Your ingredients">
      <section className="page-panel budget-page pantry-page">
        <header className="pantry-header">
          <div>
            <p className="eyebrow">My pantry</p>
            <h1>Your ingredients</h1>
            <p>Keep track of what you have. Thyme can update it from chat.</p>
          </div>
          <Link className="budget-link" to="/explore">Explore recipes →</Link>
        </header>
        {error && <p className="inline-notice kind-error" role="alert">{error}</p>}

        <section className="budget-card" aria-labelledby="pantry-add-title">
          <h2 id="pantry-add-title">Add an ingredient</h2>
          <form className="pantry-add" onSubmit={(event) => void addItem(event)}>
            <label>Ingredient
              <RecipeIngredientSelect value={ingredient} options={ingredientOptions} disabled={busy} onChange={setIngredient} />
            </label>
            <label>Amount<input value={quantity} onChange={(event) => setQuantity(event.target.value)} placeholder="e.g. 2 cans" maxLength={80} /></label>
            <button className="budget-btn" type="submit" disabled={!name.trim() || busy}>Add</button>
          </form>
        </section>

        {leftovers.length > 0 && (
          <section className="budget-card" aria-labelledby="pantry-leftovers-title">
            <div className="budget-card__head">
              <h2 id="pantry-leftovers-title">Leftovers</h2>
              <strong>{leftovers.length} to eat</strong>
            </div>
            <p className="budget-muted">Soonest use-by date first. Thyme can plan a leftovers night with them.</p>
            <ul className="budget-rows">
              {leftovers.map((item) => {
                const today = localToday();
                const stale = item.expired || (item.use_by ?? "9999") < today;
                return (
                  <li key={item.id} className={`budget-line pantry-leftover${item.expected ? " is-expected" : ""}`}>
                    <span>
                      {item.name}
                      {stale ? <span className="budget-badge pantry-badge--stale">Past use-by</span> : null}
                      <span className="budget-sub">{item.servings} {item.servings === 1 ? "serving" : "servings"} · {expiryLabel(item, today)}</span>
                    </span>
                    <span className="pantry-leftover__controls">
                      <label>Servings
                        <input type="number" min={1} max={99} defaultValue={item.servings ?? 1} disabled={busy} key={`s-${item.id}-${item.servings}`}
                          onBlur={(e) => { const n = Math.round(Number(e.target.value)); if (n >= 1 && n <= 99 && n !== item.servings) void updateLeftover(item, { servings: n }); }} />
                      </label>
                      <label>Use by
                        <input type="date" defaultValue={item.use_by ?? ""} disabled={busy} key={`d-${item.id}-${item.use_by}`}
                          onChange={(e) => { if (e.target.value && e.target.value !== item.use_by) void updateLeftover(item, { use_by: e.target.value }); }} />
                      </label>
                      <button type="button" className="budget-link" disabled={busy} onClick={() => void removeItem(item)} aria-label={`Used up ${item.name}`}>Used up</button>
                    </span>
                  </li>
                );
              })}
            </ul>
          </section>
        )}

        <section className="budget-card" aria-labelledby="pantry-list-title">
          <div className="budget-card__head">
            <h2 id="pantry-list-title">On hand</h2>
            <strong>{ingredients.length} item{ingredients.length === 1 ? "" : "s"}</strong>
          </div>
          <p className="budget-muted">Items added here or mentioned to Thyme in chat.</p>
          {ingredients.length > 0 && (
            <input className="pantry-filter" aria-label="Filter pantry" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Filter ingredients" />
          )}
          {filtered.length ? (
            <ul className="budget-rows">
              {filtered.map((item) => (
                <li key={item.id} className="budget-line">
                  <span>{item.name}<span className="budget-sub">{item.quantity || "On hand"}</span></span>
                  <button type="button" className="budget-link pantry-remove-link" disabled={busy} onClick={() => void removeItem(item)} aria-label={`Remove ${item.name}`}>Remove</button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="budget-muted">{ingredients.length ? "No matches. Try another search." : "Nothing here yet. Add ingredients above, or tell Thyme what you have in chat."}</p>
          )}
        </section>
      </section>
    </AuthGate>
  );
}
