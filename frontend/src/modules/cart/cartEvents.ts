/** Fired whenever the Thyme cart may have changed, so the nav count refreshes. */
export const CART_CHANGED_EVENT = "thyme:cart-changed";

export function notifyCartChanged(): void {
  window.dispatchEvent(new Event(CART_CHANGED_EVENT));
}
