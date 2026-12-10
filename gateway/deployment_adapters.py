"""Process transports for gateway-managed deployments.

No alias selection, eviction policy or engine protocol belongs here. The legacy
secondary bridge remains a compatibility transport until its profiles migrate.
"""
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Context:
    root: Path
    script: object
    launch_profile: object
    bridge: object
    owned: object
    ready: object = None
    ensure: object = None
    owner_name: object = None
    clear_owned: object = None


@dataclass
class Started:
    instance: dict
    created: bool


def listening_pid(port):
    """Return the PID listening on a local TCP port, or None when the port is free."""
    import psutil
    for connection in psutil.net_connections(kind="tcp"):
        if connection.status == psutil.CONN_LISTEN and connection.laddr and connection.laddr.port == port:
            return connection.pid
    return None


class LocalProcess:
    probe_unready = False
    can_switch_unowned = False

    def connect(self, name, row):
        pass

    def instance(self, name, row, context):
        import psutil
        folder = context.root / "state"
        if row["manager"] == "local":
            folder = folder / "deployments" / name
        record = folder / "model.pid"
        if not record.is_file():
            return None
        try:
            process = psutil.Process(int(record.read_text(encoding="ascii").strip()))
            launch = context.root / "state/launch" / (name + ".json")
            source = launch if launch.is_file() else context.root / row.get("profile", "config.json")
            settings = json.loads(source.read_text(encoding="utf-8-sig"))
            expected = (context.root / settings["runtime_path"]).resolve()
            if Path(process.exe()).resolve() != expected:
                raise RuntimeError("Recorded PID belongs to another executable; refusing ownership")
            args = process.cmdline()
            model = str((context.root / settings["model_path"]).resolve())
            if not any(args[index] in ("-m", "--model") and
                       Path(args[index + 1]).resolve() == Path(model)
                       for index in range(len(args) - 1)):
                raise RuntimeError("Recorded process serves another model; refusing ownership")
            return {"pid": process.pid, "started": process.create_time()}
        except psutil.NoSuchProcess:
            return None

    def start(self, name, row, context):
        existing = self.instance(name, row, context)
        if existing:
            if context.owned().get(name) != existing:
                raise RuntimeError("Existing model process is not gateway-owned")
            return Started(existing, False)
        path = context.launch_profile(name, row)
        settings = json.loads((context.root / path).read_text(encoding="utf-8-sig"))
        if settings.get("model") != row["model"]:
            raise RuntimeError("Profile differs; activate a matching saved profile first")
        holder = listening_pid(settings["port"])
        if holder is not None:
            raise RuntimeError(f"Model port {settings['port']} is already in use by PID {holder}; if another "
                               "installation owns it, set service_ports.model_base in this config.json")
        options = ("-DeploymentId", name) if row["manager"] == "local" else ()
        context.script("start-model.ps1", "-ConfigFile", path, *options)
        instance = self.instance(name, row, context)
        if not instance:
            raise RuntimeError("Model launcher returned without a running process")
        return Started(instance, True)

    def stop(self, name, row, context):
        options = ("-DeploymentId", name) if row["manager"] == "local" else ()
        # Use the original launch snapshot, not a newly selected configuration.
        path = context.root / "state/launch" / (name + ".json")
        relative = path.relative_to(context.root).as_posix() if path.is_file() else context.launch_profile(name, row)
        context.script("stop-model.ps1", "-ConfigFile", relative, *options)


class RemoteProcess:
    probe_unready = False
    can_switch_unowned = False

    def connect(self, name, row):
        if row["node"] == "secondary":
            from . import remote
            remote.tunnel(name, row)

    def action(self, command, name, row):
        from . import remote
        return remote.action(command, name, row)

    def instance(self, name, row, context):
        return self.action("status", name, row)["instance"]

    def start(self, name, row, context):
        from . import remote
        existing = self.instance(name, row, context)
        if existing and context.owned().get(name) != existing:
            raise RuntimeError("Existing service process is not gateway-owned")
        if not existing:
            self.action("start", name, row)
        instance = self.instance(name, row, context)
        if not instance:
            raise RuntimeError("Service launcher returned without a running process")
        receipt = Started(instance, not existing)
        try:
            if row["node"] == "secondary":
                remote.tunnel(name, row)
        except Exception:
            if receipt.created and self.instance(name, row, context) == receipt.instance:
                self.action("stop", name, row)
            raise
        return receipt

    def stop(self, name, row, context):
        from . import remote
        self.action("stop", name, row)
        if row["node"] == "secondary":
            remote.stop_tunnel(name, row)


class ServiceProcess(RemoteProcess):
    probe_unready = True

    def action(self, command, name, row):
        from . import image_process
        return image_process.action(command, name, row)


class SecondaryBridge:
    probe_unready = False
    can_switch_unowned = True

    def claim_session(self, alias, owner, name, row, context):
        agent = row["manager"].removeprefix("secondary-")
        if context.ready(row):
            current = context.bridge("status")
            if current.get("managed") and current.get("owner") == owner:
                return {"ready": True, "alias": alias, "owner": owner}
            if current.get("managed") and not str(current.get("owner", "")).startswith("gateway-"):
                raise RuntimeError("Worker belongs to another OpenCode session")
            if not current.get("managed"):
                options = ["--owner", owner]
                if agent == "fast-chat":
                    options.extend(("--context", str(row["context"])))
                context.bridge("ensure", agent, *options)
                return {"ready": True, "alias": alias, "owner": owner}
        else:
            context.ensure(name)
        current = context.bridge("status")
        gateway_owner = current.get("owner")
        if not isinstance(gateway_owner, str) or not gateway_owner.startswith("gateway-"):
            raise RuntimeError("Gateway lease unavailable for transfer")
        owned_name = context.owner_name(name, row)
        context.bridge("transfer", "--from-owner", gateway_owner, "--owner", owner)
        if owned_name:
            context.clear_owned(owned_name, False)
        return {"ready": True, "alias": alias, "owner": owner}

    def instance(self, name, row, context):
        state = context.bridge("status")
        if not state.get("session"):
            return None
        return {"session": state.get("session"), "owner": state.get("owner")}

    def start(self, name, row, context):
        options = ["--owner", "gateway-" + name]
        if row["manager"] == "secondary-fast-chat":
            options.extend(("--context", str(row["context"])))
        result = context.bridge("ensure", row["manager"].removeprefix("secondary-"), *options)
        if not result.get("ready"):
            raise RuntimeError("Secondary worker did not become ready")
        instance = self.instance(name, row, context)
        if not instance:
            raise RuntimeError("Secondary bridge returned no process identity")
        return Started(instance, True)

    def stop(self, name, row, context):
        context.bridge("release", "--owner", "gateway-" + name)


LOCAL = LocalProcess()
REMOTE = RemoteProcess()
SERVICE = ServiceProcess()
BRIDGE = SecondaryBridge()


class ExternalProcess:
    probe_unready = False
    can_switch_unowned = False


EXTERNAL = ExternalProcess()
TRANSPORTS = {"primary": LOCAL, "local": LOCAL, "secondary-local": REMOTE,
              "image-process": SERVICE, "service-process": SERVICE,
              "secondary-fast-chat": BRIDGE, "secondary-secondary-reasoning": BRIDGE,
              "secondary-code-helper": BRIDGE, "external": EXTERNAL}


def for_row(row):
    try:
        return TRANSPORTS[row["manager"]]
    except KeyError as error:
        raise ValueError("Unsupported managed process transport") from error


def stop_owned(name, row, context, expected):
    """Revalidate PID plus creation time (or remote identity) immediately before stop."""
    adapter = for_row(row)
    observed = adapter.instance(name, row, context)
    if observed is None:
        return
    if not expected or observed != expected:
        raise RuntimeError("Worker instance changed; refusing stop")
    adapter.stop(name, row, context)


def profile_update(row, target, path, root):
    """Validate transport compatibility without changing the live registry."""
    from . import worker_profiles
    slots = target.get("parallel", 1)
    total = target.get("context_size")
    if (type(slots) is not int or slots < 1 or type(total) is not int or
            total < 1024 * slots or total % slots):
        raise ValueError("Invalid parallel context")
    manager = row["manager"]
    if manager not in ("primary", "local", "secondary-local", "secondary-fast-chat", "secondary-secondary-reasoning"):
        raise ValueError("Profile activation is not supported for this deployment")
    if manager == "secondary-local" and target.get("backend", "gpu") not in ("cpu", "gpu"):
        raise ValueError("Unsupported secondary backend")
    updated = dict(row, model=target["model"], context=total // slots,
                   profile=path.relative_to(root).as_posix())
    if manager == "secondary-fast-chat":
        measured = worker_profiles.build("fast-chat", total // slots)
        if (slots != measured["parallel"] or total != measured["context_size"] or
                target["model"] != measured["model"]):
            raise ValueError("Secondary Fast chat preset must match a measured slot profile")
        worker_profiles.for_route("fast-chat", updated)
    elif manager == "secondary-secondary-reasoning":
        worker_profiles.for_route("secondary-reasoning", updated)
    return updated


def profile_port(row, root):
    from urllib.parse import urlsplit
    if row["manager"] == "secondary-local":
        return json.loads((root / row["profile"]).read_text(encoding="utf-8-sig"))["port"]
    if row["manager"].startswith("secondary-"):
        return row["remote_port"]
    return urlsplit(row["base_url"]).port


def current_profile(name, row, root, database):
    from control import store
    from . import nodes, worker_profiles
    saved = store.deployment_configuration(database, name)
    if saved:
        profile = dict(saved["settings"])
    elif row["manager"] in ("local", "secondary-local", "primary"):
        source = root / ("config.json" if row["manager"] == "primary" else row["profile"])
        profile = json.loads(source.read_text(encoding="utf-8-sig"))
    else:
        from importlib.util import module_from_spec, spec_from_file_location
        spec = spec_from_file_location("local_agent_profile", root / "scripts/local-agent.py")
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        node = next(item for item in module.nodes() if item["id"] == nodes.identity("secondary", root))
        original = module.remote_config(node)
        profile = worker_profiles.for_route(row["manager"].removeprefix("secondary-"), row, original)
    if "model_path" in profile:
        profile["model"] = Path(profile["model_path"]).stem
    return profile


def write_launch_profile(name, row, root, database):
    settings = current_profile(name, row, root, database)
    target = root / "state/launch" / (name + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    temporary.replace(target)
    return target.relative_to(root).as_posix()
