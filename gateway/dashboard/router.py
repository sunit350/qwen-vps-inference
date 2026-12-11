from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse


ROOT = Path(__file__).parent
router = APIRouter()


@router.get("/dashboard", include_in_schema=False)
def dashboard():
    return FileResponse(ROOT / "index.html", headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    })
