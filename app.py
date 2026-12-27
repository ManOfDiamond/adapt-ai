"""Adapt AI entrypoint: assembles the FastAPI app from the backend/ modules."""

import asyncio
import atexit
import os
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend import chat, executor, scanner
from backend.errors import ErrorBody, register_error_handlers
from backend.models import start_ollama_if_needed, stop_ollama_if_started, wait_for_ollama_ready

# Not used here: kept importable from `app` for scripts/ and tests/.
from backend.chat import ChatPayload, chat_stream, compress_context_safeguard  # noqa: F401
from backend.executor import EXEC_TIMEOUT_SECONDS, MAX_EXEC_OUTPUT_BYTES  # noqa: F401
from backend.models import AVAILABLE_MODELS, VRAM_RECOMMENDATION_BANDS, recommend_model_for_vram  # noqa: F401
from backend.scanner import (  # noqa: F401
    benchmark_hardware,
    benchmark_hardware_stream,
    calculate_compatibility_score,
    get_live_metrics,
    get_memory_stats,
)

BASE_DIR = Path(__file__).resolve().parent
INDEX_HTML_PATH = BASE_DIR / "index.html"

_browser_opened = False


def open_index_html() -> None:
    global _browser_opened

    if _browser_opened:
        return

    webbrowser.open("http://127.0.0.1:8000/", new=1, autoraise=True)
    _browser_opened = True


async def launch_app_side_effects() -> None:
    try:
        start_ollama_if_needed(force_restart=True)
        await wait_for_ollama_ready()
    except FileNotFoundError:
        print("[Adapt AI] Warning: Ollama binary not found on PATH.")

    # Defer opening the browser until after lifespan startup completes, so the
    # server is actually listening when the page is requested.
    asyncio.get_running_loop().call_later(1.0, open_index_html)


@asynccontextmanager
async def lifespan(app: FastAPI):
    disable_side_effects = os.environ.get("ADAPT_AI_DISABLE_STARTUP_SIDE_EFFECTS", "").lower() in {
        "1",
        "true",
        "yes",
    }
    try:
        if not disable_side_effects:
            await launch_app_side_effects()
        yield
    finally:
        if not disable_side_effects:
            stop_ollama_if_started()


app = FastAPI(
    lifespan=lifespan,
    # Documents the error body in /docs, in place of FastAPI's default 422 entry.
    responses={"default": {"model": ErrorBody, "description": "Error"}},
)
register_error_handlers(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "null",  # file:// origin, sent by browsers when index.html is opened directly
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve the static frontend over HTTP. ES modules cannot be loaded from file://
# in modern browsers, so index.html and its assets must come from this server.
app.mount("/css", StaticFiles(directory=BASE_DIR / "css"), name="css")
app.mount("/js", StaticFiles(directory=BASE_DIR / "js"), name="js")

app.include_router(scanner.router)
app.include_router(executor.router)
app.include_router(chat.router)

atexit.register(stop_ollama_if_started)


@app.get("/", include_in_schema=False)
async def serve_index():
    return FileResponse(INDEX_HTML_PATH)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
