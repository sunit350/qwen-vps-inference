# Usage statistics and request history

| Endpoint | Session required | Scope |
| --- | --- | --- |
| `GET /usage/requests` | Active user | Caller |
| `GET /usage/statistics` | Active user | Caller |
| `GET /admin/usage/requests` | Administrator | All users or one `user_id` |
| `GET /admin/usage/statistics` | Administrator | All users or one `user_id` |

Use the session cookie from `/auth/login` for these endpoints. Reports contain request metadata, token counters, and recorded metrics. API keys appear only as attribution IDs.

## Filters and pagination

- Both reports accept `start`, `end`, `provider`, `model`, `api_key_id`, and `status` (`running`, `success`, or `failed`). Times apply to request start and accept offsets. The lower bound is inclusive and the upper bound is exclusive. Leaving either bound out leaves that end of the range open.
- History returns newest requests first, breaking timestamp ties by request ID. Pass the returned `next_cursor` with the same filters to read the next page. A null cursor marks the final page. The default `limit` is 50 and the maximum is 100.
- Statistics return a summary over the entire filtered range and separate groups by provider and model, and by API key ID. The null key group contains requests without an attributed API key, including session requests. Use `group_limit` (default 50, maximum 100) and the separate `model_offset` and `key_offset` parameters to read more groups. The `more_models` and `more_api_keys` fields indicate whether another page exists.

## Tokens, metrics, and quotas

Actual usage is a valid provider-reported token breakdown for a successful request. A reservation is the amount set aside at admission. Request charges use valid actual usage where available and otherwise keep the positive reservation. A legacy request without either has an unknown charge. Summary totals distinguish the sum of known charges from the complete charged total, which is null whenever any charge is unknown. Actual and reservation subtotals cover the rows with recorded values.

Unavailable metrics are null. Averages use only recorded, finite, nonnegative values and include sample counts. Throughput is the mean of per-request recorded rates, so it describes those samples rather than platform throughput over the whole time range.

User-scoped statistics include current quota usage alongside historical totals. Daily and monthly quota windows use UTC. Rolling request and concurrency counters use the attempt ledger, which includes work that reaches tokenization even when it never creates a billable request. Report filters apply to history and historical summaries. Quota counters always reflect the user's current windows at the report's `as_of` timestamp. A token quota with unknown accounting has null usage and remaining values.
