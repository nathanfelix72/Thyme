import { BUSY_ICONS } from "./busyDays";
import type { NightChoice } from "../plan/planView";
import "./busy-days.css";

/**
 * A night with no time to cook: the ways to still eat well, as visible buttons (icon, recipe, when the hands-on
 * time happens). The selected one is highlighted; picking another sends the same chat command as typing it
 * ("make Tuesday leftovers"), so the plan, the budget and the calendar events all update together. On a night
 * where nothing fits, the ways are shown greyed with what each one would need.
 */
export function BusyDayChoices({ title, note, choices, disabled, onChoose }: {
  title: string; note: string | null; choices: NightChoice[]; disabled: boolean; onChoose: (message: string) => void;
}) {
  return (
    <div className="busy-day">
      <p className="busy-day-title">{title}</p>
      {note ? <p className="busy-day-note">{note}</p> : null}
      <ul className="busy-options" role="radiogroup" aria-label={title}>
        {choices.map((choice) => (
          <li key={choice.id}>
            <button
              type="button"
              role="radio"
              aria-checked={choice.selected}
              className={`busy-option${choice.selected ? " is-selected" : ""}`}
              disabled={disabled || (!choice.selected && !choice.command)}
              onClick={() => { if (choice.command) onChoose(choice.command); }}
            >
              <span className="busy-option-icon" aria-hidden="true">{BUSY_ICONS[choice.kind]}</span>
              <span className="busy-option-text">
                <strong>{choice.title}</strong>
                <span className="busy-option-when">{choice.when}</span>
              </span>
              {choice.selected ? <span className="busy-option-check" aria-label="Selected">✓</span> : null}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
