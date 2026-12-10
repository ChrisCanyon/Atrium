import io
import json
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from contextlib import redirect_stderr
from unittest.mock import patch

from control import benchmark, gguf, image_jobs, jobs, server, store


class ControlStoreTest(unittest.TestCase):
    def test_image_benchmark_passes_prompt_enhancement_to_client(self):
        calls = []

        class Client:
            def generate_image(self, prompt, **options):
                calls.append((prompt, options))
                return b"\x89PNG\r\n\x1a\n" + b"\0" * 8 + struct.pack(">II", 256, 256)

        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "test.png"
            specification = {"alias": "image-detailed", "prompt": "a potion", "enhance_prompt": False}
            image_jobs._request(Client(), specification, 256, output)
            self.assertEqual(calls[0][1]["enhance_prompt"], False)
            self.assertTrue(output.is_file())

    def test_image_benchmark_saves_each_image_and_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database = root / "control.sqlite3"
            specification = {"alias": "test-image", "deployment": "test-service",
                             "model": "test weights", "node": "primary", "profile": {},
                             "profile_sha256": "a" * 64, "sizes": [512, 1024],
                             "prompt": "a blue potion", "repetitions": 1,
                             "stop_on_failure": True}
            run_id = store.create_image_run(database, specification)

            class Client:
                def generate_image(self, _prompt, model, size, timeout):
                    self.assert_model = model
                    width = int(size.split("x")[0])
                    if width == 1024:
                        raise RuntimeError("GPU cannot fit 1024 pixels")
                    return b"\x89PNG\r\n\x1a\n" + b"\0" * 8 + struct.pack(">II", width, width)

            with patch.object(image_jobs.registry, "DATABASE", database), \
                 patch.object(image_jobs, "IMAGE_ROOT", root / "images"), \
                 patch.object(image_jobs, "_client", return_value=Client()), \
                 patch.object(image_jobs, "_profile_unchanged"), \
                 patch.object(image_jobs, "_diagnostic", return_value="VRAM exhausted"):
                image_jobs._run(run_id, specification, threading.Event())

            saved = store.image_run(database, run_id)
            self.assertEqual(saved["state"], "done")
            self.assertEqual([step["status"] for step in saved["result"]["steps"]],
                             ["success", "failed"])
            self.assertIn("VRAM exhausted", saved["result"]["steps"][1]["diagnostic"])
            self.assertTrue((root / "images" / str(run_id) / "512-1.png").exists())
            self.assertFalse((root / "images" / str(run_id) / "1024-1.png").exists())

    def test_image_benchmark_recovery_marks_interrupted_run(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "control.sqlite3"
            run_id = store.create_image_run(database, {"alias": "test-image"})
            store.update_image_run(database, run_id, state="running", result={"steps": []})
            store.interrupt_image_runs(database)
            saved = store.image_run(database, run_id)
            self.assertEqual(saved["state"], "failed")
            self.assertIn("restarted", saved["error"])

    def test_image_benchmark_cancel_finishes_current_image_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database = root / "control.sqlite3"
            specification = {"alias": "test-image", "deployment": "test-service",
                             "model": "test weights", "node": "primary", "profile": {},
                             "profile_sha256": "a" * 64, "sizes": [512, 768],
                             "prompt": "a blue potion", "repetitions": 1,
                             "stop_on_failure": True}
            run_id = store.create_image_run(database, specification)
            entered = threading.Event()
            release = threading.Event()
            cancel_event = threading.Event()

            class Client:
                calls = 0

                def generate_image(self, _prompt, model, size, timeout):
                    self.calls += 1
                    if self.calls == 2:
                        entered.set()
                        release.wait(5)
                    width = int(size.split("x")[0])
                    return b"\x89PNG\r\n\x1a\n" + b"\0" * 8 + struct.pack(">II", width, width)

            client = Client()
            with patch.object(image_jobs.registry, "DATABASE", database), \
                 patch.object(image_jobs, "IMAGE_ROOT", root / "images"), \
                 patch.object(image_jobs, "_client", return_value=client), \
                 patch.object(image_jobs, "_profile_unchanged"):
                with image_jobs.LOCK:
                    image_jobs.EVENTS[run_id] = (cancel_event, "primary")
                worker = threading.Thread(target=image_jobs._run,
                                          args=(run_id, specification, cancel_event))
                worker.start()
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(image_jobs.cancel(run_id)["state"], "cancelling")
                finally:
                    release.set()
                    worker.join(5)

            self.assertFalse(worker.is_alive())
            saved = store.image_run(database, run_id)
            self.assertEqual(saved["state"], "cancelled")
            self.assertEqual([step["size"] for step in saved["result"]["steps"]], [512])
            self.assertEqual(client.calls, 2)

    def test_configuration_delete_preserves_results_and_published_profiles(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "control.sqlite3"
            settings = {"model_path": "models/test.gguf", "context_size": 4096}
            unused = store.save_configuration(database, settings, "primary")
            self.assertTrue(store.delete_configuration(database, unused)["deleted"])
            with self.assertRaises(KeyError):
                store.configuration(database, unused)

            tested = store.save_configuration(database, dict(settings, context_size=8192), "primary")
            store.create_run(database, tested, "curve", {})
            with self.assertRaises(store.ConfigurationInUseError):
                store.delete_configuration(database, tested)
            self.assertEqual(store.configuration(database, tested)["id"], tested)

            published = store.save_configuration(database, dict(settings, context_size=16384), "primary")
            store.set_deployment_configuration(database, "chat", published)
            with self.assertRaises(store.ConfigurationInUseError):
                store.delete_configuration(database, published)

    def test_revise_draft_keeps_original_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "control.sqlite3"
            first = store.save_configuration(database, {"model_path": "models/test.gguf",
                                                        "context_size": 4096, "threads": 4}, "primary")
            with patch.object(server.registry, "DATABASE", database), \
                 patch.object(server, "save_draft", side_effect=lambda value: {
                     "id": 999, "settings": value["settings"]}):
                result = server.revise_draft(first, {"context_size": 8192, "threads": None})
                self.assertEqual(result["configuration"]["settings"],
                                 {"model_path": "models/test.gguf", "context_size": 8192})
                self.assertEqual(store.configuration(database, first)["settings"]["threads"], 4)
                with self.assertRaises(ValueError):
                    server.revise_draft(first, {})

    def test_migration_preserves_route_snapshot_and_versions_configs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "state").mkdir()
            (root / "config").mkdir()
            (root / "profiles/custom").mkdir(parents=True)
            profile = {"node_id": "node-3090", "model_path": "models/test.gguf",
                       "runtime_path": "runtime/llama-server.exe", "context_size": 4096}
            (root / "profiles/custom/test.json").write_text(json.dumps(profile))
            routes = {"schema_version": 1, "aliases": {"test": {"deployment": "test"}},
                      "deployments": {"test": {"node": "primary", "profile": "profiles/custom/test.json"}}}
            legacy = root / "config/model-routes.json"
            legacy.write_text(json.dumps(routes))
            database = root / "state/control.sqlite3"
            store.init(database, legacy, root)
            legacy.write_text(json.dumps({"schema_version": 1, "aliases": {}, "deployments": {}}))
            store.init(database, legacy, root)
            self.assertEqual(store.routes(database), routes)
            self.assertEqual(store.named_profile(database, "test")["settings"], profile)
            self.assertTrue(list((root / "state/migration-backup").rglob("model-routes.json")))
            first = store.save_configuration(database, profile, "primary")
            changed = dict(profile, context_size=8192)
            second = store.save_configuration(database, changed, "primary")
            self.assertNotEqual(first, second)
            self.assertEqual(store.configuration(database, first)["settings"], profile)

    def test_benchmark_checkpoints_are_durable(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "control.sqlite3"
            config_id = store.save_configuration(database, {"model_path": "models/test.gguf",
                                                            "context_size": 4096}, "primary")
            run_id = store.create_run(database, config_id, "curve", {"steps": 10})
            store.update_run(database, run_id, state="running", result={"steps": [{"turn": 1}]})
            self.assertEqual(store.run(database, run_id)["result"]["steps"][0]["turn"], 1)

    def test_replaced_weights_get_a_new_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "control.sqlite3"
            settings = {"model_path": "models/test.gguf", "context_size": 4096}
            first_hash, second_hash = "a" * 64, "b" * 64
            store.add_model(database, first_hash, 100, {}, "primary", settings["model_path"])
            first = store.save_configuration(database, settings, "primary", first_hash)
            store.add_model(database, second_hash, 101, {}, "primary", settings["model_path"])
            second = store.save_configuration(database, settings, "primary", second_hash)
            self.assertNotEqual(first, second)
            self.assertEqual(store.save_configuration(database, settings, "primary", second_hash), second)
            self.assertEqual(store.configuration(database, first)["model_sha256"], first_hash)
            self.assertEqual(store.configuration(database, second)["model_sha256"], second_hash)

    def test_empty_benchmark_restore_releases_reservation(self):
        updates = []
        calls = []

        def gateway(action, body):
            calls.append(action)
            return {"unloaded": []} if action == "lab-acquire" else {"restored": []}

        def update_run(_database, _run_id, **values):
            updates.append(values)

        with patch.object(jobs, "gateway", side_effect=gateway), \
             patch.object(jobs.store, "update_run", side_effect=update_run), \
             patch.object(jobs.benchmark, "execute", return_value={"kind": "fit", "steps": []}):
            jobs._run(98765, {"node": "primary", "settings": {}}, "fit", {}, threading.Event())

        self.assertEqual(calls, ["lab-acquire", "lab-release"])
        self.assertEqual(updates[-1]["state"], "done")
        self.assertEqual(updates[-1]["result"]["restored_deployments"], [])
        self.assertIsInstance(updates[-1]["result"]["release_seconds"], float)


    def test_failed_benchmark_writes_one_structured_log_line(self):
        def gateway(action, body):
            return {"unloaded": []} if action == "lab-acquire" else {"restored": []}

        stderr = io.StringIO()
        with patch.object(jobs, "gateway", side_effect=gateway), \
             patch.object(jobs.store, "update_run"), \
             patch.object(jobs.benchmark, "execute", side_effect=RuntimeError("server did not load")), \
             redirect_stderr(stderr):
            jobs._run(98766, {"node": "primary", "settings": {}}, "fit", {}, threading.Event())

        lines = stderr.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {"event": "benchmark_failed", "run_id": 98766, "kind": "fit",
                                                "node": "primary", "error": "server did not load"})


class GGUFTest(unittest.TestCase):
    def test_cached_curve_stops_when_prefix_is_not_reused(self):
        checkpoints = []

        class ReadyServer:
            base = "http://localhost:1234"
            load_seconds = 0

            def __init__(self, *_args):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def mark(self):
                return None

            def peaks(self, _mark):
                return {}

        def response(*_args):
            return {"answer": "okay", "prompt_tokens": 1000,
                    "cached_tokens": 0, "new_prefill_tokens": 1000}

        with patch.object(benchmark.psutil, "process_iter", return_value=[]), \
             patch.object(benchmark, "Server", ReadyServer), \
             patch.object(benchmark, "_prompt", return_value="test prompt"), \
             patch.object(benchmark, "_request_with_prefill_progress", side_effect=response):
            with self.assertRaisesRegex(RuntimeError, "reused only 0 prompt tokens"):
                benchmark.execute({"context_size": 4096, "model_path": "models/test.gguf"},
                                  "curve", {"steps": 2, "output_tokens": 32, "run_id": 1},
                                  lambda value: checkpoints.append(dict(value, steps=list(value["steps"]))),
                                  lambda: False, Path.cwd())
        self.assertEqual(len(checkpoints[-1]["steps"]), 2)

    def test_curve_reports_prefill_before_first_response(self):
        checkpoint_seen = threading.Event()
        checkpoints = []

        def request(*_args, **_kwargs):
            self.assertTrue(checkpoint_seen.wait(timeout=1))
            return {"generated_tokens": 1}

        def emit(value):
            checkpoints.append(dict(value))
            checkpoint_seen.set()

        server = SimpleNamespace(base="http://localhost:1234")
        slots = SimpleNamespace(json=lambda: [{"id": 0, "n_prompt_tokens": 2048}])
        with patch.object(benchmark, "_request", side_effect=request), \
             patch.object(benchmark.requests, "get", return_value=slots), \
             patch.object(benchmark, "_pause", side_effect=lambda *_: time.sleep(0.005)):
            response = benchmark._request_with_prefill_progress(
                server, "test", [], 1, {}, emit, lambda: False)
        self.assertEqual(response["generated_tokens"], 1)
        self.assertEqual(checkpoints[0]["current_prefill_tokens"], 2048)

    def test_memory_snapshot_reports_both_sides_of_each_capacity(self):
        ram = SimpleNamespace(total=32 * 2**30, available=12 * 2**30)
        pagefile = SimpleNamespace(total=48 * 2**30, used=2 * 2**30,
                                   free=46 * 2**30)
        gpu = SimpleNamespace(returncode=0, stdout="4096, 24576\n")
        with patch.object(benchmark.psutil, "virtual_memory", return_value=ram), \
             patch.object(benchmark.psutil, "swap_memory", return_value=pagefile), \
             patch.object(benchmark.subprocess, "run", return_value=gpu):
            memory = benchmark.snapshot()
        self.assertEqual((memory["ram_used_mib"], memory["ram_available_mib"]),
                         (20480, 12288))
        self.assertEqual((memory["pagefile_used_mib"], memory["pagefile_free_mib"]),
                         (2048, 47104))
        self.assertEqual((memory["gpu_used_mib"], memory["gpu_free_mib"]),
                         (4096, 20480))

    def test_memory_peaks_only_include_the_current_turn(self):
        def sample(used):
            return {"ram_used_mib": used, "ram_available_mib": 32000 - used,
                    "ram_total_mib": 32000,
                    "pagefile_used_mib": used, "pagefile_free_mib": 48000 - used,
                    "pagefile_total_mib": 48000,
                    "gpu_used_mib": used, "gpu_free_mib": 24000 - used,
                    "gpu_total_mib": 24000}

        server = benchmark.Server({}, 4096, 1, Path.cwd(), lambda: False,
                                  Path("unused.log"))
        server.at_ready = sample(100)
        server.samples = [sample(900)]
        with patch.object(benchmark, "snapshot", side_effect=[sample(200), sample(400)]):
            mark = server.mark()
            server.samples.append(sample(300))
            peaks = server.peaks(mark)
        self.assertEqual(peaks["max_ram_used_mib"], 400)
        self.assertEqual(peaks["min_ram_available_mib"], 31600)
        self.assertEqual(peaks["max_gpu_used_mib"], 400)
        self.assertEqual(peaks["ram_total_mib"], 32000)
        with patch.object(benchmark, "snapshot", return_value=sample(400)):
            load_peaks = server.peaks()
        self.assertEqual(load_peaks["max_ram_used_mib"], 900)

    def test_metadata_without_loading_tensors(self):
        def string(value):
            encoded = value.encode()
            return struct.pack("<Q", len(encoded)) + encoded

        fields = [
            string("general.name") + struct.pack("<I", 8) + string("Example"),
            string("general.architecture") + struct.pack("<I", 8) + string("test"),
            string("test.context_length") + struct.pack("<II", 4, 65536),
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "example.gguf"
            path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(fields)) + b"".join(fields))
            metadata = gguf.inspect(path)
            self.assertEqual(metadata["name"], "Example")
            self.assertEqual(metadata["advertised_context"], 65536)
            with path.open("ab") as stream:
                stream.write(string("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 1_000_001))
            data = path.read_bytes()
            path.write_bytes(data[:16] + struct.pack("<Q", 4) + data[24:])
            self.assertEqual(gguf.inspect(path, quick=True)["advertised_context"], 65536)

    def test_benchmark_flags_match_saved_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "models").mkdir()
            (root / "runtime").mkdir()
            (root / "models/test.gguf").touch()
            (root / "runtime/llama-server.exe").touch()
            settings = {"model_path": "models/test.gguf",
                        "runtime_path": "runtime/llama-server.exe", "gpu_layers": 99,
                        "kv_cache_type": "q8_0", "kv_offload": False,
                        "parallel": 2, "reasoning_budget": -1,
                        "kv_use_unified": True, "kv_unified_per_slot": 4096}
            command = benchmark._command(settings, 8192, 2, 8125, root)
            self.assertIn("-nkvo", command)
            self.assertEqual(command[command.index("-np") + 1], "2")
            self.assertEqual(command[command.index("--reasoning-budget") + 1], "-1")
            self.assertIn("-kvu", command)
            self.assertEqual(command[command.index("--kv-unified-per-slot") + 1], "4096")

    def test_fit_binary_search_narrows_to_eight_thousand_tokens(self):
        tested = []
        current = {"context": 0, "limit": 200000}

        class FakeServer:
            def __init__(self, settings, context, slots, root, cancel, log):
                self.context = context
                self.load_seconds = 1

            def __enter__(self):
                current["context"] = self.context
                tested.append(self.context)
                return self

            def __exit__(self, *_):
                pass

            def peaks(self):
                return {"min_ram_available_mib": 2000, "max_pagefile_used_mib": 0,
                        "max_gpu_used_mib": 1000}

        def memory():
            return {"ram_available_mib": 2000 if current["context"] <= current["limit"] else 500,
                    "pagefile_used_mib": 0, "gpu_used_mib": 1000, "gpu_total_mib": 4000}

        with tempfile.TemporaryDirectory() as folder, \
             patch.object(benchmark.psutil, "process_iter", return_value=[]), \
             patch.object(benchmark, "Server", FakeServer), \
             patch.object(benchmark, "snapshot", side_effect=memory), \
             patch.object(benchmark, "_pause"):
            result = benchmark.execute({"context_size": 1048576, "parallel": 1,
                                        "model_path": "models/test.gguf"},
                                       "fit", {"run_id": 1, "max_context": 1048576},
                                       lambda _: None, lambda: False, folder)
            self.assertEqual(tested, [1048576, 524288, 262144, 131072,
                                      196608, 229376, 212992, 204800])
            self.assertEqual(result["best_context"], 196608)
            self.assertEqual(result["upper_failure_context"], 204800)
            self.assertEqual(result["remaining_gap_tokens"], 8192)

            tested.clear()
            current["limit"] = 1048576
            result = benchmark.execute({"context_size": 1048576, "parallel": 1,
                                        "model_path": "models/test.gguf"},
                                       "fit", {"run_id": 2, "max_context": 1048576},
                                       lambda _: None, lambda: False, folder)
            self.assertEqual(tested, [1048576])
            self.assertEqual(result["best_context"], 1048576)

            tested.clear()
            current["limit"] = 0
            result = benchmark.execute({"context_size": 8192, "parallel": 1,
                                        "model_path": "models/test.gguf"},
                                       "fit", {"run_id": 3, "max_context": 8192},
                                       lambda _: None, lambda: False, folder)
            self.assertEqual(tested, [8192, 4096, 2048, 1024])
            self.assertIsNone(result["best_context"])
            self.assertEqual(result["upper_failure_context"], 1024)


if __name__ == "__main__":
    unittest.main()
