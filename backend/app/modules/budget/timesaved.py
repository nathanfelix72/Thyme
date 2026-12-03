"""The "time saved" stat: how long planning took in the app vs. an estimated manual baseline.

X (minutes planned)  = measured in the browser, from the planning request to approval.
Y (minutes saved)    = estimated manual baseline - X, never below zero.

The baseline is an ESTIMATE built from three plain assumptions, defined here and nowhere else
(the README and the tooltip on the plan card read the same numbers from ASSUMPTIONS):

  - MINUTES_PER_MEAL_CHOICE   choosing one dinner: browsing, picking a recipe, checking it fits that evening
  - MINUTES_FOR_GROCERY_LIST  writing one combined grocery list for the week
  - MINUTES_FOR_PRICE_CHECK   looking up prices at your store (only counted if Thyme priced the plan)

Each approved plan is logged per user (meals planned, seconds taken, estimated minutes saved)
so totals can be shown, e.g. "Time saved this month" on the Budget page.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.modules.shared import config

MINUTES_PER_MEAL_CHOICE = 10
MINUTES_FOR_GROCERY_LIST = 15
MINUTES_FOR_PRICE_CHECK = 5
MAX_SESSIONS_PER_USER = 1000  # oldest are dropped past this
MAX_SECONDS = 24 * 60 * 60

ASSUMPTIONS = [
    {"label": "Choosing each dinner", "minutes": MINUTES_PER_MEAL_CHOICE, "per": "meal"},
    {"label": "Writing the week's grocery list", "minutes": MINUTES_FOR_GROCERY_LIST, "per": "plan"},
    {"label": "Checking prices at your store", "minutes": MINUTES_FOR_PRICE_CHECK, "per": "plan, only when Thyme priced it"},
]


def baseline_minutes(meals_planned: int, priced: bool) -> int:
    """What the same planning would take by hand, by the assumptions above."""
    return meals_planned * MINUTES_PER_MEAL_CHOICE + MINUTES_FOR_GROCERY_LIST + (MINUTES_FOR_PRICE_CHECK if priced else 0)


def minutes_saved(meals_planned: int, seconds_taken: float, priced: bool) -> int:
    """Estimated manual baseline minus the time actually taken (never negative), in whole minutes."""
    return max(0, round(baseline_minutes(meals_planned, priced) - seconds_taken / 60))


class PlanningSession(BaseModel):
    session_id: str
    created_at: str  # UTC, ISO
    approved_on: str  # the user's local date, YYYY-MM-DD (for "this month")
    week_start: str  # the Monday that starts the planned week (records from before: the Sunday), YYYY-MM-DD
    meals_planned: int = Field(ge=1)
    seconds_taken: float = Field(ge=0)
    priced: bool = False
    baseline_minutes: int
    minutes_saved: int

    @property
    def minutes_planned(self) -> float:
        return round(self.seconds_taken / 60, 1)


def new_session(
    session_id: str, *, meals_planned: int, seconds_taken: float, priced: bool,
    first_meal_date: date, approved_on: date, now: datetime | None = None,
) -> PlanningSession:
    from app.modules.calendar.google_client import week_bounds  # same Monday-start weeks as the Plan page

    seconds = max(0.0, min(float(seconds_taken), MAX_SECONDS))
    return PlanningSession(
        session_id=session_id,
        created_at=(now or datetime.now(timezone.utc)).isoformat(),
        approved_on=approved_on.isoformat(),
        week_start=week_bounds(first_meal_date)[0].isoformat(),
        meals_planned=meals_planned,
        seconds_taken=round(seconds, 1),
        priced=priced,
        baseline_minutes=baseline_minutes(meals_planned, priced),
        minutes_saved=minutes_saved(meals_planned, seconds, priced),
    )


def summarize(sessions: list[PlanningSession]) -> dict[str, Any]:
    return {
        "sessions": len(sessions),
        "meals_planned": sum(s.meals_planned for s in sessions),
        "minutes_planned": round(sum(s.seconds_taken for s in sessions) / 60, 1),
        "minutes_saved": sum(s.minutes_saved for s in sessions),
    }


# ---- store ------------------------------------------------------------------------


class PlanningSessionStore(Protocol):
    def add(self, user_id: str, session: PlanningSession) -> None: ...  # same session_id replaces (idempotent)

    def list_for_user(self, user_id: str) -> list[PlanningSession]: ...


class LocalPlanningSessionStore:
    """Laptop store — one JSON file per user."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or (config.DATA_DIR / "planning_sessions")
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, user_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)
        return self.root / f"{safe}.json"

    def list_for_user(self, user_id: str) -> list[PlanningSession]:
        path = self._path(user_id)
        if not path.exists():
            return []
        try:
            return [PlanningSession.model_validate(item) for item in json.loads(path.read_text(encoding="utf-8") or "[]")]
        except (ValueError, TypeError):
            return []

    def add(self, user_id: str, session: PlanningSession) -> None:
        kept = [s for s in self.list_for_user(user_id) if s.session_id != session.session_id]
        kept.append(session)
        kept = kept[-MAX_SESSIONS_PER_USER:]
        self._path(user_id).write_text(json.dumps([s.model_dump() for s in kept], indent=2), encoding="utf-8")


@lru_cache(maxsize=1)
def _mongo_collection() -> Any:
    from pymongo import MongoClient

    collection = MongoClient(config.MONGO_URI)[config.MONGO_DB_NAME]["planning_sessions"]
    collection.create_index("user_id")
    return collection


class MongoPlanningSessionStore:
    """Local MongoDB store. Document _id = "<user_id>|<session_id>"."""

    def __init__(self) -> None:
        self._collection = _mongo_collection()

    def add(self, user_id: str, session: PlanningSession) -> None:
        doc = {"_id": f"{user_id}|{session.session_id}", "user_id": user_id, **session.model_dump()}
        self._collection.replace_one({"_id": doc["_id"]}, doc, upsert=True)

    def list_for_user(self, user_id: str) -> list[PlanningSession]:
        docs = self._collection.find({"user_id": user_id}).sort("created_at", 1)
        return [PlanningSession.model_validate({k: v for k, v in d.items() if k not in ("_id", "user_id")}) for d in docs]


class DynamoPlanningSessionStore:
    """AWS store — DynamoDB table thyme-planning-sessions (user_id, session_id)."""

    def __init__(self, table_name: str | None = None, region: str | None = None) -> None:
        import boto3

        self._table = boto3.resource("dynamodb", region_name=region or config.AWS_REGION).Table(
            table_name or config.PLANNING_SESSIONS_TABLE
        )

    def add(self, user_id: str, session: PlanningSession) -> None:
        item = {k: (Decimal(str(v)) if isinstance(v, float) else v) for k, v in session.model_dump().items()}
        self._table.put_item(Item={"user_id": user_id, **item})

    def list_for_user(self, user_id: str) -> list[PlanningSession]:
        from boto3.dynamodb.conditions import Key

        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {"KeyConditionExpression": Key("user_id").eq(user_id)}
        while True:
            resp = self._table.query(**kwargs)
            items.extend(resp.get("Items", []))
            if not resp.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        sessions = [
            PlanningSession.model_validate({
                k: (float(v) if isinstance(v, Decimal) and k == "seconds_taken" else int(v) if isinstance(v, Decimal) else v)
                for k, v in item.items() if k != "user_id"
            })
            for item in items
        ]
        return sorted(sessions, key=lambda s: s.created_at)


def get_planning_session_store() -> PlanningSessionStore:
    if config.THYME_ENV == "aws":
        return DynamoPlanningSessionStore()
    if config.MONGO_URI:
        return MongoPlanningSessionStore()
    return LocalPlanningSessionStore()


# ---- reading -------------------------------------------------------------------------


def month_summary(user_id: str, month: str, store: PlanningSessionStore | None = None) -> dict[str, Any]:
    """Totals for sessions approved in `month` ("YYYY-MM", the user's local calendar month)."""
    sessions = [s for s in (store or get_planning_session_store()).list_for_user(user_id) if s.approved_on.startswith(month)]
    return {"month": month, **summarize(sessions), "assumptions": ASSUMPTIONS}


def week_summary(user_id: str, week_start: str, store: PlanningSessionStore | None = None) -> dict[str, Any] | None:
    """Planning done for the week starting `week_start`, or None if no plan was approved for it."""
    # Weeks used to start on Sunday: a record saved under the day before belongs to this week.
    starts = {week_start, (date.fromisoformat(week_start) - timedelta(days=1)).isoformat()}
    sessions = [s for s in (store or get_planning_session_store()).list_for_user(user_id) if s.week_start in starts]
    return {**summarize(sessions), "assumptions": ASSUMPTIONS} if sessions else None
