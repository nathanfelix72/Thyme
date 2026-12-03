import { Link } from "react-router-dom";
import { Calendar, Stepper } from "../shop/ChooseRecipes";
import "../shop/shop.css";
import { AIMS, COMING_SOON, money, plannerPriorities, PROMPT_LIMIT } from "./planView.ts";
import type { AimId } from "./planView.ts";
import type { usePlanFlow } from "./usePlanFlow";

type Flow = ReturnType<typeof usePlanFlow>;

const CHIP_TEXT = ["Dinners for the week", "Quick meals on busy nights"];

function addSentence(text: string, sentence: string): string {
  if (text.toLowerCase().includes(sentence.toLowerCase())) return text;
  const trimmed = text.trim();
  const joined = trimmed ? `${trimmed}${/[.!?]$/.test(trimmed) ? "" : "."} ${sentence}.` : `${sentence}.`;
  return joined.slice(0, PROMPT_LIMIT);
}

function uses(flow: Flow): string {
  const parts: string[] = [];
  if (flow.week?.calendar_connected) parts.push("calendar");
  parts.push("pantry", "sales");
  const budget = Number(flow.budget);
  const list = parts.join(", ");
  return budget > 0 ? `Uses your ${list} and ${money(budget)} budget` : `Uses your ${list}`;
}

/** Aim chips: greyed out, never hidden, when they can't be used. */
function Aims({ flow }: { flow: Flow }) {
  const budgetSet = Number(flow.budget) > 0;
  const planner = plannerPriorities(flow.aims).length;
  const known = flow.priorityIds;
  function toggle(id: AimId) {
    flow.setAims(flow.aims.includes(id) ? flow.aims.filter((a) => a !== id) : [...flow.aims, id]);
  }
  return (
    <div className="plan-aims" role="group" aria-label="Aim for">
      {AIMS.map((aim) => {
        const on = flow.aims.includes(aim.id);
        let why: string | null = null;
        if (aim.soon) why = COMING_SOON;
        else if (aim.id === "calendar" && !flow.week?.calendar_connected) why = "Connect your calendar to use this";
        else if (aim.id === "budget" && !budgetSet) why = "Set a budget for this week first";
        else if (aim.planner && known && !known.has(aim.planner)) why = COMING_SOON;
        else if (aim.planner && !on && planner >= 4) why = "Pick up to 4 of these";
        return (
          <span key={aim.id} title={why ?? undefined} className="plan-aim-wrap">
            <button
              type="button"
              className={`plan-chip${on && !why ? " is-on" : ""}`}
              aria-pressed={on && !why}
              disabled={Boolean(why)}
              onClick={() => toggle(aim.id)}
            >
              {aim.label}
            </button>
          </span>
        );
      })}
    </div>
  );
}

function Customize({ flow }: { flow: Flow }) {
  const names = flow.recipes.map((r) => ({ recipe_id: r.recipe_id, title: r.title })).sort((a, b) => a.title.localeCompare(b.title));
  return (
    <div className="plan-customize" id="plan-customize">
      <div className="plan-customize__block">
        <h3>Meals to plan</h3>
        <ul className="cal-key" aria-label="Key">
          <li><span className="cal-swatch cal-swatch--plan" /> Plan it</li>
          <li><span className="cal-swatch cal-swatch--making" /> I'm making something</li>
          <li><span className="cal-swatch" /> Skip</li>
        </ul>
        <Calendar start={flow.start} cells={flow.cells} recipes={names} onChange={flow.setCells} />
        {flow.unpicked ? (
          <p className="cal-warning" role="alert">Pick a recipe for each meal you're making</p>
        ) : null}
      </div>

      <div className="plan-customize__row">
        <Stepper label="Servings" value={flow.servings} min={1} max={24} onChange={flow.setServings} />
        <label className="choose-field">
          <span>Most time to cook</span>
          <select value={flow.maxMinutes} onChange={(e) => flow.setMaxMinutes(e.target.value)}>
            <option value="">Any</option>
            <option value="20">20 minutes</option>
            <option value="30">30 minutes</option>
            <option value="45">45 minutes</option>
            <option value="60">1 hour</option>
            <option value="90">1½ hours</option>
          </select>
        </label>
        <label className="choose-field">
          <span>Leftovers</span>
          <select value={flow.leftovers} onChange={(e) => flow.setLeftovers(Number(e.target.value))}>
            <option value={0}>None: cook every meal fresh</option>
            <option value={1}>Eat a dish again once</option>
            <option value={2}>Up to 2 times</option>
            <option value={3}>Up to 3 times</option>
          </select>
        </label>
        <label className="choose-field">
          <span>Budget for this week</span>
          <span className="plan-money">
            <span aria-hidden="true">$</span>
            <input
              type="number"
              min={0}
              inputMode="decimal"
              value={flow.budget}
              placeholder="No limit"
              onChange={(e) => flow.setBudget(e.target.value)}
            />
          </span>
        </label>
      </div>

      <div className="plan-customize__block">
        <h3>Aim for</h3>
        <Aims flow={flow} />
      </div>
      <p className="plan-customize__note">All optional. These apply to this week only.</p>
    </div>
  );
}

export function PromptBox({ flow }: { flow: Flow }) {
  const ai = flow.week?.ai;
  const blocked = ai ? !ai.ready : false;
  const budget = flow.week?.defaults.weekly_budget ?? null;
  const chips = [...CHIP_TEXT, ...(budget || Number(flow.budget) > 0 ? [`Keep it under ${money(Number(flow.budget) || (budget as number))}`] : [])];
  return (
    <form
      className="plan-prompt"
      onSubmit={(e) => {
        e.preventDefault();
        void flow.plan();
      }}
    >
      <label className="plan-prompt__label" htmlFor="plan-prompt-text">What should this week look like?</label>
      <textarea
        id="plan-prompt-text"
        rows={3}
        maxLength={PROMPT_LIMIT}
        value={flow.prompt}
        placeholder="Dinners Monday to Friday for 4. Something light Tuesday, no fish. Use up the spinach."
        onChange={(e) => flow.setPrompt(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
            e.preventDefault();
            e.currentTarget.form?.requestSubmit();
          }
        }}
      />
      <div className="plan-prompt__chips">
        {chips.map((text) => (
          <button key={text} type="button" className="plan-chip" onClick={() => flow.setPrompt(addSentence(flow.prompt, text))}>
            {text}
          </button>
        ))}
      </div>

      {blocked ? (
        <p className="plan-notice" role="alert">
          Planning needs an AI model. Set one up in <Link to="/ai-settings">AI settings</Link>.
        </p>
      ) : null}
      {flow.failure && !flow.run ? (
        <p className="plan-notice" role="alert">
          {flow.failure.needsAi ? (
            <>Planning needs an AI model. Set one up in <Link to="/ai-settings">AI settings</Link>.</>
          ) : (
            flow.failure.text
          )}
        </p>
      ) : null}

      <div className="plan-prompt__go">
        <span className="plan-prompt__uses">{uses(flow)}</span>
        <button type="submit" className="plan-btn" disabled={flow.planning || blocked || flow.unpicked > 0}>
          {flow.busy ? "Starting…" : "Plan my week"}
        </button>
      </div>

      <div className="plan-prompt__foot">
        <p>Thyme suggests a plan, you tweak it, and nothing goes on your calendar until you say so.</p>
        <button
          type="button"
          className="plan-link"
          aria-expanded={flow.custom}
          aria-controls="plan-customize"
          onClick={() => flow.setCustom(!flow.custom)}
        >
          Customize <span aria-hidden="true">{flow.custom ? "▴" : "▾"}</span>
        </button>
      </div>
      {flow.custom ? <Customize flow={flow} /> : null}
    </form>
  );
}
