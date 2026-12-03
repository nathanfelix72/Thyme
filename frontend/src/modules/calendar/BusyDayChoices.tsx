import { BUSY_ICONS, busyIntent, optionTitle, optionWhen } from "./busyDays";
import type { BusyOption, PlanMealLike } from "./busyDays";
import "./busy-days.css";

/**
 * A day with no time to cook: the ways to still eat well, as choices (icon, recipe, when the hands-on
 * time happens). The selected one is highlighted; picking another sends the same chat command as typing
 * it ("make Tuesday leftovers"), so the plan, the budget and the calendar events all update together.
 */
export function BusyDayChoices({ meal, timezone, disabled, onChoose }: {
  meal: PlanMealLike; timezone: string; disabled: boolean; onChoose: (message: string) => void;
}) {
  const options: BusyOption[] = meal.busy_options ?? [];
  return (
    <div className="busy-day">
      <p className="busy-day-title">No time to cook tonight</p>
      {meal.busy_note ? <p className="busy-day-note">{meal.busy_note}</p> : null}
      <ul className="busy-options" role="radiogroup" aria-label="Choose how to handle this day">
        {options.map((option) => {
          const selected = option.id === meal.busy_selected;
          return (
            <li key={option.id}>
              <button
                type="button"
                role="radio"
                aria-checked={selected}
                className={`busy-option${selected ? " is-selected" : ""}`}
                disabled={disabled}
                onClick={() => { if (!selected) onChoose(busyIntent(option.kind, meal.date)); }}
              >
                <span className="busy-option-icon" aria-hidden="true">{BUSY_ICONS[option.kind]}</span>
                <span className="busy-option-text">
                  <strong>{optionTitle(option)}</strong>
                  <span className="busy-option-when">{optionWhen(option, timezone)}</span>
                </span>
                {selected ? <span className="busy-option-check" aria-label="Selected">✓</span> : null}
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
