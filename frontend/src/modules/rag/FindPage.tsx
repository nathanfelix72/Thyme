import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "./AuthGate";
import { errorDetail, previewText } from "./helpers";
import { IngredientTypeahead, useIngredientOptions } from "./IngredientTypeahead";
import { KeywordBadges } from "./KeywordBadges";
import { RecipeDrawer } from "./RecipeDrawer";
import type { Recipe, SearchHit } from "./types";

type Turn = { id: number; role: "user" | "assistant"; text: string; hits?: SearchHit[] };

export function FindPage() {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [includeIngredients, setIncludeIngredients] = useState<string[]>([]);
  const [excludeIngredients, setExcludeIngredients] = useState<string[]>([]);
  const [pantryIngredients, setPantryIngredients] = useState<string[]>([]);
  const [pantryDirty, setPantryDirty] = useState(false);
  const [pantrySaving, setPantrySaving] = useState(false);
  const [requirePantryMatch, setRequirePantryMatch] = useState(false);
  const ingredientOptions = useIngredientOptions();
  const [maxTime, setMaxTime] = useState("");
  const [difficulty, setDifficulty] = useState("");
  const [cuisine, setCuisine] = useState("");
  const [web, setWeb] = useState(false);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [selected, setSelected] = useState<Recipe | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    apiFetch("/api/settings")
      .then(async (res) => {
        if (!res.ok) return;
        const data = await res.json();
        setPantryIngredients(data.pantry_ingredient_ids || []);
      })
      .catch(() => {
        // Pantry is optional; search remains available if settings cannot load.
      });
  }, []);

  async function savePantry(items = pantryIngredients) {
    setPantrySaving(true);
    try {
      const response = await apiFetch("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ pantry_ingredient_ids: items }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(errorDetail(data, "Could not save pantry."));
      const savedItems: string[] = data.pantry_ingredient_ids || items;
      setPantryIngredients(savedItems);
      setPantryDirty(false);
      return savedItems;
    } finally {
      setPantrySaving(false);
    }
  }

  async function onSend(event: FormEvent) {
    event.preventDefault();
    const prompt = message.trim();
    if (!prompt || busy) return;
    setBusy(true);
    setError("");
    setMessage("");
    const userTurn: Turn = { id: Date.now(), role: "user", text: prompt };
    setTurns((prev) => [...prev, userTurn]);
    try {
      const searchPantry = pantryDirty ? await savePantry() : pantryIngredients;
      const res = await apiFetch("/api/rag/recommend", {
        method: "POST",
        body: JSON.stringify({
          message: prompt,
          limit: 4,
          filters: {
            include_ingredient_ids: includeIngredients,
            exclude_ingredient_ids: excludeIngredients,
            pantry_ingredient_ids: searchPantry,
            require_pantry_match: requirePantryMatch,
            max_time_minutes: maxTime ? Number(maxTime) : null,
            difficulty: difficulty || null,
            cuisine: cuisine.trim() || null,
            query: prompt,
            include_library: true,
            include_web: web,
            limit: 8,
          },
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(errorDetail(data, "Couldn't find recipes"));
      setTurns((prev) => [...prev, {
        id: Date.now() + 1,
        role: "assistant",
        text: data.answer || "Here are the closest matches I found.",
        hits: data.matches || [],
      }]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't find recipes");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthGate eyebrow="Find" title="What sounds good?">
      <section className="page-panel find-page">
        <div className="find-heading">
          <div>
            <p className="eyebrow">Your recipe companion</p>
            <h1>What sounds good?</h1>
            <p className="lede">Tell Thyme what you’re in the mood for. It filters recipes first, then helps pick the best fit.</p>
          </div>
          <Link to="/upload" className="text-btn find-import-link">＋ Import recipes</Link>
        </div>

        <div className="chat-thread" aria-live="polite">
          {turns.length === 0 ? (
            <div className="chat-welcome">
              <span className="chat-sprig" aria-hidden="true">✳</span>
              <p><strong>Hi, I’m Thyme.</strong> What should we make?</p>
              <div className="prompt-suggestions">
                {["Something cozy with lentils", "A quick dinner with chicken", "A fresh vegetarian lunch"].map((suggestion) => (
                  <button key={suggestion} type="button" onClick={() => setMessage(suggestion)}>{suggestion}</button>
                ))}
              </div>
            </div>
          ) : turns.map((turn) => (
            <article key={turn.id} className={`chat-turn chat-turn-${turn.role}`}>
              <div className="chat-bubble">{turn.text}</div>
              {turn.hits?.length ? (
                <div className="chat-recommendations">
                  <p className="recommendation-label">A few good matches</p>
                  {turn.hits.map((hit) => (
                    <button type="button" className="recommendation-card" key={hit.recipe.recipe_id} onClick={() => setSelected(hit.recipe)}>
                      <span className="recipe-card-top"><strong>{hit.recipe.title}</strong><span className="source-badge source-local">{hit.origin === "web" ? "Web" : "Your library"}</span></span>
                      <span className="recipe-meta">{hit.recipe.total_time_minutes ? `${hit.recipe.total_time_minutes} min` : "Time varies"}{hit.recipe.cuisine ? ` · ${hit.recipe.cuisine}` : ""}</span>
                      <KeywordBadges keywords={hit.recipe.ingredient_keywords} />
                      {hit.pantry_matches?.length ? (
                        <span className="pantry-match-note">
                          Uses your pantry: {hit.pantry_matches.map((id) => ingredientOptions.find((option) => option.id === id)?.label || id.replace(/_/g, " ")).join(", ")}
                        </span>
                      ) : null}
                      <span className="recipe-preview">{previewText(hit.recipe)}</span>
                    </button>
                  ))}
                </div>
              ) : null}
            </article>
          ))}
          {busy ? <div className="chat-thinking"><span className="thinking-dot" /> Filtering recipes and choosing a match…</div> : null}
          {error ? <p className="chat-error" role="alert">{error}</p> : null}
        </div>

        <form className="chat-composer" onSubmit={onSend}>
          <textarea value={message} onChange={(e) => setMessage(e.target.value)} placeholder="e.g. I have chickpeas and 30 minutes…" rows={2} disabled={busy} aria-label="Describe what you want to cook" />
          <div className="composer-toolbar">
            <div className="composer-toolbar-left">
              <button type="button" className={`advanced-toggle${advanced ? " is-open" : ""}`} onClick={() => setAdvanced((v) => !v)} aria-expanded={advanced}>⚙ Advanced filters <span>{advanced ? "−" : "+"}</span></button>
              <label className="check-row web-search-toggle"><input type="checkbox" checked={web} onChange={(e) => setWeb(e.target.checked)} disabled={busy} /> Search the web</label>
            </div>
            <button type="submit" className="send-recipe-btn" disabled={busy || !message.trim()}>{busy ? "Finding…" : "Find recipes　↗"}</button>
          </div>
          {advanced ? (
            <div className="advanced-filters">
              <p className="panel-hint">Use these when something must be included or left out.</p>
              <div className="pantry-filter-panel">
                <label>My pantry
                  <IngredientTypeahead
                    options={ingredientOptions}
                    selected={pantryIngredients}
                    onChange={(items) => { setPantryIngredients(items); setPantryDirty(true); }}
                    placeholder="Add ingredients you have…"
                    disabled={busy || pantrySaving}
                    strictSelection
                    valueMode="id"
                  />
                </label>
                <div className="pantry-filter-actions">
                  <label className="check-row">
                    <input type="checkbox" checked={requirePantryMatch} onChange={(e) => setRequirePantryMatch(e.target.checked)} disabled={busy || pantryIngredients.length === 0} />
                    Only show recipes using at least one pantry ingredient
                  </label>
                  <button type="button" className="text-btn" onClick={() => void savePantry().catch(() => undefined)} disabled={busy || pantrySaving || !pantryDirty}>
                    {pantrySaving ? "Saving…" : pantryDirty ? "Save pantry" : "Pantry saved"}
                  </button>
                </div>
                <p className="panel-hint">Pantry matches help rank recipes. Turn on the checkbox to require a pantry match.</p>
              </div>
              <label>Must include<IngredientTypeahead options={ingredientOptions} selected={includeIngredients} onChange={setIncludeIngredients} placeholder="Find an ingredient…" disabled={busy} strictSelection valueMode="id" /></label>
              <label>Exclude<IngredientTypeahead options={ingredientOptions} selected={excludeIngredients} onChange={setExcludeIngredients} placeholder="Find an ingredient…" disabled={busy} strictSelection valueMode="id" /></label>
              <div className="filter-row">
                <label>Ready within<input type="number" min={1} value={maxTime} onChange={(e) => setMaxTime(e.target.value)} placeholder="Any time" disabled={busy} /></label>
                <label>Difficulty<select value={difficulty} onChange={(e) => setDifficulty(e.target.value)} disabled={busy}><option value="">Any</option><option value="easy">Easy</option><option value="medium">Medium</option><option value="hard">Hard</option></select></label>
              </div>
              <label>Cuisine<input value={cuisine} onChange={(e) => setCuisine(e.target.value)} placeholder="Any cuisine" disabled={busy} /></label>
            </div>
          ) : null}
        </form>
        <p className="find-footnote">Recommendations are based on recipes that match your filters.</p>
      </section>
      <RecipeDrawer recipe={selected} onClose={() => setSelected(null)} />
    </AuthGate>
  );
}
