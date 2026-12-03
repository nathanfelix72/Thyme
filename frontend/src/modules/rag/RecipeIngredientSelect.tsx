import { useMemo, useState } from "react";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "./helpers";
import { rememberIngredientOption, type IngredientOption } from "./IngredientTypeahead";

type IngredientValue = {
  name: string;
  ingredient_id: string | null;
};

/** What `onChange` carries after an AI resolve: quantity/unit/notes parsed out
 * of the raw text, so the caller can fill its own fields with whatever
 * wasn't already there instead of the typed detail just vanishing. Only
 * `name`/`ingredient_id` are set otherwise (a plain dropdown pick, or
 * free typing). */
export type IngredientSelectChange = IngredientValue & {
  quantity?: string | null;
  unit?: string | null;
  preparation?: string | null;
};

type Props = {
  value: IngredientValue;
  options: IngredientOption[];
  disabled?: boolean;
  onChange: (value: IngredientSelectChange) => void;
};

export function RecipeIngredientSelect({ value, options, disabled, onChange }: Props) {
  const [open, setOpen] = useState(false);
  const [resolving, setResolving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const matches = useMemo(() => {
    const query = value.name.trim().toLowerCase();
    if (!query) return [];
    return options
      .filter((option) => option.aliases.some((alias) => alias.toLowerCase().includes(query)))
      .slice(0, 8);
  }, [options, value.name]);
  const hasExactMatch = options.some((option) =>
    option.aliases.some((alias) => alias.toLowerCase() === value.name.trim().toLowerCase()),
  );

  function choose(option: IngredientOption) {
    onChange({ name: option.label, ingredient_id: option.id });
    setError(null);
    setOpen(false);
  }

  async function resolveWithAi() {
    const name = value.name.trim();
    if (!name || resolving) return;
    setResolving(true);
    setError(null);
    try {
      const res = await apiFetch("/api/ingredients/resolve", {
        method: "POST",
        body: JSON.stringify({ name }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not resolve ingredient"));
      const entry = data.entry as {
        id?: string;
        aliases?: string[];
        status?: IngredientOption["status"];
        allergens?: string[];
      } | undefined;
      const id = String(data.ingredient_id || entry?.id || "");
      if (!id) throw new Error("Ingredient resolution returned no database ID.");
      const label = entry?.aliases?.[0] || id.replace(/_/g, " ");
      rememberIngredientOption({
        id,
        label,
        aliases: entry?.aliases?.length ? entry.aliases : [label],
        status: entry?.status,
        allergens: entry?.allergens || [],
      });
      onChange({
        name: label,
        ingredient_id: id,
        quantity: typeof data.quantity === "string" ? data.quantity : null,
        unit: typeof data.unit === "string" ? data.unit : null,
        preparation: typeof data.preparation === "string" ? data.preparation : null,
      });
      setOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not resolve ingredient");
    } finally {
      setResolving(false);
    }
  }

  return (
    <div className="ingredient-picker recipe-ingredient-picker">
      <input
        className="recipe-edit-name"
        value={value.name}
        disabled={disabled || resolving}
        placeholder="Search ingredient database…"
        aria-label="Ingredient from database"
        aria-invalid={Boolean(value.name.trim() && !value.ingredient_id)}
        onChange={(event) => {
          onChange({ name: event.target.value, ingredient_id: null });
          setError(null);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => window.setTimeout(() => setOpen(false), 120)}
        onKeyDown={(event) => {
          if (event.key === "Escape") setOpen(false);
          if (event.key === "Enter" && matches.length === 1) {
            event.preventDefault();
            choose(matches[0]);
          }
        }}
      />
      {open && (matches.length > 0 || value.name.trim()) ? (
        <ul className="ingredient-dropdown">
          {matches.map((option) => (
            <li key={option.id}>
              <button
                type="button"
                onMouseDown={(event) => {
                  event.preventDefault();
                  choose(option);
                }}
              >
                {option.label}
              </button>
            </li>
          ))}
          {!hasExactMatch && value.name.trim() ? (
            <li>
              <button
                type="button"
                className="ingredient-dropdown-ai"
                disabled={disabled || resolving}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => void resolveWithAi()}
              >
                {resolving ? "Resolving with AI…" : "Resolve or add with AI"}
              </button>
            </li>
          ) : null}
        </ul>
      ) : null}
      {value.name.trim() && !value.ingredient_id ? (
        <small className="ingredient-selection-hint">Select a database match or resolve this ingredient with AI.</small>
      ) : null}
      {error ? <small className="ingredient-selection-error" role="alert">{error}</small> : null}
    </div>
  );
}
