"""Thyme API entrypoint.

Run from repo root (venv active):
  uvicorn app.main:app --reload --app-dir backend --port 8080
"""

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.modules.shared import config  # noqa: F401  # load .env early
from app.modules.admin.router import router as admin_router
from app.modules.budget.router import router as budget_router
from app.modules.calendar.router import router as calendar_router
from app.modules.calendar.week_plan_router import router as week_plan_router
from app.modules.drive.router import router as drive_router
from app.modules.ingredients.router import router as ingredients_router
from app.modules.pantry_router import router as pantry_router
from app.modules.rag.router import router as rag_router
from app.modules.recipes.comments_router import admin_router as comment_admin_router
from app.modules.recipes.comments_router import router as recipe_comments_router
from app.modules.recipes.images_router import router as recipe_images_router
from app.modules.recipes.marks_router import router as recipe_marks_router
from app.modules.recipes.router import router as recipes_router
from app.modules.recipes.shared_router import router as shared_library_router
from app.modules.recipes.smart_import_router import router as smart_import_router
from app.modules.settings.router import router as settings_router
from app.modules.shop.cart_router import router as cart_router
from app.modules.shop.kroger_router import router as kroger_router
from app.modules.shop.order_router import router as order_router
from app.modules.shop.router import router as shop_router

logger = logging.getLogger("thyme")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        from app.modules.rag.index import warm_embeddings

        warm_embeddings()
        logger.info("embedding model warmed (%s)", config.EMBEDDING_MODEL)
    except Exception as exc:
        logger.warning("embedding warmup skipped: %s", exc)
    if config.SEED_SHARED_LIBRARY:
        # Background: parsing + embedding ~300 recipes must not block startup.
        threading.Thread(target=_seed_shared_library, name="seed-shared", daemon=True).start()
    yield


def _seed_shared_library() -> None:
    try:
        from app.modules.recipes.shared_library import ensure_shared_catalog

        ensure_shared_catalog()
    except Exception:  # noqa: BLE001
        logger.warning("shared Thyme library seeding failed", exc_info=True)


app = FastAPI(title="Thyme API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "https://dv5md9hmzm76i.cloudfront.net",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(settings_router)
app.include_router(admin_router)
app.include_router(rag_router)
app.include_router(recipe_marks_router)  # before recipes_router: /marks must not match /{recipe_id}
app.include_router(drive_router)
app.include_router(recipe_images_router)
app.include_router(smart_import_router)  # before recipes_router
app.include_router(shared_library_router)  # before recipes_router: /shared, /starter-copies
app.include_router(recipe_comments_router)  # /shared/{id}/comments, also before recipes_router
app.include_router(comment_admin_router)
app.include_router(recipes_router)
app.include_router(ingredients_router)
app.include_router(pantry_router)
app.include_router(calendar_router)
app.include_router(week_plan_router)
app.include_router(shop_router)
app.include_router(kroger_router)
app.include_router(order_router)
app.include_router(cart_router)
app.include_router(budget_router)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "thyme-api",
        "env": config.THYME_ENV,
        "default_llm": f"ollama:{config.OLLAMA_MODEL}",
    }

