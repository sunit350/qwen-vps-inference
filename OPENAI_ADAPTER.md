# OpenAI inference

The gateway supports `gpt-6-luna` through the OpenAI Responses API. The migration registers the model in a disabled state. An existing administrator can enable it with `PATCH /admin/models/openai/gpt-6-luna`, then grant a user access through the existing user limits endpoint by setting `allow_external_providers` to true and adding `gpt-6-luna` to `openai_allowed_models`.

## Send an inference request

Use the gateway session cookie from `/auth/login` and supply the user's OpenAI credential in the `X-OpenAI-API-Key` header for each call to `POST /v1/inference`. Send the credential over HTTPS. The gateway uses it only for that call and sends it as a bearer credential to the fixed `https://api.openai.com/v1/responses` endpoint. Keep this header out of proxy logs and tracing. The user's prompt is transmitted to OpenAI with `store: false`. Provider data handling is governed separately by the user's OpenAI settings.

```json
{
  "provider": "openai",
  "model": "gpt-6-luna",
  "prompt": "Summarize this text.",
  "parameters": {
    "max_tokens": 128,
    "reasoning_effort": "low"
  }
}
```

`max_tokens` sets the output budget, including reasoning tokens. The gateway accepts values from 16 to 2,048, subject to the configured model and account limits. `reasoning_effort` accepts `none`, `low`, and `medium`, with `none` as the default. The adapter sends one text input and returns a non-streaming response. `provider_status` indicates whether generation completed or returned an incomplete result. [OpenAI Responses API reference](https://developers.openai.com/api/reference/resources/responses/methods/create)

## Quotas and estimates

OpenAI inference must fit both the account-wide quotas and the OpenAI daily and monthly quotas. OpenAI defaults are 20 requests and 10,000 tokens daily and 100 requests and 50,000 tokens monthly. Admins can update the four `openai_*_limit` fields through the user limits endpoint. Rolling requests and per-user concurrency are shared across providers. `OPENAI_GLOBAL_CONCURRENCY` separately caps simultaneous OpenAI work across gateway workers and defaults to 1. Set it consistently across workers using the same database.

Preflight reserves the prompt's UTF-8 byte length plus a 64-token margin and the requested output budget. This is a conservative estimate for the adapter's single-text input. Successful responses reconcile against validated provider counts. Missing or invalid usage keeps the reservation, and actual overages are charged if reported. The configured gateway context for this model starts at 2,048 tokens.

The gateway estimates USD cost from validated usage at the standard uncached rates of $0.10 input and $0.50 output per million tokens. The estimate excludes cache adjustments, regional pricing, and account-specific terms. The estimate is null when usage is unavailable. Request history and usage statistics expose the stored estimate and statistics include the number of records with an estimate. [GPT-6 Luna pricing](https://developers.openai.com/api/docs/models/gpt-6-luna)

Ambiguous transport failures and cancellation retain the capacity slot. After the gateway is stopped and the affected provider work is confirmed idle, the recovery CLI accepts `--provider openai` to release OpenAI slots. A local llama.cpp recovery only releases local slots. See [gateway recovery](GATEWAY_PROTECTION.md) for shutdown and confirmation requirements.

## Opt-in live smoke test

The default test suite uses mocked responses. An operator can explicitly enable the live smoke test by setting `RUN_OPENAI_LIVE_SMOKE=1` and providing `OPENAI_API_KEY` in the test process environment, then running `python -m pytest tests/test_openai_live_smoke.py -q`. This sends a short prompt directly to OpenAI and may incur charges.
