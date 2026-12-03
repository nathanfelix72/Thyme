import { useEffect, useState } from "react";
import { apiFetch } from "../../lib/api";

let cached: number | null | undefined;

/** The user's household size (their "default servings" setting), or null until it loads / if it can't. */
export function useHousehold(): number | null {
  const [size, setSize] = useState<number | null>(cached ?? null);
  useEffect(() => {
    if (cached !== undefined) return;
    let cancelled = false;
    apiFetch("/api/settings")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        cached = data && Number(data.default_servings) > 0 ? Number(data.default_servings) : null;
        if (!cancelled) setSize(cached ?? null);
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, []);
  return size;
}

/** Forget the cached value (after the setting changes). */
export function resetHouseholdCache() { cached = undefined; }
