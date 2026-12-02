"""Recipe photos: validate + re-encode uploads, store them privately, serve them to the owner.

Uploads are re-encoded to JPEG with Pillow, which drops every byte of EXIF/GPS/ICC metadata
(the new file is written without any). Two sizes are kept: a ~1600 px display image and a
~400 px thumbnail. Files live under a key "<user>/<recipe>/<version>"; the version changes on
every upload, so URLs are immutable and replaced files can be deleted.

Local: backend/data/recipe-images/<key>/{display,thumb}.jpg.
AWS:   private S3 bucket (RECIPE_IMAGES_BUCKET), same key layout; only the API role can reach it.
"""

from __future__ import annotations

import io
import re
import shutil
import uuid
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageOps, UnidentifiedImageError

from app.modules.recipes.schemas import Recipe
from app.modules.shared import config

try:  # HEIC (iPhone) support
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:  # noqa: BLE001 — HEIC just becomes "unsupported"
    pillow_heif = None  # type: ignore[assignment]

# ---- limits ---------------------------------------------------------------
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000  # decompression-bomb guard (checked from the header, before decoding)
DISPLAY_PX = 1600
THUMB_PX = 400
DISPLAY_QUALITY = 85
THUMB_QUALITY = 80
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "HEIF"}
VARIANTS = ("display", "thumb")

Image.MAX_IMAGE_PIXELS = MAX_PIXELS  # Pillow also refuses (2x this) on its own


class ImageError(ValueError):
    """A rejected upload; the message is safe to show. `status` is the HTTP status to use."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Processed:
    display: bytes
    thumb: bytes


def _flatten(img: Image.Image) -> Image.Image:
    """RGB, with any transparency composited onto white (JPEG has no alpha)."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        base = Image.new("RGB", rgba.size, (255, 255, 255))
        base.paste(rgba, mask=rgba.getchannel("A"))
        return base
    return img.convert("RGB")


def _encode(img: Image.Image, longest_edge: int, quality: int) -> bytes:
    scaled = img.copy()
    scaled.thumbnail((longest_edge, longest_edge), Image.Resampling.LANCZOS)  # never upscales
    out = io.BytesIO()
    # No exif=/icc_profile= arguments: the output carries no metadata at all.
    scaled.save(out, format="JPEG", quality=quality, optimize=True, progressive=True)
    return out.getvalue()


def process_upload(data: bytes) -> Processed:
    """Validate by CONTENT (not file name) and re-encode. Raises ImageError."""
    if not data:
        raise ImageError("That file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ImageError("That photo is larger than 10 MB.", status=413)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(io.BytesIO(data))
            fmt = img.format
            width, height = img.size
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ImageError("That photo has too many pixels. Use one under 40 megapixels.") from None
    except (UnidentifiedImageError, OSError, ValueError):
        raise ImageError("That doesn't look like a photo. Use a JPG, PNG, WebP or HEIC image.") from None
    if fmt not in ALLOWED_FORMATS:
        raise ImageError("Only JPG, PNG, WebP and HEIC photos are supported.")
    if width * height > MAX_PIXELS:
        raise ImageError("That photo has too many pixels. Use one under 40 megapixels.")
    try:
        img.load()  # decode now so a truncated or corrupt file fails here
        img = ImageOps.exif_transpose(img)  # apply the camera's rotation, then forget it
        img = _flatten(img)
        return Processed(_encode(img, DISPLAY_PX, DISPLAY_QUALITY), _encode(img, THUMB_PX, THUMB_QUALITY))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ImageError("That photo is damaged and couldn't be read.") from None


# ---- keys -----------------------------------------------------------------

_PART = re.compile(r"[A-Za-z0-9_-]{1,80}")


def safe_part(value: str) -> str:
    """One path component made of safe characters only (so a key can never escape its folder)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", value)[:80] or "_"


def new_key(user_id: str, recipe_id: str) -> str:
    return f"{safe_part(user_id)}/{safe_part(recipe_id)}/{uuid.uuid4().hex[:12]}"


def key_owner(key: str) -> str:
    return key.split("/", 1)[0]


def owns_key(user_id: str, key: str | None) -> bool:
    return bool(key) and key_owner(key) == safe_part(user_id)


def _valid_key(key: str) -> bool:
    parts = key.split("/")
    return len(parts) == 3 and all(_PART.fullmatch(p) for p in parts)


# ---- storage --------------------------------------------------------------


class ImageStore(Protocol):
    def put(self, key: str, variant: str, data: bytes) -> None: ...

    def get(self, key: str, variant: str) -> bytes | None: ...

    def delete_prefix(self, key: str) -> None: ...


class LocalImageStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or (config.DATA_DIR / "recipe-images")).resolve()

    def _dir(self, key: str) -> Path:
        if not _valid_key(key):
            raise ImageError("Bad image key.", status=404)
        path = (self.root / key).resolve()
        if self.root not in path.parents:  # belt and braces on top of the key check
            raise ImageError("Bad image key.", status=404)
        return path

    def put(self, key: str, variant: str, data: bytes) -> None:
        folder = self._dir(key)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{variant}.jpg").write_bytes(data)

    def get(self, key: str, variant: str) -> bytes | None:
        if variant not in VARIANTS:
            return None
        path = self._dir(key) / f"{variant}.jpg"
        return path.read_bytes() if path.is_file() else None

    def delete_prefix(self, key: str) -> None:
        shutil.rmtree(self._dir(key), ignore_errors=True)


class S3ImageStore:
    """Private bucket, reached only through the API role. Nothing is public or presigned."""

    def __init__(self, bucket: str | None = None, region: str | None = None, client=None) -> None:
        import boto3

        self.bucket = bucket or config.RECIPE_IMAGES_BUCKET
        self._s3 = client or boto3.client("s3", region_name=region or config.AWS_REGION)

    def _object(self, key: str, variant: str) -> str:
        if not _valid_key(key):
            raise ImageError("Bad image key.", status=404)
        return f"{key}/{variant}.jpg"

    def put(self, key: str, variant: str, data: bytes) -> None:
        self._s3.put_object(
            Bucket=self.bucket,
            Key=self._object(key, variant),
            Body=data,
            ContentType="image/jpeg",
            ServerSideEncryption="AES256",
        )

    def get(self, key: str, variant: str) -> bytes | None:
        if variant not in VARIANTS:
            return None
        try:
            return self._s3.get_object(Bucket=self.bucket, Key=self._object(key, variant))["Body"].read()
        except self._s3.exceptions.NoSuchKey:
            return None

    def delete_prefix(self, key: str) -> None:
        objects = [{"Key": self._object(key, v)} for v in VARIANTS]
        self._s3.delete_objects(Bucket=self.bucket, Delete={"Objects": objects, "Quiet": True})


def get_image_store() -> ImageStore:
    if config.THYME_ENV == "aws":
        if not config.RECIPE_IMAGES_BUCKET:
            raise ImageError("Photo uploads aren't set up on this server yet.", status=503)
        return S3ImageStore()
    return LocalImageStore()


def delete_files(user_id: str, key: str | None, store: ImageStore | None = None) -> None:
    """Delete a recipe's stored photo, but only if the key really belongs to this user."""
    if not key or not owns_key(user_id, key):
        return
    try:
        (store or get_image_store()).delete_prefix(key)
    except Exception:  # noqa: BLE001 — a failed cleanup must never block deleting the recipe
        import logging

        logging.getLogger("thyme").warning("could not delete photo files for %s", key, exc_info=True)


# ---- operations used by the API -------------------------------------------


def set_photo(
    user_id: str,
    recipe: Recipe,
    data: bytes,
    recipe_store,
    image_store: ImageStore | None = None,
) -> Recipe:
    """Process + store a new photo, point the recipe at it, delete the old one."""
    from datetime import datetime, timezone

    processed = process_upload(data)
    image_store = image_store or get_image_store()
    key = new_key(user_id, recipe.recipe_id)
    try:
        image_store.put(key, "display", processed.display)
        image_store.put(key, "thumb", processed.thumb)
        updated = recipe.model_copy(
            update={"image_key": key, "updated_at": datetime.now(timezone.utc).isoformat()}
        )
        recipe_store.put(updated)
    except Exception:
        delete_files(user_id, key, image_store)
        raise
    delete_files(user_id, recipe.image_key, image_store)
    return updated


def clear_photo(user_id: str, recipe: Recipe, recipe_store, image_store: ImageStore | None = None) -> Recipe:
    """Remove the uploaded photo AND any external link, so the recipe shows its placeholder."""
    from datetime import datetime, timezone

    updated = recipe.model_copy(
        update={"image_key": None, "image_url": None, "updated_at": datetime.now(timezone.utc).isoformat()}
    )
    recipe_store.put(updated)
    delete_files(user_id, recipe.image_key, image_store)
    return updated
