import { useEffect, useMemo, useState } from "react";
import { apiFetch } from "../../lib/api";
import { KeywordBadges } from "./KeywordBadges";
import { RatingBadge } from "./RecipeMarks";
import type { RecipeSummary } from "./types";
import { useRecipeMarks } from "./useRecipeMarks";

type Sort = "title" | "community" | "mine";

/** Browse the shared Thyme library: search, filters, and community ratings (display only). */
export function ThymeLibraryTab({
  recipes,
  loaded,
  busy,
  onOpen,
}: {
  recipes: RecipeSummary[];
  loaded: boolean;
  busy: boolean;
  onOpen: (recipeId: string) => void;
}) {
  const marks = useRecipeMarks();
  const [query, setQuery] = useState("");
  const [cuisine, setCuisine] = useState("");
  const [difficulty, setDifficulty] = useState("");
  const [maxTime, setMaxTime] = useState("");
  const [sort, setSort] = useState<Sort>("title");
  const [allergies, setAllergies] = useState<string[]>([]);
  const [hideAllergens, setHideAllergens] = useState(true);

  useEffect(() => {
    apiFetch("/api/settings")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setAllergies(data?.allergies ?? []))
      .catch(() => setAllergies([]));
  }, []);

  const cuisines = useMemo(
    () => [...new Set(recipes.map((r) => r.cuisine).filter(Boolean) as string[])].sort(),
    [recipes],
  );

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    const limit = maxTime ? Number(maxTime) : null;
    const list = recipes.filter((r) => {
      if (cuisine && r.cuisine !== cuisine) return false;
      if (difficulty && r.difficulty !== difficulty) return false;
      if (limit !== null && r.total_time_minutes != null && r.total_time_minutes > limit) return false;
      if (hideAllergens && allergies.some((a) => r.allergens.includes(a))) return false;
      if (!q) return true;
      return [r.title, r.cuisine || "", r.preview || "", ...(r.ingredient_keywords || [])]
        .join(" ")
        .toLowerCase()
        .includes(q);
    });
    const mine = (r: RecipeSummary) => marks.ratingOf(r.recipe_id, "shared") ?? -1;
    if (sort === "community") {
      return [...list].sort((a, b) => (b.community_avg ?? -1) - (a.community_avg ?? -1));
    }
    if (sort === "mine") return [...list].sort((a, b) => mine(b) - mine(a));
    return list;
  }, [recipes, query, cuisine, difficulty, maxTime, hideAllergens, allergies, sort, marks]);

  if (loaded && recipes.length === 0) {
    return (
      <div className="stub-box empty-results">
        <p className="stub-label">Thyme library</p>
        <p>
          The starter library is still loading on the server (it loads once, on first start).
          Check back in a minute.
        </p>
      </div>
    );
  }

  return (
    <div className="thyme-library">
      <p className="lede">
        {recipes.length} recipes shared with everyone. Rate one 4+ and it appears in{" "}
        <strong>My library</strong>; use <strong>Make it my own</strong> to edit a copy.
      </p>
      <div className="thyme-library-filters">
        <input
          className="library-search"
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search the Thyme library…"
          aria-label="Search the Thyme library"
        />
        <select value={cuisine} onChange={(e) => setCuisine(e.target.value)} aria-label="Cuisine">
          <option value="">Any cuisine</option>
          {cuisines.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
        <select value={difficulty} onChange={(e) => setDifficulty(e.target.value)} aria-label="Difficulty">
          <option value="">Any difficulty</option>
          <option value="easy">Easy</option>
          <option value="medium">Medium</option>
          <option value="hard">Hard</option>
        </select>
        <select value={maxTime} onChange={(e) => setMaxTime(e.target.value)} aria-label="Total time">
          <option value="">Any time</option>
          <option value="30">30 min or less</option>
          <option value="60">1 hour or less</option>
        </select>
        <select value={sort} onChange={(e) => setSort(e.target.value as Sort)} aria-label="Sort">
          <option value="title">Sort: A–Z</option>
          <option value="community">Sort: community rating</option>
          <option value="mine">Sort: my rating</option>
        </select>
        {allergies.length ? (
          <label className="check-row">
            <input
              type="checkbox"
              checked={hideAllergens}
              onChange={(e) => setHideAllergens(e.target.checked)}
            />
            Hide my allergens
          </label>
        ) : null}
      </div>
      <p className="field-hint">
        {shown.length} shown{shown.length !== recipes.length ? ` of ${recipes.length}` : ""}
      </p>
      <ul className="recipe-card-deck">
        {shown.map((r) => (
          <li key={r.recipe_id} className="index-card">
            <button type="button" className="index-card-body" disabled={busy} onClick={() => onOpen(r.recipe_id)}>
              <strong>{r.title}</strong>
              <span className="index-card-meta">
                {[
                  r.difficulty,
                  r.total_time_minutes != null ? `${r.total_time_minutes} min` : null,
                  r.cuisine,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
              <span className="community-rating">
                {r.community_count
                  ? `★ ${r.community_avg?.toFixed(1)} · ${r.community_count} rating${r.community_count === 1 ? "" : "s"}`
                  : "No ratings yet"}
              </span>
              <RatingBadge rating={marks.ratingOf(r.recipe_id, "shared")} />
              <KeywordBadges keywords={r.ingredient_keywords} limit={5} />
              {r.preview ? <span className="index-card-preview">{r.preview}</span> : null}
            </button>
          </li>
        ))}
      </ul>
      {shown.length === 0 ? <p className="field-hint">Nothing matches those filters.</p> : null}
    </div>
  );
}
