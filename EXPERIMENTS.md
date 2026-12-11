# Local inference experiments

Experiments use the current gateway session and the same model permissions, quotas, and concurrency rules as regular local inference.

| Endpoint | Action |
| --- | --- |
| `POST /experiments` | Create a reusable configuration and expand its trial plan |
| `GET /experiments` | List your experiments with `limit` and `offset` |
| `GET /experiments/{id}` | Read trial results and comparison groups |
| `POST /experiments/{id}/run` | Run a pending plan with an ephemeral `prompt` and optional `expected` text |
| `POST /experiments/{id}/cancel` | Cancel a pending plan or request cancellation of an active run |

Use the following plan body to compare two local models across two temperatures and two cache conditions. Each warm sample has a separate warmup trial immediately before it. The comparison groups omit warmups, but warmups count toward request and token limits.

```json
{
  "models": ["qwen3-0.6b-q4_k_m", "qwen3-1.7b-q4_k_m"],
  "parameters": {"max_tokens": 64, "seed": 42},
  "sweep": {"temperature": [0.0, 0.5]},
  "repeats": 1,
  "cache_modes": ["cold", "warm"],
  "evaluation": "json_object",
  "json_output": true,
  "max_total_tokens": 4096,
  "timeout_seconds": 120
}
```

### Comparison controls

- The sweep forms the Cartesian product of its axes. Supported axes are temperature, top-p, top-k, repeat penalty, output budget, and seed. The gateway records the expanded configuration, repeat numbers, request IDs, measured timings, token accounting, and quality results.
- Cold means prompt cache reuse is disabled for that sample. Warm enables reuse and sends a warmup with the same configuration. Observed cached tokens describe actual reuse where reported. Slot eviction or concurrent requests can affect reuse. These conditions concern the prompt cache, and model residency is unmeasured. [llama.cpp server cache and JSON controls](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
- Evaluations are `none`, `exact`, `contains`, and `json_object`. Exact and contains use the `expected` text supplied at run time, with case preserved. JSON evaluation checks for an object. `json_output` also asks the backend to constrain generation to a JSON object. Evaluation treats generated output as data.
- The database stores metadata and evaluation results. Supply the same prompt and expected text again when reproducing a configuration. The gateway retains neither value nor the generated answer in the experiment record. A fixed seed helps reproduce sampling, while backend version and cache state can affect output.

### Workload limits and cancellation

A plan supports at most 16 calls including warmups, a maximum budget of 32,768 tokens, and a deadline of up to 300 seconds. One experiment can run per user and four can run globally. The run request waits for the result, while other requests can read its progress or cancel it. A plan executes once. Create a fresh plan to reproduce a completed run.

The gateway checks the next token reservation against the remaining budget before generation, then uses the existing usage ledger to reconcile each result. Provider-reported overages can exceed the remaining budget and stop later trials. Existing admission limits may stop a sweep before it finishes. Jobs stop on a failed or denied trial, and later trials are marked skipped.

Cancellation prevents more trials from starting. A trial already in progress can finish under the job deadline. A timeout interrupts the gateway call and preserves capacity when backend completion is uncertain. After a worker crash, an expired run appears as timed out. Use the existing [gateway recovery procedure](GATEWAY_PROTECTION.md) for outstanding provider work.
