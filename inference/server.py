import asyncio
import base64
import logging
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from io import BytesIO
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .h3_pipeline import H3Pipeline
from .model_registry import read_config
from .schemas import Generate

log = logging.getLogger("uvicorn.error")


def error(status, code, **fields):
    return JSONResponse({"ok": False, "error": {"code": code, **fields}}, status_code=status)


def create_app(config=None, pipeline=None):
    cfg = config or read_config()
    engine = pipeline or H3Pipeline(cfg)
    token = os.getenv("FELT_API_TOKEN")
    gpu = asyncio.Lock()
    pending = 0
    ready = False
    pool = ThreadPoolExecutor(max_workers=1)

    async def load():
        nonlocal ready
        try:
            await asyncio.get_running_loop().run_in_executor(pool, engine.load)
            ready = True
        except Exception:
            log.exception("Model startup failed")

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(load())
        yield
        await task
        pool.shutdown()

    app = FastAPI(lifespan=lifespan, openapi_url=None)

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        if token and not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), f"Bearer {token}".encode()):
            return error(401, "unauthorized")
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error(422, "invalid_request")

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/ready")
    async def readiness():
        return {"ok": True} if ready else error(503, "not_ready")

    @app.get("/models")
    async def models():
        return {"ok": True, "result": {"modelIds": list(cfg.models), "sizes": [[1024, 1024]]}}

    def run(req, uid):
        nonlocal ready
        started = perf_counter()
        try:
            image, metrics = engine.generate(req)
            buf = BytesIO()
            image.save(buf, format="PNG")
            encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            # Toolkit may have failed between device staging and restore.
            ready = False
            log.exception("Generation failed request=%s", uid)
            return error(500, "generation_failed", requestId=uid)
        finally:
            elapsed = round((perf_counter() - started) * 1000)
            log.info("request=%s model=%s elapsedMs=%d", uid, req.model_id, elapsed)
        return {"ok": True, "result": {
            "requestId": uid, "modelId": req.model_id, "imageBase64": encoded,
            "mimeType": "image/png", "width": image.width, "height": image.height,
            "seed": req.seed, "elapsedMs": elapsed, **metrics}}

    @app.post("/generate")
    async def generate(req: Generate):
        nonlocal pending
        if not ready:
            return error(503, "not_ready")
        if req.model_id not in cfg.models:
            return error(404, "unknown_model")
        if (req.width, req.height) != (1024, 1024):
            return error(422, "unsupported_size")
        if pending >= cfg.max_waiting + 1:
            return error(429, "queue_full")
        pending += 1
        try:
            async with asyncio.timeout(cfg.wait_seconds):
                await gpu.acquire()
        except TimeoutError:
            pending -= 1
            return error(429, "queue_timeout")
        except asyncio.CancelledError:
            pending -= 1
            raise

        def release(_):
            nonlocal pending
            pending -= 1
            gpu.release()

        if not ready:
            release(None)
            return error(503, "not_ready")
        # HTTP cancellation must not release the slot while CUDA is still active.
        job = asyncio.get_running_loop().run_in_executor(pool, run, req, str(uuid4()))
        job.add_done_callback(release)
        return await asyncio.shield(job)

    return app
