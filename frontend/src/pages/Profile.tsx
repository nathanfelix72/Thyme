import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { apiFetch, PROFILE_UPDATED_EVENT } from "../lib/api";
import { DEFAULT_DINNER_TIME, dinnerTimeOptions } from "../lib/dinnerTime";
import { AllergenChecklist } from "../components/AllergenChecklist";
import { IngredientTypeahead, useIngredientOptions } from "../modules/rag/IngredientTypeahead";
import { StarterCopyCleanup } from "../components/StarterCopyCleanup";
import { SettingsTabs } from "../components/SettingsTabs";
import {
  applyTheme,
  type ThemePreference,
} from "../lib/theme";

type Units = "us" | "metric";
type ShoppingPreference =
  | "cheapest"
  | "best_deal"
  | "name_brand"
  | "store_brand";

type ProfileState = {
  display_name: string;
  theme: ThemePreference;
  units: Units;
  default_servings: number;
  allergies: string[];
  shopping_preference: ShoppingPreference;
  always_exclude_ingredients: string[];
  dinner_time: string;
};

const empty: ProfileState = {
  display_name: "",
  theme: "system",
  units: "us",
  default_servings: 4,
  allergies: [],
  shopping_preference: "cheapest",
  always_exclude_ingredients: [],
  dinner_time: DEFAULT_DINNER_TIME,
};

/** True while the setup wizard is open on its "Your store" step (see pages/Setup.tsx). */
function setupWaitingOnKrogerStep(): boolean {
  try {
    return JSON.parse(sessionStorage.getItem("thyme.setup") || "null")?.step === "store";
  } catch {
    return false;
  }
}

/**
 * Kroger sends sign-ins back to /profile (the URL registered with Kroger).
 * Hand them to the Kroger connection tab, which finishes the link.
 */
export function Profile() {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  if (params.has("code") || params.has("error")) {
    // If the setup wizard sent them to Kroger, finish the link back inside the wizard
    // (its store step mounts the same Kroger component and completes the connection).
    const target = setupWaitingOnKrogerStep() ? "/setup" : "/kroger-settings";
    return <Navigate to={`${target}${location.search}`} replace />;
  }
  return <ProfileSettings />;
}

function ProfileSettings() {
  const { email } = useAuth();
  const [searchParams] = useSearchParams();
  const activeTab = searchParams.get("tab") === "preferences" ? "preferences" : "system";
  const [profile, setProfile] = useState<ProfileState>(empty);
  const [status, setStatus] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ingredientOptions = useIngredientOptions();

  async function load() {
    const res = await apiFetch("/api/settings");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    const next: ProfileState = {
      display_name: data.display_name || "",
      theme: data.theme || "system",
      units: data.units || "us",
      default_servings: data.default_servings || 4,
      allergies: data.allergies || [],
      shopping_preference: data.shopping_preference || "cheapest",
      always_exclude_ingredients: data.always_exclude_ingredients || [],
      dinner_time: data.dinner_time || DEFAULT_DINNER_TIME,
    };
    setProfile(next);
    applyTheme(next.theme);
  }

  useEffect(() => {
    load().catch((err: Error) => setStatus(err.message));
  }, []);

  async function onSave(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setStatus(null);
    try {
      const res = await apiFetch("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          display_name: profile.display_name.trim(),
          theme: profile.theme,
          units: profile.units,
          default_servings: profile.default_servings,
          allergies: profile.allergies,
          shopping_preference: profile.shopping_preference,
          dinner_time: profile.dinner_time,
          always_exclude_ingredients: profile.always_exclude_ingredients,
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      const next: ProfileState = {
        display_name: data.display_name || "",
        theme: data.theme || "system",
        units: data.units || "us",
        default_servings: data.default_servings || 4,
        allergies: data.allergies || [],
        shopping_preference: data.shopping_preference || "cheapest",
        always_exclude_ingredients: data.always_exclude_ingredients || [],
        dinner_time: data.dinner_time || DEFAULT_DINNER_TIME,
      };
      setProfile(next);
      applyTheme(next.theme);
      window.dispatchEvent(
        new CustomEvent(PROFILE_UPDATED_EVENT, {
          detail: { displayName: next.display_name || null },
        }),
      );
      setStatus("Saved.");
    } catch (err) {
      setStatus(err instanceof Error ? err.message : "Save failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="page-panel">
      <SettingsTabs active={activeTab} />
      <p className="eyebrow">Account</p>
      <h1>{activeTab === "system" ? "System" : "Preferences"}</h1>
      <p className="lede">
        {activeTab === "system"
          ? "Set your account display name and how Thyme looks on your device."
          : "Choose the cooking defaults Thyme should use for recipes and meal searches."}
      </p>

      <form className="settings-form" onSubmit={onSave}>
        {activeTab === "system" ? (
          <>
            <label>
              Display name
              <input
                value={profile.display_name}
                onChange={(e) =>
                  setProfile({ ...profile, display_name: e.target.value })
                }
                placeholder={email || "Your name"}
                autoComplete="nickname"
              />
              <span className="field-hint">
                Shown in the sidebar when set. Sign-in email stays separate.
              </span>
            </label>

            <label>
              Theme
              <select
                value={profile.theme}
                onChange={(e) => {
                  const theme = e.target.value as ThemePreference;
                  setProfile({ ...profile, theme });
                  applyTheme(theme);
                }}
              >
                <option value="system">System</option>
                <option value="light">Light</option>
                <option value="dark">Dark</option>
              </select>
            </label>
          </>
        ) : (
          <>
            <label>
              Measurement units
              <select
                value={profile.units}
                onChange={(e) =>
                  setProfile({ ...profile, units: e.target.value as Units })
                }
              >
                <option value="us">US (cups, °F)</option>
                <option value="metric">Metric (g, ml, °C)</option>
              </select>
              <span className="field-hint">
                Preference for future scaling and display helpers.
              </span>
            </label>

            <label>
              Default servings
              <input
                type="number"
                min={1}
                max={48}
                value={profile.default_servings}
                onChange={(e) =>
                  setProfile({
                    ...profile,
                    default_servings: Math.max(
                      1,
                      Math.min(48, Number(e.target.value) || 1),
                    ),
                  })
                }
              />
              <span className="field-hint">
                Starting point when a recipe has no servings listed.
              </span>
            </label>

            <label>
              Usual dinner time
              <select
                value={profile.dinner_time}
                onChange={(e) => setProfile({ ...profile, dinner_time: e.target.value })}
              >
                {dinnerTimeOptions(profile.dinner_time).map((o) => (
                  <option key={o.value} value={o.value}>{o.label}</option>
                ))}
              </select>
              <span className="field-hint">
                The meal planner aims to have dinner ready then. A time you give in chat
                (&ldquo;dinner at 7&rdquo;) wins for that request.
              </span>
            </label>

            <AllergenChecklist
              value={profile.allergies}
              onChange={(allergies) => setProfile((prev) => ({ ...prev, allergies }))}
            />

            <label>
              Other ingredients to always exclude
              <IngredientTypeahead
                options={ingredientOptions}
                selected={profile.always_exclude_ingredients}
                onChange={(ids) =>
                  setProfile((prev) => ({ ...prev, always_exclude_ingredients: ids }))
                }
                placeholder="Find an ingredient…"
                valueMode="id"
              />
              <span className="field-hint">
                Anything else to keep out of every recipe search.
              </span>
            </label>

            <label>
              Shopping preference
              <select
                value={profile.shopping_preference}
                onChange={(e) =>
                  setProfile({
                    ...profile,
                    shopping_preference: e.target.value as ShoppingPreference,
                  })
                }
              >
                <option value="cheapest">Cheapest (lowest total)</option>
                <option value="best_deal">
                  Best deal (lowest price per unit)
                </option>
                <option value="name_brand">Prefer name brand</option>
                <option value="store_brand">Prefer off brand (store brand)</option>
              </select>
              <span className="field-hint">
                Which product Thyme should suggest first when ordering ingredients.
                Best deal may suggest a bigger package that costs more today.
              </span>
            </label>
          </>
        )}

        <div className="settings-actions">
          <button type="submit" disabled={busy}>
            Save
          </button>
        </div>
      </form>

      {status ? <p className="settings-status">{status}</p> : null}

      {activeTab === "system" ? (
        <div className="stub-box" style={{ marginTop: "1.25rem" }}>
          <p className="stub-label">Setup</p>
          <p>
            Walk through the setup wizard again to review your preferences,
            calendar, budget and pantry.
          </p>
          <p>
            <Link to="/setup">Run setup again</Link>
          </p>
        </div>
      ) : null}

      {activeTab === "system" ? <StarterCopyCleanup /> : null}
    </section>
  );
}
