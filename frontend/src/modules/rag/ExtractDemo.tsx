import { useState } from "react";
import { apiFetch } from "../../lib/api";

const SAMPLE_TEXT = `Grandma's weeknight pasta is the dinner we fall back on when the week has
gotten away from us — fast, forgiving, and built from things that are almost
always already in the pantry.

INGREDIENTS
- 8 oz spaghetti
- 2-3 tbsp olive oil
- 3 cloves garlic, minced
- 1 1/2 cups cherry tomatoes, halved
- 1 tbsp Worcestershire sauce
- salt, to taste
- 1/4 cup tamarind paste
- 1/2 cup grated parmesan`;

type Quantity = { min: number; max: number };

type EvidenceItem = { index: number; raw_text: string; passed: boolean };

type Attempt = {
  attempt: number;
  llm_output: unknown;
  parsing_error: string | null;
  evidence: EvidenceItem[];
};

type IngredientRow = {
  raw_text: string;
  llm_name: string | null;
  ingredient_id: string | null;
  matched_by: string | null;
  quantity: Quantity | null;
  unit: string | null;
  allergens: string[];
  flags: string[];
};

type PreviewResult = {
  source_text: string;
  llm_output: unknown;
  attempts: Attempt[];
  evidence: EvidenceItem[];
  ingredients: IngredientRow[];
  recipe: {
    title: string | null;
    allergens: string[];
    needs_check: string[];
    [key: string]: unknown;
  };
  stats: {
    provider: string;
    model: string | null;
    seconds: number;
    input_tokens: number | null;
    output_tokens: number | null;
    attempts: number;
  };
};

const styles: Record<string, React.CSSProperties> = {
  page: { padding: "1.5rem", display: "flex", flexDirection: "column", gap: "1rem" },
  controls: { display: "flex", gap: "0.5rem", flexWrap: "wrap" },
  textarea: {
    width: "100%",
    minHeight: 180,
    fontFamily: "monospace",
    fontSize: "0.85rem",
    padding: "0.75rem",
    boxSizing: "border-box",
  },
  button: {
    padding: "0.5rem 1rem",
    cursor: "pointer",
  },
  error: {
    color: "#b00020",
    background: "#fdecea",
    padding: "0.75rem",
    borderRadius: 4,
    whiteSpace: "pre-wrap",
  },
  columns: {
    display: "grid",
    gridTemplateColumns: "1fr 1fr 1.3fr",
    gap: "1rem",
    alignItems: "start",
  },
  column: {
    border: "1px solid #ddd",
    borderRadius: 6,
    padding: "0.75rem",
    minHeight: 200,
  },
  columnTitle: { fontWeight: 600, marginBottom: "0.5rem" },
  pre: {
    fontSize: "0.75rem",
    whiteSpace: "pre-wrap",
    wordBreak: "break-word",
    maxHeight: 500,
    overflow: "auto",
    background: "#f7f7f7",
    padding: "0.5rem",
  },
  table: { width: "100%", borderCollapse: "collapse", fontSize: "0.8rem" },
  th: { textAlign: "left", borderBottom: "1px solid #ccc", padding: "0.25rem" },
  td: { borderBottom: "1px solid #eee", padding: "0.25rem", verticalAlign: "top" },
  amberRow: { background: "#fff3cd" },
  chip: {
    display: "inline-block",
    background: "#eee",
    borderRadius: 12,
    padding: "0.1rem 0.6rem",
    fontSize: "0.75rem",
    marginRight: "0.25rem",
    marginBottom: "0.25rem",
  },
  footer: { fontSize: "0.8rem", color: "#555", marginTop: "0.5rem" },
};

function quantityText(q: Quantity | null): string {
  if (!q) return "—";
  return q.min === q.max ? String(q.min) : `${q.min}-${q.max}`;
}

function isAmber(row: IngredientRow): boolean {
  return row.ingredient_id === null || row.flags.includes("unverified_evidence") || row.flags.includes("unparseable_quantity");
}

export function ExtractDemo() {
  const [text, setText] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<PreviewResult | null>(null);

  async function handleExtract() {
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      const res = await apiFetch("/api/recipes/extract-preview", {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `Request failed (${res.status})`);
      }
      const data = (await res.json()) as PreviewResult;
      setResult(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <section style={styles.page}>
      <h1>Extraction demo</h1>
      <p>
        Paste one recipe. The LLM extracts it into structured data; the table below
        shows what the LLM wrote vs. what code added (ingredient id, allergens,
        parsed quantity).
      </p>

      <textarea
        style={styles.textarea}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="Paste a recipe's text here…"
      />

      <div style={styles.controls}>
        <button style={styles.button} onClick={() => setText(SAMPLE_TEXT)}>
          Load sample
        </button>
        <button style={styles.button} onClick={handleExtract} disabled={loading || !text.trim()}>
          {loading ? "Extracting…" : "Extract"}
        </button>
      </div>

      {error && <div style={styles.error}>{error}</div>}

      {result && (
        <>
          <div style={styles.columns}>
            <div style={styles.column}>
              <div style={styles.columnTitle}>1. Source text</div>
              <pre style={styles.pre}>{result.source_text}</pre>
            </div>

            <div style={styles.column}>
              <div style={styles.columnTitle}>2. Raw LLM output</div>
              <pre style={styles.pre}>{JSON.stringify(result.llm_output, null, 2)}</pre>
            </div>

            <div style={styles.column}>
              <div style={styles.columnTitle}>3. Final record (code-built)</div>
              <div style={{ overflowX: "auto" }}>
                <table style={styles.table}>
                  <thead>
                    <tr>
                      <th style={styles.th}>raw line</th>
                      <th style={styles.th}>ingredient_id</th>
                      <th style={styles.th}>qty</th>
                      <th style={styles.th}>unit</th>
                      <th style={styles.th}>allergens</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.ingredients.map((row, i) => (
                      <tr key={i} style={isAmber(row) ? styles.amberRow : undefined}>
                        <td style={styles.td}>{row.raw_text}</td>
                        <td style={styles.td}>{row.ingredient_id ?? "—"}</td>
                        <td style={styles.td}>{quantityText(row.quantity)}</td>
                        <td style={styles.td}>{row.unit ?? "—"}</td>
                        <td style={styles.td}>{row.allergens.join(", ") || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div style={{ marginTop: "0.75rem" }}>
                {result.recipe.allergens.map((a) => (
                  <span key={a} style={styles.chip}>
                    {a}
                  </span>
                ))}
              </div>

              {result.recipe.needs_check.length > 0 && (
                <div style={{ marginTop: "0.75rem" }}>
                  <strong>Needs check:</strong>
                  <ul>
                    {result.recipe.needs_check.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                </div>
              )}

              <div style={styles.footer}>
                model: {result.stats.model ?? "—"} ({result.stats.provider}) · {result.stats.seconds}s ·{" "}
                {result.stats.input_tokens ?? "?"} in / {result.stats.output_tokens ?? "?"} out tokens ·{" "}
                {result.stats.attempts} attempt{result.stats.attempts === 1 ? "" : "s"}
              </div>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
