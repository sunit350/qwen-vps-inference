# Local model registry

The migration seeds the five existing local models and task aliases. They stay enabled with the previous 2,048-token context and are assumed available until the first successful sync. Existing user allowlists still use the bare IDs of local models. The registry keys every row by the pair `provider` and `model_id`.

## Discover and enable a model

1. Make the compatible GGUF available to the configured llama.cpp model directory through your normal backend configuration.
2. With an admin session, call `POST /admin/models/sync`. The gateway fetches only `LLAMA_URL/v1/models` and uses the returned IDs. It ignores remote capability claims and URLs. A failed or malformed response leaves the last successful snapshot in place. A valid snapshot that omits an existing ID marks that model unavailable while preserving its settings.
3. Use `GET /admin/models` to see discovery state, enablement, and configured limits. For a newly discovered model, verify its context and output limits against the configured backend. Send both limits to `PATCH /admin/models/local/{model_id}` and include `enabled: true` to enable it. Newly discovered models begin disabled with no configured limits. Send `enabled: false` to disable a model.
4. Add the bare model ID to the user's `allowed_models` using the existing user limits endpoint. Global enablement does not grant user access.

The gateway accepts contexts of 2 to 2,048 tokens, bounded by the current local backend configuration. The output cap must leave room for at least one input token. The gateway rejects an explicit request above the model's output cap before tokenization and rejects the combined prompt and requested output when it exceeds context. `/chat` keeps its existing task aliases and caps its default of 256 output tokens at the model's configured maximum.

`GET /models` retains the legacy `available_tasks` mapping. Its `models` field lists the enabled, available models on the caller's allowlist. For inference, an unknown model returns 400, a disabled model returns 403, and a known enabled model missing from the last successful snapshot returns 503.

After adding or removing files, refresh the model list in llama.cpp through your normal backend controls, then run gateway sync again. Discovery reads the router's reported inventory. Model presence indicates discovery, while the actual ability to load and serve it depends on the backend. [llama.cpp router documentation](https://github.com/ggml-org/llama.cpp/tree/master/tools/server#using-multiple-models)
