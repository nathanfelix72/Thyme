import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { AllergenChecklist } from "../components/AllergenChecklist";
import { DEFAULT_DINNER_TIME, dinnerTimeOptions } from "../lib/dinnerTime";
import { apiFetch, PROFILE_UPDATED_EVENT } from "../lib/api";
import { GoogleSetupGuide } from "../modules/calendar/GoogleSetupGuide";
import { KrogerSettings } from "../modules/shop/KrogerSettings";
import { AuthGate } from "../modules/rag/AuthGate";
import { IngredientTypeahead, useIngredientOptions } from "../modules/rag/IngredientTypeahead";
import { errorDetail } from "../modules/rag/helpers";

/* ------------------------------------------------------------------ *
 * Setup wizard — /setup
 *
 * Shown to new accounts right after sign-up (see Login.tsx) and reachable
 * any time via "Run setup again" on Profile. Every step is skippable and
 * saves through an existing endpoint when the user presses Next.
 *
 * Google Calendar sign-in leaves the site. Progress is kept in
 * sessionStorage (STORAGE_KEY) and the backend callback returns the browser
 * to /setup?google=connected|error (auth-url?return_to=setup), so the wizard
 * reopens on the Calendar step.
 * ------------------------------------------------------------------ */

type StepId = "about" | "food" | "help" | "calendar" | "budget" | "store" | "pantry";
type Area = "find" | "plan" | "shop" | "budget";
type Areas = Record<Area, boolean>;
type Units = "us" | "metric";
type BudgetPeriod = "weekly" | "monthly";

type StepDef = {
  id: StepId;
  label: string;
  enabled: (areas: Areas) => boolean;
};

// Order matters. "help" decides which of the later steps appear.
const STEPS: StepDef[] = [
  { id: "about", label: "About you", enabled: () => true },
  { id: "food", label: "Food needs", enabled: () => true },
  { id: "help", label: "Your goals", enabled: () => true },
  { id: "calendar", label: "Calendar", enabled: (a) => a.plan },
  { id: "budget", label: "Budget", enabled: (a) => a.budget },
  { id: "store", label: "Your store", enabled: (a) => a.shop || a.budget },
  { id: "pantry", label: "Pantry", enabled: (a) => a.shop },
];

const AREA_OPTIONS: { id: Area; label: string; hint: string }[] = [
  { id: "find", label: "Explore recipes", hint: "Discover and search recipes, from your library and Thyme's." },
  { id: "plan", label: "Plan meals", hint: "See your week and schedule cooking." },
  { id: "shop", label: "Shop", hint: "Turn recipes into a grocery list." },
  { id: "budget", label: "Budget", hint: "Keep food spending in check." },
];

const STAPLES = [
  "Salt",
  "Black pepper",
  "Olive oil",
  "Butter",
  "Flour",
  "Sugar",
  "Garlic",
  "Onion",
  "Rice",
  "Eggs",
];

const STORAGE_KEY = "thyme.setup";

type About = { display_name: string; default_servings: number; units: Units; dinner_time?: string };
type Food = { allergies: string[]; exclude_ids: string[] };
type BudgetForm = { amount: string; period: BudgetPeriod };
type PantryItem = { id: string; name: string };
type GoogleStatus = {
  configured: boolean;
  connected: boolean;
  email: string | null;
  redirect_uri?: string;
};
// Same four values as settings.shopping_preference (backend settings/schemas.py).
type ShoppingPreference = "cheapest" | "best_deal" | "store_brand" | "name_brand";
const SHOPPING_OPTIONS: { id: ShoppingPreference; label: string; hint: string }[] = [
  { id: "cheapest", label: "Lowest total price", hint: "Pick whatever costs the least overall." },
  {
    id: "best_deal",
    label: "Best value per unit",
    hint: "Buys bigger packages when it's cheaper per unit.",
  },
  { id: "store_brand", label: "Store brand", hint: "Choose the store's own brand when there is one." },
  { id: "name_brand", label: "Name brand", hint: "Only suggest name-brand products." },
];

type Saved = {
  step: StepId;
  areas: Areas;
  skipped: StepId[];
  about: About | null;
  food: Food | null;
  budget: BudgetForm;
  shoppingPreference?: ShoppingPreference;
};

const DEFAULT_AREAS: Areas = { find: true, plan: true, shop: true, budget: true };

function readSaved(): Partial<Saved> {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    return raw ? (JSON.parse(raw) as Partial<Saved>) : {};
  } catch {
    return {};
  }
}

function visibleSteps(areas: Areas): StepDef[] {
  return STEPS.filter((step) => step.enabled(areas));
}

export function Setup() {
  return (
    <AuthGate eyebrow="Setup" title="Set up Thyme">
      <SetupWizard />
    </AuthGate>
  );
}

function SetupWizard() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  // Read once: restoring after the Google round trip (or a refresh).
  const [saved] = useState<Partial<Saved>>(readSaved);

  const [areas, setAreas] = useState<Areas>(saved.areas ?? DEFAULT_AREAS);
  const [stepId, setStepId] = useState<StepId>(saved.step ?? "about");
  const [skipped, setSkipped] = useState<StepId[]>(saved.skipped ?? []);
  const [about, setAbout] = useState<About>(
    saved.about ?? { display_name: "", default_servings: 4, units: "us" },
  );
  const [food, setFood] = useState<Food>(saved.food ?? { allergies: [], exclude_ids: [] });
  const ingredientOptions = useIngredientOptions();
  const [budget, setBudget] = useState<BudgetForm>(
    saved.budget ?? { amount: "", period: "weekly" },
  );
  const [shoppingPreference, setShoppingPreference] = useState<ShoppingPreference>(
    saved.shoppingPreference ?? "cheapest",
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const steps = useMemo(() => visibleSteps(areas), [areas]);
  const index = Math.max(
    0,
    steps.findIndex((s) => s.id === stepId),
  );
  const current = steps[index];
  const isLast = index === steps.length - 1;

  // Persist progress so the Google round trip (or a refresh) resumes here.
  useEffect(() => {
    const payload: Saved = { step: current.id, areas, skipped, about, food, budget, shoppingPreference };
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
  }, [current.id, areas, skipped, about, food, budget, shoppingPreference]);

  // Re-running setup shows the shopping preference the account already has.
  useEffect(() => {
    if (saved.shoppingPreference) return;
    apiFetch("/api/settings")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        const value = data?.shopping_preference;
        if (SHOPPING_OPTIONS.some((o) => o.id === value)) setShoppingPreference(value);
      })
      .catch(() => undefined);
  }, [saved.shoppingPreference]);

  // First visit with nothing saved: start from what the account already has,
  // so re-running setup shows current values instead of blanks.
  useEffect(() => {
    if (saved.about || saved.food) return;
    apiFetch("/api/settings")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data) return;
        setAbout({
          display_name: data.display_name || "",
          default_servings: data.default_servings || 4,
          units: data.units === "metric" ? "metric" : "us",
          dinner_time: data.dinner_time || DEFAULT_DINNER_TIME,
        });
        setFood({
          allergies: data.allergies || [],
          exclude_ids: data.always_exclude_ingredients || [],
        });
      })
      .catch(() => undefined);
  }, [saved.about, saved.food]);

  // Returning from Google: ?google=connected | error&detail=…
  useEffect(() => {
    const flag = searchParams.get("google");
    if (!flag) return;
    setStepId("calendar");
    if (flag === "connected") {
      setNotice("Google Calendar connected.");
      setError(null);
    } else {
      setError(
        searchParams.get("detail")
          ? `Google Calendar connection failed (${searchParams.get("detail")}). You can try again or skip.`
          : "Google Calendar connection failed. You can try again or skip.",
      );
    }
    setSearchParams({}, { replace: true });
  }, [searchParams, setSearchParams]);

  function goTo(id: StepId) {
    setStepId(id);
    setError(null);
    setNotice(null);
  }

  function finish() {
    sessionStorage.removeItem(STORAGE_KEY);
    navigate(areas.find ? "/explore" : "/");
  }

  function advance() {
    if (isLast) {
      finish();
      return;
    }
    goTo(steps[index + 1].id);
  }

  function onBack() {
    if (index > 0) goTo(steps[index - 1].id);
  }

  function onSkip() {
    setSkipped((prev) => (prev.includes(current.id) ? prev : [...prev, current.id]));
    advance();
  }

  async function putJson(path: string, body: unknown): Promise<unknown> {
    const res = await apiFetch(path, { method: "PUT", body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(errorDetail(data, `Save failed (${res.status})`));
    return data;
  }

  async function saveCurrent(): Promise<void> {
    switch (current.id) {
      case "about": {
        await putJson("/api/settings", {
          display_name: about.display_name.trim(),
          default_servings: about.default_servings,
          units: about.units,
          dinner_time: about.dinner_time ?? DEFAULT_DINNER_TIME,
        });
        window.dispatchEvent(
          new CustomEvent(PROFILE_UPDATED_EVENT, {
            detail: { displayName: about.display_name.trim() || null },
          }),
        );
        return;
      }
      case "food": {
        await putJson("/api/settings", {
          allergies: food.allergies,
          always_exclude_ingredients: food.exclude_ids,
        });
        return;
      }
      case "store": {
        // The Kroger store itself is saved by the picker; this saves the shopping preference.
        await putJson("/api/settings", { shopping_preference: shoppingPreference });
        return;
      }
      case "budget": {
        const amount = Number(budget.amount);
        if (!budget.amount.trim() || !Number.isFinite(amount) || amount < 0) {
          throw new Error("Enter a budget amount, or skip this step.");
        }
        try {
          await putJson("/api/budget/settings", { amount, period: budget.period });
        } catch (err) {
          const reason = err instanceof Error ? err.message : "unknown error";
          throw new Error(
            `Couldn't save your budget yet (${reason}). Use Skip to continue — you can set it on the Budget page later.`,
          );
        }
        return;
      }
      default:
        // help / calendar / pantry: nothing to save on Next.
        return;
    }
  }

  async function onNext() {
    setBusy(true);
    setError(null);
    try {
      await saveCurrent();
      setSkipped((prev) => prev.filter((id) => id !== current.id));
      advance();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Save failed");
    } finally {
      setBusy(false);
    }
  }

  function renderStep() {
    switch (current.id) {
      case "about":
        return (
          <>
            <h2>About you</h2>
            <p className="lede">Tell us a little so Thyme can size recipes for your household.</p>
            <div className="settings-form setup-fields">
              <label>
                Display name
                <input
                  value={about.display_name}
                  onChange={(e) => setAbout({ ...about, display_name: e.target.value })}
                  placeholder="Your name"
                  autoComplete="nickname"
                />
              </label>
              <label>
                People in your household
                <input
                  type="number"
                  min={1}
                  max={48}
                  value={about.default_servings}
                  onChange={(e) =>
                    setAbout({
                      ...about,
                      default_servings: Math.max(1, Math.min(48, Number(e.target.value) || 1)),
                    })
                  }
                />
                <span className="field-hint">Used as the default number of servings.</span>
              </label>
              <label>
                Measurement units
                <select
                  value={about.units}
                  onChange={(e) => setAbout({ ...about, units: e.target.value as Units })}
                >
                  <option value="us">US (cups, °F)</option>
                  <option value="metric">Metric (g, ml, °C)</option>
                </select>
              </label>
              <label>
                Usual dinner time
                <select
                  value={about.dinner_time ?? DEFAULT_DINNER_TIME}
                  onChange={(e) => setAbout({ ...about, dinner_time: e.target.value })}
                >
                  {dinnerTimeOptions(about.dinner_time).map((o) => (
                    <option key={o.value} value={o.value}>{o.label}</option>
                  ))}
                </select>
                <span className="field-hint">The meal planner aims to have dinner ready then.</span>
              </label>
            </div>
          </>
        );
      case "food":
        return (
          <>
            <h2>Food needs</h2>
            <p className="lede">
              Anything you can't or won't eat is kept out of every recipe search.
            </p>
            <div className="settings-form setup-fields">
              <AllergenChecklist
                value={food.allergies}
                onChange={(allergies) => setFood({ ...food, allergies })}
              />
              <label>
                Other ingredients to always exclude
                <IngredientTypeahead
                  options={ingredientOptions}
                  selected={food.exclude_ids}
                  onChange={(ids) => setFood({ ...food, exclude_ids: ids })}
                  placeholder="Find an ingredient…"
                  valueMode="id"
                />
              </label>
            </div>
          </>
        );
      case "help":
        return (
          <>
            <h2>What do you want help with?</h2>
            <p className="lede">
              Pick what matters to you and we'll only ask about the rest. You can change your
              mind later.
            </p>
            <div className="setup-areas">
              {AREA_OPTIONS.map((option) => (
                <label key={option.id} className="setup-area">
                  <input
                    type="checkbox"
                    checked={areas[option.id]}
                    onChange={(e) => setAreas({ ...areas, [option.id]: e.target.checked })}
                  />
                  <span>
                    <strong>{option.label}</strong>
                    <span className="field-hint">{option.hint}</span>
                  </span>
                </label>
              ))}
            </div>
          </>
        );
      case "calendar":
        return (
          <CalendarStep
            onError={(message) => {
              setError(message);
              if (message) setNotice(null);
            }}
          />
        );
      case "budget":
        return (
          <>
            <h2>Your food budget</h2>
            <p className="lede">How much do you want to spend on food?</p>
            <div className="settings-form setup-fields">
              <label>
                Amount
                <input
                  type="number"
                  min={0}
                  step="0.01"
                  inputMode="decimal"
                  value={budget.amount}
                  onChange={(e) => setBudget({ ...budget, amount: e.target.value })}
                  placeholder="150"
                />
              </label>
              <label>
                Per
                <select
                  value={budget.period}
                  onChange={(e) =>
                    setBudget({ ...budget, period: e.target.value as BudgetPeriod })
                  }
                >
                  <option value="weekly">Week</option>
                  <option value="monthly">Month</option>
                </select>
              </label>
            </div>
          </>
        );
      case "store":
        return (
          <>
            <h2>Your store</h2>
            <p className="lede">
              Thyme supports Kroger-family stores (Smith's, King Soopers, Fred Meyer, Ralphs and
              more). The store you pick is used for prices and budgeting.
            </p>
            <KrogerSettings />
            <fieldset className="settings-fieldset setup-store-options">
              <legend>Other stores</legend>
              <label className="choice-row is-disabled">
                <input type="radio" disabled />
                <span>Walmart, Target and others: coming soon</span>
              </label>
            </fieldset>
            <fieldset className="settings-fieldset setup-store-options">
              <legend>When Thyme picks products for you</legend>
              <div className="settings-form">
                {SHOPPING_OPTIONS.map((option) => (
                  <label key={option.id} className="choice-row">
                    <input
                      type="radio"
                      name="shopping-preference"
                      checked={shoppingPreference === option.id}
                      onChange={() => setShoppingPreference(option.id)}
                    />
                    <span>
                      <strong>{option.label}</strong>
                      <span className="field-hint">{option.hint}</span>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
          </>
        );
      case "pantry":
        return <PantryStep onError={setError} />;
      default:
        return null;
    }
  }

  return (
    <section className="page-panel setup-page">
      <p className="eyebrow">Setup</p>
      <h1>Set up Thyme</h1>

      <ol className="setup-steps" aria-label="Setup progress">
        {steps.map((step, i) => {
          const state =
            i === index
              ? "is-current"
              : skipped.includes(step.id)
                ? "is-skipped"
                : i < index
                  ? "is-done"
                  : "";
          return (
            <li
              key={step.id}
              className={`setup-step ${state}`}
              aria-current={i === index ? "step" : undefined}
            >
              <span className="setup-step-dot">{i < index && state === "is-done" ? "✓" : i + 1}</span>
              <span className="setup-step-label">{step.label}</span>
            </li>
          );
        })}
      </ol>

      <div className="setup-body">{renderStep()}</div>

      {notice ? (
        <p className="settings-status" role="status">
          {notice}
        </p>
      ) : null}
      {error ? (
        <p className="settings-status setup-error" role="alert">
          {error}
        </p>
      ) : null}

      <div className="settings-actions setup-nav">
        <button
          type="button"
          className="setup-secondary"
          onClick={onBack}
          disabled={busy || index === 0}
        >
          Back
        </button>
        <button type="button" className="setup-secondary" onClick={onSkip} disabled={busy}>
          {isLast ? "Skip & finish" : "Skip"}
        </button>
        <button type="button" onClick={() => void onNext()} disabled={busy}>
          {busy ? "Saving…" : isLast ? "Finish" : "Next"}
        </button>
      </div>
    </section>
  );
}

function CalendarStep({ onError }: { onError: (message: string | null) => void }) {
  const [status, setStatus] = useState<GoogleStatus | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    apiFetch("/api/calendar/google/status")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => setStatus(data as GoogleStatus | null))
      .catch(() => setStatus(null));
  }, []);

  async function onConnect() {
    setBusy(true);
    try {
      const res = await apiFetch("/api/calendar/google/auth-url?return_to=setup");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Google Calendar isn't set up yet."));
      // Leaves the site; Google sends us back to /setup?google=… and the wizard
      // resumes on this step from sessionStorage.
      window.location.href = data.url as string;
    } catch (err) {
      onError(err instanceof Error ? err.message : "Couldn't start Google sign-in.");
      setBusy(false);
    }
  }

  return (
    <>
      <h2>Connect your calendar</h2>
      <p className="lede">
        Thyme reads your Google Calendar to find free evenings for cooking. You'll sign in with
        Google and come right back here.
      </p>
      {status?.connected ? (
        <p className="setup-connected">
          ✓ Connected{status.email ? ` as ${status.email}` : ""}
        </p>
      ) : status && !status.configured ? (
        <div className="stub-box">
          <p className="stub-label">One-time setup needed</p>
          <p>
            Google Calendar needs a free OAuth client before anyone can connect. Open the guide
            below to set it up, or skip this for now.
          </p>
        </div>
      ) : (
        <div className="settings-actions">
          <button type="button" onClick={() => void onConnect()} disabled={busy}>
            {busy ? "Opening Google…" : "Connect Google Calendar"}
          </button>
        </div>
      )}
      <details className="setup-help">
        <summary>How do I connect my calendar?</summary>
        <GoogleSetupGuide
          hideHeading
          configured={Boolean(status?.configured)}
          redirectUri={
            status?.redirect_uri || "http://127.0.0.1:8765/api/calendar/google/callback"
          }
          onSaved={(next) => {
            setStatus(next);
            onError(null);
          }}
          onError={onError}
        />
      </details>
    </>
  );
}

function PantryStep({ onError }: { onError: (message: string | null) => void }) {
  const [items, setItems] = useState<PantryItem[]>([]);
  const [custom, setCustom] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    apiFetch("/api/pantry")
      .then((res) => (res.ok ? res.json() : { items: [] }))
      .then((data) => setItems(data.items || []))
      .catch(() => setItems([]));
  }, []);

  const have = (name: string) =>
    items.some((item) => item.name.toLowerCase() === name.toLowerCase());

  async function add(name: string) {
    const clean = name.trim();
    if (!clean || have(clean) || busy) return;
    setBusy(true);
    onError(null);
    try {
      const res = await apiFetch("/api/pantry", {
        method: "POST",
        body: JSON.stringify({ name: clean, quantity: null, category: null }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not add that ingredient."));
      setItems((prev) => [...prev.filter((item) => item.id !== data.id), data]);
      setCustom("");
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not add that ingredient.");
    } finally {
      setBusy(false);
    }
  }

  async function remove(item: PantryItem) {
    setBusy(true);
    onError(null);
    try {
      const res = await apiFetch(`/api/pantry/${encodeURIComponent(item.id)}`, {
        method: "DELETE",
      });
      if (!res.ok) throw new Error("Could not remove that ingredient.");
      setItems((prev) => prev.filter((entry) => entry.id !== item.id));
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not remove that ingredient.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h2>Stock your pantry</h2>
      <p className="lede">
        Tap the staples you keep on hand. Shopping lists and budgets can leave these out.
        This is optional.
      </p>
      <div className="setup-chips">
        {STAPLES.map((name) => (
          <button
            key={name}
            type="button"
            className={have(name) ? "setup-chip is-on" : "setup-chip"}
            onClick={() => void add(name)}
            disabled={busy || have(name)}
          >
            {have(name) ? "✓ " : "+ "}
            {name}
          </button>
        ))}
      </div>
      <form
        className="settings-form setup-custom"
        onSubmit={(e) => {
          e.preventDefault();
          void add(custom);
        }}
      >
        <label>
          Something else
          <input
            value={custom}
            onChange={(e) => setCustom(e.target.value)}
            placeholder="e.g. soy sauce"
          />
        </label>
        <div className="settings-actions">
          <button type="submit" disabled={busy || !custom.trim()}>
            Add
          </button>
        </div>
      </form>
      {items.length ? (
        <ul className="setup-pantry-list">
          {items.map((item) => (
            <li key={item.id}>
              <span>{item.name}</span>
              <button
                type="button"
                className="text-btn"
                onClick={() => void remove(item)}
                disabled={busy}
                aria-label={`Remove ${item.name}`}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </>
  );
}
