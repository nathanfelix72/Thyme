import { useEffect, useId, useState, type FormEvent } from "react";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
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
    buy: string;
    left: string;
    left_share: number;
    perishable: boolean;
  }[];
  plan: PlannedMeal[];
  summary: string;
  trade_offs: string[];
  notes: string[];
  cost: number;
};

const MEALS: Meal[] = ["breakfast", "lunch", "dinner"];

// A meal the person is already making; the plan keeps it.
type FixedMeal = { day: number; meal: Meal; recipe_id: string; title: string };
type RecipeName = { recipe_id: string; title: string };
const POLL_MS = 2500;

function today(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function dayLabel(day: number): string {
  const d = new Date();
  d.setDate(d.getDate() + day - 1);
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}
const RANKS = ["Most important", "Second", "Third"];
const STAGES = ["Optimize", "Review", "Finish"];

function mealName(meal: string): string {
  return meal[0].toUpperCase() + meal.slice(1);
}

/** Choose recipes: the form, the shortlist, and the debate's plan. */
export function ChooseRecipes() {
  const { ready, signedIn } = useAuth();
  const [options, setOptions] = useState<Priority[]>([]);
  const [counts, setCounts] = useState<Record<Meal, number>>({
    breakfast: 0,
    lunch: 0,
    dinner: 5,
  });
  const [servings, setServings] = useState(4);
  const [maxMinutes, setMaxMinutes] = useState("");
  const [leftovers, setLeftovers] = useState(0);
  const [priorities, setPriorities] = useState<string[]>(["", "", ""]);
  const [fixed, setFixed] = useState<FixedMeal[]>([]);
  // "Anything else this week?", sent to the planner with the plan.
  const [request, setRequest] = useState("");
  const [recipes, setRecipes] = useState<RecipeName[]>([]);
  const [result, setResult] = useState<Shortlist | null>(null);
  // The form that produced `result`, to notice when it has changed since.
  const [resultForm, setResultForm] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [debate, setDebate] = useState<Debate | null>(null);
  // From the click until the server answers: blocks a second click.
  const [starting, setStarting] = useState(false);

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

  const groups = [...new Set(options.map((p) => p.group))];
  const chosen = priorities.filter(Boolean);
  const form = {
    meals: counts,
    servings,
    max_minutes: maxMinutes ? Number(maxMinutes) : null,
    leftovers,
    priorities: chosen,
    start_date: today(),
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    fixed: fixed.map(({ day, meal, recipe_id }) => ({ day, meal, recipe_id })),
  };
  const formKey = JSON.stringify(form);
  const stale = result !== null && resultForm !== formKey;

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

  async function startDebate() {
    if (!result || stale || starting) return;
    setError(null);
    setStarting(true);
    try {
      const res = await apiFetch("/api/shop/plan/debate", {
        method: "POST",
        body: JSON.stringify({
          shortlist_id: result.shortlist_id,
          request: request.trim(),
        }),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        setError(
          typeof body?.detail === "string"
            ? body.detail
            : "Could not start planning.",
        );
        return;
      }
      setDebate(body as Debate);
    } catch {
      setError("Could not reach Thyme. Check your connection and try again.");
    } finally {
      setStarting(false);
    }
  }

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

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch("/api/shop/plan/shortlist", {
        method: "POST",
        body: JSON.stringify(form),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        throw new Error(
          typeof body?.detail === "string"
            ? body.detail
            : "Could not find recipes for this plan.",
        );
      }
      setResult(body as Shortlist);
      setResultForm(formKey);
      setDebate(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }

  const total = MEALS.reduce((n, m) => n + counts[m], 0);
  const shortlisted = result
    ? new Set(
        Object.values(result.candidates).flatMap((c) =>
          c.map((x) => x.recipe_id),
        ),
      ).size
    : 0;

  return (
    <div className="choose">
      <form className="choose-form" onSubmit={(e) => void submit(e)}>
        <fieldset className="choose-panel">
          <legend>Meals to plan</legend>
          <div className="choose-counts">
            {MEALS.map((meal) => (
              <Stepper
                key={meal}
                label={`${mealName(meal)}s`}
                value={counts[meal]}
                min={0}
                max={14}
                onChange={(n) => setCounts({ ...counts, [meal]: n })}
              />
            ))}
          </div>
          <div className="choose-row">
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

        <FixedMeals
          counts={counts}
          recipes={recipes}
          fixed={fixed}
          onChange={setFixed}
        />

        <fieldset className="choose-panel">
          <legend>What matters most</legend>
          <ol className="choose-priorities">
            {RANKS.map((rank, n) => (
              <li key={rank}>
                <span className={`choose-rank choose-rank--${n + 1}`}>
                  {n + 1}
                </span>
                <label className="choose-field">
                  <span>{rank}</span>
                  <select
                    value={priorities[n]}
                    onChange={(e) =>
                      setPriorities(
                        priorities.map((p, i) =>
                          i === n ? e.target.value : p,
                        ),
                      )
                    }
                  >
                    <option value="">Choose…</option>
                    {groups.map((group) => (
                      <optgroup key={group} label={group}>
                        {options
                          .filter((p) => p.group === group)
                          .map((p) => (
                            <option
                              key={p.id}
                              value={p.id}
                              disabled={
                                !p.available ||
                                (priorities.includes(p.id) &&
                                  priorities[n] !== p.id)
                              }
                            >
                              {p.available
                                ? p.label
                                : `${p.label} (coming soon)`}
                            </option>
                          ))}
                      </optgroup>
                    ))}
                  </select>
                </label>
              </li>
            ))}
          </ol>
        </fieldset>

        <div className="choose-submit">
          <p>
            {total} meal{total === 1 ? "" : "s"} for {servings}
          </p>
          <button
            type="submit"
            className="choose-btn choose-btn--quiet"
            disabled={busy || chosen.length === 0 || total === 0}
          >
            {busy ? "Finding recipes…" : "Find recipes"}
          </button>
        </div>
      </form>

      {error ? (
        <p className="choose-error" role="alert">
          {error}
        </p>
      ) : null}

      {result ? (
        <section className="choose-shortlist">
          <div className="choose-go">
            <div>
              <h2>
                {shortlisted} recipe{shortlisted === 1 ? "" : "s"} in the
                running
              </h2>
              <p>
                The app finds the plan that scores best on your priorities,
                then an AI planner agent reviews it for what scores can't
                see (meals that suit the time of day, too much of one meat,
                good leftovers) and explains it. Takes about a minute.
              </p>
            </div>
            <button
              type="button"
              className="choose-btn"
              disabled={starting || debate?.status === "running" || stale}
              onClick={() => void startDebate()}
            >
              {starting || debate?.status === "running"
                ? "Planning…"
                : debate
                  ? "Plan again"
                  : "Choose my meals"}
            </button>
          </div>

          <label className="choose-field choose-request">
            <span>Anything else this week? (optional)</span>
            <textarea
              value={request}
              maxLength={500}
              rows={2}
              placeholder="Something light on Tuesday. No fish. Use up the spinach."
              onChange={(e) => setRequest(e.target.value)}
            />
          </label>

          {stale ? (
            <p className="choose-error" role="status">
              You changed your choices since finding these recipes. Find
              recipes again to plan with them.
            </p>
          ) : null}

          {result.notes.length ? (
            <ul className="choose-notes">
              {result.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          ) : null}

          {debate ? <DebateView debate={debate} onRevise={revise} /> : null}

          <details className="choose-details">
            <summary>See the shortlist</summary>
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

function Stepper({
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

/** Meals the person is already making: picked by day, meal and recipe. */
function FixedMeals({
  counts,
  recipes,
  fixed,
  onChange,
}: {
  counts: Record<Meal, number>;
  recipes: RecipeName[];
  fixed: FixedMeal[];
  onChange: (next: FixedMeal[]) => void;
}) {
  const meals = MEALS.filter((m) => counts[m] > 0);
  const [day, setDay] = useState(1);
  const [meal, setMeal] = useState<Meal | "">("");
  const [title, setTitle] = useState("");
  const listId = useId();
  const kind = meal || meals[0];
  const days = kind ? counts[kind] : 0;
  const recipe = recipes.find(
    (r) => r.title.toLowerCase() === title.trim().toLowerCase(),
  );
  const taken = fixed.some((f) => f.day === day && f.meal === kind);

  function add() {
    if (!recipe || !kind || taken) return;
    onChange(
      [...fixed, { day, meal: kind, ...recipe }].sort(
        (a, b) => a.day - b.day || MEALS.indexOf(a.meal) - MEALS.indexOf(b.meal),
      ),
    );
    setTitle("");
  }

  return (
    <fieldset className="choose-panel">
      <legend>Meals I'm already making</legend>
      {fixed.length ? (
        <ul className="choose-fixed">
          {fixed.map((f) => (
            <li key={`${f.day}-${f.meal}`}>
              {dayLabel(f.day)} · {f.meal}: <strong>{f.title}</strong>{" "}
              <button
                type="button"
                className="text-btn"
                onClick={() => onChange(fixed.filter((x) => x !== f))}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="choose-hint">
          Optional. The plan keeps these and fits the rest around them.
        </p>
      )}
      {meals.length ? (
        <div className="choose-row">
          <label className="choose-field">
            <span>Day</span>
            <select value={day} onChange={(e) => setDay(Number(e.target.value))}>
              {Array.from({ length: days }, (_, n) => n + 1).map((d) => (
                <option key={d} value={d}>
                  {dayLabel(d)}
                </option>
              ))}
            </select>
          </label>
          <label className="choose-field">
            <span>Meal</span>
            <select
              value={kind}
              onChange={(e) => setMeal(e.target.value as Meal)}
            >
              {meals.map((m) => (
                <option key={m} value={m}>
                  {mealName(m)}
                </option>
              ))}
            </select>
          </label>
          <label className="choose-field">
            <span>Recipe</span>
            <input
              list={listId}
              value={title}
              placeholder="Start typing a recipe"
              onChange={(e) => setTitle(e.target.value)}
            />
            <datalist id={listId}>
              {recipes.map((r) => (
                <option key={r.recipe_id} value={r.title} />
              ))}
            </datalist>
          </label>
          <button
            type="button"
            className="choose-btn choose-btn--quiet"
            disabled={!recipe || taken || day > days}
            onClick={add}
          >
            Add
          </button>
        </div>
      ) : null}
      {taken ? (
        <small>That meal already has a recipe. Remove it first.</small>
      ) : null}
    </fieldset>
  );
}

/** Code's score for each priority, for the app's plan and after the
 * agent's review, and the total weighted by the person's order. */
function ScoreCard({
  final,
  draft,
}: {
  final: PlanScore;
  draft: PlanScore | null;
}) {
  const show = (n: number | null | undefined) => (n == null ? "–" : `${n}`);
  return (
    <table className="choose-scores">
      <caption>How the plan scores (0–100)</caption>
      <thead>
        <tr>
          <th scope="col">Priority</th>
          <th scope="col">Counts</th>
          <th scope="col">App's plan</th>
          <th scope="col">After review</th>
          <th scope="col">Measure</th>
        </tr>
      </thead>
      <tbody>
        {final.priorities.map((p) => (
          <tr key={p.id}>
            <th scope="row">
              {p.rank}. {p.label}
            </th>
            <td>×{p.weight}</td>
            <td>
              {show(draft?.priorities.find((d) => d.id === p.id)?.score)}
            </td>
            <td>{show(p.score)}</td>
            <td>{p.detail}</td>
          </tr>
        ))}
      </tbody>
      <tfoot>
        <tr>
          <th scope="row">Total</th>
          <td />
          <td>{show(draft?.total)}</td>
          <td>{show(final.total)}</td>
          <td />
        </tr>
      </tfoot>
    </table>
  );
}

function DebateView({
  debate,
  onRevise,
}: {
  debate: Debate;
  onRevise: (message: string) => Promise<boolean>;
}) {
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  if (debate.status === "running") {
    const step = debate.steps.some((s) => s.tool === "optimize") ? 1 : 0;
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
        <p>
          {debate.stage || "Starting…"}
          {debate.score?.total != null
            ? ` Score so far: ${debate.score.total}.`
            : ""}
        </p>
        {debate.steps.length ? (
          <ol className="choose-steps">
            {debate.steps.slice(-4).map((s, n) => (
              <li key={`${debate.steps.length}-${n}`}>{s.text}</li>
            ))}
          </ol>
        ) : null}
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
  const days = [...new Set(debate.plan.map((p) => p.day))];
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
      <ol className="choose-days">
        {days.map((day) => (
          <li key={day} className="choose-day">
            <h3>{dayLabel(day)}</h3>
            <ul>
              {debate.plan
                .filter((p) => p.day === day)
                .map((p) => (
                  <li
                    key={p.meal}
                    className={
                      p.leftovers_from_day
                        ? "choose-meal choose-meal--leftovers"
                        : "choose-meal"
                    }
                  >
                    <span className="choose-meal__kind">{p.meal}</span>
                    <strong className="choose-meal__title">{p.title}</strong>
                    {p.leftovers_from_day ? (
                      <span className="choose-tag">
                        Leftovers from {dayLabel(p.leftovers_from_day)}
                      </span>
                    ) : p.batches !== 1 ? (
                      <span className="choose-tag choose-tag--batch">
                        Make {p.batches}× the recipe
                      </span>
                    ) : null}
                    {p.why ? <p className="choose-meal__why">{p.why}</p> : null}
                  </li>
                ))}
            </ul>
          </li>
        ))}
      </ol>

      {debate.score ? (
        <ScoreCard final={debate.score} draft={debate.draft_score} />
      ) : null}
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

      {debate.packages.length ? (
        <section className="choose-buy">
          <h3>What to buy</h3>
          <p className="choose-hint">
            Package sizes are typical, not your store's.
          </p>
          <table>
            <thead>
              <tr>
                <th>Ingredient</th>
                <th>The plan uses</th>
                <th>Buy</th>
                <th>Left over</th>
              </tr>
            </thead>
            <tbody>
              {debate.packages.map((b) => (
                <tr key={b.item}>
                  <td>
                    {b.item}
                    {b.perishable ? "" : " (keeps)"}
                  </td>
                  <td>{b.need}</td>
                  <td>{b.buy}</td>
                  <td>{b.left_share > 0 ? b.left : "none"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : null}

      <section className="choose-chat">
        <h3>Change something</h3>
        {debate.chat.length ? (
          <ol className="choose-chat__turns">
            {debate.chat.map((turn, n) => (
              <li key={n} className={`choose-chat__${turn.role}`}>
                <strong>{turn.role === "person" ? "You" : "Planner"}:</strong>{" "}
                {turn.text}
              </li>
            ))}
          </ol>
        ) : null}
        <form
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
          <label className="choose-field">
            <span>Tell the planner what to change</span>
            <textarea
              value={message}
              maxLength={500}
              rows={2}
              placeholder="Swap Thursday for something with chicken"
              onChange={(e) => setMessage(e.target.value)}
            />
          </label>
          <button
            type="submit"
            className="choose-btn choose-btn--quiet"
            disabled={sending || !message.trim()}
          >
            {sending ? "Sending…" : "Ask the planner"}
          </button>
        </form>
      </section>

      <details className="choose-details">
        <summary>How the plan was made</summary>
        <ol className="choose-steps">
          {debate.steps.map((s, n) => (
            <li key={n}>
              {s.thought ? (
                <p className="choose-steps__thought">{s.thought}</p>
              ) : null}
              <p>{s.text}</p>
            </li>
          ))}
        </ol>
      </details>
      {debate.cost ? (
        <p className="choose-cost">
          This plan cost about {(debate.cost * 100).toFixed(1)}¢ in AI.
        </p>
      ) : null}
    </section>
  );
}
