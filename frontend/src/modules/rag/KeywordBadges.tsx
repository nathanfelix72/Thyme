export function KeywordBadges({
  keywords,
  limit = 6,
}: {
  keywords: string[] | undefined;
  limit?: number;
}) {
  const list = [...new Set((keywords || []).filter(Boolean))].slice(0, limit);  // a keyword listed twice must not be a duplicate React key
  if (!list.length) return null;
  return (
    <span className="keyword-row">
      {list.map((k) => (
        <span key={k} className="keyword-badge">
          {k}
        </span>
      ))}
      {(keywords || []).length > limit ? (
        <span className="keyword-badge more">+</span>
      ) : null}
    </span>
  );
}
