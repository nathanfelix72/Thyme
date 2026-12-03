// The state of a week's Kroger orders: the batches, each one's run, and what's already in the cart.
import { useEffect, useState } from "react";
import { apiFetch } from "../../lib/api";
import { rememberedRun, shopRequest } from "../shop/orderApi";
import type { Run } from "../shop/orderApi";
import { batchesFor, cartMarks } from "./krogerOrder.ts";
import type { OrderLine } from "./krogerOrder.ts";

/** Each order's state and what's in the cart, reread after the order window closes. */
export function useWeekOrder(lines: OrderLine[], week: string) {
  const batches = batchesFor(lines, week);
  const ids = batches.map((b) => b.id).join(",");
  const [runs, setRuns] = useState<Record<string, Run | null>>({});
  const [cart, setCart] = useState<string[]>([]);

  const [version, setVersion] = useState(0);

  useEffect(() => {
    let live = true;
    const wanted = ids.split(",").filter(Boolean);
    void Promise.all(wanted.map(async (id) => {
      const runId = rememberedRun(id);
      return runId ? await shopRequest<Run>(`/api/shop/runs/${runId}`).catch(() => null) : null;
    })).then((found) => {
      if (live) setRuns(Object.fromEntries(wanted.map((id, i) => [id, found[i]])));
    });
    void apiFetch("/api/cart")
      .then((res) => (res.ok ? res.json() : null))
      .then((cartBody: { items?: { ingredient?: string | null }[] } | null) => {
        if (live) setCart((cartBody?.items ?? []).flatMap((i) => (i.ingredient ? [i.ingredient] : [])));
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [ids, version]);

  /** Reread the runs and the cart (after the order window closes). */
  const reload = () => setVersion((v) => v + 1);

  return { week, batches, runs, marks: cartMarks(batches, runs, cart), reload };
}

export type WeekOrder = ReturnType<typeof useWeekOrder>;
