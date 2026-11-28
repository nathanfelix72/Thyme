from app.modules.recipes.quantities import QuantityParseError, parse_quantity


def test_integer():
    assert parse_quantity("2") == parse_quantity("2")
    q = parse_quantity("2")
    assert (q.min, q.max) == (2.0, 2.0)


def test_simple_fraction():
    q = parse_quantity("1/2")
    assert (q.min, q.max) == (0.5, 0.5)


def test_mixed_number_with_space():
    q = parse_quantity("1 1/2")
    assert (q.min, q.max) == (1.5, 1.5)


def test_unicode_fraction():
    q = parse_quantity("½")
    assert (q.min, q.max) == (0.5, 0.5)

    q2 = parse_quantity("1½")
    assert (q2.min, q2.max) == (1.5, 1.5)


def test_mixed_number_as_dash_is_not_a_range():
    q = parse_quantity("1-1/2")
    assert (q.min, q.max) == (1.5, 1.5)


def test_range_dash():
    q = parse_quantity("2-3")
    assert (q.min, q.max) == (2.0, 3.0)


def test_range_en_dash_and_to():
    assert (parse_quantity("2–3").min, parse_quantity("2–3").max) == (2.0, 3.0)
    assert (parse_quantity("2 to 3").min, parse_quantity("2 to 3").max) == (2.0, 3.0)


def test_decimal():
    q = parse_quantity("1.5")
    assert (q.min, q.max) == (1.5, 1.5)


def test_quantity_less_text_returns_none():
    assert parse_quantity("to taste") is None
    assert parse_quantity("a pinch") is None
    assert parse_quantity(None) is None
    assert parse_quantity("") is None


def test_unparseable_with_digits_raises():
    try:
        parse_quantity("about 2ish")
        assert False, "expected QuantityParseError"
    except QuantityParseError:
        pass
