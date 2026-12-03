// The one recipe card on Explore: Saved for later, You might like and Ask Thyme's results.
import type { ReactNode } from "react";
import { AllergenTags } from "../rag/AllergenTags";
import { BookmarkButton } from "../rag/BookmarkButton";
import { RecipeImage } from "../rag/RecipeImage";
import type { RecipeSummary } from "../rag/types";

export function ExploreRecipeCard({ recipe, reason, meta, source, bookmarkOwner, onOpen }: {
  recipe: Pick<RecipeSummary, "title" | "allergens"> & Parameters<typeof RecipeImage>[0]["recipe"] & { recipe_id: string };
  /** The green "why" line, when there is one. */
  reason?: string | null;
  meta: ReactNode;
  source: string;
  /** Whose recipe to bookmark; leave out for web results, which can't be saved. */
  bookmarkOwner?: "me" | "shared";
  onOpen: () => void;
}) {
  return (
    <div className="save-wrap explore-recipe">
      <button type="button" className={`explore-recipe__open${bookmarkOwner ? " has-bookmark" : ""}`} onClick={onOpen}>
        <span className="explore-recipe__pic" aria-hidden="true"><RecipeImage recipe={recipe} variant="thumb" /></span>
        <span className="explore-recipe__text">
          <strong>{recipe.title}</strong>
          {reason ? <span className="explore-recipe__why">{reason}</span> : null}
          <span className="explore-recipe__meta">{meta}</span>
          <span className="source-badge source-local">{source}</span>
          <AllergenTags allergens={recipe.allergens} />
        </span>
      </button>
      {bookmarkOwner ? <BookmarkButton recipeId={recipe.recipe_id} owner={bookmarkOwner} title={recipe.title} /> : null}
    </div>
  );
}
