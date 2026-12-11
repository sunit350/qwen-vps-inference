import os

from starlette.requests import Request
from starlette.responses import JSONResponse


_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_FORM_TYPES = {"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"}


class BrowserRequestProtection:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS:
            request = Request(scope)
            origin = os.getenv("PUBLIC_ORIGIN") or f"{request.url.scheme}://{request.url.netloc}"
            origins = request.headers.getlist("origin")
            fetch_site = request.headers.getlist("sec-fetch-site")
            media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if (
                (origins and origins != [origin])
                or (fetch_site and fetch_site not in (["same-origin"], ["none"]))
                or media_type in _FORM_TYPES
            ):
                response = JSONResponse(
                    {"detail": "Cross-origin or browser form request rejected"},
                    status_code=403, headers={"Cache-Control": "no-store"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
