import hashlib
import secrets


API_KEY_PREFIX = "llm_"


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(
        api_key.encode("utf-8")
    ).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    raw_key = (
        API_KEY_PREFIX
        + secrets.token_urlsafe(32)
    )

    key_prefix = raw_key[:12]
    key_hash = hash_api_key(raw_key)

    return raw_key, key_prefix, key_hash