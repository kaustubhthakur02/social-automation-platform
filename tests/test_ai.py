import json
from decimal import Decimal

import httpx
import openai
import pytest

from app import ai
from app.checker import PostText
from app.config import settings


@pytest.fixture
def openai_reply(monkeypatch):
    """Answer OpenAI's requests ourselves, and keep what was sent."""
    sent, reply = [], {}

    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(reply.get("status", 200), json=reply["json"])

    real = openai.OpenAI
    http = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(openai, "OpenAI", lambda **options: real(**options | {"http_client": http, "max_retries": 0}))
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    return sent, reply


def body(content: dict) -> dict:
    return {
        "id": "r", "object": "response", "created_at": 0, "status": "completed", "model": "gpt-6.1-terra",
        "output": [{"id": "m", "type": "message", "role": "assistant", "status": "completed", "content": [content]}],
        "parallel_tool_calls": False, "tool_choice": "auto", "tools": [],
        "usage": {
            "input_tokens": 2000, "output_tokens": 1000, "total_tokens": 3000,
            "input_tokens_details": {"cached_tokens": 500, "cache_write_tokens": 500},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
    }  # fmt: skip


def test_answer_and_cost(openai_reply):
    sent, reply = openai_reply
    reply["json"] = body({"type": "output_text", "text": "{}", "annotations": []})
    answer = ai.ask("rules", "topic", PostText, "gpt-6.1-terra")
    assert answer.text == "{}" and not answer.refused
    # 1000 normal + 500 cached + 500 written to the cache + 1000 output
    assert answer.usage.cost_usd == Decimal("0.00665")
    assert sent[0]["store"] is False and sent[0]["text"]["format"]["strict"] is True


def test_schema_fits_strict_mode():
    schema = PostText.model_json_schema()
    for part in (schema, *schema["$defs"].values()):
        assert part["additionalProperties"] is False
        assert part["required"] == list(part["properties"])


def test_refusal(openai_reply):
    openai_reply[1]["json"] = body({"type": "refusal", "refusal": "No"})
    assert ai.ask("rules", "topic", PostText).refused


@pytest.mark.parametrize(("status", "message"), [(401, "rejected the API key"), (429, "over its limit"), (500, "500")])
def test_errors_are_explained(openai_reply, status, message):
    openai_reply[1].update(status=status, json={"error": {"message": "secret details"}})
    with pytest.raises(ai.AiError, match=message) as error:
        ai.ask("rules", "topic", PostText)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(("key", "message"), [("", "missing"), ("sk-ant-123", "Anthropic")])
def test_wrong_key_is_never_sent(openai_reply, monkeypatch, key, message):
    monkeypatch.setattr(settings, "openai_api_key", key)
    with pytest.raises(ai.AiError, match=message):
        ai.ask("rules", "topic", PostText)
    assert openai_reply[0] == []


def test_model_without_a_price_is_rejected(openai_reply):
    with pytest.raises(ai.AiError, match="No price"):
        ai.ask("rules", "topic", PostText, "unknown")


def test_default_model_has_a_price():
    assert type(settings).model_fields["openai_model"].default in ai.PRICES
