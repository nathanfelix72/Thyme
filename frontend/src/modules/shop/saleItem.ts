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

/** The deal text plus the conditions read from the ad. */
export function dealLabel(item: SaleItem): string {
  const parts = [item.deal];
  if (item.min_quantity && item.price === null) {
    parts.push(`buy ${item.min_quantity}`);
  }
  if (item.coupon) parts.push("needs digital coupon");
  if (item.limit) parts.push(`limit ${item.limit}`);
  if (item.may_have_conditions) parts.push("may require buying several");
  return parts.filter(Boolean).join(" · ");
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

/** "Kroger 80/20 Ground Beef 1 lb, usually $6.99 (save $2.00)". */
export function productLabel(product: KrogerProduct, item: SaleItem): string {
  const parts = [`${product.name}${product.size ? ` ${product.size}` : ""}`];
  if (product.regular_price !== null) {
    let usual = `usually ${money(product.regular_price)}`;
    if (item.price !== null && product.regular_price > item.price) {
      usual += ` (save ${money(product.regular_price - item.price)})`;
    }
    parts.push(usual);
  }
  return parts.join(", ");
}

/** Whether the ad price is per pound ("/LB With Digital Coupon"). */
export function perPound(item: SaleItem): boolean {
  return /(^|\/)\s*lbs?\b/i.test(item.deal.trim());
}
