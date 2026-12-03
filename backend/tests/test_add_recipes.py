"""The combined "Add recipes" flow: one job for files, web links, Drive links and pasted text/JSON,
the .json converter, photos listed as "coming soon", and review-before-save for everything.
Detection rules themselves are in test_input_detect.py (shared fixture table)."""

from __future__ import annotations

import json
import time

import pytest

from app.modules.recipes import converters, extract, input_detect, normalize, smart_import as si, web
from app.modules.recipes.converters import ConversionError
from test_drive_import import ID, build_family_folder, drive_app, fake, gstate  # noqa: F401  (fixtures)
from test_smart_import import PUMPKIN, STEW, make_zip, pipeline  # noqa: F401  (fixture)

USER = "local-dev"
ENDPOINT = "/api/recipes/smart-import"


# ---- the .json converter --------------------------------------------------

RECIPE = {
    "@context": "https://schema.org",
    "@type": "Recipe",
    "name": "Pumpkin Cookies",
    "image": "https://img.example.com/pumpkin.jpg",
    "recipeYield": "24 cookies",
    "recipeIngredient": ["2 cups flour", "1 cup pumpkin puree"],
    "recipeInstructions": [{"@type": "HowToStep", "text": "Mix."}, {"@type": "HowToStep", "text": "Bake at 350."}],
}


def sections(doc, raw: bytes | None = None):
    return converters.json_sections(raw if raw is not None else json.dumps(doc).encode())


def test_single_recipe_object_maps_name_ingredients_and_steps():
    (section,) = sections(RECIPE)
    assert section.name == "Pumpkin Cookies" and section.lines[0].bold
    text = section.text
    assert "Servings: 24 cookies" in text and "- 2 cups flour" in text and "- 1 cup pumpkin puree" in text
    assert "1. Mix." in text and "2. Bake at 350." in text
    assert section.image_url == "https://img.example.com/pumpkin.jpg"


def test_a_list_of_recipes_is_one_section_each():
    found = sections([RECIPE, {**RECIPE, "name": "Banana Bread", "image": None}])
    assert [s.name for s in found] == ["Pumpkin Cookies", "Banana Bread"] and found[1].image_url is None


def test_graph_finds_the_recipes_among_other_nodes():
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebSite", "name": "Site"}, {"@type": "Person"}, RECIPE]}
    (section,) = sections(graph)
    assert section.name == "Pumpkin Cookies"


def test_type_given_as_an_array():
    (section,) = sections({**RECIPE, "@type": ["Recipe", "Thing"]})
    assert section.name == "Pumpkin Cookies"


def test_recipes_nested_in_an_item_list():
    doc = {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": RECIPE}, {"@type": "ListItem", "item": {**RECIPE, "name": "B"}}]}
    assert [s.name for s in sections(doc)] == ["Pumpkin Cookies", "B"]


@pytest.mark.parametrize(
    "instructions, expected",
    [
        ("Mix well. Bake.", ["1. Mix well. Bake."]),
        (["Mix.", "Bake."], ["1. Mix.", "2. Bake."]),
        ([{"@type": "HowToStep", "text": "Mix."}], ["1. Mix."]),
        ([{"@type": "HowToSection", "name": "Dough", "itemListElement": [{"@type": "HowToStep", "text": "Mix."}]}, {"@type": "HowToSection", "name": "Bake", "itemListElement": [{"@type": "HowToStep", "text": "Bake."}]}], ["[Dough]", "1. Mix.", "[Bake]", "2. Bake."]),
    ],
)
def test_instruction_shapes(instructions, expected):
    (section,) = sections({**RECIPE, "recipeInstructions": instructions})
    lines = section.text.split("Instructions:\n", 1)[1].splitlines()
    assert lines == expected


@pytest.mark.parametrize(
    "image, expected",
    [
        ("https://i.example/a.jpg", "https://i.example/a.jpg"),
        (["https://i.example/a.jpg", "https://i.example/b.jpg"], "https://i.example/a.jpg"),
        ({"@type": "ImageObject", "url": "https://i.example/o.jpg"}, "https://i.example/o.jpg"),
        ("http://i.example/a.jpg", "https://i.example/a.jpg"),
        ("/relative/a.jpg", None),  # there's no page to resolve it against
        ("javascript:alert(1)", None),
        (42, None),
        (None, None),
    ],
)
def test_image_forms(image, expected):
    assert sections({**RECIPE, "image": image})[0].image_url == expected


def test_html_in_text_is_cleaned_like_web_import():
    (section,) = sections({**RECIPE, "recipeIngredient": ["<b>2</b> cups  flour"]})
    assert "- 2 cups flour" in section.text


def test_other_json_is_pretty_printed_text():
    (section,) = sections({"title": "Grandma", "notes": ["a", "b"]})
    assert section.name is None and section.image_url is None
    assert section.text == json.dumps({"title": "Grandma", "notes": ["a", "b"]}, indent=2)
    assert sections([])[0].text == "[]"


def test_unicode_and_bom_survive():
    raw = "﻿".encode("utf-8") + json.dumps({"@type": "Recipe", "name": "Crème brûlée", "recipeIngredient": ["1 cup crème"]}, ensure_ascii=False).encode("utf-8")
    (section,) = sections(None, raw)
    assert section.name == "Crème brûlée" and "crème" in section.text


@pytest.mark.parametrize("bad", [b"", b"not json", b'{"a": ', b"\xff\xfe\x00"])
def test_invalid_json_is_a_clear_error(bad):
    with pytest.raises(ConversionError, match="isn't valid JSON"):
        converters.json_sections(bad)


def test_huge_non_recipe_json_is_refused():
    with pytest.raises(ConversionError, match="too large"):
        sections({"blob": "x" * (converters.MAX_JSON_TEXT_CHARS + 10)})


def test_json_is_a_supported_type_everywhere():
    assert ".json" in converters.SUPPORTED_EXTS
    assert extract.extract_lines("r.json", json.dumps(RECIPE).encode())[0].text == "Pumpkin Cookies"  # the older endpoints too
    sources, skipped = si.collect_sources([("r.json", json.dumps(RECIPE).encode())])
    assert [s.path for s in sources] == ["r.json"] and skipped == []


# ---- helpers for the API tests --------------------------------------------


def wait(client, job_id):
    for _ in range(200):
        body = client.get(f"{ENDPOINT}/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def start(client, *, text="", files=None, kind=""):
    data = {"text": text, **({"input_kind": kind} if kind else {})}
    return client.post(ENDPOINT, data=data, files=files or None)


def page(title="Pie", image=None, ingredients=("1 cup flour", "2 eggs", "1 cup sugar")):
    node = {"@type": "Recipe", "name": title, "recipeIngredient": list(ingredients), "recipeInstructions": "Bake it well."}
    if image:
        node["image"] = image
    return f'<html><head><script type="application/ld+json">{json.dumps(node)}</script></head><body></body></html>'


@pytest.fixture()
def sites(monkeypatch):
    """Web pages by URL; unknown URLs fail like an unreachable site. Records every fetch."""
    pages: dict[str, str] = {}
    fetched: list[str] = []
    monkeypatch.setattr(normalize, "invoke_structured", lambda *_args, **_kwargs: normalize.ListedIngredientsOut(ingredients=[]))

    def fetch(url):
        fetched.append(url)
        if url not in pages:
            raise web.UrlFetchError("Couldn't reach that page.")
        return url, pages[url]

    monkeypatch.setattr(web, "fetch_html", fetch)
    return pages, fetched


# ---- JSON through the job -------------------------------------------------


def test_a_json_file_goes_through_the_job_with_its_image_link(client, pipeline):
    store, _ = pipeline
    start_res = client.post(ENDPOINT, files=[("files", ("recipes.json", json.dumps([RECIPE, {**RECIPE, "name": "Banana Bread", "image": None}]).encode(), "application/json"))])
    done = wait(client, start_res.json()["job_id"])
    assert done["status"] == "done" and sorted(i["title"] for i in done["items"]) and len(done["items"]) == 2
    assert {i["image_url"] for i in done["items"]} == {"https://img.example.com/pumpkin.jpg", None}
    assert store.list_for_user(USER) == []  # review first


def test_verbatim_source_is_kept_for_json_recipes(client, pipeline):
    store, _ = pipeline
    done = wait(client, client.post(ENDPOINT, files=[("files", ("r.json", json.dumps(RECIPE).encode(), "application/json"))]).json()["job_id"])
    (item,) = done["items"]
    detail = client.get(f"{ENDPOINT}/{done['job_id']}/items/{item['id']}").json()["raw_text"]
    assert "- 2 cups flour" in detail and "1. Mix." in detail  # the JSON's own words, laid out as text


def test_pasted_json_is_treated_as_a_json_file(client, pipeline):
    store, _ = pipeline
    res = start(client, text=json.dumps(RECIPE, indent=2))
    assert res.status_code == 200
    done = wait(client, res.json()["job_id"])
    (item,) = done["items"]
    assert item["title"] == "Pumpkin Cookies" and item["image_url"] == "https://img.example.com/pumpkin.jpg"
    assert item["source_file"] == "Pasted JSON.json" and item["source_kind"] == "file"


def test_non_recipe_json_still_goes_through_the_pipeline_as_text(client, pipeline):
    done = wait(client, start(client, text=json.dumps({"title": "Grandma's soup", "ingredients": "1 onion\n2 cups stock", "how": "Simmer."})).json()["job_id"])
    assert done["status"] == "done" and len(done["items"]) == 1


def test_a_broken_json_file_is_reported_not_fatal(client, pipeline):
    res = client.post(ENDPOINT, files=[("files", ("bad.json", b'{"a": ', "application/json")), ("files", ("Soup.txt", STEW.encode(), "text/plain"))])
    done = wait(client, res.json()["job_id"])
    assert len(done["items"]) == 1 and done["failed"][0]["path"] == "bad.json" and "isn't valid JSON" in done["failed"][0]["reason"]


# ---- web links ------------------------------------------------------------


def test_web_recipe_preview_keeps_ingredient_rows_and_amounts(client, pipeline, sites, monkeypatch):
    pages, _ = sites
    url = "https://example.com/roast"
    pages[url] = page("Mississippi Pot Roast", None, (
        "Chuck Roast", "1/4 cup Ranch Seasoning Mix", "1/2 cup Butter",
        "5-10 Peperoncinis", "2 tbsp corn starch ((dry mix))", "one knob ginger",
    ))
    def interpret(_user_id, prompt, schema, **_kwargs):
        assert '"6": "one knob ginger"' in prompt
        return schema(ingredients=[
            {"line": 6, "name": "ginger", "quantity": "one", "unit": "knob"},
            {"line": 3, "name": "Butter", "quantity": "2", "unit": "cup"},
            {"line": 5, "name": "corn starch", "quantity": "2", "unit": "tbsp", "preparation": "dry mix"},
        ])
    monkeypatch.setattr(normalize, "invoke_structured", interpret)
    done = wait(client, start(client, text=url).json()["job_id"])
    (item,) = done["items"]
    response = client.get(f"{ENDPOINT}/{done['job_id']}/items/{item['id']}")
    assert response.status_code == 200
    ingredients = response.json()["recipe"]["ingredients"]
    assert [(i["name"], i["quantity"], i["unit"]) for i in ingredients] == [
        ("Chuck Roast", None, None),
        ("Ranch Seasoning Mix", "1/4", "cup"),
        ("Butter", "1/2", "cup"),
        ("Peperoncinis", "5-10", None),
        ("corn starch", "2", "tbsp"),
        ("ginger", "one", "knob"),
    ]
    assert ingredients[4]["preparation"] == "dry mix"
    assert all(not i["alternatives"] for i in ingredients)


def test_import_resolves_missing_catalog_matches_before_preview(client, pipeline, sites, monkeypatch):
    from app.modules.ingredients import service as ingredient_service
    from app.modules.ingredients.schemas import IngredientEntry
    from app.modules.ingredients.store import get_ingredient_store

    pages, _ = sites
    url = "https://example.com/roast"
    pages[url] = page("Roast", None, ("5-10 zzyzx berries", "1/2 cup Butter", "2 zzyzx berries"))
    store, _ = pipeline
    calls = []
    model = object()

    def resolve(name, llm):
        assert llm is model
        calls.append(name)
        entry = IngredientEntry(id="zzyzx_berries", aliases=[name], category="produce")
        get_ingredient_store().put(entry)
        return entry, True, False

    monkeypatch.setattr(normalize, "_user_model", lambda _user_id: model)
    monkeypatch.setattr(ingredient_service, "resolve_with_agent", resolve)
    done = wait(client, start(client, text=url).json()["job_id"])
    (item,) = done["items"]
    recipe = client.get(f"{ENDPOINT}/{done['job_id']}/items/{item['id']}").json()["recipe"]
    assert calls == ["zzyzx berries"]
    assert [(i["ingredient_id"], i["quantity"]) for i in recipe["ingredients"]] == [
        ("zzyzx_berries", "5-10"), ("butter", "1/2"), ("zzyzx_berries", "2"),
    ]
    assert recipe["needs_check"] == []
    assert store.list_for_user(USER) == []


def test_several_links_become_one_job_one_row_each(client, pipeline, sites):
    store, _ = pipeline
    pages, fetched = sites
    pages["https://a.example/pie"] = page("Apple Pie", "https://img.example/pie.jpg")
    pages["https://b.example/stew"] = page("Beef Stew", None, ("1 pound beef", "2 carrots", "1 onion"))
    res = start(client, text="https://a.example/pie\n\nhttps://b.example/stew\nhttps://a.example/pie")  # a repeated link is read once
    assert res.status_code == 200 and res.json()["files_total"] == 2
    done = wait(client, res.json()["job_id"])
    assert fetched == ["https://a.example/pie", "https://b.example/stew"]
    by_title = {i["title"]: i for i in done["items"]}
    assert set(by_title) == {"Apple Pie", "Beef Stew"} and all(i["source_kind"] == "url" for i in done["items"])
    assert by_title["Apple Pie"]["image_url"] == "https://img.example/pie.jpg" and by_title["Beef Stew"]["image_url"] is None
    assert store.list_for_user(USER) == []


def test_bare_domain_links_get_https(client, pipeline, sites):
    pages, fetched = sites
    pages["https://allrecipes.com/recipe/123"] = page("Bare Pie")
    done = wait(client, start(client, text="allrecipes.com/recipe/123").json()["job_id"])
    assert fetched == ["https://allrecipes.com/recipe/123"] and [i["title"] for i in done["items"]] == ["Bare Pie"]


def test_one_bad_link_does_not_stop_the_others(client, pipeline, sites):
    pages, _ = sites
    pages["https://ok.example/r"] = page("Good Pie")
    done = wait(client, start(client, text="https://down.example/r\nhttps://ok.example/r").json()["job_id"])
    assert [i["title"] for i in done["items"]] == ["Good Pie"]
    assert done["failed"] == [{"path": "https://down.example/r", "reason": "Couldn't reach that page."}]


def test_social_links_are_not_fetched_and_say_why(client, pipeline, sites):
    pages, fetched = sites
    pages["https://ok.example/r"] = page("Good Pie")
    res = start(client, text="https://www.instagram.com/p/abc\nhttps://youtu.be/xyz\nhttps://ok.example/r")
    done = wait(client, res.json()["job_id"])
    assert fetched == ["https://ok.example/r"]  # the social ones never leave the building
    reasons = {s["path"]: s["reason"] for s in done["skipped"]}
    assert "can't be imported yet" in reasons["https://www.instagram.com/p/abc"] and "recipe's own website" in reasons["https://youtu.be/xyz"]
    assert [i["title"] for i in done["items"]] == ["Good Pie"]


def test_only_social_links_finish_at_once_with_the_reason(client, pipeline, sites):
    _, fetched = sites
    res = start(client, text="https://www.tiktok.com/@chef/video/1")
    assert res.status_code == 200 and res.json()["files_total"] == 0
    done = wait(client, res.json()["job_id"])
    assert done["status"] == "done" and done["items"] == [] and "can't be imported yet" in done["skipped"][0]["reason"] and fetched == []


def test_the_link_limit_is_25(client, pipeline, sites):
    ok = start(client, text="\n".join(f"https://s{i}.example/r" for i in range(25)))
    assert ok.status_code == 200
    wait(client, ok.json()["job_id"])
    too_many = start(client, text="\n".join(f"https://s{i}.example/r" for i in range(26)))
    assert too_many.status_code == 400 and "limit is 25" in too_many.json()["detail"]


def test_use_this_image_off_drops_the_link_on_save(client, pipeline, sites):
    store, _ = pipeline
    pages, _ = sites
    pages["https://a.example/pie"] = page("Apple Pie", "https://img.example/pie.jpg")
    pages["https://b.example/tart"] = page("Plum Tart", "https://img.example/tart.jpg")
    done = wait(client, start(client, text="https://a.example/pie\nhttps://b.example/tart").json()["job_id"])
    ids = {i["title"]: i["id"] for i in done["items"]}
    out = client.post(f"{ENDPOINT}/{done['job_id']}/commit", json={"items": [{"id": ids["Apple Pie"], "use_image": True}, {"id": ids["Plum Tart"], "use_image": False}]}).json()
    assert len(out["imported"]) == 2
    saved = {r.title: r for r in store.list_for_user(USER)}
    assert saved["Apple Pie"].image_url == "https://img.example/pie.jpg" and saved["Plum Tart"].image_url is None
    assert saved["Apple Pie"].source == "web" and saved["Apple Pie"].source_url == "https://a.example/pie"


# ---- pasted text goes through review --------------------------------------


def test_a_single_pasted_recipe_is_reviewed_before_anything_is_saved(client, pipeline):
    store, indexed = pipeline
    res = start(client, text=STEW)
    assert res.status_code == 200
    done = wait(client, res.json()["job_id"])
    (item,) = done["items"]
    assert done["status"] == "done" and item["source_kind"] == "text" and item["source_file"] == "Pasted recipe"
    assert store.list_for_user(USER) == [] and indexed == []  # NOTHING saved yet

    out = client.post(f"{ENDPOINT}/{done['job_id']}/commit", json={"items": [{"id": item["id"], "title": "Best Pie", "tags": ["family"]}]}).json()
    assert [r["title"] for r in out["imported"]] == ["Best Pie"]
    (saved,) = store.list_for_user(USER)
    assert saved.title == "Best Pie" and saved.tags[0] == "family" and saved.source_doc == "Pasted recipe"
    assert len(indexed) == 1


def test_text_override_stops_a_link_from_being_fetched(client, pipeline, sites):
    _, fetched = sites
    done = wait(client, start(client, text="https://a.example/pie", kind="text").json()["job_id"])
    assert fetched == [] and [i["source_kind"] for i in done["items"]] == ["text"]


def test_website_override_reads_a_link_missing_its_scheme(client, pipeline, sites):
    pages, fetched = sites
    pages["https://best-pie-recipes.example/apple"] = page("Apple Pie")
    done = wait(client, start(client, text="best-pie-recipes.example/apple", kind="web").json()["job_id"])
    assert fetched == ["https://best-pie-recipes.example/apple"] and len(done["items"]) == 1


def test_commit_reports_ingredient_lines_to_check_for_fix_now(client, pipeline):
    done = wait(client, start(client, text=STEW.replace("1 onion", "1 cup zzyzx berries")).json()["job_id"])
    (item,) = done["items"]
    out = client.post(f"{ENDPOINT}/{done['job_id']}/commit", json={"items": [{"id": item["id"]}]}).json()
    (row,) = out["imported"]
    assert row["needs_check"] >= 1 and row["recipe_id"] and out["failed"] == []
    clean = wait(client, start(client, text=PUMPKIN).json()["job_id"])
    out2 = client.post(f"{ENDPOINT}/{clean['job_id']}/commit", json={"items": [{"id": clean["items"][0]["id"]}]}).json()
    assert out2["imported"][0]["needs_check"] == 0


# ---- mixing inputs ----------------------------------------------------------


def test_files_and_links_share_one_job(client, pipeline, sites):
    pages, _ = sites
    pages["https://a.example/pie"] = page("Apple Pie")
    res = start(client, text="https://a.example/pie", files=[("files", ("Soup.txt", STEW.encode(), "text/plain")), ("files", ("pic.jpg", b"x", "image/jpeg"))])
    done = wait(client, res.json()["job_id"])
    assert {i["source_kind"] for i in done["items"]} == {"url", "file"} and len(done["items"]) == 2  # one job, both kinds
    assert {s["reason"] for s in done["skipped"]} == {converters.PHOTO_REASON}


# ---- photos: accepted, listed as coming soon ---------------------------------


@pytest.mark.parametrize("name", ["a.jpg", "b.JPEG", "c.png", "d.webp", "e.heic", "f.heif"])
def test_every_photo_type_is_listed_as_coming_soon(name):
    sources, skipped = si.collect_sources([(name, b"x")])
    assert sources == [] and [(s.path, s.reason) for s in skipped] == [(name, converters.PHOTO_REASON)]


def test_photos_inside_a_zip_are_listed_too(client, pipeline):
    zipped = make_zip({"Drive/Dinners/Pie.txt": STEW, "Drive/Dinners/IMG_1.heic": "x", "Drive/Dinners/IMG_2.jpg": "x", "Drive/Dinners/clip.mov": "x"})
    done = wait(client, client.post(ENDPOINT, files=[("files", ("x.zip", zipped, "application/zip"))]).json()["job_id"])
    reasons = {s["path"]: s["reason"] for s in done["skipped"]}
    assert reasons["Dinners/IMG_1.heic"] == reasons["Dinners/IMG_2.jpg"] == converters.PHOTO_REASON
    assert reasons["Dinners/clip.mov"] == "skipped (unsupported type)" and len(done["items"]) == 1


# ---- Google Drive links -------------------------------------------------------

DRIVE_LINK = f"https://drive.google.com/drive/folders/{ID}"


def test_a_drive_link_when_drive_is_not_connected_asks_to_connect(client, gstate, fake, pipeline):
    res = start(client, text=DRIVE_LINK)
    assert res.status_code == 403
    assert res.json() == {"detail": "Connect Google Drive to import from this link.", "code": "drive_not_connected"}
    assert si._JOBS == {} and si.active_job(USER) is None  # no job was created
    # The same goes when files are attached or other links are mixed in: nothing half-starts.
    mixed = start(client, text=f"https://a.example/x\n{DRIVE_LINK}", files=[("files", ("S.txt", STEW.encode(), "text/plain"))])
    assert mixed.status_code == 403 and si._JOBS == {}


def test_an_expired_drive_connection_asks_to_reconnect(client, drive_app, fake, monkeypatch):
    from app.modules.drive import access

    monkeypatch.setattr(access, "resolve", lambda user_id: None)  # token expired or revoked
    assert start(client, text=DRIVE_LINK).json()["code"] == "drive_not_connected"


def test_a_drive_folder_link_imports_through_the_same_job(client, drive_app, fake):
    root_id = "1FamilyRecipesFolderIdAbc12345"
    fake.items[root_id] = {**fake.items.pop("root"), "id": root_id}
    for item in fake.items.values():
        item["parents"] = [root_id if p == "root" else p for p in item["parents"]]
    res = start(client, text=f"https://drive.google.com/drive/folders/{root_id}?usp=sharing")
    assert res.status_code == 200 and res.json()["files_total"] == 7
    done = wait(client, res.json()["job_id"])
    assert done["status"] == "done" and len(done["items"]) == 7 and {i["source_kind"] for i in done["items"]} == {"file"}
    assert any(s["reason"] == converters.PHOTO_REASON for s in done["skipped"])  # the Drive photo


def test_a_drive_link_that_cannot_be_read_does_not_stop_a_website(client, drive_app, fake, sites):
    pages, _ = sites
    pages["https://a.example/pie"] = page("Apple Pie")
    # An unknown folder id: that link is skipped with a reason; the website still imports.
    res = start(client, text="https://drive.google.com/drive/folders/solo-folder-id-123456\nhttps://a.example/pie")
    done = wait(client, res.json()["job_id"])
    assert [i["title"] for i in done["items"]] == ["Apple Pie"]
    assert any("doesn't have access" in s["reason"] for s in done["skipped"])


def test_a_malformed_drive_link_is_skipped_not_fatal(client, drive_app, fake, sites):
    pages, _ = sites
    pages["https://a.example/pie"] = page("Apple Pie")
    done = wait(client, start(client, text="https://docs.google.com/forms/xyz\nhttps://a.example/pie").json()["job_id"])
    assert [i["title"] for i in done["items"]] == ["Apple Pie"]
    assert any("skipped" in s["reason"] and s["path"].startswith("https://docs.google.com") for s in done["skipped"])


# ---- limits and the older endpoints -----------------------------------------


def test_pasted_text_has_a_size_limit(client, pipeline, monkeypatch):
    monkeypatch.setattr(si, "MAX_FILE_BYTES", 100)
    assert start(client, text="x" * 500).status_code == 413


def test_nothing_given_is_a_clear_400(client, pipeline):
    for text in ("", "   \n  "):
        res = start(client, text=text)
        assert res.status_code == 400 and "Add a file, a link, or paste a recipe" in res.json()["detail"]


def test_the_older_import_endpoints_still_work(client, pipeline, sites):
    store, _ = pipeline
    pages, _ = sites
    pages["https://a.example/pie"] = page("Apple Pie", "https://img.example/pie.jpg")
    assert client.post("/api/recipes/preview-paste", json={"text": STEW}).status_code == 200
    preview = client.post("/api/recipes/preview-url", json={"url": "https://a.example/pie"})
    assert preview.status_code == 200 and preview.json()[0]["image_url"] == "https://img.example/pie.jpg"
    assert client.post("/api/recipes/import", json=preview.json()[0]).status_code == 200
    assert client.post("/api/recipes/upload-url", json={"url": "https://a.example/pie"}).status_code == 200
    assert len(store.list_for_user(USER)) == 2
