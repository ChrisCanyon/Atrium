"""Measure generated-token speed as a long-context llama.cpp cache fills.

Example:
  python scripts/benchmarks/generation-context-curve.py \
    --model models/Qwen3.8-27B-Q4_K_M.gguf

The model is loaded on GPU with Q8 KV in system RAM by default. Results are
checkpointed after every request; no dashboard or gateway config is changed.
"""

import argparse
import json
import os
import subprocess
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import psutil
import requests

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TARGETS = [2048, 8192, 16384, 32768, 65536, 98304, 131072, 163840, 196608, 229376, 253000]
FILLER = "The lantern is blue, the river runs north, and the map shows three circles. "
SUFFIX = "\nNow write at least 200 words of a fictional travel diary. Begin immediately."


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def snapshot():
    ram, swap = psutil.virtual_memory(), psutil.swap_memory()
    gpu = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=10,
    )
    values = gpu.stdout.strip().splitlines()[0].split(", ") if gpu.returncode == 0 and gpu.stdout.strip() else []
    return {
        "ram_available_mb": round(ram.available / 2**20),
        "pagefile_used_mb": round(swap.used / 2**20),
        "gpu_used_mb": int(values[0]) if len(values) == 3 else None,
        "gpu_total_mb": int(values[1]) if len(values) == 3 else None,
        "gpu_util_percent": int(values[2]) if len(values) == 3 else None,
    }


def save(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--runtime", type=Path, default=ROOT / "runtime" / "llama-server.exe")
    parser.add_argument("--context", type=int, default=258048)
    parser.add_argument("--targets", type=int, nargs="+", default=DEFAULT_TARGETS)
    parser.add_argument("--port", type=int, default=8125)
    parser.add_argument("--kv-type", default="q8_0")
    parser.add_argument("--kv-location", choices=("cpu", "gpu"), default="cpu")
    parser.add_argument("--gpu-layers", type=int, default=99)
    parser.add_argument("--n-cpu-moe", type=int)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--load-mode", choices=("none", "mmap", "auto"))
    parser.add_argument("--batch-size", type=int)
    parser.add_argument("--ubatch-size", type=int)
    parser.add_argument("--min-available-ram-mb", type=int, default=0)
    parser.add_argument("--max-output-tokens", type=int, default=96)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "state" / "logs" / "qwen38-q8-generation-curve")
    args = parser.parse_args()
    args.model, args.runtime, args.output_dir = args.model.resolve(), args.runtime.resolve(), args.output_dir.resolve()
    if not args.model.is_file() or not args.runtime.is_file():
        parser.error("model and runtime must exist")
    if sorted(set(args.targets)) != args.targets or args.targets[-1] >= args.context:
        parser.error("targets must be unique, increasing, and below context")
    runtime_env = os.environ.copy()
    runtime_env["PATH"] = str(args.runtime.parent) + os.pathsep + str(args.runtime.parent.parent) + os.pathsep + runtime_env.get("PATH", "")
    if args.gpu_layers:
        devices = subprocess.run([str(args.runtime), "--list-devices"], env=runtime_env,
                                 capture_output=True, text=True, timeout=30)
        if devices.returncode or "CUDA0:" not in devices.stdout:
            parser.error(f"CUDA backend unavailable: {devices.stdout.strip()} {devices.stderr.strip()}")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    result_path, status_path = args.output_dir / "results.json", args.output_dir / "status.json"
    server_log = args.output_dir / "llama-server.log"
    paging_log = args.output_dir / "windows-paging.csv"
    result = {
        "model": str(args.model), "context_configured": args.context,
        "kv_type": args.kv_type, "kv_location": args.kv_location,
        "gpu_layers": args.gpu_layers,
        "n_cpu_moe": args.n_cpu_moe, "threads": args.threads, "load_mode": args.load_mode,
        "batch_size": args.batch_size, "ubatch_size": args.ubatch_size,
        "min_available_ram_mb": args.min_available_ram_mb,
        "targets": args.targets, "started_utc": utc_now(), "runs": [],
    }
    status = {"state": "starting", "started_utc": result["started_utc"],
              "completed": 0, "total": len(args.targets), "results": str(result_path)}
    save(status_path, status)
    save(result_path, result)
    server = paging = None
    stop_monitor = threading.Event()
    monitor = None
    try:
        try:
            requests.get(f"http://127.0.0.1:{args.port}/health", timeout=2)
        except requests.RequestException:
            pass
        else:
            raise RuntimeError(f"port {args.port} already has a server; refusing to interfere")

        paging = subprocess.Popen(
            ["typeperf", "\\Memory\\Pages Input/sec", "\\Memory\\Pages Output/sec", "-si", "1", "-f", "CSV", "-o", str(paging_log)],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        command = [
            str(args.runtime), "-m", str(args.model), "--host", "127.0.0.1", "--port", str(args.port),
            "-c", str(args.context), "-ngl", str(args.gpu_layers), "-np", "1", "--fit", "off", "-fa", "on",
            "--alias", args.model.stem,
            "-ctk", args.kv_type, "-ctv", args.kv_type, "-kvo" if args.kv_location == "gpu" else "-nkvo",
            "--no-agent", "--reasoning-budget", "0", "--cache-prompt", "--cache-ram", "0",
            "--ctx-checkpoints", "0", "-t", str(args.threads), "-tb", str(args.threads),
        ]
        if args.n_cpu_moe is not None:
            command.extend(("--n-cpu-moe", str(args.n_cpu_moe)))
        if args.load_mode is not None:
            command.extend(("--load-mode", args.load_mode))
        if args.batch_size is not None:
            command.extend(("-b", str(args.batch_size)))
        if args.ubatch_size is not None:
            command.extend(("-ub", str(args.ubatch_size)))
        with server_log.open("w", encoding="utf-8") as log:
            server = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                      env=runtime_env, creationflags=subprocess.CREATE_NO_WINDOW)
            status["server_pid"] = server.pid
            save(status_path, status)

            def monitor_memory():
                while not stop_monitor.wait(2):
                    try:
                        current = snapshot()
                        result["min_ram_available_mb"] = min(result.get("min_ram_available_mb", current["ram_available_mb"]), current["ram_available_mb"])
                        if (args.min_available_ram_mb and current["ram_available_mb"] < args.min_available_ram_mb
                                and "ram_guard_tripped_mb" not in result):
                            result["ram_guard_tripped_mb"] = current["ram_available_mb"]
                            server.terminate()
                        result["max_pagefile_used_mb"] = max(result.get("max_pagefile_used_mb", 0), current["pagefile_used_mb"])
                        if current["gpu_used_mb"] is not None:
                            result["max_gpu_used_mb"] = max(result.get("max_gpu_used_mb", 0), current["gpu_used_mb"])
                    except Exception as exc:
                        result["monitor_error"] = str(exc)

            monitor = threading.Thread(target=monitor_memory, daemon=True)
            monitor.start()
            started = time.monotonic()
            for _ in range(180):
                if server.poll() is not None:
                    raise RuntimeError(f"server exited while loading: {server.returncode}")
                try:
                    if requests.get(f"http://127.0.0.1:{args.port}/health", timeout=2).status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(1)
            else:
                raise TimeoutError("server did not become ready within 180 seconds")
            result["load_seconds"] = round(time.monotonic() - started, 2)
            result["at_ready"] = snapshot()
            status["state"] = "running"
            save(status_path, status)
            print("READY", result["load_seconds"], flush=True)

            # A stable shared prefix lets llama.cpp reuse previous prompt tokens.
            token_sample = requests.post(
                f"http://127.0.0.1:{args.port}/tokenize",
                json={"content": FILLER * 100}, timeout=120,
            ).json()
            sample_count = len(token_sample["tokens"])
            if sample_count <= 0:
                raise RuntimeError("tokenization calibration returned no tokens")

            for target in args.targets:
                repetitions = max(1, int((target - 100) * 100 / sample_count))
                prompt = FILLER * repetitions + SUFFIX
                request = {
                    "model": args.model.stem,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": True, "stream_options": {"include_usage": True},
                    "max_tokens": args.max_output_tokens, "temperature": 0,
                    "cache_prompt": True,
                }
                run = {"target_prompt_tokens": target, "started_utc": utc_now(),
                       "before": snapshot(), "status": "running"}
                status["current_target"] = target
                save(status_path, status)
                started = time.monotonic()
                first = None
                usage = timings = None
                output = []
                try:
                    with requests.post(f"http://127.0.0.1:{args.port}/v1/chat/completions",
                                       json=request, stream=True, timeout=(15, 3600)) as response:
                        response.raise_for_status()
                        for line in response.iter_lines(decode_unicode=True):
                            if not line or not line.startswith("data: "):
                                continue
                            payload = line[6:]
                            if payload == "[DONE]":
                                break
                            event = json.loads(payload)
                            if event.get("error"):
                                raise RuntimeError(str(event["error"]))
                            usage = event.get("usage") or usage
                            timings = event.get("timings") or timings
                            for choice in event.get("choices", []):
                                delta = choice.get("delta") or {}
                                piece = delta.get("content") or delta.get("reasoning_content") or ""
                                if piece:
                                    if first is None:
                                        first = time.monotonic()
                                    output.append(piece)
                    run.update({
                        "status": "done", "prompt_tokens": (usage or {}).get("prompt_tokens"),
                        "cached_prompt_tokens": ((usage or {}).get("prompt_tokens_details") or {}).get("cached_tokens"),
                        "generated_tokens": (usage or {}).get("completion_tokens"),
                        "ttft_seconds": round(first - started, 3) if first else None,
                        "elapsed_seconds": round(time.monotonic() - started, 3),
                        "prompt_tokens_per_second": (timings or {}).get("prompt_per_second"),
                        "generated_tokens_per_second": (timings or {}).get("predicted_per_second"),
                        "timings": timings, "output_sample": "".join(output)[:300],
                        "after": snapshot(), "finished_utc": utc_now(),
                    })
                    if not usage or not timings:
                        raise RuntimeError(f"missing usage/timings at target {target}")
                    print("RESULT", target, run["prompt_tokens"], run["generated_tokens"],
                          run["generated_tokens_per_second"], "cached", run["cached_prompt_tokens"], flush=True)
                except Exception as exc:
                    run.update({"status": "failed", "error": repr(exc),
                                "elapsed_seconds": round(time.monotonic() - started, 3),
                                "after": snapshot(), "finished_utc": utc_now()})
                    result["runs"].append(run)
                    save(result_path, result)
                    raise
                result["runs"].append(run)
                save(result_path, result)
                status["completed"] = len(result["runs"])
                save(status_path, status)
            status["state"] = "done"
            status["finished_utc"] = utc_now()
            result["finished_utc"] = status["finished_utc"]
            save(result_path, result)
            save(status_path, status)
            print("DONE", result_path, flush=True)
    except BaseException as exc:
        status["state"] = "failed"
        status["error"] = repr(exc)
        status["finished_utc"] = utc_now()
        result["error"] = traceback.format_exc()
        save(result_path, result)
        save(status_path, status)
        print("FAILED", repr(exc), flush=True)
        raise
    finally:
        stop_monitor.set()
        if server and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
        if paging and paging.poll() is None:
            paging.terminate()
            try:
                paging.wait(timeout=5)
            except subprocess.TimeoutExpired:
                paging.kill()
        if monitor:
            monitor.join(timeout=5)


if __name__ == "__main__":
    main()
