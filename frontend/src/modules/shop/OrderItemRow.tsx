import { useState } from "react";
import type { FormEvent } from "react";
import { money, shopRequest } from "./orderApi";
import type { ItemStatus, OrderItem, Product } from "./orderApi";

type Props = {
  runId: string;
  item: OrderItem;
  busy: boolean;
  /** Records a decision about exactly the version of the item on screen. */
  onAct: (item: OrderItem, action: string, body?: object) => void;
  onError: (err: unknown) => void;
};

const STATUS_LABEL: Record<ItemStatus, string> = {
  queued: "Waiting",
  searching: "Agent is shopping…",
  pending: "Needs your approval",
  approved: "Approved",
  skipped: "Skipped",
  adding: "Adding…",
  added: "Added to cart",
  unknown: "Check your Kroger cart",
};

const TOOL_LABEL: Record<string, string> = {
  search_products: "Searched",
  get_product_details: "Checked a product",
  get_recipe_context: "Read the recipe",
  get_user_preferences: "Read your preferences",
  propose_match: "Suggested a product",
  report_no_match: "Found no match",
  human_feedback: "You asked",
};

function ProductFacts({ product }: { product: Product }) {
  const facts = [
    product.size,
    money(product.price),
    product.unit_price,
    product.store_brand ? "Store brand" : product.brand,
    product.in_stock === false
      ? "Out of stock"
      : product.in_stock == null
        ? "Stock unknown"
        : "In stock",
  ].filter(Boolean);
  return (
    <div className="order-product">
      {product.image_url ? (
        <img
          src={product.image_url}
          alt=""
          loading="lazy"
          referrerPolicy="no-referrer"
        />
      ) : (
        <span className="order-product-blank" aria-hidden="true" />
      )}
      <div>
        <strong>{product.name}</strong>
        <p className="order-facts">{facts.join(" · ")}</p>
        {product.excluded_because ? (
          <p className="order-warning">
            Matches your excluded ingredient “{product.excluded_because}”.
          </p>
        ) : null}
      </div>
    </div>
  );
}

export function OrderItemRow({ runId, item, busy, onAct, onError }: Props) {
  const [term, setTerm] = useState("");
  const [found, setFound] = useState<Product[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [note, setNote] = useState("");

  const decidable = ["pending", "approved", "skipped"].includes(item.status);
  const choices = [...item.alternatives, ...(found ?? [])].filter(
    (p, idx, all) =>
      p.upc !== item.product?.upc &&
      all.findIndex((other) => other.upc === p.upc) === idx,
  );

  async function search(event: FormEvent) {
    event.preventDefault();
    setSearching(true);
    try {
      const data = await shopRequest<{ products: Product[] }>(
        `/api/shop/runs/${runId}/items/${item.pos}/search`,
        { term: term.trim() },
      );
      setFound(data.products);
    } catch (err) {
      onError(err);
    } finally {
      setSearching(false);
    }
  }

  function retry(event: FormEvent) {
    event.preventDefault();
    onAct(item, "retry", { note: note.trim() });
    setNote("");
    setFound(null);
  }

  return (
    <li className={`order-item is-${item.status}`}>
      <div className="order-item-head">
        <h3>{item.ingredient}</h3>
        <span className="order-status">{STATUS_LABEL[item.status]}</span>
      </div>

      {item.note ? <p className="order-warning">{item.note}</p> : null}
      {item.product ? <ProductFacts product={item.product} /> : null}
      {item.reason && !["queued", "searching"].includes(item.status) ? (
        <p className="order-reason">
          <span>Agent:</span> {item.reason}
        </p>
      ) : null}
      {item.status === "unknown" ? (
        <p className="order-warning">
          Kroger didn’t confirm this one. It may already be in your cart, so
          Thyme won’t send it again.
        </p>
      ) : null}

      {decidable ? (
        <>
          <div className="order-actions">
            {item.product ? (
              <label className="order-quantity">
                Quantity
                <select
                  value={item.quantity}
                  disabled={busy}
                  onChange={(e) =>
                    onAct(item, "change", {
                      upc: item.product?.upc,
                      quantity: Number(e.target.value),
                    })
                  }
                >
                  {Array.from({ length: 20 }, (_, i) => (
                    <option key={i + 1} value={i + 1}>
                      {i + 1}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
            {item.status === "pending" ? (
              <>
                {item.product ? (
                  <button
                    type="button"
                    className="order-primary"
                    disabled={busy}
                    onClick={() => onAct(item, "approve")}
                    aria-label={`Approve ${item.product.name} for ${item.ingredient}`}
                  >
                    Approve
                  </button>
                ) : null}
                <button
                  type="button"
                  className="drawer-action-btn"
                  disabled={busy}
                  onClick={() => onAct(item, "skip")}
                  aria-label={`Skip ${item.ingredient}`}
                >
                  Skip
                </button>
              </>
            ) : (
              <button
                type="button"
                className="drawer-action-btn"
                disabled={busy}
                onClick={() => onAct(item, "reopen")}
                aria-label={`Undo decision on ${item.ingredient}`}
              >
                Undo
              </button>
            )}
          </div>

          <details className="order-more">
            <summary>
              {item.product ? "Swap for something else" : "Choose a product"}
              {item.alternatives.length
                ? ` (${item.alternatives.length})`
                : ""}
            </summary>
            <ul className="order-choices">
              {choices.map((product) => (
                <li key={product.upc}>
                  <ProductFacts product={product} />
                  <button
                    type="button"
                    className="drawer-action-btn"
                    disabled={busy}
                    onClick={() =>
                      onAct(item, "change", { upc: product.upc, quantity: 1 })
                    }
                    aria-label={`Choose ${product.name}`}
                  >
                    Choose
                  </button>
                </li>
              ))}
            </ul>
            {found && found.length === 0 ? <p>No products found.</p> : null}
            <form className="order-inline" onSubmit={(e) => void search(e)}>
              <input
                value={term}
                onChange={(e) => setTerm(e.target.value)}
                minLength={3}
                maxLength={80}
                required
                placeholder="Search Kroger yourself"
                aria-label={`Search Kroger for ${item.ingredient}`}
              />
              <button className="drawer-action-btn" disabled={busy || searching}>
                {searching ? "Searching…" : "Search"}
              </button>
            </form>
          </details>

          <details className="order-more">
            <summary>Ask the agent to try again</summary>
            {item.retries_left > 0 ? (
              <form className="order-inline" onSubmit={retry}>
                <input
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  maxLength={300}
                  placeholder="Optional: organic, smaller, unsalted…"
                  aria-label={`Note to the agent about ${item.ingredient}`}
                />
                <button className="drawer-action-btn" disabled={busy}>
                  Try again ({item.retries_left} left)
                </button>
              </form>
            ) : (
              <p>The agent has no tries left. Choose a product instead.</p>
            )}
          </details>
        </>
      ) : null}

      {item.steps.length && item.status !== "searching" ? (
        <details className="order-more">
          <summary>What the agent did</summary>
          <ol className="order-steps">
            {item.steps.map((step, idx) => (
              <li key={idx}>
                {TOOL_LABEL[step.tool] ?? "Tried something else"}
                {step.error ? " (not accepted)" : ""}
                {step.detail ? `: ${step.detail}` : ""}
              </li>
            ))}
          </ol>
        </details>
      ) : null}
    </li>
  );
}
