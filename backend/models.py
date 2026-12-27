"""Model catalog and selection, and the local Ollama process that serves it."""

import asyncio
import os
import platform
import socket
import subprocess
import time
from typing import Optional

import ollama
import psutil

try:
    import GPUtil
except ImportError:
    GPUtil = None

OLLAMA_HOST = "127.0.0.1"
OLLAMA_PORT = 11434

# Reassigned by the functions below. Use those functions from other modules:
# `from backend.models import _ollama_process` would copy a stale value.
_ollama_process: subprocess.Popen | None = None
_ollama_started_by_app = False


def is_ollama_running() -> bool:
    try:
        with socket.create_connection((OLLAMA_HOST, OLLAMA_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def ollama_address() -> str:
    """Where the ollama client connects: it honours OLLAMA_HOST too."""
    return os.environ.get("OLLAMA_HOST") or f"{OLLAMA_HOST}:{OLLAMA_PORT}"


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
