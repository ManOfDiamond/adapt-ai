"""Shared pytest fixtures and mock hardware builders for Adapt AI tests."""

import os
import subprocess
import socket
import sys
import webbrowser
from pathlib import Path
from types import SimpleNamespace

import ollama
import psutil
import pytest
from fastapi.testclient import TestClient

os.environ["ADAPT_AI_DISABLE_STARTUP_SIDE_EFFECTS"] = "1"

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app as adapt_app  # noqa: E402


def raiser(error: Exception):
    """Build a function that raises `error` however it is called."""
    def fail(*args, **kwargs):
        raise error
    return fail


def patch_gputil(monkeypatch, gpus):
    """Make the app's GPUtil report `gpus`, or be missing if `gpus` is None.

    Set on each app module that uses GPUtil, whether or not the host can import
    the real one (it needs `distutils`, which Python 3.12 removed).
    """
    fake = None if gpus is None else SimpleNamespace(getGPUs=lambda: gpus)
    modules = [sys.modules.get(name) for name in ("app", "backend.scanner", "backend.models")]
    patched = [module for module in modules if hasattr(module, "GPUtil")]
    assert patched, "no app module uses GPUtil: update the list above"
    for module in patched:
        monkeypatch.setattr(module, "GPUtil", fake)


class GuardedPopen(subprocess.Popen):
    """Real subprocesses, except Ollama (never allowed) and nvidia-smi (absent)."""

    def __init__(self, args, *rest, **kwargs):
        program = args if isinstance(args, str) else str(args[0])
        if "ollama" in program.lower():
            raise AssertionError(f"a test tried to start a real process: {args}")
        if "nvidia-smi" in program:
            raise FileNotFoundError("nvidia-smi is not available in tests")
        super().__init__(args, *rest, **kwargs)


@pytest.fixture(autouse=True)
def no_real_ollama(monkeypatch):
    """Fail any test that would start, stop or contact a real Ollama.

    Tests replace the libraries' own functions, not names inside the app, so
    they do not depend on which module the application code lives in. GPUtil is
    the exception, because it may be missing: see patch_gputil. The host's GPU
    and CUDA_VISIBLE_DEVICES are hidden too.
    """
    patch_gputil(monkeypatch, [])
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)
    monkeypatch.setattr(psutil, "process_iter", raiser(AssertionError("a test looked for real processes to stop")))
    monkeypatch.setattr(socket, "create_connection", raiser(AssertionError("a test opened a real connection")))
    monkeypatch.setattr(webbrowser, "open", raiser(AssertionError("a test opened a real browser")))
    for name in ("show", "pull", "chat"):
        monkeypatch.setattr(ollama, name, raiser(AssertionError(f"a test called the real ollama.{name}")))


def make_virtual_memory(total_gb: float, available_gb: float) -> SimpleNamespace:
    """Build a psutil.virtual_memory()-like object from GB values."""
    gb = 1024 ** 3
    return SimpleNamespace(
        total=int(total_gb * gb),
        available=int(available_gb * gb),
    )


def make_gpu(memory_total_mb: float, memory_free_mb: float, memory_used_mb: float, gpu_id: int = 0, uuid: str = "GPU-0000") -> SimpleNamespace:
    """Build a GPUtil GPU-like object from MB values."""
    return SimpleNamespace(
        id=gpu_id,
        uuid=uuid,
        memoryTotal=memory_total_mb,
        memoryFree=memory_free_mb,
        memoryUsed=memory_used_mb,
    )


@pytest.fixture
def client():
    """FastAPI TestClient with startup/shutdown side effects disabled."""
    with TestClient(adapt_app.app) as test_client:
        yield test_client


@pytest.fixture
def error_client():
    """Like `client`, but returns the 500 response instead of raising."""
    with TestClient(adapt_app.app, raise_server_exceptions=False) as test_client:
        yield test_client
