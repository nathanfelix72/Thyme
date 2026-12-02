import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";

type Store = { location_id: string; name: string; address: string };
type Status = { configured: boolean; connected: boolean; store: Store | null };
type Notice = { kind: "success" | "error" | "progress"; text: string };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await apiFetch(`/api/shop/kroger${path}`, init);
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    throw new Error(
      typeof data?.detail === "string" ? data.detail : "Kroger request failed.",
    );
  }
  return data as T;
}

function storeLabel(store: Store): string {
  return store.address ? `${store.name} · ${store.address}` : store.name;
}

/**
 * Read Kroger's redirect params and strip them from the address bar, so the
 * one-time code is not submitted twice (StrictMode) or left in history.
 */
function takeRedirect(): URLSearchParams | null {
  const params = new URLSearchParams(window.location.search);
  if (!params.has("code") && !params.has("error")) return null;
  window.history.replaceState(
    window.history.state,
    "",
    window.location.pathname,
  );
  return params;
}

export function KrogerSettings() {
  const { ready, signedIn } = useAuth();
  const [status, setStatus] = useState<Status | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);
  const [zip, setZip] = useState("");
  const [stores, setStores] = useState<Store[] | null>(null);
  const [choice, setChoice] = useState("");

  function showError(err: unknown) {
    setNotice({
      kind: "error",
      text: err instanceof Error ? err.message : "Something went wrong.",
    });
  }

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      showError(err);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!ready || !signedIn) return;
    const redirect = takeRedirect();
    const code = redirect?.get("code");

    // Never let this initial read overwrite a newer result from connect.
    request<Status>("/status")
      .then((current) => setStatus((prev) => prev ?? current))
      .catch(showError);

    if (code) {
      void run(async () => {
        setNotice({ kind: "progress", text: "Connecting to Kroger…" });
        const next = await request<Status>("/connect", {
          method: "POST",
          body: JSON.stringify({ code, state: redirect?.get("state") }),
        });
        setStatus(next);
        setNotice({ kind: "success", text: "Kroger account connected." });
      });
    } else if (redirect) {
      showError(new Error("Kroger sign-in was cancelled or denied."));
    }
  }, [ready, signedIn]);

  function connect() {
    void run(async () => {
      const { url } = await request<{ url: string }>("/auth-url");
      window.location.assign(url);
    });
  }

  function disconnect() {
    if (!window.confirm("Disconnect your Kroger account from Thyme?")) return;
    void run(async () => {
      setStatus(await request<Status>("", { method: "DELETE" }));
      setNotice({ kind: "success", text: "Kroger account disconnected." });
    });
  }

  function findStores(event: FormEvent) {
    event.preventDefault();
    void run(async () => {
      setStores(null);
      const data = await request<{ stores: Store[] }>(
        `/stores?zip=${encodeURIComponent(zip)}`,
      );
      setStores(data.stores);
      setChoice(data.stores[0]?.location_id ?? "");
    });
  }

  function saveStore() {
    void run(async () => {
      const next = await request<Status>("/store", {
        method: "PUT",
        body: JSON.stringify({ location_id: choice }),
      });
      setStatus(next);
      setStores(null);
      setNotice({ kind: "success", text: "Store saved." });
    });
  }

  if (!ready || !signedIn) return null;

  return (
    <form className="settings-form" onSubmit={findStores}>
      <fieldset className="settings-fieldset">
        <legend>Kroger</legend>

        {status && !status.configured ? (
          <p className="field-hint">Kroger isn’t set up for this app yet.</p>
        ) : null}

        {status?.connected ? (
          <>
            <p className="settings-fieldset-lede">
              Your Kroger account is verified and connected for shopping.
            </p>
            <div className="settings-actions">
              <button type="button" disabled={busy} onClick={disconnect}>
                Disconnect
              </button>
            </div>
          </>
        ) : status?.configured ? (
          <>
            <p className="settings-fieldset-lede">
              Sign in to Kroger to verify your account, so Thyme can add
              items to your Kroger cart. Price checks work without it.
            </p>
            <div className="settings-actions">
              <button type="button" disabled={busy} onClick={connect}>
                Connect Kroger account
              </button>
            </div>
          </>
        ) : null}

        {status?.configured ? (
          <>
            <p className="settings-fieldset-lede">
              <strong>Your store:</strong>{" "}
              {status.store ? storeLabel(status.store) : "none selected"}
            </p>
            <p className="field-hint">
              Used for recipe price checks and for shopping.
            </p>
            <label>
              Find a store by ZIP code
              <input
                value={zip}
                onChange={(e) => setZip(e.target.value.trim())}
                inputMode="numeric"
                autoComplete="postal-code"
                pattern="[0-9]{5}"
                maxLength={5}
                title="5-digit ZIP code"
                placeholder="5-digit ZIP"
                required
              />
            </label>
            <div className="settings-actions">
              <button type="submit" disabled={busy}>
                Find stores
              </button>
            </div>
            {stores?.length === 0 ? (
              <p className="field-hint">
                No Kroger-family stores found within 25 miles.
              </p>
            ) : null}
            {stores?.length ? (
              <>
                <label>
                  Nearby stores
                  <select
                    value={choice}
                    onChange={(e) => setChoice(e.target.value)}
                  >
                    {stores.map((s) => (
                      <option key={s.location_id} value={s.location_id}>
                        {storeLabel(s)}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="settings-actions">
                  <button type="button" disabled={busy} onClick={saveStore}>
                    Use this store
                  </button>
                </div>
              </>
            ) : null}
          </>
        ) : null}

        {notice ? (
          <p
            className={`inline-notice kind-${notice.kind}`}
            role="status"
            aria-live="polite"
          >
            {notice.text}
          </p>
        ) : null}
      </fieldset>
    </form>
  );
}
