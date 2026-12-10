"""Load llama.cpp at successive contexts and record RAM, pagefile, and VRAM; no prompts."""

import argparse
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import psutil
import requests

ROOT = Path(__file__).resolve().parents[2]


def snapshot():
    ram, swap = psutil.virtual_memory(), psutil.swap_memory()
    gpu = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=10,
    )
    fields = gpu.stdout.strip().splitlines()[0].split(", ") if gpu.returncode == 0 and gpu.stdout.strip() else []
    return {
        "ram_available_mb": round(ram.available / 2**20),
        "ram_used_mb": round(ram.used / 2**20),
        "pagefile_used_mb": round(swap.used / 2**20),
        "pagefile_free_mb": round(swap.free / 2**20),
        "gpu_used_mb": int(fields[0]) if len(fields) == 2 else None,
        "gpu_total_mb": int(fields[1]) if len(fields) == 2 else None,
    }


def one(args, context):
    log_path = args.output.parent / f"{args.model.stem}-{context}-{args.kv_cache}-{args.kv_location}.server.log"
    cmd = [str(args.runtime), "-m", str(args.model), "--host", "127.0.0.1", "--port", str(args.port),
           "-c", str(context), "-ngl", str(args.gpu_layers), "-np", "1", "--fit", "off", "-fa", "on",
           "-ctk", args.kv_cache, "-ctv", args.kv_cache, "--no-agent", "--cache-ram", "0",
           "--ctx-checkpoints", "0", "-t", "8", "-tb", "8",
           "-kvo" if args.kv_location == "gpu" else "-nkvo"]
    if args.n_cpu_moe is not None:
        cmd.extend(("--n-cpu-moe", str(args.n_cpu_moe)))
    if args.load_mode is not None:
        cmd.extend(("--load-mode", args.load_mode))
    base = snapshot()
    rec = {"context": context, "status": "loading", "baseline": base, "log": str(log_path),
           "min_ram_available_mb": base["ram_available_mb"], "max_pagefile_used_mb": base["pagefile_used_mb"],
           "max_gpu_used_mb": base["gpu_used_mb"]}
    stop = threading.Event()
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=args.runtime_env,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        rec["pid"] = proc.pid

        def sample():
            while not stop.wait(1):
                try:
                    now = snapshot()
                    rec["min_ram_available_mb"] = min(rec["min_ram_available_mb"], now["ram_available_mb"])
                    rec["max_pagefile_used_mb"] = max(rec["max_pagefile_used_mb"], now["pagefile_used_mb"])
                    if now["gpu_used_mb"] is not None:
                        rec["max_gpu_used_mb"] = max(rec["max_gpu_used_mb"] or 0, now["gpu_used_mb"])
                except Exception as exc:
                    rec["sample_error"] = str(exc)

        monitor = threading.Thread(target=sample, daemon=True)
        monitor.start()
        started = time.monotonic()
        try:
            while time.monotonic() - started < args.timeout:
                if proc.poll() is not None:
                    rec["status"] = f"exited_{proc.returncode}"
                    break
                try:
                    if requests.get(f"http://127.0.0.1:{args.port}/health", timeout=2).status_code == 200:
                        rec["status"] = "ready"
                        rec["load_seconds"] = round(time.monotonic() - started, 2)
                        rec["at_ready"] = snapshot()
                        time.sleep(args.settle_seconds)
                        rec["after_settle"] = snapshot()
                        counter = subprocess.run(
                            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                             "$samples=(Get-Counter '\\GPU Process Memory(*)\\Shared Usage').CounterSamples; "
                             f"($samples | Where-Object {{ $_.InstanceName -like 'pid_{proc.pid}_*' }} | "
                             "Measure-Object -Property CookedValue -Sum).Sum"],
                            capture_output=True, text=True, timeout=20,
                        )
                        if counter.returncode == 0 and counter.stdout.strip():
                            rec["gpu_shared_mb"] = round(float(counter.stdout.strip()) / 2**20)
                        info = psutil.Process(proc.pid).memory_info()
                        rec["process_pagefile_mb"] = round(info.pagefile / 2**20)
                        rec["process_page_faults"] = info.num_page_faults
                        break
                except requests.RequestException:
                    pass
                time.sleep(1)
            else:
                rec["status"] = "timeout"
            rec["elapsed_seconds"] = round(time.monotonic() - started, 2)
        finally:
            stop.set()
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
            monitor.join(timeout=5)
    rec["after_stop"] = snapshot()
    return rec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--runtime", type=Path, default=ROOT / "runtime" / "llama-server.exe")
    parser.add_argument("--kv-cache", default="q8_0")
    parser.add_argument("--kv-location", choices=("gpu", "cpu"), default="gpu")
    parser.add_argument("--gpu-layers", type=int, default=99)
    parser.add_argument("--n-cpu-moe", type=int)
    parser.add_argument("--load-mode", choices=("none", "mmap", "auto"))
    parser.add_argument("--port", type=int, default=8125)
    parser.add_argument("--contexts", type=int, nargs="*", default=[258048, 247808, 237568, 227328, 217088, 206848, 196608, 186368, 176128, 165888, 163840])
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--settle-seconds", type=float, default=3)
    parser.add_argument("--output", type=Path, default=ROOT / "state" / "logs" / "qwen38-q4-q8-context-memory.json")
    args = parser.parse_args()
    args.model, args.runtime = args.model.resolve(), args.runtime.resolve()
    if not args.model.is_file() or not args.runtime.is_file():
        parser.error("model and runtime files must exist")
    args.runtime_env = os.environ.copy()
    args.runtime_env["PATH"] = str(args.runtime.parent.parent) + os.pathsep + args.runtime_env.get("PATH", "")
    if args.gpu_layers:
        devices = subprocess.run([str(args.runtime), "--list-devices"], env=args.runtime_env,
                                 capture_output=True, text=True, timeout=30)
        if devices.returncode or "CUDA0:" not in devices.stdout:
            parser.error(f"CUDA backend unavailable: {devices.stdout.strip()} {devices.stderr.strip()}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    result = {"model": str(args.model), "kv_cache": args.kv_cache,
              "kv_location": args.kv_location, "gpu_layers": args.gpu_layers,
              "n_cpu_moe": args.n_cpu_moe, "load_mode": args.load_mode, "runs": []}
    try:
        for context in args.contexts:
            print("LOAD", context, flush=True)
            rec = one(args, context)
            result["runs"].append(rec)
            args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
            data = rec.get("after_settle", rec.get("at_ready", {}))
            print("RESULT", context, rec["status"], "RAM free MB", data.get("ram_available_mb"),
                  "pagefile used MB", data.get("pagefile_used_mb"), "GPU used MB", data.get("gpu_used_mb"), flush=True)
            time.sleep(2)
    finally:
        args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print("SAVED", args.output, flush=True)


if __name__ == "__main__":
    main()
