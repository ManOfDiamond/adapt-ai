"""Tests for scripts/benchmark_models.py using a fake Ollama client (no models or GPU needed)."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "benchmark_models.py"
spec = importlib.util.spec_from_file_location("benchmark_models", SCRIPT)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


class FakeClient:
    """Mimics the parts of ollama.Client the benchmark uses."""

    def __init__(self, thinking=False, size=100, size_vram=100):
        self.thinking = thinking
        self.size, self.size_vram = size, size_vram
        self.loaded = []
        self.chat_kwargs = []
        self.unloaded = []

    def show(self, model):
        return {"capabilities": ["completion", "thinking"] if self.thinking else ["completion"]}

    def ps(self):
        return {"models": [{"model": m, "size": self.size, "size_vram": self.size_vram} for m in self.loaded]}

    def generate(self, model, prompt, keep_alive=None):
        if keep_alive == 0:
            self.unloaded.append(model)
            self.loaded = [m for m in self.loaded if m != model]

    def chat(self, model, messages, stream=True, **kwargs):
        self.chat_kwargs.append(kwargs)
        self.loaded = [model]
        yield {"message": {"content": ""}, "done": False}
        yield {"message": {"content": "Hello"}, "done": False}
        yield {
            "message": {"content": " world"},
            "done": True,
            "eval_count": 50,
            "eval_duration": 2 * 10**9,  # 2 s -> 25 tokens/s
            "prompt_eval_count": 10,
            "prompt_eval_duration": 1 * 10**8,
            "load_duration": 3 * 10**9,
        }


def memory_reader(readings):
    """Return a read_memory_stats() that walks through the given VRAM/RAM readings."""
    it = iter(readings)
    last = {}

    def read():
        nonlocal last
        try:
            ram, vram = next(it)
            last = {"used_ram_gb": ram, "gpu_used_vram_gb": vram}
        except StopIteration:
            pass
        return last

    return read


class TestMetrics:
    def test_benchmark_model_records_ttft_rate_and_peaks(self):
        client = FakeClient()
        # baseline 8 GB RAM / 1 GB VRAM, then a peak of 9.5 / 4.0 while generating
        read = memory_reader([(8.0, 1.0), (9.5, 4.0), (9.0, 3.5)])
        result = bench.benchmark_model(client, "m", "hi", 1, read, lambda: 0.1)

        run = result["runs"][0]
        assert run["tokens_per_s"] == 25.0
        assert run["output_tokens"] == 50
        assert run["ttft_s"] is not None and run["ttft_s"] <= run["total_s"]
        assert run["ollama_load_s"] == 3.0
        assert run["model_peak_ram_gb"] == 1.5
        assert run["model_peak_vram_gb"] == 3.0
        assert run["processor"] == "100% GPU"
        assert result["summary"]["tokens_per_s"] == 25.0
        assert "m" in client.unloaded  # model unloaded afterwards

    def test_thinking_models_run_with_think_off(self):
        client = FakeClient(thinking=True)
        bench.benchmark_model(client, "q", "hi", 1, memory_reader([(1, 1)]), lambda: 0)
        assert client.chat_kwargs == [{"think": False}]

        plain = FakeClient(thinking=False)
        bench.benchmark_model(plain, "g", "hi", 1, memory_reader([(1, 1)]), lambda: 0)
        assert plain.chat_kwargs == [{}]

    def test_summary_uses_median(self):
        runs = [
            {"ttft_s": 1.0, "tokens_per_s": 10.0, "model_peak_ram_gb": 1.0, "model_peak_vram_gb": 2.0, "processor": "100% GPU"},
            {"ttft_s": 9.0, "tokens_per_s": 30.0, "model_peak_ram_gb": 1.0, "model_peak_vram_gb": 2.0, "processor": "100% GPU"},
            {"ttft_s": 2.0, "tokens_per_s": 20.0, "model_peak_ram_gb": 1.0, "model_peak_vram_gb": 2.0, "processor": "100% GPU"},
        ]
        summary = bench.summarize(runs)
        assert summary["ttft_s"] == 2.0
        assert summary["tokens_per_s"] == 20.0

    @pytest.mark.parametrize(
        "size,size_vram,expected",
        [(100, 100, "100% GPU"), (100, 0, "100% CPU"), (100, 70, "30%/70% CPU/GPU")],
    )
    def test_processor_split(self, size, size_vram, expected):
        client = FakeClient(size=size, size_vram=size_vram)
        client.loaded = ["m"]
        assert bench.processor_split(client, "m") == expected

    @pytest.mark.parametrize(
        "name,exe,expected",
        [
            ("ollama.exe", r"C:\Users\x\AppData\Local\Programs\Ollama\ollama.exe", True),
            ("llama-server.exe", r"C:\Users\x\AppData\Local\Programs\Ollama\lib\ollama\llama-server.exe", True),
            ("ollama_llama_server", "/usr/lib/ollama/runners/cuda/ollama_llama_server", True),
            ("python.exe", r"C:\Python313\python.exe", False),
            ("llama-server", "/opt/llama.cpp/llama-server", False),
        ],
    )
    def test_is_ollama_process(self, name, exe, expected):
        assert bench.is_ollama_process(name, exe) is expected


class TestOutput:
    REPORT = {
        "date": "2026-12-17T10:00:00+05:30",
        "machine": {"os": "Windows 11", "cpu": "Test CPU", "total_ram_gb": 16, "has_gpu": True, "gpu_total_vram_gb": 8.0},
        "ollama_version": "0.40.6",
        "prompt": "hi",
        "runs_per_model": 1,
        "results": [
            {"model": "a:1b", "summary": {"ttft_s": 1.234, "tokens_per_s": 50.0, "model_peak_ram_gb": 0.5, "model_peak_vram_gb": 1.25, "processor": "100% GPU"}},
            {"model": "b:2b", "error": "not downloaded, skipped"},
        ],
    }

    def test_markdown_table(self):
        md = bench.to_markdown(self.REPORT)
        assert "| Model | Processor | Time to first token | Tokens/sec | Peak RAM (model) | Peak VRAM (model) |" in md
        assert "| `a:1b` | 100% GPU | 1.23 s | 50.00 | 0.50 GB | 1.25 GB |" in md
        assert "Not measured: `b:2b` (not downloaded, skipped)." in md
        assert "| `b:2b`" not in md  # skipped models stay out of the table

    def test_report_is_json_serialisable(self):
        assert json.loads(json.dumps(self.REPORT)) == self.REPORT


class TestModelSelection:
    class FakeApp:
        AVAILABLE_MODELS = [{"id": "small", "min_gb": 1.0}, {"id": "big", "min_gb": 20.0}]

        @staticmethod
        def get_memory_stats():
            return {"has_gpu": True, "gpu_total_vram_gb": 6.0, "total_ram_gb": 16.0}

    def test_default_skips_models_that_do_not_fit(self):
        chosen, skipped = bench.pick_models(self.FakeApp, [], include_all=False)
        assert chosen == ["small"]
        assert skipped and skipped[0].startswith("big")

    def test_all_and_explicit_models(self):
        assert bench.pick_models(self.FakeApp, [], include_all=True)[0] == ["small", "big"]
        assert bench.pick_models(self.FakeApp, ["x:1b"], include_all=False)[0] == ["x:1b"]
