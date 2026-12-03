"""Input detection for "Add recipes". The case table is SHARED with the browser's implementation
(frontend/tests/detectInput.test.mts), so the two cannot drift apart."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.modules.recipes.input_detect import (
    MAX_URLS,
    classify_input,
    classify_url,
    looks_like_json,
    normalize_url,
)

CASES = json.loads((Path(__file__).parent / "fixtures" / "input_detection.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_shared_detection_cases(case):
    got = classify_input(case["input"], case.get("override")).as_dict()
    assert got == {"kind": case["kind"], "web": case["web"], "drive": case["drive"], "social": case["social"]}


def test_there_are_enough_cases_and_every_kind_is_covered():
    assert len(CASES) >= 40
    assert {c["kind"] for c in CASES} == {"empty", "links", "json", "text"}
    assert any(c["social"] for c in CASES) and any(c["drive"] for c in CASES) and any(c.get("override") for c in CASES)


@pytest.mark.parametrize("token", ["allrecipes.com/recipe/123", "sub.example.co.uk/a/b?x=1", "example.org:8080/r"])
def test_a_domain_with_a_path_is_a_website(token):
    assert normalize_url(token) == "https://" + token


@pytest.mark.parametrize("token", ["e.g.", "i.e.", "1.5 cups", "1.5", "1.5/2", "salt.", "recipe.txt", "allrecipes.com", "a b.com/x", "", "3.5oz/100g"])
def test_plain_words_with_a_dot_are_not_links(token):
    assert normalize_url(token) is None


def test_url_classes_use_the_real_host():
    assert classify_url("https://drive.google.com/x") == "drive"
    assert classify_url("https://sub.docs.google.com/x") == "drive"
    assert classify_url("https://drive.google.com.evil.example/x") == "web"
    assert classify_url("https://www.instagram.com/p/1") == "social"
    assert classify_url("https://eviltiktok.com/x") == "web"


def test_json_detection_needs_valid_json():
    assert looks_like_json('{"a": 1}') and looks_like_json('[1, 2]') and looks_like_json("  {}  ")
    assert not looks_like_json("{1 cup flour}") and not looks_like_json("") and not looks_like_json("hello")


def test_url_cap_is_25():
    assert MAX_URLS == 25
