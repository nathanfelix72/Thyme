import { MadeItModal } from "./MadeItModal";
import { createPortal } from "react-dom";
import { ShoppingModal } from "./ShoppingModal";
import { AddToPantryModal } from "./AddToPantryModal";
import { ConfirmModal } from "./ConfirmModal";
import { AllergenTags } from "./AllergenTags";
import { AllergenIconRow, findTextAllergens } from "./AllergenIcons";
import { RecipeMarksPanel } from "./RecipeMarks";
import { LeftoversPrompt } from "./LeftoversPrompt";
import { BookmarkButton } from "./BookmarkButton";
import { useRecipeMarks } from "./useRecipeMarks";
import { RecipeHero } from "./RecipePhoto";
import { IllustrationPicker } from "./IllustrationPicker";
import { useEffect, useMemo, useState } from "react";
import { apiFetch } from "../../lib/api";
import { OrderDialog } from "../shop/OrderDialog";
import {
  downloadRecipeText,
  errorDetail,
  formatIngredientLine,
  recipePlainText,
} from "./helpers";
import { RecipeIngredientSelect } from "./RecipeIngredientSelect";
import { useIngredientOptions } from "./IngredientTypeahead";
import { LibrarySourceNote } from "./LibrarySourceNote";
import { PrepStylesEditor } from "./PrepStylesEditor";
import { RecipeComments } from "../comments/RecipeComments";
import { hasComments } from "../comments/commentRules";
import type { PrepDraft } from "./PrepStylesEditor";
import { draftFromPlanning, planningPayload } from "./prepStyles";
import { scaleFactor, scaleIngredient } from "./scaling";
import { ServingsScaler } from "./ServingsScaler";
import { useHousehold } from "./useHousehold";
import { RecipeCostLine } from "../budget/RecipeCostLine";
import type { Recipe, RecipeIngredient, RecipeIngredientAlternative } from "./types";

type PriceMatch = {
  product_id: string | null;
  description: string | null;
  size: string | null;
  regular_price: number | null;
  promo_price: number | null;
  store_link: string;
};

type IngredientDraft = {
  name: string;
  ingredient_id: string | null;
  quantity: string;
  unit: string;
  alternate_quantity: string;
  alternate_unit: string;
  preparation: string;
  alternatives: RecipeIngredientAlternative[];
};

type EditDraft = {
  title: string;
  difficulty: "" | "easy" | "medium" | "hard";
  total_time_minutes: string;
  servings: string;
  cuisine: string;
  tags: string;
  ingredients: IngredientDraft[];
  steps: string[];
  raw_text: string;
  prep: PrepDraft;
};

const RECIPE_UNITS: Record<string, string> = {
  cup: "cup", cups: "cup", c: "cup",
  tbsp: "tbsp", tablespoon: "tbsp", tablespoons: "tbsp", tbsps: "tbsp",
  tsp: "tsp", teaspoon: "tsp", teaspoons: "tsp", tsps: "tsp",
  oz: "oz", ounce: "oz", ounces: "oz",
  lb: "lb", lbs: "lb", pound: "lb", pounds: "lb",
  g: "g", gram: "g", grams: "g", kg: "kg", ml: "ml", liter: "liter", liters: "liter",
  clove: "clove", cloves: "clove", pinch: "pinch", pinches: "pinch",
  packet: "packet", packets: "packet", can: "can", cans: "can", bag: "bag", bags: "bag",
  box: "box", boxes: "box", jar: "jar", jars: "jar", stick: "stick", sticks: "stick",
  bunch: "bunch", bunches: "bunch", head: "head", heads: "head", package: "package",
  packages: "package", container: "container", containers: "container", slice: "slice", slices: "slice",
};

function normalizeAlternative(alt: RecipeIngredientAlternative): RecipeIngredientAlternative {
  const raw = alt.name.trim().replace(/^\s*[-*•]\s+/, "");
  const amountMatch = raw.match(/^(\d+\s+\d+\/\d+|\d+\/\d+|\d+(?:\.\d+)?|[¼½¾⅓⅔⅛⅜⅝⅞])(?:\s*(?:-|–|to)\s*(?:\d+\s+\d+\/\d+|\d+\/\d+|\d+(?:\.\d+)?|[¼½¾⅓⅔⅛⅜⅝⅞]))?/i);
  if (!amountMatch) return { ...alt, name: raw };

  const quantity = amountMatch[0].trim();
  let name = raw.slice(amountMatch[0].length).trim();
  const unitMatch = name.match(/^([a-z]+)\.?\s*/i);
  const canonicalUnit = unitMatch ? RECIPE_UNITS[unitMatch[1].toLowerCase()] : undefined;
  if (unitMatch && canonicalUnit) name = name.slice(unitMatch[0].length).trim();

  return {
    ...alt,
    name: name || raw,
    quantity: alt.quantity || quantity,
    unit: alt.unit || canonicalUnit || null,
  };
}

function sourceIngredientLines(rawText: string): string[] {
  const lines = rawText.split(/\r?\n/);
  const heading = lines.findIndex((line) => /^\s*ingredients\s*:?\s*$/i.test(line));
  if (heading < 0) return [];
  const result: string[] = [];
  for (const line of lines.slice(heading + 1)) {
    if (/^\s*(instructions?|directions?|steps?|method|preparation)\s*:?\s*$/i.test(line)) break;
    const cleaned = line.replace(/^\s*(?:[-*•]|\d+[.)])\s*/, "").trim();
    if (cleaned) result.push(cleaned);
  }
  return result;
}

function ingredientIdentity(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim().replace(/\s+/g, " ");
}

function recipeIngredientsForEdit(recipe: Recipe): RecipeIngredient[] {
  const sourceByIdentity = new Map<string, RecipeIngredientAlternative>();
  for (const line of sourceIngredientLines(recipe.raw_text || "")) {
    const parsed = normalizeAlternative({ name: line, quantity: null, unit: null, ingredient_id: null });
    const identity = ingredientIdentity(parsed.name);
    if (identity) sourceByIdentity.set(identity, parsed);
  }

  const mainIdentities = new Set(recipe.ingredients.map((ingredient) => ingredientIdentity(ingredient.name)));
  const promoted: RecipeIngredient[] = [];
  const ingredients = recipe.ingredients.map((ingredient) => {
    const alternatives: RecipeIngredientAlternative[] = [];
    for (const rawAlternative of ingredient.alternatives || []) {
      const alternative = normalizeAlternative(rawAlternative);
      const identity = ingredientIdentity(alternative.name);
      const sourceLine = sourceByIdentity.get(identity);
      if (sourceLine && !mainIdentities.has(identity)) {
        promoted.push({
          name: alternative.name,
          quantity: alternative.quantity || sourceLine.quantity,
          unit: alternative.unit || sourceLine.unit,
          alternate_quantity: null,
          alternate_unit: null,
          preparation: alternative.preparation || null,
          alternatives: [],
          ingredient_id: alternative.ingredient_id,
          category: null,
        });
        mainIdentities.add(identity);
      } else {
        alternatives.push(alternative);
      }
    }
    return { ...ingredient, alternatives };
  });
  return [...ingredients, ...promoted];
}

type Props = {
  recipe: Recipe | null;
  onClose: () => void;
  onDelete?: (recipeId: string, title: string) => void;
  /** Called after the library pill removes this recipe (self-contained; doesn't close the drawer). */
  onRemoved?: (recipeId: string) => void;
  onSave?: (recipe: Recipe) => void;
  onUpdated?: (recipe: Recipe) => void;
  /** Persist edits via PUT + reindex (library recipes). */
  persistEdits?: boolean;
  deleting?: boolean;
  saving?: boolean;
  saved?: boolean;
  /** Show rating / made-it / private notes (saved library recipes only). */
  marksEnabled?: boolean;
  /** Whose recipe the marks belong to ("shared" = Thyme library). */
  marksOwner?: "me" | "shared";
  /** Thyme-library recipe: no edit button; offer onMakeMine instead. */
  readOnly?: boolean;
  onMakeMine?: (recipe: Recipe) => void;
  makingMine?: boolean;
  /** Open straight into the editor (e.g. right after "Make it my own"). */
  startInEdit?: boolean;
  /** Allow unsaved import drafts to keep ingredients that still need catalog matching. */
  allowUnresolvedDraft?: boolean;
  /** Explain that edits are staged for import, not saved to the library yet. */
  draftOnly?: boolean;
};

function EditIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4 20h4L19 9l-4-4L4 16v4Z" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
      <path d="m13 7 4 4" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function CopyIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="9" y="9" width="12" height="12" rx="2" stroke="currentColor" strokeWidth="1.8" />
      <path d="M6 15H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v1" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4 12.5 9 17.5 20 6.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function DownloadIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 3v12m0 0 5-5m-5 5-5-5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M4 21h16" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  );
}

function TrashIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4 7h16M9 7V4h6v3m-8 0 1 13a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2l1-13" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function ingredientLines(recipe: Recipe): string[] {
  if (recipe.ingredients.length > 0) {
    return recipe.ingredients.map(formatIngredientLine);
  }
  return (recipe.ingredient_keywords || []).filter(Boolean);
}

function toDraft(recipe: Recipe): EditDraft {
  return {
    title: recipe.title || "",
    difficulty: recipe.difficulty || "",
    total_time_minutes:
      recipe.total_time_minutes != null ? String(recipe.total_time_minutes) : "",
    servings: recipe.servings != null ? String(recipe.servings) : "",
    cuisine: recipe.cuisine || "",
    tags: (recipe.tags || []).join(", "),
    ingredients:
      recipe.ingredients.length > 0
        ? recipeIngredientsForEdit(recipe).map((ing) => ({
            name: ing.name || "",
            ingredient_id: ing.ingredient_id || null,
            quantity: ing.quantity || "",
            unit: ing.unit || "",
            alternate_quantity: ing.alternate_quantity || "",
            alternate_unit: ing.alternate_unit || "",
            preparation: ing.preparation || "",
            alternatives: (ing.alternatives || []).map(normalizeAlternative),
          }))
        : (recipe.ingredient_keywords || []).map((name) => ({
            name,
            ingredient_id: null,
            quantity: "",
            unit: "",
            alternate_quantity: "",
            alternate_unit: "",
            preparation: "",
            alternatives: [],
          })),
    steps: recipe.steps.length > 0 ? [...recipe.steps] : [""],
    raw_text: recipe.raw_text || "",
    prep: draftFromPlanning(recipe.planning),
  };
}

/** Tags that say which meals a recipe is for (Choose recipes reads them). */
const MEAL_TAGS = ["breakfast", "lunch", "dinner", "side", "dessert", "snack"];

function splitTags(raw: string): string[] {
  return raw
    .split(/[,;\n]+/)
    .map((t) => t.trim())
    .filter(Boolean);
}

function parseOptionalInt(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  if (!Number.isFinite(n)) return null;
  return Math.round(n);
}

export function RecipeDrawer({
  recipe,
  onClose,
  onDelete,
  onRemoved,
  onSave,
  onUpdated,
  persistEdits,
  deleting = false,
  saving = false,
  saved = false,
  marksEnabled = false,
  marksOwner = "me",
  readOnly = false,
  onMakeMine,
  makingMine = false,
  startInEdit = false,
  allowUnresolvedDraft = false,
  draftOnly = false,
}: Props) {
  const canPersist = persistEdits ?? Boolean(onDelete);
  const ingredientOptions = useIngredientOptions();
  const allergensById = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const option of ingredientOptions) map.set(option.id, option.allergens);
    return map;
  }, [ingredientOptions]);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [ingredientChoice, setIngredientChoice] = useState<Record<number, number>>({});
  const [measurementChoice, setMeasurementChoice] = useState<Record<number, boolean>>({});
  const [sourceOpen, setSourceOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<EditDraft | null>(null);
  const [editBusy, setEditBusy] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const [priceLookup, setPriceLookup] = useState<
    Record<number, { busy: boolean; error: string | null; matches: PriceMatch[] | null }>
  >({});
  const [ordering, setOrdering] = useState(false);
  const [madeItModalOpen, setMadeItModalOpen] = useState(false);
  const [madeItBusy, setMadeItBusy] = useState(false);
  const [askLeftovers, setAskLeftovers] = useState(false);
  const [shoppingModalIdx, setShoppingModalIdx] = useState<number | null>(null);
  const [pantryItems, setPantryItems] = useState<{ id: string; name: string; kind?: string | null }[]>([]);
  const [addingToPantry, setAddingToPantry] = useState<Record<number, boolean>>({});
  const [pantryModalIdx, setPantryModalIdx] = useState<number | null>(null);
  const [removingFromPantry, setRemovingFromPantry] = useState<Record<number, boolean>>({});
  const [removePantryIdx, setRemovePantryIdx] = useState<number | null>(null);
  const marks = useRecipeMarks();
  // The library pill removes the recipe itself (so it works the same everywhere) without
  // closing the drawer — track the removal locally rather than waiting on the caller's props.
  const [removeConfirmOpen, setRemoveConfirmOpen] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const [removedLocally, setRemovedLocally] = useState(false);

  useEffect(() => {
    setChecked({});
    setIngredientChoice({});
    setMeasurementChoice({});
    setSourceOpen(false);
    setCopied(false);
    setEditing(Boolean(startInEdit && recipe && !readOnly));
    setDraft(recipe ? toDraft(recipe) : null);
    setEditBusy(false);
    setEditError(null);
    setPriceLookup({});
    setOrdering(false);
    setMadeItModalOpen(false);
    setShoppingModalIdx(null);
    setPantryModalIdx(null);
    setRemovePantryIdx(null);
    setAskLeftovers(false);
    setRemoveConfirmOpen(false);
    setRemoving(false);
    setRemoveError(null);
    setRemovedLocally(false);
  }, [recipe?.recipe_id, recipe?.servings, recipe?.updated_at]);

  useEffect(() => {
    if (!recipe) return;
    const current = recipe;
    function onKey(e: KeyboardEvent) {
      // The order popup handles its own Escape.
      if (e.key === "Escape" && !ordering) {
        if (editing) {
          setEditing(false);
          setDraft(toDraft(current));
          setEditError(null);
        } else {
          onClose();
        }
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [recipe, onClose, editing, ordering]);

  useEffect(() => {
    apiFetch("/api/pantry")
      .then(async (response) => {
        if (!response.ok) return;
        const data = await response.json();
        setPantryItems(((data.items || []) as { id: string; name: string; kind?: string | null }[]).filter((item) => item.kind !== "leftover"));
      })
      .catch(() => {
        // Pantry loading is optional
      });
  }, []);

  const lines = useMemo(
    () => (recipe ? ingredientLines(recipe) : []),
    [recipe],
  );

  // Household scaling: display only. Starts at the household's size for recipes whose servings count people.
  const household = useHousehold();
  const baseServings = recipe?.servings ?? null;
  const servingsArePeople = recipe?.servings_are_people !== false;
  const defaultServings = baseServings && servingsArePeople && household ? household : baseServings;
  const [servingsTarget, setServingsTarget] = useState<number | null>(null);
  useEffect(() => { setServingsTarget(defaultServings); }, [recipe?.recipe_id, defaultServings]);
  const servingsFactor = scaleFactor(servingsTarget ?? defaultServings, baseServings);
  const scaledIngredients = useMemo(
    () => (recipe ? recipe.ingredients.map((ing) => scaleIngredient(ing, servingsFactor)) : []),
    [recipe, servingsFactor],
  );

  if (!recipe || !draft) return null;
  const active = recipe;
  const editDraft = draft;
  // readOnly means "a Thyme-library recipe I haven't made my own" across every caller —
  // so its inverse reliably means the recipe already lives in my personal library.
  const inLibrary = !readOnly && !removedLocally;

  async function onCopy() {
    try {
      await navigator.clipboard.writeText(recipePlainText(active));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  }

  async function checkPrice(idx: number, ingredientId: string) {
    setPriceLookup((prev) => ({
      ...prev,
      [idx]: { busy: true, error: null, matches: null },
    }));
    try {
      const res = await apiFetch(`/api/ingredients/${ingredientId}/price`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Price check failed"));
      setPriceLookup((prev) => ({
        ...prev,
        [idx]: { busy: false, error: null, matches: data.matches || [] },
      }));
    } catch (err) {
      setPriceLookup((prev) => ({
        ...prev,
        [idx]: {
          busy: false,
          error: err instanceof Error ? err.message : "Price check failed",
          matches: null,
        },
      }));
    }
  }

  function isInPantry(ingredientName?: string): boolean {
    if (!ingredientName) return false;
    return pantryItems.some((item) => item.name.toLowerCase() === ingredientName.toLowerCase());
  }

  function pantryItemFor(ingredientName?: string) {
    if (!ingredientName) return undefined;
    return pantryItems.find((item) => item.name.toLowerCase() === ingredientName.toLowerCase());
  }

  function openAddToPantryModal(idx: number) {
    setPantryModalIdx(idx);
  }

  async function confirmAddToPantry(ingredientName: string, quantity: string | null) {
    setAddingToPantry((prev) => ({ ...prev, [pantryModalIdx!]: true }));
    try {
      const response = await apiFetch("/api/pantry", {
        method: "POST",
        body: JSON.stringify({ name: ingredientName.trim(), quantity, category: null }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "Could not add ingredient");
      setPantryItems((prev) => [...prev, { id: data.id, name: data.name }]);
    } catch (err) {
      // Show error silently or handle it
      console.error(err);
    } finally {
      setAddingToPantry((prev) => ({ ...prev, [pantryModalIdx!]: false }));
    }
  }

  async function confirmRemoveFromPantry() {
    const idx = removePantryIdx;
    if (idx === null) return;
    const item = pantryItemFor(active.ingredients[idx]?.name);
    if (!item) {
      setRemovePantryIdx(null);
      return;
    }
    setRemovingFromPantry((prev) => ({ ...prev, [idx]: true }));
    try {
      const response = await apiFetch(`/api/pantry/${encodeURIComponent(item.id)}`, { method: "DELETE" });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || "Could not remove ingredient");
      }
      setPantryItems((prev) => prev.filter((p) => p.id !== item.id));
      setRemovePantryIdx(null);
    } catch (err) {
      console.error(err);
    } finally {
      setRemovingFromPantry((prev) => ({ ...prev, [idx]: false }));
    }
  }

  async function removeFromLibrary() {
    setRemoving(true);
    setRemoveError(null);
    try {
      const res = await apiFetch(`/api/recipes/${active.recipe_id}`, { method: "DELETE" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not remove from library"));
      setRemoveConfirmOpen(false);
      setRemovedLocally(true);
      onRemoved?.(active.recipe_id);
    } catch (err) {
      setRemoveError(err instanceof Error ? err.message : "Could not remove from library");
    } finally {
      setRemoving(false);
    }
  }

  function startEdit() {
    setDraft(toDraft(active));
    setEditError(null);
    setEditing(true);
  }

  function cancelEdit() {
    setDraft(toDraft(active));
    setEditError(null);
    setEditing(false);
  }

  async function saveEdit() {
    if (!editDraft.title.trim()) {
      setEditError("Title is required.");
      return;
    }
    setEditBusy(true);
    setEditError(null);
    if (!allowUnresolvedDraft) {
      const unresolved = editDraft.ingredients.find(
        (ingredient) => ingredient.name.trim() && !ingredient.ingredient_id,
      );
      if (unresolved) {
        setEditBusy(false);
        setEditError(`Choose or resolve “${unresolved.name.trim()}” from the ingredient database before saving.`);
        return;
      }
      const unresolvedAlt = editDraft.ingredients
        .flatMap((ingredient) => ingredient.alternatives)
        .find((alt) => alt.name.trim() && !alt.ingredient_id);
      if (unresolvedAlt) {
        setEditBusy(false);
        setEditError(`Choose or resolve alternative “${unresolvedAlt.name.trim()}” from the ingredient database before saving.`);
        return;
      }
    }
    const ingredients = editDraft.ingredients
      .map((ing) => ({
        name: ing.name.trim(),
        ingredient_id: ing.ingredient_id,
        quantity: ing.quantity.trim() || null,
        unit: ing.unit.trim() || null,
        alternate_quantity: ing.alternate_quantity.trim() || null,
        alternate_unit: ing.alternate_unit.trim() || null,
        preparation: ing.preparation.trim() || null,
        alternatives: ing.alternatives
          .filter((alt) => alt.name.trim())
          .map((alt) => ({ ...alt, preparation: alt.preparation?.trim() || null })),
        category: null,
      }))
      .filter((ing) => ing.name);
    const steps = editDraft.steps.map((s) => s.trim()).filter(Boolean);
    const tags = splitTags(editDraft.tags);
    const payload = {
      title: editDraft.title.trim(),
      difficulty: editDraft.difficulty || null,
      total_time_minutes: parseOptionalInt(editDraft.total_time_minutes),
      servings: parseOptionalInt(editDraft.servings),
      cuisine: editDraft.cuisine.trim() || null,
      tags,
      ingredients,
      steps,
      raw_text: editDraft.raw_text,
      ...planningPayload(editDraft.prep),
    };

    try {
      let next: Recipe = {
        ...active,
        ...payload,
        difficulty: payload.difficulty,
        total_time_minutes: payload.total_time_minutes,
        servings: payload.servings,
        cuisine: payload.cuisine,
        ingredient_keywords: ingredients.map((i) => i.name),
      };

      if (canPersist) {
        const res = await apiFetch(`/api/recipes/${active.recipe_id}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || "Save failed");
        next = data as Recipe;
      }

      onUpdated?.(next);
      setDraft(toDraft(next));
      setEditing(false);
    } catch (err) {
      setEditError(err instanceof Error ? err.message : "Save failed");
    } finally {
      setEditBusy(false);
    }
  }

  const meta = [
    active.difficulty,
    active.total_time_minutes != null
      ? `${active.total_time_minutes} min`
      : null,
    active.cuisine,
    active.servings != null ? `serves ${active.servings}` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  return createPortal(
    <div className="drawer-root" role="presentation">
      <button
        type="button"
        className="drawer-backdrop"
        aria-label="Close recipe"
        onClick={onClose}
      />
      <aside
        className="recipe-drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="recipe-drawer-title"
      >
        <header className="recipe-drawer-header">
          <div className="recipe-drawer-header-top">
            <p className="eyebrow">{draftOnly ? "Recipe preview" : editing ? "Edit" : "Cook"}</p>
            <div className="recipe-drawer-header-buttons">
              {editing ? (
                <button
                  type="button"
                  className="drawer-action-btn"
                  disabled={editBusy}
                  onClick={() => void saveEdit()}
                >
                  {editBusy ? "Saving…" : draftOnly ? "Keep changes" : "Save"}
                </button>
              ) : null}
              {editing ? (
                <button
                  type="button"
                  className="drawer-action-btn"
                  disabled={editBusy}
                  onClick={cancelEdit}
                >
                  Cancel
                </button>
              ) : null}
              {!editing ? (
                <button type="button" className="drawer-action-btn" onClick={onClose}>
                  Close
                </button>
              ) : null}
            </div>
          </div>

          {editing ? (
            <div className="recipe-edit-header-content">
              {draftOnly ? (
                <p className="field-hint">Preview only. Changes are saved to your library when you import this recipe.</p>
              ) : null}
              <div className="recipe-edit-title-artwork-row">
                {canPersist && !readOnly && onUpdated ? (
                  <IllustrationPicker recipe={active} onChanged={onUpdated} />
                ) : null}
                <label className="recipe-edit-field">
                  Title
                  <input
                    id="recipe-drawer-title"
                    value={draft.title}
                    onChange={(e) =>
                      setDraft({ ...draft, title: e.target.value })
                    }
                    autoFocus
                  />
                </label>
              </div>
            </div>
          ) : (
            <div className="recipe-drawer-title-row">
              <RecipeHero recipe={active} editable={false} onChanged={(next) => onUpdated?.(next)} />
              <h2 id="recipe-drawer-title">{active.title}</h2>
              <div className="recipe-drawer-icon-column">
                <div className="recipe-drawer-icon-actions">
                  {marksEnabled ? <BookmarkButton recipeId={active.recipe_id} owner={marksOwner} /> : null}
                  {readOnly ? null : (
                    <button
                      type="button"
                      className="icon-btn"
                      aria-label="Edit recipe"
                      title="Edit"
                      onClick={startEdit}
                    >
                      <EditIcon />
                    </button>
                  )}
                  <button
                    type="button"
                    className="icon-btn"
                    aria-label={copied ? "Copied" : "Copy recipe"}
                    title={copied ? "Copied" : "Copy"}
                    onClick={onCopy}
                  >
                    {copied ? <CheckIcon /> : <CopyIcon />}
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    aria-label="Download recipe"
                    title="Download"
                    onClick={() => downloadRecipeText(active)}
                  >
                    <DownloadIcon />
                  </button>
                </div>
                {marksEnabled ? (
                  <button
                    type="button"
                    className={`library-pill${inLibrary ? " is-on" : ""}`}
                    aria-pressed={inLibrary}
                    disabled={inLibrary ? removing : makingMine || !onMakeMine}
                    onClick={() => {
                      if (inLibrary) setRemoveConfirmOpen(true);
                      else onMakeMine?.(active);
                    }}
                  >
                    {inLibrary ? "Added to library" : "Add to library"}
                  </button>
                ) : null}
              </div>
            </div>
          )}

          {!editing ? (
            <p className="recipe-meta">
              {readOnly ? "Thyme library · read-only" : active.source}
              {meta ? ` · ${meta}` : ""}
            </p>
          ) : null}
          <AllergenTags allergens={active.allergens} />

          {!editing ? (
            <div className="recipe-drawer-actions">
              {readOnly && onMakeMine ? (
                <button
                  type="button"
                  className="drawer-action-btn"
                  disabled={makingMine}
                  onClick={() => onMakeMine(active)}
                >
                  {makingMine ? "Copying…" : "Make it my own"}
                </button>
              ) : null}
              {lines.length > 0 ? (
                <button
                  type="button"
                  className="drawer-action-btn order-open-btn"
                  onClick={() => setOrdering(true)}
                >
                  Add ingredients to order
                </button>
              ) : null}
              {marksEnabled ? (
                <button
                  type="button"
                  className="drawer-action-btn"
                  disabled={madeItBusy}
                  onClick={() => setMadeItModalOpen(true)}
                >
                  I made this
                </button>
              ) : null}
              {onSave ? (
                <button
                  type="button"
                  className="drawer-action-btn"
                  disabled={saving || saved}
                  onClick={() => onSave(active)}
                >
                  {saved ? "In library" : saving ? "Saving…" : "Add to library"}
                </button>
              ) : null}
            </div>
          ) : null}
          {editError ? <p className="assist-error">{editError}</p> : null}
          {removeError ? <p className="assist-error">{removeError}</p> : null}
        </header>

        <div className="recipe-drawer-body">
          {!editing ? <RecipeCostLine recipeId={active.recipe_id} /> : null}
          {editing ? (
            <>
              <section className="cook-section">
                <h3>Details</h3>
                <div className="recipe-edit-grid">
                  <label className="recipe-edit-field">
                    Difficulty
                    <select
                      value={draft.difficulty}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          difficulty: e.target.value as EditDraft["difficulty"],
                        })
                      }
                    >
                      <option value="">—</option>
                      <option value="easy">Easy</option>
                      <option value="medium">Medium</option>
                      <option value="hard">Hard</option>
                    </select>
                  </label>
                  <label className="recipe-edit-field">
                    Time (minutes)
                    <input
                      type="number"
                      min={0}
                      max={1440}
                      value={draft.total_time_minutes}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          total_time_minutes: e.target.value,
                        })
                      }
                    />
                  </label>
                  <label className="recipe-edit-field">
                    Servings
                    <input
                      type="number"
                      min={1}
                      max={48}
                      value={draft.servings}
                      onChange={(e) =>
                        setDraft({ ...draft, servings: e.target.value })
                      }
                    />
                  </label>
                  <label className="recipe-edit-field">
                    Cuisine
                    <input
                      value={draft.cuisine}
                      onChange={(e) =>
                        setDraft({ ...draft, cuisine: e.target.value })
                      }
                      placeholder="italian"
                    />
                  </label>
                </div>
                <fieldset className="recipe-edit-field recipe-edit-meals">
                  <legend>Meal</legend>
                  {MEAL_TAGS.map((meal) => {
                    const tags = splitTags(draft.tags);
                    const on = tags.some((t) => t.toLowerCase() === meal);
                    return (
                      <label key={meal}>
                        <input
                          type="checkbox"
                          checked={on}
                          onChange={() =>
                            setDraft({
                              ...draft,
                              tags: (on
                                ? tags.filter((t) => t.toLowerCase() !== meal)
                                : [...tags, meal]
                              ).join(", "),
                            })
                          }
                        />{" "}
                        {meal}
                      </label>
                    );
                  })}
                </fieldset>
                <label className="recipe-edit-field">
                  Tags
                  <input
                    value={draft.tags}
                    onChange={(e) =>
                      setDraft({ ...draft, tags: e.target.value })
                    }
                    placeholder="weeknight, pasta"
                  />
                </label>
                <PrepStylesEditor value={draft.prep} onChange={(prep) => setDraft({ ...draft, prep })} />
              </section>

              <section className="cook-section">
                <div className="recipe-edit-section-head">
                  <h3>Ingredients</h3>
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() =>
                      setDraft({
                        ...draft,
                        ingredients: [
                          ...draft.ingredients,
                          {
                            name: "", ingredient_id: null, quantity: "", unit: "",
                            alternate_quantity: "", alternate_unit: "",
                            preparation: "", alternatives: [],
                          },
                        ],
                      })
                    }
                  >
                    Add
                  </button>
                </div>
                <ul className="recipe-edit-list">
                  {draft.ingredients.map((ing, idx) => (
                    <li key={`ing-${idx}`} className="recipe-edit-ingredient">
                      <input
                        className="recipe-edit-qty"
                        placeholder="Qty"
                        value={ing.quantity}
                        onChange={(e) => {
                          const ingredients = [...draft.ingredients];
                          ingredients[idx] = {
                            ...ing,
                            quantity: e.target.value,
                          };
                          setDraft({ ...draft, ingredients });
                        }}
                      />
                      <input
                        className="recipe-edit-unit"
                        placeholder="Unit"
                        value={ing.unit}
                        onChange={(e) => {
                          const ingredients = [...draft.ingredients];
                          ingredients[idx] = { ...ing, unit: e.target.value };
                          setDraft({ ...draft, ingredients });
                        }}
                      />
                      <RecipeIngredientSelect
                        value={{ name: ing.name, ingredient_id: ing.ingredient_id }}
                        options={ingredientOptions}
                        disabled={editBusy}
                        onChange={(value) => {
                          const ingredients = [...draft.ingredients];
                          ingredients[idx] = {
                            ...ing,
                            name: value.name,
                            ingredient_id: value.ingredient_id,
                            // An AI resolve parses quantity/unit/notes out of whatever was
                            // typed into this one field — fill them in, but never overwrite
                            // something already entered in its own field.
                            quantity: ing.quantity.trim() || value.quantity || ing.quantity,
                            unit: ing.unit.trim() || value.unit || ing.unit,
                            preparation: ing.preparation.trim() || value.preparation || ing.preparation,
                          };
                          setDraft({ ...draft, ingredients });
                        }}
                      />
                      <button
                        type="button"
                        className="recipe-edit-remove"
                        aria-label="Remove ingredient"
                        disabled={editBusy}
                        onClick={() =>
                          setDraft({
                            ...draft,
                            ingredients: draft.ingredients.filter(
                              (_, i) => i !== idx,
                            ),
                          })
                        }
                      >
                        <span aria-hidden="true">×</span>
                      </button>
                      <div className="recipe-edit-note">
                        <input
                          placeholder="Notes (e.g. minced, divided, for garnish)"
                          aria-label={`Notes for ${ing.name || "ingredient"}`}
                          value={ing.preparation}
                          disabled={editBusy}
                          onChange={(e) => {
                            const ingredients = [...draft.ingredients];
                            ingredients[idx] = { ...ing, preparation: e.target.value };
                            setDraft({ ...draft, ingredients });
                          }}
                        />
                      </div>
                      <div className="recipe-edit-alternatives">
                        <div className="recipe-edit-alt-head">
                          <span>Swap options</span>
                          <button
                            type="button"
                            className="text-btn"
                            disabled={editBusy}
                            onClick={() => {
                              const ingredients = [...draft.ingredients];
                              ingredients[idx] = {
                                ...ing,
                                alternatives: [
                                  ...ing.alternatives,
                                  { name: "", ingredient_id: null, quantity: null, unit: null, preparation: null },
                                ],
                              };
                              setDraft({ ...draft, ingredients });
                            }}
                          >
                            + Add alternative
                          </button>
                        </div>
                        {ing.alternatives.length > 0 ? (
                          <ul className="recipe-edit-alt-list">
                            {ing.alternatives.map((alt, altIdx) => (
                              <li key={`alt-${idx}-${altIdx}`} className="recipe-edit-alternative">
                                <input
                                  className="recipe-edit-qty"
                                  placeholder="Qty"
                                  value={alt.quantity || ""}
                                  disabled={editBusy}
                                  onChange={(e) => {
                                    const ingredients = [...draft.ingredients];
                                    const alternatives = [...ing.alternatives];
                                    alternatives[altIdx] = { ...alt, quantity: e.target.value || null };
                                    ingredients[idx] = { ...ing, alternatives };
                                    setDraft({ ...draft, ingredients });
                                  }}
                                />
                                <input
                                  className="recipe-edit-unit"
                                  placeholder="Unit"
                                  value={alt.unit || ""}
                                  disabled={editBusy}
                                  onChange={(e) => {
                                    const ingredients = [...draft.ingredients];
                                    const alternatives = [...ing.alternatives];
                                    alternatives[altIdx] = { ...alt, unit: e.target.value || null };
                                    ingredients[idx] = { ...ing, alternatives };
                                    setDraft({ ...draft, ingredients });
                                  }}
                                />
                                <RecipeIngredientSelect
                                  value={{ name: alt.name, ingredient_id: alt.ingredient_id }}
                                  options={ingredientOptions}
                                  disabled={editBusy}
                                  onChange={(value) => {
                                    const ingredients = [...draft.ingredients];
                                    const alternatives = [...ing.alternatives];
                                    alternatives[altIdx] = {
                                      ...alt,
                                      name: value.name,
                                      ingredient_id: value.ingredient_id,
                                      quantity: (alt.quantity || "").trim() ? alt.quantity : value.quantity || alt.quantity,
                                      unit: (alt.unit || "").trim() ? alt.unit : value.unit || alt.unit,
                                      preparation: (alt.preparation || "").trim() ? alt.preparation : value.preparation || alt.preparation,
                                    };
                                    ingredients[idx] = { ...ing, alternatives };
                                    setDraft({ ...draft, ingredients });
                                  }}
                                />
                                <button
                                  type="button"
                                  className="recipe-edit-remove"
                                  aria-label={`Remove alternative ${alt.name || ""}`.trim()}
                                  disabled={editBusy}
                                  onClick={() => {
                                    const ingredients = [...draft.ingredients];
                                    ingredients[idx] = {
                                      ...ing,
                                      alternatives: ing.alternatives.filter((_, i) => i !== altIdx),
                                    };
                                    setDraft({ ...draft, ingredients });
                                  }}
                                >
                                  <span aria-hidden="true">×</span>
                                </button>
                                <div className="recipe-edit-note">
                                  <input
                                    placeholder="Notes for this swap (e.g. unsalted, melted)"
                                    aria-label={`Notes for ${alt.name || "alternative ingredient"}`}
                                    value={alt.preparation || ""}
                                    disabled={editBusy}
                                    onChange={(e) => {
                                      const ingredients = [...draft.ingredients];
                                      const alternatives = [...ing.alternatives];
                                      alternatives[altIdx] = { ...alt, preparation: e.target.value || null };
                                      ingredients[idx] = { ...ing, alternatives };
                                      setDraft({ ...draft, ingredients });
                                    }}
                                  />
                                </div>
                              </li>
                            ))}
                          </ul>
                        ) : null}
                      </div>
                    </li>
                  ))}
                </ul>
              </section>

              <section className="cook-section">
                <div className="recipe-edit-section-head">
                  <h3>Steps</h3>
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() =>
                      setDraft({ ...draft, steps: [...draft.steps, ""] })
                    }
                  >
                    Add
                  </button>
                </div>
                <ol className="recipe-edit-steps">
                  {draft.steps.map((step, idx) => (
                    <li key={`step-${idx}`}>
                      <div className="recipe-edit-step-field">
                        <textarea
                          rows={2}
                          value={step}
                          onChange={(e) => {
                            const steps = [...draft.steps];
                            steps[idx] = e.target.value;
                            setDraft({ ...draft, steps });
                          }}
                        />
                        <button
                          type="button"
                          className="recipe-edit-remove recipe-edit-step-remove"
                          aria-label={`Remove step ${idx + 1}`}
                          disabled={editBusy}
                          onClick={() =>
                            setDraft({
                              ...draft,
                              steps: draft.steps.filter((_, i) => i !== idx),
                            })
                          }
                        >
                          <span aria-hidden="true">×</span>
                        </button>
                      </div>
                    </li>
                  ))}
                </ol>
              </section>

              <section className="cook-section">
                <h3>Source text</h3>
                <textarea
                  className="recipe-edit-raw"
                  rows={8}
                  value={draft.raw_text}
                  onChange={(e) =>
                    setDraft({ ...draft, raw_text: e.target.value })
                  }
                />
              </section>

              {onDelete ? (
                <div className="recipe-delete-corner">
                  <button
                    type="button"
                    className="icon-btn danger"
                    disabled={deleting}
                    aria-label="Delete recipe"
                    title="Delete recipe"
                    onClick={() => onDelete(active.recipe_id, active.title)}
                  >
                    <TrashIcon />
                    {deleting ? "Deleting…" : "Delete recipe"}
                  </button>
                </div>
              ) : null}
            </>
          ) : (
            <>
              {lines.length > 0 ? (
                <section className="cook-section">
                  <h3>Ingredients</h3>
                  <ServingsScaler base={baseServings} target={servingsTarget ?? defaultServings} people={servingsArePeople} yieldText={active.yield_text} onChange={setServingsTarget} />
                  <ul className="cook-checklist">
                    {lines.map((line, idx) => {
                      const ingredient = scaledIngredients[idx];
                      const alternatives = ingredient?.alternatives || [];
                      const selectedOption = ingredientChoice[idx] ?? -1;
                      const alternate = selectedOption >= 0 ? alternatives[selectedOption] : null;
                      const alternateMeasurementOnly = Boolean(measurementChoice[idx]);
                      const hasMeasurementAlternative = Boolean(
                        ingredient?.alternate_quantity || ingredient?.alternate_unit,
                      );
                      const displayedIngredient = ingredient && hasMeasurementAlternative
                        ? alternateMeasurementOnly
                          ? {
                              ...ingredient,
                              quantity: ingredient.alternate_quantity || ingredient.quantity,
                              unit: ingredient.alternate_unit || ingredient.unit,
                              alternate_quantity: null,
                              alternate_unit: null,
                            }
                          : {
                              ...ingredient,
                              alternate_quantity: null,
                              alternate_unit: null,
                            }
                        : ingredient;
                      const displayedLine = ingredient
                        ? formatIngredientLine(alternate || displayedIngredient || ingredient)
                        : line;
                      const key = `${idx}-${ingredient?.ingredient_id || ingredient?.name || line}`;
                      const nextOption = (selectedOption + 2) % (alternatives.length + 1);
                      const nextName = nextOption === 0
                        ? ingredient?.name
                        : alternatives[nextOption - 1]?.name;
                      const measurementTarget = alternateMeasurementOnly
                        ? [ingredient?.quantity, ingredient?.unit].filter(Boolean).join(" ")
                        : [ingredient?.alternate_quantity, ingredient?.alternate_unit].filter(Boolean).join(" ");
                      const displayedChoice = alternate || displayedIngredient || ingredient;
                      const catalogAllergens = displayedChoice?.ingredient_id
                        ? allergensById.get(displayedChoice.ingredient_id) || []
                        : [];
                      // Union with a keyword scan of the name — a catalog row can lag or
                      // miss an allergen the ingredient's own name already spells out.
                      const lineAllergens = [
                        ...new Set([...catalogAllergens, ...findTextAllergens(displayedChoice?.name || line)]),
                      ];
                      return (
                        <li key={key}>
                          <label className="cook-check">
                            <input
                              type="checkbox"
                              checked={Boolean(checked[key])}
                              onChange={(e) =>
                                setChecked((prev) => ({
                                  ...prev,
                                  [key]: e.target.checked,
                                }))
                              }
                            />
                            <span
                              className={checked[key] ? "is-done" : undefined}
                            >
                              {displayedLine}
                            </span>
                            <AllergenIconRow allergens={lineAllergens} />
                            {isInPantry(ingredient?.name) && (
                              <span className="pantry-badge">In pantry</span>
                            )}
                          </label>
                          {alternatives.length ? (
                            <button
                              type="button"
                              className="ingredient-option-toggle"
                              aria-label={`Switch to ${nextName || "next ingredient option"}`}
                              title={`Next option: ${nextName || "original ingredient"}`}
                              onClick={() => setIngredientChoice((prev) => ({
                                ...prev,
                                [idx]: nextOption === 0 ? -1 : nextOption - 1,
                              }))}
                            >
                              <span aria-hidden="true">↻</span>
                              <span>{selectedOption + 2}/{alternatives.length + 1}</span>
                            </button>
                          ) : null}
                          {!alternate && (ingredient?.alternate_quantity || ingredient?.alternate_unit) ? (
                            <button
                              type="button"
                              className="ingredient-option-toggle measurement-option-toggle"
                              aria-label={`Switch measurement to ${measurementTarget || "equivalent amount"}`}
                              title={`Switch to ${measurementTarget || "equivalent amount"}`}
                              onClick={() => setMeasurementChoice((prev) => ({
                                ...prev,
                                [idx]: !prev[idx],
                              }))}
                            >
                              <span aria-hidden="true">↔</span>
                            </button>
                          ) : null}
                          {ingredient?.name ? (
                            isInPantry(ingredient.name) ? (
                              <button
                                type="button"
                                className="text-btn ingredient-add-pantry-btn"
                                disabled={removingFromPantry[idx]}
                                onClick={() => setRemovePantryIdx(idx)}
                                title="Remove from pantry"
                              >
                                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                                  <path d="M5 12h14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                                </svg>
                              </button>
                            ) : (
                              <button
                                type="button"
                                className="text-btn ingredient-add-pantry-btn"
                                disabled={addingToPantry[idx]}
                                onClick={() => openAddToPantryModal(idx)}
                                title="Add to pantry"
                              >
                                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                                  <path d="M12 5v14m7-7H5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                                </svg>
                              </button>
                            )
                          ) : null}
                          {ingredient?.ingredient_id ? (
                            <button
                              type="button"
                              className="text-btn ingredient-price-btn"
                              disabled={priceLookup[idx]?.busy}
                              onClick={() => {
                                setShoppingModalIdx(idx);
                                void checkPrice(idx, ingredient.ingredient_id!);
                              }}
                              title="Shop for this ingredient"
                            >
                              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                                <circle cx="10" cy="20" r="1.5" stroke="currentColor" strokeWidth="1.8" />
                                <circle cx="20" cy="20" r="1.5" stroke="currentColor" strokeWidth="1.8" />
                                <path d="M1 1h4l2.68 13.39a2 2 0 0 0 2 1.61h9.72a2 2 0 0 0 2-1.61L23 6H6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                              </svg>
                            </button>
                          ) : null}
                        </li>
                      );
                    })}
                  </ul>
                </section>
              ) : null}

              {marksOwner === "shared" ? <LibrarySourceNote recipe={active} /> : null}

              {active.steps.length > 0 ? (
                <section className="cook-section">
                  <h3>Steps</h3>
                  <ol className="cook-steps">
                    {active.steps.map((step, idx) => (
                      <li key={idx}>
                        <span className="cook-step-num">{idx + 1}</span>
                        <p>{step}</p>
                      </li>
                    ))}
                  </ol>
                </section>
              ) : null}

              {active.source_url || active.source_doc || active.raw_text?.trim() ? (
                <section className="cook-section">
                  <button
                    type="button"
                    className="source-toggle"
                    aria-expanded={sourceOpen}
                    onClick={() => setSourceOpen((o) => !o)}
                  >
                    {active.source_url ? "Original website and source text" : "View original source"}
                    <span aria-hidden="true">{sourceOpen ? "▾" : "▸"}</span>
                  </button>
                  {sourceOpen ? (
                    <div className="cook-source-details">
                      {active.source_doc ? (
                        <p className="recipe-source-origin">
                          Uploaded from {active.source_doc}
                          {active.source_page_start ? active.source_page_end && active.source_page_end !== active.source_page_start
                            ? ` · pages ${active.source_page_start}–${active.source_page_end}`
                            : ` · page ${active.source_page_start}` : ""}
                        </p>
                      ) : null}
                      {active.source_url ? (
                        <p>
                          <a href={active.source_url} target="_blank" rel="noopener noreferrer">
                            Original source ↗
                          </a>
                        </p>
                      ) : null}
                      {!active.source_doc && !active.source_url ? <p className="recipe-source-origin">Imported text</p> : null}
                      {active.raw_text?.trim() ? <pre className="raw-recipe cook-source">{active.raw_text}</pre> : null}
                    </div>
                  ) : null}
                </section>
              ) : null}

              {!lines.length &&
              !active.steps.length &&
              !active.raw_text?.trim() ? (
                <p className="lede">This recipe has no cookable content yet.</p>
              ) : null}

              {marksEnabled && !editing ? <RecipeMarksPanel recipeId={active.recipe_id} owner={marksOwner} /> : null}
              {askLeftovers && !editing ? (
                <LeftoversPrompt
                  recipe={{
                    recipe_id: active.recipe_id,
                    title: active.title,
                    servings: active.servings,
                    servings_are_people: active.servings_are_people,
                  }}
                  onDone={() => setAskLeftovers(false)}
                />
              ) : null}
              {hasComments(active.recipe_id) ? <RecipeComments recipeId={active.recipe_id} /> : null}
            </>
          )}
        </div>
        {ordering ? (
          <OrderDialog
            key={active.recipe_id}
            recipe={active}
            ingredients={active.ingredients}
            servings={active.servings}
            onClose={() => setOrdering(false)}
          />
        ) : null}
        {madeItModalOpen && active ? (
          <MadeItModal
            recipe={{
              recipe_id: active.recipe_id,
              title: active.title,
              servings: active.servings,
              servings_are_people: active.servings_are_people,
            }}
            showDifficulty={canPersist && !readOnly && !active.difficulty}
            showTime={canPersist && !readOnly && active.total_time_minutes == null}
            showRating={marksEnabled && marks.ratingOf(active.recipe_id, marksOwner ?? "me") === null}
            onSubmit={async (data) => {
              setMadeItBusy(true);
              try {
                await marks.madeIt(active.recipe_id, marksOwner ?? "me");
                if (data.rating != null) {
                  await marks.setRating(active.recipe_id, data.rating, marksOwner ?? "me");
                }
                if (data.difficulty || data.total_time_minutes != null) {
                  const res = await apiFetch(`/api/recipes/${encodeURIComponent(active.recipe_id)}`, {
                    method: "PUT",
                    body: JSON.stringify({
                      ...(data.difficulty ? { difficulty: data.difficulty } : {}),
                      ...(data.total_time_minutes != null ? { total_time_minutes: data.total_time_minutes } : {}),
                    }),
                  });
                  const updated = await res.json().catch(() => null);
                  if (res.ok && updated) onUpdated?.(updated as Recipe);
                }
                setAskLeftovers(true);
              } finally {
                setMadeItBusy(false);
              }
            }}
            onClose={() => setMadeItModalOpen(false)}
            busy={madeItBusy}
          />
        ) : null}
        {shoppingModalIdx !== null && active ? (
          <ShoppingModal
            ingredientName={active.ingredients[shoppingModalIdx]?.name || "ingredient"}
            matches={
              priceLookup[shoppingModalIdx]?.matches?.map((match) => ({
                product_id: match.product_id ?? undefined,
                description: match.description ?? undefined,
                store_link: match.store_link,
                size: match.size ?? undefined,
                promo_price: match.promo_price ?? undefined,
                regular_price: match.regular_price ?? undefined,
              })) ?? null
            }
            onClose={() => setShoppingModalIdx(null)}
            busy={priceLookup[shoppingModalIdx]?.busy ?? false}
            error={priceLookup[shoppingModalIdx]?.error ?? null}
          />
        ) : null}
        {pantryModalIdx !== null && active ? (
          <AddToPantryModal
            ingredientName={active.ingredients[pantryModalIdx]?.name || "ingredient"}
            onConfirm={(quantity) => confirmAddToPantry(active.ingredients[pantryModalIdx]?.name || "", quantity)}
            onCancel={() => setPantryModalIdx(null)}
            busy={addingToPantry[pantryModalIdx] ?? false}
          />
        ) : null}
        {removePantryIdx !== null && active ? (
          <ConfirmModal
            title="Remove from pantry"
            message={`Remove "${active.ingredients[removePantryIdx]?.name || "this ingredient"}" from your pantry?`}
            confirmLabel="Remove"
            busyLabel="Removing…"
            danger
            busy={removingFromPantry[removePantryIdx] ?? false}
            onConfirm={() => void confirmRemoveFromPantry()}
            onCancel={() => setRemovePantryIdx(null)}
          />
        ) : null}
        {removeConfirmOpen ? (
          <ConfirmModal
            title="Remove from library"
            message={`Remove "${active.title}" from your library? This cannot be undone.`}
            confirmLabel="Remove"
            busyLabel="Removing…"
            danger
            busy={removing}
            onConfirm={() => void removeFromLibrary()}
            onCancel={() => setRemoveConfirmOpen(false)}
          />
        ) : null}
      </aside>
    </div>,
    document.body,
  );
}
