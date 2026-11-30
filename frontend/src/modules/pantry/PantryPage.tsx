import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "../rag/AuthGate";
import { useIngredientOptions } from "../rag/IngredientTypeahead";
import { RecipeIngredientSelect } from "../rag/RecipeIngredientSelect";

type PantryItem = { id: string; name: string; quantity: string | null; category: string | null };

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
    const response = await apiFetch("/api/pantry");
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Could not load your pantry.");
    setItems(data.items || []);
  }, []);

  useEffect(() => {
    if (ready && signedIn) load().catch((err: Error) => setError(err.message));
  }, [ready, signedIn, load]);

  const filtered = useMemo(() => {
    const term = query.trim().toLowerCase();
    return items.filter((item) => !term || `${item.name} ${item.quantity || ""}`.toLowerCase().includes(term));
  }, [items, query]);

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
      <section className="page-panel pantry-page">
        <div className="page-header-row">
          <div>
            <p className="eyebrow">My pantry</p>
            <h1>Your ingredients</h1>
            <p className="lede">Keep track of what you have. Thyme can update this list when you share pantry changes in chat.</p>
          </div>
          <Link className="text-btn" to="/find">Find recipes →</Link>
        </div>
        {error && <p className="inline-notice kind-error" role="alert">{error}</p>}
        <form className="pantry-add-form" onSubmit={(event) => void addItem(event)}>
          <label>Ingredient
            <RecipeIngredientSelect value={ingredient} options={ingredientOptions} disabled={busy} onChange={setIngredient} />
          </label>
          <label>Amount<input value={quantity} onChange={(event) => setQuantity(event.target.value)} placeholder="e.g. 2 cans" maxLength={80} /></label>
          <button className="primary-link-btn" type="submit" disabled={!name.trim() || busy}>＋ Add ingredient</button>
        </form>
        <div className="pantry-list-header">
          <div><h2>On hand <span>{items.length}</span></h2><p>Items added here or mentioned to Thyme in chat.</p></div>
          <input aria-label="Filter pantry" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Filter ingredients" />
        </div>
        {filtered.length ? <ul className="pantry-list">
          {filtered.map((item) => <li key={item.id}>
            <div className="pantry-item-icon" aria-hidden="true">✦</div>
            <div className="pantry-item-main"><strong>{item.name}</strong><span>{item.quantity || "On hand"}</span></div>
            <button type="button" className="text-btn pantry-remove" disabled={busy} onClick={() => void removeItem(item)} aria-label={`Remove ${item.name}`}>Remove</button>
          </li>)}
        </ul> : <div className="stub-box empty-results"><p className="stub-label">{items.length ? "No matches" : "A fresh start"}</p><p>{items.length ? "Try another search." : "Add ingredients above, or tell Thyme what you have in chat."}</p></div>}
      </section>
    </AuthGate>
  );
}
