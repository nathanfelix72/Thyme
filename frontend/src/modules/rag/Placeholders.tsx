import { STICKERS, STICKER_BLOB_PATH, STICKER_VIEWBOX } from "./illustrations/Stickers";
import type { PlaceholderKind } from "./pickPlaceholder.ts";

/** Placeholder pictures for recipes without a photo: the "Sticker" illustration set. The artwork
 *  lives in illustrations/ (generated from the JSON the designer supplied); which sticker a recipe
 *  gets is decided in pickPlaceholder.ts. */
export { placeholderKind } from "./pickPlaceholder.ts";
export type { PlaceholderKind } from "./pickPlaceholder.ts";

/** Decorative: the recipe title is always shown next to it, so it is hidden from screen readers.
 *  Colors come from CSS variables (see .sticker in index.css) and follow light/dark mode. */
export function RecipePlaceholder({ kind }: { kind: PlaceholderKind }) {
  const Art = STICKERS[kind];
  return (
    <svg
      className={`recipe-image-ph sticker sticker-${kind}`}
      viewBox={STICKER_VIEWBOX}
      preserveAspectRatio="xMidYMid meet"
      aria-hidden="true"
      focusable="false"
    >
      <path d={STICKER_BLOB_PATH} className="sticker-blob" />
      <Art />
    </svg>
  );
}

/** A small sticker for the "Change illustration" grid. Decorative (its label is the text beside it). */
export function StickerIcon({ kind }: { kind: PlaceholderKind }) {
  const Art = STICKERS[kind];
  return (
    <svg className="sticker sticker-icon" viewBox={STICKER_VIEWBOX} aria-hidden="true" focusable="false">
      <path d={STICKER_BLOB_PATH} className="sticker-blob" />
      <Art />
    </svg>
  );
}
