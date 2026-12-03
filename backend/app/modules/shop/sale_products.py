"""Find the Kroger products behind weekly-ad deals, in plain code.

Each ad item is looked up once per store, and the result is shared by the
Weekly Ad page, Recipes on sale and the Shop dialog. A tile can name
several products ("Coca-Cola, Pepsi or 7UP"); only the first is searched
ahead of time, the rest the first time someone opens Shop for that deal.
A candidate is kept when it is in stock, its brand fits the ad and its
size fits the ad's size range; the rest are ranked by words shared with
the ad text, sold at the ad price now, on promo.

A recipe matched to a deal uses the products whose names fit its product
("ground beef"); only when none do is the AI's search term looked up too,
and kept with the deal.

Kroger rarely shows weekly-ad prices, so the ad price stays the Flipp one;
Kroger gives the regular price, so savings = regular - ad price.

Results are per store and per ad (not per user), saved until the ad ends
and looked up again after a day.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from app.modules.shared import config
from app.modules.shop import kroger_client
from app.modules.shop.schemas import (
    KrogerProduct,
    RecipeOnSale,
    SaleItem,
    SaleMatch,
    WeeklyAd,
)

logger = logging.getLogger(__name__)

PER_DEAL = 3
_SEARCH_LIMIT = 25
_WORKERS = 6
_REFRESH_SECONDS = 24 * 60 * 60
_RETRY_SECONDS = 30 * 60
_SIZE_SLACK = 0.05
# A regular price more than this many times the ad price isn't trusted.
_MAX_DISCOUNT_RATIO = 3.0

_lock = threading.Lock()
_memory: dict[str, "_Lookup"] = {}


# --- choosing products -------------------------------------------------------

def _plain_words(text: str) -> set[str]:
    """Words with accents, apostrophes and marks dropped: "Smith's™" ->
    "smiths", "Jalapeños" -> "jalapenos"."""
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"['’`®™]", "", text)
    return set(re.findall(r"[a-z0-9]+", text))


_NOT_NAME = frozenset(
    "or and the with of a for select varieties fl oz lb lbs ct pk ea each".split()
)


def name_words(text: str) -> set[str]:
    """Words for comparing product names, roughly singular. Numbers and
    size words count ("80" in "80% lean" and "80/20"; "medium")."""
    out = set()
    for word in _plain_words(text) - _NOT_NAME:
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("oes") and len(word) > 4:
            word = word[:-2]
        elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
            word = word[:-1]
        out.add(word)
    return out


# Units that can be compared, each turned into a base amount. fl oz and oz
# are treated alike: stores label the same pint both ways.
_UNITS = {
    "oz": ("oz", 1.0), "ozs": ("oz", 1.0), "ounce": ("oz", 1.0), "ounces": ("oz", 1.0),
    "floz": ("oz", 1.0), "lb": ("oz", 16.0), "lbs": ("oz", 16.0), "pound": ("oz", 16.0),
    "pounds": ("oz", 16.0), "gal": ("oz", 128.0), "gallon": ("oz", 128.0),
    "pt": ("oz", 16.0), "pint": ("oz", 16.0), "ct": ("ct", 1.0), "pk": ("ct", 1.0),
    "count": ("ct", 1.0),
}
_SIZE_RE = re.compile(
    r"(\d+(?:\.\d+)?|\.\d+)(?:\s*-\s*(\d+(?:\.\d+)?))?\s*"
    r"(fl\.?\s*oz|ozs?|ounces?|lbs?|pounds?|gal(?:lon)?|pt|pint|ct|count|pk)\b",
    re.IGNORECASE,
)


def sizes(text: str) -> list[tuple[str, float, float]]:
    """(unit kind, low, high) for each size in the text."""
    text = text.casefold().replace("half gallon", "64 oz").replace("1/2 gal", "64 oz")
    out = []
    for low, high, unit in _SIZE_RE.findall(text):
        kind, factor = _UNITS[re.sub(r"[\s.]", "", unit)]
        out.append((kind, float(low) * factor, float(high or low) * factor))
    return out


def size_fits(wanted: list[tuple[str, float, float]], got: str) -> bool:
    """False only when the sizes can be compared and none fits the range."""
    have = sizes(got)
    pairs = [(lo, hi, amount) for kind, lo, hi in wanted for k, amount, _ in have if k == kind]
    if not pairs:
        return True
    return any(lo * (1 - _SIZE_SLACK) <= amount <= hi * (1 + _SIZE_SLACK) for lo, hi, amount in pairs)


def per_pound(item: SaleItem) -> bool:
    """Whether the ad price is per pound ("/LB With Digital Coupon")."""
    return bool(re.search(r"(^|/)\s*lbs?\b", item.deal.casefold().strip()))


def pounds(size: str) -> float | None:
    """A product's weight in pounds: "3 lb" -> 3, "12 oz" -> 0.75.
    Sold by weight or unlabeled -> 1 (Kroger prices those per pound).
    None when only a count is given ("4 ct")."""
    found = [(kind, amount) for kind, amount, _ in sizes(size)]
    weights = [amount for kind, amount in found if kind == "oz"]
    if weights:
        return weights[-1] / 16
    if any(kind == "ct" for kind, _ in found):
        return None
    return 1.0


def _count(text: str) -> float | None:
    counts = [amount for kind, amount, _ in sizes(text) if kind == "ct"]
    return counts[0] if counts else None


def is_multipack(item: SaleItem, product: KrogerProduct) -> bool:
    """A pack of several when the ad names no count (a 4-pack of yogurt
    for a $1 cup)."""
    count = _count(product.size)
    return count is not None and count > 1 and _count(item.details) is None


def ad_text_for(item: SaleItem, term: str) -> str:
    """The part of the ad describing the product the term is for: a tile
    can be "Arrowhead Water ... or Dave's Killer Bread, 20.5 oz"."""
    parts = re.split(r"\bor\b", f"{item.name} | {item.details}", flags=re.IGNORECASE)
    want = _plain_words(term)
    return max(parts, key=lambda part: len(_plain_words(part) & want))


def brand_fits(item: SaleItem, term: str, product: KrogerProduct) -> bool:
    """With a brand in the ad, the product's brand must share a word with
    the ad's brands or the search term. No brand in the ad: anything goes."""
    if not item.brand.strip():
        return True
    allowed = _plain_words(item.brand.replace("|", " ")) | _plain_words(term)
    return bool(_plain_words(product.brand or product.name) & allowed)


def choose(
    item: SaleItem, term: str, found: list[KrogerProduct], limit: int | None = PER_DEAL
) -> list[KrogerProduct]:
    """The best few products for one deal, best first (all with no limit)."""
    text = ad_text_for(item, term)
    # A tile like "Kroger or Private Selection Bacon" keeps its size in the
    # details, not in the part of the name the term picked.
    wanted = sizes(text) or sizes(item.details)
    ad_words = name_words(f"{text} {term}")
    kept = [
        p for p in found
        if p.in_stock is not False
        and brand_fits(item, term, p)
        and size_fits(wanted, p.size)
    ]

    def rank(p: KrogerProduct) -> tuple[int, bool, bool, bool]:
        at_ad_price = (
            item.price is not None and p.price is not None
            and abs(p.price - item.price) < 0.015
        )
        on_promo = bool(p.price and p.regular_price and p.price < p.regular_price)
        return (
            len(name_words(p.name) & ad_words),
            not is_multipack(item, p),
            at_ad_price,
            on_promo,
        )

    kept.sort(key=rank, reverse=True)  # stable: Kroger's order breaks ties
    unique = {p.upc: p for p in reversed(kept)}
    return [p for p in kept if unique.pop(p.upc, None)][:limit]


def find(item: SaleItem, term: str, location_id: str) -> list[KrogerProduct]:
    """Search Kroger for one deal. A term Kroger can't use ("m ms candy")
    falls back to the ad's own product words."""
    found = kroger_client.search_products(term, location_id, limit=_SEARCH_LIMIT) if len(
        term.replace(" ", "")
    ) >= 3 else []
    chosen = choose(item, term, found, limit=None)
    if chosen:
        return chosen
    text = ad_text_for(item, term).split("|")[0]
    words = [w for w in re.findall(r"[a-z]+", text.casefold()) if len(w) > 2]
    fallback = " ".join(words[:4])
    if fallback and fallback != term:
        return choose(item, term, kroger_client.search_products(
            fallback, location_id, limit=_SEARCH_LIMIT
        ), limit=None)
    return []


# --- saved products per deal ---------------------------------------------------

class _Found(BaseModel):
    """What one store has for one ad item."""

    at: float  # time.time() of the first lookup
    # Fitting products for each product the tile names (shop_terms order),
    # as far as searched: the first ahead of time, the rest on Shop.
    per_term: list[list[KrogerProduct]] = Field(default_factory=list)
    complete: bool = False  # every product the tile names was searched
    # In stock from the first search: offered in Shop when nothing fits.
    first: list[KrogerProduct] = Field(default_factory=list)
    # A recipe's AI search term -> fitting products, for products the tile
    # search didn't find (Pepsi on a "Coca-Cola, Pepsi or 7UP" tile).
    extra: dict[str, list[KrogerProduct]] = Field(default_factory=dict)

    def fits(self) -> list[KrogerProduct]:
        """Every fitting product, taking turns between the tile's products
        so "Doritos ... or Cheetos" shows some of each."""
        longest = max((len(p) for p in self.per_term), default=0)
        return _unique([
            products[n] for n in range(longest)
            for products in self.per_term if n < len(products)
        ])


@dataclass
class _Lookup:
    """Every deal's products at one store, for one ad."""

    found: dict[str, _Found] = field(default_factory=dict)  # by str(item id)
    running: bool = False
    failed: bool = False
    last_attempt: float = 0.0


def _spawn(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _cache_dir() -> Path:
    return Path(config.DATA_DIR) / "flipp" / "products"


def _lookup_key(ad: WeeklyAd, location_id: str) -> str:
    # v2: one record per ad item (v1 files, one per search term, are
    # ignored and deleted when their ad ends).
    return f"{ad.flyer_id}-{re.sub(r'[^0-9A-Za-z]', '', location_id)}-v2"


def _read_cache(key: str) -> dict[str, _Found]:
    try:
        saved = json.loads((_cache_dir() / f"{key}.json").read_text(encoding="utf-8"))
        return {k: _Found(**v) for k, v in saved["found"].items()}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _write_cache(key: str, valid_to: str, found: dict[str, _Found]) -> None:
    folder = _cache_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        for path in folder.glob("*.json"):
            try:
                end = datetime.fromisoformat(
                    json.loads(path.read_text(encoding="utf-8"))["valid_to"]
                )
            except (OSError, ValueError, KeyError, TypeError):
                end = None
            if end is None or end < now:
                path.unlink(missing_ok=True)
        payload = {
            "valid_to": valid_to,
            "found": {k: v.model_dump() for k, v in found.items()},
        }
        # Write then rename, so a reader never sees half a file (the Shop
        # dialog and the background lookup can both save).
        part = folder / f"{key}.json.part{threading.get_ident()}"
        part.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(part, folder / f"{key}.json")
    except OSError:
        logger.warning("could not save sale products %s", key, exc_info=True)


def _run_for(key: str) -> _Lookup:
    """The store's lookup, from memory or disk. Call with the lock held."""
    run = _memory.get(key)
    if run is None:
        run = _Lookup(found=_read_cache(key))
        _memory[key] = run
    return run


def _search_tile_term(
    item: SaleItem, term: str, backup: str | None, location_id: str
) -> tuple[list[KrogerProduct], list[KrogerProduct]]:
    """(fitting products, everything in stock) for one product the tile
    names, trying the backup words when the term finds nothing that fits."""
    found = kroger_client.search_products(term, location_id, limit=50)
    fits = choose(item, term, found, limit=None)
    if not fits and backup:
        found = kroger_client.search_products(backup, location_id, limit=50)
        fits = choose(item, backup, found, limit=None)
    return fits, [p for p in found if p.in_stock is not False]


def _first_lookup(item: SaleItem, location_id: str) -> _Found:
    """Search the first product the tile names (done ahead of time)."""
    terms = shop_terms(item)
    if not terms:
        return _Found(at=time.time(), complete=True)
    fits, stock = _search_tile_term(item, *terms[0], location_id)
    return _Found(at=time.time(), per_term=[fits], first=stock, complete=len(terms) == 1)


def _finish_lookup(item: SaleItem, found: _Found, location_id: str) -> _Found:
    """Search the rest of the products the tile names (done on Shop)."""
    per_term = list(found.per_term)
    for term, backup in shop_terms(item)[len(per_term):]:
        per_term.append(_search_tile_term(item, term, backup, location_id)[0])
    return found.model_copy(update={"per_term": per_term, "complete": True})


def _for_term(item: SaleItem, found: _Found, term: str) -> list[KrogerProduct] | None:
    """The deal's products for a recipe's AI search term, best first: those
    whose names have the term's product words ("pepsi"), then the rest.
    None when no saved product fits the term yet, so it needs its own search."""
    fits = found.fits()
    # A single brand says nothing about which product ("tillamook cheese"
    # is any Tillamook cheese); on a tile of several brands it does.
    brand = "" if "|" in item.brand else item.brand
    want = name_words(term) - name_words(brand)
    if not want:
        return fits  # the term is just the brand: any of the deal's products
    named = [p for p in fits if name_words(p.name) & want]
    if named:
        return _unique(named + fits)
    if term in found.extra:
        return found.extra[term] or fits
    return None


def _lookup_all(
    run: _Lookup, key: str, location_id: str,
    todo: list[tuple[SaleItem, str | None]], valid_to: str,
) -> None:
    """Each job is (item, None) for the tile's first product, or (item,
    term) for a recipe's AI term on a deal already looked up."""
    failed = False

    def one(job: tuple[SaleItem, str | None]) -> None:
        nonlocal failed
        item, term = job
        try:
            if term is None:
                new = _first_lookup(item, location_id)
            else:
                products = find(item, term, location_id)
        except kroger_client.KrogerError as exc:
            logger.warning("Kroger lookup failed for %r: %s", term or item.name, exc)
            failed = True
            return
        except Exception:  # anything unexpected also waits before retrying
            logger.exception("Kroger lookup broke for %r", term or item.name)
            failed = True
            return
        with _lock:
            if term is None:
                run.found[str(item.id)] = new
            elif (old := run.found.get(str(item.id))) is not None:
                run.found[str(item.id)] = old.model_copy(
                    update={"extra": {**old.extra, term: products}}
                )

    try:
        with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
            list(pool.map(one, todo))
    finally:
        with _lock:
            run.running = False
            run.failed = failed
            run.last_attempt = time.monotonic()
            found = dict(run.found)
        _write_cache(key, valid_to, found)


def _products(
    location_id: str,
    ad: WeeklyAd,
    wanted: dict[int, tuple[SaleItem, str | None]],
    also: list[tuple[SaleItem, str]] = (),
) -> tuple[dict[int, list[KrogerProduct]], bool]:
    """The best few products for each wanted (item, AI term or None), by
    item id, and whether more are still being looked up. Starts lookups
    as needed. `also` are more (item, AI term) to look up and save, for
    ingredients bought as another product on the tile; not returned."""
    if not kroger_client.configured():
        return {}, False
    key = _lookup_key(ad, location_id)
    now = time.time()
    out: dict[int, list[KrogerProduct]] = {}
    todo: list[tuple[SaleItem, str | None]] = []
    with _lock:
        run = _run_for(key)
        for item_id, (item, term) in wanted.items():
            found = run.found.get(str(item_id))
            if found is None or now - found.at > _REFRESH_SECONDS:
                todo.append((item, None))
                if found is None:
                    continue
            picked = found.fits() if term is None else _for_term(item, found, term)
            if picked is None:
                todo.append((item, term))
                picked = []  # the tile's products may be the wrong ones
            if picked:
                out[item_id] = picked[:PER_DEAL]
        for item, term in also:
            found = run.found.get(str(item.id))
            # No record yet: the tile's own lookup comes first.
            if found is not None and _for_term(item, found, term) is None:
                todo.append((item, term))
        # After a failed lookup, wait before asking Kroger again.
        due = not run.failed or time.monotonic() >= run.last_attempt + _RETRY_SECONDS
        start = bool(todo) and not run.running and due
        if start:
            run.running = True
        loading = run.running
    if start:
        _spawn(lambda: _lookup_all(run, key, location_id, todo, ad.valid_to))
    return out, loading


def products_for(
    location_id: str, ad: WeeklyAd, matches: list[SaleMatch]
) -> tuple[dict[int, list[KrogerProduct]], bool]:
    """Kroger products for each matched deal, the ones fitting the
    recipe's product first. Ingredients bought as another product on the
    tile have their own terms looked up too, for saved_products."""
    matched = [m for m in matches if m.status == "matched" and m.search_term]
    also = [
        (m.item, term)
        for m in matched
        for term in dict.fromkeys(m.terms.values())
        if term and term != m.search_term
    ]
    return _products(
        location_id, ad, {m.item.id: (m.item, m.search_term) for m in matched}, also
    )


def products_for_ad(
    location_id: str, ad: WeeklyAd
) -> tuple[dict[int, list[KrogerProduct]], bool]:
    """Kroger products for every item in the ad."""
    return _products(location_id, ad, {
        item.id: (item, None) for item in ad.items if shop_terms(item)
    })


def saved_products(
    location_id: str, ad: WeeklyAd, matches: list[SaleMatch]
) -> dict[int, list[KrogerProduct]]:
    """products_for from saved results only: no Kroger search, nothing
    started. A deal whose saved products don't fit the recipe's product
    gets none (rather than the tile's other products)."""
    found = term_products(location_id, ad, [(m.item, m.search_term) for m in matches])
    return {item_id: products for (item_id, _t), products in found.items()}


def term_products(
    location_id: str, ad: WeeklyAd, wanted: list[tuple[SaleItem, str]]
) -> dict[tuple[int, str], list[KrogerProduct]]:
    """The best few saved products for each (item, search term), by (item
    id, term). Nothing is searched; terms not looked up yet are left out."""
    key = _lookup_key(ad, location_id)
    with _lock:
        run = _memory.get(key)
        found = dict(run.found) if run is not None else None
    if found is None:
        found = _read_cache(key)
    out = {}
    for item, term in wanted:
        saved = found.get(str(item.id))
        picked = _for_term(item, saved, term) if saved else None
        if picked:
            out[(item.id, term)] = picked[:PER_DEAL]
    return out


def deal_name(item: SaleItem, term: str) -> str:
    """The product a search term is for, as the ad names it: on "Jif Peanut
    Butter" with details "28 oz or Orville Redenbacher's Popcorn, 6 ct",
    "orville redenbacher popcorn" -> "Orville Redenbacher's Popcorn". The
    ad item's name when the term fits no single part better."""
    want = _plain_words(term)
    in_name = [p.strip() for p in re.split(r"\bor\b|,", item.name, flags=re.I)]
    in_details = [
        re.split(r"[,;]", p)[0].strip()
        for p in re.split(r"\bor\b", item.details, flags=re.I)[1:]
    ]
    shared = lambda part: len(_plain_words(part) & want)  # noqa: E731
    best = max(in_name + in_details, key=shared, default="")
    if not best or shared(best) <= shared(item.name) or best in in_name:
        # A product the name lists shares the tile's brand; one after "or"
        # in the details has its own.
        return item.name
    return best


def price_lines(
    location_id: str, ad: WeeklyAd, recipes: list[RecipeOnSale]
) -> tuple[list[RecipeOnSale], dict[tuple[int, str], float]]:
    """Each recipe line's first deal described for its own product (name and
    picture), and the dollars saved per (item id, term), for rank_by_savings."""
    items = {i.id: i for i in ad.items}
    keys = dict.fromkeys(
        (i, t)
        for recipe in recipes
        for line in recipe.on_sale
        for i, t in zip(line.item_ids, line.terms)
        if i in items
    )
    found = term_products(location_id, ad, [(items[i], t) for i, t in keys])
    savings = {}
    for (item_id, term), products in found.items():
        saved = item_savings(items[item_id], products[0])
        if saved is not None:
            savings[(item_id, term)] = saved
    out = []
    for recipe in recipes:
        lines = []
        for line in recipe.on_sale:
            first = next(
                ((items[i], t) for i, t in zip(line.item_ids, line.terms) if i in items),
                None,
            )
            if first is not None:
                item, term = first
                products = found.get((item.id, term))
                line = line.model_copy(update={
                    "deal_name": deal_name(item, term),
                    "image_url": (products[0].image_url if products else None)
                    or item.image_url,
                })
            lines.append(line)
        out.append(recipe.model_copy(update={"on_sale": lines}))
    return out, savings


SHOP_LIMIT = 24
_SHOP_TERMS = 4


_NOT_PRODUCT = frozenset({
    "select", "varieties", "variety", "other", "in", "the", "bakery", "deli",
    "can", "cans", "bottle", "bottles", "bag", "bags",
})


def _term_words(text: str) -> list[str]:
    text = re.sub(r"\d+(\.\d+)?\s*(%|-?\s*(pack|pk|ct|oz|lb|fl)\b)", " ", text, flags=re.I)
    return re.findall(r"[a-z0-9]+", _ascii(text))


def _joined(words: list[str]) -> str | None:
    term = " ".join(words[:4])
    return term if len(term.replace(" ", "")) >= 3 else None


def shop_terms(item: SaleItem) -> list[tuple[str, str | None]]:
    """(term, backup) for each product the tile names, in order. The backup
    is searched when the term finds nothing that fits the deal, because
    which words go together is a guess. Numbers that aren't sizes stay,
    and products named after "or" in the details count too:
    "Coca-Cola, Pepsi or 7UP" -> coca cola, pepsi, 7up;
    "Kroger Brown or Powdered Sugar" + "2 lb or Flour, 5 lb" ->
        kroger brown sugar (or kroger brown), kroger powdered sugar,
        kroger flour;
    "Doritos" + "... or Cheetos, 8-9 oz" -> doritos, doritos cheetos (or
        cheetos)."""
    single_brand = not item.brand or "|" not in item.brand
    brand = _term_words(item.brand) if item.brand and single_brand else []

    def with_brand(words: list[str]) -> list[str]:
        return words if not brand or set(brand) <= set(words) else brand + words

    names = [_term_words(p) for p in re.split(r"\bor\b|,", item.name, flags=re.IGNORECASE)]
    names = [n for n in names if n]
    pairs: list[tuple[list[str], list[str] | None]] = []
    for n, words in enumerate(names):
        last = names[-1]
        own = [w for w in words if w not in brand]
        # "Brown or Powdered Sugar": a lone word may share the last noun.
        if single_brand and n < len(names) - 1 and len(own) == 1 and len(last) >= 2:
            pairs.append((with_brand(words + last[-1:]), with_brand(words)))
        else:
            pairs.append((with_brand(words), None))
    for part in re.split(r"\bor\b", item.details, flags=re.IGNORECASE)[1:]:
        words = [w for w in _term_words(re.split(r"[,;]", part)[0]) if w not in _NOT_PRODUCT]
        if words:
            branded = with_brand(words)
            pairs.append((branded, words if branded != words else None))
    out: list[tuple[str, str | None]] = []
    for words, backup in pairs:
        term = _joined(words)
        if term and term not in (t for t, _ in out):
            out.append((term, _joined(backup) if backup else None))
    return out[:_SHOP_TERMS]


def shop_choices(
    item: SaleItem,
    location_id: str,
    query: str | None = None,
    *,
    ad: WeeklyAd | None = None,
) -> list[KrogerProduct]:
    """Products to pick from for one deal, likely deal products first.

    Without a query: every product the tile names, kept to the deal's brand
    and size ("Tillamook Cheese, 8 oz" gives the 8 oz Tillamook cheeses),
    from the saved lookup when `ad` is given: the tile's other products are
    searched the first time and saved for everyone at the store. If none
    fit, what Kroger found for the first product, so there is still
    something to choose. With a query: whatever Kroger finds that is in
    stock (never saved)."""
    if query and query.strip():
        found = kroger_client.search_products(query, location_id, limit=50)
        return _unique([p for p in found if p.in_stock is not False])[:SHOP_LIMIT]
    if ad is None:
        record = _finish_lookup(item, _first_lookup(item, location_id), location_id)
        return _unique(record.fits() or record.first)[:SHOP_LIMIT]

    key = _lookup_key(ad, location_id)
    with _lock:
        record = _run_for(key).found.get(str(item.id))
    if record is None or time.time() - record.at > _REFRESH_SECONDS:
        record = _first_lookup(item, location_id)
    if not record.complete:
        record = _finish_lookup(item, record, location_id)
        with _lock:
            run = _run_for(key)
            old = run.found.get(str(item.id))
            # Keep AI-term results the background lookup added meanwhile.
            if old is not None:
                record = record.model_copy(update={"extra": {**old.extra, **record.extra}})
            run.found[str(item.id)] = record
            found = dict(run.found)
        _write_cache(key, ad.valid_to, found)
    return _unique(record.fits() or record.first)[:SHOP_LIMIT]


def _unique(products: list[KrogerProduct]) -> list[KrogerProduct]:
    seen: set[str] = set()
    out = []
    for p in products:
        if p.upc not in seen:
            seen.add(p.upc)
            out.append(p)
    return out


def _ascii(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in text if not unicodedata.combining(c)).replace("'", "")


def item_savings(item: SaleItem, product: KrogerProduct) -> float | None:
    """Dollars saved on one item or, for a per-pound deal, one pound: the
    product's regular price minus the ad price. None when the two can't be
    compared (no price, a pound price against a counted pack, a multipack
    against a single item, or an implausible discount). A deal priced above
    the regular price saves nothing."""
    if product.regular_price is None or item.price is None:
        return None
    regular = product.regular_price
    if per_pound(item):
        weight = pounds(product.size)
        if not weight:
            return None
        regular = regular / weight
    elif is_multipack(item, product):
        return None
    if regular > _MAX_DISCOUNT_RATIO * item.price:
        # Sales are rarely over two-thirds off: more likely the product
        # found isn't the one advertised (deli ham for spiral ham).
        return None
    return round(max(0.0, regular - item.price), 2)


def savings_by_item(
    items: list[SaleItem], products: dict[int, list[KrogerProduct]]
) -> dict[int, float]:
    """item_savings for each item's best product, where known."""
    out = {}
    for item in items:
        found = products.get(item.id)
        saved = item_savings(item, found[0]) if found else None
        if saved is not None:
            out[item.id] = saved
    return out


def deal_savings(
    matches: list[SaleMatch], products: dict[int, list[KrogerProduct]]
) -> dict[int, float]:
    """Dollars saved per matched deal (by ad item id); see item_savings."""
    return savings_by_item([m.item for m in matches], products)
