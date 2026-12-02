import type { ReactElement } from "react";

/** Built-in placeholder pictures for recipes without a photo. Pure SVG, no external services;
 *  colors come from CSS variables (see .recipe-image-ph) so they follow light/dark mode. */

export type PlaceholderKind =
  | "soup"
  | "salad"
  | "bread"
  | "dessert"
  | "breakfast"
  | "main"
  | "side"
  | "sauce"
  | "drink"
  | "default";

// Catalog meal types / categories (recipe tags) -> picture. These are checked FIRST.
const TAG_KIND: Record<string, PlaceholderKind> = {
  soup: "soup",
  soups: "soup",
  stew: "soup",
  bread: "bread",
  "quick bread": "bread",
  breads: "bread",
  dessert: "dessert",
  desserts: "dessert",
  candy: "dessert",
  "decorations & frostings": "dessert",
  breakfast: "breakfast",
  brunch: "breakfast",
  salad: "salad",
  salads: "salad",
  beverage: "drink",
  beverages: "drink",
  drink: "drink",
  drinks: "drink",
  cocktail: "drink",
  condiment: "sauce",
  condiments: "sauce",
  sauce: "sauce",
  sauces: "sauce",
  dressing: "sauce",
  "side dish": "side",
  side: "side",
  vegetables: "side",
  appetizer: "side",
  snack: "side",
  "main course": "main",
  "main dish": "main",
  dinner: "main",
  lunch: "main",
  pasta: "main",
};

// When a recipe has several meal types ("Appetizer; Main Course; Salad"), the more specific
// picture wins: this is the order they are tried in.
const PRIORITY: PlaceholderKind[] = ["soup", "bread", "dessert", "breakfast", "salad", "drink", "sauce", "side", "main"];

// Fallback for recipes with no usable tags (web imports, uploads, catalog rows without a meal type).
const TITLE_KEYWORDS: [PlaceholderKind, RegExp][] = [
  ["soup", /\b(soups?|stews?|chowder|chili|bisque|broth|gumbo)\b/i],
  ["salad", /\b(salads?|slaw)\b/i],
  ["bread", /\b(breads?|(?<!egg |spring |sushi )rolls?|biscuits?|muffins?|bagels?|loaf|focaccia|buns?|scones?|cornbread|sourdough)\b/i],
  ["dessert", /\b(cakes?|cookies?|brownies?|(?<!shepherd's |shepherds |pot |meat |pork |chicken )pie|cobbler|pudding|ice cream|cupcakes?|fudge|tarts?|frosting|cheesecake|crisp|truffles?|candy|mousse|macarons?|pralines?|flan|pudim)\b/i],
  ["breakfast", /\b(pancakes?|waffles?|omelet+e?s?|french toast|oatmeal|granola|scrambles?|frittata|breakfast|crepes?|hash browns?)\b/i],
  ["drink", /\b(smoothies?|lemonade|tea|coffee|cocktails?|punch|juice|latte|lassi|milkshakes?)\b/i],
  ["sauce", /\b(sauces?|dressing|gravy|salsa|dips?|marinade|vinaigrette|pesto|jam|syrup|hummus|relish|aioli|queso|guacamole|honey butter)\b/i],
  ["side", /\b(sides?|rice|potatoes?|beans|vegetables?|fries|stuffing|mashed|pickles?)\b/i],
  ["main", /\b(chicken|beef|pork|steaks?|salmon|fish|shrimp|turkey|lasagna|pasta|spaghetti|tacos?|burgers?|pizza|curry|stir.?fry|meatballs?|roast|ribs|enchiladas?|burritos?|casserole|noodles?|sandwich(?:es)?|subs?|croque|wraps?|quesadillas?|shepherd'?s|pot pie|egg rolls?|spring rolls?|sushi|dumplings?|kebabs?|wings)\b/i],
];

export function placeholderKind(recipe: { title: string; tags?: string[] | null }): PlaceholderKind {
  const fromTags = new Set<PlaceholderKind>();
  for (const tag of recipe.tags ?? []) {
    const kind = TAG_KIND[tag.trim().toLowerCase()];
    if (kind) fromTags.add(kind);
  }
  const byTag = PRIORITY.find((kind) => fromTags.has(kind));
  if (byTag) return byTag;
  const text = `${recipe.title} ${(recipe.tags ?? []).join(" ")}`;
  return TITLE_KEYWORDS.find(([, pattern]) => pattern.test(text))?.[0] ?? "default";
}

const ART: Record<PlaceholderKind, ReactElement> = {
  soup: (
    <>
      <path d="M44 56h72a36 36 0 0 1-72 0z" className="ph-ink" />
      <ellipse cx="80" cy="56" rx="36" ry="8" className="ph-accent" />
      <path d="M62 38c-6-6 6-10 0-16M80 36c-6-6 6-10 0-16M98 38c-6-6 6-10 0-16" className="ph-line" />
      <rect x="64" y="94" width="32" height="4" rx="2" className="ph-ink" />
    </>
  ),
  salad: (
    <>
      <path d="M38 62h84a42 34 0 0 1-84 0z" className="ph-ink" />
      <ellipse cx="62" cy="54" rx="16" ry="9" transform="rotate(-25 62 54)" className="ph-accent" />
      <ellipse cx="86" cy="50" rx="17" ry="9" transform="rotate(15 86 50)" className="ph-leaf" />
      <ellipse cx="104" cy="58" rx="14" ry="8" transform="rotate(-10 104 58)" className="ph-accent" />
      <circle cx="78" cy="44" r="5" className="ph-leaf" />
    </>
  ),
  bread: (
    <>
      <path d="M32 78c-6-30 20-44 48-44s54 14 48 44c-2 8-10 10-16 10H48c-6 0-14-2-16-10z" className="ph-ink" />
      <path d="M60 46l-8 24M82 42l-8 28M104 46l-8 24" className="ph-line-accent" />
    </>
  ),
  dessert: (
    <>
      <path d="M36 88l88-8-16-44z" className="ph-ink" />
      <path d="M36 88l88-8v-8l-86 8z" className="ph-accent" />
      <path d="M108 36l-22 4 6 16" className="ph-line-accent" />
      <circle cx="104" cy="32" r="7" className="ph-accent" />
      <rect x="30" y="90" width="100" height="5" rx="2.5" className="ph-ink" />
    </>
  ),
  breakfast: (
    <>
      <circle cx="80" cy="62" r="42" className="ph-ink" />
      <path d="M52 62c0-16 14-24 28-24s30 10 26 28-14 22-30 20-24-8-24-24z" className="ph-paper" />
      <circle cx="82" cy="60" r="12" className="ph-accent" />
      <rect x="118" y="58" width="30" height="8" rx="4" className="ph-ink" />
    </>
  ),
  main: (
    <>
      <circle cx="80" cy="62" r="40" className="ph-ink" />
      <circle cx="80" cy="62" r="30" className="ph-bg-fill" />
      <path d="M62 66c0-14 12-22 24-20s14 14 6 22-30 6-30-2z" className="ph-accent" />
      <circle cx="94" cy="74" r="6" className="ph-leaf" />
      <path d="M24 34v44M20 34v14M28 34v14M24 48v30" className="ph-line" />
      <path d="M136 34c-6 6-6 22 0 28v18" className="ph-line" />
    </>
  ),
  side: (
    <>
      <ellipse cx="80" cy="86" rx="46" ry="10" className="ph-ink" />
      <path d="M40 66h80c0 14-18 22-40 22S40 80 40 66z" className="ph-ink" />
      <ellipse cx="80" cy="66" rx="40" ry="8" className="ph-bg-fill" />
      <circle cx="62" cy="62" r="6" className="ph-accent" />
      <circle cx="78" cy="58" r="6" className="ph-leaf" />
      <circle cx="94" cy="62" r="6" className="ph-accent" />
      <circle cx="108" cy="58" r="5" className="ph-leaf" />
    </>
  ),
  sauce: (
    <>
      <rect x="54" y="46" width="52" height="52" rx="10" className="ph-ink" />
      <rect x="58" y="32" width="44" height="14" rx="4" className="ph-accent" />
      <rect x="62" y="58" width="36" height="28" rx="6" className="ph-paper" />
      <path d="M80 63c-7 8-9 13-9 16a9 9 0 0 0 18 0c0-3-2-8-9-16z" className="ph-accent" />
      <path d="M80 63c-7 8-9 13-9 16a9 9 0 0 0 18 0c0-3-2-8-9-16z" className="ph-line-ink" style={{ strokeWidth: 2 }} />
    </>
  ),
  drink: (
    <>
      <path d="M52 40h56l-6 54H58z" className="ph-ink" />
      <path d="M57 58h46l-3 30H60z" className="ph-accent" />
      <path d="M92 22l-8 34" className="ph-line-accent" />
      <circle cx="108" cy="42" r="12" className="ph-leaf" />
      <circle cx="108" cy="42" r="7" className="ph-accent" />
    </>
  ),
  default: (
    <>
      <path d="M80 100c-2-26 2-50 22-70" className="ph-line-ink" />
      <ellipse cx="94" cy="68" rx="12" ry="6" transform="rotate(-50 94 68)" className="ph-accent" />
      <ellipse cx="68" cy="62" rx="12" ry="6" transform="rotate(40 68 62)" className="ph-leaf" />
      <ellipse cx="100" cy="46" rx="11" ry="5.5" transform="rotate(-55 100 46)" className="ph-leaf" />
      <ellipse cx="76" cy="44" rx="11" ry="5.5" transform="rotate(35 76 44)" className="ph-accent" />
      <ellipse cx="106" cy="30" rx="9" ry="4.5" transform="rotate(-60 106 30)" className="ph-accent" />
    </>
  ),
};

/** Decorative: the recipe title is always shown next to it. */
export function RecipePlaceholder({ kind }: { kind: PlaceholderKind }) {
  return (
    <svg
      className={`recipe-image-ph ph-${kind}`}
      viewBox="0 0 160 120"
      preserveAspectRatio="xMidYMid slice"
      aria-hidden="true"
      focusable="false"
    >
      <rect width="160" height="120" className="ph-bg" />
      <circle cx="80" cy="60" r="54" className="ph-halo" />
      {ART[kind]}
    </svg>
  );
}
