import { useEffect, useState } from "react";
import { apiFetch } from "../../lib/api";
import { BookmarkButton } from "../rag/BookmarkButton";
import { errorDetail } from "../rag/helpers";
import { RecipeDrawer } from "../rag/RecipeDrawer";
import { RecipeImage } from "../rag/RecipeImage";
import { savedRecipes } from "../rag/savedView";
import type { Recipe, RecipeSummary } from "../rag/types";
import { useRecipeMarks } from "../rag/useRecipeMarks";
import "./explore-picks.css";

/** The recipes saved to try, newest first, in the same card row as the picks. Hidden when there are none. */
export function SavedForLater() {
  const marks = useRecipeMarks();
  const refs = marks.saved;
  const wanted = refs.map((r) => `${r.owner}#${r.id}`).join();
  const [lists, setLists] = useState<{ mine: RecipeSummary[]; shared: RecipeSummary[] }>({ mine: [], shared: [] });
  const [selected, setSelected] = useState<{ recipe: Recipe; owner: "me" | "shared" } | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!wanted) return;
    let live = true;
    const load = (path: string) => apiFetch(path).then((r) => (r.ok ? r.json() : { recipes: [] })).then((b: { recipes: RecipeSummary[] }) => b.recipes);
    Promise.all([load("/api/recipes/list"), load("/api/recipes/shared")])
      .then(([mine, shared]) => live && setLists({ mine, shared }))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [wanted]);

  const recipes = savedRecipes(refs, lists.mine, lists.shared);

  async function open(id: string, owner: "me" | "shared") {
    setError("");
    try {
      const res = await apiFetch(owner === "shared" ? `/api/recipes/shared/${encodeURIComponent(id)}` : `/api/recipes/${encodeURIComponent(id)}`);
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(body, "Could not load recipe"));
      setSelected({ recipe: body as Recipe, owner });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load recipe");
    }
  }

  return (
    <>
      {recipes.length ? (
        <section className="explore-picks" aria-labelledby="explore-saved-title">
          <h2 id="explore-saved-title">Your saved recipes</h2>
          {error ? <p className="assist-error" role="alert">{error}</p> : null}
          <ul className="explore-picks-row" aria-label="Your saved recipes">
            {recipes.map((r) => (
              <li key={`${r.recipe_owner}#${r.recipe_id}`}>
                <button type="button" className="explore-pick" onClick={() => void open(r.recipe_id, r.recipe_owner)}>
                  <RecipeImage recipe={r} variant="thumb" />
                  <span className="explore-pick-text">
                    <strong>{r.title}</strong>
                    <span className="explore-pick-meta"><span>{r.total_time_minutes ? `${r.total_time_minutes} min` : "Time varies"}</span></span>
                    <span className="source-badge source-local">{r.recipe_owner === "shared" ? "Thyme library" : "Your library"}</span>
                  </span>
                </button>
                <BookmarkButton recipeId={r.recipe_id} owner={r.recipe_owner} title={r.title} />
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <RecipeDrawer
        recipe={selected?.recipe ?? null}
        onClose={() => setSelected(null)}
        marksEnabled
        marksOwner={selected?.owner ?? "me"}
        readOnly={selected?.owner === "shared"}
        onUpdated={(recipe) => setSelected((s) => (s ? { ...s, recipe } : s))}
      />
    </>
  );
}
