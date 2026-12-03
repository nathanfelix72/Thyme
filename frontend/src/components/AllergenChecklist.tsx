import { useEffect, useState } from "react";
import { apiFetch } from "../lib/api";

type AllergenOption = { id: string; label: string };

// Used only if /api/ingredients/allergens fails or returns nothing, so the
// checklist isn't just blank.
const FALLBACK_ALLERGENS: AllergenOption[] = [
  { id: "dairy", label: "Dairy" },
  { id: "egg", label: "Egg" },
  { id: "fish", label: "Fish" },
  { id: "shellfish", label: "Shellfish" },
  { id: "tree_nut", label: "Tree nut" },
  { id: "peanut", label: "Peanut" },
  { id: "wheat", label: "Wheat / gluten" },
  { id: "soy", label: "Soy" },
  { id: "sesame", label: "Sesame" },
];

/** Allergen checkbox grid backed by GET /api/ingredients/allergens.
 *  Shared by Profile (Preferences tab) and the /setup wizard. */
export function AllergenChecklist({
  value,
  onChange,
}: {
  value: string[];
  onChange: (next: string[]) => void;
}) {
  const [options, setOptions] = useState<AllergenOption[]>([]);

  useEffect(() => {
    apiFetch("/api/ingredients/allergens")
      .then((res) => (res.ok ? res.json() : []))
      .then((list) => setOptions(Array.isArray(list) && list.length > 0 ? list : FALLBACK_ALLERGENS))
      .catch(() => setOptions(FALLBACK_ALLERGENS));
  }, []);

  function toggle(id: string) {
    onChange(value.includes(id) ? value.filter((a) => a !== id) : [...value, id]);
  }

  return (
    <fieldset className="settings-fieldset">
      <legend>Allergies</legend>
      <div className="allergen-grid">
        {options.map((option) => (
          <label key={option.id} className="allergen-option">
            <input
              type="checkbox"
              checked={value.includes(option.id)}
              onChange={() => toggle(option.id)}
            />
            {option.label}
          </label>
        ))}
      </div>
      <span className="field-hint">
        Resolved against every ingredient tagged with that allergen, so
        matching recipes are excluded from search exactly — not by
        guessing at word matches.
      </span>
    </fieldset>
  );
}
