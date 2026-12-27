"""Hardware profiling: RAM and GPU stats, scoring, and the scan endpoints."""

import asyncio
import os
import platform
import subprocess

import psutil
from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from backend.errors import ApiError
from backend.models import AVAILABLE_MODELS, recommend_model_for_vram
from backend.sse import sse_error, sse_event

try:
    import GPUtil
except ImportError:
    GPUtil = None

router = APIRouter()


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


@router.get("/api/benchmark")
async def benchmark_hardware():
    try:
        return build_benchmark_result(await asyncio.to_thread(get_memory_stats))
    except Exception as e:
        print(f"[Backend Error] Hardware scan failed: {e}")
        raise ApiError(500, "Hardware scan failed.") from e


def describe_ram(stats) -> str:
    return f"{os.cpu_count() or 'Unknown'} CPU threads, {stats['total_ram_gb']} GB RAM"


def describe_gpu(stats) -> str:
    if stats["has_gpu"]:
        return f"{stats['gpu_total_vram_gb']} GB VRAM"
    return "No supported GPU found"


@router.get("/api/benchmark/stream")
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
            message = "Hardware scan failed."
            yield sse_error(message, type="error", step=step, message=message)
            return

        yield finished + sse_event({"type": "result", "data": result})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/metrics")
async def get_live_metrics():
    # In a thread: the page polls this, and it must not hold up open streams.
    try:
        return await asyncio.to_thread(get_memory_stats)
    except Exception as e:
        print(f"[Backend Error] Reading metrics failed: {e}")
        raise ApiError(500, "Could not read hardware metrics.") from e
