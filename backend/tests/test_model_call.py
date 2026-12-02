"""The shared structured call: retries, key errors and every reply seen."""

from __future__ import annotations

import pytest
from pydantic import BaseModel


class _Answer(BaseModel):
    text: str


class _Model:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def with_structured_output(self, _schema, **_kw):
        return self

    def invoke(self, _request):
        self.calls += 1
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_retries_once_and_sees_every_reply():
    from app.modules.shop import model_call

    seen = []
    model = _Model([
        {"raw": "r1", "parsed": None, "parsing_error": "bad json"},
        {"raw": "r2", "parsed": _Answer(text="ok"), "parsing_error": None},
    ])
    assert model_call.ask(model, _Answer, "hi", on_raw=seen.append).text == "ok"
    assert seen == ["r1", "r2"]


def test_a_key_error_is_not_retried():
    from app.modules.shop import model_call

    model = _Model([ValueError("Add your Anthropic API key")])
    with pytest.raises(ValueError, match="key"):
        model_call.ask(model, _Answer, "hi")
    assert model.calls == 1


def test_gives_up_after_its_attempts():
    from app.modules.shop import model_call

    model = _Model([RuntimeError("down"), RuntimeError("still down")])
    with pytest.raises(RuntimeError, match="still down"):
        model_call.ask(model, _Answer, "hi")
    assert model.calls == 2
