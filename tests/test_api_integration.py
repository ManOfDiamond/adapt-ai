"""API integration tests for hardware, chat, model switching, and code execution."""

import asyncio
import json
import os
import platform
import subprocess
import threading

import ollama
import psutil
import pytest

import app as adapt_app
from tests.conftest import make_gpu, make_virtual_memory, patch_gputil, raiser


def parse_sse_events(response_text: str) -> list[dict]:
    events = []
    for line in response_text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


class TestHardwareEndpoints:
    def test_benchmark_low_ram_cpu_only(self, client, monkeypatch):
        monkeypatch.setattr(psutil, "virtual_memory", lambda: make_virtual_memory(2.0, 0.8))
        patch_gputil(monkeypatch, [])
        monkeypatch.setattr(
            subprocess,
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
        monkeypatch.setattr(psutil, "virtual_memory", lambda: make_virtual_memory(16.0, 11.0))
        patch_gputil(monkeypatch, [make_gpu(8192.0, 7168.0, 1024.0)])

        res = client.get("/api/benchmark")
        assert res.status_code == 200
        body = res.json()
        assert body["safe"] is True
        assert body["compatibility_score"] == 75
        assert body["memory"]["has_gpu"] is True
        assert body["recommendation"] == "qwen3:8b"

    def test_benchmark_failure_is_a_500(self, client, monkeypatch):
        monkeypatch.setattr(psutil, "virtual_memory", raiser(RuntimeError("probe failed")))

        res = client.get("/api/benchmark")
        assert res.status_code == 500
        assert res.json() == {"error": "Hardware scan failed.", "detail": None}

    def test_metrics_endpoint(self, client, monkeypatch):
        monkeypatch.setattr(platform, "system", lambda: "Linux")
        monkeypatch.setattr(psutil, "virtual_memory", lambda: make_virtual_memory(16.0, 10.0))
        patch_gputil(monkeypatch, [make_gpu(8192.0, 6656.0, 1536.0)])

        res = client.get("/api/metrics")
        assert res.status_code == 200
        assert res.json() == {
            "total_ram_gb": 16.0,
            "available_ram_gb": 10.0,
            "used_ram_gb": 6.0,
            "gpu_total_vram_gb": 8.0,
            "gpu_free_vram_gb": 6.5,
            "gpu_used_vram_gb": 1.5,
            "has_gpu": True,
        }

    def test_metrics_failure_is_a_500(self, client, monkeypatch):
        monkeypatch.setattr(psutil, "virtual_memory", raiser(RuntimeError("probe failed")))

        res = client.get("/api/metrics")
        assert res.status_code == 500
        assert res.json() == {"error": "Could not read hardware metrics.", "detail": None}

    def test_hardware_checks_do_not_block_the_server(self, monkeypatch):
        """Otherwise polling /api/metrics would hold up scan and chat streams."""
        release = threading.Event()

        def slow_check():
            assert release.wait(5), "the event loop was blocked"
            return make_virtual_memory(16.0, 8.0)

        monkeypatch.setattr(psutil, "virtual_memory", slow_check)

        async def run():
            checks = asyncio.gather(adapt_app.get_live_metrics(), adapt_app.benchmark_hardware())
            await asyncio.sleep(0.05)
            release.set()
            return await checks

        metrics, benchmark = asyncio.run(run())
        assert metrics["total_ram_gb"] == 16.0
        assert benchmark["safe"] is True


class TestBenchmarkStream:
    STEPS = ["system", "gpu", "score"]

    @staticmethod
    def use_cpu_only_hardware(monkeypatch):
        monkeypatch.setattr(psutil, "virtual_memory", lambda: make_virtual_memory(16.0, 8.0))
        patch_gputil(monkeypatch, [])
        monkeypatch.setattr(platform, "system", lambda: "Linux")
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda *args, **kwargs: (_ for _ in ()).throw(FileNotFoundError("no nvidia-smi")),
        )

    def test_steps_arrive_in_order_and_end_with_the_result(self, client, monkeypatch):
        self.use_cpu_only_hardware(monkeypatch)

        res = client.get("/api/benchmark/stream")
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("text/event-stream")
        *progress, last = parse_sse_events(res.text)
        assert [(e["type"], e["step"], e["status"]) for e in progress] == [
            ("progress", step, status) for step in self.STEPS for status in ("running", "done")
        ]
        assert all(e["message"] for e in progress)
        assert last["type"] == "result"
        assert last["data"] == client.get("/api/benchmark").json()

    def test_gpu_is_reported(self, client, monkeypatch):
        self.use_cpu_only_hardware(monkeypatch)
        patch_gputil(monkeypatch, [make_gpu(8192.0, 7168.0, 1024.0)])

        events = parse_sse_events(client.get("/api/benchmark/stream").text)
        assert events[3]["message"] == "8.0 GB VRAM"
        assert events[-1]["data"]["memory"]["has_gpu"] is True
        assert events[-1]["data"]["recommendation"] == "qwen3:8b"

    def test_failed_step_ends_the_stream_with_an_error(self, client, monkeypatch):
        self.use_cpu_only_hardware(monkeypatch)

        # The platform check is the first thing the GPU step does.
        monkeypatch.setattr(platform, "system", raiser(RuntimeError("secret driver detail")))
        res = client.get("/api/benchmark/stream")
        assert res.status_code == 200
        events = parse_sse_events(res.text)
        assert events[-1] == {
            "type": "error",
            "step": "gpu",
            "message": "Hardware scan failed.",
            "error": "Hardware scan failed.",
            "detail": None,
        }
        assert [e["type"] for e in events].count("error") == 1
        assert not any(e["type"] == "result" for e in events)
        assert "secret driver detail" not in res.text

    def test_progress_is_sent_while_a_step_is_still_running(self, monkeypatch):
        self.use_cpu_only_hardware(monkeypatch)
        release = threading.Event()

        def slow_gpu_check():
            assert release.wait(5), "the event loop was blocked"
            return "Linux"

        monkeypatch.setattr(platform, "system", slow_gpu_check)

        async def scan():
            chunks = (await adapt_app.benchmark_hardware_stream()).body_iterator
            await anext(chunks)
            # One chunk, so a browser cannot show the first without the second.
            before = parse_sse_events(await anext(chunks))
            following = asyncio.create_task(anext(chunks))
            await asyncio.sleep(0.05)
            still_running = not following.done()
            release.set()  # only reachable if the check did not block the loop
            return before, still_running, parse_sse_events(await following)[0]

        before, still_running, following = asyncio.run(scan())
        assert [(e["step"], e["status"]) for e in before] == [("system", "done"), ("gpu", "running")]
        assert still_running
        assert (following["step"], following["status"]) == ("gpu", "done")


class TestChatEndpoints:
    def test_chat_streaming_and_model_switching(self, client, monkeypatch):
        seen_calls = []

        def fake_show(model_name):
            return {"model": model_name}

        def fake_chat(model, messages, stream=True, options=None):
            seen_calls.append({"model": model, "messages": messages, "stream": stream, "options": options})
            yield {"message": {"content": f"[{model}] "}}
            yield {"message": {"content": "hello"}}

        monkeypatch.setattr(ollama, "show", fake_show)
        monkeypatch.setattr(ollama, "chat", fake_chat)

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

        monkeypatch.setattr(ollama, "show", fake_show)
        monkeypatch.setattr(ollama, "pull", fake_pull)
        monkeypatch.setattr(ollama, "chat", fake_chat)

        res = client.post(
            "/api/chat",
            json={"model": "phi3:mini", "messages": [{"role": "user", "content": "test"}]},
        )
        assert res.status_code == 200
        events = parse_sse_events(res.text)
        assert pulled == ["phi3:mini"]
        assert any("Downloading `phi3:mini`" in e["content"] for e in events)
        assert events[-1]["content"] == "ready"

    def test_chat_reports_overall_download_progress(self, client, monkeypatch):
        def fake_show(model_name):
            raise ollama.ResponseError("model not found")

        def fake_pull(model_name, stream=True):
            yield {"status": "pulling manifest"}
            yield {"status": "pulling a", "digest": "a", "total": 900}
            yield {"status": "pulling a", "digest": "a", "total": 900, "completed": 450}
            yield {"status": "pulling a", "digest": "a", "total": 900, "completed": 451}
            yield {"status": "pulling a", "digest": "a", "total": 900, "completed": 900}
            # A small later layer must not move the bar backwards.
            yield {"status": "pulling b", "digest": "b", "total": 100, "completed": 0}
            yield {"status": "pulling b", "digest": "b", "total": 100, "completed": 100}
            yield {"status": "success"}

        monkeypatch.setattr(ollama, "show", fake_show)
        monkeypatch.setattr(ollama, "pull", fake_pull)
        monkeypatch.setattr(ollama, "chat", lambda **kwargs: iter([{"message": {"content": "ready"}}]))

        res = client.post(
            "/api/chat",
            json={"model": "phi3:mini", "messages": [{"role": "user", "content": "test"}]},
        )
        events = parse_sse_events(res.text)
        downloads = [e["download"] for e in events if "download" in e]
        assert [d["percent"] for d in downloads] == [0, 50, 100]
        assert events[-1] == {"content": "ready"}

    def test_server_responds_during_a_download(self, monkeypatch):
        release = threading.Event()

        def fake_show(model_name):
            raise ollama.ResponseError("model not found")

        def slow_pull(model_name, stream=True):
            assert release.wait(5), "the event loop was blocked"
            yield {"status": "success"}

        monkeypatch.setattr(ollama, "show", fake_show)
        monkeypatch.setattr(ollama, "pull", slow_pull)
        monkeypatch.setattr(ollama, "chat", lambda **kwargs: iter([{"message": {"content": "ready"}}]))
        payload = adapt_app.ChatPayload(model="phi3:mini", messages=[{"role": "user", "content": "hi"}])

        async def chat():
            events = (await adapt_app.chat_stream(payload)).body_iterator
            await anext(events)  # the "Downloading" message
            await anext(events)  # 0%
            rest = asyncio.create_task(anext(events))
            await asyncio.sleep(0.05)
            release.set()  # only reachable if the download did not block the loop
            await rest
            return [event async for event in events]

        assert parse_sse_events("".join(asyncio.run(chat())))[-1] == {"content": "ready"}

    def test_chat_pull_failure_yields_warning(self, client, monkeypatch):
        monkeypatch.setattr(
            ollama,
            "show",
            lambda _: (_ for _ in ()).throw(ollama.ResponseError("not found")),
        )
        monkeypatch.setattr(
            ollama,
            "pull",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("network down")),
        )

        res = client.post(
            "/api/chat",
            json={"model": "llama3.2:1b", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert res.status_code == 200
        events = parse_sse_events(res.text)
        assert "Model download failed" in events[-1]["content"]
        assert (events[-1]["error"], events[-1]["detail"]) == ("Model download failed.", None)
        assert "network down" not in res.text

    def test_chat_disables_thinking_only_for_thinking_models(self, client, monkeypatch):
        capabilities = {"qwen3:4b": ["completion", "thinking"], "gemma3:4b": ["completion", "vision"]}
        seen_kwargs = {}

        def fake_chat(model, messages, stream=True, options=None, **kwargs):
            seen_kwargs[model] = kwargs
            yield {"message": {"content": "ok"}}

        monkeypatch.setattr(ollama, "show", lambda name: {"capabilities": capabilities[name]})
        monkeypatch.setattr(ollama, "chat", fake_chat)

        for model_id in capabilities:
            res = client.post("/api/chat", json={"model": model_id, "messages": [{"role": "user", "content": "hi"}]})
            assert res.status_code == 200

        assert seen_kwargs["qwen3:4b"] == {"think": False}
        assert seen_kwargs["gemma3:4b"] == {}

    def test_chat_stream_error_yields_system_alert(self, client, monkeypatch):
        monkeypatch.setattr(ollama, "show", lambda _: {"ok": True})
        monkeypatch.setattr(
            ollama,
            "chat",
            lambda **kwargs: (_ for _ in ()).throw(RuntimeError("OOM")),
        )

        res = client.post(
            "/api/chat",
            json={"model": "mistral:7b", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert res.status_code == 200
        events = parse_sse_events(res.text)
        assert "System Alert" in events[-1]["content"]
        assert (events[-1]["error"], events[-1]["detail"]) == ("The model failed to load.", None)
        assert "OOM" not in res.text

    @pytest.mark.parametrize("env_host,shown", [(None, "127.0.0.1:11434"), ("10.0.0.5:9999", "10.0.0.5:9999")])
    def test_chat_unreachable_ollama_is_a_503(self, client, monkeypatch, env_host, shown):
        monkeypatch.delenv("OLLAMA_HOST", raising=False)
        if env_host:
            monkeypatch.setenv("OLLAMA_HOST", env_host)
        monkeypatch.setattr(ollama, "show", raiser(ConnectionError("refused")))

        res = client.post("/api/chat", json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        assert res.status_code == 503
        assert res.json() == {"error": f"Ollama is not running at {shown}.", "detail": None}

    def test_unexpected_errors_are_a_500_without_internals(self, error_client, monkeypatch):
        monkeypatch.setattr(ollama, "show", raiser(RuntimeError("secret internals")))

        res = error_client.post("/api/chat", json={"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        assert res.status_code == 500
        assert res.json() == {"error": "Internal server error.", "detail": None}

    def test_chat_forwards_only_num_ctx(self, client, monkeypatch):
        seen = []

        def fake_chat(**kwargs):
            seen.append(kwargs["options"])
            yield {"message": {"content": "ok"}}

        monkeypatch.setattr(ollama, "show", lambda _: {})
        monkeypatch.setattr(ollama, "chat", fake_chat)
        base = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
        for options in ({"num_ctx": 2048, "temperature": 1}, {"num_ctx": None}, None):
            assert client.post("/api/chat", json={**base, "options": options}).status_code == 200
        assert seen == [{"num_ctx": 2048}, {}, {}]

    def test_chat_sends_a_compressed_history(self, client, monkeypatch):
        seen = []

        def fake_chat(**kwargs):
            seen.append(kwargs["messages"])
            yield {"message": {"content": "ok"}}

        monkeypatch.setattr(ollama, "show", lambda _: {})
        monkeypatch.setattr(ollama, "chat", fake_chat)
        messages = [{"role": "user", "content": f"{i} " + "word " * 600} for i in range(6)]
        assert client.post("/api/chat", json={"model": "m", "messages": messages}).status_code == 200
        assert seen == [[messages[0], {"role": "user", "content": "[Context compressed.]"}, *messages[-4:]]]

    @pytest.mark.parametrize("message,detail", [
        ("not-a-dict", "messages[1] must be an object"),
        ({"role": "user", "content": None}, "messages[1].content must be a string"),
        ({"role": "user", "content": ["parts"]}, "messages[1].content must be a string"),
    ])
    def test_chat_malformed_messages_are_a_400(self, client, message, detail):
        messages = [{"role": "user", "content": "fine"}, message]
        res = client.post("/api/chat", json={"model": "m", "messages": messages})
        assert res.status_code == 400
        assert res.json() == {"error": "Invalid message.", "detail": detail}

    @pytest.mark.parametrize("model", ["", "  "])
    def test_chat_blank_model_is_a_400(self, client, model):
        res = client.post("/api/chat", json={"model": model, "messages": []})
        assert res.status_code == 400
        assert res.json() == {"error": "No model selected.", "detail": None}

    def test_messages_that_worked_before_are_still_accepted(self, client, monkeypatch):
        monkeypatch.setattr(ollama, "show", lambda _: {})
        monkeypatch.setattr(ollama, "chat", lambda **kwargs: iter([{"message": {"content": "ok"}}]))
        for messages in ([], [{"role": "user"}], [{"content": ""}], [{"role": "x", "content": "hi", "extra": 1}]):
            assert client.post("/api/chat", json={"model": "m", "messages": messages}).status_code == 200

    def test_validation_errors_do_not_echo_the_input(self, client):
        res = client.post("/api/chat", json={"messages": [{"role": "user", "content": "private text"}]})
        assert res.status_code == 400
        assert res.json() == {
            "error": "Invalid request.",
            "detail": [{"loc": ["body", "model"], "msg": "Field required", "type": "missing"}],
        }

    def test_chat_invalid_payloads_return_400(self, client):
        assert client.post("/api/chat", json={"messages": []}).status_code == 400
        assert client.post("/api/chat", json={"model": "qwen2.5:0.5b"}).status_code == 400
        assert client.post("/api/chat", json={"model": "qwen2.5:0.5b", "messages": "not-a-list"}).status_code == 400
        assert client.post("/api/chat", content="not-json", headers={"Content-Type": "application/json"}).status_code == 400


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
        real_run = subprocess.run
        requested = []

        def run_with_short_timeout(*args, **kwargs):
            requested.append(kwargs["timeout"])
            return real_run(*args, **{**kwargs, "timeout": 0.5})

        monkeypatch.setattr(subprocess, "run", run_with_short_timeout)
        res = client.post("/api/execute", json={"code": "import time; time.sleep(3)"})
        assert res.status_code == 200
        body = res.json()
        assert body["success"] is False
        assert requested == [adapt_app.EXEC_TIMEOUT_SECONDS]
        assert body["output"] == f"Runtime Error: execution timed out after {adapt_app.EXEC_TIMEOUT_SECONDS} seconds."

    @pytest.mark.parametrize("code", ["\0", "#" + "x" * 3_000_000])
    def test_execute_code_that_cannot_be_launched_is_a_failed_run(self, client, code):
        res = client.post("/api/execute", json={"code": code})
        assert res.status_code == 200
        assert res.json()["success"] is False
        assert res.json()["output"].startswith("Runtime Error: ")

    def test_execute_internal_failure_is_a_500(self, client, monkeypatch):
        monkeypatch.setattr(subprocess, "run", raiser(OSError("cannot spawn")))
        res = client.post("/api/execute", json={"code": "print(1)"})
        assert res.status_code == 500
        assert res.json() == {"error": "Could not start the Python runner.", "detail": None}

    def test_execute_invalid_payload_returns_400(self, client):
        assert client.post("/api/execute", json={}).status_code == 400
        assert client.post("/api/execute", json={"code": 123}).status_code == 400


class TestAppShell:
    def test_frontend_files_are_served(self, client):
        index = client.get("/")
        assert index.status_code == 200
        assert index.headers["content-type"].startswith("text/html")
        assert index.content == adapt_app.INDEX_HTML_PATH.read_bytes()
        assert client.get("/js/api.js").status_code == 200
        assert client.get("/css/style.css").status_code == 200

    def test_unknown_paths_and_methods(self, client):
        for path in ("/api/nope", "/js/nope.js"):
            res = client.get(path)
            assert (res.status_code, res.json()) == (404, {"error": "Not Found", "detail": None})
        res = client.get("/api/chat")
        assert (res.status_code, res.json()) == (405, {"error": "Method Not Allowed", "detail": None})
        assert res.headers["allow"] == "POST"

    def test_api_routes(self, client):
        paths = client.get("/openapi.json").json()["paths"]
        assert {path: sorted(methods) for path, methods in paths.items()} == {
            "/api/benchmark": ["get"],
            "/api/benchmark/stream": ["get"],
            "/api/metrics": ["get"],
            "/api/execute": ["post"],
            "/api/chat": ["post"],
        }

    def test_cors_allows_only_local_origins(self, client):
        for origin in ("http://localhost:8000", "http://127.0.0.1:8000", "null"):
            res = client.get("/", headers={"Origin": origin})
            assert res.headers["access-control-allow-origin"] == origin
        res = client.get("/", headers={"Origin": "http://evil.example"})
        assert "access-control-allow-origin" not in res.headers
