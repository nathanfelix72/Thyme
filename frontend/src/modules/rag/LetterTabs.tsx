import { useEffect, useMemo, useState } from "react";

/** First letter A–Z of a title, or "#" for anything else (digits, punctuation, emoji). */
export function letterKey(title: string): string {
  const ch = (title || "").trim().charAt(0).toUpperCase();
  return ch >= "A" && ch <= "Z" ? ch : "#";
}

export const LETTERS = [
  "All",
  "#",
  ..."ABCDEFGHIJKLMNOPQRSTUVWXYZ".split(""),
] as const;

/**
 * The recipe box's letter drawers. Pass the list AFTER every other filter: counts and
 * the letter filter are computed from it, and a letter that no longer has any recipes
 * falls back to "All". Each caller gets its own selected letter.
 */
export function useLetterTab<T>(items: T[], titleOf: (item: T) => string) {
  const [letter, setLetter] = useState<string>("All");

  const counts = useMemo(() => {
    const result: Record<string, number> = { All: items.length };
    for (const item of items) {
      const key = letterKey(titleOf(item));
      result[key] = (result[key] || 0) + 1;
    }
    return result;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items]);

  const visible = useMemo(
    () => (letter === "All" ? items : items.filter((item) => letterKey(titleOf(item)) === letter)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [items, letter],
  );

  useEffect(() => {
    if (letter === "All") return;
    if ((counts[letter] || 0) === 0) setLetter("All");
  }, [counts, letter]);

  return {
    letter,
    setLetter,
    counts,
    visible,
    label: letter === "All" ? "All cards" : `Drawer ${letter}`,
  };
}

export function LetterTabs({
  counts,
  value,
  onChange,
}: {
  counts: Record<string, number>;
  value: string;
  onChange: (letter: string) => void;
}) {
  return (
    <div className="recipe-box-tabs" role="tablist" aria-label="Letter drawers">
      {LETTERS.map((letter) => {
        const count = counts[letter] || 0;
        const disabled = letter !== "All" && count === 0;
        return (
          <button
            key={letter}
            type="button"
            role="tab"
            aria-selected={value === letter}
            disabled={disabled}
            className={value === letter ? "recipe-box-tab is-active" : "recipe-box-tab"}
            onClick={() => onChange(letter)}
            title={disabled ? `No cards for ${letter}` : `${letter} (${count})`}
          >
            <span>{letter === "All" ? "∗" : letter}</span>
          </button>
        );
      })}
    </div>
  );
}
