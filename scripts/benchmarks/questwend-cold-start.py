"""Calibrate an isolated QuestWend cold-start expert layout.

Prepare a reproducible expert order from existing prefill activation traces,
then compare fresh model starts on a held-out prompt. Saved profiles and aliases
are never changed.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys

import psutil

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from control.benchmark import Server, _request  # noqa: E402
from gateway.questwend_profile import command, environment, validate  # noqa: E402


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def trace_counts(path):
    with path.open(encoding="ascii") as source:
        header = source.readline().split()
        if len(header) != 4 or header[:2] != ["QWACTIVATION", "1"]:
            raise ValueError(f"Unsupported activation trace: {path}")
        layers, experts = map(int, header[2:])
        if not 1 <= layers <= 1024 or not 1 <= experts <= 16384:
            raise ValueError(f"Invalid activation trace dimensions: {path}")
        counts = [int(line) for line in source]
    if len(counts) != layers * experts or any(count < 0 for count in counts):
        raise ValueError(f"Incomplete activation trace: {path}")
    return layers, experts, counts


def expert_order(traces):
    """Give each training prompt equal weight within each layer."""
    dimensions = None
    scores = None
    for path in traces:
        layers, experts, counts = trace_counts(path)
        if dimensions is None:
            dimensions = (layers, experts)
            scores = [[0.0] * experts for _ in range(layers)]
        elif dimensions != (layers, experts):
            raise ValueError("Training traces describe different model shapes")
        for layer in range(layers):
            values = counts[layer * experts:(layer + 1) * experts]
            total = sum(values)
            if total:
                for expert, count in enumerate(values):
                    scores[layer][expert] += count / total
    layers, experts = dimensions
    return [sorted(range(experts), key=lambda expert: (
        -scores[layer][expert], (expert - layer * 131 - 17) % experts))
        for layer in range(layers)]


def write_order(path, order):
    layers, experts = len(order), len(order[0])
    lines = [f"QWCOLDORDER 1 {layers} {experts}"]
    for row in order:
        if len(row) != experts or set(row) != set(range(experts)):
            raise ValueError("Every layer must rank every expert exactly once")
        lines.append(" ".join(map(str, row)))
    path.write_text("\n".join(lines) + "\n", encoding="ascii")


def prepare(args):
    args.profile = args.profile.resolve()
    args.traces = [path.resolve() for path in args.traces]
    args.output = args.output.resolve()
    profile = json.loads(args.profile.read_text(encoding="utf-8-sig"))
    validate(profile)
    if not args.traces:
        raise ValueError("Provide independent training prefill traces")
    order = expert_order(args.traces)
    args.output.mkdir(parents=True, exist_ok=False)
    order_path = args.output / "cold-start.order"
    write_order(order_path, order)
    manifest = {
        "schema": 1, "model_path": profile["model_path"],
        "node_id": profile.get("node_id"),
        "layers": len(order), "experts_per_layer": len(order[0]),
        "training_traces": [{"path": str(path), "sha256": digest(path)} for path in args.traces],
        "order_sha256": digest(order_path),
        "note": "Use the same model weights and validate on held-out prompts before activation.",
    }
    save(args.output / "manifest.json", manifest)
    print(json.dumps({"order": str(order_path), "manifest": manifest}, indent=2))


def operator(action):
    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts/cluster-admin.py"), action, "primary"],
        cwd=ROOT, capture_output=True, text=True, timeout=900,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if completed.returncode:
        raise RuntimeError(f"{action}: {(completed.stderr or completed.stdout)[-1200:]}")
    return json.loads(completed.stdout)


class ColdStartServer(Server):
    def command(self):
        self.settings["port"] = self.port
        return command(self.settings, self.root)

    def environment(self, _command):
        return environment(self.settings, self.root)


def settings_for(profile, runtime, layout, order, reasoning_budget=None,
                 expert_ram_cache=None):
    settings = json.loads(json.dumps(profile))
    settings["runtime_path"] = str(runtime)
    if reasoning_budget is not None:
        settings["reasoning_budget"] = reasoning_budget
    if expert_ram_cache is not None:
        settings.setdefault("runtime_options", {})["expert_ram_cache"] = expert_ram_cache
    settings.setdefault("runtime_environment", {})
    env = settings["runtime_environment"]
    for key in ("QWEN_COLD_PRIME", "QWEN_COLD_PRIME_LAYOUT", "QWEN_COLD_PRIME_ORDER"):
        env.pop(key, None)
    if layout != "empty":
        env["QWEN_COLD_PRIME"] = "1"
        env["QWEN_COLD_PRIME_LAYOUT"] = layout
    if layout == "learned":
        env["QWEN_COLD_PRIME_ORDER"] = str(order)
    return settings


def check_order(profile, order):
    if not order or not order.is_file():
        raise ValueError("Learned layout needs an existing --order file")
    manifest = json.loads(order.with_name("manifest.json").read_text(encoding="utf-8"))
    if manifest["order_sha256"] != digest(order):
        raise ValueError("Learned order changed since calibration")
    if (manifest["model_path"] != profile["model_path"] or
            manifest.get("node_id") != profile.get("node_id")):
        raise ValueError("Learned order belongs to another model or node")


def write_report(results_path):
    document = json.loads(results_path.read_text(encoding="utf-8"))
    lines = ["# QuestWend cold-start comparison", "",
             f"State: **{document['state']}**. Fresh process for every row.", "",
             f"Expert RAM cache override: **{document.get('expert_ram_cache_override') or 'saved profile'}**.", "",
             "| Layout | Load s | Prefill tok/s | Generation tok/s | Capped request s | Disk read GiB | Lowest free RAM MiB | Pagefile occupancy growth MiB |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for step in document["steps"]:
        trial = step["trial"]
        disk_bytes = trial.get("physical_disk_read_bytes")
        disk = f"{disk_bytes / 2**30:.2f}" if disk_bytes is not None else "—"
        pagefile_growth = max(0, step["overall_peaks"]["max_pagefile_used_mib"] -
                              step["at_ready"]["pagefile_used_mib"])
        lines.append("| {} #{} | {:.2f} | {:.1f} | {:.2f} | {:.2f} | {} | {} | {} |".format(
            step["layout"], step["repetition"], step["load_seconds"],
            trial.get("prefill_tps") or 0, trial.get("generation_tps") or 0,
            step["total_first_reply_seconds"], disk,
            step["overall_peaks"].get("min_ram_available_mib", "—"), pagefile_growth))
    lines.extend(["", "Disk reads are system-wide. Rates exclude load; request time includes it.",
                  "Pagefile occupancy is not a measure of paging I/O or thrashing.",
                  "The compared prompt and output limit are identical. Model quality is not scored."])
    empty_final_text = [step["layout"] for step in document["steps"]
                        if step.get("final_text_present") is False or
                        step.get("final_reply_preview") == ""]
    if empty_final_text:
        lines.append("No final text was produced in: {}. These are capped inference timings, not complete replies.".format(
            ", ".join(empty_final_text)))
    capped = [step["layout"] for step in document["steps"]
              if step["trial"].get("generated_tokens", 0) >= document["output_tokens"]]
    if capped:
        lines.append("Output token cap reached in: {}. Any final text may be truncated.".format(
            ", ".join(capped)))
    hashes = {step["reply_sha256"] for step in document["steps"]}
    if len(hashes) > 1:
        lines.append("Replies differed. Review their final text before treating a faster layout as interchangeable.")
    if any(step["overall_peaks"]["min_ram_available_mib"] < 1024 for step in document["steps"]):
        lines.append("At least one trial fell below 1 GiB available RAM. Treat its timing as memory-constrained.")
    if document.get("recommendation"):
        lines.extend(["", "Performance candidate: **{}** on this held-out prompt.".format(
            document["recommendation"]["layout"])])
    if document.get("warning"):
        lines.extend(["", "Warning: " + document["warning"]])
    report = results_path.with_name("report.md")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def compare(args):
    args.profile = args.profile.resolve()
    args.runtime = args.runtime.resolve()
    args.prompt = args.prompt.resolve()
    args.output = args.output.resolve()
    if args.order:
        args.order = args.order.resolve()
    profile = json.loads(args.profile.read_text(encoding="utf-8-sig"))
    validate(profile)
    if not args.runtime.is_file() or not args.prompt.is_file():
        raise FileNotFoundError("The experimental runtime and held-out prompt must exist")
    if "learned" in args.layouts:
        check_order(profile, args.order)
    if args.output.exists():
        raise FileExistsError("Choose a fresh result directory; earlier results are preserved")
    args.output.mkdir(parents=True)
    prompt = args.prompt.read_text(encoding="utf-8")
    document = {
        "schema": 1, "state": "reserving", "profile": str(args.profile),
        "profile_sha256": digest(args.profile),
        "runtime": str(args.runtime), "runtime_sha256": digest(args.runtime),
        "order_sha256": digest(args.order) if args.order else None,
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "output_tokens": args.output_tokens, "repetitions": args.repetitions,
        "reasoning_budget_override": args.reasoning_budget,
        "expert_ram_cache_override": args.expert_ram_cache,
        "steps": [], "recommendation": None,
    }
    save(args.output / "results.json", document)
    reserved = False
    failure = None
    try:
        document["reservation"] = operator("lab-acquire")
        reserved = True
        document["state"] = "running"
        for repetition in range(args.repetitions):
            layouts = args.layouts if repetition % 2 == 0 else list(reversed(args.layouts))
            for layout in layouts:
                if (args.output / "cancel").exists():
                    raise InterruptedError("Cold-start comparison cancelled")
                settings = settings_for(profile, args.runtime, layout, args.order,
                                        args.reasoning_budget, args.expert_ram_cache)
                minimum = int(profile.get("min_available_ram_mb", 2048))

                def cancelled():
                    return ((args.output / "cancel").exists() or
                            psutil.virtual_memory().available < minimum * 1048576)

                if cancelled():
                    raise RuntimeError("Available RAM is below the profile's configured minimum")
                log = args.output / f"{repetition + 1}-{layout}.log"
                server = ColdStartServer(settings, settings["context_size"], 1,
                                         ROOT, cancelled, log)
                step = {"repetition": repetition + 1, "layout": layout}
                document["current"] = step
                save(args.output / "results.json", document)
                with server:
                    load_peaks = server.peaks()
                    mark = server.mark()
                    trial = _request(server.base, settings["served_model_id"],
                                     [{"role": "user", "content": prompt}],
                                     args.output_tokens, cache=True, cancel=cancelled)
                    step.update(load_seconds=server.load_seconds,
                                total_first_reply_seconds=round(server.load_seconds + trial["elapsed_seconds"], 3),
                                trial={key: value for key, value in trial.items()
                                       if key not in ("answer", "reasoning")},
                                reply_sha256=hashlib.sha256(
                                    (trial["reasoning"] + trial["answer"]).encode()).hexdigest(),
                                final_reply_preview=trial["answer"][:2000],
                                final_text_present=bool(trial["answer"].strip()),
                                output_capped=(trial["generated_tokens"] >= args.output_tokens),
                                request_peaks=server.peaks(mark), load_peaks=load_peaks,
                                overall_peaks=server.peaks(), at_ready=server.at_ready)
                document["steps"].append(step)
                document.pop("current", None)
                save(args.output / "results.json", document)
        output_counts = [step["trial"]["generated_tokens"] for step in document["steps"]]
        prompt_counts = {step["trial"]["prompt_tokens"] for step in document["steps"]}
        comparable = (all(isinstance(count, int) for count in output_counts) and
                      len(prompt_counts) == 1 and
                      max(output_counts) - min(output_counts) <= max(2, int(max(output_counts) * .05)))
        document["comparison_valid"] = comparable
        document["outputs_identical"] = len({step["reply_sha256"] for step in document["steps"]}) == 1
        if comparable:
            medians = {layout: statistics.median(
                step["total_first_reply_seconds"] for step in document["steps"]
                if step["layout"] == layout) for layout in args.layouts}
            document["recommendation"] = {
                "layout": min(medians, key=medians.get), "median_first_reply_seconds": medians,
                "scope": "Capped request timing candidate on this held-out prompt; quality unverified",
            }
        else:
            document["warning"] = "Input or output token counts differ; no timing winner is reported"
        document["state"] = "done"
    except BaseException as error:
        failure = error
        document["state"] = "cancelled" if isinstance(error, InterruptedError) else "failed"
        document["error"] = str(error)
    finally:
        if reserved:
            try:
                document["release"] = operator("lab-release")
            except Exception as error:
                document["state"] = "failed"
                document["release_error"] = str(error)
        document.pop("current", None)
        save(args.output / "results.json", document)
        write_report(args.output / "results.json")
    print(json.dumps({"state": document["state"], "recommendation": document["recommendation"],
                      "result": str(args.output / "results.json")}, indent=2))
    if failure:
        raise failure
    if document["state"] != "done":
        raise RuntimeError(document.get("release_error", "Cold-start comparison did not finish"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    plan = sub.add_parser("prepare", help="Rank experts using independent prefill activation traces")
    plan.add_argument("--profile", required=True, type=Path)
    plan.add_argument("--traces", required=True, nargs="+", type=Path)
    plan.add_argument("--output", required=True, type=Path)
    run = sub.add_parser("compare", help="Measure fresh-process layouts on a held-out prompt")
    run.add_argument("--profile", required=True, type=Path)
    run.add_argument("--runtime", required=True, type=Path,
                     help="Experimental QuestWend binary that supports QWEN_COLD_PRIME")
    run.add_argument("--order", type=Path)
    run.add_argument("--prompt", required=True, type=Path)
    run.add_argument("--output", required=True, type=Path)
    run.add_argument("--layouts", nargs="+", choices=("empty", "sequential", "balanced-rotated", "learned"),
                     default=["empty", "balanced-rotated", "learned"])
    run.add_argument("--repetitions", type=int, default=2)
    run.add_argument("--output-tokens", type=int, default=128)
    run.add_argument("--reasoning-budget", type=int,
                     help="Optional test-only override; 0 encourages a final answer")
    run.add_argument("--expert-ram-cache",
                     help="Optional test-only expert RAM cache size; saved profile is unchanged")
    report = sub.add_parser("report", help="Render a readable table from a saved comparison")
    report.add_argument("results", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args)
    elif args.action == "report":
        print(write_report(args.results.resolve()))
    else:
        if args.repetitions < 1 or args.output_tokens < 1 or (
                args.reasoning_budget is not None and args.reasoning_budget < -1):
            parser.error("Repetitions and output tokens must be positive; reasoning budget must be at least -1")
        if args.expert_ram_cache and not re.fullmatch(r"[1-9][0-9]*[GM]", args.expert_ram_cache):
            parser.error("Expert RAM cache must be a positive size such as 21G or 512M")
        compare(args)


if __name__ == "__main__":
    main()
