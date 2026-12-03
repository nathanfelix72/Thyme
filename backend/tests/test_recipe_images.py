"""Recipe photos: upload validation, metadata stripping, storage, ownership, cleanup,
web-import image extraction, and the image fields in API responses."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from PIL import Image

from app.modules.recipes import images, web
from app.modules.recipes.schemas import Recipe, clean_image_url
from app.modules.recipes.store import LocalRecipeStore

USER = "local-dev"
OTHER = {"X-User-Id": "someone-else"}


# ---- image builders -------------------------------------------------------


def make_image(size=(800, 600), color=(200, 50, 50), fmt="JPEG", mode="RGB", exif=None) -> bytes:
    img = Image.new(mode, size, color if mode == "RGB" else None)
    out = io.BytesIO()
    kwargs = {"exif": exif} if exif is not None else {}
    img.save(out, format=fmt, **kwargs)
    return out.getvalue()


def exif_with_gps(orientation: int | None = None) -> Image.Exif:
    exif = Image.Exif()
    exif[0x010F] = "SECRET-CAMERA-MAKER"  # Make
    exif[0x0110] = "SECRET-MODEL"
    exif[0x8825] = {1: "N", 2: (37.0, 25.0, 19.0), 3: "W", 4: (122.0, 5.0, 1.0)}  # GPS IFD
    if orientation:
        exif[0x0112] = orientation
    return exif


def make_recipe(store, recipe_id="r1", user=USER, **extra) -> Recipe:
    recipe = Recipe(user_id=user, recipe_id=recipe_id, source="upload", title="Soup", raw_text="Soup", **extra)
    store.put(recipe)
    return recipe


@pytest.fixture()
def store(tmp_data):
    return LocalRecipeStore(root=tmp_data / "recipes")


def upload(client, data: bytes, recipe_id="r1", name="photo.jpg", headers=None):
    return client.post(f"/api/recipes/{recipe_id}/image", files={"file": (name, data, "image/jpeg")}, headers=headers or {})


def photo_dir(tmp_data: Path) -> Path:
    return tmp_data / "recipe-images"


def stored_files(tmp_data: Path) -> list[str]:
    root = photo_dir(tmp_data)
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*.jpg")) if root.exists() else []


# ---- processing: sizes, metadata, rotation --------------------------------


def test_makes_a_display_image_and_a_thumbnail():
    out = images.process_upload(make_image((3000, 2000)))
    display, thumb = Image.open(io.BytesIO(out.display)), Image.open(io.BytesIO(out.thumb))
    assert display.format == "JPEG" and max(display.size) == images.DISPLAY_PX == 1600
    assert thumb.format == "JPEG" and max(thumb.size) == images.THUMB_PX == 400
    assert display.size == (1600, 1067) and thumb.size == (400, 267)  # aspect ratio kept
    assert len(out.thumb) < len(out.display)


def test_small_photos_are_not_upscaled():
    out = images.process_upload(make_image((300, 200)))
    assert Image.open(io.BytesIO(out.display)).size == (300, 200)
    assert Image.open(io.BytesIO(out.thumb)).size == (300, 200)


def test_exif_and_gps_are_stripped():
    original = make_image((600, 400), exif=exif_with_gps())
    assert b"SECRET-CAMERA-MAKER" in original  # the test photo really carries metadata
    assert Image.open(io.BytesIO(original)).getexif().get_ifd(0x8825)  # ...including GPS
    out = images.process_upload(original)
    for blob in (out.display, out.thumb):
        img = Image.open(io.BytesIO(blob))
        assert dict(img.getexif()) == {} and not img.getexif().get_ifd(0x8825)
        assert "exif" not in img.info and "icc_profile" not in img.info
        assert b"SECRET-CAMERA" not in blob and b"Exif" not in blob and b"GPS" not in blob


def test_exif_rotation_is_applied_before_metadata_is_dropped():
    out = images.process_upload(make_image((200, 100), exif=exif_with_gps(orientation=6)))  # camera held sideways
    assert Image.open(io.BytesIO(out.display)).size == (100, 200)  # now upright (portrait)


def test_png_with_transparency_becomes_a_white_background_jpeg():
    img = Image.new("RGBA", (50, 50), (255, 0, 0, 0))  # fully transparent
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    out = images.process_upload(buf.getvalue())
    pixel = Image.open(io.BytesIO(out.display)).getpixel((10, 10))
    assert all(channel > 245 for channel in pixel)  # white, not black


@pytest.mark.parametrize("fmt", ["PNG", "WEBP", "JPEG"])
def test_accepts_png_webp_and_jpeg(fmt):
    out = images.process_upload(make_image((300, 300), fmt=fmt))
    assert Image.open(io.BytesIO(out.display)).format == "JPEG"


def test_accepts_heic_and_converts_to_jpeg():
    heic = make_image((320, 240), fmt="HEIF")
    assert heic[4:12] == b"ftypheic" or b"ftyp" in heic[:16]
    out = images.process_upload(heic)
    img = Image.open(io.BytesIO(out.display))
    assert img.format == "JPEG" and img.size == (320, 240)


# ---- validation -----------------------------------------------------------


def reject(data: bytes) -> images.ImageError:
    with pytest.raises(images.ImageError) as exc:
        images.process_upload(data)
    return exc.value


def test_rejects_empty_and_oversized_files():
    assert "empty" in str(reject(b""))
    big = reject(b"\xff\xd8" + b"0" * (images.MAX_UPLOAD_BYTES + 1))
    assert big.status == 413 and "10 MB" in str(big)


def test_rejects_things_that_are_not_images_whatever_the_name():
    assert "doesn't look like a photo" in str(reject(b"%PDF-1.4 not an image"))
    assert "doesn't look like a photo" in str(reject(b"<html>hi</html>"))


def test_rejects_unsupported_image_formats():
    assert "Only JPG, PNG, WebP and HEIC" in str(reject(make_image((20, 20), fmt="GIF", mode="RGB")))
    assert "Only JPG, PNG, WebP and HEIC" in str(reject(make_image((20, 20), fmt="BMP")))


def test_rejects_truncated_or_corrupt_images():
    good = make_image((400, 400), fmt="PNG")
    assert "damaged" in str(reject(good[: len(good) // 2]))


@pytest.mark.parametrize("side", [7000, 9000])  # 49M px (over our cap) and 81M px (over Pillow's own 2x limit)
def test_rejects_decompression_bombs_from_the_header_alone(side):
    # Greyscale and all white: tiny on disk, enormous once decoded.
    buf = io.BytesIO()
    Image.new("L", (side, side), 255).save(buf, format="PNG")
    assert len(buf.getvalue()) < images.MAX_UPLOAD_BYTES  # it would pass the size check
    assert "too many pixels" in str(reject(buf.getvalue()))


# ---- API: upload, serve, ownership ----------------------------------------


def test_upload_stores_both_sizes_and_returns_the_image_fields(client, store, tmp_data):
    make_recipe(store)
    res = upload(client, make_image((2400, 1600), exif=exif_with_gps()))
    assert res.status_code == 200, res.text
    body = res.json()
    key = body["image_key"]
    assert key.startswith("local-dev/r1/") and body["image_url"] is None
    assert body["image"] == f"/api/recipe-images/{key}/display" and body["thumb"] == f"/api/recipe-images/{key}/thumb"
    assert stored_files(tmp_data) == [f"{key}/display.jpg", f"{key}/thumb.jpg"]
    assert store.get(USER, "r1").image_key == key  # persisted
    assert "image" not in store._read(USER)["r1"]  # derived URLs are never written to storage


def test_owner_can_fetch_both_sizes_with_immutable_caching(client, store):
    make_recipe(store)
    body = upload(client, make_image((2400, 1600))).json()
    shown = client.get(body["image"])
    thumb = client.get(body["thumb"])
    assert shown.status_code == 200 and shown.headers["content-type"] == "image/jpeg"
    assert "immutable" in shown.headers["cache-control"] and "private" in shown.headers["cache-control"]
    assert Image.open(io.BytesIO(shown.content)).size == (1600, 1067)
    assert Image.open(io.BytesIO(thumb.content)).size == (400, 267)


def test_nobody_else_can_fetch_my_photo(client, store):
    make_recipe(store)
    body = upload(client, make_image()).json()
    assert client.get(body["image"], headers=OTHER).status_code == 404
    assert client.get(body["thumb"], headers=OTHER).status_code == 404
    assert client.get("/api/recipe-images/local-dev/r1/nonexistent/display").status_code == 404
    assert client.get(body["image"].replace("/display", "/original")).status_code == 404  # unknown variant


def test_image_route_cannot_be_used_to_read_other_files(client, store):
    make_recipe(store)
    upload(client, make_image())
    for evil in ("../local-dev/r1/x/display", "..%2F..%2Fetc/passwd/x/display", "local-dev/../../x/display"):
        assert client.get(f"/api/recipe-images/{evil}").status_code in (404, 422)


def test_cannot_add_a_photo_to_someone_elses_recipe(client, store, tmp_data):
    make_recipe(store, "theirs", user="someone-else")
    assert upload(client, make_image(), recipe_id="theirs").status_code == 404
    assert client.delete("/api/recipes/theirs/image").status_code == 404
    assert stored_files(tmp_data) == [] and store.get("someone-else", "theirs").image_key is None


def test_cannot_add_a_photo_to_a_thyme_library_recipe(client, store, tmp_data):
    shared = Recipe(user_id="shared", recipe_id="thyme-R1", source="upload", title="Pie", raw_text="Pie")
    store.put(shared)
    res = upload(client, make_image(), recipe_id="thyme-R1")
    assert res.status_code == 403 and "read-only" in res.json()["detail"]
    assert client.delete("/api/recipes/thyme-R1/image").status_code == 403
    assert stored_files(tmp_data) == []


def test_unknown_recipe_and_bad_uploads_are_clean_errors(client, store, tmp_data):
    assert upload(client, make_image(), recipe_id="nope").status_code == 404
    make_recipe(store)
    bad = upload(client, b"not an image", name="evil.jpg")
    assert bad.status_code == 400 and "doesn't look like a photo" in bad.json()["detail"]
    assert upload(client, b"\xff\xd8" + b"0" * (images.MAX_UPLOAD_BYTES + 1)).status_code == 413
    assert stored_files(tmp_data) == [] and store.get(USER, "r1").image_key is None


def test_replacing_a_photo_deletes_the_old_files(client, store, tmp_data):
    make_recipe(store)
    first = upload(client, make_image(color=(255, 0, 0))).json()["image_key"]
    second = upload(client, make_image(color=(0, 0, 255))).json()["image_key"]
    assert first != second  # new version, so the URL (and browser cache) changes
    assert stored_files(tmp_data) == [f"{second}/display.jpg", f"{second}/thumb.jpg"]


def test_removing_a_photo_deletes_files_and_clears_the_link_too(client, store, tmp_data):
    make_recipe(store, image_url="https://example.com/cake.jpg")
    key = upload(client, make_image()).json()["image_key"]
    res = client.delete("/api/recipes/r1/image")
    assert res.status_code == 200
    body = res.json()
    assert body["image"] is None and body["thumb"] is None and body["image_key"] is None and body["image_url"] is None
    assert stored_files(tmp_data) == []
    assert client.get(f"/api/recipe-images/{key}/display").status_code == 404


def test_deleting_a_recipe_deletes_its_photo(client, store, tmp_data):
    make_recipe(store)
    upload(client, make_image())
    assert len(stored_files(tmp_data)) == 2
    assert client.delete("/api/recipes/r1").status_code == 200
    assert stored_files(tmp_data) == []


def test_a_client_cannot_aim_a_recipe_at_someone_elses_photo(client, store, tmp_data):
    # Victim has a photo on disk.
    make_recipe(store, "victim-recipe", user="someone-else")
    victim_key = images.new_key("someone-else", "victim-recipe")
    images.LocalImageStore(tmp_data / "recipe-images").put(victim_key, "display", b"victim-bytes")
    # Attacker imports a recipe whose body claims the victim's key.
    body = Recipe(user_id=USER, recipe_id="mine", source="web", title="Mine", raw_text="x", image_key=victim_key).model_dump()
    assert client.post("/api/recipes/import", json=body).status_code == 200
    assert store.get(USER, "mine").image_key is None  # server dropped it
    client.delete("/api/recipes/mine")
    assert stored_files(tmp_data) == [f"{victim_key}/display.jpg"]  # and deleting it touched nothing of theirs


def test_deleting_never_removes_files_outside_the_users_own_folder(tmp_data):
    store = images.LocalImageStore(tmp_data / "recipe-images")
    key = images.new_key("someone-else", "r")
    store.put(key, "display", b"x")
    images.delete_files("local-dev", key, store)  # not theirs
    assert store.get(key, "display") == b"x"
    images.delete_files("someone-else", key, store)
    assert store.get(key, "display") is None


# ---- image fields in responses --------------------------------------------


def test_responses_include_the_image_fields(client, store, monkeypatch):
    make_recipe(store, image_url="https://example.com/soup.jpg")
    single = client.get("/api/recipes/r1").json()
    assert single["image"] == single["thumb"] == single["image_url"] == "https://example.com/soup.jpg"
    row = client.get("/api/recipes/list").json()["recipes"][0]
    assert row["image"] == row["thumb"] == "https://example.com/soup.jpg" and row["image_key"] is None

    key = upload(client, make_image()).json()["image_key"]
    row = client.get("/api/recipes/list").json()["recipes"][0]
    assert row["image"] == f"/api/recipe-images/{key}/display" and row["thumb"].endswith("/thumb")  # upload wins over link

    from app.modules.rag import service as rag_service

    monkeypatch.setattr(rag_service, "get_recipe_store", lambda: store)
    monkeypatch.setattr(rag_service, "search_recipes", lambda *a, **k: [{"recipe_id": "r1", "score": 0.9, "metadata": {}, "document": ""}])
    hit = client.post("/api/rag/search", json={"include_web": False}).json()["results"][0]["recipe"]
    assert hit["image"] == f"/api/recipe-images/{key}/display" and hit["thumb"].endswith("/thumb")


def test_recipes_without_a_picture_have_null_image_fields(client, store):
    make_recipe(store)
    body = client.get("/api/recipes/r1").json()
    assert body["image"] is None and body["thumb"] is None and body["image_url"] is None and body["image_key"] is None
    assert "image" not in store._read(USER)["r1"]


def test_external_image_links_are_cleaned():
    assert clean_image_url("https://a.com/x.jpg") == "https://a.com/x.jpg"
    assert clean_image_url("http://a.com/x.jpg") == "https://a.com/x.jpg"  # upgraded: browsers block mixed content
    for bad in ("javascript:alert(1)", "data:image/png;base64,AAAA", "//a.com/x.jpg", "ftp://a.com/x.jpg", "https://a.com/a b.jpg", "https://a.com/" + "x" * 3000, "", None, 5):
        assert clean_image_url(bad) is None
    assert Recipe(user_id="u", recipe_id="r", source="web", title="t", image_url="javascript:x").image_url is None


# ---- web import: image from JSON-LD / og:image ----------------------------

PAGE = "https://food.example.com/recipes/pie"


def soup_of(html: str) -> tuple[BeautifulSoup, dict | None]:
    soup = BeautifulSoup(html, "html.parser")
    return soup, web.find_recipe_jsonld(soup)


def ld(image_json: str) -> str:
    return f'<html><head><script type="application/ld+json">{{"@type":"Recipe","name":"Pie","image":{image_json}}}</script></head></html>'


@pytest.mark.parametrize(
    "image_json, expected",
    [
        ('"https://cdn.example.com/pie.jpg"', "https://cdn.example.com/pie.jpg"),
        ('["https://cdn.example.com/a.jpg", "https://cdn.example.com/b.jpg"]', "https://cdn.example.com/a.jpg"),
        ('{"@type":"ImageObject","url":"https://cdn.example.com/obj.jpg"}', "https://cdn.example.com/obj.jpg"),
        ('[{"@type":"ImageObject","url":"https://cdn.example.com/first.jpg"}, "https://cdn.example.com/b.jpg"]', "https://cdn.example.com/first.jpg"),
        ('"/images/pie.jpg"', "https://food.example.com/images/pie.jpg"),  # relative -> absolute
        ('"//cdn.example.com/p.jpg"', "https://cdn.example.com/p.jpg"),  # protocol-relative
        ('"http://cdn.example.com/p.jpg"', "https://cdn.example.com/p.jpg"),  # upgraded
        ('["javascript:alert(1)", "https://cdn.example.com/ok.jpg"]', "https://cdn.example.com/ok.jpg"),  # bad one skipped
        ('"data:image/png;base64,AAAA"', None),
        ('42', None),
    ],
)
def test_jsonld_image_forms(image_json, expected):
    soup, node = soup_of(ld(image_json))
    assert web.recipe_image_from_page(soup, node, PAGE) == expected


def test_og_image_is_the_fallback_when_jsonld_has_none():
    html = '<html><head><meta property="og:image" content="https://cdn.example.com/og.jpg"><script type="application/ld+json">{"@type":"Recipe","name":"Pie"}</script></head></html>'
    soup, node = soup_of(html)
    assert web.recipe_image_from_page(soup, node, PAGE) == "https://cdn.example.com/og.jpg"


def test_jsonld_image_beats_og_image():
    html = '<html><head><meta property="og:image" content="https://cdn.example.com/og.jpg"><script type="application/ld+json">{"@type":"Recipe","name":"Pie","image":"https://cdn.example.com/ld.jpg"}</script></head></html>'
    soup, node = soup_of(html)
    assert web.recipe_image_from_page(soup, node, PAGE) == "https://cdn.example.com/ld.jpg"


def test_og_image_and_twitter_image_on_a_page_with_no_jsonld():
    soup, node = soup_of('<html><head><meta property="og:image" content="/img/og.png"></head><body>hi</body></html>')
    assert node is None and web.recipe_image_from_page(soup, node, PAGE) == "https://food.example.com/img/og.png"
    soup, node = soup_of('<html><head><meta name="twitter:image" content="https://t.example.com/t.jpg"></head></html>')
    assert web.recipe_image_from_page(soup, node, PAGE) == "https://t.example.com/t.jpg"


def test_no_image_anywhere_is_none():
    soup, node = soup_of('<html><head><meta property="og:image" content="javascript:x"></head></html>')
    assert web.recipe_image_from_page(soup, node, PAGE) is None


def test_page_fetch_returns_text_method_and_image(monkeypatch):
    html = ld('"https://cdn.example.com/pie.jpg"').replace('"name":"Pie"', '"name":"Pie","recipeIngredient":["1 cup flour"],"recipeInstructions":"Bake."')
    monkeypatch.setattr(web, "fetch_html", lambda url: (PAGE, html))
    page = web.recipe_page_from_url(PAGE)
    assert page.method == "jsonld" and page.image_url == "https://cdn.example.com/pie.jpg" and "flour" in page.text
    assert web.recipe_text_from_url(PAGE)[0] == PAGE  # the old 3-tuple helper still works


def test_preview_url_returns_the_page_image_and_saves_nothing(client, store, monkeypatch):
    from app.modules.recipes import normalize, service

    html = ld('"https://cdn.example.com/pie.jpg"').replace('"name":"Pie"', '"name":"Pie","recipeIngredient":["1 cup flour"],"recipeInstructions":"Bake."')
    monkeypatch.setattr(web, "fetch_html", lambda url: (PAGE, html))
    monkeypatch.setattr(service, "normalize_document", lambda uid, text, **k: [(s, normalize.metadata_from_rules(s)) for s in normalize.heuristic_segments(text)])
    res = client.post("/api/recipes/preview-url", json={"url": PAGE})
    assert res.status_code == 200, res.text
    recipe = res.json()[0]
    assert recipe["image_url"] == recipe["image"] == recipe["thumb"] == "https://cdn.example.com/pie.jpg"
    assert store.list_for_user(USER) == []  # a preview never saves
    # "Use this image" unchecked: the client sends it back without the link, and it stays off.
    recipe["image_url"] = None
    saved = client.post("/api/recipes/import", json=recipe)
    assert saved.status_code == 200 and saved.json()["image"] is None


# ---- S3 backend (stubbed client) ------------------------------------------


class FakeS3:
    class exceptions:  # noqa: N801
        class NoSuchKey(Exception):
            pass

    def __init__(self):
        self.objects: dict[str, dict] = {}

    def put_object(self, **kw):
        self.objects[kw["Key"]] = kw

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self.exceptions.NoSuchKey()
        return {"Body": io.BytesIO(self.objects[Key]["Body"])}

    def delete_objects(self, Bucket, Delete, **kw):
        for item in Delete["Objects"]:
            self.objects.pop(item["Key"], None)


def test_s3_backend_stores_privately_encrypted_and_cleans_up():
    s3 = FakeS3()
    store = images.S3ImageStore(bucket="thyme-recipe-images", client=s3)
    key = images.new_key("user-1", "recipe-1")
    store.put(key, "display", b"D")
    store.put(key, "thumb", b"T")
    sent = s3.objects[f"{key}/display.jpg"]
    assert sent["Bucket"] == "thyme-recipe-images" and sent["ServerSideEncryption"] == "AES256" and sent["ContentType"] == "image/jpeg"
    assert "ACL" not in sent  # never public
    assert store.get(key, "display") == b"D" and store.get(key, "thumb") == b"T" and store.get("user-1/recipe-1/missing", "display") is None
    store.delete_prefix(key)
    assert s3.objects == {} and store.get(key, "display") is None


def test_s3_backend_rejects_keys_that_could_escape_the_prefix():
    store = images.S3ImageStore(bucket="b", client=FakeS3())
    for evil in ("../x/y/z", "a/b", "a/b/c/d", "a/../b/c"):
        with pytest.raises(images.ImageError):
            store.put(evil, "display", b"x")


def test_aws_mode_picks_s3_and_needs_a_bucket(monkeypatch):
    from app.modules.shared import config

    monkeypatch.setattr(config, "THYME_ENV", "aws")
    monkeypatch.setattr(config, "RECIPE_IMAGES_BUCKET", "")
    with pytest.raises(images.ImageError) as exc:
        images.get_image_store()
    assert exc.value.status == 503
    monkeypatch.setattr(config, "RECIPE_IMAGES_BUCKET", "thyme-recipe-images")
    monkeypatch.setattr(images, "S3ImageStore", lambda: "s3-store")
    assert images.get_image_store() == "s3-store"
