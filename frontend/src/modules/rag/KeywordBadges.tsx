import { useLayoutEffect, useRef, useState } from "react";

export function normalizeIngredientLabel(value: string): string {
  return value
    .toLocaleLowerCase()
    .replace(/\([^)]*\)/g, " ")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim()
    .replace(/\s+/g, " ");
}

export function KeywordBadges({
  keywords,
  limit = 6,
  maxRows,
  pantryKeywords,
}: {
  keywords: string[] | undefined;
  limit?: number;
  maxRows?: number;
  pantryKeywords?: string[];
}) {
  const list = [...new Set((keywords || []).filter(Boolean))];
  const pantrySet = new Set((pantryKeywords || []).map(normalizeIngredientLabel));
  const rowRef = useRef<HTMLSpanElement>(null);
  const probeRef = useRef<HTMLSpanElement>(null);
  const [fittedCount, setFittedCount] = useState(list.length);

  useLayoutEffect(() => {
    if (!maxRows) return;
    const row = rowRef.current;
    const probe = probeRef.current;
    if (!row || !probe || !list.length) {
      setFittedCount(list.length);
      return;
    }

    function fitRows() {
      if (!row || !probe || !maxRows) return;
      const width = row.clientWidth;
      if (!width) return;
      probe.style.width = `${width}px`;
      const badgeWidths = Array.from(probe.querySelectorAll<HTMLElement>(".keyword-badge:not(.more)"))
        .map((badge) => badge.getBoundingClientRect().width);
      const moreBadge = probe.querySelector<HTMLElement>(".keyword-badge.more");
      const moreWidth = moreBadge?.getBoundingClientRect().width ?? 0;
      const gap = Number.parseFloat(getComputedStyle(probe).columnGap) || 0;

      let count = list.length;
      for (; count >= 0; count -= 1) {
        const widths = badgeWidths.slice(0, count);
        if (count < list.length) widths.push(moreWidth);
        let rows = 1;
        let used = 0;
        for (const badgeWidth of widths) {
          const next = used ? used + gap + badgeWidth : badgeWidth;
          if (used && next > width) {
            rows += 1;
            used = badgeWidth;
          } else {
            used = next;
          }
        }
        if (rows <= maxRows) break;
      }
      setFittedCount((current) => current === count ? current : count);
    }

    fitRows();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(fitRows);
    observer.observe(row);
    return () => observer.disconnect();
  }, [list.join("\u0000"), maxRows]);

  const visibleCount = maxRows ? fittedCount : Math.min(list.length, limit);
  if (!list.length) return null;
  return (
    <>
      <span className="keyword-row" ref={rowRef}>
      {list.slice(0, visibleCount).map((k) => {
        const inPantry = pantrySet.has(normalizeIngredientLabel(k));
        return (
          <span
            key={k}
            className={`keyword-badge${inPantry ? " is-in-pantry" : ""}`}
            title={inPantry ? "In your pantry" : undefined}
          >
            {k}
          </span>
        );
      })}
      {list.length > visibleCount ? (
        <span className="keyword-badge more">+</span>
      ) : null}
      </span>
      {maxRows ? (
        <span className="keyword-row keyword-row-probe" ref={probeRef} aria-hidden="true">
          {list.map((k) => <span key={k} className="keyword-badge">{k}</span>)}
          {list.length > 0 ? <span className="keyword-badge more">+</span> : null}
        </span>
      ) : null}
    </>
  );
}
