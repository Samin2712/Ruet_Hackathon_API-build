import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError

from app.pipeline import Pipeline
from app.response import error
from app.rules.compiler import configured_compiler
from app.session import SessionStore
from app.validate import InvalidEvent, parse_event

LOG = logging.getLogger("nightwatch")


@asynccontextmanager
async def lifespan(app):
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(), format="%(message)s"
    )
    compiler = configured_compiler()
    store = SessionStore(compiler, Pipeline())
    app.state.sessions = store
    sweep = asyncio.create_task(store.sweep())
    try:
        yield
    finally:
        sweep.cancel()
        await asyncio.gather(sweep, return_exceptions=True)
        await store.close()
        await compiler.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    return error(400, "INVALID_FIELD").http()


@app.post("/decide")
async def decide(request: Request):
    started = perf_counter()
    loop = asyncio.get_running_loop()
    arrived = loop.time()
    event = None
    buffered = False
    try:
        event = parse_event(await request.body())
        result, buffered = request.app.state.sessions.submit(event, loop.time())
        if isinstance(result, asyncio.Future):
            result = await asyncio.wait_for(
                asyncio.shield(result), max(0, 7.5 - (loop.time() - arrived))
            )
    except InvalidEvent as exc:
        result = error(400, str(exc))
    except Exception:
        LOG.exception("unexpected request failure")
        result = error(400, "INVALID_FIELD")
    LOG.info(
        "%s",
        json.dumps(
            {
                "session_id": event.session_id if event else None,
                "seq": event.seq if event else None,
                "type": event.kind if event else None,
                "status": result.status,
                "decision": result.decision,
                "latency_ms": round((perf_counter() - started) * 1000, 2),
                "buffered": buffered,
            }
        ),
    )
    return result.http()
