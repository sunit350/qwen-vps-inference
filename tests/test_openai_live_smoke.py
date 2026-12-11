import asyncio
import os

import pytest

from gateway.providers.openai import OPENAI_MODEL, OpenAIError, OpenAIProvider, parse_openai_key
from gateway.schemas import OpenAIGenerationParameters, OpenAIInferenceRequest


@pytest.mark.skipif(
    os.getenv("RUN_OPENAI_LIVE_SMOKE") != "1",
    reason="Live OpenAI smoke test requires explicit opt-in and may incur charges",
)
def test_live_openai_smoke():
    key = parse_openai_key([os.getenv("OPENAI_API_KEY", "")])
    if key is None:
        pytest.fail("Set a valid OPENAI_API_KEY for the opt-in smoke test", pytrace=False)
    request = OpenAIInferenceRequest(
        provider="openai", model=OPENAI_MODEL, prompt="Reply with the single word OK.",
        parameters=OpenAIGenerationParameters(max_tokens=32),
    )
    try:
        response = asyncio.run(OpenAIProvider().generate(request, key))
    except OpenAIError as error:
        pytest.fail(f"OpenAI smoke test failed ({error.code})", pytrace=False)
    assert response.answer and response.usage.total_tokens is not None
