import os
import sys
from urllib.parse import urlsplit

import httpx


def main() -> int:
    gateway = "http://127.0.0.1:8000/health/ready"
    backend = os.getenv("LLAMA_URL", "http://127.0.0.1:8080").rstrip("/") + "/health"
    targets = {"gateway": gateway, "backend": backend}
    checks = sys.argv[1:] or ["gateway"]
    if any(check not in targets for check in checks):
        return 2
    with httpx.Client(timeout=3.0, follow_redirects=False, trust_env=False) as client:
        for check in checks:
            try:
                target = targets[check]
                if urlsplit(target).scheme not in {"http", "https"} or client.get(target).status_code != 200:
                    return 1
            except httpx.HTTPError:
                return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
