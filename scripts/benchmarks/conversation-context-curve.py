"""Measure one growing chat through a managed alias with prompt caching.

Uses the existing managed model and checkpoints every completed turn. This
intentionally occupies its only slot while running.
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psutil
import requests


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from cluster_observer import collect, registry as node_registry
from gateway import manager, registry

FILLER = "The green lantern stood beside the old stone bridge while the river carried silver leaves downstream. "


def save(out, name, value):
    path = out / name
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2), encoding="utf-8")
    tmp.replace(path)


def now():
    return datetime.now(timezone.utc).isoformat()


def memory(node):
    try:
        if node == "secondary":
            spec = next(item for item in node_registry()["nodes"] if "ssh" in item)
            sample = collect(spec)
            ram = sample.get("ram", {})
            gpu = next(iter(sample.get("gpus", [])), {})
            return {"available_ram_mb": round(ram["available_bytes"] / 2**20) if ram.get("available_bytes") is not None else None,
                    "gpu_used_mb": round(gpu["memory_used_bytes"] / 2**20) if gpu.get("memory_used_bytes") is not None else None,
                    "gpu_util_percent": gpu.get("utilization_percent")}
        ram = psutil.virtual_memory()
        gpu = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,utilization.gpu",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10)
        values = gpu.stdout.strip().splitlines()[0].split(", ") if gpu.returncode == 0 and gpu.stdout.strip() else []
        return {"available_ram_mb": round(ram.available / 2**20),
                "pagefile_used_mb": round(psutil.swap_memory().used / 2**20),
                "gpu_used_mb": int(values[0]) if len(values) == 2 else None,
                "gpu_util_percent": int(values[1]) if len(values) == 2 else None}
    except Exception as error:
        return {"error": str(error)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alias", required=True)
    parser.add_argument("--step-tokens", type=int, default=5000)
    parser.add_argument("--max-output-tokens", type=int, default=128)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    routes = registry.load()
    if args.alias not in routes["aliases"]:
        parser.error("unknown alias")
    mapping = routes["aliases"][args.alias]
    deployment = routes["deployments"][mapping["deployment"]]
    if registry.kind(deployment) != "chat":
        parser.error("alias is not a chat model")
    context = deployment["context"]
    step = args.step_tokens
    if step < 256 or step + args.max_output_tokens + 256 >= context:
        parser.error("step does not fit the configured context")
    max_turns = max(1, context // step)
    out = args.output_dir.resolve()
    if not out.is_relative_to(ROOT / "state/logs"):
        parser.error("output directory must be under state/logs")
    out.mkdir(parents=True, exist_ok=True)
    if (out / "results.json").exists() or (out / "status.json").exists():
        parser.error("output directory already contains a benchmark")
    model, base, node = deployment["model"], deployment["base_url"], deployment["node"]
    result = {"alias": args.alias, "deployment": mapping["deployment"], "model": model,
              "node": node, "context": context, "step_tokens": step,
              "max_output_tokens": args.max_output_tokens, "reasoning_budget": 0,
              "cache_prompt": True, "profile": deployment.get("profile"),
              "started_utc": now(), "runs": []}
    status = {"state": "starting", "completed": 0, "total": max_turns,
              "started_utc": result["started_utc"]}
    save(out, "results.json", result)
    save(out, "status.json", status)
    loaded_here = False
    session = requests.Session()
    key = (ROOT / deployment["key_file"]).read_text(encoding="utf-8-sig").strip()
    session.headers.update({"Authorization": f"Bearer {key}"})
    try:
        if manager.ready(deployment):
            if manager._busy(deployment):
                raise RuntimeError("model is busy; refusing to share its slot")
        else:
            manager.select_alias(args.alias)
            loaded_here = True
        if not manager.ready(deployment):
            raise RuntimeError("model did not become ready")
        tokenized = session.post(base + "/tokenize", json={"content": FILLER * 200}, timeout=120)
        tokenized.raise_for_status()
        per_filler = len(tokenized.json()["tokens"]) / 200
        repeats = max(1, round((step - 40) / per_filler))
        chunk = FILLER * repeats
        result["calibrated_new_user_tokens"] = round(repeats * per_filler)
        save(out, "results.json", result)
        status["state"] = "running"
        save(out, "status.json", status)
        messages = []
        for turn in range(1, max_turns + 1):
            messages.append({"role": "user", "content": f"Turn {turn}. " + chunk +
                            "\nReply with one short sentence about the bridge."})
            request = {"model": model, "messages": messages, "stream": True,
                       "stream_options": {"include_usage": True},
                       "cache_prompt": True, "max_tokens": args.max_output_tokens,
                       "temperature": 0, "thinking_budget_tokens": 0,
                       "id_slot": 0}
            before = memory(node)
            started = time.monotonic()
            first = None
            parts = []
            reasoning = []
            usage = timings = None
            status["current_turn"] = turn
            save(out, "status.json", status)
            with session.post(base + "/v1/chat/completions", json=request,
                              stream=True, timeout=(30, 3600)) as response:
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
                        if piece and first is None:
                            first = time.monotonic()
                        if delta.get("content"):
                            parts.append(delta["content"])
                        if delta.get("reasoning_content"):
                            reasoning.append(delta["reasoning_content"])
            if not usage or not timings:
                raise RuntimeError(f"turn {turn}: missing usage or timings")
            answer = "".join(parts)
            if answer:
                messages.append({"role": "assistant", "content": answer})
            record = {"turn": turn, "new_user_tokens_approx": round(repeats * per_filler),
                      "prompt_tokens": usage.get("prompt_tokens"),
                      "cached_prompt_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                      "cache_n": timings.get("cache_n"),
                      "processed_prompt_tokens": timings.get("prompt_n"),
                      "prefill_seconds": round(timings.get("prompt_ms", 0) / 1000, 3),
                      "prefill_tokens_per_second": round(timings.get("prompt_per_second", 0), 2),
                      "generated_tokens": usage.get("completion_tokens"),
                      "generated_tokens_per_second": round(timings.get("predicted_per_second", 0), 2),
                      "ttft_seconds": round(first - started, 3) if first else None,
                      "elapsed_seconds": round(time.monotonic() - started, 3),
                      "answer_chars": len(answer), "reasoning_chars": len("".join(reasoning)),
                      "memory_before": before, "memory": memory(node), "finished_utc": now()}
            result["runs"].append(record)
            save(out, "results.json", result)
            status["completed"] = turn
            save(out, "status.json", status)
            print(f"{args.alias} turn={turn} prompt={record['prompt_tokens']} cached={record['cache_n']} "
                  f"ttft={record['ttft_seconds']} gen_tps={record['generated_tokens_per_second']}", flush=True)
            if (record["prompt_tokens"] + repeats * per_filler +
                    args.max_output_tokens * 2 + 64 >= context):
                break
        status.update(state="done", completed=len(result["runs"]), finished_utc=now())
        result["finished_utc"] = status["finished_utc"]
        save(out, "results.json", result)
        save(out, "status.json", status)
    except Exception as exc:
        status.update(state="failed", error=repr(exc), finished_utc=now())
        save(out, "status.json", status)
        raise
    finally:
        if loaded_here:
            try:
                result["unload"] = manager.unload_alias(args.alias)
            except Exception as error:
                result["unload_error"] = str(error)
            save(out, "results.json", result)


if __name__ == "__main__":
    main()
