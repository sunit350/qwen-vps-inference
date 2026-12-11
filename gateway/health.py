from functools import lru_cache
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from database.connection import engine


router = APIRouter()


@lru_cache(maxsize=1)
def expected_revisions() -> tuple[str, ...]:
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "database" / "migrations"))
    return tuple(sorted(ScriptDirectory.from_config(config).get_heads()))


@router.get("/health/ready")
def readiness():
    try:
        with engine.connect() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '2s'"))
            installed = tuple(sorted(MigrationContext.configure(connection).get_current_heads()))
    except SQLAlchemyError:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    if installed != expected_revisions():
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}
