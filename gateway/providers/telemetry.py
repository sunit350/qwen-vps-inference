from gateway.schemas import TokenUsage, is_valid_token_usage


def read_token_usage(raw, input_key: str, output_key: str) -> TokenUsage:
    if isinstance(raw, dict):
        counts = raw.get(input_key), raw.get(output_key), raw.get("total_tokens")
        if is_valid_token_usage(*counts):
            return TokenUsage(input_tokens=counts[0], output_tokens=counts[1], total_tokens=counts[2])
    return TokenUsage()


def read_cached_tokens(raw, details_key: str, input_tokens: int | None) -> int | None:
    details = raw.get(details_key) if isinstance(raw, dict) else None
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    return read_cache_count(cached, input_tokens)


def read_cache_count(cached, input_tokens: int | None) -> int | None:
    if type(cached) is int and input_tokens is not None and 0 <= cached <= input_tokens:
        return cached
    return None


def read_duration(timings, field: str) -> float | None:
    value = timings.get(field) if isinstance(timings, dict) else None
    if type(value) in (float, int) and 0 <= value < float("inf"):
        return float(value)
    return None
