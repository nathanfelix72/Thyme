"""What stores sell common ingredients in, and the cheapest-to-waste way to
buy what a plan needs.

Each item lists every usual package size, so the plan decides the buy: if
a week's recipes need 3.5 lb of chicken breast and the store sells 1, 2,
3 and 5 lb packs, buying 2 + 2 lb leaves 0.5 lb over; a 5 lb pack would
leave 1.5. Sizes are typical US grocery sizes, not one store's.

Amounts are in a base unit per item: oz for weight, fl oz for liquids,
and a count for things bought whole (eggs, onions, a bunch of cilantro).
Recipes measured another way convert when the item says how: `cup` is
the item's amount in one cup, `each` the weight of one (a chicken breast
is about 8 oz).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.modules.shop.catalog import need_amount, parse_quantity


@dataclass(frozen=True)
class Item:
    name: str
    kind: str  # "weight" (oz), "volume" (fl oz) or "count"
    sizes: tuple[float, ...]  # every usual package, in the base unit
    perishable: bool
    cup: float | None = None  # base units in one cup
    each: float | None = None  # oz in one, for counted foods sold by weight


LB = 16.0


def _w(name: str, sizes_oz: list[float], perishable: bool, **kw: float) -> Item:
    return Item(name, "weight", tuple(sizes_oz), perishable, **kw)


def _v(name: str, sizes_floz: list[float], perishable: bool, **kw: float) -> Item:
    return Item(name, "volume", tuple(sizes_floz), perishable, **kw)


def _n(name: str, sizes: list[float], perishable: bool, **kw: float) -> Item:
    return Item(name, "count", tuple(sizes), perishable, **kw)


# Longer names win when several match ("chicken thigh" over "chicken").
ITEMS: list[Item] = [
    # Meat and fish
    _w("chicken breast", [LB, 1.5 * LB, 2 * LB, 3 * LB, 5 * LB], True, each=8),
    _w("chicken thigh", [1.5 * LB, 2 * LB, 3 * LB, 5 * LB], True, each=4),
    _w("chicken", [LB, 2 * LB, 3 * LB, 5 * LB], True, each=8, cup=5),
    _w("ground beef", [LB, 2 * LB, 3 * LB, 5 * LB], True),
    _w("ground turkey", [LB, 2 * LB, 3 * LB], True),
    _w("ground pork", [LB], True),
    _w("italian sausage", [LB, 19.0], True, each=4),
    _w("sausage", [12.0, LB], True, each=4),
    _w("bacon", [12.0, LB, 1.5 * LB], True, each=1),
    _w("pork chop", [LB, 1.5 * LB, 3 * LB], True, each=6),
    _w("pork tenderloin", [LB, 1.5 * LB, 2.5 * LB], True),
    _w("steak", [LB, 1.5 * LB, 2 * LB], True, each=10),
    _w("salmon", [12.0, LB, 2 * LB], True, each=6),
    _w("shrimp", [12.0, LB, 2 * LB], True),
    _w("tilapia", [LB, 2 * LB], True, each=5),
    # Dairy and eggs
    _n("egg", [6, 12, 18, 24], True),
    _v("milk", [16.0, 32.0, 64.0, 128.0], True, cup=8),
    _v("heavy cream", [8.0, 16.0, 32.0], True, cup=8),
    _v("heavy whipping cream", [8.0, 16.0, 32.0], True, cup=8),
    _v("half and half", [16.0, 32.0, 64.0], True, cup=8),
    _v("buttermilk", [16.0, 32.0], True, cup=8),
    _w("sour cream", [8.0, 16.0, 24.0], True, cup=8),
    _w("greek yogurt", [5.3, 16.0, 32.0], True, cup=8),
    _w("yogurt", [5.3, 32.0], True, cup=8),
    _w("cream cheese", [8.0, 16.0], True, cup=8),
    _w("ricotta", [15.0, 32.0], True, cup=8),
    _w("cottage cheese", [16.0, 24.0], True, cup=8),
    _w("butter", [8.0, 16.0], False, cup=8),
    _w("cheddar", [8.0, 16.0, 32.0], True, cup=4),
    _w("mozzarella", [8.0, 16.0, 32.0], True, cup=4),
    _w("parmesan", [5.0, 8.0, 16.0], True, cup=3),
    _w("feta", [4.0, 6.0, 12.0], True, cup=5),
    _w("shredded cheese", [8.0, 16.0, 32.0], True, cup=4),
    # Produce
    _n("cilantro", [1], True, cup=0.5),
    _n("parsley", [1], True, cup=0.5),
    _w("basil", [0.75, 2.0, 4.0], True, cup=0.75),
    _n("green onion", [6, 12], True, cup=8),
    _n("scallion", [6, 12], True, cup=8),
    _w("spinach", [5.0, 10.0, 16.0], True, cup=1),
    _n("romaine", [1, 3], True, cup=0.2),
    _w("lettuce", [9.0, 16.0], True, cup=1.5),
    _w("mushroom", [8.0, 16.0, 24.0], True, cup=2.5, each=0.6),
    _n("bell pepper", [1, 3], True, cup=1),
    _n("jalapeno", [1], True, cup=6),
    _n("zucchini", [1], True, cup=0.5, each=7),
    _n("cucumber", [1], True, cup=0.5),
    _n("tomato", [1, 4], True, cup=0.5, each=6),
    _w("cherry tomato", [10.0, 16.0], True, cup=6),
    _n("avocado", [1, 4], True, cup=0.7),
    _n("lemon", [1, 6], True),
    _n("lime", [1, 6], True),
    _w("broccoli", [12.0, LB, 2 * LB], True, cup=3),
    _w("cauliflower", [12.0, 32.0], True, cup=3.5),
    _w("green bean", [12.0, LB], True, cup=4),
    _w("carrot", [LB, 2 * LB, 5 * LB], False, cup=4.5, each=2.5),
    _n("celery", [8, 16], False, cup=2),
    _n("onion", [1, 6, 12], False, cup=1, each=8),
    _n("red onion", [1, 3], False, cup=1, each=8),
    _w("potato", [5 * LB, 10 * LB], False, cup=5, each=7),
    _w("sweet potato", [3 * LB], False, cup=5, each=8),
    _w("strawberry", [LB, 2 * LB], True, cup=5),
    _w("blueberry", [6.0, 11.0, 18.0], True, cup=5),
    _w("raspberry", [6.0, 12.0], True, cup=4.5),
    _n("banana", [1, 6], True, cup=1.5),
    _n("apple", [1, 6], False, cup=1),
    _w("cabbage", [32.0, 48.0], True, cup=3),
    _w("coleslaw mix", [14.0, 16.0], True, cup=3),
    # Bakery
    _n("tortilla", [8, 10, 20], False),
    _n("hamburger bun", [8, 12], False),
    _n("hot dog bun", [8], False),
    _n("pita", [6], False),
    _n("naan", [2, 4], False),
    # Cans, jars and dry goods (they keep, so leftovers matter less)
    _w("diced tomato", [14.5, 28.0], False, cup=8),
    _w("crushed tomato", [14.5, 28.0], False, cup=8),
    _w("tomato sauce", [8.0, 15.0, 29.0], False, cup=8),
    _w("tomato paste", [6.0], False, cup=8),
    _w("black bean", [15.0, 29.0], False, cup=6),
    _w("kidney bean", [15.0, 29.0], False, cup=6),
    _w("pinto bean", [15.0, 29.0], False, cup=6),
    _w("chickpea", [15.0, 29.0], False, cup=6),
    _v("chicken broth", [14.5, 32.0], False, cup=8),
    _v("beef broth", [14.5, 32.0], False, cup=8),
    _v("vegetable broth", [32.0], False, cup=8),
    _v("coconut milk", [13.5], False, cup=8),
    _w("pasta", [16.0, 32.0], False, cup=3.5),
    _w("spaghetti", [16.0, 32.0], False),
    _w("rice", [32.0, 80.0], False, cup=6.5),
    _w("salsa", [16.0, 24.0], False, cup=8),
    _v("marinara", [24.0, 32.0], False, cup=8),
]

# Containers a recipe counts in ("1 can black beans"): one smallest package.
_CONTAINERS = {"can", "package", "pkg", "jar", "bag", "box", "carton", "container", "bunch",
               "head", "pack", "bottle", "block", "tub"}


def _words(text: str) -> tuple[str, ...]:
    """Lowercase words, plurals folded ("tomatoes" -> "tomato")."""
    out = []
    for word in re.findall(r"[a-z]+", text.casefold()):
        if len(word) > 4 and word.endswith("oes"):
            word = word[:-2]
        elif len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return tuple(out)


_BY_WORDS = sorted(((_words(i.name), i) for i in ITEMS), key=lambda t: -len(t[0]))
ITEM = {i.name: i for i in ITEMS}


def find(name: str) -> Item | None:
    """The table item an ingredient line names, preferring the most
    specific ("boneless chicken thighs" is chicken thigh, not chicken)."""
    words = _words(name)
    for key, item in _BY_WORDS:
        n = len(key)
        if any(words[i:i + n] == key for i in range(len(words) - n + 1)):
            return item
    return None


def amount(item: Item, quantity: str | None, unit: str | None) -> float | None:
    """One recipe line's amount in the item's base unit, or None when it
    can't be known (no number, or weight vs volume with no conversion)."""
    number = parse_quantity(quantity)
    if number is None:
        return None
    raw = (unit or "").strip().casefold().rstrip(".")
    word = raw.removesuffix("es") if raw.endswith("ches") else raw.removesuffix("s")
    if not raw or raw in ("each", "whole", "large", "medium", "small", "clove", "cloves"):
        if raw.startswith("clove"):
            return None
        kind, value = "count", number
    elif word in _CONTAINERS:
        return number * item.sizes[0]
    else:
        found = need_amount(number, unit)
        if found is None:
            return None
        kind, value = found
    if kind == item.kind:
        return value
    if kind == "volume" and item.cup:
        return value / 8 * item.cup  # fl oz -> cups -> the item's unit
    if kind == "count" and item.kind == "weight" and item.each:
        return value * item.each
    if kind == "weight" and item.kind == "count" and item.each:
        return value / item.each
    return None


_PANTRY_RE = re.compile(r"^\s*([\d.\s/½⅓⅔¼¾⅛-]+?)\s*([a-zA-Z][a-zA-Z .]*)?\s*$")


def on_hand(name: str, quantity: str | None) -> tuple[Item, float | None] | None:
    """A pantry item's table entry and how much of it there is (None when
    the pantry doesn't say, or says it in a way that can't be converted)."""
    item = find(name)
    if item is None:
        return None
    match = _PANTRY_RE.match(quantity or "")
    if not match:
        return item, None
    return item, amount(item, match.group(1), match.group(2))


def uses(ingredients: list[Any]) -> dict[str, float]:
    """Table item -> amount one batch of a recipe uses, for the lines that
    name a table item and say how much."""
    out: dict[str, float] = {}
    for line in ingredients:
        item = find(getattr(line, "name", "") or "")
        if item is None:
            continue
        found = amount(item, getattr(line, "quantity", None), getattr(line, "unit", None))
        if found:
            out[item.name] = out.get(item.name, 0.0) + found
    return out


@dataclass(frozen=True)
class Buy:
    item: Item
    need: float
    packages: tuple[float, ...]  # the sizes to buy, largest first

    @property
    def bought(self) -> float:
        return sum(self.packages)

    @property
    def left(self) -> float:
        return max(0.0, self.bought - self.need)


_STEP = 4  # quarter units: fine enough for oz and counts


@lru_cache(maxsize=4096)
def _best(sizes: tuple[float, ...], need_steps: int) -> tuple[float, ...]:
    """The packages whose total covers `need_steps` with the least left
    over, then the fewest packages. Counted in quarter units."""
    real = {max(1, round(s * _STEP)): s for s in sizes}  # steps -> the size it stands for
    steps = sorted(real)
    limit = need_steps + steps[-1]
    # fewest[t]: the fewest packages totaling exactly t steps (and one way).
    fewest: list[tuple[int, int] | None] = [None] * (limit + 1)
    fewest[0] = (0, 0)
    for t in range(1, limit + 1):
        for s in steps:
            prev = fewest[t - s] if t >= s else None
            if prev is not None and (fewest[t] is None or prev[0] + 1 < fewest[t][0]):
                fewest[t] = (prev[0] + 1, s)
    for t in range(need_steps, limit + 1):
        if fewest[t] is not None:
            out = []
            while t:
                s = fewest[t][1]
                out.append(real[s])
                t -= s
            return tuple(sorted(out, reverse=True))
    return ()


def buy(name: str, need: float) -> Buy:
    item = ITEM[name]
    return Buy(item, need, _best(item.sizes, math.ceil(need * _STEP - 1e-9)))


def show(item: Item, value: float) -> str:
    """'1.5 lb', '12 fl oz', '2', in the item's own terms."""
    def num(x: float) -> str:
        return f"{x:.2f}".rstrip("0").rstrip(".") or "0"

    if item.kind == "weight":
        return f"{num(value / LB)} lb" if value >= LB else f"{num(value)} oz"
    if item.kind == "volume":
        if value >= 8 and value % 8 == 0:
            cups = value / 8
            return f"{num(cups)} cup{'s' if cups != 1 else ''}"
        return f"{num(value)} fl oz"
    return num(value)
