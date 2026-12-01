import { useEffect, useState } from "react";
import { apiFetch } from "../lib/api";

type AllergenOption = { id: string; label: string };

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
      .then((list) => setOptions(list || []))
      .catch(() => setOptions([]));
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
