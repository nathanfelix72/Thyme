import { useEffect, useState, type ComponentProps } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { ShoppingList } from "../shop/ChooseRecipes";
import { listLine, listCard } from "./planView.ts";
import type { Debate, Review } from "./planView.ts";

// The shop planner's own list component; its Debate type isn't exported, so take it from the component.
type ListDebate = ComponentProps<typeof ShoppingList>["debate"];

/** "Shopping list ready": the count and cost, the list itself in a side panel, and the Kroger cart (her order flow). */
export function ShoppingCard({ debate, review, start }: { debate: Debate; review: Review | null; start: string }) {
  const [open, setOpen] = useState(false);
  const [kroger, setKroger] = useState<"unknown" | "ready" | "missing">("unknown");
  const card = listCard(debate, review);

  useEffect(() => {
    let live = true;
    void apiFetch("/api/shop/kroger/status")
      .then((r) => r.json())
      .then((s: { connected?: boolean; store?: unknown }) => {
        if (live) setKroger(s.connected && s.store ? "ready" : "missing");
      })
      .catch(() => live && setKroger("missing"));
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  if (!debate.groceries.length) return null;
  return (
    <section className="plan-list-card" aria-label="Shopping list">
      <div>
        <h3>Shopping list ready</h3>
        <p>{listLine(card)}</p>
      </div>
      <div className="plan-list-card__actions">
        <button type="button" className="plan-btn plan-btn--quiet" onClick={() => setOpen(true)}>See the list</button>
        {kroger === "missing" ? (
          <Link className="plan-link" to="/kroger-settings">Connect Kroger in Profile to order</Link>
        ) : (
          <button type="button" className="plan-btn" onClick={() => setOpen(true)}>Add to Kroger cart</button>
        )}
      </div>
      {open ? (
        <div className="plan-drawer" role="dialog" aria-modal="true" aria-label="Shopping list">
          <button type="button" className="plan-drawer__scrim" aria-label="Close the shopping list" onClick={() => setOpen(false)} />
          <div className="plan-drawer__panel">
            <button type="button" className="plan-btn plan-btn--quiet plan-drawer__close" onClick={() => setOpen(false)}>Close</button>
            <ShoppingList debate={debate as unknown as ListDebate} start={start} />
          </div>
        </div>
      ) : null}
    </section>
  );
}
