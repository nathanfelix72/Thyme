"""Fields-only IDA: extracted values must be supported by the source text."""

from __future__ import annotations

import pytest

from app.modules.recipes import normalize
from app.modules.recipes.fields import (
    IngredientOut,
    RecipeFields,
    RecipeFieldsBatch,
    amount_is_grounded,
    extract_fields,
    ground,
)
from app.modules.recipes.schemas import RecipeSegment
from app.modules.recipes.segment import RecipeSpan, RecipeSpanBatch

SEG = RecipeSegment(
    title="Cake",
    raw_text="Cake\n1 ½ c flour\n½ tsp salt\n2 eggs\nMix and bake 30 minutes.\nServes 8",
    ingredient_lines=["1 ½ c flour", "½ tsp salt", "2 eggs"],
    step_lines=["Mix and bake 30 minutes."],
)


def ing(line, q, u, n):
    return IngredientOut(line=line, quantity=q, unit=u, name=n)


GOOD = [ing(2, "1 ½", "c", "flour"), ing(3, "½", "tsp", "salt"), ing(4, "2", None, "eggs")]


def extract(invoke, segs=(SEG,)):
    return extract_fields(
        list(segs), invoke, max_chars=8000, workers=2, progress=lambda e: None
    )


@pytest.mark.parametrize(
    "q, u, src, ok",
    [
        ("1 ½", "c", "1 ½ c flour", True),
        ("1 1/2", "cups", "1½ c flour", True),
        ("1", "lb", "1lb ground beef", True),
        ("4-6", None, "4-6 pork chops", True),
        ("1", "tbsp", "1 tbsp. (heaping) salt", True),
        ("2", "packages", "2 packages active dry yeast (0.25 ounce packets)", True),
        ("1", "can", "1 (8 oz) can corn", True),
        ("1", "heaping tablespoon", "a big spoon, 1 heaping tablespoon flour", True),
        ("½", "TB", "½ tsp salt", False),
        ("1", "c", "1 ½ c flour", False),
        ("½", "c", "1 ½ c flour", False),
        ("4", None, "4-6 pork chops", False),
        ("3", "c", "2 c flour", False),
        ("1", "c", "10 c flour", False),
        ("1", "c", "1 egg and 2 c milk", False),
    ],
)
def test_amount_grounding(q, u, src, ok):
    assert amount_is_grounded(q, u, src) is ok


def test_wrong_unit_is_not_trusted_and_line_is_kept_verbatim():
    got = ground(SEG, RecipeFields(recipe=1, ingredients=[ing(3, "½", "TB", "salt")]))
    assert got.problems
    assert got.ingredients[0].model_dump() == {
        "name": "½ tsp salt",
        "quantity": None,
        "unit": None,
    }


def test_dropped_quantity_is_caught():
    got = ground(SEG, RecipeFields(recipe=1, ingredients=[ing(4, None, None, "eggs")]))
    assert got.problems and got.ingredients[0].name == "2 eggs"


def test_two_amounts_are_not_one_quantity():
    assert not amount_is_grounded("2 c + 1", "TB", "2 c + 1 TB really warm water")


def test_invented_ingredient_and_line_are_dropped():
    got = ground(
        SEG,
        RecipeFields(
            recipe=1, ingredients=[ing(2, "1", "c", "vanilla"), ing(99, "1", "c", "flour")]
        ),
    )
    assert got.ingredients == [] and len(got.problems) == 2


def test_time_and_servings_must_be_stated():
    ok = ground(SEG, RecipeFields(recipe=1, total_time_minutes=30, servings=8))
    assert (ok.total_time_minutes, ok.servings) == (30, 8)
    bad = ground(SEG, RecipeFields(recipe=1, total_time_minutes=45, servings=4))
    assert (bad.total_time_minutes, bad.servings) == (None, None)


def test_clean_batch_is_one_call():
    result = extract(
        lambda p, s: RecipeFieldsBatch(recipes=[RecipeFields(recipe=1, ingredients=GOOD)])
    )
    assert result.llm_calls == 1 and not result.warnings
    assert [i.quantity for i in result.by_index[0].ingredients] == ["1 ½", "½", "2"]


def test_bad_recipe_is_retried_once_alone_with_feedback():
    prompts = []

    def invoke(prompt, schema):
        prompts.append(prompt)
        if len(prompts) == 1:
            bad = [ing(2, "9", "c", "flour")]
            return RecipeFieldsBatch(
                recipes=[
                    RecipeFields(recipe=1, ingredients=GOOD),
                    RecipeFields(recipe=2, ingredients=bad),
                ]
            )
        return RecipeFieldsBatch(recipes=[RecipeFields(recipe=1, ingredients=GOOD)])

    result = extract(invoke, (SEG, SEG))
    assert result.llm_calls == 2
    assert "9 c flour" in prompts[1] and "RECIPE 2" not in prompts[1]
    assert not result.warnings


def test_retries_are_bounded_and_reported():
    bad = RecipeFieldsBatch(
        recipes=[RecipeFields(recipe=1, ingredients=[ing(2, "9", "c", "flour")])]
    )
    result = extract(lambda p, s: bad)
    assert result.llm_calls == 2 and result.warnings


def test_failed_batch_only_loses_that_batch():
    segs = [SEG] * 5 + [SEG.model_copy(update={"raw_text": "Boom\n1 egg"})]

    def invoke(prompt, schema):
        if "Boom" in prompt:
            raise ValueError("bad json")
        return RecipeFieldsBatch(
            recipes=[RecipeFields(recipe=n, ingredients=GOOD) for n in range(1, 6)]
        )

    result = extract(invoke, segs)
    assert sorted(result.by_index) == [0, 1, 2, 3, 4] and result.warnings


def test_skipped_ingredient_lines_are_kept():
    got = ground(SEG, RecipeFields(recipe=1, ingredients=GOOD[:2]))
    meta = normalize.apply_fields(SEG, normalize.metadata_from_rules(SEG), got)
    assert [i.name for i in meta.ingredients] == ["flour", "salt", "2 eggs"]


def test_ingredient_amount_is_recovered_from_a_bulleted_source_line():
    seg = RecipeSegment(title="Roast", raw_text="Roast\nIngredients:\n- 1/2 cup Butter")
    got = ground(seg, RecipeFields(recipe=1, ingredients=[ing(3, None, None, "Butter")]))
    meta = normalize.apply_fields(seg, normalize.metadata_from_rules(seg), got)
    assert [(i.name, i.quantity, i.unit) for i in meta.ingredients] == [("Butter", "1/2", "cup")]


def test_prose_recipe_gets_steps_from_line_numbers():
    seg = RecipeSegment(
        title="Garlic Bread",
        raw_text="Garlic Bread\n½ stick Soften butter and add 1 TB minced garlic\nBroil.",
        ingredient_lines=["½ stick Soften butter and add 1 TB minced garlic"],
        step_lines=["Broil."],
    )
    got = ground(
        seg,
        RecipeFields(
            recipe=1,
            ingredients=[ing(2, "½", "stick", "butter"), ing(2, "1", "TB", "garlic")],
            steps_start=2,
            steps_end=3,
        ),
    )
    meta = normalize.apply_fields(seg, normalize.metadata_from_rules(seg), got)
    assert [i.name for i in meta.ingredients] == ["butter", "garlic"]
    assert meta.steps == ["½ stick Soften butter and add 1 TB minced garlic Broil."]


def test_steps_never_swallow_ingredient_lines():
    got = ground(SEG, RecipeFields(recipe=1, steps_start=2, steps_end=5))
    meta = normalize.apply_fields(SEG, normalize.metadata_from_rules(SEG), got)
    assert meta.steps == SEG.step_lines


def test_document_pipeline_fills_fields(monkeypatch):
    def fake(user_id, prompt, schema, **kw):
        assert kw["task"] == "segment"
        if schema is RecipeSpanBatch:
            return RecipeSpanBatch(recipes=[RecipeSpan(title="Cake", title_line=1)])
        return RecipeFieldsBatch(
            recipes=[RecipeFields(recipe=1, ingredients=GOOD, difficulty="easy")]
        )

    monkeypatch.setattr(normalize, "invoke_structured", fake)
    [(seg, meta)] = normalize.normalize_document("u1", SEG.raw_text)
    assert seg.raw_text == SEG.raw_text
    assert [(i.quantity, i.unit, i.name) for i in meta.ingredients] == [
        ("1 ½", "c", "flour"),
        ("½", "tsp", "salt"),
        ("2", None, "eggs"),
    ]
    assert (meta.difficulty, meta.servings, meta.total_time_minutes) == ("easy", 8, 30)


def test_no_field_calls_when_model_is_down(monkeypatch):
    calls = {"n": 0}

    def down(*a, **k):
        calls["n"] += 1
        raise ConnectionError("offline")

    monkeypatch.setattr(normalize, "invoke_structured", down)
    assert normalize.normalize_document("u1", SEG.raw_text)
    assert calls["n"] == 1
