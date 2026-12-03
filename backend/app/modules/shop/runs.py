"""Shopping runs: each ingredient's agent result and the person's decision.

An item moves through these states, and only `approved` items can reach a cart:

    queued -> searching -> pending -> approved -> adding -> added | unknown
                  ^           |  ^______|  (any change needs approval again)
                  |__ retry __|---> skipped

Every change bumps the item's `version`, and every decision must quote the version
the person was looking at. A decision about something that has since changed fails
instead of applying to the wrong product.

One backend process is assumed: work belonging to a dead process is closed out
when the store opens. AWS needs a shared store before running more than one.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app.modules.recipes.schemas import Ingredient
from app.modules.shared import config
from app.modules.shop.agent import MAX_RETRIES, ShopContext
from app.modules.shop.schemas import CartItem, KrogerProduct

RUN_SECONDS = 24 * 60 * 60
MAX_INGREDIENTS = 40
MAX_QUANTITY = 20
MAX_OFFERED = 60

Modality = Literal["PICKUP", "DELIVERY"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created REAL NOT NULL,
    modality TEXT NOT NULL,
    context TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    pos INTEGER NOT NULL,
    ingredient TEXT NOT NULL,
    status TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    result TEXT,            -- the agent's outcome, including its trace
    snapshot TEXT,          -- the paused agent, so it can be resumed
    offered TEXT NOT NULL DEFAULT '{}',  -- every product the person was shown
    upc TEXT,               -- current selection
    quantity INTEGER NOT NULL DEFAULT 1,
    approved_at REAL,
    note TEXT,              -- why the person has to look again
    PRIMARY KEY (run_id, pos)
);
"""

INTERRUPTED = {
    "status": "failed",
    "product": None,
    "quantity": 1,
    "alternatives": [],
    "reason": "The search was interrupted. Try again or choose a product.",
    "confidence": None,
    "trace": [],
    "retries": 0,
}


class RunError(Exception):
    """The request can't be applied. The message is safe to show to users."""


class RunNotFound(RunError):
    """Missing, expired, or someone else's: deliberately indistinguishable."""

    def __init__(self) -> None:
        super().__init__("That shopping run no longer exists.")


class Conflict(RunError):
    """The item changed, or is not in a state that allows this."""

    def __init__(
        self, message: str = "This item changed. Review it before deciding."
    ) -> None:
        super().__init__(message)


@dataclass
class Item:
    pos: int
    ingredient: Ingredient
    status: str
    version: int
    result: dict[str, Any] | None
    offered: dict[str, KrogerProduct]
    upc: str | None
    quantity: int
    note: str | None

    @property
    def product(self) -> KrogerProduct | None:
        return self.offered.get(self.upc) if self.upc else None


@dataclass
class Run:
    id: str
    user_id: str
    modality: Modality
    context: ShopContext
    items: list[Item]


def _offers(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = [result.get("product"), *result.get("alternatives", [])]
    return {row["upc"]: row for row in rows if row}


def sellable(product: KrogerProduct, modality: str) -> bool:
    offered = product.pickup if modality == "PICKUP" else product.delivery
    return offered and product.in_stock is not False


class RunStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._tx() as db:
            db.executescript(_SCHEMA)
        self._close_out_dead_work()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction: all of it applies, or none of it."""
        db = sqlite3.connect(self._path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            if db.in_transaction:
                db.execute("COMMIT")
        finally:
            db.close()

    def _close_out_dead_work(self) -> None:
        """Nothing can be running yet, so anything marked running was cut off."""
        with self._tx() as db:
            db.execute(
                "UPDATE items SET status = 'pending', version = version + 1, "
                "result = COALESCE(result, ?) WHERE status IN ('queued', 'searching')",
                (json.dumps(INTERRUPTED),),
            )
            # The request may have reached Kroger, so it must not be sent again.
            db.execute(
                "UPDATE items SET status = 'unknown', version = version + 1 "
                "WHERE status = 'adding'"
            )

    # --- reading ---

    def _run_row(self, db: sqlite3.Connection, user_id: str, run_id: str) -> Any:
        row = db.execute(
            "SELECT * FROM runs WHERE id = ? AND user_id = ? AND created > ?",
            (run_id, user_id, time.time() - RUN_SECONDS),
        ).fetchone()
        if row is None:
            raise RunNotFound()
        return row

    def _item_row(
        self, db: sqlite3.Connection, user_id: str, run_id: str, pos: int
    ) -> Any:
        self._run_row(db, user_id, run_id)
        row = db.execute(
            "SELECT * FROM items WHERE run_id = ? AND pos = ?", (run_id, pos)
        ).fetchone()
        if row is None:
            raise RunNotFound()
        return row

    @staticmethod
    def _item(row: Any) -> Item:
        offered = json.loads(row["offered"])
        return Item(
            pos=row["pos"],
            ingredient=Ingredient(**json.loads(row["ingredient"])),
            status=row["status"],
            version=row["version"],
            result=json.loads(row["result"]) if row["result"] else None,
            offered={upc: KrogerProduct(**raw) for upc, raw in offered.items()},
            upc=row["upc"],
            quantity=row["quantity"],
            note=row["note"],
        )

    def get(self, user_id: str, run_id: str) -> Run:
        with self._tx() as db:
            run = self._run_row(db, user_id, run_id)
            rows = db.execute(
                "SELECT * FROM items WHERE run_id = ? ORDER BY pos", (run_id,)
            ).fetchall()
        return Run(
            id=run["id"],
            user_id=run["user_id"],
            modality=run["modality"],
            context=ShopContext(**json.loads(run["context"])),
            items=[self._item(row) for row in rows],
        )

    def active_runs(self, user_id: str) -> int:
        """Runs whose agents are still queued or searching."""
        with self._tx() as db:
            row = db.execute(
                "SELECT COUNT(DISTINCT runs.id) FROM runs "
                "JOIN items ON items.run_id = runs.id WHERE user_id = ? "
                "AND status IN ('queued', 'searching')",
                (user_id,),
            ).fetchone()
        return row[0]

    # --- starting ---

    def create(
        self,
        user_id: str,
        context: ShopContext,
        ingredients: list[Ingredient],
        modality: Modality = "PICKUP",
    ) -> str:
        if not ingredients:
            raise RunError("Choose at least one ingredient.")
        if len(ingredients) > MAX_INGREDIENTS:
            raise RunError(f"Choose at most {MAX_INGREDIENTS} ingredients.")
        saved = _context_dict(context)
        run_id = uuid.uuid4().hex
        with self._tx() as db:
            db.execute(
                "DELETE FROM runs WHERE created <= ?", (time.time() - RUN_SECONDS,)
            )
            db.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?)",
                (run_id, user_id, time.time(), modality, json.dumps(saved)),
            )
            db.executemany(
                "INSERT INTO items (run_id, pos, ingredient, status) "
                "VALUES (?, ?, ?, 'queued')",
                [
                    (run_id, pos, ingredient.model_dump_json())
                    for pos, ingredient in enumerate(ingredients)
                ],
            )
        return run_id

    # --- the agent's side ---

    def begin_search(self, run_id: str, pos: int) -> int:
        """Claim a queued item. Returns the ticket save_result must present."""
        with self._tx() as db:
            row = db.execute(
                "UPDATE items SET status = 'searching', version = version + 1 "
                "WHERE run_id = ? AND pos = ? AND status = 'queued' RETURNING version",
                (run_id, pos),
            ).fetchone()
            if row is None:
                raise Conflict("That search is no longer waiting to start.")
            return row["version"]

    def save_result(
        self,
        run_id: str,
        pos: int,
        ticket: int,
        result: dict[str, Any],
        snapshot: dict[str, Any] | None,
    ) -> bool:
        """Store what the agent found, for review. It can never approve anything.

        Returns False if the ticket is stale. Passing no snapshot keeps the last
        good one, so a failed retry does not destroy the paused agent.
        """
        product = result.get("product")
        with self._tx() as db:
            row = db.execute(
                "SELECT offered FROM items WHERE run_id = ? AND pos = ? "
                "AND version = ? AND status = 'searching'",
                (run_id, pos, ticket),
            ).fetchone()
            if row is None:
                return False
            offered = {**json.loads(row["offered"]), **_offers(result)}
            db.execute(
                "UPDATE items SET status = 'pending', version = version + 1, "
                "result = ?, snapshot = COALESCE(?, snapshot), offered = ?, "
                "upc = ?, quantity = ?, approved_at = NULL, note = NULL "
                "WHERE run_id = ? AND pos = ?",
                (
                    json.dumps(result),
                    json.dumps(snapshot) if snapshot else None,
                    json.dumps(offered),
                    product["upc"] if product else None,
                    result.get("quantity") or 1,
                    run_id,
                    pos,
                ),
            )
            return True

    # --- the person's side ---

    def _decide(
        self,
        user_id: str,
        run_id: str,
        pos: int,
        version: int,
        allowed: tuple[str, ...],
        db: sqlite3.Connection,
    ) -> Any:
        row = self._item_row(db, user_id, run_id, pos)
        if row["version"] != version or row["status"] not in allowed:
            raise Conflict()
        return row

    @staticmethod
    def _set(db: sqlite3.Connection, run_id: str, pos: int, **values: Any) -> None:
        # Column names come from this file only, never from a request.
        columns = ", ".join(f"{name} = ?" for name in values)
        db.execute(
            f"UPDATE items SET {columns}, version = version + 1 "  # noqa: S608
            "WHERE run_id = ? AND pos = ?",
            (*values.values(), run_id, pos),
        )

    def _approve_row(self, db: sqlite3.Connection, run: Any, row: Any) -> None:
        product = self._item(row).product
        if product is None:
            raise Conflict("Choose a product first.")
        if not sellable(product, run["modality"]):
            kind = run["modality"].lower()
            raise Conflict(f"{product.name} isn’t available for {kind}.")
        self._set(
            db, run["id"], row["pos"], status="approved", approved_at=time.time(), note=None
        )

    def approve(self, user_id: str, run_id: str, pos: int, version: int) -> None:
        """Approve exactly the product and quantity shown at this version."""
        with self._tx() as db:
            row = self._decide(user_id, run_id, pos, version, ("pending",), db)
            self._approve_row(db, self._run_row(db, user_id, run_id), row)

    def approve_checked(
        self, user_id: str, run_id: str, checked: list[tuple[int, int]]
    ) -> None:
        """Make the approved items exactly the checked ones, each at the
        (pos, version) on screen. All of it applies, or none of it."""
        with self._tx() as db:
            run = self._run_row(db, user_id, run_id)
            busy = db.execute(
                "SELECT 1 FROM items WHERE run_id = ? AND status IN ('queued', 'searching')",
                (run_id,),
            ).fetchone()
            if busy:
                raise Conflict("Wait until every item has been found.")
            for pos, version in checked:
                row = self._decide(user_id, run_id, pos, version, ("pending", "approved"), db)
                self._approve_row(db, run, row)
            picked = [pos for pos, _ in checked]
            # Anything approved earlier but no longer checked goes back to waiting.
            db.execute(
                "UPDATE items SET status = 'pending', version = version + 1 "
                f"WHERE run_id = ? AND status = 'approved' AND pos NOT IN ({','.join('?' * len(picked))})",  # noqa: S608
                (run_id, *picked),
            )

    def change(
        self,
        user_id: str,
        run_id: str,
        pos: int,
        version: int,
        *,
        upc: str,
        quantity: int,
    ) -> None:
        """Swap product or quantity. Always needs approving again."""
        if not 1 <= quantity <= MAX_QUANTITY:
            raise RunError(f"Choose a quantity from 1 to {MAX_QUANTITY}.")
        allowed = ("pending", "approved", "skipped")
        with self._tx() as db:
            row = self._decide(user_id, run_id, pos, version, allowed, db)
            if upc not in json.loads(row["offered"]):
                raise Conflict("Choose one of the products shown.")
            self._set(
                db,
                run_id,
                pos,
                status="pending",
                upc=upc,
                quantity=quantity,
                approved_at=None,
                note=None,
            )

    def skip(self, user_id: str, run_id: str, pos: int, version: int) -> None:
        with self._tx() as db:
            self._decide(user_id, run_id, pos, version, ("pending", "approved"), db)
            self._set(db, run_id, pos, status="skipped", approved_at=None)

    def reopen(self, user_id: str, run_id: str, pos: int, version: int) -> None:
        """Undo a skip or an approval."""
        with self._tx() as db:
            self._decide(user_id, run_id, pos, version, ("approved", "skipped"), db)
            self._set(db, run_id, pos, status="pending", approved_at=None)

    def offer(
        self, user_id: str, run_id: str, pos: int, products: list[KrogerProduct]
    ) -> None:
        """Allow products from the person's own search to be chosen.

        Must only be given products that came from Kroger. Does not touch the
        selection, and leaves the facts of an already offered product alone.
        """
        allowed = ("pending", "approved", "skipped")
        with self._tx() as db:
            row = self._item_row(db, user_id, run_id, pos)
            if row["status"] not in allowed:
                raise Conflict()
            current = json.loads(row["offered"])
            found = {p.upc: p.model_dump() for p in products}
            merged = {**found, **current}
            # Forget old searches first, but never the selection or agent's offers.
            keep = {row["upc"], *found}
            if row["result"]:
                keep |= set(_offers(json.loads(row["result"])))
            for upc in list(merged):
                if len(merged) <= MAX_OFFERED:
                    break
                if upc not in keep:
                    del merged[upc]
            db.execute(
                "UPDATE items SET offered = ? WHERE run_id = ? AND pos = ?",
                (json.dumps(merged), run_id, pos),
            )

    def start_retry(
        self, user_id: str, run_id: str, pos: int, version: int
    ) -> tuple[int, dict[str, Any] | None]:
        """Send the agent back. Returns (ticket, paused agent or None if it never
        got far enough to have one)."""
        allowed = ("pending", "approved", "skipped")
        with self._tx() as db:
            row = self._decide(user_id, run_id, pos, version, allowed, db)
            result = json.loads(row["result"]) if row["result"] else {}
            if result.get("retries", 0) >= MAX_RETRIES:
                raise Conflict("The agent has tried enough. Choose a product instead.")
            self._set(db, run_id, pos, status="searching", approved_at=None)
            snapshot = json.loads(row["snapshot"]) if row["snapshot"] else None
            return version + 1, snapshot

    # --- the cart's side ---

    def claim_approved(self, user_id: str, run_id: str) -> list[Item]:
        """Take every approved item, once. A second click finds none left."""
        with self._tx() as db:
            self._run_row(db, user_id, run_id)
            # RETURNING gives only the rows this call claimed, never another's.
            rows = db.execute(
                "UPDATE items SET status = 'adding', version = version + 1 "
                "WHERE run_id = ? AND status = 'approved' RETURNING *",
                (run_id,),
            ).fetchall()
        return sorted((self._item(row) for row in rows), key=lambda i: i.pos)

    def settle(
        self,
        run_id: str,
        items: list[Item],
        status: Literal["added", "unknown", "approved"],
    ) -> None:
        """Record what happened. `approved` = definitely not added, may try again."""
        with self._tx() as db:
            for item in items:
                db.execute(
                    "UPDATE items SET status = ?, version = version + 1 WHERE "
                    "run_id = ? AND pos = ? AND version = ? AND status = 'adding'",
                    (status, run_id, item.pos, item.version),
                )

    def send_back(
        self, run_id: str, item: Item, product: KrogerProduct, note: str
    ) -> None:
        """Facts changed before adding: show the new ones and ask again."""
        with self._tx() as db:
            offered = {p.upc: p.model_dump() for p in item.offered.values()}
            offered[product.upc] = product.model_dump()
            db.execute(
                "UPDATE items SET status = 'pending', version = version + 1, "
                "approved_at = NULL, offered = ?, note = ? WHERE "
                "run_id = ? AND pos = ? AND version = ? AND status = 'adding'",
                (json.dumps(offered), note, run_id, item.pos, item.version),
            )


def _context_dict(context: ShopContext) -> dict[str, Any]:
    """The budget holds a lock and belongs to one process, so it is not saved."""
    fields = {k: v for k, v in vars(context).items() if k != "budget"}
    return json.loads(json.dumps(fields))


def cart_items(items: list[Item], modality: Modality) -> list[CartItem]:
    """One line per product: two ingredients may share the same one."""
    totals: dict[str, int] = {}
    for item in items:
        if item.upc:
            totals[item.upc] = totals.get(item.upc, 0) + item.quantity
    if any(quantity > 99 for quantity in totals.values()):
        raise RunError("That is more than 99 of one product. Lower a quantity.")
    return [
        CartItem(upc=upc, quantity=quantity, modality=modality)
        for upc, quantity in totals.items()
    ]


_stores: dict[Path, RunStore] = {}
_stores_lock = threading.Lock()


def get_run_store() -> RunStore:
    """One per process, because opening a store closes out unfinished work."""
    path = config.DATA_DIR / "shop_runs.sqlite3"
    with _stores_lock:
        if path not in _stores:
            _stores[path] = RunStore(path)
        return _stores[path]
