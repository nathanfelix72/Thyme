import type { Recipe } from "./types";

/** Thyme-library recipe with no steps: say so and point at the original page. */
export function LibrarySourceNote({ recipe }: { recipe: Recipe }) {
  if (recipe.steps.length > 0 || !recipe.source_url) return null;
  return (
    <p className="recipe-source-origin library-source-note">
      Instructions aren&rsquo;t available here.{" "}
      <a href={recipe.source_url} target="_blank" rel="noopener noreferrer">
        View original source ↗
      </a>
    </p>
  );
}
