"""Shared configuration helpers."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[3]
REPO_ROOT = BACKEND_ROOT.parent
DATA_DIR = BACKEND_ROOT / "data"

load_dotenv(BACKEND_ROOT / ".env")
load_dotenv(REPO_ROOT / ".env")

# Hugging Face: optional auth for model downloads (does not speed local inference)
_hf = os.getenv("HF_TOKEN", "").strip()
if _hf:
    os.environ.setdefault("HF_TOKEN", _hf)
    os.environ.setdefault("HUGGING_FACE_HUB_TOKEN", _hf)

# local | aws
THYME_ENV = os.getenv("THYME_ENV", "local")
DEFAULT_USER_ID = os.getenv("THYME_DEFAULT_USER_ID", "local-dev")
# When false (default), Cognito Bearer token is required — no anonymous local-dev.
ALLOW_ANON = os.getenv("THYME_ALLOW_ANON", "false").lower() in {"1", "true", "yes"}

# Local laptop testing (same as 590R-AI labs)
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))

# Optional Fernet key for encrypting BYOK secrets at rest
THYME_SECRETS_KEY = os.getenv("THYME_SECRETS_KEY", "")

# Optional local Mongo (docker compose up -d, repo root) — when set, recipe
# storage uses MongoRecipeStore instead of per-user JSON files. Ignored when
# THYME_ENV=aws (Dynamo always wins there).
MONGO_URI = os.getenv("MONGO_URI", "").strip()
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "thyme")

# AWS (filled from Terraform outputs — safe to use in local for Cognito login/admin)
AWS_REGION = os.getenv("AWS_REGION", "us-west-1")
USER_SECRETS_TABLE = os.getenv("USER_SECRETS_TABLE", "thyme-user-secrets")
RECIPES_TABLE = os.getenv("RECIPES_TABLE", "thyme-recipes")
BUDGET_TABLE = os.getenv("BUDGET_TABLE", "thyme-budget-settings")
RECIPE_MARKS_TABLE = os.getenv("RECIPE_MARKS_TABLE", "thyme-recipe-marks")
PLANNING_SESSIONS_TABLE = os.getenv("PLANNING_SESSIONS_TABLE", "thyme-planning-sessions")
RECIPE_COMMENTS_TABLE = os.getenv("RECIPE_COMMENTS_TABLE", "thyme-recipe-comments")
GOOGLE_DRIVE_TABLE = os.getenv("GOOGLE_DRIVE_TABLE", "thyme-google-drive")
# Private S3 bucket for uploaded recipe photos (AWS mode). Locally they live under data/recipe-images/.
RECIPE_IMAGES_BUCKET = os.getenv("RECIPE_IMAGES_BUCKET", "").strip()

# Load the starter catalog into the shared Thyme library on startup if it is missing.
SEED_SHARED_LIBRARY = os.getenv("THYME_SEED_SHARED_LIBRARY", "true").strip().lower() not in ("0", "false", "no")
COGNITO_USER_POOL_ID = os.getenv("COGNITO_USER_POOL_ID", "us-west-1_Oqxx0Qvpk")
COGNITO_APP_CLIENT_ID = os.getenv(
    "COGNITO_APP_CLIENT_ID",
    "3aj94humt4rjn2gu9uklv9sd5j",
)

# Phase 1 RAG — local Chroma + optional Tavily web search
CHROMA_DIR = Path(os.getenv("CHROMA_DIR", str(DATA_DIR / "chroma")))
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")

# Google Calendar OAuth (Plan page — separate from Cognito)
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REDIRECT_URI = os.getenv(
    "GOOGLE_REDIRECT_URI",
    "http://127.0.0.1:8765/api/calendar/google/callback",
).strip()
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173").rstrip("/")

# Kroger (Kroger Connection tab). Redirects to the frontend's /profile, which
# forwards to that tab to finish the link signed in.
KROGER_CLIENT_ID = os.getenv("KROGER_CLIENT_ID", "").strip()
KROGER_CLIENT_SECRET = os.getenv("KROGER_CLIENT_SECRET", "").strip()
# Claude model for the shopping agent only; empty = the app's usual Claude model.
SHOP_AGENT_CLAUDE_MODEL = os.getenv("SHOP_AGENT_CLAUDE_MODEL", "").strip()
# Claude model for matching the weekly ad to recipe ingredients only (a
# simple, repeated task, so a small model). Effort empty = the model's own
# default; "low" was tried and missed many matches.
SALE_MATCH_CLAUDE_MODEL = (
    os.getenv("SALE_MATCH_CLAUDE_MODEL", "").strip() or "claude-haiku-5-5"
)
SALE_MATCH_CLAUDE_EFFORT = os.getenv("SALE_MATCH_CLAUDE_EFFORT", "").strip()
# Choose recipes: a stronger model plans and revises, small ones check the
# plan against each priority. Effort empty = the model's own default.
MEAL_PLANNER_CLAUDE_MODEL = (
    os.getenv("MEAL_PLANNER_CLAUDE_MODEL", "").strip() or "claude-sonnet-5-5"
)
MEAL_PLANNER_CLAUDE_EFFORT = (
    os.getenv("MEAL_PLANNER_CLAUDE_EFFORT", "").strip() or "medium"
)
KROGER_REDIRECT_URI = (
    os.getenv("KROGER_REDIRECT_URI", "").strip() or f"{FRONTEND_ORIGIN}/profile"
)

