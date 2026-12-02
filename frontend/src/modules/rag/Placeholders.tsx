import { STICKERS, STICKER_BLOB_PATH, STICKER_VIEWBOX } from "./illustrations/Stickers";
import type { StickerKind } from "./illustrations/Stickers";

/** Placeholder pictures for recipes without a photo: the "Sticker" illustration set. The artwork
 *  lives in illustrations/ (generated from the JSON the designer supplied); this file only picks
 *  which sticker a recipe gets. */

export type PlaceholderKind = StickerKind;

// Catalog meal types / categories (recipe tags) -> sticker. These are checked FIRST.
// Vague meal types (appetizer, snack, main course, dinner, lunch) are deliberately NOT here:
// they say nothing about the dish, so those recipes go on to the title keywords below.
const TAG_KIND: Record<string, PlaceholderKind> = {
  soup: "soup",
  soups: "soup",
  stew: "soup",
  salad: "salad",
  salads: "salad",
  cookie: "cookies",
  cookies: "cookies",
  brownie: "cookies",
  brownies: "cookies",
  bar: "cookies",
  bars: "cookies",
  bread: "bread",
  breads: "bread",
  "quick bread": "bread",
  dessert: "dessert",
  desserts: "dessert",
  candy: "dessert",
  "decorations & frostings": "dessert",
  breakfast: "breakfast",
  brunch: "breakfast",
  pasta: "pasta",
  rice: "rice",
  poultry: "poultry",
  chicken: "poultry",
  turkey: "poultry",
  beef: "meat",
  pork: "meat",
  meat: "meat",
  seafood: "seafood",
  fish: "seafood",
  vegetables: "veg",
  vegetable: "veg",
  "side dish": "veg",
  side: "veg",
  condiment: "sauce",
  condiments: "sauce",
  sauce: "sauce",
  sauces: "sauce",
  dressing: "sauce",
  beverage: "drink",
  beverages: "drink",
  drink: "drink",
  drinks: "drink",
  cocktail: "drink",
};

// A recipe with several meal types ("Appetizer; Main Course; Salad; Side Dish") gets the more
// specific sticker: this is the order they are tried in.
const TAG_PRIORITY: PlaceholderKind[] = [
  "soup", "bread", "cookies", "dessert", "breakfast", "salad", "pasta", "rice",
  "poultry", "meat", "seafood", "drink", "sauce", "veg",
];

// Fallback for recipes with no usable tags (web imports, uploads, vague meal types).
// Earlier entries win, so "Chicken Noodle Soup" is a soup and "Beef Lasagna" is pasta.
const TITLE_KEYWORDS: [PlaceholderKind, RegExp][] = [
  ["soup", /\b(soups?|stews?|chowder|chili|bisque|broth|gumbo)\b/i],
  ["salad", /\b(salads?|slaw)\b/i],
  ["cookies", /\b(cookies?|brownies?|bars?|biscotti|blondies?|snickerdoodles?|shortbread)\b/i],
  ["bread", /\b(breads?|(?<!egg |spring |sushi |cinnamon )rolls?|biscuits?|muffins?|bagels?|loaf|focaccia|buns?|scones?|cornbread|sourdough|cinnamon rolls?|flatbread|pizzas?|bruschetta|toast(?:ed)?)\b/i],
  ["dessert", /\b(cakes?|(?<!shepherd's |shepherds |pot |meat |pork |chicken |turkey )pie|cobbler|pudding|ice cream|cupcakes?|fudge|tarts?|frosting|cheesecake|crisp|truffles?|candy|mousse|macarons?|pralines?|flan|pudim|caramel)\b/i],
  ["breakfast", /\b(pancakes?|waffles?|omelet+e?s?|french toast|oatmeal|granola|scrambles?|frittata|breakfast|crepes?|hash browns?|eggs?(?! rolls?))\b/i],
  ["drink", /\b(smoothies?|lemonade|tea|coffee|cocktails?|punch|juice|latte|lassi|milkshakes?)\b/i],
  ["pasta", /\b(pasta|spaghetti|lasagn[ae]|noodles?|macaroni|mac|fettuccine|alfredo|penne|ravioli|gnocchi|linguine|ziti|tortellini|orzo|ramen|raviolis?|pho|lo mein)\b/i],
  ["rice", /\b(rice|risotto|quinoa|bowls?|pilaf|paella|couscous|burrito bowls?)\b/i],
  ["sauce", /\b(sauces?|dressing|gravy|salsa|dips?|marinade|vinaigrette|pesto|jam|syrup|hummus|relish|aioli|queso|guacamole|honey butter)\b/i],
  ["poultry", /\b(chicken|turkey|duck|wings?|hen)\b/i],
  ["seafood", /\b(salmon|shrimp|fish|tuna\w*|cod|tilapia|crab|lobster|scallops?|clams?|prawns?|halibut|trout|seafood)\b/i],
  ["meat", /\b(beef|pork|steaks?|burgers?|meatballs?|meatloaf|ribs|roast|brisket|sausages?|ham|bacon|lamb|tacos?|shepherd'?s|sandwich(?:es)?|subs?|croque|hot dogs?|bbq|barbecue|carnitas|patty|patties|pulled)\b/i],
  ["veg", /\b(vegetables?|veggies?|potato(?:es)?|tomato(?:es)?|peppers?|falafel|sides?|fries|beans|broccoli|carrots?|squash|corn|greens|stuffing|mashed|pickles?|asparagus|cauliflower|zucchini)\b/i],
];

export function placeholderKind(recipe: { title: string; tags?: string[] | null }): PlaceholderKind {
  const fromTags = new Set<PlaceholderKind>();
  for (const tag of recipe.tags ?? []) {
    const kind = TAG_KIND[tag.trim().toLowerCase()];
    if (kind) fromTags.add(kind);
  }
  const byTag = TAG_PRIORITY.find((kind) => fromTags.has(kind));
  if (byTag) return byTag;
  const text = `${recipe.title} ${(recipe.tags ?? []).join(" ")}`;
  return TITLE_KEYWORDS.find(([, pattern]) => pattern.test(text))?.[0] ?? "default";
}

/** Decorative: the recipe title is always shown next to it, so it is hidden from screen readers.
 *  Colors come from CSS variables (see .sticker in index.css) and follow light/dark mode. */
export function RecipePlaceholder({ kind }: { kind: PlaceholderKind }) {
  const Art = STICKERS[kind];
  return (
    <svg
      className={`recipe-image-ph sticker sticker-${kind}`}
      viewBox={STICKER_VIEWBOX}
      preserveAspectRatio="xMidYMid meet"
      aria-hidden="true"
      focusable="false"
    >
      <path d={STICKER_BLOB_PATH} className="sticker-blob" />
      <Art />
    </svg>
  );
}
