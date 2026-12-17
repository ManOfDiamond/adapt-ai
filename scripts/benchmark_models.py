#!/usr/bin/env python3
"""Benchmark Adapt AI's catalog models on this machine (Windows, macOS, Linux).

Cross-platform replacement for the old docs/benchmark_models.sh. For each
model it measures:

  * time to first token (TTFT): wall-clock time from sending the prompt to
    the first visible token. Each model is unloaded first, so this is a
    *cold* start and includes loading the weights, which is what a user
    feels the first time they chat;
  * tokens/sec: Ollama's own generation rate (eval_count / eval_duration);
  * peak RAM and VRAM: sampled in the background while the model loads and
    generates, reported both as the machine-wide peak and as the increase
    over the idle baseline measured just before the run (the model's own
    footprint);
  * processor split (e.g. "100% GPU") as reported by `ollama ps`.

Results are written as raw JSON and as a Markdown table ready to paste into
docs/MODELS.md.

Usage:
    python scripts/benchmark_models.py                       # every catalog model that fits this machine
    python scripts/benchmark_models.py qwen3:0.6b gemma3:4b  # specific models
    python scripts/benchmark_models.py --all --runs 3        # whole catalog, 3 runs each
    python scripts/benchmark_models.py --no-pull             # only models already downloaded

Needs Ollama running and the project's existing dependencies
(`pip install -r requirements.txt`); nothing else.
"""

import argparse
import datetime as dt
import json
import os
import platform
import statistics
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROMPT = "Explain photosynthesis in two sentences."
NS_PER_S = 1e9
GB = 1024 ** 3


# --------------------------------------------------------------------------
# Hardware and catalog: reuse the app's own code so numbers match the scan.
# --------------------------------------------------------------------------

def load_app():
    """Import app.py without its startup side effects (it doesn't start a server)."""
    os.environ.setdefault("ADAPT_AI_DISABLE_STARTUP_SIDE_EFFECTS", "1")
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    import app  # noqa: E402

    return app


def is_ollama_process(name, exe):
    """True for the Ollama server and its model runners.

    Depending on the Ollama version the runner is `ollama runner`,
    `ollama_llama_server` or a bundled `llama-server` inside Ollama's install
    folder, so match on the executable path as well as the name.
    """
    name = (name or "").lower()
    exe = (exe or "").lower().replace("\\", "/")
    return "ollama" in name or "/ollama/" in exe


def ollama_rss_gb(psutil_module):
    """Resident memory of all Ollama processes (server + model runners), in GB."""
    total = 0
    for proc in psutil_module.process_iter(["name", "exe", "memory_info"]):
        try:
            mem = proc.info.get("memory_info")
            if mem is not None and is_ollama_process(proc.info.get("name"), proc.info.get("exe")):
                total += mem.rss
        except (psutil_module.NoSuchProcess, psutil_module.AccessDenied):
            continue
    return round(total / GB, 3)


class MemorySampler:
    """Samples RAM/VRAM in a background thread and keeps the peaks."""

    def __init__(self, read_memory_stats, read_ollama_rss, interval=0.25):
        self.read_memory_stats = read_memory_stats
        self.read_ollama_rss = read_ollama_rss
        self.interval = interval
        self.peak = {"ram_used_gb": 0.0, "vram_used_gb": 0.0, "ollama_rss_gb": 0.0}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def sample(self):
        stats = self.read_memory_stats()
        current = {
            "ram_used_gb": float(stats.get("used_ram_gb") or 0.0),
            "vram_used_gb": float(stats.get("gpu_used_vram_gb") or 0.0),
            "ollama_rss_gb": float(self.read_ollama_rss() or 0.0),
        }
        for key, value in current.items():
            self.peak[key] = max(self.peak[key], value)
        return current

    def _run(self):
        while not self._stop.is_set():
            try:
                self.sample()
            except Exception:
                pass  # a failed sample shouldn't kill the benchmark
            self._stop.wait(self.interval)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)
        try:
            self.sample()  # one last reading after generation finishes
        except Exception:
            pass


# --------------------------------------------------------------------------
# Ollama helpers
# --------------------------------------------------------------------------

def field(obj, name, default=None):
    """Read a field from an ollama response (pydantic object or plain dict)."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def loaded_models(client):
    return [field(m, "model") or field(m, "name") for m in field(client.ps(), "models", []) or []]


def unload_all(client):
    for model in loaded_models(client):
        try:
            client.generate(model=model, prompt="", keep_alive=0)
        except Exception:
            pass


def processor_split(client, model):
    """'100% GPU', '45%/55% CPU/GPU' or '100% CPU', like `ollama ps`."""
    for m in field(client.ps(), "models", []) or []:
        if (field(m, "model") or field(m, "name")) != model:
            continue
        size = field(m, "size") or 0
        size_vram = field(m, "size_vram") or 0
        if not size:
            return "unknown"
        gpu = round(100 * size_vram / size)
        if gpu >= 100:
            return "100% GPU"
        if gpu <= 0:
            return "100% CPU"
        return f"{100 - gpu}%/{gpu}% CPU/GPU"
    return "unknown"


def supports_thinking(client, model):
    try:
        return "thinking" in (field(client.show(model), "capabilities") or [])
    except Exception:
        return False


def is_downloaded(client, model):
    try:
        client.show(model)
        return True
    except Exception:
        return False


def stream_once(client, model, prompt, think_off):
    """Stream one reply. Returns (ttft_s, wall_s, final_chunk, reply_text)."""
    kwargs = {"think": False} if think_off else {}
    start = time.perf_counter()
    ttft = None
    final = None
    reply = []
    for chunk in client.chat(model=model, messages=[{"role": "user", "content": prompt}], stream=True, **kwargs):
        content = field(field(chunk, "message", {}), "content") or ""
        if content and ttft is None:
            ttft = time.perf_counter() - start
        reply.append(content)
        if field(chunk, "done"):
            final = chunk
    return ttft, time.perf_counter() - start, final, "".join(reply)


def run_metrics(ttft_s, wall_s, final, baseline, peak, processor):
    """Turn one run's raw readings into the metrics recorded in the JSON."""
    eval_count = field(final, "eval_count") or 0
    eval_ns = field(final, "eval_duration") or 0
    return {
        "ttft_s": round(ttft_s, 3) if ttft_s is not None else None,
        "total_s": round(wall_s, 3),
        "tokens_per_s": round(eval_count / (eval_ns / NS_PER_S), 2) if eval_ns else None,
        "output_tokens": eval_count,
        "prompt_tokens": field(final, "prompt_eval_count") or 0,
        "ollama_load_s": round((field(final, "load_duration") or 0) / NS_PER_S, 3),
        "ollama_prompt_eval_s": round((field(final, "prompt_eval_duration") or 0) / NS_PER_S, 3),
        "processor": processor,
        "baseline": baseline,
        "peak": {k: round(v, 3) for k, v in peak.items()},
        "model_peak_ram_gb": round(max(0.0, peak["ram_used_gb"] - baseline["ram_used_gb"]), 2),
        "model_peak_vram_gb": round(max(0.0, peak["vram_used_gb"] - baseline["vram_used_gb"]), 2),
        "model_peak_ollama_rss_gb": round(max(0.0, peak["ollama_rss_gb"] - baseline["ollama_rss_gb"]), 2),
    }


def benchmark_model(client, model, prompt, runs, read_memory_stats, read_ollama_rss):
    think_off = supports_thinking(client, model)
    result = {"model": model, "thinking_disabled": think_off, "runs": [], "error": None}
    for _ in range(runs):
        unload_all(client)
        time.sleep(1.0)  # let freed memory settle before the baseline reading
        sampler = MemorySampler(read_memory_stats, read_ollama_rss)
        baseline = sampler.sample()
        sampler.peak = dict(baseline)
        with sampler:
            ttft, wall, final, _reply = stream_once(client, model, prompt, think_off)
            processor = processor_split(client, model)  # while the model is still loaded
        result["runs"].append(run_metrics(ttft, wall, final, baseline, sampler.peak, processor))
    unload_all(client)
    result["summary"] = summarize(result["runs"])
    return result


def summarize(runs):
    """Median of each headline metric across runs (robust to one slow run)."""
    def median(key):
        values = [r[key] for r in runs if r.get(key) is not None]
        return round(statistics.median(values), 3) if values else None

    return {
        "ttft_s": median("ttft_s"),
        "tokens_per_s": median("tokens_per_s"),
        "model_peak_ram_gb": median("model_peak_ram_gb"),
        "model_peak_vram_gb": median("model_peak_vram_gb"),
        "processor": runs[-1]["processor"] if runs else None,
    }


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def fmt(value, unit="", digits=2):
    return "n/a" if value is None else f"{value:.{digits}f}{unit}"


def to_markdown(report):
    machine = report["machine"]
    gpu = f"{machine['gpu_total_vram_gb']} GB VRAM" if machine["has_gpu"] else "no GPU detected"
    lines = [
        f"Measured {report['date']} on {machine['os']} ({machine['cpu']}), "
        f"{machine['total_ram_gb']} GB RAM, {gpu}; Ollama {report['ollama_version']}. "
        f"Prompt: \"{report['prompt']}\", {report['runs_per_model']} run(s) per model (median shown), "
        "cold start (model unloaded before each run).",
        "",
        "| Model | Processor | Time to first token | Tokens/sec | Peak RAM (model) | Peak VRAM (model) |",
        "|---|---|---|---|---|---|",
    ]
    skipped = [r for r in report["results"] if r.get("error")]
    for result in report["results"]:
        if result.get("error"):
            continue
        s = result["summary"]
        lines.append(
            f"| `{result['model']}` | {s['processor']} | {fmt(s['ttft_s'], ' s')} | "
            f"{fmt(s['tokens_per_s'])} | {fmt(s['model_peak_ram_gb'], ' GB')} | "
            f"{fmt(s['model_peak_vram_gb'], ' GB')} |"
        )
    lines += [
        "",
        "Peak RAM/VRAM (model) = highest reading during the run minus the idle reading just before it. "
        "Machine-wide peaks are in the JSON output.",
    ]
    if skipped:
        lines += ["", "Not measured: " + ", ".join(f"`{r['model']}` ({r['error']})" for r in skipped) + "."]
    return "\n".join(lines) + "\n"


def cpu_name():
    """Marketing name of the CPU (e.g. 'AMD Ryzen 7 7840HS'), best effort."""
    system = platform.system()
    try:
        if system == "Windows":
            import winreg

            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        if system == "Darwin":
            import subprocess

            return subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, timeout=5
            ).stdout.strip() or platform.machine()
        if system == "Linux":
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine()


def machine_info(memory_stats):
    return {
        "os": f"{platform.system()} {platform.release()}",
        "cpu": cpu_name(),
        "python": platform.python_version(),
        "total_ram_gb": memory_stats.get("total_ram_gb"),
        "has_gpu": bool(memory_stats.get("has_gpu")),
        "gpu_total_vram_gb": memory_stats.get("gpu_total_vram_gb"),
    }


def ollama_version():
    """Server version via the local REST API (stdlib only)."""
    import urllib.request

    host = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434")
    if not host.startswith("http"):
        host = "http://" + host
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/version", timeout=3) as r:
            return json.load(r).get("version", "unknown")
    except Exception:
        return "unknown"


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def pick_models(app, requested, include_all):
    if requested:
        return list(requested), []
    stats = app.get_memory_stats()
    budget = stats["gpu_total_vram_gb"] if stats["has_gpu"] else stats["total_ram_gb"] * 0.5
    chosen, skipped = [], []
    for model in app.AVAILABLE_MODELS:
        if include_all or model["min_gb"] <= budget:
            chosen.append(model["id"])
        else:
            skipped.append(f"{model['id']} (needs {model['min_gb']} GB, budget {budget:.1f} GB)")
    return chosen, skipped


def main(argv=None):
    parser = argparse.ArgumentParser(description="Benchmark Adapt AI catalog models with Ollama.")
    parser.add_argument("models", nargs="*", help="model tags (default: catalog models that fit this machine)")
    parser.add_argument("--all", action="store_true", help="benchmark every catalog model, even ones that won't fit")
    parser.add_argument("--runs", type=int, default=1, help="runs per model; the table shows the median (default 1)")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, help="prompt to send")
    parser.add_argument("--no-pull", action="store_true", help="skip models that aren't downloaded instead of pulling them")
    parser.add_argument("--out-dir", type=Path, default=Path("."), help="where to write the results (default: current folder)")
    parser.add_argument("--name", default="benchmark_results", help="output file name without extension")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")

    app = load_app()
    import ollama
    import psutil

    client = ollama.Client()
    try:
        client.ps()
    except Exception as e:
        sys.exit(f"error: can't reach Ollama ({e}). Start it with `ollama serve` and try again.")

    models, skipped = pick_models(app, args.models, args.all)
    for line in skipped:
        print(f"skipping {line}; pass --all or name it to include it")
    if not models:
        sys.exit("error: no models to benchmark")

    report = {
        "date": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "machine": machine_info(app.get_memory_stats()),
        "ollama_version": ollama_version(),
        "prompt": args.prompt,
        "runs_per_model": args.runs,
        "results": [],
    }

    for model in models:
        print(f"\n=== {model} ===")
        if not is_downloaded(client, model):
            if args.no_pull:
                print("not downloaded, skipped (--no-pull)")
                report["results"].append({"model": model, "error": "not downloaded, skipped"})
                continue
            print("not downloaded, pulling...")
            try:
                client.pull(model)
            except Exception as e:
                report["results"].append({"model": model, "error": f"pull failed: {e}"})
                continue
        try:
            result = benchmark_model(
                client, model, args.prompt, args.runs,
                read_memory_stats=app.get_memory_stats,
                read_ollama_rss=lambda: ollama_rss_gb(psutil),
            )
        except Exception as e:
            print(f"run failed: {e}")
            report["results"].append({"model": model, "error": f"run failed: {e}"})
            continue
        s = result["summary"]
        print(f"TTFT {fmt(s['ttft_s'], ' s')}, {fmt(s['tokens_per_s'])} tokens/s, "
              f"peak RAM +{fmt(s['model_peak_ram_gb'], ' GB')}, peak VRAM +{fmt(s['model_peak_vram_gb'], ' GB')}, "
              f"{s['processor']}")
        report["results"].append(result)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / f"{args.name}.json"
    md_path = args.out_dir / f"{args.name}.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_path.write_text(to_markdown(report), encoding="utf-8")
    print(f"\nWrote {json_path} and {md_path}\n")
    print(md_path.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
