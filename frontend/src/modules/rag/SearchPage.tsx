import { useCallback, useEffect, useState } from "react";
import type { FormEvent, MouseEvent } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { ActivityStatus } from "./ActivityStatus";
import { AuthGate } from "./AuthGate";
import { errorDetail, nextActivityId, previewText } from "./helpers";
import { IngredientTypeahead, useIngredientOptions } from "./IngredientTypeahead";
import { KeywordBadges } from "./KeywordBadges";
import { RecipeDrawer } from "./RecipeDrawer";
import type { ActivityEvent, Notice, Recipe, SearchHit, SearchResponse } from "./types";

export function SearchPage() {
  const { email } = useAuth();
  const [notice, setNotice] = useState<Notice | null>(null);
  const [searching, setSearching] = useState(false);
  const [searched, setSearched] = useState(false);
  const [includeIngredients, setIncludeIngredients] = useState<string[]>([]);
  const [excludeIngredients, setExcludeIngredients] = useState<string[]>([]);
  const ingredientOptions = useIngredientOptions();
  const [maxTime, setMaxTime] = useState("");
  const [difficulty, setDifficulty] = useState("");
  const [cuisine, setCuisine] = useState("");
  const [query, setQuery] = useState("");
  const [alwaysExclude, setAlwaysExclude] = useState<string[]>([]);
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [selected, setSelected] = useState<Recipe | null>(null);
  const [savingId, setSavingId] = useState<string | null>(null);
  const [savedIds, setSavedIds] = useState<Set<string>>(() => new Set());
  const [activity, setActivity] = useState<ActivityEvent[]>([]);

  useEffect(() => {
    apiFetch("/api/settings")
      .then(async (res) => {
        if (!res.ok) return;
        const data = await res.json();
        setAlwaysExclude(data.always_exclude_ingredients || []);
      })
      .catch(() => {
        /* optional */
      });
  }, []);

  const pushActivity = useCallback(
    (event: Partial<ActivityEvent> & { message: string }) => {
      const entry: ActivityEvent = {
        id: nextActivityId(),
        at: Date.now(),
        stage: event.stage,
        message: event.message,
        prompt_preview: event.prompt_preview,
        rejected: event.rejected,
        web_query: event.web_query,
        percent: event.percent,
      };
      setActivity((prev) => [...prev.slice(-80), entry]);
    },
    [],
  );

  async function onSearch(event: FormEvent) {
    event.preventDefault();
    const includes = includeIngredients;
    const searchQuery = query.trim();
    if (
      !searchQuery &&
      includes.length === 0 &&
      !cuisine.trim() &&
      !difficulty &&
      !maxTime.trim()
    ) {
      setNotice({
        kind: "error",
        text: "Enter a search phrase or choose at least one filter.",
      });
      return;
    }

    setSearching(true);
    setSearched(false);
    setHits([]);
    setSelected(null);
    setSavedIds(new Set());
    setNotice({ kind: "progress", text: "Searching the internet for recipes…" });
    pushActivity({
      stage: "web",
      message: `Internet recipe search (${searchQuery || includes.join(", ") || "filters only"})`,
    });

    try {
      const res = await apiFetch("/api/rag/search", {
        method: "POST",
        body: JSON.stringify({
          include_ingredients: includes,
          exclude_ingredients: excludeIngredients,
          max_time_minutes: maxTime.trim() ? Number(maxTime) : null,
          difficulty: difficulty || null,
          cuisine: cuisine.trim() || null,
          query: searchQuery || null,
          include_library: false,
          include_web: true,
          limit: 8,
        }),
      });
      const data = (await res.json()) as SearchResponse;
      if (!res.ok) throw new Error(errorDetail(data, "Internet search failed"));
      const webHits = (data.results || []).filter((hit) => hit.origin === "web");
      setHits(webHits);
      setSearched(true);

      const searchEvents: ActivityEvent[] = (data.activity || []).map((item) => ({
        id: nextActivityId(),
        at: Date.now(),
        stage: typeof item.stage === "string" ? item.stage : "web",
        message: typeof item.message === "string" ? item.message : JSON.stringify(item),
        prompt_preview:
          typeof item.prompt_preview === "string" ? item.prompt_preview : undefined,
        rejected: Boolean(item.rejected),
        web_query: typeof item.web_query === "string" ? item.web_query : undefined,
      }));
      if (searchEvents.length) {
        setActivity((prev) => [...prev.slice(-80), ...searchEvents].slice(-80));
      }

      const previewCount = data.web_previews ?? webHits.length;
      setNotice({
        kind: webHits.length ? "success" : "info",
        text:
          webHits.length > 0
            ? `${previewCount} recipe preview${previewCount === 1 ? "" : "s"} found. Add any you want to your library.`
            : data.web_queried
              ? `The search for “${data.web_query || "your recipe"}” returned no matches. Try different filters.`
              : "No recipes matched. Try different search terms or filters.",
      });
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Internet search failed",
      });
    } finally {
      setSearching(false);
    }
  }

  async function onSave(recipe: Recipe) {
    if (savedIds.has(recipe.recipe_id)) return;
    setSavingId(recipe.recipe_id);
    setNotice({ kind: "progress", text: `Adding “${recipe.title}” to your library…` });
    try {
      const res = await apiFetch("/api/recipes/import", {
        method: "POST",
        body: JSON.stringify(recipe),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not save recipe"));
      setSavedIds((prev) => new Set(prev).add(recipe.recipe_id));
      setNotice({ kind: "success", text: `“${recipe.title}” added to your library.` });
      pushActivity({ stage: "library", message: `Saved “${recipe.title}” to library` });
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not save recipe",
      });
    } finally {
      setSavingId(null);
    }
  }

  const busy = searching || Boolean(savingId);

  return (
    <AuthGate eyebrow="Search" title="Search the internet">
      <section className="page-panel">
        <div className="page-header-row">
          <div>
            <p className="eyebrow">Recipe discovery</p>
            <h1>Search the internet</h1>
            <p className="lede">
              Signed in as {email || "you"}. Find recipe ideas across the web,
              preview them, and add only the ones you want to your library.
            </p>
          </div>
          <div className="page-header-links">
            <Link to="/upload" className="text-btn">Import recipes</Link>
            <Link to="/library" className="text-btn">Library</Link>
          </div>
        </div>

        <form className="settings-form tool-panel internet-search-form" onSubmit={onSearch}>
          <h2>What are you looking for?</h2>
          <label>
            Search phrase
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="quick vegetarian dinners with chickpeas"
              disabled={busy}
            />
          </label>
          <div className="filter-row">
            <label>
              Include ingredients
              <IngredientTypeahead
                options={ingredientOptions}
                selected={includeIngredients}
                onChange={setIncludeIngredients}
                placeholder="Type to search, e.g. chicken"
                disabled={busy}
              />
            </label>
            <label>
              Exclude ingredients
              <IngredientTypeahead
                options={ingredientOptions}
                selected={excludeIngredients}
                onChange={setExcludeIngredients}
                placeholder="Type to search, e.g. cilantro"
                disabled={busy}
              />
            </label>
          </div>
          <div className="panel-hint">
            {alwaysExclude.length > 0
              ? `Always excluding from Preferences: ${alwaysExclude.join(", ")}`
              : "Add permanent allergy exclusions in Settings → Preferences."}
          </div>
          <div className="filter-row">
            <label>
              Max time (minutes)
              <input
                type="number"
                min={1}
                value={maxTime}
                onChange={(e) => setMaxTime(e.target.value)}
                placeholder="Any"
                disabled={busy}
              />
            </label>
            <label>
              Difficulty
              <select value={difficulty} onChange={(e) => setDifficulty(e.target.value)} disabled={busy}>
                <option value="">Any</option>
                <option value="easy">Easy</option>
                <option value="medium">Medium</option>
                <option value="hard">Hard</option>
              </select>
            </label>
          </div>
          <label>
            Cuisine
            <input
              value={cuisine}
              onChange={(e) => setCuisine(e.target.value)}
              placeholder="Optional"
              disabled={busy}
            />
          </label>
          <div className="settings-actions">
            <button type="submit" disabled={busy}>
              {searching ? "Searching…" : "Search recipes"}
            </button>
          </div>
          <ActivityStatus
            notice={notice}
            activity={activity}
            idleText="Search the internet for recipes that fit your ingredients, time, and tastes."
            onClear={() => setActivity([])}
          />
        </form>

        {searched && hits.length === 0 && !searching ? (
          <div className="stub-box empty-results">
            <p className="stub-label">No recipe previews</p>
            <p>Try a broader phrase or remove a filter to see more results.</p>
          </div>
        ) : null}

        {hits.length > 0 ? (
          <div className="results-block">
            <h2>Recipe previews</h2>
            <ul className="recipe-card-list">
              {hits.map((hit) => {
                const isSaved = savedIds.has(hit.recipe.recipe_id);
                return (
                  <li key={hit.recipe.recipe_id}>
                    <div className="recipe-card-wrap">
                      <button
                        type="button"
                        className="recipe-card"
                        disabled={busy}
                        onClick={() => setSelected(hit.recipe)}
                      >
                        <span className="recipe-card-top">
                          <strong>{hit.recipe.title}</strong>
                          <span className="source-badge source-web">
                            {isSaved ? "Saved" : "Web preview"}
                          </span>
                        </span>
                        <span className="recipe-meta">
                          {hit.recipe.difficulty || "medium"} ·{" "}
                          {hit.recipe.total_time_minutes != null
                            ? `${hit.recipe.total_time_minutes} min`
                            : "Time not listed"}
                          {hit.recipe.cuisine ? ` · ${hit.recipe.cuisine}` : ""}
                        </span>
                        <KeywordBadges keywords={hit.recipe.ingredient_keywords} />
                        <span className="recipe-preview">{previewText(hit.recipe)}</span>
                        <span className="recipe-reason">{hit.reason}</span>
                      </button>
                      <button
                        type="button"
                        className="recipe-card-add"
                        disabled={busy || isSaved}
                        onClick={(e: MouseEvent) => {
                          e.stopPropagation();
                          void onSave(hit.recipe);
                        }}
                      >
                        {isSaved
                          ? "In library"
                          : savingId === hit.recipe.recipe_id
                            ? "Saving…"
                            : "Add to library"}
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}
      </section>

      <RecipeDrawer
        recipe={selected}
        onClose={() => setSelected(null)}
        onSave={selected && !savedIds.has(selected.recipe_id) ? (recipe) => void onSave(recipe) : undefined}
        saving={Boolean(savingId)}
        saved={selected ? savedIds.has(selected.recipe_id) : false}
        persistEdits={selected ? savedIds.has(selected.recipe_id) : false}
        onUpdated={(next) => {
          setSelected(next);
          setHits((prev) =>
            prev.map((hit) =>
              hit.recipe.recipe_id === next.recipe_id ? { ...hit, recipe: next } : hit,
            ),
          );
        }}
      />
    </AuthGate>
  );
}
