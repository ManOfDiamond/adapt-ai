"""Startup and shutdown behaviour, with every Ollama process faked."""

import os
import socket
import subprocess
import webbrowser
from types import SimpleNamespace

import psutil
import pytest
from fastapi.testclient import TestClient

import app as adapt_app
from tests.conftest import make_gpu, patch_gputil, raiser


class FakeOllama:
    """Stands in for the operating system: processes, port 11434 and Popen."""

    def __init__(self):
        self.running = False
        self.events = []
        self.launch = None
        self.processes = []

    def add_process(self, pid, name, cmdline=()):
        def terminate():
            self.events.append(f"terminate {pid}")
            self.running = False

        self.processes.append(SimpleNamespace(
            info={"pid": pid, "name": name, "cmdline": list(cmdline)},
            terminate=terminate,
            wait=lambda timeout: None,
        ))

    def connect(self, address, timeout=None):
        assert address == ("127.0.0.1", 11434)
        if not self.running:
            raise ConnectionRefusedError
        return socket.socket()  # never connected; only used as a context manager

    def popen(self, args, **kwargs):
        assert args == ["ollama", "serve"]
        self.events.append("start")
        self.launch = kwargs
        self.running = True

        def terminate():
            self.events.append("terminate own")
            self.running = False

        return SimpleNamespace(poll=lambda: None, terminate=terminate, wait=lambda timeout: 0)


@pytest.fixture
def fake_ollama(monkeypatch):
    fake = FakeOllama()
    monkeypatch.setattr(subprocess, "Popen", fake.popen)
    monkeypatch.setattr(subprocess, "run", raiser(FileNotFoundError("no nvidia-smi")))
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: iter(fake.processes))
    monkeypatch.setattr(socket, "create_connection", fake.connect)
    monkeypatch.setattr(webbrowser, "open", lambda *args, **kwargs: fake.events.append("browser"))
    yield fake
    adapt_app.stop_ollama_if_started()  # forget the fake process


def test_startup_replaces_a_running_ollama_and_shutdown_stops_it(fake_ollama, monkeypatch):
    monkeypatch.delenv("ADAPT_AI_DISABLE_STARTUP_SIDE_EFFECTS")
    fake_ollama.running = True
    fake_ollama.add_process(os.getpid(), "ollama-named-server")
    fake_ollama.add_process(-1, "unrelated")
    fake_ollama.add_process(-2, "ollama")

    with TestClient(adapt_app.app) as client:
        assert fake_ollama.events == ["terminate -2", "start"]
        assert client.get("/").status_code == 200
    assert fake_ollama.events == ["terminate -2", "start", "terminate own"]


def test_startup_survives_a_missing_ollama_binary(fake_ollama, monkeypatch, capsys):
    monkeypatch.delenv("ADAPT_AI_DISABLE_STARTUP_SIDE_EFFECTS")
    monkeypatch.setattr(subprocess, "Popen", raiser(FileNotFoundError("ollama")))

    with TestClient(adapt_app.app) as client:
        assert client.get("/").status_code == 200
    assert "Ollama binary not found" in capsys.readouterr().out


@pytest.mark.parametrize("value", ["1", "true", "YES"])
def test_side_effects_can_be_disabled(fake_ollama, monkeypatch, value):
    monkeypatch.setenv("ADAPT_AI_DISABLE_STARTUP_SIDE_EFFECTS", value)
    fake_ollama.running = True
    with TestClient(adapt_app.app):
        pass
    assert fake_ollama.events == []


def test_a_running_ollama_is_kept_unless_forced(fake_ollama):
    fake_ollama.running = True
    assert adapt_app.start_ollama_if_needed() is False
    adapt_app.stop_ollama_if_started()
    assert fake_ollama.events == []


def test_launch_environment(fake_ollama, monkeypatch):
    for name in ("OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE", "OLLAMA_NUM_PARALLEL"):
        monkeypatch.delenv(name, raising=False)
    patch_gputil(monkeypatch, [
        make_gpu(4096.0, 1.0, 1.0, gpu_id=0, uuid="GPU-small"),
        make_gpu(8192.0, 1.0, 1.0, gpu_id=1, uuid="GPU-big"),
    ])

    assert adapt_app.start_ollama_if_needed() is True
    env = fake_ollama.launch["env"]
    assert env["CUDA_VISIBLE_DEVICES"] == "GPU-big"
    assert env["OLLAMA_FLASH_ATTENTION"] == "1"
    assert env["OLLAMA_KV_CACHE_TYPE"] == "q8_0"
    assert env["OLLAMA_NUM_PARALLEL"] == "1"


def test_launch_environment_keeps_the_users_gpu_choice(fake_ollama, monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "3")
    adapt_app.start_ollama_if_needed()
    assert fake_ollama.launch["env"]["CUDA_VISIBLE_DEVICES"] == "3"


def test_browser_opens_once(fake_ollama, monkeypatch):
    monkeypatch.setattr(adapt_app, "_browser_opened", False)
    adapt_app.open_index_html()
    adapt_app.open_index_html()
    assert fake_ollama.events == ["browser"]
