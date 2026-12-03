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

**4. Start both**, each in its own terminal, both from the **repo root** (not from `frontend/` — `npm run web` only exists in the root `package.json`):

```bash
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8765 --reload
npm run web
```

Open <http://localhost:5173>. API health check: <http://127.0.0.1:8765/api/health>.

**5. Starter data loads itself** — nothing to click. On first start the API imports the bundled starter recipes (about 300) **once** into the shared **Thyme library**, resolving their ingredients against the shared `ingredients.json` table (see [Ingredients & AI resolution](#ingredients--ai-resolution) below). It runs in the background, takes roughly 10–30 seconds, and is skipped on later starts. Browse it under **Library → Thyme library**; Explore searches it automatically. Rate a recipe 4+ and it also shows up in **My library**, and **Make it my own** copies one into your own library to edit. Admins can re-import it from the **Admin** page (**Reseed Thyme library**). To skip the automatic import (for example in tests), set `THYME_SEED_SHARED_LIBRARY=false`. If you previously copied the starter set into your own library, use **Profile → System → Remove my copied starter recipes** (it shows what will be removed and asks first).

Most of the app (Explore, recipes, search) requires signing in via Cognito. For anonymous local testing only, set `THYME_ALLOW_ANON=true` in `.env`.

### Backfilling Thyme library instructions

The bundled catalog has no instructions, so they are read once from each recipe's own page (its schema.org JSON-LD; no AI) and kept **locally** in `backend/data/catalog_instructions.json`. That file is gitignored and never committed, because the repo is public.

```bash
cd backend
../.venv/bin/python scripts/backfill_catalog_instructions.py --dry-run --limit 5   # try a few, writes nothing
../.venv/bin/python scripts/backfill_catalog_instructions.py                       # full run, roughly 10 minutes
```

It respects robots.txt, waits about 2 seconds between requests to a site, identifies itself as `ThymeRecipeBot/0.1 (class project)`, and prints found / missing / failed per site. Re-running resumes; `--refresh` refetches everything. Then restart the API, or use **Admin → Reseed Thyme library**, to merge the steps in. The same pass also saves each page's `recipeYield`; at seeding it fills in any recipe whose catalog row has no servings (the catalog's own servings win). To fetch **only** the yields you're missing, without revisiting everything, run it with `--yield-only` (it skips recipes that already have a saved yield or catalog servings, keeps instructions already found, and obeys the same politeness rules). Recipes with no entry stay as they are, and the drawer links to the original page for them.

**Deploying:** the file is not in git, so copy `backend/data/catalog_instructions.json` to the server's data folder (`backend/data/` next to the API), then run **Admin → Reseed Thyme library**.

## Budget-aware planning

Needs a saved budget (**Budget** page or the setup wizard), a Kroger store (**Profile → Kroger Connection**) and Kroger credentials on the server; without any of these planning works exactly as before and the plan card just says prices are unavailable.

- **Drafting:** each day's recipe is picked to keep the running grocery total under your weekly budget (monthly ÷ 4.33), preferring recipes that share ingredients with the rest of the plan. Pantry items aren't counted; each ingredient is priced once (full package, lowest price, as at checkout).
- **Refining in the Plan chat:** "make it cheaper" (also "save money", "less expensive", "lower the cost", "fit my budget"…), "keep it under $N" (a cap for that plan only), and "swap Tuesday for something cheaper". Every edit recomputes the meter. If the plan is over budget when you approve it, you're asked first: **Make it cheaper** or **Add to calendar anyway**.
- **Events:** approved meals are saved with the recipe id in the event's private properties (`thyme_recipe_id`) so the **Budget** page can price the week. Older events are matched to recipes by meal name.
- **Budget page:** pick a week to see confirmed meals with costs, the meter, and the combined grocery list. The recipe drawer shows an estimated cost too. The logic lives in `backend/app/modules/budget/` (`planning.py`, `plan_edits.py`, `week.py`); the calendar module only has small hooks.

### Time saved

After you approve a plan, its card says "Thyme planned your week in X min (about Y min saved)", and the Budget page shows the same for that week plus a **Time saved this month** total (handy as evaluation evidence). Every approved plan is also logged per user (meals planned, seconds taken, estimated minutes saved; DynamoDB table `thyme-planning-sessions` on AWS, a JSON file locally).

- **X is measured:** the time from the planning request in Ask Thyme to approving the plan (follow-up edits like "make it cheaper" count, because they are part of getting to a plan you'd approve).
- **Y is an estimate:** a manual baseline minus X, never below zero. The baseline uses three assumptions, all defined in one place, `backend/app/modules/budget/timesaved.py` (the plan card's "How is this estimated?" tooltip reads them from there):

| Assumption | Minutes | Counted |
| --- | --- | --- |
| `MINUTES_PER_MEAL_CHOICE`: browsing, picking a recipe and checking it fits that evening | 10 | per meal |
| `MINUTES_FOR_GROCERY_LIST`: writing one combined grocery list for the week | 15 | per plan |
| `MINUTES_FOR_PRICE_CHECK`: looking up prices at your store | 5 | per plan, only if Thyme priced it |

So a priced 5-dinner plan approved after 4 minutes is about 5 × 10 + 15 + 5 − 4 = 66 minutes saved. These are round-number guesses, not measurements; change the constants if your own experience differs.

## Busy days

When no normal meal fits a day (no free time, or too little), the planner offers ways to still eat well instead of skipping it. Only options that really fit your calendar are shown, the best one is pre-selected (style preference, your ratings, budget cost, variety) and the card shows the rest as choices with when the hands-on time happens.

| Choice | What it needs | Calendar |
| --- | --- | --- |
| **Slow cooker / pressure cooker** | a free window of at least the recipe's hands-on minutes that morning or earlier, early enough that it's done by your usual dinner time | `Prep <meal> (N min)` |
| **Leftovers** | the previous day has a planned meal and a window for a 25% longer double batch | `Cook <meal> (double batch)` on the earlier day; nothing on the busy day |
| **Make ahead** | a prep window the day before, plus a reheat/bake window before dinner when the recipe still needs cooking | `Prep <meal> (N min)` the day before, `Reheat or bake <meal> (N min)` on the day |
| **Quick** | a gap of at least 15 minutes in the hour before dinner | `Cook: <meal>` |
| **Skip** | always | nothing |

Switch in chat: "make Tuesday leftovers", "slow cooker for Friday" (ask again for the next recipe), "instant pot for Monday", "make-ahead for Thursday", "quick meal for Wednesday", "skip Friday". Prep steps are calendar events of a separate type: they never count as the day's meal, and Budget counts a busy-day dinner once.

**Recipe planning info.** Each recipe can have `prep_styles` (slow cooker, pressure cooker, make ahead, quick, freezer) and `hands_on_minutes`. They are derived from the title, tags, times and instructions (all the keywords and defaults are in `backend/app/modules/recipes/prep_style.py`), suggested by the existing AI metadata call (validated; no extra call), filled in when the Thyme library seeds, and editable on your own recipes in the recipe editor ("Busy-day planning"). Recipes without stored values are derived on the fly.

**Budget.** A double batch buys a second package of the **bulk** ingredients only (meat and other proteins, fresh produce, dairy, canned goods, pasta/rice/grains, bread and tortillas), shown as ×2 on the grocery list. Spices, dried herbs, seasoning packets, oils, vinegars, condiments and sauces, baking staples and other pantry staples are never doubled (`NON_DOUBLED_CATEGORIES` in `backend/app/modules/budget/planning.py`).

## Household size

Your household size is the **default servings** setting (set it in the setup wizard or Profile → Preferences).

- **Recipe drawer:** the ingredient list has a servings stepper that starts at your household size, shows "Scaled for 6 (×1.5)" with fractions as ½ ¾ 1⅓, and has "Reset to recipe". Lines with no readable quantity stay as written. It is display only; the stored recipe never changes.
- **Only people-servings scale.** Many catalog recipes only give a yield like "24 cookies" or "1 (9-inch) pie crust". Thyme keeps that wording (`yield_text`) and does not scale (or count packages for) a recipe whose number counts things, or one with no servings listed.
- **Grocery packages:** scale factor = household ÷ recipe servings (×2 more for a double batch). From a factor of 1.5, bulk ingredients (the same rule as double batches) buy `ceil(factor)` packages, shown as ×2, ×3 and so on; everything else stays at one package, and any factor below 1.5 stays at one.
- **Natural leftovers:** a recipe that serves at least twice your household is marked "Makes enough for 2 dinners". On a busy day the planner can use it as a leftovers night with no doubling, no extra cooking and no extra cost.

## Leftovers

- **After "I made this"** the recipe drawer asks "Any leftovers?" (servings, default = recipe servings minus your household when positive; use-by date, default 3 days, `LEFTOVER_USE_BY_DAYS` in `backend/app/modules/pantry.py`). Saving adds "Leftover <recipe>" to your pantry.
- **Pantry page:** leftovers have their own "Leftovers" group, soonest use-by first, with expired ones flagged; edit servings or use-by, or mark them used up. Leftovers are not ingredients: Find, Budget and the planner's ingredient matching never see them.
- **Planning:** a leftover with enough servings for your household and a use-by date still ahead is offered as a **leftovers night**. On a busy day it's one of the choices (it costs $0, needs no cooking and no groceries, and wins over a slow cooker when it is about to expire); on a normal day you get a one-click offer on the day before its use-by date, and nothing is replaced unless you accept. Chat: "use leftovers on Thursday". Approving the plan uses the item up.
- **Planned leftovers:** approving a plan that includes a recipe serving more than your household (with no leftovers night planned for it) adds the extra servings to your pantry, available from that meal's day. A double batch or a natural-leftovers recipe whose leftovers night is already in the plan is not added twice.
- **Perishables:** when drafting, recipes that use fresh produce, fresh herbs, dairy, or an opened can of coconut milk or carton of broth that the plan already bought get an extra weight (`PERISHABLE_INGREDIENT_BONUS` in `budget/planning.py`), on top of the shared-ingredient bonus, so partial packages get used up.

## Comments on Thyme library recipes

Everyone signed in can read and post comments at the bottom of a Thyme library recipe (not on your own copies). Comments show the author's display name as it was when they posted (never an email; "A Thyme cook" if there's none) and when, newest first, ten at a time with "Load more".

- **Guardrails:** plain text only (always rendered as text, never HTML); 1-1000 characters after trimming; line breaks are kept but other control characters, invisible direction overrides and zero-width characters are rejected; 3 comments a minute and 30 a day per user.
- **Deleting:** you can delete your own comments; admins (the `admins` group) can delete any.
- **Reporting:** "Report" hides a comment for the reporter and lists it under **Admin → Reported comments**, where an admin can keep it or delete it.
- **Storage:** Local JSON / MongoDB, or DynamoDB `thyme-recipe-comments` on AWS (see `infra/dynamodb.tf`; the rate limit reads its `user_id`+`created_at` index).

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

Add ingredients you have on hand under **Pantry**. In Explore's **Ask Thyme** chat, the filter chips (and **More filters**) can require a recipe to use at least one pantry item; pantry matches also receive a small ranking boost. The Pantry page is the shared source for manual entries and chat updates.

## Tests

```bash
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pytest backend/tests
```

## Module ownership

| Area | Backend | Frontend |
|------|---------|----------|
| Recipes / ingredients | `recipes`, `ingredients` | `pages/Profile.tsx`, `modules/rag/LibraryPage.tsx` |
| RAG / Search | `rag` | `modules/rag` |
| Explore (home page: picks, this week, Ask Thyme chat) | `explore` | `modules/explore` |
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
