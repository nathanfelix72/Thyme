// One small message at the bottom of the screen, with an optional Undo. Free of React.
export type Toast = { id: number; message: string; undo?: () => void };

let current: Toast | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let nextId = 1;
const listeners = new Set<() => void>();
export const TOAST_MS = 6000;

const emit = () => listeners.forEach((l) => l());

export function showToast(message: string, undo?: () => void): void {
  current = { id: nextId++, message, undo };
  clearTimeout(timer);
  timer = setTimeout(dismissToast, TOAST_MS);
  emit();
}

export function dismissToast(): void {
  current = null;
  clearTimeout(timer);
  emit();
}

export const readToast = (): Toast | null => current;

export function subscribeToast(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}
