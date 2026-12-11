import asyncio
import json

import httpx
import pytest

from gateway.providers.llamacpp import LlamaCppProvider
from gateway.schemas import InferenceRequest


@pytest.mark.parametrize(
    "raw_usage, expected",
    [
        ({"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 1}, (1, 0, 1)),
        ({"prompt_tokens": True, "completion_tokens": 0, "total_tokens": 1}, None),
        ({"prompt_tokens": "1", "completion_tokens": 0, "total_tokens": 1}, None),
        ({"prompt_tokens": 1.0, "completion_tokens": 0, "total_tokens": 1}, None),
        ({"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 1}, None),
        ({"prompt_tokens": 1, "completion_tokens": -1, "total_tokens": 0}, None),
        ({"prompt_tokens": 2**31, "completion_tokens": 0, "total_tokens": 2**31}, None),
        ({"prompt_tokens": 1, "total_tokens": 1}, None),
        ([], None),
        (None, None),
    ],
)
def test_provider_validates_raw_usage_before_coercion(monkeypatch, raw_usage, expected):
    def handle(request):
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(200, json={
            "usage": raw_usage,
            "choices": [{"message": {"content": "Answer"}}],
        })

    use_transport(monkeypatch, handle)
    response = asyncio.run(LlamaCppProvider().generate(
        InferenceRequest(model="test", prompt="Hello"),
    ))
    assert response.answer == "Answer"
    actual = response.usage
    assert (actual.input_tokens, actual.output_tokens, actual.total_tokens) == (
        expected or (None, None, None)
    )
    if expected is None:
        assert response.metrics.tokens_per_second is None


def test_unicode_template_and_tokenize_payload(monkeypatch):
    prompt = "日本語 🚀 e\u0301"
    formatted = f"<start>{prompt}<end>"
    paths = []

    def handle(request):
        paths.append(request.url.path)
        payload = json.loads(request.content)
        if request.url.path == "/apply-template":
            assert payload["messages"] == [{"role": "user", "content": prompt}]
            assert payload["add_generation_prompt"] is True
            return httpx.Response(200, json={"prompt": formatted})
        assert payload["content"] == formatted
        assert payload["add_special"] is True
        assert payload["parse_special"] is True
        return httpx.Response(200, json={"tokens": [1, 2, 3]})

    use_transport(monkeypatch, handle)
    count = asyncio.run(LlamaCppProvider().count_input_tokens(
        InferenceRequest(model="test", prompt=prompt),
    ))
    assert paths == ["/apply-template", "/tokenize"]
    assert count == 3


def use_transport(monkeypatch, handle):
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **options: client(transport=httpx.MockTransport(handle), **options),
    )
