import { useEffect, useRef, useState } from "react";
import { apiFetch } from "../../lib/api";
import { placeholderKind, RecipePlaceholder } from "./Placeholders";

/** What the image component needs from a Recipe or a RecipeSummary. */
export type ImageSource = {
  title: string;
  tags?: string[] | null;
  dish_type?: string | null;
  dish_type_user?: string | null;
  image?: string | null;
  thumb?: string | null;
};

// Uploaded photos are private: only their owner may fetch them, and an <img> tag can't send
// the login token. So they're fetched with the normal authenticated request and shown from a
// blob URL. Results are kept per path (a path changes whenever the photo does).
const MAX_CACHED = 150;
const blobCache = new Map<string, Promise<string>>();

function loadPhoto(path: string): Promise<string> {
  const hit = blobCache.get(path);
  if (hit) return hit;
  const pending = apiFetch(path)
    .then((res) => {
      if (!res.ok) throw new Error("image unavailable");
      return res.blob();
    })
    .then((blob) => URL.createObjectURL(blob));
  pending.catch(() => blobCache.delete(path)); // don't remember failures
  blobCache.set(path, pending);
  if (blobCache.size > MAX_CACHED) {
    const oldest = blobCache.keys().next().value;
    if (oldest) {
      void blobCache.get(oldest)?.then((url) => URL.revokeObjectURL(url)).catch(() => undefined);
      blobCache.delete(oldest);
    }
  }
  return pending;
}

/**
 * A recipe's picture, or a built-in placeholder when it has none (or it fails to load).
 * Fixed aspect ratio (see .recipe-image in index.css) so nothing shifts as images arrive;
 * photos load lazily, only once they are near the screen.
 */
export function RecipeImage({ recipe, variant }: { recipe: ImageSource; variant: "thumb" | "hero" }) {
  const src = (variant === "hero" ? recipe.image : recipe.thumb) || null;
  const stored = Boolean(src && src.startsWith("/api/"));
  const box = useRef<HTMLDivElement>(null);
  const [nearScreen, setNearScreen] = useState(false);
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
    setBlobUrl(null);
  }, [src]);

  useEffect(() => {
    if (!stored || nearScreen) return;
    const node = box.current;
    if (!node || typeof IntersectionObserver === "undefined") {
      setNearScreen(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setNearScreen(true);
          observer.disconnect();
        }
      },
      { rootMargin: "200px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [stored, nearScreen]);

  useEffect(() => {
    if (!stored || !nearScreen || !src) return;
    let cancelled = false;
    loadPhoto(src)
      .then((url) => !cancelled && setBlobUrl(url))
      .catch(() => !cancelled && setFailed(true));
    return () => {
      cancelled = true;
    };
  }, [stored, nearScreen, src]);

  const shown = stored ? blobUrl : src;
  const showPhoto = Boolean(shown && !failed);
  return (
    <div ref={box} className={`recipe-image recipe-image-${variant}${showPhoto ? "" : " is-placeholder"}`}>
      {showPhoto ? (
        <img
          src={shown ?? undefined}
          alt={recipe.title}
          loading="lazy"
          decoding="async"
          referrerPolicy="no-referrer"
          onError={() => setFailed(true)}
        />
      ) : (
        <RecipePlaceholder kind={placeholderKind(recipe)} />
      )}
    </div>
  );
}
