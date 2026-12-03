import type { ReactElement } from "react";

/** Small pictograms for the 9 FDA major allergens, keyed the same as allergen_rules.COMMON_ALLERGENS. */
export const ALLERGEN_ICON_LABELS: Record<string, string> = {
  dairy: "Dairy",
  egg: "Egg",
  fish: "Fish",
  shellfish: "Shellfish",
  tree_nut: "Tree nut",
  peanut: "Peanut",
  wheat: "Wheat / gluten",
  soy: "Soy",
  sesame: "Sesame",
};

function DairyIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M9 2h6v4.2l2.4 3.1c.4.5.6 1.2.6 1.8V20a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2v-8.9c0-.66.2-1.3.6-1.8L9 6.2V2Z" fill="currentColor" />
    </svg>
  );
}

function EggIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 22c-4.1 0-7-4-7-9C5 8 8.1 2 12 2s7 6 7 11c0 5-2.9 9-7 9Z" fill="currentColor" />
    </svg>
  );
}

function FishIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path
        d="M1.5 12c3-5 9-7.5 14-5.3 1.6.7 3 1.8 4 3.1L22.5 7v10l-3-2.8c-1 1.3-2.4 2.4-4 3.1-5 2.2-11-.3-14-5.3Z"
        fill="currentColor"
        fillRule="evenodd"
      />
      <circle cx="7.2" cy="11.3" r="1.3" fill="var(--allergen-icon-bg, #fff)" />
    </svg>
  );
}

function ShellfishIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path
        d="M3.5 14.5C3.5 8.3 7.3 3 12 2c.6 2.4-.1 4.3-1.3 5.6 3.3 0 6.2 1.6 7.2 4.3 1 2.8-1 5.6-4.4 6.8-4.3 1.6-9.4.2-10.9-2.3-.2-.3.3-1.6.9-1.9Z"
        fill="currentColor"
      />
    </svg>
  );
}

function TreeNutIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M7.5 8.3C7.5 5.4 9.5 2.5 12 2.5s4.5 2.9 4.5 5.8c2.2.6 3.7 3.2 3.7 6.2 0 4.1-3.3 6.5-8.2 6.5s-8.2-2.4-8.2-6.5c0-3 1.5-5.6 3.7-6.2Z" fill="currentColor" />
      <rect x="11.1" y="7.4" width="1.8" height="3.2" rx="0.9" fill="var(--allergen-icon-bg, #fff)" />
    </svg>
  );
}

function PeanutIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M9.2 2.3C6.3 2.9 4.5 5.6 5 8.4c.2 1 .6 1.8.6 1.8s-1.8 1.6-1.8 4.3c0 3.5 2.6 6.3 6 6.7 2.6.3 4.9-1 5.8-3.2.6-1.5.4-2.9.4-2.9s2.3-.4 3.3-2.6c1.2-2.5.2-5.5-2.3-6.7-1.4-.6-2.8-.4-2.8-.4s.2-1.9-.9-3.5C12.1 1 10.4 2 9.2 2.3Z" fill="currentColor" />
      <rect x="8.4" y="10.6" width="7.2" height="1.6" rx="0.8" fill="var(--allergen-icon-bg, #fff)" />
    </svg>
  );
}

function WheatIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <rect x="11.1" y="2" width="1.8" height="20" rx="0.9" fill="currentColor" />
      <ellipse cx="9.3" cy="5" rx="2.3" ry="1.5" transform="rotate(-35 9.3 5)" fill="currentColor" />
      <ellipse cx="14.7" cy="5" rx="2.3" ry="1.5" transform="rotate(35 14.7 5)" fill="currentColor" />
      <ellipse cx="9.3" cy="9.6" rx="2.3" ry="1.5" transform="rotate(-35 9.3 9.6)" fill="currentColor" />
      <ellipse cx="14.7" cy="9.6" rx="2.3" ry="1.5" transform="rotate(35 14.7 9.6)" fill="currentColor" />
      <ellipse cx="9.3" cy="14.2" rx="2.3" ry="1.5" transform="rotate(-35 9.3 14.2)" fill="currentColor" />
      <ellipse cx="14.7" cy="14.2" rx="2.3" ry="1.5" transform="rotate(35 14.7 14.2)" fill="currentColor" />
    </svg>
  );
}

function SoyIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M8 2.3c4 0 8 3.3 8 9.5 0 4.7-3.2 8.2-7.1 8.2S1.5 20.3 2.6 15.3C3.6 11 5.4 2.3 8 2.3Z" fill="currentColor" />
      <circle cx="8.9" cy="9.3" r="1.7" fill="var(--allergen-icon-bg, #fff)" />
      <circle cx="10.4" cy="15.4" r="1.7" fill="var(--allergen-icon-bg, #fff)" />
    </svg>
  );
}

function SesameIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <ellipse cx="7" cy="9" rx="2.6" ry="1.7" transform="rotate(-25 7 9)" fill="currentColor" />
      <ellipse cx="14" cy="6.5" rx="2.6" ry="1.7" transform="rotate(-10 14 6.5)" fill="currentColor" />
      <ellipse cx="10" cy="15" rx="2.6" ry="1.7" transform="rotate(10 10 15)" fill="currentColor" />
      <ellipse cx="17.3" cy="14.3" rx="2.6" ry="1.7" transform="rotate(30 17.3 14.3)" fill="currentColor" />
      <ellipse cx="13.3" cy="20" rx="2.6" ry="1.7" transform="rotate(-5 13.3 20)" fill="currentColor" />
    </svg>
  );
}

const ICONS: Record<string, () => ReactElement> = {
  dairy: DairyIcon,
  egg: EggIcon,
  fish: FishIcon,
  shellfish: ShellfishIcon,
  tree_nut: TreeNutIcon,
  peanut: PeanutIcon,
  wheat: WheatIcon,
  soy: SoyIcon,
  sesame: SesameIcon,
};

function allergenLabel(allergen: string): string {
  return ALLERGEN_ICON_LABELS[allergen] || allergen.replace(/[_-]+/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

// Mirrors backend/app/modules/recipes/allergen_rules.py's keyword table: the catalog
// row for an ingredient_id can lag or miss an allergen that's spelled out right in its
// own name (e.g. "edamame" -> soy), so this is unioned with the catalog lookup rather
// than relying on the catalog alone.
const KEYWORD_ALLERGENS: Record<string, string> = {
  cheese: "dairy", milk: "dairy", butter: "dairy", cream: "dairy", yogurt: "dairy",
  feta: "dairy", mozzarella: "dairy", parmesan: "dairy", parmigiano: "dairy", ricotta: "dairy",
  buttermilk: "dairy", mascarpone: "dairy", brie: "dairy", gouda: "dairy", cheddar: "dairy",
  provolone: "dairy", gruyere: "dairy", queso: "dairy", ghee: "dairy", whey: "dairy", casein: "dairy",
  flour: "wheat", bread: "wheat", pasta: "wheat", noodle: "wheat", bun: "wheat",
  baguette: "wheat", orzo: "wheat", gnocchi: "wheat", tortellini: "wheat", breadcrumb: "wheat",
  couscous: "wheat", cracker: "wheat", pretzel: "wheat", pita: "wheat", macaroni: "wheat",
  spaghetti: "wheat", penne: "wheat", rigatoni: "wheat", linguine: "wheat", fettuccine: "wheat",
  vermicelli: "wheat", farro: "wheat", barley: "wheat", semolina: "wheat",
  egg: "egg", mayonnaise: "egg", mayo: "egg", meringue: "egg",
  almond: "tree_nut", pecan: "tree_nut", walnut: "tree_nut", cashew: "tree_nut",
  pistachio: "tree_nut", hazelnut: "tree_nut", macadamia: "tree_nut",
  peanut: "peanut",
  salmon: "fish", tuna: "fish", cod: "fish", anchovy: "fish", halibut: "fish", trout: "fish",
  sardine: "fish", mackerel: "fish", tilapia: "fish", swordfish: "fish", herring: "fish",
  snapper: "fish", catfish: "fish", mahi: "fish",
  shrimp: "shellfish", crab: "shellfish", lobster: "shellfish", mussel: "shellfish",
  clam: "shellfish", oyster: "shellfish", scallop: "shellfish", crawfish: "shellfish", prawn: "shellfish",
  soy: "soy", miso: "soy", tofu: "soy", edamame: "soy", tamari: "soy", tempeh: "soy", soybean: "soy",
  sesame: "sesame", tahini: "sesame",
};

const KEYWORD_PATTERNS = Object.entries(KEYWORD_ALLERGENS).map(
  ([keyword, allergen]) => [new RegExp(`\\b${keyword}\\b`, "i"), allergen] as const,
);

/** Same-keyword fallback used client-side — see KEYWORD_ALLERGENS above. */
export function findTextAllergens(text: string | null | undefined): string[] {
  if (!text) return [];
  const hits = new Set<string>();
  for (const [pattern, allergen] of KEYWORD_PATTERNS) {
    if (pattern.test(text)) hits.add(allergen);
  }
  return [...hits];
}

export function AllergenIcon({ allergen }: { allergen: string }) {
  const Icon = ICONS[allergen];
  if (!Icon) return null;
  const label = allergenLabel(allergen);
  return (
    <span className="allergen-icon" aria-label={label} tabIndex={0}>
      <Icon />
      <span className="allergen-icon-tooltip" role="tooltip">{label}</span>
    </span>
  );
}

/** Icon badges for one ingredient line — only the allergens it itself carries. */
export function AllergenIconRow({ allergens }: { allergens: string[] | undefined }) {
  const tags = [...new Set((allergens || []).filter((allergen) => ICONS[allergen]))];
  if (!tags.length) return null;
  return (
    <span className="allergen-icon-row" role="group" aria-label="Contains">
      {tags.map((allergen) => (
        <AllergenIcon key={allergen} allergen={allergen} />
      ))}
    </span>
  );
}
