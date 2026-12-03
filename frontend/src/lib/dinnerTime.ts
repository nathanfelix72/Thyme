// "Usual dinner time": HH:MM strings on 15-minute steps (the backend rejects anything else).

export const DEFAULT_DINNER_TIME = "18:00";

/** 12-hour label for an HH:MM value, e.g. "18:15" -> "6:15 PM". */
export function dinnerTimeLabel(value: string): string {
  const [h, m] = value.split(":").map(Number);
  const hour12 = h % 12 === 0 ? 12 : h % 12;
  return `${hour12}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
}

/** 3:00 PM - 10:00 PM in 15-minute steps, plus the current value if it lies outside that range. */
export function dinnerTimeOptions(current?: string): { value: string; label: string }[] {
  const values: string[] = [];
  for (let minutes = 15 * 60; minutes <= 22 * 60; minutes += 15) {
    values.push(`${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`);
  }
  if (current && /^\d{2}:\d{2}$/.test(current) && !values.includes(current)) values.push(current);
  values.sort();
  return values.map((value) => ({ value, label: dinnerTimeLabel(value) }));
}
