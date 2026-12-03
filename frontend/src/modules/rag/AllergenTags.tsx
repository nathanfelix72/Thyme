const LABELS: Record<string, string> = {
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

function labelFor(allergen: string): string {
  return LABELS[allergen] || allergen.replace(/[_-]+/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

export function AllergenTags({ allergens }: { allergens: string[] | undefined }) {
  const tags = [...new Set((allergens || []).filter(Boolean))];
  if (!tags.length) return null;
  return (
    <span className="allergen-tags" role="group" aria-label="Recipe allergens">
      <span className="allergen-tags-label">Allergens</span>
      {tags.map((allergen) => (
        <span className="allergen-tag" key={allergen}>
          {labelFor(allergen)}
        </span>
      ))}
    </span>
  );
}
