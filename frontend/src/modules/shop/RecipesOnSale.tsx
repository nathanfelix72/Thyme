import { useEffect, useState } from "react";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { RecipeDrawer } from "../rag/RecipeDrawer";
import type { Recipe } from "../rag/types";
import { OrderDialog } from "./OrderDialog";
import { LoadErrorMessage, type LoadError } from "./WeeklyAd";
import {
  money,
  priceLabel,
  type KrogerProduct,
  type SaleItem,
} from "./saleItem";
import "./shop.css";

type Match = {
  item: SaleItem;
  status: "pending" | "matched" | "unmatched" | "failed";
  ingredients: string[];
  search_term: string;
  terms: Record<string, string>;
};
type SaleLine = {
  ingredient: string;
  item_ids: number[];
  terms: string[];
  savings: number | null;
  // The first deal as it applies to this line: one ad item can name two
  // products ("Jif Peanut Butter or Orville Redenbacher's Popcorn").
  deal_name: string;
  image_url: string | null;
};
type RecipeOnSale = {
  recipe_id: string;
  title: string;
  ingredient_count: number;
  deal_count: number;
  savings: number;
  on_sale: SaleLine[];
};
type Matches = {
  merchant: string;
  status: "no_recipes" | "waiting_for_ad" | "matching" | "done";
  error: string | null;
  matches: Match[];
  recipes: RecipeOnSale[];
  products: Record<string, KrogerProduct[]>;
  products_loading: boolean;
};

const POLL_MS = 3000;
/** Recipes saving at least this much get a card; the rest are listed. */
const CARD_SAVINGS = 3;

export function RecipesOnSale() {
  const { ready, signedIn } = useAuth();
  const [data, setData] = useState<Matches | null>(null);
  const [error, setError] = useState<LoadError | null>(null);
  const [attempt, setAttempt] = useState(0); // bumped by "Try again"
  // A recipe that wouldn't open: a note, not a page-wide error.
  const [openError, setOpenError] = useState<string | null>(null);
  const [open, setOpen] = useState<{ recipe: Recipe; order: boolean } | null>(
    null,
  );
  const [opening, setOpening] = useState<string | null>(null);

  useEffect(() => {
    if (!ready || !signedIn) return;
    let stopped = false;
    let timer: number | undefined;
    // Matching runs in the background: ask again while it is still going.
    async function load() {
      try {
        const res = await apiFetch("/api/shop/sale-matches");
        const body = await res.json().catch(() => null);
        if (stopped) return;
        if (!res.ok) {
          setError({
            text:
              typeof body?.detail === "string"
                ? body.detail
                : "Could not match this week's ad.",
            store: res.status === 400,
          });
          return;
        }
        const next = body as Matches;
        setData(next);
        if (
          next.status === "matching" ||
          next.status === "waiting_for_ad" ||
          next.products_loading
        ) {
          timer = window.setTimeout(load, POLL_MS);
        }
      } catch {
        if (!stopped) setError({ text: "Could not reach Thyme.", store: false });
      }
    }
    setError(null);
    void load();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [ready, signedIn, attempt]);

  async function openRecipe(recipeId: string, order: boolean) {
    setOpening(recipeId);
    setOpenError(null);
    try {
      const res = await apiFetch(`/api/recipes/${recipeId}`);
      if (!res.ok) throw new Error("Could not load that recipe.");
      setOpen({ recipe: (await res.json()) as Recipe, order });
    } catch {
      setOpenError("Could not open that recipe. Try again.");
    } finally {
      setOpening(null);
    }
  }

  if (error) {
    return (
      <LoadErrorMessage error={error} onRetry={() => setAttempt((n) => n + 1)} />
    );
  }
  if (!data) return <p className="ad-message">Loading…</p>;
  if (data.status === "no_recipes") {
    return (
      <p className="ad-message">
        Add some recipes first, so there is something to match the ad to.
      </p>
    );
  }
  if (data.status === "waiting_for_ad") {
    return (
      <p className="ad-message">
        Waiting for this week's ad to finish loading…
      </p>
    );
  }

  const items = new Map(data.matches.map((m) => [m.item.id, m.item]));
  const best = data.recipes.filter((r) => r.savings >= CARD_SAVINGS);
  const rest = data.recipes.filter((r) => r.savings < CARD_SAVINGS);
  const checked = data.matches.filter(
    (m) => m.status === "matched" || m.status === "unmatched",
  ).length;

  return (
    <div className="weekly-ad">
      <header className="ad-header">
        <div>
          <p className="ad-header__store">Recipes on sale · {data.merchant}</p>
          <p className="ad-header__dates">
            Savings are estimates: one of each sale ingredient, Kroger's usual
            price minus the ad price.
          </p>
        </div>
      </header>

      {data.status === "matching" ? (
        <p className="ad-status" role="status">
          Checking the ad against your recipes… {checked} of{" "}
          {data.matches.length}
        </p>
      ) : data.products_loading ? (
        <p className="ad-status" role="status">
          Finding the products at Kroger…
        </p>
      ) : null}
      {data.error ? (
        <p className="ad-status" role="alert">
          {data.error}
        </p>
      ) : null}
      {openError ? (
        <p className="ad-status" role="alert">
          {openError}
        </p>
      ) : null}

      {best.length ? (
        <ul className="sale-recipes">
          {best.map((r) => (
            <li key={r.recipe_id} className="sale-recipe">
              <div className="sale-recipe__head">
                <h3>{r.title}</h3>
                <span className="ad-card__badge sale-recipe__badge">
                  Save about {money(r.savings)}
                </span>
              </div>
              <p className="sale-recipe__meta">
                {r.on_sale.length} of {r.ingredient_count} ingredients on sale
              </p>
              <ul className="sale-recipe__lines">
                {r.on_sale.map((line) => {
                  const item = line.item_ids
                    .map((id) => items.get(id))
                    .find(Boolean);
                  const image =
                    line.image_url ??
                    (item && data.products[String(item.id)]?.[0]?.image_url) ??
                    item?.image_url;
                  return (
                    <li key={line.ingredient}>
                      <span className="sale-recipe__thumb">
                        {image ? (
                          <img src={image} alt="" loading="lazy" />
                        ) : null}
                      </span>
                      <span>
                        <strong>{line.ingredient}</strong>
                        {item ? (
                          <span className="sale-recipe__deal">
                            {" "}
                            ·{" "}
                            {[line.deal_name || item.name, priceLabel(item)]
                              .filter(Boolean)
                              .join(" ")}
                          </span>
                        ) : null}
                      </span>
                      {line.savings ? (
                        <span className="sale-recipe__save">
                          −{money(line.savings)}
                        </span>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
              <div className="sale-recipe__actions">
                <button
                  type="button"
                  className="text-btn"
                  disabled={opening !== null}
                  onClick={() => void openRecipe(r.recipe_id, false)}
                >
                  Open recipe
                </button>
                <button
                  type="button"
                  className="ad-card__shop"
                  disabled={opening !== null}
                  onClick={() => void openRecipe(r.recipe_id, true)}
                >
                  {opening === r.recipe_id
                    ? "Opening…"
                    : "Order Ingredients"}
                </button>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="ad-message">
          No recipe saves {money(CARD_SAVINGS)} or more this week.
        </p>
      )}

      {rest.length ? (
        <details className="sale-rest">
          <summary>Recipes saving less ({rest.length})</summary>
          <ul>
            {rest.map((r) => (
              <li key={r.recipe_id}>
                <button
                  type="button"
                  className="sale-rest__link"
                  disabled={opening !== null}
                  onClick={() => void openRecipe(r.recipe_id, false)}
                >
                  <span className="sale-rest__amount">
                    {r.savings > 0 ? money(r.savings) : "—"}
                  </span>{" "}
                  {r.title}
                  <span className="sale-rest__lines">
                    {" "}
                    — {r.on_sale.map((l) => l.ingredient).join(", ")}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {open && !open.order ? (
        <RecipeDrawer recipe={open.recipe} onClose={() => setOpen(null)} />
      ) : null}
      {open?.order ? (
        <OrderDialog
          key={open.recipe.recipe_id}
          recipe={open.recipe}
          ingredients={open.recipe.ingredients}
          servings={open.recipe.servings}
          onClose={() => setOpen(null)}
        />
      ) : null}
    </div>
  );
}
