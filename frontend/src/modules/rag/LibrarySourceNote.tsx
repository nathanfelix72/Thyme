import type { Recipe } from "./types";

/** Hostname without "www." — the fallback when a recipe has no source name. */
function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

/**
 * Thyme-library attribution. Recipes with steps say where they came from; recipes still
 * without steps point at the original page instead of showing an empty steps area.
 */
export function LibrarySourceNote({ recipe }: { recipe: Recipe }) {
  if (!recipe.source_url) return null;
  const name = recipe.source_name?.trim() || hostOf(recipe.source_url);
  const link = (
    <a href={recipe.source_url} target="_blank" rel="noopener noreferrer">
      {name} ↗
    </a>
  );
  return (
    <p className="recipe-source-origin library-source-note">
      {recipe.steps.length > 0 ? "Recipe from " : "Instructions are on "}
      {link}
    </p>
  );
}
