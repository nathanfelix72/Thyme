import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "../rag/AuthGate";
import { notifyCartChanged } from "./cartEvents";
import "./cart.css";

type CartLine = {
  id: string;
  upc: string;
  name: string;
  brand: string;
  size: string;
  quantity: number;
  price: number | null;
  source: string;
  added_at: number;
  unknown: boolean;
};

type Cart = { items: CartLine[]; estimated_total: number };

function money(value: number): string {
  return `$${value.toFixed(2)}`;
}

async function request<T>(path: string, init: RequestInit, fallback: string): Promise<T> {
  const res = await apiFetch(path, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || fallback);
  return data as T;
}

export function CartPage() {
  const { ready, signedIn } = useAuth();
  const navigate = useNavigate();
  const [cart, setCart] = useState<Cart | null>(null);
  const [accessChecked, setAccessChecked] = useState(false);
  // What the person typed. Until they type, the box shows the estimate.
  const [typed, setTyped] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const show = useCallback((next: Cart) => {
    setCart(next);
    notifyCartChanged();
  }, []);

  // The sidebar link already blocks navigation here when Kroger isn't connected,
  // but that only intercepts clicks — going straight to /cart bypasses it.
  useEffect(() => {
    if (!ready || !signedIn) return;
    let cancelled = false;
    request<{ connected: boolean }>("/api/shop/kroger/status", {}, "Could not check your Kroger connection.")
      .then(async (status) => {
        if (cancelled) return;
        if (!status.connected) {
          navigate("/kroger-settings", { replace: true });
          return;
        }
        setAccessChecked(true);
        const next = await request<Cart>("/api/cart", {}, "Could not load your cart.");
        if (!cancelled) setCart(next);
      })
      .catch((err: Error) => {
        if (!cancelled) {
          setError(err.message);
          setAccessChecked(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [ready, signedIn, navigate]);

  async function run(work: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await work();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }

  function remove(line: CartLine) {
    void run(async () => {
      show(await request<Cart>(`/api/cart/items/${line.id}`, { method: "DELETE" }, "Could not remove it."));
    });
  }

  function confirmLine(line: CartLine) {
    void run(async () => {
      show(await request<Cart>(`/api/cart/items/${line.id}/confirm`, { method: "POST" }, "Could not update it."));
    });
  }

  function clearCart() {
    if (!window.confirm("Clear your cart? Nothing will be saved as an order.")) return;
    void run(async () => {
      show(await request<Cart>("/api/cart/clear", { method: "POST" }, "Could not clear your cart."));
      setTyped(null);
      setNotice("Cart cleared.");
    });
  }

  function markOrdered(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const entered = actual.trim();
    const total = entered === "" ? null : Number(entered);
    if (total !== null && (!Number.isFinite(total) || total < 0)) {
      setError("Enter the total you paid, like 42.17, or leave it blank to use the estimate.");
      return;
    }
    if (!window.confirm(`Mark this whole cart as ordered for ${money(total ?? cart?.estimated_total ?? 0)}?`)) return;
    void run(async () => {
      const order = await request<{
        actual_total: number;
        pantry_added: number;
        pantry_updated: number;
      }>(
        "/api/cart/ordered",
        { method: "POST", body: JSON.stringify({ actual_total: total }) },
        "Could not mark your cart as ordered.",
      );
      show({ items: [], estimated_total: 0 });
      setTyped(null);
      const stocked = [
        order.pantry_added ? `${order.pantry_added} added` : "",
        order.pantry_updated ? `${order.pantry_updated} updated` : "",
      ].filter(Boolean);
      setNotice(
        `Saved your order: ${money(order.actual_total)}.` +
          (stocked.length ? ` Pantry: ${stocked.join(", ")}.` : ""),
      );
    });
  }

  const items = cart?.items ?? [];
  const unpriced = items.some((line) => line.price === null);
  const actual = typed ?? (cart ? cart.estimated_total.toFixed(2) : "");

  const units = items.reduce((sum, line) => sum + line.quantity, 0);

  if (ready && signedIn && !accessChecked) return null;

  return (
    <AuthGate eyebrow="Cart" title="Your cart">
      <section className="page-panel cart-page">
        <div className="page-header-row">
          <div>
            <p className="eyebrow">Cart</p>
            <h1>Your cart</h1>
            <p className="lede">What you’ve added to your Kroger cart. After checkout, mark it as ordered.</p>
          </div>
          <a className="text-btn" href="https://www.kroger.com/cart" target="_blank" rel="noreferrer">
            Open Kroger cart →
          </a>
        </div>

        {error ? <p className="inline-notice kind-error" role="alert">{error}</p> : null}
        {notice ? <p className="inline-notice kind-success" role="status">{notice}</p> : null}

        {cart === null ? (
          <p className="lede">Loading…</p>
        ) : items.length === 0 ? (
          <div className="stub-box empty-results">
            <p className="stub-label">Your cart is empty</p>
            <p>Items you add to Kroger from Shop, a recipe or your plan show up here.</p>
          </div>
        ) : (
          <div className="cart-layout">
            <ul className="cart-list">
              {items.map((line) => (
                <li key={line.id} className={line.unknown ? "cart-line is-unknown" : "cart-line"}>
                  <div className="cart-line-main">
                    <strong>{[line.brand, line.name].filter(Boolean).join(" ")}</strong>
                    <span className="cart-line-meta">
                      <span className="cart-source">{line.source}</span>
                      {[line.size, `Qty ${line.quantity}`].filter(Boolean).join(" · ")}
                    </span>
                  </div>
                  <div className="cart-line-side">
                    <span className="cart-line-price">
                      {line.price === null ? "—" : money(line.price * line.quantity)}
                    </span>
                    {line.price !== null && line.quantity > 1 ? (
                      <span className="cart-line-each">{money(line.price)} each</span>
                    ) : null}
                  </div>
                  {line.unknown ? (
                    <div className="cart-flag">
                      <span>Kroger didn’t confirm this one. Check your Kroger cart.</span>
                      <button
                        type="button"
                        className="text-btn"
                        disabled={busy}
                        onClick={() => confirmLine(line)}
                      >
                        It’s there
                      </button>
                    </div>
                  ) : null}
                  <div className="cart-line-actions">
                    <button
                      type="button"
                      className="text-btn danger"
                      disabled={busy}
                      onClick={() => remove(line)}
                      aria-label={`Remove ${line.name}`}
                    >
                      Remove
                    </button>
                  </div>
                </li>
              ))}
            </ul>

            <form className="cart-summary" onSubmit={markOrdered}>
              <h2>Summary</h2>
              <div className="cart-summary-row">
                <span>
                  {units} item{units === 1 ? "" : "s"}
                </span>
                <span>{money(cart.estimated_total)}</span>
              </div>
              {unpriced ? (
                <p className="cart-summary-note">Items without a price aren’t in the estimate.</p>
              ) : null}
              <label>
                Actual total paid
                <span className="cart-money">
                  <input
                    type="number"
                    inputMode="decimal"
                    min="0"
                    step="0.01"
                    value={actual}
                    onChange={(event) => setTyped(event.target.value)}
                  />
                </span>
              </label>
              <p className="cart-summary-note">
                Starts at the estimate. Change it to what Kroger charged, with tax and any
                substitutions.
              </p>
              <p className="cart-summary-note">
                Marking it ordered also adds these items to your <Link to="/pantry">pantry</Link>.
              </p>
              <button type="submit" className="primary-link-btn cart-ordered-btn" disabled={busy}>
                {busy ? "Saving…" : "Mark as ordered"}
              </button>
              <button type="button" className="text-btn danger cart-clear" disabled={busy} onClick={clearCart}>
                Clear cart
              </button>
            </form>
          </div>
        )}
      </section>
    </AuthGate>
  );
}
