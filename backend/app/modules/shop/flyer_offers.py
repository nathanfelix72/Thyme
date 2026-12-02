"""Offers printed on the weekly ad's artwork, not on any one item.

"Save $15 when you spend $60 on select baby items" is a banner on the
flyer page; Flipp's item data only has the items' shared fine print. So,
once per flyer:

1. Stitch the flyer's page images (public 256px tiles) into one strip.
2. Cover every item tile with grey, so only banners and headings are left
   and no item price can be misread: item prices stay Flipp's.
3. Have the user's Claude model read the offers, a slice at a time.
4. Keep money offers whose fine print matches ad items, linked to them.

Runs in the background and is saved until the ad ends. Users whose AI
provider can't read images (or who have no Claude key) simply get none.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from app.modules.shared import config
from app.modules.shop import flipp
from app.modules.shop.schemas import FlyerLayout, FlyerOffer, SaleItem, WeeklyAd

logger = logging.getLogger(__name__)

TILE_URL = "https://f.wishabi.net/{path}{zoom}_{x}_{y}.jpg"
_TILE = 256
# Zoom level whose pixels are about 2.3 flyer units: fine print is readable.
_TARGET_UNITS_PER_PIXEL = 2.3
_SLICE_WIDTH = 1500
_SLICE_STEP = 1200  # overlap, so a banner cut by one slice is whole in the next
_MOSTLY_COVERED = 0.95  # slices this covered by items are skipped
_TILE_WORKERS = 8
_RETRY_SECONDS = 30 * 60
_MATCH = 0.6  # fine-print word overlap needed to link an offer to an item
_COVER = (235, 235, 235)

_lock = threading.Lock()
_memory: dict[int, "_Run"] = {}


class _Read(BaseModel):
    headline: str = Field(description="The offer's main English text, as printed.")
    kind: Literal["spend_save", "buy_save", "percent_off", "points", "other"]
    spend: float | None = Field(None, description="Dollars to spend, e.g. 60.")
    save: float | None = Field(None, description="Dollars off, e.g. 15.")
    buy_count: int | None = Field(None, description="Items to buy, for buy-N offers.")
    percent: float | None = None
    applies_to: str = Field(description="What it applies to, e.g. 'select baby items'.")
    fine_print: str = Field("", description="The English fine print, as printed; '' if none.")


class _Reads(BaseModel):
    offers: list[_Read]


PROMPT = """This is part of a grocery store's weekly ad. Every product tile has been covered with a grey box; only banners, headings and background are left.

List each OFFER printed in what is left: a discount or reward for meeting a condition, such as "save $15 when you spend $60 on baby items", "buy 5 save $5", "20% off", or "earn 4x points". Copy numbers exactly. Read the English text only (skip the Spanish version). Ignore section titles, slogans and ads without an offer. Skip an offer cut off at the image edge unless its amount and condition are fully visible. If there are none, return an empty list."""


# --- the image ---------------------------------------------------------------

def _zoom(layout: FlyerLayout) -> int:
    """The zoom level nearest the target sharpness."""
    return min(
        range(len(layout.resolutions)),
        key=lambda z: abs(layout.resolutions[z] - _TARGET_UNITS_PER_PIXEL),
    )


def _fetch_tile(url: str, client: httpx.Client) -> Image.Image | None:
    """One tile, or None if missing. Tests replace this."""
    resp = client.get(url)
    if resp.status_code != 200:
        return None
    return Image.open(io.BytesIO(resp.content)).convert("RGB")


Box = tuple[float, float, float, float]  # left, top, right, bottom; y down


def masked_strip(layout: FlyerLayout, covers: list[Box]) -> tuple[Image.Image, float]:
    """The whole flyer as one image with each cover box painted grey, and
    how many flyer units one pixel is."""
    zoom = _zoom(layout)
    scale = layout.resolutions[zoom]
    width = int(round(layout.width / scale))
    height = int(round(layout.height / scale))
    cols, rows = (width - 1) // _TILE + 1, (height - 1) // _TILE + 1
    strip = Image.new("RGB", (cols * _TILE, height), "white")
    jobs = [(x, y) for x in range(cols) for y in range(rows)]
    with httpx.Client(timeout=20) as client, ThreadPoolExecutor(_TILE_WORKERS) as pool:
        tiles = pool.map(
            lambda xy: (xy, _fetch_tile(
                TILE_URL.format(path=layout.path, zoom=zoom, x=xy[0], y=xy[1]), client
            )),
            jobs,
        )
        for (x, y), tile in tiles:
            if tile is not None:
                # Tile rows count up from the bottom of the flyer.
                strip.paste(tile, (x * _TILE, height - y * _TILE - tile.size[1]))
    strip = strip.crop((0, 0, width, height))
    draw = ImageDraw.Draw(strip)
    for left, top, right, bottom in covers:
        draw.rectangle([left / scale, top / scale, right / scale, bottom / scale], fill=_COVER)
    return strip, scale


def _slices(strip: Image.Image) -> list[Image.Image]:
    """Overlapping slices, skipping ones that are almost all covered."""
    out = []
    width = strip.size[0]
    for x in range(0, width, _SLICE_STEP):
        piece = strip.crop((x, 0, min(x + _SLICE_WIDTH, width), strip.size[1]))
        total = piece.size[0] * piece.size[1]
        counts = {colour: n for n, colour in piece.getcolors(maxcolors=total) or []}
        covered = counts.get(_COVER, 0) / max(1, total)
        if covered < _MOSTLY_COVERED:
            out.append(piece)
        if x + _SLICE_WIDTH >= width:
            break
    return out


# --- reading and linking -----------------------------------------------------

def _read_slice(user_id: str, piece: Image.Image) -> list[_Read]:
    """The offers in one slice, read by the user's Claude model. Tests
    replace this."""
    from langchain_core.messages import HumanMessage

    from app.modules.settings.store import get_store
    from app.modules.shared.llm import build_chat_model

    settings = get_store().get(user_id)
    options = {}
    if config.SALE_MATCH_CLAUDE_EFFORT:
        options["output_config"] = {"effort": config.SALE_MATCH_CLAUDE_EFFORT}
    model = build_chat_model(
        "anthropic",
        anthropic_api_key=settings.anthropic_api_key,
        anthropic_model=config.SALE_MATCH_CLAUDE_MODEL,
        anthropic_options=options,
    )
    reader = model.with_structured_output(_Reads, method="json_schema", include_raw=True)
    buf = io.BytesIO()
    piece.save(buf, "JPEG", quality=88)
    message = HumanMessage(content=[
        {"type": "text", "text": PROMPT},
        {"type": "image", "source_type": "base64", "mime_type": "image/jpeg",
         "data": base64.b64encode(buf.getvalue()).decode()},
    ])
    out = reader.invoke([message])
    if out.get("parsing_error") or out.get("parsed") is None:
        raise ValueError(f"unreadable answer: {out.get('parsing_error')}")
    usage = getattr(out["raw"], "usage_metadata", None) or {}
    logger.info(
        "flyer offers: %s in / %s out tokens", usage.get("input_tokens"), usage.get("output_tokens")
    )
    return out["parsed"].offers


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


def _same_fine_print(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= _MATCH


def link(reads: list[_Read], items: list[SaleItem]) -> list[FlyerOffer]:
    """Money offers whose fine print matches ad items, each with those
    items. Points, credit-card bonuses and offers matching no item go."""
    out: dict[tuple[Any, ...], FlyerOffer] = {}
    for read in reads:
        if read.kind not in ("spend_save", "buy_save", "percent_off"):
            continue
        ids = [i.id for i in items if i.fine_print and _same_fine_print(read.fine_print, i.fine_print)]
        if not ids:
            continue
        # The same offer read in two overlapping slices counts once.
        key = (read.kind, read.spend, read.save, read.buy_count, read.percent, tuple(ids))
        out.setdefault(key, FlyerOffer(
            headline=read.headline,
            kind=read.kind,
            spend=read.spend,
            save=read.save,
            buy_count=read.buy_count,
            percent=read.percent,
            applies_to=read.applies_to,
            fine_print=read.fine_print,
            item_ids=ids,
        ))
    return list(out.values())


# --- background run and saving -----------------------------------------------

@dataclass
class _Run:
    reads: list[_Read] | None = None  # None until read
    running: bool = False
    last_attempt: float = 0.0
    error: bool = False


def _spawn(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _cache_dir() -> Path:
    return Path(config.DATA_DIR) / "flipp" / "offers"


def _read_cache(flyer_id: int) -> list[_Read] | None:
    try:
        saved = json.loads((_cache_dir() / f"{flyer_id}.json").read_text(encoding="utf-8"))
        return [_Read(**r) for r in saved["reads"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache(flyer_id: int, valid_to: str, reads: list[_Read]) -> None:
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
        payload = {"valid_to": valid_to, "reads": [r.model_dump() for r in reads]}
        (folder / f"{flyer_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        logger.warning("could not save flyer offers %s", flyer_id, exc_info=True)


def _item_boxes(flyer_id: int) -> list[Box]:
    """Where each item tile is on the flyer. Tests replace this."""
    raw = flipp._get(f"{flipp.FLYERS_API}/flyers/{flyer_id}/flyer_items", {"locale": "en-us"})
    boxes = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("display_type") != flipp._PRODUCT:
            continue
        try:
            # Flipp's y grows upward from 0 at the top edge, so negate it.
            boxes.append((float(item["left"]), -float(item["top"]),
                          float(item["right"]), -float(item["bottom"])))
        except (KeyError, TypeError, ValueError):
            continue
    return boxes


def _read_flyer(run: _Run, user_id: str, ad: WeeklyAd) -> None:
    reads: list[_Read] | None = None
    try:
        assert ad.layout is not None
        strip, _scale = masked_strip(ad.layout, _item_boxes(ad.flyer_id))
        reads = []
        for piece in _slices(strip):
            reads.extend(_read_slice(user_id, piece))
    except Exception as exc:  # network, image or model trouble: try later
        logger.warning("reading flyer offers failed: %s", exc)
        reads = None
    finally:
        with _lock:
            run.running = False
            run.last_attempt = time.monotonic()
            run.error = reads is None
            if reads is not None:
                run.reads = reads
        if reads is not None:
            _write_cache(ad.flyer_id, ad.valid_to, reads)


def _can_read_images(user_id: str) -> bool:
    from app.modules.settings.store import get_store

    settings = get_store().get(user_id)
    return settings.provider_for("shop_agent") == "anthropic" and bool(
        settings.anthropic_api_key
    )


def offers_for(user_id: str, ad: WeeklyAd) -> tuple[list[FlyerOffer], bool]:
    """Offers on this ad's artwork, linked to its items, and whether they
    are still being read. Starts the reading once the item details (whose
    fine print the offers are linked by) are in."""
    if ad.loading or ad.layout is None:
        return [], False
    with _lock:
        run = _memory.get(ad.flyer_id)
        if run is None:
            run = _Run(reads=_read_cache(ad.flyer_id))
            _memory[ad.flyer_id] = run
        due = run.last_attempt == 0.0 or (
            time.monotonic() >= run.last_attempt + _RETRY_SECONDS
        )
        start = run.reads is None and not run.running and due and _can_read_images(user_id)
        if start:
            run.running = True
        reads = list(run.reads or [])
        loading = run.running
    if start:
        _spawn(lambda: _read_flyer(run, user_id, ad))
    return link(reads, ad.items), loading
