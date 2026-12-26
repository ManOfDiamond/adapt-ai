import atexit
import asyncio
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.concurrency import iterate_in_threadpool
from pydantic import BaseModel
import ollama
import psutil
import json
import io
import os
import time
from pathlib import Path
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from contextlib import asynccontextmanager
from typing import Optional
import webbrowser
import socket
import platform

try:
    import GPUtil
except ImportError:
    GPUtil = None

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


app = FastAPI(lifespan=lifespan)

OLLAMA_HOST = "127.0.0.1"
OLLAMA_PORT = 11434
BASE_DIR = Path(__file__).resolve().parent
INDEX_HTML_PATH = BASE_DIR / "index.html"
MAX_EXEC_OUTPUT_BYTES = int(os.environ.get("ADAPT_AI_MAX_EXEC_OUTPUT_BYTES", 16384))
EXEC_TIMEOUT_SECONDS = int(os.environ.get("ADAPT_AI_EXEC_TIMEOUT_SECONDS", 5))

_ollama_process: subprocess.Popen | None = None
_ollama_started_by_app = False
_browser_opened = False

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


@app.get("/", include_in_schema=False)
async def serve_index():
    return FileResponse(INDEX_HTML_PATH)


class ChatPayload(BaseModel):
    model: str
    messages: list
    options: Optional[dict] = None

class CodePayload(BaseModel):
    code: str


def is_ollama_running() -> bool:
    try:
        with socket.create_connection((OLLAMA_HOST, OLLAMA_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def get_preferred_cuda_visible_devices() -> Optional[str]:
    if GPUtil:
        gpus = GPUtil.getGPUs()
        if gpus:
            preferred_gpu = max(gpus, key=lambda gpu: gpu.memoryTotal)
            preferred_uuid = getattr(preferred_gpu, "uuid", None)
            if preferred_uuid:
                return str(preferred_uuid)
            return str(preferred_gpu.id)

    try:
        nvidia_smi = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,uuid,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        preferred_uuid = None
        preferred_index = None
        preferred_memory = -1.0
        for line in nvidia_smi.stdout.splitlines():
            if not line.strip():
                continue
            gpu_index, gpu_uuid, memory_total = [part.strip() for part in line.split(",")[:3]]
            total_gb = float(memory_total) / 1024.0
            if total_gb > preferred_memory:
                preferred_memory = total_gb
                preferred_uuid = gpu_uuid
                preferred_index = gpu_index
        if preferred_uuid:
            return preferred_uuid
        if preferred_index is not None:
            return preferred_index
    except Exception:
        pass

    return None


def get_apple_silicon_stats():
    """Return unified-memory stats for macOS Apple Silicon, or None."""
    if platform.system() == "Darwin" and (
        platform.machine().startswith("arm") or platform.processor() == "arm"
    ):
        vm = psutil.virtual_memory()
        total_ram_gb = round(vm.total / (1024 ** 3), 2)
        # Conservative: reserve ~20 % for the OS; the rest is available to
        # GPU processes via Unified Memory.
        vram_total = round(total_ram_gb * 0.8, 2)
        vram_used = round(vm.used / (1024 ** 3), 2)
        vram_free = round(max(0.0, vram_total - vram_used), 2)
        return {
            "gpu_total_vram_gb": vram_total,
            "gpu_free_vram_gb": vram_free,
            "gpu_used_vram_gb": vram_used,
            "has_gpu": True,
        }
    return None


def stop_external_ollama_processes() -> None:
    current_pid = os.getpid()
    for process in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if process.info["pid"] == current_pid:
                continue

            process_name = (process.info.get("name") or "").lower()
            process_cmdline = " ".join(process.info.get("cmdline") or []).lower()
            if "ollama" not in process_name and "ollama" not in process_cmdline:
                continue

            process.terminate()
            try:
                process.wait(timeout=5)
            except psutil.TimeoutExpired:
                process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def start_ollama_if_needed(force_restart: bool = False) -> bool:
    global _ollama_process, _ollama_started_by_app

    if is_ollama_running():
        if not force_restart:
            return False
        stop_external_ollama_processes()
        for _ in range(20):
            if not is_ollama_running():
                break
            time.sleep(0.25)
        if is_ollama_running():
            return False

    launch_env = os.environ.copy()
    if "CUDA_VISIBLE_DEVICES" not in launch_env:
        preferred_cuda_devices = get_preferred_cuda_visible_devices()
        if preferred_cuda_devices is not None:
            launch_env["CUDA_VISIBLE_DEVICES"] = preferred_cuda_devices
    launch_env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
    launch_env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
    launch_env.setdefault("OLLAMA_NUM_PARALLEL", "1")

    if platform.system() == "Windows":
        _ollama_process = subprocess.Popen(
            ["ollama", "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=launch_env,
        )
    else:
        _ollama_process = subprocess.Popen(
            ["ollama", "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=launch_env,
        )
    _ollama_started_by_app = True
    return True


async def wait_for_ollama_ready(timeout_seconds: float = 10.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    while loop.time() < deadline:
        if is_ollama_running():
            return True
        if _ollama_process is not None and _ollama_process.poll() is not None:
            break
        await asyncio.sleep(0.25)
    return is_ollama_running()


def stop_ollama_if_started() -> None:
    global _ollama_process, _ollama_started_by_app

    if not _ollama_started_by_app or _ollama_process is None:
        return

    if _ollama_process.poll() is None:
        _ollama_process.terminate()
        try:
            _ollama_process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _ollama_process.kill()
    _ollama_process = None
    _ollama_started_by_app = False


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


atexit.register(stop_ollama_if_started)

def get_ram_stats():
    """Return RAM stats, with the GPU fields zeroed until detect_gpu_stats runs."""
    vm = psutil.virtual_memory()
    return {
        "total_ram_gb": round(vm.total / (1024 ** 3), 2),
        "available_ram_gb": round(vm.available / (1024 ** 3), 2),
        "used_ram_gb": round((vm.total - vm.available) / (1024 ** 3), 2),
        "gpu_total_vram_gb": 0.0,
        "gpu_free_vram_gb": 0.0,
        "gpu_used_vram_gb": 0.0,
        "has_gpu": False
    }


def detect_gpu_stats(stats):
    """Fill in the GPU fields of `stats` when a supported GPU is found."""
    # 1. Apple Silicon unified memory
    apple_stats = get_apple_silicon_stats()
    if apple_stats:
        stats.update(apple_stats)
        return stats

    def apply_gpu_stats(memory_total_mb, memory_free_mb, memory_used_mb):
        stats["gpu_total_vram_gb"] = round(memory_total_mb / 1024.0, 2)
        stats["gpu_free_vram_gb"] = round(memory_free_mb / 1024.0, 2)
        stats["gpu_used_vram_gb"] = round(memory_used_mb / 1024.0, 2)
        stats["has_gpu"] = True

    try:
        if GPUtil:
            gpus = GPUtil.getGPUs()
            if gpus and len(gpus) > 0:
                apply_gpu_stats(gpus[0].memoryTotal, gpus[0].memoryFree, gpus[0].memoryUsed)
                return stats

        nvidia_smi = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.total,memory.free,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        first_gpu = next((line.strip() for line in nvidia_smi.stdout.splitlines() if line.strip()), None)
        if first_gpu:
            memory_total_mb, memory_free_mb, memory_used_mb = [float(value.strip()) for value in first_gpu.split(",")[:3]]
            apply_gpu_stats(memory_total_mb, memory_free_mb, memory_used_mb)
    except Exception as e:
        stats["has_gpu"] = False
    return stats


def get_memory_stats():
    return detect_gpu_stats(get_ram_stats())


def calculate_compatibility_score(stats):
    score = 0
    ram = stats["total_ram_gb"]
    if ram >= 32: score += 40
    elif ram >= 16: score += 30
    elif ram >= 8: score += 15
    else: score += 5

    if stats["has_gpu"]:
        vram = stats["gpu_total_vram_gb"]
        if vram >= 12: score += 60
        elif vram >= 8: score += 45
        elif vram >= 4: score += 30
        else: score += 15
    else:
        score = max(5, score - 10)
    return min(score, 100)


# Model catalog. Last reviewed: 2026-12 (see docs/MODELS.md for the reasoning
# behind each pick). `min_gb` is the memory needed to load the default Q4
# weights plus a working KV cache, i.e. roughly download size + 1-2 GB.
# Re-review this list when new Ollama releases land, and run
# `python tools/check_model_tags.py` to confirm every tag still resolves.
AVAILABLE_MODELS = [
    {"id": "qwen3:0.6b", "name": "Qwen 3 (0.6B)", "min_gb": 1.0},
    {"id": "gemma3:1b", "name": "Gemma 3 (1B)", "min_gb": 1.5},
    {"id": "qwen3:1.7b", "name": "Qwen 3 (1.7B)", "min_gb": 2.5},
    {"id": "llama3.2:3b", "name": "Llama 3.2 (3B)", "min_gb": 3.0},
    {"id": "phi4-mini", "name": "Phi-4 Mini (3.8B)", "min_gb": 3.5},
    {"id": "qwen3:4b", "name": "Qwen 3 (4B)", "min_gb": 3.5},
    {"id": "gemma3:4b", "name": "Gemma 3 (4B) - Image Understanding", "min_gb": 4.5},
    {"id": "qwen3:8b", "name": "Qwen 3 (8B)", "min_gb": 6.5},
    {"id": "qwen2.5vl:7b", "name": "Qwen 2.5 VL (7B) - Image Understanding", "min_gb": 7.5},
    {"id": "llama3.2-vision", "name": "Llama 3.2 Vision (11B) - Image Understanding", "min_gb": 9.5},
    {"id": "gemma3:12b", "name": "Gemma 3 (12B) - Image Understanding", "min_gb": 10.0},
    {"id": "phi4", "name": "Phi-4 (14B)", "min_gb": 11.0},
    {"id": "qwen3:14b", "name": "Qwen 3 (14B)", "min_gb": 11.5},
    {"id": "gemma3:27b", "name": "Gemma 3 (27B) - Image Understanding", "min_gb": 20.0},
    {"id": "qwen3:30b", "name": "Qwen 3 (30B MoE, 3B active)", "min_gb": 21.0},
]

# One pick per VRAM tier: the strongest catalog model whose `min_gb` fits
# inside the band's lower bound. Reasoning per tier is in docs/MODELS.md.
VRAM_RECOMMENDATION_BANDS = [
    {"min_gb": 0.0, "max_gb": 1.5, "model_id": "qwen3:0.6b"},
    {"min_gb": 1.5, "max_gb": 2.5, "model_id": "gemma3:1b"},
    {"min_gb": 2.5, "max_gb": 3.5, "model_id": "qwen3:1.7b"},
    {"min_gb": 3.5, "max_gb": 4.5, "model_id": "qwen3:4b"},
    {"min_gb": 4.5, "max_gb": 6.5, "model_id": "gemma3:4b"},
    {"min_gb": 6.5, "max_gb": 10.0, "model_id": "qwen3:8b"},
    {"min_gb": 10.0, "max_gb": 12.0, "model_id": "gemma3:12b"},
    {"min_gb": 12.0, "max_gb": 20.0, "model_id": "qwen3:14b"},
    {"min_gb": 20.0, "max_gb": 24.0, "model_id": "gemma3:27b"},
    {"min_gb": 24.0, "max_gb": float("inf"), "model_id": "qwen3:30b"},
]

DEFAULT_MODEL_ID = VRAM_RECOMMENDATION_BANDS[0]["model_id"]


def recommend_model_for_vram(vram_gb: float) -> str:
    for band in VRAM_RECOMMENDATION_BANDS:
        if band["min_gb"] <= vram_gb < band["max_gb"]:
            return band["model_id"]
    return DEFAULT_MODEL_ID

def build_benchmark_result(mem_stats):
    """Score the hardware and pick a model. Shared by both benchmark endpoints."""
    primary_vram = mem_stats["gpu_total_vram_gb"] if mem_stats["has_gpu"] else (mem_stats["total_ram_gb"] * 0.5)
    return {
        "safe": True,
        "compatibility_score": calculate_compatibility_score(mem_stats),
        "memory": mem_stats,
        "recommendation": recommend_model_for_vram(primary_vram),
        "catalog": AVAILABLE_MODELS
    }


@app.get("/api/benchmark")
async def benchmark_hardware():
    try:
        return build_benchmark_result(await asyncio.to_thread(get_memory_stats))
    except Exception as e:
        return {"safe": False, "reason": "Ollama not running."}


def sse_event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def describe_ram(stats) -> str:
    return f"{os.cpu_count() or 'Unknown'} CPU threads, {stats['total_ram_gb']} GB RAM"


def describe_gpu(stats) -> str:
    if stats["has_gpu"]:
        return f"{stats['gpu_total_vram_gb']} GB VRAM"
    return "No supported GPU found"


@app.get("/api/benchmark/stream")
async def benchmark_hardware_stream():
    """Same scan as /api/benchmark, sent as SSE events while it runs.

    Each step sends a "progress" event with status "running", then "done".
    The stream ends with one "result" event (the /api/benchmark body) or one
    "error" event.
    """
    async def event_generator():
        def progress(status: str, message: str) -> str:
            return sse_event({"type": "progress", "step": step, "status": status, "message": message})

        # The checks can block (nvidia-smi runs as a subprocess), so they run in
        # a thread. Otherwise the events would all arrive at the end.
        step = "system"
        try:
            yield progress("running", "Reading CPU and memory info")
            stats = await asyncio.to_thread(get_ram_stats)
            finished = progress("done", describe_ram(stats))

            # Sent together: browsers can hold back the second of two chunks
            # that arrive back to back, hiding the step that is now running.
            step = "gpu"
            yield finished + progress("running", "Checking GPU and VRAM")
            stats = await asyncio.to_thread(detect_gpu_stats, stats)
            finished = progress("done", describe_gpu(stats))

            step = "score"
            yield finished + progress("running", "Scoring compatibility")
            result = await asyncio.to_thread(build_benchmark_result, stats)
            finished = progress("done", f"Compatibility score: {result['compatibility_score']}%")
        except Exception as e:
            print(f"[Backend Error] Hardware scan failed at step '{step}': {e}")
            yield sse_event({"type": "error", "step": step, "message": "Hardware scan failed."})
            return

        yield finished + sse_event({"type": "result", "data": result})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store"},
    )

@app.get("/api/metrics")
async def get_live_metrics():
    # In a thread: the page polls this, and it must not hold up open streams.
    return await asyncio.to_thread(get_memory_stats)

def truncate_execution_output(text: str, max_bytes: int = MAX_EXEC_OUTPUT_BYTES) -> str:
    """Truncate captured subprocess output to max_bytes UTF-8 with a clear marker."""
    limit = max(0, max_bytes)
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return text
    truncated = encoded[:limit].decode("utf-8", errors="ignore").rstrip()
    return f"{truncated}\n\n[output truncated]" if truncated else "[output truncated]"


@app.post("/api/execute")
async def execute_python_code(payload: CodePayload):
    # Run in a separate subprocess (not in-process exec()) so a crash, hang,
    # or attempt to touch the server's own state can't affect this app --
    # the child process is disposable and killed on timeout.
    restricted_prelude = (
        "import builtins\n"
        "_blocked = ('open', 'input', 'exit', 'quit')\n"
        "for _name in _blocked:\n"
        "    if hasattr(builtins, _name):\n"
        "        setattr(builtins, _name, None)\n"
    )
    full_code = restricted_prelude + payload.code

    try:
        with tempfile.TemporaryDirectory(prefix="adapt_ai_exec_") as exec_cwd:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", full_code],
                capture_output=True,
                text=True,
                cwd=exec_cwd,
                timeout=EXEC_TIMEOUT_SECONDS,
            )
        output = proc.stdout
        if proc.returncode != 0:
            output = (output + "\n" + proc.stderr).strip()
            output = truncate_execution_output(output) if output else "Runtime Error: process exited with a non-zero status."
            return {"success": False, "output": output}
        if not output.strip():
            output = "[Execution Successful: No terminal output returned.]"
        else:
            output = truncate_execution_output(output)
        return {"success": True, "output": output}
    except subprocess.TimeoutExpired:
        return {"success": False, "output": f"Runtime Error: execution timed out after {EXEC_TIMEOUT_SECONDS} seconds."}
    except Exception as e:
        return {"success": False, "output": f"Runtime Error: {str(e)}"}

def compress_context_safeguard(messages: list) -> list:
    def estimate_tokens(msg): 
        text_tokens = len(msg.get('content', '').split()) * 1.3
        image_penalty = 1000 if msg.get('images') else 0 
        return text_tokens + image_penalty

    total_tokens = sum(estimate_tokens(msg) for msg in messages)
    
    if total_tokens > 2000 and len(messages) > 3:
        system_prompt = messages[0]
        recent_conversation = messages[-4:] 
        return [system_prompt, {"role": "user", "content": "[Context compressed.]"}, *recent_conversation]
    return messages

class DownloadProgress:
    """Turns Ollama's per-layer pull updates into one overall percentage."""

    def __init__(self) -> None:
        self._layers: dict = {}
        self.percent = 0

    def update(self, progress) -> bool:
        """Record one update; return True when the percentage went up."""
        total = progress.get("total")
        if not total:
            return False
        self._layers[progress.get("digest")] = (progress.get("completed") or 0, total)
        done = sum(completed for completed, _ in self._layers.values())
        percent = int(done / sum(size for _, size in self._layers.values()) * 100)
        if percent <= self.percent:
            return False
        self.percent = percent
        return True


def model_supports_thinking(model: str) -> bool:
    try:
        capabilities = ollama.show(model).get("capabilities") or []
    except Exception:
        return False
    return "thinking" in capabilities


@app.post("/api/chat")
async def chat_stream(payload: ChatPayload):
    safe_messages = compress_context_safeguard(payload.messages)
    
    chat_options = {}
    options = payload.options or {}
    if options.get("num_ctx") is not None:
        chat_options["num_ctx"] = options["num_ctx"]

    async def event_generator():
        try:
            ollama.show(payload.model)
        except ollama.ResponseError:
            print(f"\n[Adapt AI] Model '{payload.model}' not found locally. Initiating background pull...")
            
            newline = "\n"
            msg = f"*(Downloading `{payload.model}`. This is only needed once.)*{newline}{newline}"
            yield f"data: {json.dumps({'content': msg})}\n\n"
            
            try:
                download = DownloadProgress()
                yield sse_event({"content": "", "download": {"percent": 0}})
                # In a thread, so the server keeps responding during the download.
                async for progress in iterate_in_threadpool(ollama.pull(payload.model, stream=True)):
                    if download.update(progress):
                        yield sse_event({"content": "", "download": {"percent": download.percent}})
                    status = progress.get('status', '')
                    completed = progress.get('completed')
                    total = progress.get('total')
                    
                    if total is not None and completed is not None and total > 0:
                        percent = int((completed / total) * 100)
                        print(f"\rDownloading: {status} [{percent}%]", end="", flush=True)
                    else:
                        print(f"\rDownloading: {status}", end="", flush=True)
                print(f"\n[Adapt AI] Model '{payload.model}' successfully downloaded!\n")
                if download.percent < 100:
                    yield sse_event({"content": "", "download": {"percent": 100}})
            except Exception as e:
                print(f"\n[Adapt AI] Warning: Pull interrupted: {e}")
                yield f"data: {json.dumps({'content': '⚠️ Model download failed. Check VS Code terminal.'})}\n\n"
                return
        except Exception as e:
            # Ollama may be entirely unreachable (not just missing the model).
            # Yield a clean SSE error instead of crashing the stream, which
            # would otherwise produce an incomplete-chunked-encoding error.
            print(f"[Backend Error] Ollama show failed: {e}")
            yield f"data: {json.dumps({'content': '⚠️ **System Alert:** Ollama is not reachable. Ensure it is running.'})}\n\n"
            return

        # Qwen 3 (and other thinking-capable models) would otherwise spend
        # time on a hidden reasoning trace (or leak <think> tags into the
        # reply on some Ollama versions). The UI only renders `content`, so
        # turn thinking off for models that report the capability.
        chat_kwargs = {}
        if model_supports_thinking(payload.model):
            chat_kwargs["think"] = False

        try:
            stream = ollama.chat(model=payload.model, messages=safe_messages, stream=True, options=chat_options, **chat_kwargs)
            for chunk in stream:
                yield f"data: {json.dumps({'content': chunk['message']['content']})}\n\n"
        except Exception as e:
            print(f"[Backend Error] Ollama stream failed: {e}")
            error_msg = "⚠️ **System Alert:** The model failed to load. Ensure Ollama is running and you have sufficient VRAM."
            yield f"data: {json.dumps({'content': error_msg})}\n\n"
            
    return StreamingResponse(event_generator(), media_type="text/event-stream")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)