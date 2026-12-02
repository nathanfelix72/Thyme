# Thyme

AI meal-planning agent — modular FastAPI + React/Vite scaffold for a six-person team.

- Schematic: [docs/SCHEMATIC.md](docs/SCHEMATIC.md)
- AWS deploy: [docs/PLAN_B_AWS.md](docs/PLAN_B_AWS.md)

## Run locally

**1. Backend** (Python 3.10+), from the repo root:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
cp .env.example .env               # Windows: Copy-Item .env.example .env
```

**2. Database** — MongoDB, via Docker:

```bash
docker compose up -d
```

Uncomment `MONGO_URI`/`MONGO_DB_NAME` in `.env` (already set to the right local values). Without this, recipe/ingredient data falls back to plain JSON files under `backend/data/` — fine for a quick look, but Mongo is what the team actually uses, so prefer it.

**3. Frontend**, in a second terminal:

```bash
cd frontend
npm install
```

**4. Start both**, each in its own terminal (repo root, venv active for the API):

```bash
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8765 --reload
npm run web
```

Open <http://localhost:5173>. API health check: <http://127.0.0.1:8765/api/health>.

**5. Starter data loads itself** — nothing to click. On first start the API imports the bundled starter recipes (about 300) **once** into the shared **Thyme library**, resolving their ingredients against the shared `ingredients.json` table (see [Ingredients & AI resolution](#ingredients--ai-resolution) below). It runs in the background, takes roughly 10–30 seconds, and is skipped on later starts. Browse it under **Library → Thyme library**; Find searches it automatically. Rate a recipe 4+ and it also shows up in **My library**, and **Make it my own** copies one into your own library to edit. Admins can re-import it from the **Admin** page (**Reseed Thyme library**). To skip the automatic import (for example in tests), set `THYME_SEED_SHARED_LIBRARY=false`. If you previously copied the starter set into your own library, use **Profile → System → Remove my copied starter recipes** (it shows what will be removed and asks first).

Most of the app (Find, recipes, search) requires signing in via Cognito. For anonymous local testing only, set `THYME_ALLOW_ANON=true` in `.env`.

## LLM / BYOK

| Mode | Who pays | Setup |
|------|----------|-------|
| Ollama `qwen2.5:7b` (default) | Nobody | `ollama pull qwen2.5:7b`, then `ollama serve` |
| OpenAI / Anthropic (BYOK) | Whoever pastes the key | AI settings → save key → Test chat |

Set per-account in **AI settings** (default provider + optional per-task overrides). **Profile** holds display name/theme (System tab) and units/servings/allergies (Preferences tab). Keys are encrypted under `backend/data/` locally, DynamoDB on AWS.

## Ingredients & AI resolution

Ingredient matching (quantity/unit split, plural & modifier handling — "warm water" and "water" are the same ingredient) is deterministic, no LLM. Anything it can't place lands in `needs_check` on that recipe.

To resolve those automatically, use **Library → Resolve ingredient gaps**, optionally with "ask AI" checked — this runs an LLM-assisted agent (two independent checks guard against bad merges) that either aliases a name onto an existing ingredient or drafts a new one (`status: "draft"`, for later review). Works with Ollama or BYOK, same as chat.

The ingredients table lives in Mongo once you're running it, auto-seeded from `backend/app/modules/recipes/data/ingredients.json` on first use. If you clean it up, write the current table back to that same file and commit it, so teammates get the improved version instead of re-seeding from scratch.

Add ingredients you have on hand under **Pantry**. In Find, **Advanced filters** can require a recipe to use at least one pantry item; pantry matches also receive a small ranking boost. The Pantry page is the shared source for manual entries and chat updates.

## Tests

```bash
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pytest backend/tests
```

## Module ownership

| Area | Backend | Frontend |
|------|---------|----------|
| Recipes / ingredients | `recipes`, `ingredients` | `pages/Profile.tsx`, `modules/rag/LibraryPage.tsx` |
| RAG / Find / Search | `rag` | `modules/rag` |
| Plan | `calendar` | `calendar` |
| Shop | `shop` | `shop` |
| Budget | `budget` | `budget` |
| AI settings / BYOK | `settings`, `shared/llm.py` | `pages/AiSettings.tsx` |
| Shared UI | — | `components`, `pages` |

## Auth

- **Log in**: top nav (`/login`) — Cognito email/password.
- **Admin** (`/admin`): lists Cognito users, grants/revokes the `admins` group.

## Production

Static site + EC2 API behind CloudFront, Cognito + DynamoDB for auth/storage, BYOK only (no Ollama on the box). Full details, cost, and deploy commands: [docs/PLAN_B_AWS.md](docs/PLAN_B_AWS.md).

Push to `main` (frontend changes) auto-deploys via [`.github/workflows/deploy-frontend.yml`](.github/workflows/deploy-frontend.yml).
