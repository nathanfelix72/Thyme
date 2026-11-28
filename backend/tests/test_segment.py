"""Segmentation: model returns line numbers, Python slices and double-checks."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.modules.recipes import normalize
from app.modules.recipes.extract import DocLine, extract_lines
from app.modules.recipes.segment import (
    MAX_RECHECKS,
    RecipeSpan,
    RecipeSpanBatch,
    TitleVerdicts,
    find_boundaries,
    make_windows,
)

FELIX_PDF = Path(__file__).resolve().parents[2] / "Felix Favorites.pdf"
FELIX_TITLES = [
    "Chicken Picatta",
    "Mac and Cheese",
    "Chocolate Chip Cookies (Mrs. Watters)",
    "Poppyseed Chicken (Sister Clugston)",
    "Cinnamon Rolls",
    "Cavenders Pork & Rice",
    "Cloud Cookies",
    "Smoothies",
    "Bread Dip",
    "Garlic Bread",
    "Stroganoff Sandwich",
    "Buttermilk syrup",
    "Felix French Toast",
    "Ham and Cheese Sliders",
    "Taco Soup",
    "Pineapple Banana",
    "Easy Alfredo",
    "Easy bread dough (need a mixer)",
    "Sandwich Braid",
    "Shepherds Pie",
    "Hootin’ Nanny Pancakes",
    "Breakfast cake",
    "Yummy Yummy Smell Smell",
    "Focaccia Bread",
    "Meatballs",
    "Zucchini Bread",
    "Christmas Breakfast",
    "Peach treat",
]


@pytest.fixture()
def felix_lines():
    return extract_lines(FELIX_PDF.name, FELIX_PDF.read_bytes())


def run(lines, invoke, **kw):
    opts = dict(max_lines=120, max_chars=8000)
    return find_boundaries(
        lines,
        invoke,
        hint="t",
        looks_like_title=normalize._looks_like_title_line,
        progress=lambda e: None,
        **{**opts, **kw},
    )


def reader(titles):
    """Fake model that reports known titles among the lines in its prompt."""

    def invoke(prompt, schema):
        if schema is TitleVerdicts:
            return TitleVerdicts()
        rows = re.findall(r"^\[(\d+)\] (.*)$", prompt, re.M)
        return RecipeSpanBatch(
            recipes=[
                RecipeSpan(title=t, title_line=int(n))
                for n, t in ((n, t.replace("**", "")) for n, t in rows)
                if t in titles
            ]
        )

    return invoke


DOC = [
    DocLine("Soup", True),
    DocLine("1 onion"),
    DocLine("Simmer."),
    DocLine("Bread", True),
    DocLine("1 loaf"),
    DocLine("Toast."),
]


def test_felix_layout_marks_every_title(felix_lines):
    assert [ln.text for ln in felix_lines if ln.bold] == FELIX_TITLES


def test_felix_offline_fallback_finds_every_recipe(felix_lines):
    segs = normalize._fallback_segments(felix_lines)
    assert [s.title for s in segs] == FELIX_TITLES


def test_felix_windows_cover_every_recipe_without_duplicates(felix_lines):
    result = run(felix_lines, reader(FELIX_TITLES))
    assert [felix_lines[b.start].text for b in result.boundaries] == FELIX_TITLES


def test_windows_cover_all_lines_and_terminate():
    lines = [DocLine("x" * 900) for _ in range(50)]
    windows = make_windows(lines, 120, 1000)
    assert {i for lo, hi in windows for i in range(lo, hi)} == set(range(50))


def test_off_by_one_title_line_snaps_and_shifts_ranges():
    def invoke(prompt, schema):
        if schema is TitleVerdicts:
            return TitleVerdicts(title_lines=[1])
        return RecipeSpanBatch(
            recipes=[
                RecipeSpan(
                    title="Bread", title_line=5, ingredients_start=6, ingredients_end=6
                )
            ]
        )

    result = run(DOC, invoke)
    assert [b.start for b in result.boundaries] == [0, 3]
    assert result.boundaries[1].ingredients == (4, 4)


def test_invented_titles_are_dropped():
    def invoke(prompt, schema):
        if schema is TitleVerdicts:
            return TitleVerdicts()
        return RecipeSpanBatch(
            recipes=[
                RecipeSpan(title="Lasagna", title_line=2),
                RecipeSpan(title="Soup", title_line=1),
                RecipeSpan(title="Ghost", title_line=999),
            ]
        )

    assert [b.start for b in run(DOC, invoke).boundaries] == [0]


def test_recheck_recovers_missed_and_removes_false_titles():
    def invoke(prompt, schema):
        if schema is TitleVerdicts:
            return TitleVerdicts(title_lines=[4])
        return RecipeSpanBatch(
            recipes=[
                RecipeSpan(title="Soup", title_line=1),
                RecipeSpan(title="1 onion", title_line=2),
            ]
        )

    assert [b.start for b in run(DOC, invoke).boundaries] == [0, 3]


def test_no_recheck_when_model_and_layout_agree():
    result = run(DOC, reader(["Soup", "Bread"]))
    assert result.llm_calls == 1


def test_rechecks_are_capped():
    lines = []
    for i in range(100):
        lines += [DocLine(f"Dish {chr(65 + i % 26)}", True), DocLine("1 egg")]
    result = run(lines, reader([]), max_lines=600, max_chars=40000)
    assert result.llm_calls <= 1 + MAX_RECHECKS


def test_duplicate_titles_stay_separate():
    lines = [DocLine(t) for t in ("Chili", "1 lb beef", "Rice", "1 cup", "Chili", "beans")]
    result = run(lines, reader(["Chili", "Rice"]))
    assert [b.start for b in result.boundaries] == [0, 2, 4]


def test_failed_later_window_falls_back_to_bold_there():
    lines = [DocLine("Soup", True)] + [DocLine(f"{n} eggs") for n in range(1, 40)]
    lines[35] = DocLine("Garlic Bread", True)
    calls = {"n": 0}

    def invoke(prompt, schema):
        if schema is TitleVerdicts:
            return TitleVerdicts()
        calls["n"] += 1
        if calls["n"] > 1:
            raise ValueError("bad json")
        return RecipeSpanBatch(recipes=[RecipeSpan(title="Soup", title_line=1)])

    result = run(lines, invoke, max_lines=25)
    assert [b.start for b in result.boundaries] == [0, 35]
    assert result.warnings and not result.llm_failed


def test_provider_down_stops_after_one_request_and_warns(monkeypatch, felix_lines):
    calls = {"n": 0}

    def down(*a, **k):
        calls["n"] += 1
        raise ConnectionError("offline")

    monkeypatch.setattr(normalize, "_invoke_structured", down)
    events: list[dict] = []
    segs = normalize.segment_document(
        "u1", "", lines=felix_lines, on_progress=events.append
    )
    assert calls["n"] == 1
    assert len(segs) == 28
    assert any(e.get("warning") for e in events)


def test_segment_uses_llm_with_bounded_retries(monkeypatch):
    seen = {}

    def fake(user_id, prompt, schema, **kw):
        seen.update(kw)
        return reader(["Soup", "Bread"])(prompt, schema)

    monkeypatch.setattr(normalize, "_invoke_structured", fake)
    segs = normalize.segment_document("u1", "", lines=DOC)
    assert [s.raw_text for s in segs] == ["Soup\n1 onion\nSimmer.", "Bread\n1 loaf\nToast."]
    assert seen == {"task": "segment", "max_retries": 2}


def test_ranges_become_verbatim_ingredients_and_steps():
    from app.modules.recipes.segment import Boundary

    lines = [
        DocLine(t)
        for t in ("# Soup", "- 1 onion", "1 ½ c stock", "1. Chop the", "onion.", "2. Simmer.")
    ]
    seg = normalize._segment_from_boundary(
        lines, Boundary(start=0, end=5, ingredients=(1, 2), steps=(3, 5))
    )
    assert seg.title == "Soup"
    assert seg.ingredient_lines == ["1 onion", "1 ½ c stock"]
    assert seg.step_lines == ["Chop the onion.", "Simmer."]
    meta = normalize.metadata_from_rules(seg)
    assert [i.name for i in meta.ingredients] == seg.ingredient_lines


@pytest.mark.parametrize(
    "ing, steps, want",
    [((2, 3), (2, 3), (None, (1, 2))), ((2, 3), (3, 3), ((1, 1), (2, 2)))],
)
def test_overlapping_ranges_keep_content(ing, steps, want):
    def invoke(prompt, schema):
        return RecipeSpanBatch(
            recipes=[
                RecipeSpan(
                    title="Soup",
                    title_line=1,
                    ingredients_start=ing[0],
                    ingredients_end=ing[1],
                    steps_start=steps[0],
                    steps_end=steps[1],
                )
            ]
        )

    lines = [DocLine(t) for t in ("Soup", "1 onion", "Simmer.")]
    b = run(lines, invoke).boundaries[0]
    assert (b.ingredients, b.steps) == want


def test_instructions_are_moved_out_of_ingredients():
    from app.modules.recipes.segment import Boundary, repair_ranges

    lines = [DocLine(t) for t in ("Cake", "1 egg", "½ c milk", "Mix well.", "Bake.")]
    b = Boundary(start=0, end=4, ingredients=(1, 4))
    repair_ranges(lines, b)
    assert (b.ingredients, b.steps) == ((1, 2), (3, 4))

    b = Boundary(start=0, end=4, ingredients=(3, 4))
    repair_ranges(lines, b)
    assert (b.ingredients, b.steps) == (None, (3, 4))


@pytest.mark.parametrize("line", ["Grease", "Chef Notes", "For the Sauce", "Topping:"])
def test_not_titles(line):
    assert not normalize._looks_like_title_line(line)


@pytest.mark.parametrize("line", ["Beef Stir Fry", "Oven Fries", "Mac and Cheese"])
def test_titles(line):
    assert normalize._looks_like_title_line(line)


def test_heuristics_keep_intro_and_duplicates():
    text = (
        "My grandma wrote this long introduction. It is prose.\n\n"
        "Chili\n\n1 lb beef and plenty of beans cooked for ages\n\n"
        "Chili\n\n1 lb turkey and plenty of white beans cooked"
    )
    segs = normalize.heuristic_segments(text)
    assert len(segs) == 2
    assert segs[0].raw_text.startswith("My grandma")
