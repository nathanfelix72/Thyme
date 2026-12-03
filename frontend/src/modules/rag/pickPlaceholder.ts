// Which sticker a recipe gets. Pure logic, no React, so it can be unit-tested with plain Node
// (frontend/tests/pickPlaceholder.test.mts). The artwork itself is in illustrations/.
//
// Order of preference:
//   1. dish_type_user  - the illustration the person chose
//   2. dish_type       - the AI's judgment when the recipe was imported
//   3. tags            - the catalog's meal types (soup, dessert, ...)
//   4. title keywords
//   5. "default"
import { STICKER_KINDS } from "./illustrations/kinds.ts";
import type { StickerKind } from "./illustrations/kinds.ts";

export type PlaceholderKind = StickerKind;

export type PlaceholderInput = {
  title: string;
  tags?: string[] | null;
  dish_type?: string | null;
  dish_type_user?: string | null;
};

export function isStickerKind(value: unknown): value is PlaceholderKind {
  return typeof value === "string" && (STICKER_KINDS as readonly string[]).includes(value);
}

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

export function placeholderKind(recipe: PlaceholderInput): PlaceholderKind {
  // Anything that isn't one of the 15 kinds is ignored, so a stale or odd value never breaks a card.
  if (isStickerKind(recipe.dish_type_user)) return recipe.dish_type_user;
  if (isStickerKind(recipe.dish_type)) return recipe.dish_type;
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
