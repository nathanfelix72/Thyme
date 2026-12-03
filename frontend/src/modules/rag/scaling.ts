// Scaling a recipe's ingredient quantities for a different number of servings. Display only: the stored
// recipe is never changed. Quantities come as the matcher split them ("1 1/2", "1½", "½", "2-3", "1.5");
// anything we can't read (a pinch, to taste, 1 (14 oz) can) is left exactly as written.

const GLYPHS: Record<string, number> = {
  "¼": 1 / 4, "½": 1 / 2, "¾": 3 / 4, "⅓": 1 / 3, "⅔": 2 / 3, "⅛": 1 / 8, "⅜": 3 / 8, "⅝": 5 / 8, "⅞": 7 / 8,
  "⅕": 1 / 5, "⅖": 2 / 5, "⅗": 3 / 5, "⅘": 4 / 5, "⅙": 1 / 6, "⅚": 5 / 6,
};
// Fractions we show, nearest wins.
const SHOWN: [number, string][] = [
  [0, ""], [1 / 8, "⅛"], [1 / 4, "¼"], [1 / 3, "⅓"], [3 / 8, "⅜"], [1 / 2, "½"], [5 / 8, "⅝"], [2 / 3, "⅔"], [3 / 4, "¾"], [7 / 8, "⅞"], [1, ""],
];
const GLYPH_CLASS = Object.keys(GLYPHS).join("");

/** One number: "2", "1.5", "1/2", "1 1/2", "1½", "½", "1-1/2". null if it isn't one. */
function parseSingle(raw: string): number | null {
  const text = raw.trim().replace(/\s+/g, " ");
  if (!text) return null;
  if (/^\d+(\.\d+)?$/.test(text) || /^\.\d+$/.test(text)) return Number(text);
  let match = text.match(new RegExp(`^(\\d+)?\\s*([${GLYPH_CLASS}])$`));
  if (match) return Number(match[1] ?? 0) + GLYPHS[match[2]];
  match = text.match(/^(?:(\d+)[\s-]+)?(\d+)\s*\/\s*(\d+)$/);
  if (match && Number(match[3]) > 0) return Number(match[1] ?? 0) + Number(match[2]) / Number(match[3]);
  return null;
}

export type ParsedQuantity = { values: number[]; separator: string } | null;

/** One number, or a range ("2-3", "2 to 3"). */
export function parseQuantity(text: string | null | undefined): ParsedQuantity {
  if (!text || !text.trim()) return null;
  const single = parseSingle(text);
  if (single !== null) return { values: [single], separator: "" };
  const range = text.trim().match(/^(.+?)\s*(–|—|-|\bto\b)\s*(.+)$/i);
  if (range) {
    const [lo, hi] = [parseSingle(range[1]), parseSingle(range[3])];
    if (lo !== null && hi !== null && hi >= lo) return { values: [lo, hi], separator: range[2].toLowerCase() === "to" ? " to " : "–" };
  }
  return null;
}

/** 1⅓, 2½, ¾ ...: whole numbers and the nearest of the usual fractions; big amounts round (half, then whole). */
export function formatQuantity(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0";
  if (value >= 20) return String(Math.round(value));
  if (value >= 10) return formatQuantity10(value);
  let whole = Math.floor(value);
  const fraction = value - whole;
  const [nearest, shown] = SHOWN.reduce((best, entry) => (Math.abs(entry[0] - fraction) < Math.abs(best[0] - fraction) ? entry : best));
  let glyph = shown;
  if (nearest === 1) { whole += 1; glyph = ""; }
  if (whole === 0 && !glyph) glyph = "⅛";  // never round a real amount down to nothing
  return `${whole > 0 ? whole : ""}${glyph}`;
}

function formatQuantity10(value: number): string {
  const half = Math.round(value * 2) / 2;
  return Number.isInteger(half) ? String(half) : `${Math.floor(half)}½`;
}

/** "1 1/2" scaled by 2 -> "3". Text we can't read comes back unchanged; null stays null. */
export function scaleQuantity(text: string | null | undefined, factor: number): string | null {
  if (text == null) return null;
  if (factor === 1) return text;
  const parsed = parseQuantity(text);
  if (!parsed) return text;
  return parsed.values.map((v) => formatQuantity(v * factor)).join(parsed.separator);
}

type Scalable = {
  quantity: string | null;
  alternate_quantity?: string | null;
  alternatives?: { quantity?: string | null }[];
};

/** A copy of the ingredient with its quantities (including the alternate measurement and substitutes) scaled. */
export function scaleIngredient<T extends Scalable>(ingredient: T, factor: number): T {
  if (factor === 1) return ingredient;
  return {
    ...ingredient,
    quantity: scaleQuantity(ingredient.quantity, factor),
    ...(ingredient.alternate_quantity !== undefined ? { alternate_quantity: scaleQuantity(ingredient.alternate_quantity, factor) } : {}),
    ...(ingredient.alternatives ? { alternatives: ingredient.alternatives.map((alt) => ({ ...alt, quantity: scaleQuantity(alt.quantity ?? null, factor) })) } : {}),
  };
}

export function scaleFactor(target: number | null | undefined, base: number | null | undefined): number {
  return target && base && target > 0 && base > 0 ? target / base : 1;
}

/** "×1.5", "×2", "×0.5", "×1.33" */
export function formatFactor(factor: number): string {
  return `×${Number(factor.toFixed(2))}`;
}

/** "Scaled for 6 (×1.5)" — or null when the recipe is shown as written. */
export function scaledLabel(target: number | null | undefined, base: number | null | undefined): string | null {
  const factor = scaleFactor(target, base);
  return target && Math.abs(factor - 1) > 0.0001 ? `Scaled for ${target} (${formatFactor(factor)})` : null;
}
