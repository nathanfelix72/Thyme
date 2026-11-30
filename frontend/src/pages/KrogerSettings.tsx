import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { apiFetch } from "../lib/api";
import { SettingsTabs } from "../components/SettingsTabs";
import { errorDetail } from "../modules/rag/helpers";

type KrogerLocation = {
  location_id: string;
  name: string | null;
  address: string | null;
};

function tidyStoreName(name: string | null): string {
  if (!name) return "Store";
  // Kroger location names are inconsistently cased ("Smith's - 350 NO
  // FREEDOM BLVD PROVO UT" vs "Smith's Park Place") — title-case any
  // all-caps word so results read consistently.
  return name
    .split(" ")
    .map((word) =>
      word.length > 1 && word === word.toUpperCase()
        ? word[0] + word.slice(1).toLowerCase()
        : word,
    )
    .join(" ");
}

type ScopeStatus = {
  key: string;
  label: string;
  description: string;
  active: boolean;
};

const SCOPES: ScopeStatus[] = [
  {
    key: "products",
    label: "Products",
    description: "Price lookups per ingredient — live now.",
    active: true,
  },
  {
    key: "locations",
    label: "Locations",
    description: "Finding nearby stores by zip code — live now.",
    active: true,
  },
  {
    key: "cart",
    label: "Cart",
    description: "Adding ingredients to a Kroger cart for pickup/delivery.",
    active: false,
  },
  {
    key: "profile",
    label: "Profile (sign-in)",
    description: "Logging in with your Kroger account to place orders.",
    active: false,
  },
];

export function KrogerSettings() {
  const [locationId, setLocationId] = useState<string | null>(null);
  const [locationName, setLocationName] = useState<string | null>(null);
  const [storeZip, setStoreZip] = useState("");
  const [storeOptions, setStoreOptions] = useState<KrogerLocation[]>([]);
  const [storeSearching, setStoreSearching] = useState(false);
  const [storeError, setStoreError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [finderOpen, setFinderOpen] = useState(false);

  async function load() {
    const res = await apiFetch("/api/settings");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setLocationId(data.kroger_location_id || null);
    setLocationName(data.kroger_location_name || null);
    setFinderOpen(!data.kroger_location_id);
  }

  useEffect(() => {
    load().catch((err: Error) => setStatus(err.message));
  }, []);

  async function onFindStores(event: FormEvent) {
    event.preventDefault();
    const zip = storeZip.trim();
    if (!zip) return;
    setStoreSearching(true);
    setStoreError(null);
    setStoreOptions([]);
    try {
      const res = await apiFetch(
        `/api/shop/kroger/locations?zip_code=${encodeURIComponent(zip)}`,
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not find stores"));
      setStoreOptions(data.locations || []);
      if (!(data.locations || []).length) {
        setStoreError("No Kroger-family stores found near that zip code.");
      }
    } catch (err) {
      setStoreError(err instanceof Error ? err.message : "Could not find stores");
    } finally {
      setStoreSearching(false);
    }
  }

  async function onChooseStore(location: KrogerLocation) {
    setStoreError(null);
    try {
      const res = await apiFetch("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          kroger_location_id: location.location_id,
          kroger_location_name: [location.name, location.address]
            .filter(Boolean)
            .join(" — "),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not save store"));
      setLocationId(data.kroger_location_id || null);
      setLocationName(data.kroger_location_name || null);
      setStoreOptions([]);
      setStoreZip("");
      setFinderOpen(false);
      setStatus("Saved.");
    } catch (err) {
      setStoreError(err instanceof Error ? err.message : "Could not save store");
    }
  }

  async function onClearStore() {
    setStoreError(null);
    try {
      const res = await apiFetch("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ kroger_location_id: "", kroger_location_name: "" }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not clear store"));
      setLocationId(data.kroger_location_id || null);
      setLocationName(data.kroger_location_name || null);
      setStatus("Store cleared.");
    } catch (err) {
      setStoreError(err instanceof Error ? err.message : "Could not clear store");
    }
  }

  return (
    <section className="home">
      <SettingsTabs active="kroger" />
      <p className="eyebrow">Account setup</p>
      <h1>Kroger Integration</h1>
      <p className="lede">
        Pick a nearby Kroger-family store so recipe ingredients can show real
        prices from that store. Ordering and pickup through Kroger come later.
      </p>

      <div className="stub-box">
        <p className="stub-label">Your store</p>
        {locationId ? (
          <div className="kroger-selected-store">
            <span className="kroger-store-icon" aria-hidden="true">
              ✓
            </span>
            <span className="kroger-store-text">
              <span className="kroger-store-name">
                {tidyStoreName(locationName?.split(" — ")[0] || null)}
              </span>
              <span className="kroger-store-address">
                {locationName?.split(" — ").slice(1).join(" — ")}
              </span>
              <span className="kroger-selected-store-hint">
                Prices on recipes come from here
              </span>
            </span>
            <button
              type="button"
              className="text-btn kroger-selected-store-clear"
              onClick={() => setFinderOpen(true)}
            >
              Change
            </button>
          </div>
        ) : (
          <p className="kroger-no-store">No store selected yet — find one below.</p>
        )}

        {finderOpen ? (
          <>
            <form className="settings-form" onSubmit={onFindStores} style={{ marginTop: "0.9rem" }}>
              <label>
                Zip code
                <input
                  value={storeZip}
                  onChange={(e) => setStoreZip(e.target.value)}
                  placeholder="84601"
                  inputMode="numeric"
                  autoFocus={Boolean(locationId)}
                />
              </label>
              <div className="settings-actions">
                <button type="submit" disabled={storeSearching}>
                  {storeSearching ? "Searching…" : "Find stores"}
                </button>
                {locationId ? (
                  <>
                    <button
                      type="button"
                      className="text-btn"
                      onClick={() => {
                        setFinderOpen(false);
                        setStoreOptions([]);
                        setStoreError(null);
                      }}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      className="text-btn danger"
                      onClick={() => void onClearStore()}
                    >
                      Clear selection
                    </button>
                  </>
                ) : null}
              </div>
            </form>
            {storeError ? <p className="settings-status">{storeError}</p> : null}
            {storeOptions.length ? (
              <ul className="kroger-store-list">
                {storeOptions.map((loc) => (
                  <li key={loc.location_id}>
                    <button
                      type="button"
                      className="kroger-store-option"
                      onClick={() => void onChooseStore(loc)}
                    >
                      <span className="kroger-store-icon" aria-hidden="true">
                        🛒
                      </span>
                      <span className="kroger-store-text">
                        <span className="kroger-store-name">{tidyStoreName(loc.name)}</span>
                        <span className="kroger-store-address">{loc.address}</span>
                      </span>
                      <span className="kroger-store-select" aria-hidden="true">
                        Select →
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
          </>
        ) : null}
      </div>

      {status ? <p className="settings-status">{status}</p> : null}

      <div className="stub-box" style={{ marginTop: "1.25rem" }}>
        <p className="stub-label">Registered Kroger APIs</p>
        <p>
          This app's Kroger developer registration covers Products, Locations,
          Cart, and Profile. Only Products and Locations are wired up today —
          Cart and Profile will unlock ordering/pickup, including signing in
          with your Kroger account, in a future update.
        </p>
        <ul className="recipe-edit-list">
          {SCOPES.map((scope) => (
            <li key={scope.key}>
              <strong>{scope.label}</strong>
              {" — "}
              {scope.description}
              {" "}
              <span className={scope.active ? "scope-badge is-active" : "scope-badge"}>
                {scope.active ? "Active" : "Coming soon"}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
