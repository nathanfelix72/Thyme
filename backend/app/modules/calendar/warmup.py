"""Load the local model, the recipe-search weights and likely prices when the Plan page opens, so the first plan isn't the one
that waits for them (about 40 seconds on a laptop after a restart). Best effort; a no-op for BYOK providers'
models, which have nothing to load."""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager

log = logging.getLogger("thyme.warmup")
_lock = threading.Lock()
WARM_FOR_SECONDS = 5 * 60  # a warm-up this recent is still good (the model itself stays loaded: agent.KEEP_ALIVE)
_last_warmed: float | None = None
_planning = 0  # chat requests being answered right now
_count = threading.Lock()


@contextmanager
def planning():
    """Wraps a planning request. Ollama answers one request at a time, so nothing else should be queued then."""
    global _planning
    with _count:
        _planning += 1
    try:
        yield
    finally:
        with _count:
            _planning -= 1


def warm(user_id: str) -> None:
    """At most one at a time, never while a plan is being made, and not again within a few minutes."""
    global _last_warmed
    if _planning or (_last_warmed is not None and time.monotonic() - _last_warmed < WARM_FOR_SECONDS):
        return
    if not _lock.acquire(blocking=False):
        return
    try:
        _load(user_id)
        _last_warmed = time.monotonic()
    finally:
        _lock.release()


def _load(user_id: str) -> None:
    try:
        from app.modules import pantry as pantry_store
        from app.modules.budget import planning
        from app.modules.calendar import agent, agent_tools
        from app.modules.settings.store import get_store

        candidates = agent_tools.find_meal_recipes(user_id=user_id, query="easy dinner main course", limit=20)
        if get_store().get(user_id).provider == "ollama" and not _planning:
            model = agent.get_agent_model(user_id)  # same options as planning, so Ollama doesn't reload it
            model.num_predict = 1
            # The planner's own instructions, so Ollama has them processed before the first request.
            try:
                agent.interpret_request(model, "Plan my dinners", "America/Boise", [], pantry_store.list_items(user_id), days_chosen=True)
            except ValueError:
                pass  # one token isn't a plan; loading was the point
        # Prices are cached in memory for a day: look up the likely dinners' ingredients now.
        session = planning.open_drafting_session(user_id)
        if session is not None:
            found = [session.needs(c["recipe_id"]) for c in candidates]
            session.prefetch([need for recipe in found if recipe for need in recipe.needs])
    except Exception:  # noqa: BLE001 - only a head start
        log.info("planner warm-up skipped", exc_info=True)
