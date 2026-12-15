"""Local authenticated sidecar. Startup credentials arrive through a private pipe."""

import json
import logging
import secrets
import socket
import sys
from collections.abc import Awaitable, Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from database.engine import open_database
from database.errors import DatabaseError
from notes.api import workspace_router
from notes.service import NoteService


class StartupConfig(BaseModel):
    token: str = Field(min_length=32, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    data_directory: Path


logger = logging.getLogger("ai_notes_diagnostics")


def log_record(**fields: object) -> None:
    logger.info(json.dumps(fields, ensure_ascii=True, separators=(",", ":")))


def make_app(
    config: StartupConfig, request_shutdown: Callable[[], None], notes: NoteService
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.notes = notes
    expected = ("Bearer " + config.token).encode("ascii")
    app.include_router(workspace_router(notes))

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        code = "invalid_document" if request.url.path.endswith("/content") else "invalid_request"
        return JSONResponse({"code": code}, status_code=422)

    @app.exception_handler(DatabaseError)
    async def database_failure(request: Request, error: DatabaseError) -> JSONResponse:
        code = error.code
        if code.endswith("_not_found"):
            status = 404
        elif code.startswith("invalid_"):
            status = 422
        elif code in {
            "database_busy",
            "database_unavailable",
            "database_full",
            "database_readonly",
        }:
            status = 503
        else:
            status = 409
        return JSONResponse({"code": code}, status_code=status)

    @app.middleware("http")
    async def require_session(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = perf_counter()
        request_id = str(uuid4())
        request.state.request_id = request_id
        supplied = request.headers.get("authorization", "").encode("utf-8")
        path = request.url.path if request.url.path in {"/health", "/shutdown"} else "other"
        if not secrets.compare_digest(supplied, expected):
            response = JSONResponse({"code": "authentication_required"}, status_code=401)
        else:
            response = await call_next(request)
        log_record(
            event="request",
            request_id=request_id,
            path=path,
            method=request.method if request.method in {"GET", "POST"} else "other",
            status=response.status_code,
            elapsed_ms=round((perf_counter() - started) * 1000, 2),
        )
        return response

    @app.get("/health")
    def health(request: Request) -> dict[str, bool | str]:
        return {"ready": True, "request_id": request.state.request_id}

    @app.post("/shutdown")
    def shutdown() -> dict[str, bool]:
        request_shutdown()
        return {"requested": True}

    return app


def serve(config: StartupConfig, notes: NoteService) -> None:
    def request_shutdown() -> None:
        server.should_exit = True

    app = make_app(config, request_shutdown, notes)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            loop="asyncio",
            http="h11",
            ws="none",
            lifespan="off",
            log_level="warning",
            access_log=False,
            proxy_headers=False,
            timeout_graceful_shutdown=2,
        )
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        print(json.dumps({"port": listener.getsockname()[1]}), flush=True)
        server.run(sockets=[listener])


def main() -> int:
    handler = None
    try:
        config = StartupConfig.model_validate_json(sys.stdin.buffer.readline(131_072))
        root = config.data_directory
        if not root.is_absolute():
            raise ValueError("data directory must be absolute")
        root.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            root / "diagnostics.jsonl",
            maxBytes=1_000_000,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        log_record(event="starting")
        with open_database(root) as sessions:
            serve(config, NoteService(sessions))
        log_record(event="stopped")
    except (OSError, ValueError, DatabaseError) as error:
        code = error.code if isinstance(error, DatabaseError) else "database_unavailable"
        log_record(event="startup_failed", code=code)
        print(json.dumps({"code": code}), flush=True)
        return 1
    finally:
        if handler is not None:
            logger.removeHandler(handler)
            handler.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
