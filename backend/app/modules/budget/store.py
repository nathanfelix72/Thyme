"""Per-user budget settings persistence.

Local: JSON under backend/data/budget/, or MongoDB when MONGO_URI is set.
AWS: DynamoDB thyme-budget-settings (user_id PK).
Same selection order as recipes/store.py.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Protocol

from app.modules.budget.schemas import BudgetSettings
from app.modules.shared import config


class BudgetStore(Protocol):
    def get(self, user_id: str) -> BudgetSettings: ...

    def put(self, user_id: str, settings: BudgetSettings) -> BudgetSettings: ...


def _clean(raw: dict[str, Any] | None) -> BudgetSettings:
    if not raw:
        return BudgetSettings()
    return BudgetSettings(
        amount=float(raw["amount"]) if raw.get("amount") is not None else None,
        period=raw.get("period") or "weekly",
    )


class LocalBudgetStore:
    """Laptop store — one JSON file per user."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or (config.DATA_DIR / "budget")
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, user_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)
        return self.root / f"{safe}.json"

    def get(self, user_id: str) -> BudgetSettings:
        path = self._path(user_id)
        if not path.exists():
            return BudgetSettings()
        return _clean(json.loads(path.read_text(encoding="utf-8") or "{}"))

    def put(self, user_id: str, settings: BudgetSettings) -> BudgetSettings:
        self._path(user_id).write_text(
            json.dumps(settings.model_dump(), indent=2), encoding="utf-8"
        )
        return settings


@lru_cache(maxsize=1)
def _mongo_collection() -> Any:
    from pymongo import MongoClient

    client = MongoClient(config.MONGO_URI)
    return client[config.MONGO_DB_NAME]["budget_settings"]


class MongoBudgetStore:
    """Local MongoDB store (docker-compose.yml). Document _id = user_id."""

    def __init__(self) -> None:
        self._collection = _mongo_collection()

    def get(self, user_id: str) -> BudgetSettings:
        return _clean(self._collection.find_one({"_id": user_id}))

    def put(self, user_id: str, settings: BudgetSettings) -> BudgetSettings:
        doc = {"_id": user_id, "user_id": user_id, **settings.model_dump()}
        self._collection.replace_one({"_id": user_id}, doc, upsert=True)
        return settings


class DynamoBudgetStore:
    """AWS store — DynamoDB table thyme-budget-settings."""

    def __init__(self, table_name: str | None = None, region: str | None = None) -> None:
        import boto3

        self.table_name = table_name or config.BUDGET_TABLE
        self.region = region or config.AWS_REGION
        self._table = boto3.resource("dynamodb", region_name=self.region).Table(
            self.table_name
        )

    def get(self, user_id: str) -> BudgetSettings:
        item = self._table.get_item(Key={"user_id": user_id}).get("Item")
        return _clean(item)

    def put(self, user_id: str, settings: BudgetSettings) -> BudgetSettings:
        try:
            item: dict[str, Any] = {"user_id": user_id, "period": settings.period}
            if settings.amount is not None:
                item["amount"] = Decimal(str(settings.amount))
            self._table.put_item(Item=item)
            return settings
        except Exception as exc:
            if "ResourceNotFoundException" in str(type(exc).__name__):
                raise RuntimeError(
                    f"Budget table '{self.table_name}' not found in region '{self.region}'. "
                    f"Run: terraform apply -target=aws_dynamodb_table.budget_settings"
                ) from exc
            raise


def get_budget_store() -> BudgetStore:
    if config.THYME_ENV == "aws":
        return DynamoBudgetStore()
    if config.MONGO_URI:
        return MongoBudgetStore()
    return LocalBudgetStore()
