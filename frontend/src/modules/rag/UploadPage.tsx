import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "./AuthGate";
import { errorDetail } from "./helpers";
import { RecipeIngredientSelect } from "./RecipeIngredientSelect";
import { useIngredientOptions } from "./IngredientTypeahead";
import { RecipeImage } from "./RecipeImage";
import { SmartImport } from "./SmartImport";
import type { Recipe } from "./types";

type Source = "url" | "file" | "text" | "smart";

const SOURCE_OPTIONS = [
  ["url", "↗", "Recipe URL", "Paste a link to a recipe page."],
  ["file", "↑", "File upload", "Use a PDF, text, or Markdown file."],
  ["text", "▤", "Paste text", "Add recipe text directly."],
  ["smart", "⇪", "Smart import", "Many files or a whole zip: Word, Excel, CSV, PDF, text."],
] as const;

const CUISINE_OPTIONS = [
  ["american", "American"],
  ["chinese", "Chinese"],
  ["french", "French"],
  ["greek", "Greek"],
  ["indian", "Indian"],
  ["italian", "Italian"],
  ["japanese", "Japanese"],
  ["korean", "Korean"],
  ["mexican", "Mexican"],
  ["thai", "Thai"],
  ["general", "General / Other"],
] as const;

export function UploadPage() {
  const ingredientOptions = useIngredientOptions();
  // Coming back from Google (Connect Google Drive) reopens Smart import.
  const [searchParams, setSearchParams] = useSearchParams();
  const googleReturn = searchParams.get("google");
  const [driveNotice] = useState(() =>
    googleReturn === "connected"
      ? "Google Drive connected."
      : googleReturn === "error"
        ? `Google Drive connection failed${searchParams.get("detail") ? ` (${searchParams.get("detail")})` : ""}. You can try again.`
        : "",
  );
  const [step, setStep] = useState(googleReturn ? 2 : 1);
  const [source, setSource] = useState<Source | null>(googleReturn ? "smart" : null);
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [recipes, setRecipes] = useState<Recipe[]>([]);
  // Recipes (by id) whose web-page picture the user chose not to keep ("Use this image" unchecked).
  const [skipImage, setSkipImage] = useState<string[]>([]);
  const [active, setActive] = useState(0);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (googleReturn) setSearchParams({}, { replace: true });
  }, [googleReturn, setSearchParams]);

  async function parseSource(event: FormEvent) {
    event.preventDefault();
    if (!source) return;
    setBusy(true);
    setError("");
    try {
      let res: Response;
      if (source === "url") {
        res = await apiFetch("/api/recipes/preview-url", {
          method: "POST",
          body: JSON.stringify({ url }),
        });
      } else if (source === "text") {
        res = await apiFetch("/api/recipes/preview-paste", {
          method: "POST",
          body: JSON.stringify({ text }),
        });
      } else {
        if (!file) throw new Error("Choose a recipe file first.");
        const form = new FormData();
        form.append("file", file);
        res = await apiFetch("/api/recipes/preview-upload", {
          method: "POST",
          body: form,
        });
      }
      const data = await res.json();
      if (!res.ok) throw new Error(errorDetail(data, "Could not read this recipe"));
      if (!Array.isArray(data) || !data.length) {
        throw new Error(
          "No recipe was found. Try another source or paste the recipe text.",
        );
      }
      setRecipes(data.map((recipe: Recipe) => recipe.ingredients?.length ? recipe : {
        ...recipe,
        ingredients: (recipe.ingredient_keywords || []).map((name) => ({
          name,
          quantity: null,
          unit: null,
          alternate_quantity: null,
          alternate_unit: null,
          preparation: null,
          alternatives: [],
          ingredient_id: null,
          category: null,
        })),
      }));
      setActive(0);
      setStep(3);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read this recipe");
    } finally {
      setBusy(false);
    }
  }

  function updateRecipe(patch: Partial<Recipe>) {
    setRecipes((current) =>
      current.map((recipe, index) =>
        index === active
          ? {
              ...recipe,
              ...patch,
              ...(patch.ingredients
                ? { ingredient_keywords: patch.ingredients.map((ingredient) => ingredient.name).filter(Boolean) }
                : {}),
            }
          : recipe,
      ),
    );
  }

  function updateIngredient(index: number, patch: Partial<Recipe["ingredients"][number]>) {
    const recipe = recipes[active];
    if (!recipe) return;
    const ingredients = [...recipe.ingredients];
    ingredients[index] = { ...ingredients[index], ...patch };
    updateRecipe({ ingredients });
  }

  async function saveRecipe() {
    const recipe = recipes[active];
    if (!recipe) return;
    if (!recipe.title.trim()) {
      setError("Recipe name is required.");
      return;
    }
    const unresolved = recipe.ingredients.find(
      (ingredient) => ingredient.name.trim() && !ingredient.ingredient_id,
    );
    if (unresolved) {
      setError(`Choose or resolve “${unresolved.name.trim()}” from the ingredient database before saving.`);
      return;
    }
    const recipeToSave = {
      ...recipe,
      title: recipe.title.trim(),
      image_url: skipImage.includes(recipe.recipe_id) ? null : recipe.image_url ?? null,
      ingredients: recipe.ingredients.filter((ingredient) => ingredient.name.trim()),
      ingredient_keywords: recipe.ingredients.map((ingredient) => ingredient.name.trim()).filter(Boolean),
      steps: recipe.steps.map((step) => step.trim()).filter(Boolean),
    };
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch("/api/recipes/import", {
        method: "POST",
        body: JSON.stringify(recipeToSave),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(errorDetail(data, "Could not save recipe"));
      setRecipes((current) => current.filter((_, index) => index !== active));
      if (recipes.length <= 1) setSaved(true);
      else setActive((index) => Math.min(index, recipes.length - 2));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save recipe");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthGate eyebrow="Library · Import" title="Add a recipe">
      <section className="page-panel import-page">
        <div className="page-header-row">
          <div>
            <p className="eyebrow">Your recipe library</p>
            <h1>Add a recipe</h1>
            <p className="lede">
              Bring a favorite into Thyme. Review the parsed recipe before it
              joins your library.
            </p>
          </div>
          <Link to="/find" className="text-btn">
            Find more recipes →
          </Link>
        </div>

        <div className="import-steps" aria-label="Import steps">
          {["Choose source", "Add recipe", "Review & save"].map((label, index) => (
            <div
              key={label}
              className={`import-step${
                step === index + 1
                  ? " is-current"
                  : step > index + 1
                    ? " is-done"
                    : ""
              }`}
            >
              <span>{step > index + 1 ? "✓" : index + 1}</span>
              {label}
            </div>
          ))}
        </div>

        {step === 1 ? (
          <div className="import-step-panel">
            <h2>Where is your recipe?</h2>
            <p>Choose how you'd like to bring it in.</p>
            <div className="import-source-grid">
              {SOURCE_OPTIONS.map(([id, icon, title, subtitle]) => (
                <button
                  type="button"
                  key={id}
                  className={`import-source-card${
                    source === id ? " is-selected" : ""
                  }`}
                  onClick={() => {
                    setSource(id);
                    setStep(2);
                  }}
                >
                  <span className="import-source-icon">{icon}</span>
                  <strong>{title}</strong>
                  <span>{subtitle}</span>
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {step === 2 && source === "smart" ? <SmartImport onBack={() => setStep(1)} notice={driveNotice} /> : null}

        {step === 2 && source !== "smart" ? (
          <form className="import-step-panel settings-form" onSubmit={parseSource}>
            <h2>
              {source === "url"
                ? "Paste the recipe link"
                : source === "file"
                  ? "Choose your recipe file"
                  : "Paste the recipe"}
            </h2>
            {source === "url" ? (
              <label>
                Recipe URL
                <input
                  type="url"
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="https://example.com/recipe"
                  required
                />
              </label>
            ) : null}
            {source === "file" ? (
              <label>
                Recipe file
                <input
                  type="file"
                  accept=".pdf,.txt,.md,application/pdf,text/plain"
                  onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                  required
                />
              </label>
            ) : null}
            {source === "text" ? (
              <label>
                Recipe text
                <textarea
                  className="recipe-import-text"
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  placeholder="Paste ingredients and directions…"
                  rows={10}
                  required
                />
              </label>
            ) : null}
            {error ? (
              <p className="chat-error" role="alert">
                {error}
              </p>
            ) : null}
            <div className="import-nav-bar">
              <button
                type="button"
                className="text-btn import-nav-back-btn"
                onClick={() => setStep(1)}
              >
                ← Change source
              </button>
              <button type="submit" className="import-nav-next-btn" disabled={busy}>
                {busy ? "Reading recipe…" : "Read recipe　→"}
              </button>
            </div>
          </form>
        ) : null}

        {step === 3 ? (
          <div className="import-step-panel">
            {saved ? (
              <div className="import-success">
                <span>✓</span>
                <h2>Recipe added to your library</h2>
                <p>You can find it anytime in your recipe library.</p>
                <Link to="/library" className="primary-link-btn">
                  Go to library
                </Link>
              </div>
            ) : recipes[active] ? (
              <>
                {recipes.length > 1 ? (
                  <div className="import-review-count">
                    Recipe {active + 1} of {recipes.length} found{" "}
                    <span>{recipes.length - 1} left to review</span>
                  </div>
                ) : (
                  <p className="import-review-count">Review your recipe</p>
                )}
                <div className="recipe-review-card">
                  {recipes[active].image_url ? (
                    <div className="import-image-choice">
                      <RecipeImage
                        recipe={{ ...recipes[active], image: recipes[active].image_url, thumb: recipes[active].image_url }}
                        variant="thumb"
                      />
                      <label className="check-row">
                        <input
                          type="checkbox"
                          checked={!skipImage.includes(recipes[active].recipe_id)}
                          onChange={(e) =>
                            setSkipImage((prev) =>
                              e.target.checked
                                ? prev.filter((id) => id !== recipes[active].recipe_id)
                                : [...prev, recipes[active].recipe_id],
                            )
                          }
                        />
                        Use this image
                        <span className="field-hint">Linked from the recipe's page; it isn't copied.</span>
                      </label>
                    </div>
                  ) : null}
                  <label>
                    Recipe name
                    <input
                      value={recipes[active].title}
                      onChange={(e) => updateRecipe({ title: e.target.value })}
                    />
                  </label>
                  <div className="import-recipe-fields">
                    <label>
                      Total time (minutes)
                      <input
                        type="number"
                        min="0"
                        value={recipes[active].total_time_minutes ?? ""}
                        onChange={(e) => updateRecipe({ total_time_minutes: e.target.value ? Number(e.target.value) : null })}
                      />
                    </label>
                    <label>
                      Servings
                      <input
                        type="number"
                        min="1"
                        value={recipes[active].servings ?? ""}
                        onChange={(e) => updateRecipe({ servings: e.target.value ? Number(e.target.value) : null })}
                      />
                    </label>
                    <label>
                      Cuisine
                      <select
                        value={CUISINE_OPTIONS.find(([value]) => value === recipes[active].cuisine?.toLowerCase())?.[0] || recipes[active].cuisine || ""}
                        onChange={(e) => updateRecipe({ cuisine: e.target.value || null })}
                      >
                        <option value="">Not specified</option>
                        {recipes[active].cuisine && !CUISINE_OPTIONS.some(([value]) => value === recipes[active].cuisine?.toLowerCase()) ? (
                          <option value={recipes[active].cuisine}>{recipes[active].cuisine} (imported)</option>
                        ) : null}
                        {CUISINE_OPTIONS.map(([value, label]) => (
                          <option value={value} key={value}>{label}</option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Difficulty
                      <select
                        value={recipes[active].difficulty || ""}
                        onChange={(e) => updateRecipe({ difficulty: (e.target.value || null) as Recipe["difficulty"] })}
                      >
                        <option value="">Not specified</option>
                        <option value="easy">Easy</option>
                        <option value="medium">Medium</option>
                        <option value="hard">Hard</option>
                      </select>
                    </label>
                    <label className="import-recipe-tags">
                      Tags
                      <input
                        value={recipes[active].tags.join(", ")}
                        placeholder="Weeknight, vegetarian…"
                        onChange={(e) => updateRecipe({ tags: e.target.value.split(/[,;]+/).map((tag) => tag.trim()).filter(Boolean) })}
                      />
                    </label>
                  </div>
                  <section className="import-review-section" aria-labelledby="import-ingredients-heading">
                    <div className="import-review-section-head">
                      <h3 id="import-ingredients-heading">Ingredients</h3>
                      <button
                        type="button"
                        className="text-btn"
                        onClick={() => updateRecipe({ ingredients: [...recipes[active].ingredients, { name: "", quantity: null, unit: null, alternate_quantity: null, alternate_unit: null, preparation: null, alternatives: [], ingredient_id: null, category: null }] })}
                      >
                        + Add ingredient
                      </button>
                    </div>
                    {recipes[active].ingredients.length ? (
                      <div className="import-ingredient-list">
                        {recipes[active].ingredients.map((ingredient, index) => (
                          <div className="import-ingredient-row" key={`${index}-${ingredient.name}`}>
                            <input
                              aria-label={`Quantity for ingredient ${index + 1}`}
                              placeholder="Qty"
                              value={ingredient.quantity || ""}
                              onChange={(e) => updateIngredient(index, { quantity: e.target.value || null })}
                            />
                            <input
                              aria-label={`Unit for ingredient ${index + 1}`}
                              placeholder="Unit"
                              value={ingredient.unit || ""}
                              onChange={(e) => updateIngredient(index, { unit: e.target.value || null })}
                            />
                            <RecipeIngredientSelect
                              value={{ name: ingredient.name, ingredient_id: ingredient.ingredient_id }}
                              options={ingredientOptions}
                              onChange={(value) => updateIngredient(index, value)}
                            />
                            <input
                              aria-label={`Preparation for ingredient ${index + 1}`}
                              placeholder="Preparation (optional)"
                              value={ingredient.preparation || ""}
                              onChange={(e) => updateIngredient(index, { preparation: e.target.value || null })}
                            />
                            <button
                              type="button"
                              className="text-btn danger"
                              aria-label={`Remove ingredient ${index + 1}`}
                              onClick={() => updateRecipe({ ingredients: recipes[active].ingredients.filter((_, i) => i !== index) })}
                            >
                              ×
                            </button>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="import-review-empty">No ingredients were parsed. Add them from the recipe below.</p>
                    )}
                  </section>
                  <section className="import-review-section" aria-labelledby="import-directions-heading">
                    <div className="import-review-section-head">
                      <h3 id="import-directions-heading">Directions</h3>
                      <button
                        type="button"
                        className="text-btn"
                        onClick={() => updateRecipe({ steps: [...recipes[active].steps, ""] })}
                      >
                        + Add step
                      </button>
                    </div>
                    <ol className="import-step-list">
                      {recipes[active].steps.map((step, index) => (
                        <li key={index}>
                          <span>{index + 1}.</span>
                          <textarea
                            aria-label={`Direction ${index + 1}`}
                            rows={2}
                            value={step}
                            onChange={(e) => updateRecipe({ steps: recipes[active].steps.map((item, i) => i === index ? e.target.value : item) })}
                          />
                          <button
                            type="button"
                            className="text-btn danger"
                            aria-label={`Remove direction ${index + 1}`}
                            onClick={() => updateRecipe({ steps: recipes[active].steps.filter((_, i) => i !== index) })}
                          >
                            ×
                          </button>
                        </li>
                      ))}
                    </ol>
                    {!recipes[active].steps.length ? <p className="import-review-empty">No directions were parsed.</p> : null}
                  </section>
                  <details className="import-original-text">
                    <summary>Show original extracted text</summary>
                    <textarea className="recipe-import-text" value={recipes[active].raw_text} readOnly rows={8} />
                  </details>
                </div>
                {error ? (
                  <p className="chat-error" role="alert">
                    {error}
                  </p>
                ) : null}
                <div className="import-nav-bar">
                  <button
                    type="button"
                    className="text-btn import-nav-back-btn"
                    onClick={() => {
                      setStep(2);
                      setError("");
                    }}
                  >
                    ← Change source
                  </button>
                  <button
                    type="button"
                    className="import-nav-next-btn"
                    disabled={busy}
                    onClick={() => void saveRecipe()}
                  >
                    {busy ? "Saving…" : "Save to library"}
                  </button>
                </div>
              </>
            ) : null}
          </div>
        ) : null}
      </section>
    </AuthGate>
  );
}
