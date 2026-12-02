import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { apiFetch } from "../lib/api";
import { errorDetail } from "../modules/rag/helpers";

// TODO(kroger-merge): this is a deliberately self-contained copy of the store-finder
// logic in pages/KrogerSettings.tsx (same endpoints, same saved settings). Once the
// teammate's Kroger branch lands, merge the two into one shared component/hook.

type KrogerLocation = {
  location_id: string;
  name: string | null;
  address: string | null;
};

const NOT_CONFIGURED = "Kroger API is not configured";

function tidyStoreName(name: string | null): string {
  if (!name) return "Store";
  return name
    .split(" ")
    .map((word) =>
      word.length > 1 && word === word.toUpperCase()
        ? word[0] + word.slice(1).toLowerCase()
        : word,
    )
    .join(" ");
}

/** ZIP -> nearby Kroger-family stores -> save choice to account settings. */
export function KrogerStorePicker() {
  const [locationId, setLocationId] = useState<string | null>(null);
  const [locationName, setLocationName] = useState<string | null>(null);
  const [zip, setZip] = useState("");
  const [options, setOptions] = useState<KrogerLocation[]>([]);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [finderOpen, setFinderOpen] = useState(true);

  useEffect(() => {
    apiFetch("/api/settings")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data) return;
        setLocationId(data.kroger_location_id || null);
        setLocationName(data.kroger_location_name || null);
        setFinderOpen(!data.kroger_location_id);
      })
      .catch(() => undefined);
  }, []);

  async function onFind(event: FormEvent) {
    event.preventDefault();
    const code = zip.trim();
    if (!code) return;
    setSearching(true);
    setError(null);
    setOptions([]);
    try {
      const res = await apiFetch(
        `/api/shop/kroger/locations?zip_code=${encodeURIComponent(code)}`,
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = errorDetail(data, "Could not find stores");
        if (detail.includes(NOT_CONFIGURED)) {
          setUnavailable(true);
          return;
        }
        throw new Error(detail);
      }
      setUnavailable(false);
      setOptions(data.locations || []);
      if (!(data.locations || []).length) {
        setError("No Kroger-family stores found near that zip code.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not find stores");
    } finally {
      setSearching(false);
    }
  }

  async function onChoose(location: KrogerLocation) {
    setError(null);
    try {
      const res = await apiFetch("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          kroger_location_id: location.location_id,
          kroger_location_name: [location.name, location.address].filter(Boolean).join(" — "),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not save store"));
      setLocationId(data.kroger_location_id || null);
      setLocationName(data.kroger_location_name || null);
      setOptions([]);
      setZip("");
      setFinderOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save store");
    }
  }

  if (unavailable) {
    return (
      <div className="stub-box">
        <p className="stub-label">Store lookup isn't available yet</p>
        <p>
          Store lookup isn't set up on this server, so we can't find stores right now. You can skip
          this step and pick a store later from Profile.
        </p>
      </div>
    );
  }

  return (
    <div className="stub-box">
      <p className="stub-label">Find your store</p>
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
          </span>
          {!finderOpen && (
            <button
              type="button"
              className="text-btn kroger-selected-store-clear"
              onClick={() => setFinderOpen(true)}
            >
              Change
            </button>
          )}
        </div>
      ) : null}

      {finderOpen && (
        <>
          <form className="settings-form" onSubmit={onFind}>
            <label>
              Zip code
              <input
                value={zip}
                onChange={(e) => setZip(e.target.value)}
                placeholder="84601"
                inputMode="numeric"
              />
            </label>
            <div className="settings-actions">
              <button type="submit" disabled={searching}>
                {searching ? "Searching…" : "Find stores"}
              </button>
              {locationId && (
                <button
                  type="button"
                  className="text-btn"
                  onClick={() => {
                    setFinderOpen(false);
                    setOptions([]);
                    setError(null);
                  }}
                >
                  Cancel
                </button>
              )}
            </div>
          </form>
          {error ? <p className="settings-status">{error}</p> : null}
          {options.length ? (
            <ul className="kroger-store-list">
              {options.map((loc) => (
                <li key={loc.location_id}>
                  <button
                    type="button"
                    className="kroger-store-option"
                    onClick={() => void onChoose(loc)}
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
      )}
      {!finderOpen && error ? <p className="settings-status">{error}</p> : null}
    </div>
  );
}
