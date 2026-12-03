// "Save for later": which marks are saved, and in what order. Free of React so `npm test` covers it.
export type SavedRef = { owner: "me" | "shared"; id: string };

type Mark = { recipe_id: string; recipe_owner: "me" | "shared"; saved?: boolean; saved_at?: string | null };

/** Newest saved first. */
export function savedRefs(marks: Record<string, Mark>): SavedRef[] {
  return Object.values(marks)
    .filter((m) => m.saved)
    .sort((a, b) => (b.saved_at ?? "").localeCompare(a.saved_at ?? ""))
    .map((m) => ({ owner: m.recipe_owner, id: m.recipe_id }));
}

/** The saved recipes among those loaded, in saved order, each tagged with whose it is. */
export function savedRecipes<T extends { recipe_id: string }>(refs: SavedRef[], mine: T[], shared: T[]): (T & { recipe_owner: "me" | "shared" })[] {
  const own = new Map(mine.map((r) => [r.recipe_id, r]));
  const theirs = new Map(shared.map((r) => [r.recipe_id, r]));
  return refs.flatMap(({ owner, id }) => {
    const found = (owner === "me" ? own : theirs).get(id);
    return found ? [{ ...found, recipe_owner: owner }] : [];
  });
}

export const ownerOf = (recipeId: string): "me" | "shared" => (recipeId.startsWith("thyme-") ? "shared" : "me");
