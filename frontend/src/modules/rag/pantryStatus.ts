/** The line under a Find result when "Only recipes I can make with my pantry" is on. */
export function pantryStatus(missing: string[]): string {
  return missing.length === 0 ? "You have everything" : `Missing: ${missing.join(", ")}`;
}
