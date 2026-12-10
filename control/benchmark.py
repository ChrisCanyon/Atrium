"""Isolated llama.cpp runtime measurements for one saved chat configuration."""

import concurrent.futures
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import psutil
import requests

FILLER = "The lantern is blue, the river runs north, and the map shows three circles. "


def snapshot():
    ram, pagefile = psutil.virtual_memory(), psutil.swap_memory()
    result = {"ram_total_mib": round(ram.total / 2**20),
              "ram_used_mib": round((ram.total - ram.available) / 2**20),
              "ram_available_mib": round(ram.available / 2**20),
              "pagefile_total_mib": round(pagefile.total / 2**20),
              "pagefile_used_mib": round(pagefile.used / 2**20),
              "pagefile_free_mib": round(pagefile.free / 2**20),
              "gpu_used_mib": None, "gpu_free_mib": None, "gpu_total_mib": None}
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total",
                          "--format=csv,noheader,nounits"], capture_output=True,
                         text=True, timeout=10,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if gpu.returncode == 0 and gpu.stdout.strip():
        try:
            used, total = (int(x.strip()) for x in gpu.stdout.splitlines()[0].split(","))
            result.update(gpu_used_mib=used, gpu_free_mib=total - used,
                          gpu_total_mib=total)
        except ValueError:
            pass
    return result


def _port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _command(settings, context, slots, port, root):
    root = Path(root).resolve()
    runtime = (root / settings["runtime_path"]).resolve()
    model = (root / settings["model_path"]).resolve()
    if not runtime.is_file() or not model.is_file():
        raise FileNotFoundError("Model or llama.cpp runtime is unavailable on the selected node")
    if not runtime.is_relative_to(root) or not model.is_relative_to(root):
        raise ValueError("Benchmark assets must remain inside the node repository")
    kv = settings.get("kv_cache_type", "q8_0")
    if kv not in ("f16", "q8_0", "q4_0"):
        raise ValueError("Unsupported KV type")
    command = [str(runtime), "-m", str(model), "--host", "127.0.0.1",
               "--port", str(port), "-c", str(context),
               "-ngl", str(settings.get("gpu_layers", 99)), "-np", str(slots),
               "--fit", "off", "-fa", "on", "-ctk", kv, "-ctv", kv,
               "--alias", model.stem, "--jinja", "--no-agent",
               "--reasoning-budget", str(settings.get("reasoning_budget", 0)),
               "--load-mode", settings.get("load_mode", "auto"),
               "--cache-ram", str(settings.get("cache_ram_mb", 0)),
               "--ctx-checkpoints", str(settings.get("ctx_checkpoints", 8)),
               "-t", str(settings.get("threads", 8)),
               "-tb", str(settings.get("threads", 8))]
    if settings.get("backend") == "cpu":
        command += ["--device", "none"]
    if "kv_offload" in settings:
        command.append("-kvo" if settings["kv_offload"] else "-nkvo")
    if "kv_use_unified" in settings:
        command.append("-kvu" if settings["kv_use_unified"] else "-no-kvu")
    if settings.get("kv_use_unified") and settings.get("kv_unified_per_slot"):
        command += ["--kv-unified-per-slot", str(settings["kv_unified_per_slot"])]
    if settings.get("n_cpu_moe") is not None:
        command += ["--n-cpu-moe", str(settings["n_cpu_moe"])]
    from gateway.runtime_adapters import llama_cache_args
    command += llama_cache_args(settings)
    for key, flag in (("batch_size", "--batch-size"), ("ubatch_size", "--ubatch-size"),
                      ("spec_draft_n_max", "--spec-draft-n-max")):
        if key in settings:
            if type(settings[key]) is not int or settings[key] < 1:
                raise ValueError(key + " must be a positive integer")
            command += [flag, str(settings[key])]
    if "spec_type" in settings:
        if settings["spec_type"] not in ("none", "ngram-simple", "ngram-map-k", "ngram-mod", "draft-mtp"):
            raise ValueError("Unsupported model-free speculative decoding mode")
        command += ["--spec-type", settings["spec_type"]]
    if settings.get("mmproj_offload") is False:
        command.append("--no-mmproj-offload")
    if "spec_ngram_simple_size_m" in settings:
        size = settings["spec_ngram_simple_size_m"]
        if type(size) is not int or not 1 <= size <= 16:
            raise ValueError("Bounded ngram draft length must be 1 to 16")
        command += ["--spec-ngram-simple-size-m", str(size)]
    if settings.get("mmproj_path"):
        command += ["--mmproj", str((root / settings["mmproj_path"]).resolve())]
    return command


class Server:
    def __init__(self, settings, context, slots, root, cancel, log):
        self.settings, self.context, self.slots = settings, context, slots
        self.root, self.cancel, self.log = Path(root).resolve(), cancel, log
        self.port = _port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.process = None
        self.log_stream = None
        self.stop_sampling = threading.Event()
        self.samples = []

    def command(self):
        return _command(self.settings, self.context, self.slots, self.port, self.root)

    def environment(self, command):
        env = os.environ.copy()
        runtime = Path(command[0])
        env["PATH"] = str(runtime.parent) + os.pathsep + str(runtime.parent.parent) + os.pathsep + env.get("PATH", "")
        return env

    def __enter__(self):
        command = self.command()
        env = self.environment(command)
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.log_stream = self.log.open("a", encoding="utf-8")
        self.started = time.monotonic()
        self.process = subprocess.Popen(command, cwd=self.root, env=env,
                                        stdout=self.log_stream, stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            def sample():
                while not self.stop_sampling.wait(1):
                    try:
                        self.samples.append(snapshot())
                    except (OSError, ValueError, subprocess.SubprocessError):
                        pass

            # Loading can briefly use more RAM than the ready model. Include it
            # in fit-test peaks; per-request marks below still exclude it.
            self.sampler = threading.Thread(target=sample, daemon=True)
            self.sampler.start()
            load_timeout = int(self.settings.get("load_timeout_seconds", 300))
            for _ in range(load_timeout):
                if self.cancel():
                    raise InterruptedError("Benchmark cancelled")
                if self.process.poll() is not None:
                    raise RuntimeError(f"llama.cpp exited during load ({self.process.returncode})")
                try:
                    if requests.get(self.base + "/health", timeout=2).status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(1)
            else:
                raise TimeoutError(f"Model did not become ready within {load_timeout} load checks")
            self.load_seconds = round(time.monotonic() - self.started, 2)
            self.at_ready = snapshot()

            def stop_when_cancelled():
                while not self.stop_sampling.wait(0.25):
                    if self.cancel():
                        if self.process.poll() is None:
                            self.process.terminate()
                        return

            self.cancel_monitor = threading.Thread(target=stop_when_cancelled, daemon=True)
            self.cancel_monitor.start()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def mark(self):
        """Start a new measurement window for one request or group of requests."""
        return len(self.samples), snapshot()

    def peaks(self, mark=None):
        if mark is None:
            values = [self.at_ready, *self.samples, snapshot()]
        else:
            index, at_start = mark
            values = [at_start, *self.samples[index:], snapshot()]

        def highest(field):
            return max((value[field] for value in values if value.get(field) is not None),
                       default=None)

        def lowest(field):
            return min((value[field] for value in values if value.get(field) is not None),
                       default=None)

        return {"max_ram_used_mib": highest("ram_used_mib"),
                "min_ram_available_mib": lowest("ram_available_mib"),
                "ram_total_mib": values[-1].get("ram_total_mib"),
                "max_pagefile_used_mib": highest("pagefile_used_mib"),
                "min_pagefile_free_mib": lowest("pagefile_free_mib"),
                "pagefile_total_mib": values[-1].get("pagefile_total_mib"),
                "max_gpu_used_mib": highest("gpu_used_mib"),
                "min_gpu_free_mib": lowest("gpu_free_mib"),
                "gpu_total_mib": values[-1].get("gpu_total_mib")}

    def __exit__(self, *_):
        self.stop_sampling.set()
        if hasattr(self, "sampler"):
            self.sampler.join(timeout=3)
        if hasattr(self, "cancel_monitor"):
            self.cancel_monitor.join(timeout=1)
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        if self.log_stream:
            self.log_stream.close()


def _prompt(base, target):
    sample = requests.post(base + "/tokenize", json={"content": FILLER * 100}, timeout=90)
    sample.raise_for_status()
    per = max(1, len(sample.json()["tokens"]) / 100)
    return FILLER * max(1, round((target - 50) / per))


def _request(base, model, messages, output, *, cache, slot=None, cancel=lambda: False):
    body = {"model": model, "messages": messages, "stream": True,
            "stream_options": {"include_usage": True}, "max_tokens": output,
            "temperature": 0, "cache_prompt": cache}
    if slot is not None:
        body["id_slot"] = slot
    start, first = time.monotonic(), None
    started_at = time.time()
    disk_before = psutil.disk_io_counters()
    disk_first = None
    usage = timings = None
    content_parts = []
    reasoning_parts = []
    with requests.post(base + "/v1/chat/completions", json=body, stream=True,
                       timeout=(30, 3600)) as response:
        response.raise_for_status()
        # SSE and JSON use UTF-8 even when a backend omits the charset header.
        # Decoding a reply as Latin-1 changes its next-turn token prefix.
        response.encoding = 'utf-8'
        for line in response.iter_lines(chunk_size=1, decode_unicode=True):
            if cancel():
                raise InterruptedError("Benchmark cancelled")
            if not line or not line.startswith("data: "):
                continue
            if line[6:] == "[DONE]":
                break
            event = json.loads(line[6:])
            if event.get("error"):
                raise RuntimeError(str(event["error"]))
            usage = event.get("usage") or usage
            timings = event.get("timings") or timings
            for choice in event.get("choices", []):
                delta = choice.get("delta") or {}
                content = delta.get("content") or ""
                reasoning = delta.get("reasoning_content") or ""
                if content or reasoning:
                    if first is None:
                        disk_first = psutil.disk_io_counters()
                    first = first or time.monotonic()
                    content_parts.append(content)
                    reasoning_parts.append(reasoning)
    if not usage or not timings:
        raise RuntimeError("llama.cpp returned no usage or timing data")
    disk_after = psutil.disk_io_counters()
    measured = timing_values(usage, timings)
    return {"prompt_tokens": usage.get("prompt_tokens"),
            **measured,
            "started_at": started_at, "finished_at": time.time(),
            "runtime_timings": timings, "usage": usage,
            "generated_tokens": usage.get("completion_tokens"),
            "ttft_seconds": round(first - start, 3) if first else None,
            "elapsed_seconds": round(time.monotonic() - start, 3),
            "physical_disk_read_bytes": disk_after.read_bytes - disk_before.read_bytes if disk_before and disk_after else None,
            "physical_disk_read_bytes_before_first_token": disk_first.read_bytes - disk_before.read_bytes if disk_before and disk_first else None,
            "physical_disk_read_bytes_after_first_token": disk_after.read_bytes - disk_first.read_bytes if disk_first and disk_after else None,
            "disk_counter_scope": "System-wide physical disks; phase boundary is first streamed token",
            "answer": "".join(content_parts),
            "reasoning": "".join(reasoning_parts)}


def timing_values(usage, timings):
    """Normalize llama.cpp and QuestWend timing fields without losing cache reuse."""
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is None:
        cached = timings.get("cache_n", timings.get("cached_tokens"))
    new_tokens = timings.get("prompt_n")
    if new_tokens is None and cached is not None and usage.get("prompt_tokens") is not None:
        new_tokens = usage["prompt_tokens"] - cached
    prefill_rate = timings.get("prompt_per_second", timings.get("prefill_tps"))
    prefill_ms = timings.get("prompt_ms")
    if prefill_ms is None and new_tokens is not None and prefill_rate:
        prefill_ms = new_tokens / prefill_rate * 1000
    return {"cached_tokens": cached, "new_prefill_tokens": new_tokens,
            "prefill_seconds": round(prefill_ms / 1000, 3) if prefill_ms is not None else None,
            "prefill_tps": prefill_rate,
            "generation_tps": timings.get("predicted_per_second", timings.get("gen_tps"))}


def _request_with_prefill_progress(server, model, messages, output, result, emit, cancel):
    """Report llama.cpp's slot counter while a streamed reply waits on prefill."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_request, server.base, model, messages, output,
                             cache=True, slot=0, cancel=cancel)
        reported = 0
        while not future.done():
            try:
                if hasattr(server, "prefill_progress"):
                    processed = server.prefill_progress()
                else:
                    slots = requests.get(server.base + "/slots", timeout=2).json()
                    slot = next((item for item in slots if item.get("id") == 0), None)
                    processed = slot.get("n_prompt_tokens") if slot else None
                if isinstance(processed, int) and processed > reported:
                    reported = processed
                    result["current_prefill_tokens"] = processed
                    emit(result)
            except (requests.RequestException, ValueError, TypeError):
                pass
            if not future.done():
                _pause(3, cancel)
        return future.result()


def _pause(seconds, cancel):
    """Wait briefly while remaining responsive to a cancellation request."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if cancel():
            raise InterruptedError("Benchmark cancelled")
        time.sleep(min(0.1, until - time.monotonic()))


def _next_fit_context(success, failure, minimum):
    """Bisect the remaining range, using 1K-token load increments."""
    midpoint = ((success + failure) // 2 // 1024) * 1024
    candidate = max(minimum, midpoint)
    return candidate if success < candidate < failure else None


def check_no_other_server():
    """Windows can retain an exited process entry until its handles close."""
    for process in psutil.process_iter(["name", "exe"]):
        if (process.info.get("name") or "").lower() != "llama-server.exe":
            continue
        try:
            process.wait(timeout=0)
        except psutil.NoSuchProcess:
            continue
        except psutil.TimeoutExpired:
            raise RuntimeError(
                f"Another llama.cpp server is still running on this machine (PID {process.pid}, "
                f"{process.info.get('exe') or 'path unavailable'}). Benchmarks need the machine to "
                "themselves; unload it first, even if it belongs to another installation.")


def execute(settings, kind, options, emit, cancel, root, *, server_factory=None, prompt_builder=None):
    """Emit a durable checkpoint after every completed trial."""
    root = Path(root).resolve()
    server_factory = server_factory or Server
    prompt_builder = prompt_builder or _prompt
    check_no_other_server()
    context = int(settings["context_size"])
    parallel = int(settings.get("parallel", 1))
    per_slot = context // parallel
    log = root / "state" / "logs" / "chat-lab" / (str(options["run_id"]) + ".log")
    model = Path(settings["model_path"]).stem
    result = {"kind": kind, "settings": settings, "steps": [], "log": str(log)}
    if kind == "fit":
        upper = int(options.get("max_context", per_slot))
        minimum = int(options.get("min_context", 1024))
        resolution = 8192
        if not 1024 <= minimum <= upper <= 1048576:
            raise ValueError("Invalid context search bounds")
        result["search_resolution_tokens"] = resolution
        result["best_context"] = None
        result["upper_failure_context"] = None
        candidate = upper
        while candidate is not None:
            if cancel():
                raise InterruptedError("Benchmark cancelled")
            result["current_context"] = candidate
            emit(result)
            record = {"context": candidate, "status": "failed"}
            baseline = snapshot()
            try:
                with server_factory(settings, candidate * parallel, parallel, root, cancel, log) as server:
                    _pause(2, cancel)
                    measured = snapshot()
                    record.update(status="ready", load_seconds=server.load_seconds,
                                  baseline=baseline, at_ready=measured, peaks=server.peaks())
                    ram_ok = measured["ram_available_mib"] >= int(options.get("min_ram_mib", 1024))
                    vram_free = (measured["gpu_total_mib"] - measured["gpu_used_mib"]
                                 if measured["gpu_total_mib"] is not None and measured["gpu_used_mib"] is not None
                                 else None)
                    vram_ok = (vram_free is None or settings.get("backend") == "cpu" or
                               vram_free >= int(options.get("min_vram_mib", 1024)))
                    record["fits"] = ram_ok and vram_ok
            except InterruptedError:
                raise
            except (OSError, RuntimeError, TimeoutError) as error:
                record["error"] = str(error)
                record["fits"] = False
            result["steps"].append(record)
            result.pop("current_context", None)
            if record["fits"]:
                result["best_context"] = candidate
            else:
                result["upper_failure_context"] = candidate
            failure = result["upper_failure_context"]
            success = result["best_context"] or 0
            result["remaining_gap_tokens"] = failure - success if failure else 0
            emit(result)
            if record["fits"] and candidate == upper:
                break
            if success and failure - success <= resolution:
                break
            candidate = _next_fit_context(success, failure, minimum)
        return result
    if kind not in ("curve", "full", "parallel"):
        raise ValueError("Unknown benchmark kind")
    if kind == "parallel":
        counts = options.get("counts") or list(range(1, parallel + 1))
        if not isinstance(counts, list) or any(type(x) is not int or x < 1 or x > 64 for x in counts):
            raise ValueError("Invalid slot counts")
        for slots in counts:
            if cancel():
                raise InterruptedError("Benchmark cancelled")
            result["current_slots"] = slots
            emit(result)
            with server_factory(settings, per_slot * slots, slots, root, cancel, log) as server:
                prompt = prompt_builder(server.base, int(options.get("prompt_tokens", 1024)))
                messages = [{"role": "user", "content": prompt + "\nWrite a short travel diary."}]
                mark = server.mark()
                start = time.monotonic()
                with concurrent.futures.ThreadPoolExecutor(max_workers=slots) as pool:
                    futures = [pool.submit(_request, server.base, model, messages,
                                           int(options.get("output_tokens", 256)),
                                           cache=False, cancel=cancel) for _ in range(slots)]
                    rows = [future.result() for future in futures]
                elapsed = time.monotonic() - start
                result["steps"].append({"slots": slots, "load_seconds": server.load_seconds,
                                        "requests": rows, "combined_wall_tps": round(
                                            sum(row["generated_tokens"] or 0 for row in rows) / elapsed, 2),
                                        "per_request_wall_tps": round(
                                            sum(row["generated_tokens"] or 0 for row in rows) / elapsed / slots, 2),
                                        "peaks": server.peaks(mark)})
            result.pop("current_slots", None)
            emit(result)
        return result
    with server_factory(settings, context, parallel, root, cancel, log) as server:
        if kind == "full":
            targets = [per_slot - int(options.get("output_tokens", 256)) - 512]
        else:
            steps = int(options.get("steps", 10))
            if not 2 <= steps <= 100:
                raise ValueError("Context fill steps must be 2 to 100")
            available = per_slot - steps * int(options.get("output_tokens", 256)) - 512
            if available < steps * 256:
                raise ValueError("Context is too small for this many benchmark turns")
            targets = [max(256, int(available * i / steps)) for i in range(1, steps + 1)]
        if kind == "curve" and options.get("targets"):
            targets = options["targets"]
            if (not isinstance(targets, list) or any(type(x) is not int for x in targets)
                    or targets != sorted(set(targets)) or not targets or targets[0] < 256
                    or targets[-1] >= per_slot - 512):
                raise ValueError("Explicit context targets must be increasing and fit the slot")
        reuse_turns = int(options.get("reuse_turns", 0)) if kind == "curve" else 0
        if not 0 <= reuse_turns <= 100:
            raise ValueError("Cached follow-up turns must be between 0 and 100")
        targets = [*targets, *([targets[-1]] * reuse_turns)]
        if ((options.get("targets") or reuse_turns) and
                targets[-1] + len(targets) * (int(options.get("output_tokens", 256)) + 64) + 128 >= per_slot):
            raise ValueError("Context targets and replies leave insufficient slot headroom")
        messages = []
        prior = 0
        for index, target in enumerate(targets, 1):
            if cancel():
                raise InterruptedError("Benchmark cancelled")
            result["current_target"] = target
            result.pop("current_prefill_tokens", None)
            emit(result)
            new_tokens = target - prior if kind == "curve" else target
            text = prompt_builder(server.base, new_tokens) if new_tokens > 0 else "Continue with a different event."
            instructions = options.get("reply_instructions")
            instruction = (instructions[(index - 1) % len(instructions)] if instructions
                           else options.get("reply_instruction", "Reply with one sentence about the river."))
            messages.append({"role": "user", "content": text +
                             "\n" + instruction})
            mark = server.mark()
            output = int(options.get("output_tokens", 256))
            if kind == "curve":
                row = _request_with_prefill_progress(server, model, messages, output,
                                                     result, emit, cancel)
            else:
                row = _request(server.base, model, messages, output,
                               cache=False, slot=0, cancel=cancel)
            if row["answer"] or row.get("reasoning"):
                assistant = {"role": "assistant", "content": row["answer"]}
                if row.get("reasoning"):
                    assistant["reasoning_content"] = row["reasoning"]
                messages.append(assistant)
            row.pop("answer")
            row.pop("reasoning", None)
            row.update(target_tokens=target, turn=index, reply_instruction=instruction, peaks=server.peaks(mark))
            result["steps"].append(row)
            result.pop("current_target", None)
            result.pop("current_prefill_tokens", None)
            emit(result)
            if kind == "curve" and index > 1:
                previous_prompt = result["steps"][-2]["prompt_tokens"] or 0
                minimum_reuse = max(128, previous_prompt // 2)
                if "max_history_reprocess_tokens" in options:
                    tolerance = int(options["max_history_reprocess_tokens"])
                    if tolerance < 0:
                        raise ValueError("History reprocessing tolerance cannot be negative")
                    minimum_reuse = max(128, previous_prompt - tolerance)
                if (row["cached_tokens"] or 0) < minimum_reuse:
                    raise RuntimeError(
                        "Cached context test stopped: the latest turn reused only "
                        f"{row['cached_tokens'] or 0} prompt tokens of roughly "
                        f"{previous_prompt} available. Increase context checkpoints "
                        "or use Full context worst case for uncached prefill.")
            prior = target
        result["load_seconds"] = server.load_seconds
    return result
