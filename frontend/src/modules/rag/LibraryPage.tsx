import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "./AuthGate";
import { AllergenTags } from "./AllergenTags";
import { errorDetail } from "./helpers";
import { KeywordBadges, normalizeIngredientLabel } from "./KeywordBadges";
import { useIngredientOptions } from "./IngredientTypeahead";
import { RecipeDrawer } from "./RecipeDrawer";
import { ConfirmModal } from "./ConfirmModal";
import { LetterTabs, useLetterTab } from "./LetterTabs";
import { RecipeImage } from "./RecipeImage";
import { RatingBadge } from "./RecipeMarks";
import { BookmarkButton } from "./BookmarkButton";
import { savedRecipes } from "./savedView";
import { ThymeLibraryTab } from "./ThymeLibraryTab";
import { useRecipeMarks } from "./useRecipeMarks";
import type { Notice, Recipe, RecipeSummary } from "./types";

type SourceFilter = "all" | "upload" | "web";
type SortMode = "default" | "rating";
type LibraryTab = "mine" | "thyme";

function TrashIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4 7h16M9 7V4h6v3m-8 0 1 13a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2l1-13" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function LibraryPage() {
  const { ready, signedIn, email } = useAuth();
  const [library, setLibrary] = useState<RecipeSummary[]>([]);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [selected, setSelected] = useState<Recipe | null>(null);
  const [loadingRecipe, setLoadingRecipe] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [loadingList, setLoadingList] = useState(false);
  const [query, setQuery] = useState("");
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("all");
  const marks = useRecipeMarks();
  const ingredientOptions = useIngredientOptions();
  const [pantryNames, setPantryNames] = useState<string[]>([]);
  const [sortMode, setSortMode] = useState<SortMode>("default");
  const [ratedFourPlus, setRatedFourPlus] = useState(false);
  // "See all in Library" on Explore arrives with ?saved=1.
  const [savedOnly, setSavedOnly] = useState(() => new URLSearchParams(window.location.search).get("saved") === "1");
  const [tab, setTab] = useState<LibraryTab>("mine");
  const [sharedList, setSharedList] = useState<RecipeSummary[]>([]);
  const [sharedLoaded, setSharedLoaded] = useState(false);
  const [selectedOwner, setSelectedOwner] = useState<"me" | "shared">("me");
  const [makingMine, setMakingMine] = useState(false);
  const [startInEdit, setStartInEdit] = useState(false);
  const [checkedIds, setCheckedIds] = useState<Set<string>>(() => new Set());
  const [confirmDelete, setConfirmDelete] = useState<{ ids: string[]; label: string } | null>(null);

  const loadLibrary = useCallback(async () => {
    setLoadingList(true);
    try {
      const res = await apiFetch("/api/recipes/list");
      if (res.status === 401) {
        throw new Error("Sign in required to use your recipe library.");
      }
      if (!res.ok) throw new Error(await res.text());
      const data = (await res.json()) as { recipes: RecipeSummary[] };
      setLibrary(data.recipes);
    } finally {
      setLoadingList(false);
    }
  }, []);

  useEffect(() => {
    if (!ready || !signedIn) return;
    loadLibrary().catch((err: Error) =>
      setNotice({ kind: "error", text: err.message }),
    );
    // The Thyme library is optional context: a failure here must not break My library.
    apiFetch("/api/recipes/shared")
      .then((res) => (res.ok ? res.json() : { recipes: [] }))
      .then((data: { recipes: RecipeSummary[] }) => setSharedList(data.recipes))
      .catch(() => setSharedList([]))
      .finally(() => setSharedLoaded(true));
  }, [loadLibrary, ready, signedIn]);

  useEffect(() => {
    if (!ready || !signedIn) return;
    let live = true;
    apiFetch("/api/pantry")
      .then((res) => (res.ok ? res.json() : { items: [] }))
      .then((data: { items?: { name: string; kind?: string | null }[] }) => {
        if (live) setPantryNames((data.items || []).filter((item) => item.kind !== "leftover").map((item) => item.name));
      })
      .catch(() => {
        if (live) setPantryNames([]);
      });
    return () => {
      live = false;
    };
  }, [ready, signedIn]);

  const pantryKeywords = useMemo(() => {
    const names = new Set(pantryNames.map(normalizeIngredientLabel));
    for (const option of ingredientOptions) {
      if (option.aliases.some((alias) => names.has(normalizeIngredientLabel(alias)))) {
        option.aliases.forEach((alias) => names.add(normalizeIngredientLabel(alias)));
      }
    }
    return [...names];
  }, [pantryNames, ingredientOptions]);

  // "My library" = my own recipes + Thyme-library recipes I rated 4+ (unless I
  // already made my own copy, which then stands in for the original).
  const combined = useMemo<RecipeSummary[]>(() => {
    const copied = new Set(library.map((r) => r.derived_from).filter(Boolean));
    const lovedShared = sharedList.filter(
      (r) => (marks.ratingOf(r.recipe_id, "shared") ?? 0) >= 4 && !copied.has(r.recipe_id),
    );
    return [
      ...library.map((r) => ({ ...r, recipe_owner: "me" as const })),
      ...lovedShared.map((r) => ({ ...r, recipe_owner: "shared" as const })),
    ];
  }, [library, sharedList, marks]);

  // Newest saved first, own and Thyme-library recipes alike.
  const saved = useMemo(() => savedRecipes(marks.saved, library, sharedList), [marks, library, sharedList]);

  const sourceScoped = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (savedOnly ? saved : combined).filter((r) => {
      if (sourceFilter !== "all" && r.source !== sourceFilter) return false;
      if (ratedFourPlus && (marks.ratingOf(r.recipe_id, r.recipe_owner ?? "me") ?? 0) < 4) return false;
      if (!q) return true;
      const hay = [
        r.title,
        r.cuisine || "",
        r.difficulty || "",
        r.source_doc || "",
        r.preview || "",
        ...(r.ingredient_keywords || []),
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [combined, saved, savedOnly, query, sourceFilter, ratedFourPlus, marks]);

  // Letters apply AFTER search, source and "Rated 4+"; sorting then orders within the letter.
  const letters = useLetterTab(sourceScoped, (r) => r.title);

  const filtered = useMemo(() => {
    const scoped = letters.visible;
    if (sortMode !== "rating") return scoped;
    // Highest first; unrated after rated; "not for me" last. Stable for ties.
    const weight = (id: string, owner: "me" | "shared") => {
      const rating = marks.ratingOf(id, owner);
      return rating === null ? 0.5 : rating === 0 ? -1 : rating;
    };
    return [...scoped].sort(
      (a, b) =>
        weight(b.recipe_id, b.recipe_owner ?? "me") - weight(a.recipe_id, a.recipe_owner ?? "me"),
    );
  }, [letters.visible, sortMode, marks]);

  const ownFiltered = filtered.filter((r) => r.recipe_owner !== "shared");
  const allFilteredSelected =
    ownFiltered.length > 0 && ownFiltered.every((r) => checkedIds.has(r.recipe_id));

  function toggleOne(recipeId: string) {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (next.has(recipeId)) next.delete(recipeId);
      else next.add(recipeId);
      return next;
    });
  }

  function toggleAllFiltered() {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (allFilteredSelected) {
        for (const r of ownFiltered) next.delete(r.recipe_id);
      } else {
        for (const r of ownFiltered) next.add(r.recipe_id);
      }
      return next;
    });
  }

  async function openRecipe(recipeId: string, owner: "me" | "shared" = "me") {
    setLoadingRecipe(true);
    setNotice({ kind: "progress", text: "Loading recipe…" });
    try {
      const res = await apiFetch(
        owner === "shared" ? `/api/recipes/shared/${recipeId}` : `/api/recipes/${recipeId}`,
      );
      const data = await res.json();
      if (!res.ok) throw new Error(errorDetail(data, "Could not load recipe"));
      setSelectedOwner(owner);
      setStartInEdit(false);
      setSelected(data as Recipe);
      setNotice(null);
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not load recipe",
      });
    } finally {
      setLoadingRecipe(false);
    }
  }

  function requestDelete(ids: string[], label: string) {
    if (!ids.length) return;
    setConfirmDelete({ ids, label });
  }

  async function deleteIds(ids: string[], label: string) {
    if (!ids.length) return;
    setConfirmDelete(null);
    setDeleting(true);
    setNotice({
      kind: "progress",
      text:
        ids.length === 1
          ? `Deleting “${label}”…`
          : `Deleting ${ids.length} recipes…`,
    });
    const failed: string[] = [];
    let ok = 0;
    for (const recipeId of ids) {
      try {
        const res = await apiFetch(`/api/recipes/${recipeId}`, {
          method: "DELETE",
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(errorDetail(data, "Delete failed"));
        ok += 1;
      } catch {
        failed.push(recipeId);
      }
    }
    setLibrary((prev) =>
      prev.filter((r) => !ids.includes(r.recipe_id) || failed.includes(r.recipe_id)),
    );
    setCheckedIds((prev) => {
      const next = new Set(prev);
      for (const id of ids) {
        if (!failed.includes(id)) next.delete(id);
      }
      return next;
    });
    if (
      selected &&
      ids.includes(selected.recipe_id) &&
      !failed.includes(selected.recipe_id)
    ) {
      setSelected(null);
    }
    if (failed.length && ok === 0) {
      setNotice({ kind: "error", text: "Delete failed." });
    } else if (failed.length) {
      setNotice({
        kind: "error",
        text: `Deleted ${ok}; ${failed.length} failed.`,
      });
    } else {
      setNotice({
        kind: "success",
        text: ok === 1 ? `Deleted “${label}”.` : `Deleted ${ok} recipes.`,
      });
    }
    setDeleting(false);
  }

  async function onMakeMine(recipe: Recipe) {
    setMakingMine(true);
    try {
      const res = await apiFetch(
        `/api/recipes/shared/${encodeURIComponent(recipe.recipe_id)}/make-my-own`,
        { method: "POST" },
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not copy that recipe"));
      await loadLibrary();
      setSelectedOwner("me");
      setStartInEdit(false);
      setSelected(data as Recipe);
      setTab("mine");
      setNotice({ kind: "success", text: "Added to your library." });
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Could not copy that recipe",
      });
    } finally {
      setMakingMine(false);
    }
  }

  function onDelete(recipeId: string, title: string) {
    requestDelete([recipeId], title);
  }

  function onBulkDelete() {
    const ids = [...checkedIds];
    const first = library.find((r) => r.recipe_id === ids[0]);
    requestDelete(ids, first?.title || "recipes");
  }

  const busy = loadingRecipe || deleting;
  const selectedCount = checkedIds.size;

  return (
    <AuthGate eyebrow="Library" title="Recipe box">
      <section className="page-panel library-page">
        <div className="page-header-row">
          <div>
            <p className="eyebrow">Library</p>
            <h1>Recipe box</h1>
            <p className="lede">
              {email ? `${email} · ` : ""}
              {combined.length} cards
              {filtered.length !== combined.length
                ? ` · ${filtered.length} in this drawer`
                : ""}
              {loadingList ? " · refreshing…" : ""}
            </p>
          </div>
          <div className="page-header-links">
            <Link to="/explore" className="text-btn">
              Explore
            </Link>
            <Link to="/upload" className="primary-link-btn">
              ＋ Add recipes
            </Link>
          </div>
        </div>

        {notice ? (
          <p
            className={`inline-notice kind-${notice.kind}`}
            role="status"
            aria-live="polite"
          >
            {notice.text}
          </p>
        ) : null}

        <div className="library-tabs" role="tablist" aria-label="Library">
          {(
            [
              ["mine", "My library"],
              ["thyme", "Thyme library"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={tab === value}
              className={tab === value ? "library-tab is-active" : "library-tab"}
              onClick={() => setTab(value)}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Kept mounted (just hidden) so the Thyme library remembers its own letter and filters. */}
        <div hidden={tab !== "thyme"}>
          <ThymeLibraryTab
            recipes={sharedList}
            loaded={sharedLoaded}
            busy={busy}
            pantryKeywords={pantryKeywords}
            onOpen={(id) => void openRecipe(id, "shared")}
          />
        </div>

        {tab === "thyme" ? null : combined.length === 0 && saved.length === 0 && !loadingList ? (
          <div className="stub-box empty-results">
            <p className="stub-label">Empty box</p>
            <p>
              No recipe cards yet.{" "}
              <Link to="/upload">Add recipes</Link> from files, links or pasted text, search with{" "}
              <Link to="/explore">Explore</Link>, or browse the{" "}
              <button type="button" className="text-btn" onClick={() => setTab("thyme")}>
                Thyme library
              </button>
              .
            </p>
          </div>
        ) : (
          <div className="recipe-box">
            <div className="recipe-box-lid">
              <div className="recipe-box-lid-label">
                <span>Thyme</span>
                <strong>Recipe Box</strong>
              </div>
              <input
                className="library-search recipe-box-search"
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Find a card…"
                aria-label="Search library"
              />
              <div
                className="recipe-box-source"
                role="group"
                aria-label="Source drawer"
              >
                {(
                  [
                    ["all", "All"],
                    ["upload", "Uploads"],
                    ["web", "Web"],
                  ] as const
                ).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={
                      sourceFilter === value
                        ? "recipe-box-source-btn is-active"
                        : "recipe-box-source-btn"
                    }
                    onClick={() => setSourceFilter(value)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <LetterTabs counts={letters.counts} value={letters.letter} onChange={letters.setLetter} />

            <div className="recipe-box-drawer" role="tabpanel">
              <div className="recipe-box-drawer-rail">
                <span className="recipe-box-drawer-tag">{letters.label}</span>
                <div className="library-rating-controls">
                  <label className="check-row">
                    Sort
                    <select
                      className="library-sort-select"
                      value={sortMode}
                      onChange={(e) => setSortMode(e.target.value as SortMode)}
                    >
                      <option value="default">Default</option>
                      <option value="rating">My rating</option>
                    </select>
                  </label>
                  <label className="check-row">
                    <input
                      type="checkbox"
                      checked={ratedFourPlus}
                      onChange={(e) => setRatedFourPlus(e.target.checked)}
                    />
                    Rated 4+
                  </label>
                  <button
                    type="button"
                    className={savedOnly ? "recipe-box-source-btn is-active" : "recipe-box-source-btn"}
                    aria-pressed={savedOnly}
                    onClick={() => setSavedOnly((on) => !on)}
                  >
                    Saved ({saved.length})
                  </button>
                </div>
                <div className="library-bulk-bar recipe-box-bulk">
                  <label className="check-row">
                    <input
                      type="checkbox"
                      checked={allFilteredSelected}
                      onChange={toggleAllFiltered}
                      disabled={filtered.length === 0 || busy}
                    />
                    Select drawer
                  </label>
                  <span>
                    {selectedCount
                      ? `${selectedCount} selected`
                      : `${filtered.length} card${filtered.length === 1 ? "" : "s"}`}
                  </span>
                  <button
                    type="button"
                    className="text-btn danger"
                    disabled={selectedCount === 0 || busy}
                    onClick={() => void onBulkDelete()}
                  >
                    {deleting
                      ? "Deleting…"
                      : `Delete selected (${selectedCount})`}
                  </button>
                </div>
              </div>

              {filtered.length === 0 ? (
                <div className="recipe-box-empty">
                  {savedOnly && saved.length === 0 ? (
                    <p>Tap the bookmark on any recipe to save it for later.</p>
                  ) : (
                    <>
                      <p>This drawer is empty.</p>
                      <p>Try another tab, clear search, or upload more cards.</p>
                    </>
                  )}
                </div>
              ) : (
                <ul className="recipe-card-deck">
                  {filtered.map((r, idx) => {
                    const isShared = r.recipe_owner === "shared";
                    const isChecked = !isShared && checkedIds.has(r.recipe_id);
                    return (
                      <li
                        key={r.recipe_id}
                        className={
                          isChecked
                            ? "index-card is-selected"
                            : "index-card"
                        }
                        style={{ animationDelay: `${Math.min(idx, 12) * 35}ms` }}
                      >
                        {isShared ? null : (
                          <label className="index-card-check">
                            <input
                              type="checkbox"
                              checked={isChecked}
                              disabled={busy}
                              onChange={() => toggleOne(r.recipe_id)}
                              aria-label={`Select ${r.title}`}
                            />
                          </label>
                        )}
                        <button
                          type="button"
                          className="index-card-body"
                          disabled={busy}
                          onClick={() => openRecipe(r.recipe_id, isShared ? "shared" : "me")}
                        >
                          <RecipeImage recipe={r} variant="thumb" />
                          <span className="index-card-text">
                          <strong>{r.title}</strong>
                          <span className="index-card-meta">
                            {isShared ? (
                              <span className="source-badge source-local">Thyme library</span>
                            ) : (
                              <span
                                className={`source-badge source-${r.source === "web" ? "web" : "local"}`}
                              >
                                {r.source}
                              </span>
                            )}
                            {r.difficulty ? ` · ${r.difficulty}` : ""}
                            {r.total_time_minutes != null
                              ? ` · ${r.total_time_minutes} min`
                              : ""}
                            {r.cuisine ? ` · ${r.cuisine}` : ""}
                          </span>
                          <RatingBadge rating={marks.ratingOf(r.recipe_id, isShared ? "shared" : "me")} />
                          <KeywordBadges
                            keywords={r.ingredient_keywords}
                            maxRows={2}
                            pantryKeywords={pantryKeywords}
                          />
                          <AllergenTags allergens={r.allergens} />
                          </span>
                        </button>
                        <BookmarkButton recipeId={r.recipe_id} owner={isShared ? "shared" : "me"} title={r.title} />
                        {isShared ? null : (
                          <button
                            type="button"
                            className="index-card-delete-icon"
                            aria-label={`Remove ${r.title} from library`}
                            title="Remove from library"
                            disabled={busy}
                            onClick={(e) => {
                              e.stopPropagation();
                              onDelete(r.recipe_id, r.title);
                            }}
                          >
                            <TrashIcon />
                          </button>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </div>
        )}
      </section>

      <RecipeDrawer
        recipe={selected}
        onClose={() => setSelected(null)}
        onDelete={selectedOwner === "me" ? onDelete : undefined}
        onRemoved={(recipeId) => setLibrary((prev) => prev.filter((r) => r.recipe_id !== recipeId))}
        deleting={deleting}
        persistEdits={selectedOwner === "me"}
        marksEnabled
        marksOwner={selectedOwner}
        readOnly={selectedOwner === "shared"}
        onMakeMine={(recipe) => void onMakeMine(recipe)}
        makingMine={makingMine}
        startInEdit={startInEdit}
        onUpdated={(next) => {
          setSelected(next);
          setLibrary((prev) =>
            prev.map((r) =>
              r.recipe_id === next.recipe_id
                ? {
                    ...r,
                    title: next.title,
                    difficulty: next.difficulty,
                    total_time_minutes: next.total_time_minutes,
                    cuisine: next.cuisine,
                    ingredient_keywords: next.ingredient_keywords,
                    preview: (next.raw_text || "")
                      .trim()
                      .replace(/\n/g, " ")
                      .slice(0, 160),
                    source_url: next.source_url,
                    source_doc: next.source_doc,
                    tags: next.tags,
                    dish_type: next.dish_type,
                    dish_type_user: next.dish_type_user,
                    image_url: next.image_url,
                    image_key: next.image_key,
                    image: next.image,
                    thumb: next.thumb,
                  }
                : r,
            ),
          );
        }}
      />

      {confirmDelete ? (
        <ConfirmModal
          title="Delete recipe"
          message={
            confirmDelete.ids.length === 1
              ? `Delete "${confirmDelete.label}" from your library? This cannot be undone.`
              : `Delete ${confirmDelete.ids.length} recipes from your library? This cannot be undone.`
          }
          confirmLabel="Delete"
          busyLabel="Deleting…"
          danger
          busy={deleting}
          onConfirm={() => void deleteIds(confirmDelete.ids, confirmDelete.label)}
          onCancel={() => setConfirmDelete(null)}
        />
      ) : null}
    </AuthGate>
  );
}
