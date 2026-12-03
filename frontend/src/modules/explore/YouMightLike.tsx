import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "../rag/helpers";
import { RecipeDrawer } from "../rag/RecipeDrawer";
import { RecipeImage } from "../rag/RecipeImage";
import { BookmarkButton } from "../rag/BookmarkButton";
import type { Recipe, RecipeSummary } from "../rag/types";
import "./explore-picks.css";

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
 * Explore's picks: Thyme library recipes similar to what you rated 4-5 stars ("Because you liked …"), or the
 * library's popular recipes with a nudge to rate more. One row of cards that scrolls sideways; each has the
 * recipe's illustration on the left. Clicking one opens the recipe drawer.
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
    <section className="explore-picks" aria-labelledby="explore-picks-title">
      <h2 id="explore-picks-title">{data?.heading ?? "You might like"}</h2>
      {data?.nudge ? <p className="explore-picks-nudge">{data.nudge}</p> : null}
      {error ? <p className="assist-error" role="alert">{error}</p> : null}
      {data && data.picks.length === 0 ? (
        <p className="explore-picks-empty">No picks yet. Rate a few recipes in the Thyme library and they'll show up here.</p>
      ) : null}
      <ul className="explore-picks-row" aria-label={data?.heading ?? "You might like"}>
        {data?.picks.map((pick) => (
          <li key={pick.recipe_id}>
            <button type="button" className="explore-pick" onClick={() => void open(pick)}>
              <RecipeImage recipe={pick} variant="thumb" />
              <span className="explore-pick-text">
                <strong>{pick.title}</strong>
                <span className="explore-pick-reason">{pick.reason}</span>
                <span className="explore-pick-meta">
                  {pick.community_avg && pick.community_count ? <span className="explore-stars" title={`${pick.community_count} ratings`}>★ {pick.community_avg.toFixed(1)}</span> : null}
                  <span>{pick.total_time_minutes ? `${pick.total_time_minutes} min` : "Time varies"}</span>
                </span>
                <span className="source-badge source-local">Thyme library</span>
              </span>
            </button>
            <BookmarkButton recipeId={pick.recipe_id} owner="shared" title={pick.title} />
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
