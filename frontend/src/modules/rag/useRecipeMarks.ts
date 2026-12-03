import { useCallback, useEffect, useSyncExternalStore } from "react";
import { apiFetch } from "../../lib/api";
import { errorDetail } from "./helpers";
import { savedRefs } from "./savedView";
import { showToast } from "./toast";

/** A user's private mark on one recipe (rating / made-it history / notes). */
export type RecipeMark = {
  recipe_id: string;
  recipe_owner: "me" | "shared";
  rating: number | null; // null = unrated, 0 = not for me
  made_count: number;
  last_made_at: string | null;
  notes: string;
  saved?: boolean; // "Save for later"
  saved_at?: string | null;
};

// Module-level cache so cards, filters and the drawer all see the same marks.
let marks: Record<string, RecipeMark> = {};
let loaded = false;
let loading: Promise<void> | null = null;
const listeners = new Set<() => void>();

const refOf = (owner: string, id: string) => `${owner}#${id}`;

function emit() {
  marks = { ...marks };
  listeners.forEach((l) => l());
}

async function loadMarks(force = false): Promise<void> {
  if (loaded && !force) return;
  if (loading) return loading;
  loading = (async () => {
    try {
      const res = await apiFetch("/api/recipes/marks");
      if (!res.ok) return;
      const data = (await res.json()) as { marks: RecipeMark[] };
      marks = Object.fromEntries(data.marks.map((m) => [refOf(m.recipe_owner, m.recipe_id), m]));
      loaded = true;
      emit();
    } finally {
      loading = null;
    }
  })();
  return loading;
}

async function send(path: string, method: "PUT" | "POST", body?: unknown): Promise<RecipeMark> {
  const res = await apiFetch(`/api/recipes/marks/${path}`, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(errorDetail(data, "Could not save"));
  const mark = data as RecipeMark;
  marks[refOf(mark.recipe_owner, mark.recipe_id)] = mark;
  emit();
  return mark;
}

export function useRecipeMarks() {
  const snapshot = useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => marks,
  );
  useEffect(() => {
    void loadMarks();
  }, []);

  const get = useCallback(
    (recipeId: string, owner: "me" | "shared" = "me") => snapshot[refOf(owner, recipeId)] ?? null,
    [snapshot],
  );
  const base = (id: string, owner: "me" | "shared") => `${owner}/${encodeURIComponent(id)}`;

  return {
    get,
    ratingOf: (id: string, owner: "me" | "shared" = "me") => get(id, owner)?.rating ?? null,
    isSaved: (id: string, owner: "me" | "shared" = "me") => Boolean(get(id, owner)?.saved),
    saved: savedRefs(snapshot),
    setSaved: (id: string, saved: boolean, owner: "me" | "shared" = "me") => send(`${base(id, owner)}/saved`, "PUT", { saved }),
    setRating: async (id: string, rating: number | null, owner: "me" | "shared" = "me") => {
      const mark = (await send(`${base(id, owner)}/rating`, "PUT", { rating })) as RecipeMark & { removed_from_saved?: boolean };
      if (mark.removed_from_saved) {
        showToast("Removed from Saved since you rated it", () => void send(`${base(id, owner)}/saved`, "PUT", { saved: true }));
      }
      return mark;
    },
    setNotes: (id: string, notes: string, owner: "me" | "shared" = "me") =>
      send(`${base(id, owner)}/notes`, "PUT", { notes }),
    madeIt: (id: string, owner: "me" | "shared" = "me") =>
      send(`${base(id, owner)}/made-it`, "POST"),
    undoMadeIt: (id: string, owner: "me" | "shared" = "me") =>
      send(`${base(id, owner)}/made-it/undo`, "POST"),
  };
}
