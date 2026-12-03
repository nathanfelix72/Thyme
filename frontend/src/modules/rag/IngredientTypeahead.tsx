import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import { apiFetch } from "../../lib/api";

export type IngredientOption = {
  id: string;
  label: string;
  aliases: string[];
  status?: "draft" | "reviewed" | "ai_normalized" | null;
  allergens: string[];
};

/** Module-level cache — every picker on the page shares one /api/ingredients fetch. */
let optionsCache: IngredientOption[] | null = null;
let optionsPromise: Promise<IngredientOption[]> | null = null;

function loadOptions(): Promise<IngredientOption[]> {
  if (optionsCache) return Promise.resolve(optionsCache);
  if (!optionsPromise) {
    optionsPromise = apiFetch("/api/ingredients")
      .then(async (res) => {
        if (!res.ok) return [];
        const data = await res.json();
        const entries: { id: string; aliases?: string[]; status?: "draft" | "reviewed" | "ai_normalized" | null; allergens?: string[] }[] = data.ingredients || [];
        const out: IngredientOption[] = [];
        for (const entry of entries) {
          const aliases = (entry.aliases?.length ? entry.aliases : [entry.id.replace(/_/g, " ")])
            .map((alias) => alias.trim())
            .filter(Boolean);
          if (!aliases.length) continue;
          out.push({ id: entry.id, label: aliases[0], aliases, status: entry.status, allergens: entry.allergens || [] });
        }
        if (optionsCache) {
          const byId = new Map(out.map((option) => [option.id, option]));
          for (const option of optionsCache) byId.set(option.id, option);
          out.splice(0, out.length, ...byId.values());
        }
        out.sort((a, b) => a.label.localeCompare(b.label));
        optionsCache = out;
        return out;
      })
      .catch(() => []);
  }
  return optionsPromise;
}

export function useIngredientOptions(includeDrafts = false): IngredientOption[] {
  const [options, setOptions] = useState<IngredientOption[]>(
    () => (optionsCache || []).filter((option) => includeDrafts || option.status !== "draft"),
  );
  useEffect(() => {
    const apply = (all: IngredientOption[]) =>
      setOptions(all.filter((option) => includeDrafts || option.status !== "draft"));
    if (optionsCache) apply(optionsCache);
    else loadOptions().then(apply);
    const onUpdate = () => apply(optionsCache || []);
    window.addEventListener("thyme-ingredients-updated", onUpdate);
    return () => window.removeEventListener("thyme-ingredients-updated", onUpdate);
  }, [includeDrafts]);
  return options;
}

export function rememberIngredientOption(option: IngredientOption) {
  const all = optionsCache || [];
  optionsCache = [...all.filter((entry) => entry.id !== option.id), option]
    .sort((a, b) => a.label.localeCompare(b.label));
  window.dispatchEvent(new Event("thyme-ingredients-updated"));
}

export function IngredientTypeahead({
  options,
  selected,
  onChange,
  placeholder,
  disabled,
  strictSelection = false,
  valueMode = "label",
}: {
  options: IngredientOption[];
  selected: string[];
  onChange: (next: string[]) => void;
  placeholder?: string;
  disabled?: boolean;
  /** Require a selection from the controlled ingredient table. */
  strictSelection?: boolean;
  /** Return the controlled table ID instead of the selected display alias. */
  valueMode?: "label" | "id";
}) {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [highlight, setHighlight] = useState(0);
  const containerRef = useRef<HTMLDivElement>(null);

  const selectedKeys = useMemo(
    () => new Set(selected.map((s) => s.toLowerCase())),
    [selected],
  );
  const knownKeys = useMemo(
    () => new Set(options.flatMap((o) => o.aliases.map((alias) => alias.toLowerCase()))),
    [options],
  );
  const selectedIds = useMemo(
    () => new Set(selected.flatMap((value) => {
      const option = options.find((entry) => valueMode === "id" ? entry.id === value : entry.aliases.some((alias) => alias.toLowerCase() === value.toLowerCase()));
      return option ? [option.id] : [];
    })),
    [options, selected, valueMode],
  );

  const matches = useMemo(() => {
    const needle = text.trim().toLowerCase();
    if (!needle) return [];
    return options
      .filter((o) => !selectedKeys.has(o.label.toLowerCase()) && !selectedIds.has(o.id))
      .filter((o) => o.aliases.some((alias) => alias.toLowerCase().includes(needle)))
      .slice(0, 8);
  }, [options, text, selectedKeys, selectedIds]);

  function addPill(label: string) {
    const clean = label.trim();
    const option = options.find((entry) => entry.aliases.some((alias) => alias.toLowerCase() === clean.toLowerCase()));
    if (!clean || selectedKeys.has(clean.toLowerCase()) || (option && selectedIds.has(option.id))) {
      setText("");
      setOpen(false);
      return;
    }
    onChange([...selected, valueMode === "id" && option ? option.id : option?.label || clean]);
    setText("");
    setOpen(false);
    setHighlight(0);
  }

  function removePill(label: string) {
    onChange(selected.filter((s) => s !== label));
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Enter" || e.key === "," || e.key === ";") {
      e.preventDefault();
      if (open && matches[highlight]) addPill(matches[highlight].label);
      else if (text.trim() && !strictSelection) addPill(text);
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setOpen(true);
      setHighlight((h) => Math.min(h + 1, Math.max(matches.length - 1, 0)));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setHighlight((h) => Math.max(h - 1, 0));
    } else if (e.key === "Backspace" && !text && selected.length > 0) {
      removePill(selected[selected.length - 1]);
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  }

  return (
    <div className="ingredient-picker" ref={containerRef}>
      <div className={`ingredient-pill-row ${disabled ? "disabled" : ""}`}>
        {selected.map((value) => {
          const matched = options.find((option) => valueMode === "id" ? option.id === value : option.aliases.some((alias) => alias.toLowerCase() === value.toLowerCase()));
          const label = matched?.label || value;
          const known = Boolean(matched) || knownKeys.has(label.toLowerCase());
          return (
            <span
              key={value}
              className={`ingredient-pill ${known ? "known" : "unknown"}`}
              title={known ? "Verified ingredient from your ingredient list" : "Not in your ingredients table — used as free text"}
            >
              {label}
              {!disabled ? (
                <button
                  type="button"
                  aria-label={`Remove ${label}`}
                  onClick={() => removePill(value)}
                >
                  ×
                </button>
              ) : null}
            </span>
          );
        })}
        <input
          value={text}
          disabled={disabled}
          placeholder={selected.length ? "" : placeholder}
          onChange={(e) => {
            setText(e.target.value);
            setOpen(true);
            setHighlight(0);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => window.setTimeout(() => setOpen(false), 120)}
          onKeyDown={onKeyDown}
        />
      </div>
      {open && matches.length > 0 ? (
        <ul className="ingredient-dropdown">
          {matches.map((m, i) => (
            <li key={`${m.id}-${m.label}`}>
              <button
                type="button"
                className={i === highlight ? "active" : undefined}
                onMouseDown={(e) => {
                  e.preventDefault();
                  addPill(m.label);
                }}
              >
                {m.label}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {strictSelection && open && text.trim() && matches.length === 0 ? (
        <p className="ingredient-no-match">Choose an ingredient from the list to add a filter.</p>
      ) : null}
    </div>
  );
}
