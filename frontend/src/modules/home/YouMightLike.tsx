import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "../rag/helpers";
import { RecipeDrawer } from "../rag/RecipeDrawer";
import { RecipeImage } from "../rag/RecipeImage";
import type { Recipe, RecipeSummary } from "../rag/types";
import "./home.css";

export type Pick = RecipeSummary & {
  recipe_owner: "shared";
  community_avg: number | null;
  community_count: number;
  reason: string;
};
export type Recommendations = {
  mode: "similar" | "popular";
  heading: string;
  nudge: string | null;
  picks: Pick[];
};

/**
 * Home's picks: Thyme library recipes similar to what you rated 4-5 stars ("Because you liked …"),
 * or the library's popular recipes with a nudge to rate more. Cards use the same sticker-on-the-left
 * layout as Find's results; clicking one opens the recipe drawer.
 */
export function YouMightLike() {
  const [data, setData] = useState<Recommendations | null>(null);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Recipe | null>(null);
  const [selectedOwner, setSelectedOwner] = useState<"me" | "shared">("shared");
  const [startInEdit, setStartInEdit] = useState(false);
  const [makingMine, setMakingMine] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch("/api/recipes/shared/recommendations");
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(body, "Could not load picks"));
      setData(body as Recommendations);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load picks");
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  async function open(pick: Pick) {
    setError("");
    try {
      const res = await apiFetch(`/api/recipes/shared/${encodeURIComponent(pick.recipe_id)}`);
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(body, "Could not load recipe"));
      setSelectedOwner("shared");
      setStartInEdit(false);
      setSelected(body as Recipe);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load recipe");
    }
  }

  async function onMakeMine(recipe: Recipe) {
    setMakingMine(true);
    try {
      const res = await apiFetch(`/api/recipes/shared/${encodeURIComponent(recipe.recipe_id)}/make-my-own`, { method: "POST" });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(body, "Could not copy that recipe"));
      setSelectedOwner("me");
      setStartInEdit(true);
      setCopiedId((body as Recipe).recipe_id);
      setSelected(body as Recipe);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not copy that recipe");
    } finally {
      setMakingMine(false);
    }
  }

  function close() {
    setSelected(null);
    void load(); // a rating or a copy made in the drawer changes what's worth suggesting
  }

  if (!data && !error) return <p className="lede">Finding picks for you…</p>;
  return (
    <section className="home-picks" aria-labelledby="home-picks-title">
      <h2 id="home-picks-title">{data?.heading ?? "You might like"}</h2>
      {data?.nudge ? <p className="home-picks-nudge">{data.nudge}</p> : null}
      {error ? <p className="assist-error" role="alert">{error}</p> : null}
      {data && data.picks.length === 0 ? (
        <p className="home-picks-empty">No picks yet. Rate a few recipes in the Thyme library and they'll show up here.</p>
      ) : null}
      <ul className="home-picks-grid">
        {data?.picks.map((pick) => (
          <li key={pick.recipe_id}>
            <button type="button" className="recommendation-card" onClick={() => void open(pick)}>
              <RecipeImage recipe={pick} variant="thumb" />
              <span className="recommendation-text">
                <span className="recipe-card-top"><strong>{pick.title}</strong></span>
                <span className="recipe-meta">
                  {pick.total_time_minutes ? `${pick.total_time_minutes} min` : "Time varies"}
                  {pick.cuisine ? ` · ${pick.cuisine}` : ""}
                  {pick.community_avg && pick.community_count ? ` · ${pick.community_avg.toFixed(1)}★ (${pick.community_count})` : ""}
                </span>
                <span className="recipe-preview">{pick.preview}</span>
                <span className="recipe-reason">{pick.reason}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
      <RecipeDrawer
        recipe={selected}
        onClose={close}
        marksEnabled
        marksOwner={selectedOwner}
        readOnly={selectedOwner === "shared"}
        makingMine={makingMine}
        startInEdit={startInEdit}
        persistEdits={Boolean(selected && selected.recipe_id === copiedId)}
        onUpdated={(next) => setSelected(next)}
        onMakeMine={(recipe) => void onMakeMine(recipe)}
      />
    </section>
  );
}
