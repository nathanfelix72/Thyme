import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import {
  money,
  perPound,
  priceLabel,
  type KrogerProduct,
  type SaleItem,
} from "./saleItem";
import { ShopDeal } from "./ShopDeal";
import "./shop.css";

type Store = { location_id: string; name: string; address: string };
// An offer printed on the ad's artwork, e.g. "$15 off when you spend $60".
type FlyerOffer = {
  headline: string;
  kind: "spend_save" | "buy_save" | "percent_off";
  spend: number | null;
  save: number | null;
  buy_count: number | null;
  percent: number | null;
  applies_to: string;
  fine_print: string;
  item_ids: number[];
};
type Ad = {
  merchant: string;
  valid_from: string;
  valid_to: string;
  complete: boolean;
  loading: boolean;
  store: Store | null;
  items: SaleItem[];
  // Kroger products per item id (best first), savings per item id.
  products: Record<string, KrogerProduct[]>;
  savings: Record<string, number>;
  products_loading: boolean;
  offers: FlyerOffer[];
  offers_loading: boolean;
};

const POLL_MS = 3000;

/** A load error; `store` when it's about the store setting (a 400). */
export type LoadError = { text: string; store: boolean };

function day(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function WeeklyAd() {
  const { ready, signedIn } = useAuth();
  const [ad, setAd] = useState<Ad | null>(null);
  const [error, setError] = useState<LoadError | null>(null);
  const [attempt, setAttempt] = useState(0); // bumped by "Try again"
  const [query, setQuery] = useState("");
  const [shopping, setShopping] = useState<SaleItem | null>(null);

  useEffect(() => {
    if (!ready || !signedIn) return;
    let stopped = false;
    let timer: number | undefined;

    // The first load returns the basic list at once. While deal details or
    // Kroger products are still being fetched, ask again every few seconds.
    async function load() {
      try {
        const res = await apiFetch("/api/shop/weekly-ad");
        const data = await res.json().catch(() => null);
        if (stopped) return;
        if (!res.ok) {
          setError({
            text:
              typeof data?.detail === "string"
                ? data.detail
                : "Could not load the weekly ad.",
            store: res.status === 400,
          });
          return;
        }
        const next = data as Ad;
        setAd(next);
        if (next.loading || next.products_loading || next.offers_loading) {
          timer = window.setTimeout(load, POLL_MS);
        }
      } catch {
        if (!stopped) {
          setError({ text: "Could not reach Thyme.", store: false });
        }
      }
    }

    setError(null);
    void load();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [ready, signedIn, attempt]);

  if (error) {
    return (
      <LoadErrorMessage error={error} onRetry={() => setAttempt((n) => n + 1)} />
    );
  }
  if (!ad) return <p className="ad-message">Loading this week’s ad…</p>;

  const detailed = ad.items.filter((i) => i.has_details).length;
  const term = query.trim().toLowerCase();
  const items = term
    ? ad.items.filter((i) =>
        `${i.name} ${i.brand} ${i.details}`.toLowerCase().includes(term),
      )
    : ad.items;
  // Bundle deals get their own box: the items sharing one fine print are
  // bought together. Everything else goes in the main grid.
  // An offer read from the ad's banners (like "buy 3, get 3 free") makes
  // a bundle of its items even when their fine print didn't say so.
  const offerOf = new Map<number, FlyerOffer>();
  for (const offer of ad.offers) {
    for (const id of offer.item_ids) offerOf.set(id, offer);
  }
  const inBundle = (i: SaleItem) => i.bundle || offerOf.has(i.id);
  const bundles = new Map<string, SaleItem[]>();
  for (const item of items.filter(inBundle)) {
    bundles.set(item.fine_print, [
      ...(bundles.get(item.fine_print) ?? []),
      item,
    ]);
  }
  const singles = items.filter((i) => !inBundle(i));
  const card = (item: SaleItem) => (
    <DealCard
      key={item.id}
      item={item}
      product={ad.products[String(item.id)]?.[0]}
      savings={ad.savings[String(item.id)]}
      detailsPending={ad.loading && !item.has_details}
      onShop={() => setShopping(item)}
    />
  );

  return (
    <div className="weekly-ad">
      <header className="ad-header">
        <div>
          <p className="ad-header__store">
            {ad.merchant} weekly ad{ad.store ? ` · ${ad.store.name}` : ""}
          </p>
          <p className="ad-header__dates">
            {day(ad.valid_from)} – {day(ad.valid_to)} · {ad.items.length} deals
          </p>
        </div>
        <label className="ad-search">
          <span className="visually-hidden">Search the ad</span>
          <input
            type="search"
            placeholder="Search the ad"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
      </header>

      {ad.loading ? (
        <p className="ad-status" role="status">
          Loading deal details… {detailed} of {ad.items.length}
        </p>
      ) : ad.products_loading ? (
        <p className="ad-status" role="status">
          Finding these products at Kroger…
        </p>
      ) : null}
      {term ? (
        <p className="ad-count">
          {items.length} of {ad.items.length} deals match “{query.trim()}”
        </p>
      ) : null}

      {[...bundles.entries()].map(([finePrint, members]) => {
        const offer = offerOf.get(members[0].id);
        return (
          <details className="ad-bundle" key={finePrint} open>
            <summary className="ad-bundle__header">
              <h2>
                {offer ? offerTitle(offer) : bundleTitle(finePrint)}
                <span className="ad-bundle__count">
                  {" "}
                  · {members.length} {members.length === 1 ? "deal" : "deals"}
                </span>
              </h2>
              <p>
                {offer
                  ? `${includesText(finePrint) ?? offer.applies_to}. Mix and match; the discount comes off at checkout when you buy them in one transaction.`
                  : ad.offers_loading
                    ? "Extra discount at checkout when you buy these together. Reading the amount from the printed ad…"
                    : "Extra discount at checkout when you buy these together in one transaction. The printed ad shows the amount."}
              </p>
            </summary>
            <div className="ad-grid">{members.map(card)}</div>
            <details className="ad-card__fine">
              <summary>Fine print</summary>
              <p>{finePrint}</p>
            </details>
          </details>
        );
      })}

      {bundles.size && singles.length ? (
        <h2 className="ad-section-title">All other deals</h2>
      ) : null}
      <div className="ad-grid">{singles.map(card)}</div>

      {shopping ? (
        <ShopDeal item={shopping} onClose={() => setShopping(null)} />
      ) : null}
    </div>
  );
}

/** The error, a link to fix the store when that's the problem, and a way
 * to try again (Flipp or Kroger may only be down for a moment). */
export function LoadErrorMessage({
  error,
  onRetry,
}: {
  error: LoadError;
  onRetry: () => void;
}) {
  return (
    <p className="ad-message" role="alert">
      {error.text}{" "}
      {error.store ? (
        <Link to="/kroger-settings">Kroger connection</Link>
      ) : (
        <button type="button" className="text-btn" onClick={onRetry}>
          Try again
        </button>
      )}
    </p>
  );
}

/** "baby diapers, wipes, training pants, food and snacks" from fine print
 * saying "Includes baby diapers, wipes, …". */
function includesText(finePrint: string): string | null {
  const includes = /includes ([^.]+)\./i.exec(finePrint);
  return includes ? includes[1] : null;
}

function bundleTitle(finePrint: string): string {
  const includes = includesText(finePrint);
  return includes ? `Bundle deal: ${includes}` : "Bundle deal";
}

/** "Save $15 when you spend $60", "Buy 3, get 3 free", "20% off". */
function offerTitle(offer: FlyerOffer): string {
  if (
    offer.kind === "spend_save" &&
    offer.save !== null &&
    offer.spend !== null
  ) {
    return `Save ${money(offer.save)} when you spend ${money(offer.spend)}`;
  }
  if (offer.kind === "percent_off" && offer.percent !== null) {
    return `${offer.percent}% off`;
  }
  return offer.headline.replace(/\s*(with card|[*^†])\.?\s*$/gi, "");
}

function DealCard({
  item,
  product,
  savings,
  detailsPending,
  onShop,
}: {
  item: SaleItem;
  product: KrogerProduct | undefined;
  savings: number | undefined;
  detailsPending: boolean;
  onShop: () => void;
}) {
  const image = product?.image_url ?? item.image_url;
  const price = priceLabel(item);
  const unit = perPound(item) ? "/lb" : "";
  const tags = [
    item.coupon ? "Digital coupon" : null,
    item.min_quantity ? `Buy ${item.min_quantity}+` : null,
    item.limit ? `Limit ${item.limit}` : null,
    item.may_have_conditions ? "May need to buy several" : null,
  ].filter((t): t is string => t !== null);

  return (
    <article className="ad-card">
      <div className="ad-card__media">
        {image ? <img src={image} alt="" loading="lazy" /> : null}
        {savings ? (
          <span className="ad-card__badge">
            Save {money(savings)}
            {unit}
          </span>
        ) : null}
      </div>

      <div className="ad-card__body">
        {detailsPending ? (
          <p className="ad-card__price ad-card__price--pending">
            Loading price…
          </p>
        ) : price ? (
          <p className="ad-card__price">
            {price}
            {unit && !price.includes("each") ? (
              <span className="ad-card__unit">{unit}</span>
            ) : null}
          </p>
        ) : (
          <p className="ad-card__price ad-card__price--deal">
            {item.deal || "See deal in store"}
          </p>
        )}
        {price && item.deal ? (
          <p className="ad-card__deal">{item.deal}</p>
        ) : null}

        <h3 className="ad-card__name">{item.name}</h3>
        {item.details ? (
          <p className="ad-card__details">{item.details}</p>
        ) : null}

        {tags.length ? (
          <ul className="ad-card__tags">
            {tags.map((tag) => (
              <li key={tag}>{tag}</li>
            ))}
          </ul>
        ) : null}

        {product ? (
          <p className="ad-card__kroger">
            {product.page_url ? (
              <a href={product.page_url} target="_blank" rel="noreferrer">
                {product.name}
              </a>
            ) : (
              product.name
            )}
            {product.size ? <span> · {product.size}</span> : null}
            {product.regular_price !== null ? (
              <span> · usually {money(product.regular_price)}</span>
            ) : null}
          </p>
        ) : null}

        {detailsPending ? null : (
          <button
            type="button"
            className={`ad-card__shop${product ? "" : " ad-card__shop--alone"}`}
            onClick={onShop}
          >
            Shop<span className="visually-hidden"> {item.name}</span>
          </button>
        )}

        {item.fine_print && !item.bundle ? (
          <details className="ad-card__fine">
            <summary>Fine print</summary>
            <p>{item.fine_print}</p>
          </details>
        ) : null}
      </div>
    </article>
  );
}
