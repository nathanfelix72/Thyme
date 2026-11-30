import { useState } from "react";
import type { FormEvent } from "react";
import { Link } from "react-router-dom";
import { apiFetch } from "../../lib/api";
import { AuthGate } from "./AuthGate";
import { errorDetail } from "./helpers";
import type { Recipe } from "./types";

type Source = "url" | "file" | "text";

const SOURCE_OPTIONS = [
  ["url", "↗", "Recipe URL", "Paste a link to a recipe page."],
  ["file", "↑", "File upload", "Use a PDF, text, or Markdown file."],
  ["text", "▤", "Paste text", "Add recipe text directly."],
] as const;

export function UploadPage() {
  const [step, setStep] = useState(1);
  const [source, setSource] = useState<Source | null>(null);
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [recipes, setRecipes] = useState<Recipe[]>([]);
  const [active, setActive] = useState(0);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");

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
      setRecipes(data);
      setActive(0);
      setStep(3);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read this recipe");
    } finally {
      setBusy(false);
    }
  }

  function updateRecipe(key: "title" | "raw_text", value: string) {
    setRecipes((current) =>
      current.map((recipe, index) =>
        index === active ? { ...recipe, [key]: value } : recipe,
      ),
    );
  }

  async function saveRecipe() {
    const recipe = recipes[active];
    if (!recipe) return;
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch("/api/recipes/import", {
        method: "POST",
        body: JSON.stringify(recipe),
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

        {step === 2 ? (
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
                  <label>
                    Recipe name
                    <input
                      value={recipes[active].title}
                      onChange={(e) => updateRecipe("title", e.target.value)}
                    />
                  </label>
                  <div className="recipe-meta">
                    {recipes[active].total_time_minutes
                      ? `${recipes[active].total_time_minutes} min`
                      : "Time not specified"}
                    {recipes[active].cuisine ? ` · ${recipes[active].cuisine}` : ""}
                    {recipes[active].servings
                      ? ` · Serves ${recipes[active].servings}`
                      : ""}
                  </div>
                  <label>
                    Ingredients and directions
                    <textarea
                      className="recipe-import-text"
                      value={recipes[active].raw_text}
                      onChange={(e) => updateRecipe("raw_text", e.target.value)}
                      rows={14}
                    />
                  </label>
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
