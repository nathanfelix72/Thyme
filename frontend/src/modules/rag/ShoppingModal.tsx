import { createPortal } from "react-dom";
import { useState } from "react";
import { apiFetch } from "../../lib/api";
import { notifyCartChanged } from "../cart/cartEvents";

type Match = {
  product_id?: string;
  description?: string;
  store_link: string;
  size?: string;
  promo_price?: number;
  regular_price?: number;
};

export function ShoppingModal({
  ingredientName,
  matches,
  onClose,
  busy,
  error,
}: {
  ingredientName: string;
  matches: Match[] | null;
  onClose: () => void;
  busy: boolean;
  error: string | null;
}) {
  const [adding, setAdding] = useState<string | null>(null);
  const [added, setAdded] = useState<Record<string, boolean>>({});
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  async function addToCart(match: Match) {
    const upc = match.product_id;
    if (!upc || adding) return;
    setAdding(upc);
    setNotice(null);
    try {
      const res = await apiFetch("/api/shop/cart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ upc, quantity: 1, modality: "PICKUP" }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Could not add this item to your cart.");
      setAdded((prev) => ({ ...prev, [upc]: true }));
      setNotice({ kind: "ok", text: data.message || "Added to your app cart." });
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not add this item to your cart.",
      });
    } finally {
      // A lost response can still mean the backend completed the add.
      notifyCartChanged();
      setAdding(null);
    }
  }

  const content = (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-content" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h3>Shop for {ingredientName}</h3>
          <button
            type="button"
            className="text-btn"
            onClick={onClose}
            disabled={busy}
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        {busy && <p className="assist-info">Checking prices…</p>}

        {error && <p className="assist-error">{error}</p>}
        {notice ? (
          <p className={notice.kind === "ok" ? "assist-info" : "assist-error"} role="status" aria-live="polite">
            {notice.text}
          </p>
        ) : null}

        {matches ? (
          <div className="shopping-options">
            {matches.length ? (
              <ul className="shopping-list">
                {matches.map((match) => (
                  <li key={match.product_id || match.description}>
                    <div className="shopping-option">
                      <div className="shopping-option-left">
                        <span className="shopping-option-name">
                          {match.description || "Kroger product"}
                        </span>
                      </div>
                      <div className="shopping-option-right">
                        {match.size && (
                          <span className="shopping-option-size">{match.size}</span>
                        )}
                        <span className="shopping-option-price">
                          {match.promo_price != null ? (
                            <>
                              <strong>${match.promo_price.toFixed(2)}</strong>
                              {match.regular_price && (
                                <span className="was-price">
                                  was ${match.regular_price.toFixed(2)}
                                </span>
                              )}
                            </>
                          ) : match.regular_price != null ? (
                            <strong>${match.regular_price.toFixed(2)}</strong>
                          ) : (
                            <em>price unavailable</em>
                          )}
                        </span>
                      </div>
                      <button
                        type="button"
                        className="drawer-action-btn"
                        disabled={!match.product_id || adding !== null || Boolean(added[match.product_id || ""])}
                        onClick={() => void addToCart(match)}
                      >
                        {adding === match.product_id
                          ? "Adding…"
                          : added[match.product_id || ""]
                            ? "Added"
                            : "Add to cart"}
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="assist-info">No Kroger match found for this item.</p>
            )}
          </div>
        ) : null}

        <div className="modal-actions">
          <button type="button" className="text-btn" onClick={onClose} disabled={busy}>
            Close
          </button>
        </div>
      </div>
    </div>
  );

  return createPortal(content, document.body);
}
