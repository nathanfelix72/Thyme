import { PREP_STYLES, PREP_STYLE_HINTS, PREP_STYLE_LABELS, toggleStyle } from "./prepStyles";
import type { PrepStyle } from "./prepStyles";

export type PrepDraft = { auto: boolean; styles: PrepStyle[]; handsOn: string };

/** Edit a recipe's prep styles and hands-on minutes (own recipes). "Automatic" lets Thyme work them out from the recipe. */
export function PrepStylesEditor({ value, onChange }: { value: PrepDraft; onChange: (next: PrepDraft) => void }) {
  return (
    <fieldset className="prep-styles-editor">
      <legend>Busy-day planning</legend>
      <label className="check-row">
        <input type="checkbox" checked={value.auto} onChange={(e) => onChange({ ...value, auto: e.target.checked })} />
        Work this out automatically from the recipe
      </label>
      <div className="prep-styles-options" aria-disabled={value.auto}>
        {PREP_STYLES.map((style) => (
          <label key={style} className="check-row" title={PREP_STYLE_HINTS[style]}>
            <input
              type="checkbox"
              disabled={value.auto}
              checked={value.styles.includes(style)}
              onChange={() => onChange({ ...value, styles: toggleStyle(value.styles, style) })}
            />
            {PREP_STYLE_LABELS[style]}
          </label>
        ))}
      </div>
      <label className="recipe-edit-field">
        Hands-on minutes
        <input
          type="number"
          min={1}
          max={1440}
          disabled={value.auto}
          value={value.handsOn}
          onChange={(e) => onChange({ ...value, handsOn: e.target.value })}
          placeholder="Time that needs you"
        />
        <span className="field-hint">Prep and attended cooking. A slow cooker recipe might need 15 even if it cooks for 8 hours.</span>
      </label>
    </fieldset>
  );
}
