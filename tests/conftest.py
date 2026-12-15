"""Shared pytest fixtures and mock hardware builders for Adapt AI tests."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

os.environ["ADAPT_AI_DISABLE_STARTUP_SIDE_EFFECTS"] = "1"

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app as adapt_app  # noqa: E402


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
