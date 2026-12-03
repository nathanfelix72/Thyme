export type RecipeSummary = {
  recipe_id: string;
  title: string;
  source: "upload" | "web";
  difficulty: "easy" | "medium" | "hard" | null;
  total_time_minutes: number | null;
  cuisine: string | null;
  ingredient_keywords: string[];
  allergens: string[];
  preview: string;
  source_doc: string | null;
  source_url: string | null;
  source_page_start?: number | null;
  source_page_end?: number | null;
  /** Thyme-library recipe id this personal copy was made from. */
  derived_from?: string | null;
  tags?: string[];
  /** Placeholder illustration: the AI's pick at import, and the person's own choice (wins). */
  dish_type?: string | null;
  dish_type_user?: string | null;
  image_url?: string | null;
  image_key?: string | null;
  /** Effective picture URLs (uploaded photo, else external link). null = show a placeholder. */
  image?: string | null;
  thumb?: string | null;
  /** Set on Thyme-library summaries (and on shared recipes shown in My library). */
  recipe_owner?: "me" | "shared";
  community_avg?: number | null;
  community_count?: number;
};

export type RecipeIngredient = {
  name: string;
  quantity: string | null;
  unit: string | null;
  alternate_quantity?: string | null;
  alternate_unit?: string | null;
  preparation?: string | null;
  alternatives?: RecipeIngredientAlternative[];
  // Resolved against the ingredients table in code — never set by an LLM.
  ingredient_id: string | null;
  category: string | null;
};

export type RecipeIngredientAlternative = {
  name: string;
  quantity: string | null;
  unit: string | null;
  preparation?: string | null;
  ingredient_id: string | null;
};

export type Recipe = {
  recipe_id: string;
  title: string;
  source: "upload" | "web";
  raw_text: string;
  ingredient_keywords: string[];
  ingredients: RecipeIngredient[];
  ingredient_ids: string[];
  allergens: string[];
  needs_check: string[];
  steps: string[];
  difficulty: "easy" | "medium" | "hard" | null;
  total_time_minutes: number | null;
  servings: number | null;
  /** The yield as written ("24 squares") when the serving count came from it. */
  yield_text?: string | null;
  /** False when `servings` counts things (cookies), not people: it must not be scaled by household size. */
  servings_are_people?: boolean;
  cuisine: string | null;
  tags: string[];
  source_url: string | null;
  /** Site/blog name for Thyme-library recipes (attribution). */
  source_name?: string | null;
  source_doc: string | null;
  source_page_start?: number | null;
  source_page_end?: number | null;
  updated_at?: string;
  dish_type?: string | null;
  dish_type_user?: string | null;
  /** Busy-day planning info: stored values, or derived ones when automatic. */
  planning?: import("./prepStyles").Planning;
  image_url?: string | null;
  image_key?: string | null;
  image?: string | null;
  thumb?: string | null;
};

export type SearchHit = {
  recipe: Recipe;
  score: number;
  reason: string;
  origin: "local" | "web";
  recipe_owner?: "me" | "shared";
  pantry_matches: string[];
  /** Only set when the pantry-only filter is on: [] = "You have everything". */
  pantry_missing?: string[] | null;
};

export type ActivityEvent = {
  id: string;
  at: number;
  stage?: string;
  message: string;
  prompt_preview?: string;
  rejected?: boolean;
  web_query?: string;
  percent?: number;
};

export type SearchResponse = {
  results: SearchHit[];
  web_queried: boolean;
  web_query: string | null;
  web_imported: number;
  web_previews?: number;
  activity?: Record<string, unknown>[];
};

export type Notice = {
  kind: "info" | "success" | "error" | "progress";
  text: string;
};
