"""Inference protocol adapters. Routing and process ownership live elsewhere.

Adapters receive gateway I/O explicitly so they can be tested without a GPU or
model installation. Model names and effort mappings belong to saved profiles.
"""
import json
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import service_adapters, worker_profiles


@dataclass
class BackendIO:
    root: Path
    request: object
    closed: object
    model_ids: object


def profile_settings(row, root):
    """Read engine selection from an existing profile; legacy routes use llama."""
    relative = row.get("profile")
    if not relative and row.get("manager") == "primary":
        relative = "config.json"
    if not relative:
        return {}
    path = (Path(root) / relative).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError("Runtime profile escapes installation")
    if not path.is_file():
        # External endpoints and legacy registry fixtures need no local file.
        return {}
    return json.loads(path.read_text(encoding="utf-8-sig"))


def llama_cache_args(settings):
    """Bounded native loader/cache options; never accept arbitrary CLI text."""
    args = []
    if "lazy_mode" in settings:
        mode = settings["lazy_mode"]
        if mode not in ("auto", "on", "off"):
            raise ValueError("lazy_mode must be auto, on or off")
        args += ["--lazy-mode", mode]
    if "moe_cache_mib" in settings:
        size = settings["moe_cache_mib"]
        if type(size) is not int or size < 0:
            raise ValueError("moe_cache_mib must be a nonnegative integer")
        args += ["--moe-cache-mib", str(size)]
    if "cpu_tensor_patterns" in settings:
        patterns = settings["cpu_tensor_patterns"]
        if (not isinstance(patterns, list) or len(patterns) > 32 or
                any(not isinstance(p, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]{0,127}", p)
                    for p in patterns)):
            raise ValueError("cpu_tensor_patterns needs at most 32 simple tensor-name patterns")
        if patterns:
            args += ["-ot", ",".join(p + "=CPU" for p in patterns)]
    return args


class LlamaRuntime:
    name = "llama.cpp"

    def validate(self, settings, root):
        llama_cache_args(settings)
        if "no_content_logging" in settings and type(settings["no_content_logging"]) is not bool:
            raise ValueError("no_content_logging must be a boolean")
        if "mmap_prefetch" in settings and type(settings["mmap_prefetch"]) is not bool:
            raise ValueError("mmap_prefetch must be a boolean")
        if "working_set_limit_mib" in settings:
            limit = settings["working_set_limit_mib"]
            if type(limit) is not int or limit < 1 or settings.get("load_mode") != "mmap":
                raise ValueError("Working-set limit needs positive MiB and file-backed mmap loading")
        for field in ("batch_size", "ubatch_size"):
            if field in settings and (type(settings[field]) is not int or settings[field] < 1):
                raise ValueError(f"{field} must be a positive integer")
        if settings.get("spec_type", "none") not in ("none", "draft-mtp"):
            raise ValueError("Unsupported profile speculative decoding mode")
        if "spec_draft_n_max" in settings:
            length = settings["spec_draft_n_max"]
            if settings.get("spec_type") != "draft-mtp" or type(length) is not int or not 1 <= length <= 16:
                raise ValueError("MTP draft length must be an integer from 1 to 16 with draft-mtp enabled")
        if "mmproj_offload" in settings and type(settings["mmproj_offload"]) is not bool:
            raise ValueError("Vision projector offload must be a boolean")
        if "kv_unified_per_slot" in settings:
            slots = settings.get("parallel", 1)
            per_slot = settings["kv_unified_per_slot"]
            if (settings.get("kv_use_unified") is not True or type(slots) is not int or slots < 1 or
                    type(per_slot) is not int or per_slot < 1024 or
                    per_slot * slots != settings["context_size"]):
                raise ValueError("Unified KV slot limit must match total context")

    def model_ids(self, row, io):
        if io.closed(row):
            return set()
        if row["manager"] == "external":
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                    row["base_url"] + "/v1/models", timeout=2) as response:
                models = json.load(response)
        else:
            models = io.request(row, "/v1/models")
        return {item.get("id") for item in models.get("data", [])}

    def ready(self, row, io):
        if row["model"] not in io.model_ids(row):
            return False
        if row["manager"] == "secondary-fast-chat":
            # Compatibility with the reviewed, measured secondary bridge.
            slots = io.request(row, "/slots")
            expected = worker_profiles.select_fast_chat(row["context"])
            return (isinstance(slots, list) and len(slots) == expected["parallel"] and
                    all(slot.get("n_ctx") == row["context"] for slot in slots))
        return True

    def busy(self, row, io):
        return any(item.get("is_processing") for item in io.request(row, "/slots"))

    def capacity(self, row, root):
        settings = profile_settings(row, root)
        value = settings.get('parallel', 1) if settings else None
        return value if type(value) is int and value > 0 else None

    def progress(self, row, io):
        slots = io.request(row, '/slots', timeout=1)
        if not isinstance(slots, list):
            return None
        scalar = lambda value: value if type(value) is int else None
        return tuple((scalar(item.get('id')), scalar(item.get('id_task')), scalar(item.get('n_prompt_tokens_processed')),
                      tuple(scalar(token.get('n_decoded')) for token in item.get('next_token') or [] if isinstance(token, dict)))
                     for item in slots if isinstance(item, dict) and item.get('is_processing'))


class QuestWendRuntime(LlamaRuntime):
    name = "questwend"

    def capacity(self, row, root):
        return 1

    def validate(self, settings, root):
        from . import questwend_profile
        questwend_profile.validate(settings)
        questwend_profile.cache_arguments(settings, root)

    def model_ids(self, row, io):
        identities = super().model_ids(row, io)
        settings = profile_settings(row, io.root)
        if settings.get("served_model_id") in identities:
            identities.add(row["model"])
        return identities

    def busy(self, row, io):
        from .questwend_profile import busy
        return busy(row)

    def progress(self, row, io):
        if row['node'] != 'primary' or not row.get('deployment_id'):
            return None
        path = Path(io.root) / 'logs/deployments' / row['deployment_id'] / 'model.stderr.log'
        with path.open('rb') as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - 16384))
            text = stream.read().decode('utf-8', 'replace')
        markers = re.findall(r'\[([\d:]+)\] (prefill \d+/\d+|gen \d+ tok)', text)
        return tuple(markers[-1]) if markers else None


class ServiceRuntime:
    name = "service"

    def ready(self, row, io):
        if io.closed(row):
            return False
        if row["manager"] == "image-process":
            return service_adapters._get(row, "/health").get("status") == "ready"
        return service_adapters.ready(row)

    def busy(self, row, io):
        if row["manager"] == "image-process":
            health = service_adapters._get(row, "/health")
            if type(health.get("busy")) is not bool:
                raise RuntimeError("Image service busy state unavailable; refusing unload")
            return health["busy"]
        return service_adapters.busy(row)


ENGINES = {"llama.cpp": LlamaRuntime(), "questwend": QuestWendRuntime()}
SERVICE = ServiceRuntime()


def for_settings(settings):
    name = settings.get("runtime_kind", "llama.cpp")
    if name not in ENGINES:
        raise ValueError("Unsupported runtime kind: " + str(name))
    return ENGINES[name]


def for_row(row, root):
    if row.get("kind", "chat") != "chat":
        return SERVICE
    return for_settings(profile_settings(row, root))


def validate_profile(settings, root):
    """Validate a saved chat profile before persistence or any process changes."""
    common = {"model", "model_path", "runtime_path", "runtime_kind", "node_id", "agent_id",
              "host", "port", "context_size", "parallel", "threads", "reasoning_budget",
              "kv_cache_type", "max_tokens", "timeout_seconds", "temperature", "fit", "min_available_ram_mb"}
    llama = {"mmproj_path", "gpu_layers", "load_mode", "cache_ram_mb", "ctx_checkpoints", "n_cpu_moe",
             "kv_use_unified", "kv_unified_per_slot", "kv_offload", "backend",
             "spec_type", "spec_draft_n_max", "mmproj_offload", "batch_size", "ubatch_size", "no_content_logging",
             "mmap_prefetch", "working_set_limit_mib", "lazy_mode", "moe_cache_mib", "cpu_tensor_patterns"}
    questwend = {"runtime_options", "runtime_environment", "served_model_id"}
    adapter = for_settings(settings)
    allowed = common | (questwend if adapter.name == "questwend" else llama)
    if set(settings) - allowed or not {"model_path", "node_id", "host", "port", "context_size"} <= set(settings):
        raise ValueError("Unsupported or missing profile settings")
    if settings["host"] != "127.0.0.1" or type(settings["port"]) is not int or not 1024 <= settings["port"] <= 65535:
        raise ValueError("Profile must use a valid loopback port")
    slots = settings.get("parallel", 1)
    total = settings["context_size"]
    if type(slots) is not int or slots < 1 or type(total) is not int or total < 1024 * slots or total % slots:
        raise ValueError("Invalid parallel context")
    if "threads" in settings and (type(settings["threads"]) is not int or settings["threads"] < 1):
        raise ValueError("CPU threads must be a positive integer")
    for field in ("model_path", "mmproj_path", "runtime_path"):
        if field in settings and (not isinstance(settings[field], str) or not settings[field] or
                not (Path(root) / settings[field]).resolve().is_relative_to(Path(root).resolve())):
            raise ValueError("Profile asset path escapes repo")
    adapter.validate(settings, root)
