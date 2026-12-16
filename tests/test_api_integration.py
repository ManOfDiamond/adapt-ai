"""API integration tests for hardware, chat, model switching, and code execution."""

import json
import os
from types import SimpleNamespace

import ollama

import app as adapt_app
from tests.conftest import make_gpu, make_virtual_memory


def parse_sse_events(response_text: str) -> list[dict]:
    events = []
    for line in response_text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


class TestHardwareEndpoints:
    def test_benchmark_low_ram_cpu_only(self, client, monkeypatch):
        monkeypatch.setattr(adapt_app.psutil, "virtual_memory", lambda: make_virtual_memory(2.0, 0.8))
        monkeypatch.setattr(adapt_app, "GPUtil", SimpleNamespace(getGPUs=lambda: []))
        monkeypatch.setattr(
            adapt_app.subprocess,
            "run",
            lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError("no nvidia-smi")),
        )

        res = client.get("/api/benchmark")
        assert res.status_code == 200
        body = res.json()
        assert body["safe"] is True
        assert body["compatibility_score"] == 5
        assert body["memory"]["has_gpu"] is False
        assert body["recommendation"] == "qwen3:0.6b"
        assert body["catalog"] == adapt_app.AVAILABLE_MODELS

    def test_benchmark_gpu_equipped(self, client, monkeypatch):
        monkeypatch.setattr(adapt_app.psutil, "virtual_memory", lambda: make_virtual_memory(16.0, 11.0))
        monkeypatch.setattr(
            adapt_app,
            "GPUtil",
            SimpleNamespace(getGPUs=lambda: [make_gpu(8192.0, 7168.0, 1024.0)]),
        )

        res = client.get("/api/benchmark")
        assert res.status_code == 200
        body = res.json()
        assert body["safe"] is True
        assert body["compatibility_score"] == 75
        assert body["memory"]["has_gpu"] is True
        assert body["recommendation"] == "qwen3:8b"

    def test_benchmark_error_fallback(self, client, monkeypatch):
        monkeypatch.setattr(
            adapt_app,
            "get_memory_stats",
            lambda: (_ for _ in ()).throw(RuntimeError("probe failed")),
        )

        res = client.get("/api/benchmark")
        assert res.status_code == 200
        assert res.json() == {"safe": False, "reason": "Ollama not running."}

    def test_metrics_endpoint(self, client, monkeypatch):
        expected = {
            "total_ram_gb": 16.0,
            "available_ram_gb": 10.0,
            "used_ram_gb": 6.0,
            "gpu_total_vram_gb": 8.0,
            "gpu_free_vram_gb": 6.5,
            "gpu_used_vram_gb": 1.5,
            "has_gpu": True,
        }
        monkeypatch.setattr(adapt_app, "get_memory_stats", lambda: expected)

        res = client.get("/api/metrics")
        assert res.status_code == 200
        assert res.json() == expected


class TestChatEndpoints:
    def test_chat_streaming_and_model_switching(self, client, monkeypatch):
        seen_calls = []

        def fake_show(model_name):
            return {"model": model_name}

        def fake_chat(model, messages, stream=True, options=None):
            seen_calls.append({"model": model, "messages": messages, "stream": stream, "options": options})
            yield {"message": {"content": f"[{model}] "}}
            yield {"message": {"content": "hello"}}

        monkeypatch.setattr(adapt_app.ollama, "show", fake_show)
        monkeypatch.setattr(adapt_app.ollama, "chat", fake_chat)

        for model_id in ("qwen2.5:0.5b", "mistral:7b"):
            res = client.post(
                "/api/chat",
                json={
                    "model": model_id,
                    "messages": [{"role": "user", "content": "hi"}],
                    "options": {"num_ctx": 4096},
                },
            )
            assert res.status_code == 200
            events = parse_sse_events(res.text)
            assert "".join(e["content"] for e in events) == f"[{model_id}] hello"

        assert [c["model"] for c in seen_calls] == ["qwen2.5:0.5b", "mistral:7b"]
        assert all(c["options"] == {"num_ctx": 4096} for c in seen_calls)

    def test_chat_pulls_missing_model_then_streams(self, client, monkeypatch):
        pulled = []

        def fake_show(model_name):
            raise ollama.ResponseError("model not found")

        def fake_pull(model_name, stream=True):
            pulled.append(model_name)
            yield {"status": "downloading", "completed": 50, "total": 100}
            yield {"status": "success", "completed": 100, "total": 100}

        def fake_chat(model, messages, stream=True, options=None):
            yield {"message": {"content": "ready"}}

        monkeypatch.setattr(adapt_app.ollama, "show", fake_show)
        monkeypatch.setattr(adapt_app.ollama, "pull", fake_pull)
        monkeypatch.setattr(adapt_app.ollama, "chat", fake_chat)

        res = client.post(
            "/api/chat",
            json={"model": "phi3:mini", "messages": [{"role": "user", "content": "test"}]},
        )
        assert res.status_code == 200
        events = parse_sse_events(res.text)
        assert pulled == ["phi3:mini"]
        assert any("Downloading `phi3:mini`" in e["content"] for e in events)
        assert events[-1]["content"] == "ready"

    def test_chat_pull_failure_yields_warning(self, client, monkeypatch):
        monkeypatch.setattr(
            adapt_app.ollama,
            "show",
            lambda _: (_ for _ in ()).throw(ollama.ResponseError("not found")),
        )
        monkeypatch.setattr(
            adapt_app.ollama,
            "pull",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("network down")),
        )

        res = client.post(
            "/api/chat",
            json={"model": "llama3.2:1b", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert res.status_code == 200
        events = parse_sse_events(res.text)
        assert any("Model download failed" in e["content"] for e in events)

    def test_chat_disables_thinking_only_for_thinking_models(self, client, monkeypatch):
        capabilities = {"qwen3:4b": ["completion", "thinking"], "gemma3:4b": ["completion", "vision"]}
        seen_kwargs = {}

        def fake_chat(model, messages, stream=True, options=None, **kwargs):
            seen_kwargs[model] = kwargs
            yield {"message": {"content": "ok"}}

        monkeypatch.setattr(adapt_app.ollama, "show", lambda name: {"capabilities": capabilities[name]})
        monkeypatch.setattr(adapt_app.ollama, "chat", fake_chat)

        for model_id in capabilities:
            res = client.post("/api/chat", json={"model": model_id, "messages": [{"role": "user", "content": "hi"}]})
            assert res.status_code == 200

        assert seen_kwargs["qwen3:4b"] == {"think": False}
        assert seen_kwargs["gemma3:4b"] == {}

    def test_chat_stream_error_yields_system_alert(self, client, monkeypatch):
        monkeypatch.setattr(adapt_app.ollama, "show", lambda _: {"ok": True})
        monkeypatch.setattr(
            adapt_app.ollama,
            "chat",
            lambda **kwargs: (_ for _ in ()).throw(RuntimeError("OOM")),
        )

        res = client.post(
            "/api/chat",
            json={"model": "mistral:7b", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert res.status_code == 200
        events = parse_sse_events(res.text)
        assert any("System Alert" in e["content"] for e in events)

    def test_chat_invalid_payloads_return_422(self, client):
        assert client.post("/api/chat", json={"messages": []}).status_code == 422
        assert client.post("/api/chat", json={"model": "qwen2.5:0.5b"}).status_code == 422
        assert client.post("/api/chat", json={"model": "qwen2.5:0.5b", "messages": "not-a-list"}).status_code == 422
        assert client.post("/api/chat", content="not-json", headers={"Content-Type": "application/json"}).status_code == 422


class TestExecuteEndpoint:
    def test_execute_valid_python(self, client):
        res = client.post("/api/execute", json={"code": "print(2 + 3)"})
        assert res.status_code == 200
        body = res.json()
        assert body["success"] is True
        assert body["output"].strip() == "5"

    def test_execute_no_output_marker(self, client):
        res = client.post("/api/execute", json={"code": "x = 42"})
        assert res.status_code == 200
        assert res.json() == {
            "success": True,
            "output": "[Execution Successful: No terminal output returned.]",
        }

    def test_execute_runtime_and_syntax_errors(self, client):
        runtime_res = client.post("/api/execute", json={"code": "1 / 0"})
        assert runtime_res.status_code == 200
        assert runtime_res.json()["success"] is False
        assert "ZeroDivisionError" in runtime_res.json()["output"]

        syntax_res = client.post("/api/execute", json={"code": "def broken(:"})
        assert syntax_res.status_code == 200
        assert syntax_res.json()["success"] is False
        assert "SyntaxError" in syntax_res.json()["output"]

    def test_execute_blocks_restricted_builtins(self, client):
        for snippet in ("open('x.txt', 'w')", "input('?')", "exit()", "quit()"):
            res = client.post("/api/execute", json={"code": snippet})
            assert res.status_code == 200
            assert res.json()["success"] is False

    def test_execute_uses_isolated_temp_cwd(self, client):
        res = client.post("/api/execute", json={"code": "import os; print(os.getcwd())"})
        assert res.status_code == 200
        body = res.json()
        assert body["success"] is True
        exec_cwd = body["output"].strip()
        assert exec_cwd != os.getcwd()
        assert "adapt_ai_exec_" in exec_cwd
        assert not os.path.exists(exec_cwd)

    def test_execute_truncates_large_output(self, client):
        res = client.post("/api/execute", json={"code": "print('A' * 30000)"})
        assert res.status_code == 200
        body = res.json()
        assert body["success"] is True
        assert "[output truncated]" in body["output"]
        assert len(body["output"].encode("utf-8")) <= adapt_app.MAX_EXEC_OUTPUT_BYTES + 64

    def test_execute_timeout_handling(self, client, monkeypatch):
        monkeypatch.setattr(adapt_app, "EXEC_TIMEOUT_SECONDS", 1)
        res = client.post("/api/execute", json={"code": "import time; time.sleep(3)"})
        assert res.status_code == 200
        body = res.json()
        assert body["success"] is False
        assert "timed out after 1 seconds" in body["output"]

    def test_execute_invalid_payload_returns_422(self, client):
        assert client.post("/api/execute", json={}).status_code == 422
        assert client.post("/api/execute", json={"code": 123}).status_code == 422
