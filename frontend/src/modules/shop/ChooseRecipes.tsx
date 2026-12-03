import { NavIcon } from "../../components/NavIcon";
import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import type { Recipe } from "../rag/types";
import { OrderDialog } from "./OrderDialog";
import { rememberedRun, shopRequest, type Run } from "./orderApi";
import { money } from "./saleItem";

type Meal = "breakfast" | "lunch" | "dinner";
type Priority = { id: string; label: string; group: string; available: boolean };
type Candidate = {
  recipe_id: string;
  title: string;
  meal_types: string[];
  meal_types_guessed: boolean;
  total_time_minutes: number | null;
  servings: number | null;
  cuisine: string | null;
  ingredients: string[];
  pantry: string[];
  sale_savings: number | null;
  perishables: string[];
  shared: Record<string, number>;
  copies: number;
  // The priority id that nominated it, "random", or "fits" (all are in).
  picked_for: string;
};
type Shortlist = {
  // Saved on the server: Choose my meals plans from exactly this list.
  shortlist_id: string;
  slots: Record<string, number>;
  candidates: Record<string, Candidate[]>;
  notes: string[];
};

type PlannedMeal = {
  day: number;
  meal: Meal;
  recipe_id: string;
  title: string;
  leftovers_from_day: number | null;
  batches: number;
  why: string;
};
// One tool call the planner agent made.
type AgentStep = { tool: string; text: string; thought: string };
type PlanScore = {
  total: number | null; // weighted 0-100
  priorities: {
    id: string;
    label: string;
    rank: number;
    weight: number;
    score: number | null; // 0-100; null when it can't be measured
    detail: string;
  }[];
};
type Grocery = {
  name: string;
  recipes: string[];
  need: string;
  have: string;
  buy: string;
  left: string;
  on_sale: string;
  perishable: boolean;
};

type Debate = {
  debate_id: string;
  status: "running" | "done" | "failed";
  stage: string;
  error: string | null;
  steps: AgentStep[];
  // Code's scores for the app's optimized plan and the reviewed one.
  draft_score: PlanScore | null;
  score: PlanScore | null;
  // What the person asked for and what the planner answered, in order.
  chat: { role: "person" | "planner"; text: string }[];
  // Whole packages to buy, and what's left of each.
  packages: {
    item: string;
    need: string;
    have: string;
    buy: string;
    left: string;
    left_share: number;
    perishable: boolean;
  }[];
  // Every ingredient: to buy first, then what the pantry covers.
  groceries: Grocery[];
  plan: PlannedMeal[];
  summary: string;
  trade_offs: string[];
  notes: string[];
  cost: number;
};

const MEALS: Meal[] = ["breakfast", "lunch", "dinner"];

type RecipeName = { recipe_id: string; title: string };
// One calendar cell: plan a meal there, or the person is already making
// a recipe (typed by its title).
type Cell = { kind: "plan" } | { kind: "making"; title: string };
const DAYS = 7;
const POLL_MS = 2500;

function today(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function dayDate(day: number, start: string): Date {
  const [y, m, n] = start.split("-").map(Number);
  return new Date(y, m - 1, n + day - 1);
}

/** A calendar column head: "Mon" over "Dec 7", weekends marked. */
function DayHead({ day, start }: { day: number; start: string }) {
  const d = dayDate(day, start);
  const weekend = d.getDay() === 0 || d.getDay() === 6;
  return (
    <th scope="col" className={weekend ? "cal-day cal-day--weekend" : "cal-day"}>
      <span className="cal-day__name">
        {d.toLocaleDateString(undefined, { weekday: "short" })}
      </span>
      <span className="cal-day__date">
        {d.toLocaleDateString(undefined, { month: "short", day: "numeric" })}
      </span>
    </th>
  );
}

/** Day 1 is `start` ("2026-12-06"). */
function dayLabel(day: number, start: string): string {
  const d = dayDate(day, start);
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}
const STAGES = ["Read your week", "Plan", "Check and finish"];

/** What the planner is doing now, in a few plain words. */
function doing(debate: Debate, steps: AgentStep[]): string {
  const last = steps[steps.length - 1];
  if (!last) return debate.stage || "Getting started…";
  if (last.text.includes("Problems to fix") || last.text.includes("problem")) {
    return "Fixing a few things…";
  }
  switch (last.tool) {
    case "search_recipes":
      return "Looking through your recipes…";
    case "recipe_details":
      return "Checking a recipe…";
    case "plan_with":
      return "Checking the plan…";
    case "set_plan":
      return "Adjusting the plan…";
    case "finish":
      return "Writing it up…";
    default:
      return "Planning your week…";
  }
}

function mealName(meal: string): string {
  return meal[0].toUpperCase() + meal.slice(1);
}

/** Choose recipes: the form, the shortlist, and the debate's plan. */
export function ChooseRecipes() {
  const { ready, signedIn } = useAuth();
  const [options, setOptions] = useState<Priority[]>([]);
  const [start, setStart] = useState(today);
  // "day-meal" -> what's needed there; no entry means no meal to plan.
  const [cells, setCells] = useState<Record<string, Cell>>(() =>
    Object.fromEntries(
      Array.from({ length: DAYS }, (_, n) => [`${n + 1}-dinner`, { kind: "plan" }]),
    ),
  );
  const [servings, setServings] = useState(4);
  const [maxMinutes, setMaxMinutes] = useState("");
  const [leftovers, setLeftovers] = useState(0);
  // "Anything else this week?", sent to the planner with the plan.
  const [request, setRequest] = useState("");
  const [recipes, setRecipes] = useState<RecipeName[]>([]);
  // The recipes the planner started from (it can search for more).
  const [result, setResult] = useState<Shortlist | null>(null);
  // The calendar's first day when the plan was made.
  const [planStart, setPlanStart] = useState(start);
  const [error, setError] = useState<string | null>(null);
  // From the click until planning has started: blocks a second click.
  const [busy, setBusy] = useState(false);
  const [debate, setDebate] = useState<Debate | null>(null);

  useEffect(() => {
    if (!ready || !signedIn) return;
    let stopped = false;
    void (async () => {
      try {
        const res = await apiFetch("/api/shop/plan/options");
        const body = await res.json().catch(() => null);
        if (stopped) return;
        if (!res.ok || !body) {
          setError("Could not load the planning options.");
          return;
        }
        setOptions(body.priorities as Priority[]);
        setServings(body.default_servings as number);
        // The person's recipes, to pick the meals they're already making.
        const list = await apiFetch("/api/recipes/list");
        const found = await list.json().catch(() => null);
        if (!stopped && list.ok && found) {
          setRecipes(
            (found.recipes as RecipeName[])
              .map((r) => ({ recipe_id: r.recipe_id, title: r.title }))
              .sort((a, b) => a.title.localeCompare(b.title)),
          );
        }
      } catch {
        if (!stopped) setError("Could not reach Thyme to load the planning options.");
      }
    })();
    return () => {
      stopped = true;
    };
  }, [ready, signedIn]);

  const byTitle = new Map(recipes.map((r) => [r.title.toLowerCase(), r]));
  const chosen = Object.entries(cells)
    .map(([key, cell]) => {
      const [day, meal] = key.split("-");
      return { day: Number(day), meal: meal as Meal, cell };
    })
    .sort(
      (a, b) => a.day - b.day || MEALS.indexOf(a.meal) - MEALS.indexOf(b.meal),
    );
  const making = chosen.flatMap(({ day, meal, cell }) => {
    if (cell.kind !== "making") return [];
    const recipe = byTitle.get(cell.title.trim().toLowerCase());
    return [{ day, meal, recipe_id: recipe?.recipe_id ?? "" }];
  });
  const unpicked = making.filter((f) => !f.recipe_id).length;
  const form = {
    slots: chosen.map(({ day, meal }) => ({ day, meal })),
    servings,
    max_minutes: maxMinutes ? Number(maxMinutes) : null,
    leftovers,
    start_date: start,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    fixed: making.filter((f) => f.recipe_id),
    // Recipes matching it join the ones the planner starts from.
    request: request.trim(),
  };

  // While the debate runs, ask how it's going.
  const running = debate?.status === "running" ? debate.debate_id : null;
  useEffect(() => {
    if (!running) return;
    let stopped = false;
    let timer: number | undefined;
    // Wait for each answer before asking again, so slow replies can't pile
    // up. A dropped connection just tries again; the plan keeps running.
    async function check() {
      try {
        const res = await apiFetch(`/api/shop/plan/debate/${running}`);
        const body = await res.json().catch(() => null);
        if (stopped) return;
        if (!res.ok || !body) {
          setError(
            typeof body?.detail === "string" ? body.detail : "Lost the plan.",
          );
          setDebate(null);
          return;
        }
        setDebate(body as Debate);
        // A finished plan changes `running`, which ends this loop.
      } catch {
        if (stopped) return;
      }
      timer = window.setTimeout(check, POLL_MS);
    }
    timer = window.setTimeout(check, POLL_MS);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [running]);

  /** Send the finished plan back to the planner with a change to make. */
  async function revise(message: string): Promise<boolean> {
    if (!debate) return false;
    setError(null);
    try {
      const res = await apiFetch(
        `/api/shop/plan/debate/${debate.debate_id}/revise`,
        { method: "POST", body: JSON.stringify({ message }) },
      );
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        setError(
          typeof body?.detail === "string"
            ? body.detail
            : "Could not send that to the planner.",
        );
        return false;
      }
      setDebate(body as Debate);
      return true;
    } catch {
      setError("Could not reach Thyme. Check your connection and try again.");
      return false;
    }
  }

  /** Plan my meals: find the recipes that fit the calendar, then start
   * the planner on them with the person's request. */
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch("/api/shop/plan/shortlist", {
        method: "POST",
        body: JSON.stringify(form),
      });
      const short = await res.json().catch(() => null);
      if (!res.ok) {
        throw new Error(
          typeof short?.detail === "string"
            ? short.detail
            : "Could not find recipes for this plan.",
        );
      }
      setResult(short as Shortlist);
      setPlanStart(start);
      setDebate(null);
      const started = await apiFetch("/api/shop/plan/debate", {
        method: "POST",
        body: JSON.stringify({
          shortlist_id: (short as Shortlist).shortlist_id,
          request: request.trim(),
        }),
      });
      const body = await started.json().catch(() => null);
      if (!started.ok) {
        throw new Error(
          typeof body?.detail === "string" ? body.detail : "Could not start planning.",
        );
      }
      setDebate(body as Debate);
    } catch (err) {
      setError(
        err instanceof Error && err.message !== "Failed to fetch"
          ? err.message
          : "Could not reach Thyme. Check your connection and try again.",
      );
    } finally {
      setBusy(false);
    }
  }

  const total = chosen.length;
  const planning = busy || debate?.status === "running";

  return (
    <div className="choose">
      <form className="choose-form" onSubmit={(e) => void submit(e)}>
        <fieldset className="choose-panel choose-panel--wide">
          <legend>Meals to plan</legend>
          <div className="cal-bar">
            <label className="choose-field cal-start">
              <span>Week starting</span>
              <input
                type="date"
                value={start}
                onChange={(e) => e.target.value && setStart(e.target.value)}
              />
            </label>
            <ul className="cal-key" aria-label="Key">
              <li><span className="cal-swatch cal-swatch--plan" /> Plan a meal</li>
              <li><span className="cal-swatch cal-swatch--making" /> I'm making it</li>
              <li><span className="cal-swatch" /> Not needed</li>
            </ul>
          </div>
          <Calendar
            start={start}
            cells={cells}
            recipes={recipes}
            onChange={setCells}
          />
          {unpicked ? (
            <p className="cal-warning" role="alert">
              Pick a recipe from your list for each meal you're making.
            </p>
          ) : null}
        </fieldset>

        <fieldset className="choose-panel">
          <legend>Details</legend>
          <div className="choose-row choose-row--first">
            <Stepper
              label="Servings per meal"
              value={servings}
              min={1}
              max={24}
              onChange={setServings}
            />
            <label className="choose-field">
              <span>Most time to cook</span>
              <select
                value={maxMinutes}
                onChange={(e) => setMaxMinutes(e.target.value)}
              >
                <option value="">Any</option>
                <option value="20">20 minutes</option>
                <option value="30">30 minutes</option>
                <option value="45">45 minutes</option>
                <option value="60">1 hour</option>
                <option value="90">1½ hours</option>
              </select>
            </label>
          </div>
          <label className="choose-field choose-leftovers">
            <span>Leftovers</span>
            <select
              value={leftovers}
              onChange={(e) => setLeftovers(Number(e.target.value))}
            >
              <option value={0}>No leftovers: cook every meal fresh</option>
              <option value={1}>Eat a dish again once</option>
              <option value={2}>Eat a dish again up to 2 times</option>
              <option value={3}>Eat a dish again up to 3 times</option>
            </select>
            {leftovers ? (
              <small>
                Within 3 days of cooking. The planner uses leftovers only when
                they help your priorities, and makes the dish big enough.
              </small>
            ) : null}
          </label>
        </fieldset>

        <section className="choose-panel">
          <h3>What every plan aims for</h3>
          <ol className="choose-goals">
            <li>Use up the perishables in your pantry, sooner rather than later</li>
            <li>Use up what you buy, picking package sizes that leave least over</li>
            <li>Use what's on sale this week</li>
            <li>Use the staples you already have</li>
          </ol>
          <p className="choose-hint">
            Anything else goes in the box below.
          </p>
        </section>

        <section className="choose-panel choose-panel--wide choose-go">
          <h2>Anything else this week?</h2>
          <p>
            Busy nights, cravings, lunches to pack, what to skip or use up.
            The AI planner turns it into the plan, searching all your recipes
            if it needs to. Takes about a minute.
          </p>
          <label className="choose-field choose-request">
            <span className="visually-hidden">Anything else this week? (optional)</span>
            <textarea
              value={request}
              maxLength={500}
              rows={3}
              placeholder="Bring leftovers for lunch when we can. Something light on Tuesday. No fish."
              onChange={(e) => setRequest(e.target.value)}
            />
          </label>
          <div className="choose-go__actions">
            <p>
              {total} meal{total === 1 ? "" : "s"} for {servings}
            </p>
            <button
              type="submit"
              className="choose-btn"
              disabled={planning || total === 0 || unpicked > 0}
            >
              {busy ? "Starting…" : planning ? "Planning…" : debate ? "Plan again" : "Plan my meals"}
            </button>
          </div>
        </section>
      </form>

      {error ? (
        <p className="choose-error" role="alert">
          {error}
        </p>
      ) : null}

      {result ? (
        <section className="choose-shortlist">
          {result.notes.length ? (
            <ul className="choose-notes">
              {result.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          ) : null}

          {debate ? (
            <DebateView debate={debate} start={planStart} onRevise={revise} />
          ) : null}

          <details className="choose-details">
            <summary>Recipes considered</summary>
            <p className="choose-hint">
              The planner started from these and could search the rest of
              your recipes for anything you asked for.
            </p>
            {Object.entries(result.slots).map(([meal, count]) => (
              <section key={meal} className="choose-candidates">
                <h3>
                  {mealName(meal)}{" "}
                  <span>
                    {count} to plan · {(result.candidates[meal] ?? []).length}{" "}
                    candidates
                  </span>
                </h3>
                <ul>
                  {(result.candidates[meal] ?? []).map((c) => (
                    <li key={c.recipe_id}>
                      <span className="choose-candidate__title">
                        {c.title}
                        {c.meal_types_guessed ? (
                          <span
                            className="choose-guess"
                            title="Meal type guessed from the title. Fix it with meal tags on the recipe page."
                          >
                            guessed
                          </span>
                        ) : null}
                      </span>
                      <span className="choose-chips">
                        {c.picked_for === "random" ? (
                          <span className="choose-chip--pick">random pick</span>
                        ) : c.picked_for === "request" ? (
                          <span className="choose-chip--pick">picked for your request</span>
                        ) : c.picked_for === "fixed" ? (
                          <span className="choose-chip--pick">you're making it</span>
                        ) : c.picked_for !== "fits" ? (
                          <span className="choose-chip--pick">
                            picked for{" "}
                            {options
                              .find((p) => p.id === c.picked_for)
                              ?.label.toLowerCase() ?? c.picked_for}
                          </span>
                        ) : null}
                        <span>
                          {c.total_time_minutes != null
                            ? `${c.total_time_minutes} min`
                            : "time ?"}
                        </span>
                        <span>
                          {c.servings != null ? `serves ${c.servings}` : "serves ?"}
                        </span>
                        {c.cuisine ? <span>{c.cuisine}</span> : null}
                        {c.sale_savings ? (
                          <span className="choose-chip--sale">
                            saves {money(c.sale_savings)}
                          </span>
                        ) : null}
                        {c.pantry.length ? (
                          <span title={c.pantry.join(", ")}>
                            {c.pantry.length} from pantry
                          </span>
                        ) : null}
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </details>
        </section>
      ) : null}
    </div>
  );
}

export function Stepper({
  label,
  value,
  min,
  max,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  onChange: (n: number) => void;
}) {
  const clamp = (n: number) => Math.min(max, Math.max(min, n));
  // aria-labelledby takes a space-separated list, so the id can't come
  // from a label like "Servings per meal".
  const labelId = useId();
  return (
    <div className="stepper">
      <span className="stepper__label" id={labelId}>
        {label}
      </span>
      <div className="stepper__controls">
        <button
          type="button"
          aria-label={`Fewer ${label.toLowerCase()}`}
          disabled={value <= min}
          onClick={() => onChange(clamp(value - 1))}
        >
          −
        </button>
        <input
          type="number"
          min={min}
          max={max}
          value={value}
          aria-labelledby={labelId}
          onChange={(e) => onChange(clamp(Number(e.target.value) || min))}
        />
        <button
          type="button"
          aria-label={`More ${label.toLowerCase()}`}
          disabled={value >= max}
          onClick={() => onChange(clamp(value + 1))}
        >
          +
        </button>
      </div>
    </div>
  );
}

/** The week as a grid of meals. Click a tile to plan a meal there (or
 * not); the pencil marks a meal you're already making. */
export function Calendar({
  start,
  cells,
  recipes,
  onChange,
}: {
  start: string;
  cells: Record<string, Cell>;
  recipes: RecipeName[];
  onChange: (next: Record<string, Cell>) => void;
}) {
  const days = Array.from({ length: DAYS }, (_, n) => n + 1);
  const known = new Set(recipes.map((r) => r.title.toLowerCase()));

  function set(key: string, cell: Cell | null) {
    const next = { ...cells };
    if (cell) next[key] = cell;
    else delete next[key];
    onChange(next);
  }

  /** Plan every day of one meal, or clear them all if they're all planned. */
  function toggleRow(meal: Meal) {
    const keys = days.map((d) => `${d}-${meal}`);
    const next = { ...cells };
    if (keys.every((k) => next[k])) keys.forEach((k) => delete next[k]);
    else keys.forEach((k) => (next[k] ??= { kind: "plan" }));
    onChange(next);
  }

  return (
    <div className="cal-scroll">
      <table className="cal">
        <thead>
          <tr>
            <th className="cal-corner" />
            {days.map((d) => (
              <DayHead key={d} day={d} start={start} />
            ))}
          </tr>
        </thead>
        <tbody>
          {MEALS.map((meal) => {
            const full = days.every((d) => cells[`${d}-${meal}`]);
            return (
              <tr key={meal}>
                <th scope="row" className="cal-meal">
                  <span>{mealName(meal)}</span>
                  <button
                    type="button"
                    className="cal-all"
                    onClick={() => toggleRow(meal)}
                  >
                    {full ? "Clear" : "Every day"}
                  </button>
                </th>
                {days.map((d) => {
                  const key = `${d}-${meal}`;
                  const cell = cells[key];
                  const where = `${mealName(meal)}, ${dayLabel(d, start)}`;
                  if (cell?.kind === "making") {
                    const ok = known.has(cell.title.trim().toLowerCase());
                    return (
                      <td key={key}>
                        <div
                          className={
                            ok ? "cal-tile cal-tile--making" : "cal-tile cal-tile--making cal-tile--unpicked"
                          }
                        >
                          <span className="cal-tile__label">Making</span>
                          <RecipePicker
                            recipes={recipes}
                            value={cell.title}
                            label={`Recipe you're making for ${where}`}
                            onChange={(title) => set(key, { kind: "making", title })}
                          />
                          <button
                            type="button"
                            className="cal-tile__x"
                            aria-label={`Clear ${where}`}
                            onClick={() => set(key, null)}
                          >
                            ×
                          </button>
                        </div>
                      </td>
                    );
                  }
                  return (
                    <td key={key}>
                      <div className={cell ? "cal-tile cal-tile--plan" : "cal-tile"}>
                        <button
                          type="button"
                          className="cal-tile__main"
                          aria-pressed={!!cell}
                          aria-label={`${cell ? "Planned" : "Not needed"}: ${where}`}
                          onClick={() => set(key, cell ? null : { kind: "plan" })}
                        >
                          {cell ? "✓ Plan" : "+"}
                        </button>
                        <button
                          type="button"
                          className="cal-tile__pen"
                          title="I'm already making something"
                          aria-label={`I'm already making something for ${where}`}
                          onClick={() => set(key, { kind: "making", title: "" })}
                        >
                          <NavIcon name="pencil" size={16} />
                        </button>
                      </div>
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Recipe titles matching what's typed: those starting with it first. */
function matching(recipes: RecipeName[], typed: string): RecipeName[] {
  const q = typed.trim().toLowerCase();
  if (!q) return recipes.slice(0, 8);
  const starts: RecipeName[] = [];
  const contains: RecipeName[] = [];
  for (const r of recipes) {
    const title = r.title.toLowerCase();
    if (title.startsWith(q)) starts.push(r);
    else if (title.includes(q) || title.split(/\s+/).some((w) => w.startsWith(q)))
      contains.push(r);
  }
  return [...starts, ...contains].slice(0, 8);
}

/** A text box that suggests the person's recipes as they type. Arrows
 * move, Enter or Tab picks, Escape closes. The list is fixed to the page
 * so the calendar's scrolling box doesn't cut it off. */
export function RecipePicker({
  recipes,
  value,
  label,
  onChange,
}: {
  recipes: RecipeName[];
  value: string;
  label: string;
  onChange: (title: string) => void;
}) {
  const listId = useId();
  const [open, setOpen] = useState(!value);
  const [active, setActive] = useState(0);
  const [at, setAt] = useState<{ top: number; left: number } | null>(null);
  const found = matching(recipes, value);
  const exact = found.some((r) => r.title.toLowerCase() === value.trim().toLowerCase());
  const showing = open && found.length > 0 && !(exact && found.length === 1);

  function place(input: HTMLInputElement) {
    const box = input.getBoundingClientRect();
    setAt({ top: box.bottom + 4, left: box.left });
  }

  function pick(r: RecipeName) {
    onChange(r.title);
    setOpen(false);
  }

  useEffect(() => {
    if (!showing) return;
    const close = () => setOpen(false);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [showing]);

  return (
    <>
      <input
        role="combobox"
        aria-label={label}
        aria-expanded={showing}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={showing ? `${listId}-${active}` : undefined}
        value={value}
        placeholder="Start typing…"
        autoComplete="off"
        autoFocus={!value}
        onFocus={(e) => {
          place(e.currentTarget);
          setOpen(true);
        }}
        onBlur={() => setOpen(false)}
        onChange={(e) => {
          place(e.currentTarget);
          onChange(e.target.value);
          setOpen(true);
          setActive(0);
        }}
        onKeyDown={(e) => {
          if (!showing) {
            if (e.key === "ArrowDown") setOpen(true);
            return;
          }
          if (e.key === "ArrowDown") {
            e.preventDefault();
            setActive((active + 1) % found.length);
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setActive((active - 1 + found.length) % found.length);
          } else if (e.key === "Enter" || (e.key === "Tab" && value.trim())) {
            if (e.key === "Enter") e.preventDefault();
            pick(found[Math.min(active, found.length - 1)]);
          } else if (e.key === "Escape") {
            setOpen(false);
          }
        }}
      />
      {showing && at ? (
        <ul
          id={listId}
          role="listbox"
          className="recipe-picker"
          style={{ top: at.top, left: at.left }}
        >
          {found.map((r, n) => (
            <li
              key={r.recipe_id}
              id={`${listId}-${n}`}
              role="option"
              aria-selected={n === active}
              className={n === active ? "is-active" : ""}
              // Before the input's blur, so the click lands.
              onMouseDown={(e) => {
                e.preventDefault();
                pick(r);
              }}
              onMouseEnter={() => setActive(n)}
            >
              {r.title}
            </li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

/** Most items one order can take (the order window's limit). */
const ORDER_SIZE = 40;

/** A short, stable hash, so a changed list starts a new order. */
function listKey(names: string[]): string {
  let h = 0;
  for (const ch of names.join("|")) h = (h * 31 + ch.charCodeAt(0)) | 0;
  return (h >>> 0).toString(36);
}

type Batch = {
  n: number;
  from: number; // 1-based, for "items 1–40"
  items: Grocery[];
  id: string; // the order flow's key for this batch
};

/** The plan's shopping list, ordered up to 40 items at a time. */
export function ShoppingList({ debate, start }: { debate: Debate; start: string }) {
  const toBuy = debate.groceries.filter((g) => g.buy);
  const covered = debate.groceries.filter((g) => !g.buy);
  const batches: Batch[] = [];
  for (let i = 0; i < toBuy.length; i += ORDER_SIZE) {
    const items = toBuy.slice(i, i + ORDER_SIZE);
    batches.push({
      n: batches.length + 1,
      from: i + 1,
      items,
      id: `plan-${debate.debate_id}-${batches.length + 1}-${listKey(items.map((g) => g.name))}`,
    });
  }
  const [open, setOpen] = useState<Batch | null>(null);
  // Each batch's order, when one was started: what's in the cart.
  const [runs, setRuns] = useState<Record<string, Run | null>>({});
  const batchIds = batches.map((b) => b.id).join(",");

  const load = useCallback(async () => {
    const ids = batchIds.split(",").filter(Boolean);
    const found = await Promise.all(
      ids.map(async (id) => {
        const runId = rememberedRun(id);
        return runId
          ? await shopRequest<Run>(`/api/shop/runs/${runId}`).catch(() => null)
          : null;
      }),
    );
    return Object.fromEntries(ids.map((id, i) => [id, found[i]]));
  }, [batchIds]);

  useEffect(() => {
    let live = true;
    void load().then((found) => {
      if (live) setRuns(found);
    });
    return () => {
      live = false;
    };
  }, [load]);

  // Ingredient -> its state in its batch's order. The order shows each
  // line as "quantity unit name", so match on how it ends.
  const inCart = new Map<string, "added" | "skipped" | "open">();
  for (const b of batches) {
    for (const item of runs[b.id]?.items ?? []) {
      const line = item.ingredient.toLowerCase();
      const g = b.items.find((x) => line.endsWith(x.name.toLowerCase()));
      if (!g) continue;
      inCart.set(
        g.name.toLowerCase(),
        item.status === "added"
          ? "added"
          : item.status === "skipped"
            ? "skipped"
            : "open",
      );
    }
  }

  function batchState(b: Batch): { label: string; done: boolean; started: boolean } {
    const run = runs[b.id];
    if (!run) return { label: "Not ordered yet", done: false, started: false };
    const added = run.items.filter((i) => i.status === "added").length;
    const settled = run.items.filter(
      (i) => i.status === "added" || i.status === "skipped",
    ).length;
    if (run.items.length && settled === run.items.length) {
      return { label: `Done: ${added} added to your cart`, done: true, started: true };
    }
    return {
      label: `${added} of ${run.items.length} added so far`,
      done: false,
      started: true,
    };
  }

  // The order flow takes a recipe: each batch as one.
  function asRecipe(b: Batch): Recipe {
    const part = batches.length > 1 ? ` (${b.n} of ${batches.length})` : "";
    return {
      recipe_id: b.id,
      title: `Meal plan, week of ${dayLabel(1, start)}${part}`,
      source: "upload",
      raw_text: debate.plan.map((p) => `${p.meal}: ${p.title}`).join("\n"),
      ingredient_keywords: b.items.map((g) => g.name),
      ingredients: b.items.map((g) => ({
        name: g.name,
        quantity: g.buy,
        unit: null,
        ingredient_id: null,
        category: null,
      })),
      ingredient_ids: [],
      allergens: [],
      needs_check: [],
      steps: [],
      difficulty: null,
      total_time_minutes: null,
      servings: null,
      cuisine: null,
      tags: [],
      source_url: null,
      source_doc: null,
    };
  }

  const next = batches.find((b) => !batchState(b).done);
  return (
    <section className="choose-buy">
      <div className="choose-buy__head">
        <div>
          <h3>Shopping list</h3>
          <p className="choose-hint">
            {toBuy.length} item{toBuy.length === 1 ? "" : "s"} to buy. Package
            sizes are typical, not your store's.
          </p>
        </div>
      </div>

      {batches.length ? (
        <ol className="choose-orders">
          {batches.map((b) => {
            const state = batchState(b);
            const to = b.from + b.items.length - 1;
            return (
              <li
                key={b.id}
                className={state.done ? "is-done" : b === next ? "is-next" : ""}
              >
                <div>
                  <strong>
                    {batches.length > 1
                      ? `Order ${b.n}: items ${b.from}–${to}`
                      : `All ${b.items.length} items`}
                  </strong>
                  <span>{state.label}</span>
                </div>
                <button
                  type="button"
                  className={
                    b === next ? "choose-btn" : "choose-btn choose-btn--quiet"
                  }
                  onClick={() => setOpen(b)}
                >
                  {state.done ? "Review" : state.started ? "Continue" : "Shop these"}
                </button>
              </li>
            );
          })}
        </ol>
      ) : null}
      {batches.length > 1 ? (
        <p className="choose-hint">
          Kroger orders take {ORDER_SIZE} items at a time, so the list is
          split. Each order remembers what's already in your cart.
        </p>
      ) : null}

      {toBuy.length ? (
        <table className="choose-buy__table">
          <thead>
            <tr>
              <th scope="col" className="choose-buy__num">#</th>
              <th scope="col">Item</th>
              <th scope="col">Buy</th>
              <th scope="col">For</th>
            </tr>
          </thead>
          {batches.map((b) => (
            <tbody key={b.id}>
              {batches.length > 1 ? (
                <tr className="choose-buy__batch">
                  <th colSpan={4} scope="rowgroup">
                    Order {b.n}
                  </th>
                </tr>
              ) : null}
              {b.items.map((g, i) => {
                const cart = inCart.get(g.name.toLowerCase());
                return (
                  <tr key={g.name} className={cart === "added" ? "is-added" : ""}>
                    <td className="choose-buy__num">{b.from + i}</td>
                    <th scope="row">
                      {g.name}
                      {g.on_sale ? (
                        <span className="choose-chip--sale" title={g.on_sale}>
                          on sale
                        </span>
                      ) : null}
                      {cart === "added" ? (
                        <span className="choose-buy__cart">in cart</span>
                      ) : cart === "skipped" ? (
                        <span className="choose-buy__cart is-skipped">skipped</span>
                      ) : null}
                    </th>
                    <td>
                      {g.buy}
                      {g.have ? <small>you have {g.have}</small> : null}
                      {g.left ? <small>{g.left} left over</small> : null}
                    </td>
                    <td className="choose-buy__for">{g.recipes.join(", ")}</td>
                  </tr>
                );
              })}
            </tbody>
          ))}
        </table>
      ) : null}
      {covered.length ? (
        <details className="choose-buy__have">
          <summary>Already in your pantry ({covered.length})</summary>
          <p>{covered.map((g) => g.name).join(", ")}</p>
        </details>
      ) : null}
      {open ? (
        <OrderDialog
          key={open.id}
          recipe={asRecipe(open)}
          ingredients={asRecipe(open).ingredients}
          servings={null}
          onClose={() => {
            setOpen(null);
            void load().then(setRuns);
          }}
        />
      ) : null}
    </section>
  );
}

function DebateView({
  debate,
  start,
  onRevise,
}: {
  debate: Debate;
  start: string;
  onRevise: (message: string) => Promise<boolean>;
}) {
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  if (debate.status === "running") {
    // Only this run's steps: those since the latest request, if any.
    const from = debate.steps.map((s) => s.tool).lastIndexOf("request");
    const recent = debate.steps.slice(from + 1);
    // Reading until it acts, planning until code has made a plan, then
    // checking it.
    const step = recent.some((s) => s.tool === "plan_with" || s.tool === "set_plan")
      ? 2
      : recent.length
        ? 1
        : 0;
    return (
      <div className="choose-progress" role="status">
        <ol>
          {STAGES.map((s, n) => (
            <li
              key={s}
              className={n < step ? "is-done" : n === step ? "is-now" : ""}
            >
              {s}
            </li>
          ))}
        </ol>
        <p>{doing(debate, recent)}</p>
      </div>
    );
  }
  if (debate.status === "failed") {
    return (
      <p className="choose-error" role="alert">
        {debate.error ?? "Planning stopped."}
      </p>
    );
  }
  const days = Array.from(
    { length: Math.max(DAYS, ...debate.plan.map((p) => p.day)) },
    (_, n) => n + 1,
  );
  return (
    <section className="choose-plan">
      <h2>Your meals</h2>
      {debate.error ? (
        <p className="choose-error" role="alert">
          {debate.error} Your plan is unchanged.
        </p>
      ) : null}
      {debate.summary ? (
        <p className="choose-plan__summary">{debate.summary}</p>
      ) : null}
      <div className="cal-scroll">
        <table className="cal cal--plan">
          <thead>
            <tr>
              <th className="cal-corner" />
              {days.map((day) => (
                <DayHead key={day} day={day} start={start} />
              ))}
            </tr>
          </thead>
          <tbody>
            {MEALS.filter((m) => debate.plan.some((p) => p.meal === m)).map(
              (meal) => (
                <tr key={meal}>
                  <th scope="row" className="cal-meal">
                    <span>{mealName(meal)}</span>
                  </th>
                  {days.map((day) => {
                    const p = debate.plan.find(
                      (x) => x.day === day && x.meal === meal,
                    );
                    return (
                      <td key={day}>
                        {p ? (
                          <div
                            className={
                              p.leftovers_from_day
                                ? "cal-dish cal-dish--leftovers"
                                : "cal-dish"
                            }
                          >
                            <strong title={p.title}>{p.title}</strong>
                            {p.leftovers_from_day ? (
                              <span className="choose-tag">
                                Leftovers ·{" "}
                                {dayDate(p.leftovers_from_day, start).toLocaleDateString(
                                  undefined,
                                  { weekday: "short" },
                                )}
                              </span>
                            ) : p.batches !== 1 ? (
                              <span className="choose-tag choose-tag--batch">
                                Make {p.batches}×
                              </span>
                            ) : null}
                          </div>
                        ) : (
                          <div className="cal-dish cal-dish--none" aria-label="No meal">
                            –
                          </div>
                        )}
                      </td>
                    );
                  })}
                </tr>
              ),
            )}
          </tbody>
        </table>
      </div>

      {debate.trade_offs.length ? (
        <div className="choose-tradeoffs">
          <h3>Trade-offs</h3>
          <ul>
            {debate.trade_offs.map((t) => (
              <li key={t}>{t}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {debate.notes.length ? (
        <ul className="choose-notes">
          {debate.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      ) : null}

      <section className="choose-chat">
        <div className="choose-chat__head">
          <h3>Change something</h3>
          <p className="choose-hint">
            Tell the planner in your own words. It replans and explains what
            changed.
          </p>
        </div>
        {debate.chat.length ? (
          <ol className="choose-chat__turns">
            {debate.chat.map((turn, n) => (
              <li key={n} className={`choose-chat__turn choose-chat__${turn.role}`}>
                <span className="choose-chat__who">
                  {turn.role === "person" ? "You" : "AI planner"}
                </span>
                <p>{turn.text}</p>
              </li>
            ))}
          </ol>
        ) : null}
        <form
          className="choose-chat__form"
          onSubmit={(e) => {
            e.preventDefault();
            const text = message.trim();
            if (!text || sending) return;
            setSending(true);
            void onRevise(text)
              .then((ok) => {
                if (ok) setMessage("");
              })
              .finally(() => setSending(false));
          }}
        >
          <label className="visually-hidden" htmlFor="choose-chat-message">
            Tell the planner what to change
          </label>
          <textarea
            id="choose-chat-message"
            value={message}
            maxLength={500}
            rows={2}
            placeholder="Swap Thursday for something with chicken"
            onChange={(e) => setMessage(e.target.value)}
            onKeyDown={(e) => {
              // Enter sends; Shift+Enter starts a new line.
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                e.currentTarget.form?.requestSubmit();
              }
            }}
          />
          <button
            type="submit"
            className="choose-btn"
            disabled={sending || !message.trim()}
          >
            {sending ? "Sending…" : "Send"}
          </button>
        </form>
      </section>

      <details className="choose-details" open>
        <summary>What the AI planner did</summary>
        <ol className="choose-steps">
          {debate.steps.map((s, n) => (
            <li key={n}>
              {s.thought ? (
                <p className="choose-steps__thought">
                  <span className="choose-steps__who">AI planner</span>
                  {s.thought}
                </p>
              ) : null}
              <p>{s.text}</p>
            </li>
          ))}
        </ol>
      </details>
      {debate.groceries.length ? (
        <ShoppingList debate={debate} start={start} />
      ) : null}

      {debate.cost ? (
        <p className="choose-cost">
          This plan cost about {(debate.cost * 100).toFixed(1)}¢ in AI.
        </p>
      ) : null}
    </section>
  );
}
