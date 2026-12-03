import { useState } from "react";
import { Link } from "react-router-dom";
import { RecipeImage } from "../rag/RecipeImage";
import { SHOWN_ITEMS, money, neededFor, sharesIngredients, unavailableNote } from "./budgetView";
import type { PlanBudget } from "./budgetView";
import { AddToKrogerCart } from "./KrogerCartButton";
import { useWeekOrder } from "./useWeekOrder.ts";
import { orderLines } from "./krogerOrder.ts";

export type WeekEvent = {
  date: string; meal_name: string; recipe_id: string | null; matched_by: "event" | "title" | null;
  cost: number | null; marginal_cost: number | null; on_sale: boolean; batch?: "double" | null; extra?: "lunch" | "dinner";
};
export type Spent = {
  week_start: string; spent: number; in_cart: number; in_cart_items: number; budget: number | null; left: number | null;
  orders: { id: string; ordered_on: string; item_count: number; estimated_total: number; actual_total: number }[];
};

function day(value: string) {
  const [y, m, d] = value.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
}

export function MealsCard({ events, total, connected, message }: { events: WeekEvent[]; total: number | null; connected: boolean; message: string | null }) {
  const rows = [...events].sort((a, b) => a.date.localeCompare(b.date) || (a.extra === "lunch" ? -1 : 1));
  return (
    <section className="budget-card" aria-labelledby="budget-meals-title">
      <div className="budget-card__head">
        <h2 id="budget-meals-title">Meals this week</h2>
        <Link to="/plan">Open Plan →</Link>
      </div>
      {!connected ? <p className="budget-muted">{message}</p> : rows.length === 0 ? (
        <p className="budget-muted">No meals planned this week. <Link to="/plan">Plan my week</Link></p>
      ) : (
        <>
          <ul className="budget-rows">
            {rows.map((event, i) => (
              <li key={`${event.date}-${i}`} className="budget-meal">
                <span className="budget-meal__day">{day(event.date).split(",")[0]}</span>
                <span className="budget-meal__pic" aria-hidden="true"><RecipeImage recipe={{ title: event.meal_name }} variant="thumb" /></span>
                <span className="budget-meal__name">
                  <strong>{event.meal_name}</strong>
                  {event.on_sale ? <span className="budget-badge sale">On sale</span> : null}
                  {event.extra === "lunch" ? <span className="budget-sub">Lunch</span> : null}
                  {event.batch === "double" ? <span className="budget-sub">Double batch: covers a second dinner</span> : null}
                  {event.matched_by === "title" ? <span className="budget-sub">Matched by name</span> : null}
                  {!event.recipe_id ? <span className="budget-sub">Not priced</span> : null}
                </span>
                <span className="budget-price">{event.cost != null ? money(event.cost) : "—"}</span>
              </li>
            ))}
          </ul>
          <p className="budget-total"><span>Total</span><span>{total != null ? money(total) : "—"}</span></p>
          {sharesIngredients(rows.map((r) => r.cost), total) ? <p className="budget-muted">Less than the meals added up: shared ingredients are bought once.</p> : null}
        </>
      )}
    </section>
  );
}

export function OrdersCard({ spent }: { spent: Spent }) {
  return (
    <section className="budget-card" aria-labelledby="budget-orders-title">
      <div className="budget-card__head">
        <h2 id="budget-orders-title">Orders</h2>
        <Link to="/cart">Open cart →</Link>
      </div>
      {spent.orders.length === 0 ? <p className="budget-muted">No orders this week.</p> : (
        <ul className="budget-rows">
          {spent.orders.map((order) => (
            <li key={order.id} className="budget-line">
              <span>
                {day(order.ordered_on)} · {order.item_count} item{order.item_count === 1 ? "" : "s"}
                {order.actual_total !== order.estimated_total ? <span className="budget-sub">Estimated {money(order.estimated_total)}</span> : null}
              </span>
              <span className="budget-price">{money(order.actual_total)}</span>
            </li>
          ))}
        </ul>
      )}
      {spent.in_cart_items > 0 ? (
        <p className="budget-muted">In your cart, not ordered yet · {spent.in_cart_items} item{spent.in_cart_items === 1 ? "" : "s"} · about {money(spent.in_cart)}</p>
      ) : null}
      <p className="budget-footnote">Spent is what you paid for carts marked as ordered. Bank syncing is coming later.</p>
    </section>
  );
}

export function ShoppingListCard({ budget, events, expanded, week, draft }: {
  budget: PlanBudget | null; events: WeekEvent[]; expanded: boolean; week: string;
  /** The grocery estimate of this week's unconfirmed plan, if there is one. */
  draft: PlanBudget | null;
}) {
  const [all, setAll] = useState(expanded);
  const ok = budget?.status === "ok";
  const grocery = ok ? budget.grocery : [];
  const shown = all ? grocery : grocery.slice(0, SHOWN_ITEMS);
  const lines = orderLines(budget, draft);
  const order = useWeekOrder(lines, week);
  const fromDraft = lines.filter((l) => l.draft).length;
  const mark = (name: string) => order.marks.get(name.trim().toLowerCase());
  return (
    <section className="budget-card" id="grocery-list" aria-labelledby="budget-list-title">
      <div className="budget-card__head">
        <h2 id="budget-list-title">Shopping list</h2>
        {lines.length ? <strong>{lines.length} item{lines.length === 1 ? "" : "s"}{ok ? ` · ${money(budget.estimated_total ?? 0)} estimated` : ""}</strong> : null}
        <AddToKrogerCart order={order} />
      </div>
      {fromDraft ? <p className="budget-muted">The cart order also includes {fromDraft} item{fromDraft === 1 ? "" : "s"} from your draft plan.</p> : null}
      {ok && budget.store_name ? <p className="budget-muted">{budget.store_name}</p> : null}
      {!ok ? <p className="budget-muted">{unavailableNote(budget) ?? "Nothing to show yet."}</p>
        : grocery.length === 0 ? <p className="budget-muted">Nothing to buy for this week.</p> : (
          <ul className="budget-rows">
            {shown.map((line) => (
              <li key={line.ingredient_id} className="budget-line">
                <span>
                  {line.name}
                  {line.on_sale ? <span className="budget-badge sale">Sale</span> : null}
                  {mark(line.name) === "added" ? <span className="budget-badge">in cart</span> : mark(line.name) === "skipped" ? <span className="budget-badge is-skipped">skipped</span> : null}
                  {line.multiplier && line.multiplier > 1 ? <span className="budget-badge added" title="A double batch buys a second package">×{line.multiplier}</span> : null}
                  <span className="budget-sub">{neededFor(line.meals, events)}</span>
                </span>
                <span className="budget-price">
                  {money(line.price)}
                  {line.on_sale && line.regular_price ? <span className="budget-sub">was {money(line.regular_price)}</span> : null}
                </span>
              </li>
            ))}
          </ul>
        )}
      {grocery.length > SHOWN_ITEMS ? (
        <button type="button" className="budget-link" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `See all ${grocery.length} priced items`}
        </button>
      ) : null}
      {ok && budget.in_pantry.length ? (
        <details className="budget-more">
          <summary>Already in your pantry ({budget.in_pantry.length})</summary>
          <p className="budget-muted">Pantry items aren't counted in the total.</p>
          <ul className="budget-rows">
            {budget.in_pantry.map((item) => (
              <li key={item.name} className="budget-line"><span>{item.name}<span className="budget-sub">{neededFor(item.meals, events)}</span></span></li>
            ))}
          </ul>
        </details>
      ) : null}
      {ok && budget.unpriced.length ? (
        <details className="budget-more">
          <summary>Couldn't price ({budget.unpriced.length})</summary>
          <ul className="budget-rows">
            {budget.unpriced.map((item, i) => (
              <li key={`${item.name}-${i}`} className="budget-line"><span>{item.name}<span className="budget-sub">{item.reason}{item.meal ? ` · for ${item.meal}` : ""}</span></span></li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}
