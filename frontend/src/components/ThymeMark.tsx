/** Thyme-leaf clock logo. Colors come from the theme variables. */
export function ThymeMark() {
  const leaf = (
    <>
      <path
        d="M32 32 C38.5 28 40 17 36 9 C34.5 6 31 5 29 7.5 C25 12 24.5 24 32 32 Z"
        fill="var(--citrus)"
      />
      <path
        d="M31.8 29 C31 21 31.5 13.5 33.5 8.5"
        stroke="var(--leaf-deep)"
        strokeWidth="1.5"
        strokeLinecap="round"
        fill="none"
      />
    </>
  );
  return (
    <svg className="brand-mark" viewBox="0 0 64 64" aria-hidden="true" focusable="false">
      <circle cx="32" cy="32" r="30" fill="var(--leaf-deep)" />
      <g>{leaf}</g>
      <g transform="rotate(120 32 32)">{leaf}</g>
      <circle cx="32" cy="32" r="2.6" fill="var(--leaf-deep)" />
    </svg>
  );
}
