# Inference telemetry

`POST /v1/inference` and `POST /chat` continue to return JSON. For streaming local inference, send the same local inference body to `POST /v1/inference/stream` using an existing session or gateway API key. The endpoint returns `text/event-stream`. Request and token quotas, credential revalidation, and concurrency protection apply before response headers are sent.

| SSE event | Data |
| --- | --- |
| `start` | Gateway request ID |
| `delta` | Nonempty visible output text |
| `complete` | Request ID, model, parameters, token usage, and metrics after usage is recorded |
| `error` | Request ID, status, and a short error description when a stream fails after headers |

Clients assemble the answer from `delta` events. Admission failures use ordinary HTTP errors. Once streaming starts, the HTTP status stays 200 and a terminal `error` event carries the failure status. An interrupted or unconfirmed backend stream keeps its reservation and capacity slot under the existing [recovery policy](GATEWAY_PROTECTION.md).

## Metric sources

| Field | Source |
| --- | --- |
| `total_latency_ms` | Gateway monotonic clock from inference preparation after authentication through provider completion or failure. Includes admission, tokenization where applicable, and transfer through the gateway. Excludes final usage persistence and sending the terminal response. |
| `time_to_first_token_ms` | Time to receipt of the first nonempty visible upstream text delta. Role, reasoning, and metadata frames are skipped. A streamed text delta may contain multiple model tokens. |
| `tokens_per_second` | Gateway-derived output tokens divided by measured request time, using validated provider token usage. |
| `prompt_eval_ms`, `decode_ms` | llama.cpp's reported `timings.prompt_ms` and `timings.predicted_ms` where present. |
| `cached_input_tokens` | Validated provider-reported cached prompt tokens from the usage details. llama.cpp can also report this value in `timings.cache_n`. |
| `model_load_time_ms` | Unavailable with the current adapters because neither exposes a per-request model-load duration used by the gateway. |

Each metric carries its source in `metric_sources`. Missing values are null and labeled `unavailable`. Existing history may contain measurements made before scope was recorded, labeled `legacy_unspecified`. The current OpenAI adapter stays buffered and can report cached input tokens. It leaves streaming TTFT and provider prompt and decode timings unavailable. Existing summary averages can include both historical and current latency scopes. Use request history when comparing measurements across the migration. [llama.cpp timing and usage fields](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md#post-v1chatcompletions-openai-compatible-chat-completions) · [OpenAI Responses API usage fields](https://developers.openai.com/api/reference/resources/responses/methods/create)

Local generation accepts `temperature`, `top_p`, `max_tokens`, and `seed`, plus optional `top_k` and `repeat_penalty`. Omit optional sampling controls to use backend defaults. OpenAI retains its existing `max_tokens` and `reasoning_effort` controls. Request history exposes only allowlisted generation settings alongside metrics. Prompts and generated text stay out of the usage ledger.
