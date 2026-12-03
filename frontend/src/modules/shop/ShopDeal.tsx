import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { notifyCartChanged } from "../cart/cartEvents";
import { apiFetch } from "../../lib/api";
import {
  money,
  priceLabel,
  type KrogerProduct,
  type SaleItem,
} from "./saleItem";

type Modality = "PICKUP" | "DELIVERY";
type Notice = { kind: "ok" | "error"; text: string; connect?: boolean };

async function errorText(res: Response, fallback: string): Promise<string> {
  const data = await res.json().catch(() => null);
  return typeof data?.detail === "string" ? data.detail : fallback;
}

/** Pick a product for one deal and add it to the Kroger cart. */
export function ShopDeal({
  item,
  onClose,
}: {
  item: SaleItem;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [products, setProducts] = useState<KrogerProduct[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState<string | null>(null);
  const [modality, setModality] = useState<Modality>("PICKUP");
  const [quantities, setQuantities] = useState<Record<string, number>>({});
  const [adding, setAdding] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const startQuantity = item.min_quantity ?? 1;

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

  useEffect(() => {
    let live = true;
    const params = searched ? `?q=${encodeURIComponent(searched)}` : "";
    apiFetch(`/api/shop/deals/${item.id}/products${params}`)
      .then(async (res) => {
        if (!res.ok)
          throw new Error(await errorText(res, "Could not search Kroger."));
        return (await res.json()) as { products: KrogerProduct[] };
      })
      .then((data) => {
        if (live) setProducts(data.products);
      })
      .catch((err: unknown) => {
        if (live)
          setLoadError(
            err instanceof Error ? err.message : "Could not search Kroger.",
          );
      });
    return () => {
      live = false;
    };
  }, [item.id, searched]);

  function search(e: React.FormEvent) {
    e.preventDefault();
    const term = query.trim();
    if (term.length < 3 || term === searched) return;
    setProducts(null);
    setLoadError(null);
    setSearched(term);
  }

  function showDeal() {
    setQuery("");
    setProducts(null);
    setLoadError(null);
    setSearched(null);
  }

  async function add(product: KrogerProduct) {
    // One request per click, never retried: a repeat could add it twice.
    if (adding) return;
    const quantity = quantities[product.upc] ?? startQuantity;
    setAdding(product.upc);
    setNotice(null);
    try {
      const res = await apiFetch("/api/shop/cart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ upc: product.upc, quantity, modality }),
      });
      if (!res.ok) {
        const text = await errorText(
          res,
          "Kroger didn’t add it. Nothing was added.",
        );
        setNotice({
          kind: "error",
          text,
          connect: res.status === 409 && /connect/i.test(text),
        });
        return;
      }
      const data = (await res.json()) as { added: number; message: string };
      setNotice({ kind: data.added ? "ok" : "error", text: data.message });
    } catch {
      setNotice({
        kind: "error",
        text: "The connection dropped. Check your Kroger cart before trying again.",
      });
    } finally {
      // Even a dropped connection may have added it, and the cart records that.
      notifyCartChanged();
      setAdding(null);
    }
  }

  const deal = priceLabel(item);

  return (
    <dialog
      ref={ref}
      className="order-dialog shop-deal"
      aria-labelledby="shop-deal-title"
      onClose={onClose}
    >
      <header className="order-header">
        <div>
          <p className="eyebrow">Shop this deal</p>
          <h2 id="shop-deal-title">{item.name}</h2>
          <p className="shop-deal__terms">
            {[deal, item.deal, item.details].filter(Boolean).join(" · ")}
          </p>
        </div>
        <button
          type="button"
          className="text-btn"
          onClick={() => ref.current?.close()}
        >
          Close
        </button>
      </header>

      <div className="order-body">
        <div className="shop-deal__controls">
          <form className="shop-deal__search" onSubmit={search} role="search">
            <label className="visually-hidden" htmlFor="shop-deal-q">
              Search Kroger
            </label>
            <input
              id="shop-deal-q"
              type="search"
              placeholder="Search for something else"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <button type="submit" className="text-btn">
              Search
            </button>
            {searched ? (
              <button type="button" className="text-btn" onClick={showDeal}>
                Back to the deal
              </button>
            ) : null}
          </form>
          <label className="shop-deal__modality">
            <span className="visually-hidden">Pickup or delivery</span>
            <select
              value={modality}
              onChange={(e) => setModality(e.target.value as Modality)}
            >
              <option value="PICKUP">Pickup</option>
              <option value="DELIVERY">Delivery</option>
            </select>
          </label>
        </div>

        {item.min_quantity && !searched ? (
          <p className="shop-deal__hint">
            The deal needs {item.min_quantity} or more
            {item.deal ? ` (${item.deal})` : ""}, so the quantity starts at{" "}
            {item.min_quantity}.
          </p>
        ) : null}

        {notice ? (
          <p
            className={`shop-deal__notice shop-deal__notice--${notice.kind}`}
            role={notice.kind === "error" ? "alert" : "status"}
          >
            {notice.text}{" "}
            {notice.connect ? (
              <Link to="/kroger-settings">Kroger Connection</Link>
            ) : null}
          </p>
        ) : null}

        {loadError ? (
          <p
            className="shop-deal__notice shop-deal__notice--error"
            role="alert"
          >
            {loadError}
          </p>
        ) : products === null ? (
          <p className="ad-status" role="status">
            Searching Kroger…
          </p>
        ) : products.length === 0 ? (
          <p className="ad-status">
            Kroger found nothing in stock. Try searching for something else.
          </p>
        ) : (
          <ul className="shop-deal__list">
            {products.map((product) => {
              const onSale =
                product.price !== null &&
                product.regular_price !== null &&
                product.price < product.regular_price;
              return (
                <li key={product.upc} className="shop-deal__product">
                  <div className="shop-deal__image">
                    {product.image_url ? (
                      <img src={product.image_url} alt="" loading="lazy" />
                    ) : null}
                  </div>
                  <div className="shop-deal__info">
                    <p className="shop-deal__name">
                      {product.page_url ? (
                        <a
                          href={product.page_url}
                          target="_blank"
                          rel="noreferrer"
                        >
                          {product.name}
                        </a>
                      ) : (
                        product.name
                      )}
                    </p>
                    <p className="shop-deal__price">
                      {product.size ? <span>{product.size} · </span> : null}
                      {product.price !== null
                        ? money(product.price)
                        : "Price at store"}
                      {onSale ? (
                        <span className="shop-deal__was">
                          {" "}
                          usually {money(product.regular_price as number)}
                        </span>
                      ) : null}
                    </p>
                  </div>
                  <div className="shop-deal__buy">
                    <label>
                      <span className="visually-hidden">
                        Quantity of {product.name}
                      </span>
                      <input
                        type="number"
                        min={1}
                        max={99}
                        value={quantities[product.upc] ?? startQuantity}
                        onChange={(e) =>
                          setQuantities((q) => ({
                            ...q,
                            [product.upc]: Math.min(
                              99,
                              Math.max(1, Number(e.target.value) || 1),
                            ),
                          }))
                        }
                      />
                    </label>
                    <button
                      type="button"
                      className="order-primary"
                      disabled={adding !== null}
                      onClick={() => void add(product)}
                    >
                      {adding === product.upc ? "Adding…" : "Add to cart"}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </dialog>
  );
}
