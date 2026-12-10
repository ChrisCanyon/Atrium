"""Measure aggregate and per-request throughput with isolated llama.cpp slots.

Each count starts a fresh server and sends one simultaneous request per slot.
Results are checkpointed after every count. Run on the node holding the model.
"""

import argparse
import concurrent.futures
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import psutil
import requests


ROOT = Path(__file__).resolve().parents[2]
FILLER = "The lantern is blue, the river runs north, and the map shows three circles. "


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.replace(path)


def snapshot():
    ram, pagefile = psutil.virtual_memory(), psutil.swap_memory()
    command = ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
               "--format=csv,noheader,nounits"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    values = [part.strip() for part in result.stdout.splitlines()[0].split(",")] if result.returncode == 0 and result.stdout.strip() else []
    return {"available_ram_mib": round(ram.available / 2**20),
            "pagefile_used_mib": round(pagefile.used / 2**20),
            "gpu_used_mib": int(values[0]) if len(values) == 3 else None,
            "gpu_total_mib": int(values[1]) if len(values) == 3 else None,
            "gpu_util_percent": int(values[2]) if len(values) == 3 else None}


def request(base, model, prompt, index, start):
    start.wait()
    began = time.monotonic()
    first = None
    usage = timings = None
    pieces = []
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "stream": True, "stream_options": {"include_usage": True},
            "max_tokens": 384, "temperature": 0, "seed": 43 + index,
            "cache_prompt": False}
    with requests.post(base + "/v1/chat/completions", json=body, stream=True,
                       timeout=(10, 1200)) as response:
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
                    first = first or time.monotonic()
                    pieces.append(piece)
    ended = time.monotonic()
    if not usage or not timings or first is None:
        raise RuntimeError(f"request {index} returned no tokens or timings")
    return {"index": index, "prompt_tokens": usage.get("prompt_tokens"),
            "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            "generated_tokens": usage.get("completion_tokens"),
            "ttft_s": round(first - began, 3), "elapsed_s": round(ended - began, 3),
            "backend_generation_tps": timings.get("predicted_per_second"),
            "begin": began, "first": first, "end": ended,
            "output_sample": "".join(pieces)[:160]}


def one_count(args, slots):
    context = args.slot_context * slots
    active = args.active_requests or slots
    if active > slots:
        raise ValueError("active requests cannot exceed configured slots")
    base = f"http://127.0.0.1:{args.port}"
    model = args.model.stem
    log_path = args.output_dir / f"slots-{slots}.server.log"
    command = [str(args.runtime), "-m", str(args.model), "--host", "127.0.0.1",
               "--port", str(args.port), "-c", str(context), "-ngl", "99",
               "-np", str(slots), "--fit", "off", "-fa", "on", "--alias", model,
               "-ctk", "q8_0", "-ctv", "q8_0", "-kvo" if args.kv_location == "gpu" else "-nkvo", "-no-kvu",
               "--no-agent", "--reasoning-budget", str(args.reasoning_budget), "--cache-ram", "0",
               "--ctx-checkpoints", "0", "--load-mode", "none", "-t", str(args.threads), "-tb", str(args.threads)]
    if args.n_cpu_moe is not None:
        command.extend(["--n-cpu-moe", str(args.n_cpu_moe)])
    env = os.environ.copy()
    env["PATH"] = str(args.runtime.parent) + os.pathsep + env.get("PATH", "")
    server = None
    stop_monitor = threading.Event()
    samples = []
    busy_peak = 0
    def monitor():
        nonlocal busy_peak
        while not stop_monitor.wait(1):
            try:
                samples.append(snapshot())
                slots_data = requests.get(base + "/slots", timeout=2).json()
                busy_peak = max(busy_peak, sum(bool(row.get("is_processing")) for row in slots_data))
            except (OSError, ValueError, requests.RequestException):
                pass
    with log_path.open("w", encoding="utf-8") as log:
        try:
            if any((p.info["name"] or "").lower() == "llama-server.exe"
                   for p in psutil.process_iter(["name"])):
                raise RuntimeError("another llama-server is running")
            launched = time.monotonic()
            server = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log,
                                      stderr=subprocess.STDOUT,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(240):
                if server.poll() is not None:
                    raise RuntimeError(f"server exited while loading: {server.returncode}")
                try:
                    if requests.get(base + "/health", timeout=2).status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(1)
            else:
                raise TimeoutError("model did not become ready")
            load_seconds = round(time.monotonic() - launched, 3)
            loaded = snapshot()
            if loaded["gpu_used_mib"] is None or loaded["gpu_used_mib"] < 2000:
                raise RuntimeError("CUDA offload not observed after model load")
            watcher = threading.Thread(target=monitor, daemon=True)
            watcher.start()
            sample = requests.post(base + "/tokenize", json={"content": FILLER * 100}, timeout=60).json()
            sample_count = len(sample["tokens"])
            repetitions = max(1, round(args.prompt_tokens * 100 / sample_count))
            prompt_base = FILLER * repetitions
            start = threading.Event()
            with concurrent.futures.ThreadPoolExecutor(max_workers=active) as pool:
                futures = [pool.submit(request, base, model,
                    f"Task {i}: Read the notes below and write at least 500 words of a fictional travel diary. Begin immediately.\n" + prompt_base,
                    i, start) for i in range(active)]
                time.sleep(0.5)
                start.set()
                responses = [future.result(timeout=1200) for future in futures]
            generated = sum(row["generated_tokens"] for row in responses)
            wall = max(row["end"] for row in responses) - min(row["begin"] for row in responses)
            decode_span = max(row["end"] for row in responses) - min(row["first"] for row in responses)
            return {"slots": slots, "active_requests": active, "slot_context": args.slot_context,
                    "aggregate_context": context, "load_s": load_seconds,
                    "generated_tokens": generated, "wall_s": round(wall, 3),
                    "combined_wall_tps": round(generated / wall, 3),
                    "combined_decode_span_tps": round(generated / decode_span, 3),
                    "per_request_wall_tps": round(generated / wall / active, 3),
                    "max_busy_slots": busy_peak, "at_ready": loaded,
                    "min_available_ram_mib": min((x["available_ram_mib"] for x in samples), default=loaded["available_ram_mib"]),
                    "max_pagefile_used_mib": max((x["pagefile_used_mib"] for x in samples), default=loaded["pagefile_used_mib"]),
                    "peak_gpu_used_mib": max((x["gpu_used_mib"] for x in samples if x["gpu_used_mib"] is not None), default=loaded["gpu_used_mib"]),
                    "requests": [{key: value for key, value in row.items() if key not in ("begin", "first", "end")}
                                 for row in responses]}
        finally:
            stop_monitor.set()
            if server and server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--slots", nargs="+", type=int, required=True)
    parser.add_argument("--active-requests", type=int,
                        help="Run fewer simultaneous requests than configured slots")
    parser.add_argument("--slot-context", type=int, default=8192)
    parser.add_argument("--prompt-tokens", type=int, default=4096)
    parser.add_argument("--kv-location", choices=("cpu", "gpu"), default="gpu")
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--n-cpu-moe", type=int)
    parser.add_argument("--reasoning-budget", type=int, default=-1)
    parser.add_argument("--port", type=int, default=8125)
    args = parser.parse_args()
    args.model, args.runtime, args.output_dir = args.model.resolve(), args.runtime.resolve(), args.output_dir.resolve()
    if not args.model.is_file() or not args.runtime.is_file():
        parser.error("model or runtime is missing")
    if any(n < 1 or n > 32 for n in args.slots) or len(set(args.slots)) != len(args.slots):
        parser.error("slot counts must be unique integers from 1 to 32")
    if args.active_requests is not None and (args.active_requests < 1 or
                                              args.active_requests > min(args.slots)):
        parser.error("active requests must fit every configured slot count")
    if args.prompt_tokens + 384 >= args.slot_context:
        parser.error("prompt plus generation must fit in each slot")
    env = os.environ.copy()
    env["PATH"] = str(args.runtime.parent) + os.pathsep + env.get("PATH", "")
    devices = subprocess.run([str(args.runtime), "--list-devices"], env=env,
                             capture_output=True, text=True, timeout=30)
    if devices.returncode or "CUDA0:" not in devices.stdout:
        parser.error("CUDA device unavailable: " + devices.stdout[-500:] + devices.stderr[-500:])
    args.output_dir.mkdir(parents=True, exist_ok=True)
    path = args.output_dir / "results.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
        "model": str(args.model), "runtime": str(args.runtime),
        "slot_context": args.slot_context, "prompt_target": args.prompt_tokens,
        "generated_target_per_request": 384, "kv_type": "q8_0",
        "kv_location": args.kv_location.upper(), "kv_unified": False,
        "n_cpu_moe": args.n_cpu_moe, "threads": args.threads,
        "reasoning_budget": args.reasoning_budget,
        "active_requests": args.active_requests,
        "started_utc": now(), "runs": []}
    for count in args.slots:
        if any(row.get("slots") == count and row.get("status") == "done" for row in data["runs"]):
            continue
        print("START", count, flush=True)
        try:
            row = one_count(args, count)
            row["status"] = "done"
            print("RESULT", count, row["combined_wall_tps"], row["combined_decode_span_tps"], flush=True)
        except BaseException as exc:
            row = {"slots": count, "status": "failed", "error": repr(exc)}
            data["runs"].append(row)
            save(path, data)
            raise
        data["runs"].append(row)
        save(path, data)
    data["finished_utc"] = now()
    save(path, data)
    print("DONE", path, flush=True)


if __name__ == "__main__":
    main()
