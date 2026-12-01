import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { formatIngredientLine } from "../rag/helpers";
import type { Notice, Recipe } from "../rag/types";
import { OrderItemRow } from "./OrderItemRow";
import { ApiError, money, rememberRun, rememberedRun, shopRequest } from "./orderApi";
import type { AddResult, AllergyCheck, KrogerStatus, OrderItem, Run } from "./orderApi";

type Ingredient = Recipe["ingredients"][number];

type Props = {
  recipe: Recipe;
  /** Scaled amounts when the user scaled the recipe. */
  ingredients: Ingredient[];
  servings: number | null;
  onClose: () => void;
};

const POLL_MS = 1500;
const MAX_INGREDIENTS = 40;

/** Things most kitchens already have start unchecked. */
const STAPLE =
  /^((warm|cold|hot|boiling|ice) )?water\b|^((kosher|sea|table|fine) )*salt\b|^((ground|black|freshly|white) )*pepper\b(?! jack)|\b(olive|vegetable|canola) oil\b|\bcooking spray\b/i;

function isStaple(name: string): boolean {
  return STAPLE.test(name.trim());
}

function pickable(recipe: Recipe, ingredients: Ingredient[]): Ingredient[] {
  const rows = ingredients.length
    ? ingredients
    : recipe.ingredient_keywords.map((name) => ({
        name,
        quantity: null,
        unit: null,
        ingredient_id: null,
        category: null,
      }));
  return rows.filter((row) => row.name.trim());
}

export function OrderDialog({ recipe, ingredients, servings, onClose }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const seq = useRef(0);
  const acting = useRef(false);
  const [rows] = useState(() => pickable(recipe, ingredients));
  const [picked, setPicked] = useState<boolean[]>(() =>
    rows.map((row) => !isStaple(row.name)),
  );
  const [modality, setModality] = useState<Run["modality"]>("PICKUP");
  const [kroger, setKroger] = useState<KrogerStatus | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [allergy, setAllergy] = useState<AllergyCheck | null>(null);
  const runId = run?.id;

  const showError = useCallback((err: unknown) => {
    setNotice({
      kind: "error",
      text: err instanceof Error ? err.message : "Something went wrong.",
    });
  }, []);

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
  }, []);

  useEffect(() => {
    let live = true;
    async function load() {
      const saved = rememberedRun(recipe.recipe_id);
      const [status, previous, settings, check] = await Promise.all([
        shopRequest<KrogerStatus>("/api/shop/kroger/status"),
        saved
          ? shopRequest<Run>(`/api/shop/runs/${saved}`).catch((err: unknown) => {
              // Expired or not ours. Any other failure may be temporary.
              if (err instanceof ApiError && err.status === 404) {
                rememberRun(recipe.recipe_id, null);
                return null;
              }
              // Don't offer a fresh start: that could order everything twice.
              throw err;
            })
          : null,
        apiFetch("/api/settings").then((res) => (res.ok ? res.json() : null)),
        // Not optional: without it, allergens would stay checked.
        shopRequest<AllergyCheck>("/api/shop/runs/allergy-check", {
          ingredients: rows.slice(0, 500).map((row) => ({
            name: row.name.slice(0, 1000),
            ingredient_id: row.ingredient_id?.slice(0, 300) ?? null,
          })),
        }),
      ]);
      if (!live) return;
      setKroger(status);
      setRun(previous);
      setAllergy(check);
      const excluded: string[] = settings?.always_exclude_ingredients ?? [];
      setPicked((prev) =>
        prev.map(
          (on, idx) =>
            on &&
            !check.hits[idx]?.length &&
            !excluded.some((term) =>
              rows[idx].name.toLowerCase().includes(term.toLowerCase()),
            ),
        ),
      );
    }
    load()
      .catch((err: unknown) => {
        if (live) showError(err);
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [recipe.recipe_id, rows, showError]);

  /** Only the newest response may update the screen. */
  const refresh = useCallback(async (id: string) => {
    const mine = ++seq.current;
    const next = await shopRequest<Run>(`/api/shop/runs/${id}`);
    if (mine === seq.current) setRun(next);
  }, []);

  useEffect(() => {
    if (!runId || !run?.searching) return;
    const timer = window.setInterval(() => {
      if (!acting.current) refresh(runId).catch(showError);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [runId, run?.searching, refresh, showError]);

  async function perform(action: () => Promise<Run>) {
    if (acting.current) return;
    acting.current = true;
    const mine = ++seq.current;
    setBusy(true);
    setNotice(null);
    try {
      const next = await action();
      if (mine === seq.current) setRun(next);
    } catch (err) {
      showError(err);
      // Show the true state: it changed, or we can't tell what happened.
      if (runId) await refresh(runId).catch(() => undefined);
    } finally {
      acting.current = false;
      setBusy(false);
    }
  }

  function start() {
    void perform(async () => {
      const next = await shopRequest<Run>("/api/shop/runs", {
        title: recipe.title.slice(0, 300),
        servings: servings && servings <= 100 ? servings : null,
        ingredients: rows
          .filter((_, idx) => picked[idx])
          .map((row) => ({
            name: row.name.trim().slice(0, 200),
            quantity: row.quantity?.slice(0, 40) ?? null,
            unit: row.unit?.slice(0, 40) ?? null,
          })),
        all_ingredients: rows
          .slice(0, 100)
          .map((row) => formatIngredientLine(row).slice(0, 300)),
        steps: recipe.steps.slice(0, 100).map((step) => step.slice(0, 4000)),
        raw_text: recipe.raw_text.slice(0, 40000),
        modality,
      });
      rememberRun(recipe.recipe_id, next.id);
      return next;
    });
  }

  function act(item: OrderItem, action: string, body: object = {}) {
    if (!runId) return;
    void perform(() =>
      shopRequest<Run>(`/api/shop/runs/${runId}/items/${item.pos}/${action}`, {
        version: item.version,
        ...body,
      }),
    );
  }

  function addToCart() {
    if (!runId) return;
    void perform(async () => {
      const result = await shopRequest<AddResult>(
        `/api/shop/runs/${runId}/add`,
        {},
      );
      setNotice({
        kind: result.unknown || !result.added ? "error" : "success",
        text: result.message,
      });
      return result.run;
    });
  }

  function startOver() {
    const undecided = run?.items.some((i) =>
      ["pending", "approved", "queued", "searching"].includes(i.status),
    );
    if (
      undecided &&
      !window.confirm("Start over? Decisions you haven’t added will be lost.")
    ) {
      return;
    }
    seq.current += 1;
    rememberRun(recipe.recipe_id, null);
    setRun(null);
    setNotice(null);
  }

  const count = picked.filter(Boolean).length;
  const approved = run?.items.filter((i) => i.status === "approved").length ?? 0;
  const pending = run?.items.filter((i) => i.status === "pending").length ?? 0;
  const added = run?.items.some((i) =>
    ["added", "unknown"].includes(i.status),
  );
  const ready = kroger?.connected && kroger.store;

  return (
    <dialog
      ref={ref}
      className="order-dialog"
      aria-labelledby="order-title"
      onClose={onClose}
    >
      <header className="order-header">
        <div>
          <p className="eyebrow">Kroger order</p>
          <h2 id="order-title">{recipe.title}</h2>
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
        {loading ? <p>Loading…</p> : null}

        {!loading && kroger && !ready ? (
          <p className="order-warning">
            {kroger.connected
              ? "Choose a preferred store"
              : "Connect your Kroger account"}{" "}
            on your <Link to="/profile">Profile page</Link> first.
          </p>
        ) : null}

        {allergy?.allergies.length ? (
          <p className="order-warning">
            Allergies: {allergy.allergies.join(", ")}. Thyme checks product names
            only, so always read the ingredient label.
          </p>
        ) : null}

        {!loading && !run && ready ? (
          <>
            <p>
              Choose what to shop for at <strong>{kroger.store?.name}</strong>.
              An AI agent will find each item, and nothing is added until you
              approve it.
            </p>
            {!ingredients.length && rows.length ? (
              <p className="order-warning">
                This recipe has no amounts, so check quantities carefully.
              </p>
            ) : null}
            {!rows.length ? <p>This recipe has no ingredients listed.</p> : null}
            <ul className="order-picker">
              {rows.map((row, idx) => (
                <li key={idx}>
                  <label>
                    <input
                      type="checkbox"
                      checked={picked[idx]}
                      onChange={(e) =>
                        setPicked((prev) =>
                          prev.map((on, i) =>
                            i === idx ? e.target.checked : on,
                          ),
                        )
                      }
                    />
                    <span>
                      {formatIngredientLine(row)}
                      {allergy?.hits[idx]?.length ? (
                        <span className="order-warning">
                          {" "}
                          (may contain {allergy.hits[idx].join(", ")})
                        </span>
                      ) : null}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
            <label className="order-quantity">
              Get it by
              <select
                value={modality}
                onChange={(e) => setModality(e.target.value as Run["modality"])}
              >
                <option value="PICKUP">Pickup</option>
                <option value="DELIVERY">Delivery</option>
              </select>
            </label>
            {count > MAX_INGREDIENTS ? (
              <p className="order-warning">
                Choose at most {MAX_INGREDIENTS} ingredients.
              </p>
            ) : null}
          </>
        ) : null}

        {run ? (
          <>
            <p className="order-facts">
              {run.modality === "PICKUP" ? "Pickup" : "Delivery"}. Prices are
              for the Thyme store you had chosen when you started.
              Your Kroger cart uses the store set in your Kroger account, so
              make sure they match.
            </p>
            <ul className="order-items">
              {run.items.map((item) => (
                <OrderItemRow
                  key={item.pos}
                  runId={run.id}
                  item={item}
                  busy={busy}
                  onAct={act}
                  onError={showError}
                />
              ))}
            </ul>
          </>
        ) : null}
      </div>

      <footer className="order-footer">
        {notice ? (
          <p
            className={`inline-notice kind-${notice.kind}`}
            role="status"
            aria-live="polite"
          >
            {notice.text}
          </p>
        ) : null}
        {run ? (
          <>
            <p className="order-facts" aria-live="polite">
              {approved} approved · estimated {money(run.approved_total)}
              {pending ? ` · ${pending} still need your decision` : ""}
              {run.searching ? " · agent still shopping" : ""}
            </p>
            <div className="order-actions">
              <button
                type="button"
                className="order-primary"
                disabled={busy || approved === 0}
                onClick={addToCart}
              >
                {busy
                  ? "Working…"
                  : `Add ${approved} approved item${approved === 1 ? "" : "s"} to cart`}
              </button>
              {added ? (
                <a
                  className="drawer-action-btn"
                  href="https://www.kroger.com/cart"
                  target="_blank"
                  rel="noreferrer"
                >
                  Check out on Kroger
                </a>
              ) : null}
              <button
                type="button"
                className="text-btn"
                disabled={busy}
                onClick={startOver}
              >
                Start over
              </button>
            </div>
          </>
        ) : ready ? (
          <div className="order-actions">
            <button
              type="button"
              className="order-primary"
              disabled={busy || count === 0 || count > MAX_INGREDIENTS}
              onClick={start}
            >
              {busy
                ? "Starting…"
                : `Find ${count} ingredient${count === 1 ? "" : "s"}`}
            </button>
          </div>
        ) : null}
      </footer>
    </dialog>
  );
}
