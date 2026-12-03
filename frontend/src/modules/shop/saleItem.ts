export type SaleItem = {
  id: number;
  name: string;
  brand: string;
  ad_price: number | null;
  quantity: number | null;
  price: number | null;
  deal: string;
  details: string;
  fine_print: string;
  has_details: boolean;
  image_url: string | null;
  coupon: boolean;
  min_quantity: number | null;
  limit: number | null;
  may_have_conditions: boolean;
  // Part of a deal across several items bought together; they share fine_print.
  bundle: boolean;
};

export function money(value: number): string {
  return `$${value.toFixed(2)}`;
}

/** "2 for $10.00 ($5.00 each)", "$3.99", or nothing when it isn't a plain price. */
export function priceLabel(item: SaleItem): string | null {
  if (item.ad_price !== null && item.quantity && item.quantity > 1) {
    const each = item.price !== null ? ` (${money(item.price)} each)` : "";
    return `${item.quantity} for ${money(item.ad_price)}${each}`;
  }
  if (item.price === null) return null;
  // "$5.99 each when you buy 5+" for a price that needs a minimum.
  return item.min_quantity
    ? `${money(item.price)} each when you buy ${item.min_quantity}+`
    : money(item.price);
}

export type KrogerProduct = {
  upc: string;
  name: string;
  brand: string;
  size: string;
  price: number | null;
  regular_price: number | null;
  in_stock: boolean | null;
  image_url: string | null;
  page_url: string | null;
};

/** Whether the ad price is per pound ("/LB With Digital Coupon"). */
export function perPound(item: SaleItem): boolean {
  return /(^|\/)\s*lbs?\b/i.test(item.deal.trim());
}
