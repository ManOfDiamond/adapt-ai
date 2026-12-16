"""Unit tests for hardware scanning, compatibility scoring, and model selection."""

import subprocess
from types import SimpleNamespace

import pytest

import app as adapt_app
from tests.conftest import make_gpu, make_virtual_memory


class TestGetMemoryStats:
    def test_low_ram_cpu_only(self, monkeypatch):
        monkeypatch.setattr(adapt_app.psutil, "virtual_memory", lambda: make_virtual_memory(4.0, 1.5))
        monkeypatch.setattr(adapt_app, "GPUtil", SimpleNamespace(getGPUs=lambda: []))
        monkeypatch.setattr(
            adapt_app.subprocess,
            "run",
            lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError("nvidia-smi missing")),
        )

        stats = adapt_app.get_memory_stats()

        assert stats["total_ram_gb"] == 4.0
        assert stats["available_ram_gb"] == 1.5
        assert stats["used_ram_gb"] == 2.5
        assert stats["has_gpu"] is False
        assert stats["gpu_total_vram_gb"] == 0.0

    def test_gpu_equipped_via_gputil(self, monkeypatch):
        monkeypatch.setattr(adapt_app.psutil, "virtual_memory", lambda: make_virtual_memory(16.0, 10.0))
        monkeypatch.setattr(
            adapt_app,
            "GPUtil",
            SimpleNamespace(getGPUs=lambda: [make_gpu(8192.0, 6144.0, 2048.0)]),
        )

        stats = adapt_app.get_memory_stats()

        assert stats["has_gpu"] is True
        assert stats["gpu_total_vram_gb"] == 8.0
        assert stats["gpu_free_vram_gb"] == 6.0
        assert stats["gpu_used_vram_gb"] == 2.0

    def test_gpu_fallback_via_nvidia_smi(self, monkeypatch):
        monkeypatch.setattr(adapt_app.psutil, "virtual_memory", lambda: make_virtual_memory(32.0, 20.0))
        monkeypatch.setattr(adapt_app, "GPUtil", None)
        monkeypatch.setattr(
            adapt_app.subprocess,
            "run",
            lambda *args, **kwargs: subprocess.CompletedProcess(
                args=args,
                returncode=0,
                stdout="12288, 10240, 2048\n",
                stderr="",
            ),
        )

        stats = adapt_app.get_memory_stats()

        assert stats["has_gpu"] is True
        assert stats["gpu_total_vram_gb"] == 12.0
        assert stats["gpu_free_vram_gb"] == 10.0
        assert stats["gpu_used_vram_gb"] == 2.0


class TestCompatibilityScore:
    @pytest.mark.parametrize(
        "stats,expected_score",
        [
            ({"total_ram_gb": 4.0, "has_gpu": False, "gpu_total_vram_gb": 0.0}, 5),
            ({"total_ram_gb": 8.0, "has_gpu": False, "gpu_total_vram_gb": 0.0}, 5),
            ({"total_ram_gb": 16.0, "has_gpu": False, "gpu_total_vram_gb": 0.0}, 20),
            ({"total_ram_gb": 32.0, "has_gpu": False, "gpu_total_vram_gb": 0.0}, 30),
            ({"total_ram_gb": 8.0, "has_gpu": True, "gpu_total_vram_gb": 2.0}, 30),
            ({"total_ram_gb": 16.0, "has_gpu": True, "gpu_total_vram_gb": 4.0}, 60),
            ({"total_ram_gb": 16.0, "has_gpu": True, "gpu_total_vram_gb": 8.0}, 75),
            ({"total_ram_gb": 32.0, "has_gpu": True, "gpu_total_vram_gb": 12.0}, 100),
        ],
    )
    def test_score_tiers(self, stats, expected_score):
        assert adapt_app.calculate_compatibility_score(stats) == expected_score


class TestModelRecommendation:
    @pytest.mark.parametrize(
        "vram_gb,expected_model",
        [
            (-1.0, "qwen3:0.6b"),
            (0.5, "qwen3:0.6b"),
            (1.5, "gemma3:1b"),
            (2.5, "qwen3:1.7b"),
            (3.5, "qwen3:4b"),
            (4.5, "gemma3:4b"),
            (6.0, "gemma3:4b"),
            (6.5, "qwen3:8b"),
            (8.0, "qwen3:8b"),
            (10.0, "gemma3:12b"),
            (12.0, "qwen3:14b"),
            (20.0, "gemma3:27b"),
            (24.0, "qwen3:30b"),
        ],
    )
    def test_vram_recommendation_bands(self, vram_gb, expected_model):
        assert adapt_app.recommend_model_for_vram(vram_gb) == expected_model

    def test_every_band_points_at_a_catalog_model(self):
        catalog_ids = {m["id"] for m in adapt_app.AVAILABLE_MODELS}
        for band in adapt_app.VRAM_RECOMMENDATION_BANDS:
            assert band["model_id"] in catalog_ids


class TestContextCompression:
    def test_short_conversation_unchanged(self):
        msgs = [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello!"},
        ]
        assert adapt_app.compress_context_safeguard(msgs) == msgs

    def test_long_conversation_compressed(self):
        long_text = "word " * 600
        msgs = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": long_text},
            {"role": "assistant", "content": long_text},
            {"role": "user", "content": long_text},
            {"role": "assistant", "content": long_text},
            {"role": "user", "content": "latest question"},
        ]

        compressed = adapt_app.compress_context_safeguard(msgs)

        assert len(compressed) == 6
        assert compressed[0] == msgs[0]
        assert compressed[1] == {"role": "user", "content": "[Context compressed.]"}
        assert compressed[2:] == msgs[-4:]

    def test_image_penalty_triggers_compression(self):
        msgs = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "first", "images": ["img1"]},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "second", "images": ["img2"]},
            {"role": "assistant", "content": "done"},
            {"role": "user", "content": "third"},
        ]

        compressed = adapt_app.compress_context_safeguard(msgs)
        assert compressed[1] == {"role": "user", "content": "[Context compressed.]"}
