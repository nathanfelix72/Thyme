import { scaledLabel } from "./scaling";

/**
 * Servings stepper for the ingredient list. Starts at the household's size for recipes that serve people;
 * "Reset to recipe" shows the original. Display only: nothing here changes the stored recipe.
 */
export function ServingsScaler({ base, target, people, yieldText, onChange }: {
  base: number | null; target: number | null; people: boolean; yieldText?: string | null; onChange: (servings: number) => void;
}) {
  if (!base) return <p className="servings-note">Servings not listed, so amounts are shown as written.</p>;
  const current = target ?? base;
  const label = scaledLabel(current, base);
  return (
    <div className="servings-scaler">
      <div className="servings-scaler-row">
        <span className="servings-scaler-label">{people ? "Servings" : `Makes ${yieldText || base}`}</span>
        <button type="button" className="servings-step" aria-label="Fewer servings" disabled={current <= 1} onClick={() => onChange(current - 1)}>−</button>
        <input
          className="servings-input"
          type="number"
          min={1}
          max={99}
          value={current}
          aria-label="Servings"
          onChange={(e) => { const n = Math.round(Number(e.target.value)); if (n >= 1 && n <= 99) onChange(n); }}
        />
        <button type="button" className="servings-step" aria-label="More servings" disabled={current >= 99} onClick={() => onChange(current + 1)}>+</button>
        {label ? <button type="button" className="text-btn" onClick={() => onChange(base)}>Reset to recipe</button> : null}
      </div>
      {label ? <p className="servings-note"><strong>{label}</strong>. Recipe serves {base}; steps are not rescaled.</p> : null}
      {!people && !label ? <p className="servings-note">This yield isn't a number of people, so amounts are shown as written.</p> : null}
    </div>
  );
}
