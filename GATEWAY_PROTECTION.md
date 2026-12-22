# Gateway protection

`/chat` and `/v1/inference` share one rolling 60-second limit per user across sessions and keys. An attempt starts when PostgreSQL reserves capacity before the first llama.cpp call. It counts even if tokenization fails or the request later fails credential, context, or billing checks. Requests denied before obtaining capacity do not count toward the rolling limit. Rolling-rate responses include a `Retry-After` in whole seconds based on the time enough attempts leave the window. Concurrency denials have no predictable retry time.

Capacity covers template application, tokenization, and generation. Set `LOCAL_GLOBAL_CONCURRENCY` to a non-negative integer, with the same value and PostgreSQL database for every gateway worker sharing the local backend. The default is 1. A zero RPM, user concurrency, or global concurrency limit blocks the corresponding workload. All admission locks are released before calls to llama.cpp.

Billable usage begins only once the gateway has validated context and reserved request and token quotas. Unknown or invalid provider usage retains the reservation. Legacy rows lacking both a valid successful token breakdown and a positive reservation block new token reservations within their applicable UTC quota windows. Released attempt rows older than the rolling window are pruned on the user's next successful capacity admission.

If a client disconnects from local streaming, the gateway keeps reading the admitted llama.cpp response. Capacity remains occupied while the backend runs. A terminal response settles usage and releases the slot even when the client has already left.

## Recover outstanding capacity after an interruption

Read or write timeouts, canceled calls, ambiguous backend failures, and gateway crashes can leave an outstanding attempt. A gateway restart or the passage of time does not release it. A completed call, an explicit backend rejection such as HTTP 400 or 429, or a connection failure before the request was sent can release its capacity once billing is settled.

1. Stop or fully drain all gateway workers that use this database, and prevent any other clients from sending work to this backend during recovery.
2. Verify llama.cpp has no queued or executing work, including template and tokenization requests. If idleness cannot be established, stop the backend and verify the process has terminated before recovering capacity. A health response or a client-side timeout alone is insufficient.
3. With `DATABASE_URL` set to the intended database, run:

   ```sh
   python -m gateway.scripts.recover_inference --confirm-gateway-stopped-and-backend-idle
   ```

   The command releases outstanding attempts in a single transaction. Linked usage still marked running becomes failed with `GATEWAY_RECOVERY` and keeps its reservation. Attempts within the past 60 seconds still count toward RPM. Repeating the command after recovery releases zero additional attempts.
4. Resume the backend and gateway once recovery succeeds.

When upgrading from a pre-protection gateway, stop the old workers and establish backend idleness before switching versions. The migration carries existing running local usage into the capacity ledger. Use the same recovery procedure to reconcile those rows before admitting traffic.
