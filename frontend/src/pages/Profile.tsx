import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Navigate, useLocation, useSearchParams } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { apiFetch, PROFILE_UPDATED_EVENT } from "../lib/api";
import { SettingsTabs } from "../components/SettingsTabs";
import { errorDetail } from "../modules/rag/helpers";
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

type AllergenOption = { id: string; label: string };

type ProfileState = {
  display_name: string;
  theme: ThemePreference;
  units: Units;
  default_servings: number;
  allergies: string[];
  shopping_preference: ShoppingPreference;
  always_exclude_ingredients: string[];
};

const empty: ProfileState = {
  display_name: "",
  theme: "system",
  units: "us",
  default_servings: 4,
  allergies: [],
  shopping_preference: "cheapest",
  always_exclude_ingredients: [],
};

/**
 * Kroger sends sign-ins back to /profile (the URL registered with Kroger).
 * Hand them to the Kroger Connection tab, which finishes the link.
 */
export function Profile() {
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  if (params.has("code") || params.has("error")) {
    return <Navigate to={`/kroger-settings${location.search}`} replace />;
  }
  return <ProfileSettings />;
}

function ProfileSettings() {
  const { email } = useAuth();
  const [searchParams] = useSearchParams();
  const activeTab = searchParams.get("tab") === "preferences" ? "preferences" : "system";
  const [profile, setProfile] = useState<ProfileState>(empty);
  const [alwaysExclude, setAlwaysExclude] = useState("");
  const [allergenOptions, setAllergenOptions] = useState<AllergenOption[]>([]);
  const [status, setStatus] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [seeding, setSeeding] = useState(false);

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
    };
    setProfile(next);
    setAlwaysExclude(next.always_exclude_ingredients.join(", "));
    applyTheme(next.theme);
  }

  useEffect(() => {
    load().catch((err: Error) => setStatus(err.message));
    apiFetch("/api/ingredients/allergens")
      .then((res) => (res.ok ? res.json() : []))
      .then((options) => setAllergenOptions(options || []))
      .catch(() => setAllergenOptions([]));
  }, []);

  function toggleAllergen(id: string) {
    setProfile((prev) => ({
      ...prev,
      allergies: prev.allergies.includes(id)
        ? prev.allergies.filter((a) => a !== id)
        : [...prev.allergies, id],
    }));
  }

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
          always_exclude_ingredients: alwaysExclude
            .split(/[,;\n]+/)
            .map((s) => s.trim())
            .filter(Boolean),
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
      };
      setProfile(next);
      setAlwaysExclude(next.always_exclude_ingredients.join(", "));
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

  async function onReseedDatabase() {
    const confirmed = window.confirm(
      "This will delete every recipe in your library and replace it with the bundled starter collection. Continue?",
    );
    if (!confirmed) return;
    setSeeding(true);
    setStatus("Re-seeding your recipe database…");
    try {
      const res = await apiFetch("/api/recipes/reseed-database", {
        method: "POST",
        body: JSON.stringify({}),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not re-seed the database"));
      setStatus(`Database re-seeded with ${data.uploaded ?? 0} starter recipes.`);
    } catch (err) {
      setStatus(err instanceof Error ? err.message : "Could not re-seed the database");
    } finally {
      setSeeding(false);
    }
  }

  return (
    <section className="home">
      <SettingsTabs active={activeTab} />
      <p className="eyebrow">Account setup</p>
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

            <fieldset className="settings-fieldset">
              <legend>Allergies</legend>
              <div className="allergen-grid">
                {allergenOptions.map((option) => (
                  <label key={option.id} className="allergen-option">
                    <input
                      type="checkbox"
                      checked={profile.allergies.includes(option.id)}
                      onChange={() => toggleAllergen(option.id)}
                    />
                    {option.label}
                  </label>
                ))}
              </div>
              <span className="field-hint">
                Resolved against every ingredient tagged with that allergen, so
                matching recipes are excluded from search exactly — not by
                guessing at word matches.
              </span>
            </fieldset>

            <label>
              Other ingredients to always exclude
              <input
                value={alwaysExclude}
                onChange={(e) => setAlwaysExclude(e.target.value)}
                placeholder="cilantro, mushrooms"
              />
              <span className="field-hint">
                Anything else to keep out of every recipe search. Comma-separated.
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
          <p className="stub-label">Starter data</p>
          <p>
            Replace your recipe library with the bundled starter collection.
            This removes recipes you have added; the shared ingredient catalog stays in place.
          </p>
          <div className="settings-actions">
            <button type="button" disabled={seeding} onClick={() => void onReseedDatabase()}>
              {seeding ? "Re-seeding…" : "Re-seed Database"}
            </button>
          </div>
        </div>
      ) : null}

    </section>
  );
}
