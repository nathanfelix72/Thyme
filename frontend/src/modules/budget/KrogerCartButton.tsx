// The week's "Add to Kroger cart": the shop module's order window, as it is, one order per 40 items.
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { notifyCartChanged } from "../cart/cartEvents";
import type { Recipe } from "../rag/types";
import { OrderDialog } from "../shop/OrderDialog";
import { shopRequest } from "../shop/orderApi";
import type { KrogerStatus } from "../shop/orderApi";
import "../shop/shop.css";
import { shortDate } from "../plan/planView.ts";
import { ORDER_SIZE, batchState, missingModel } from "./krogerOrder.ts";
import type { Batch, ModelSettings } from "./krogerOrder.ts";
import type { WeekOrder } from "./useWeekOrder.ts";
import "./krogerOrder.css";

function asRecipe(batch: Batch, order: WeekOrder): Recipe {
  const part = order.batches.length > 1 ? ` (${batch.n} of ${order.batches.length})` : "";
  const ingredients = batch.lines.map((l) => ({
    name: l.name, quantity: String(l.packages), unit: l.packages === 1 ? "package" : "packages", ingredient_id: null, category: null,
  }));
  return {
    recipe_id: batch.id, title: `Groceries, week of ${shortDate(order.week)}${part}`, source: "upload",
    raw_text: [...new Set(batch.lines.flatMap((l) => l.meals))].join("\n"), ingredient_keywords: batch.lines.map((l) => l.name), ingredients,
    ingredient_ids: [], allergens: [], needs_check: [], steps: [], difficulty: null, total_time_minutes: null, servings: null, cuisine: null,
    tags: [], source_url: null, source_doc: null,
  };
}

export function AddToKrogerCart({ order }: { order: WeekOrder }) {
  const [status, setStatus] = useState<KrogerStatus | null>(null);
  const [settings, setSettings] = useState<ModelSettings | null>(null);
  const [checked, setChecked] = useState(false);
  const [open, setOpen] = useState<Batch | null>(null);
  const [listed, setListed] = useState(false);
  const [blocked, setBlocked] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void Promise.all([
      shopRequest<KrogerStatus>("/api/shop/kroger/status").catch(() => null),
      apiFetch("/api/settings").then((r) => (r.ok ? r.json() : null)).catch(() => null),
    ]).then(([kroger, mine]) => {
      if (!live) return;
      setStatus(kroger);
      setSettings(mine as ModelSettings | null);
      setChecked(true);
    });
    return () => {
      live = false;
    };
  }, []);

  if (!checked) return null;
  if (status && (!status.connected || !status.store)) {
    return <Link className="budget-btn budget-btn--quiet kroger-order__connect" to="/kroger-settings">Connect Kroger to add to your cart</Link>;
  }
  // Checked after the connection: without a store there are no prices, so no list either.
  if (!order.batches.length) return null;
  const next = order.batches.find((b) => !batchState(order.runs[b.id], b.lines.length).done);

  const only = order.batches.length === 1 ? batchState(order.runs[order.batches[0].id], order.batches[0].lines.length) : null;

  function shop(batch: Batch) {
    const missing = missingModel(settings);
    if (missing && !order.runs[batch.id]) setBlocked(missing);
    else setOpen(batch);
  }

  return (
    <div className={`kroger-order${listed || blocked ? " is-open" : ""}`}>
      <button type="button" className="budget-btn" aria-expanded={order.batches.length > 1 ? listed : undefined}
        onClick={() => (order.batches.length > 1 ? setListed(!listed) : shop(order.batches[0]))}>
        Add to Kroger cart
      </button>
      {only && only.started ? <span className="kroger-order__state">{only.label}</span> : null}
      {blocked ? (
        <p className="kroger-order__notice" role="alert">
          Adding to your cart uses your Shopping agent model, and {blocked} has no API key saved. <Link to="/ai-settings">Open AI settings</Link>.
        </p>
      ) : null}
      {listed && order.batches.length > 1 ? (
        <>
          <ol className="kroger-order__batches">
            {order.batches.map((b) => {
              const state = batchState(order.runs[b.id], b.lines.length);
              return (
                <li key={b.id}>
                  <span><strong>Order {b.n}: items {b.from}–{b.from + b.lines.length - 1}</strong> {state.label}</span>
                  <button type="button" className={`budget-btn${b === next ? "" : " budget-btn--quiet"}`} onClick={() => shop(b)}>
                    {state.done ? "Review" : state.started ? "Continue" : "Shop these"}
                  </button>
                </li>
              );
            })}
          </ol>
          <p className="kroger-order__hint">Kroger orders take {ORDER_SIZE} items at a time, so the list is split. Each order remembers what's already in your cart.</p>
        </>
      ) : null}
      {open ? (
        <OrderDialog key={open.id} recipe={asRecipe(open, order)} ingredients={asRecipe(open, order).ingredients} servings={null}
          onClose={() => {
            setOpen(null);
            notifyCartChanged();
            order.reload();
          }} />
      ) : null}
    </div>
  );
}
