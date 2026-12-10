"""Operator CLI for the control service. JSON output is stable for local agents."""

import argparse
import base64
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway import service_ports  # noqa: E402

CONTROL = service_ports.url("control")


def request(path, data=None):
    key = (ROOT / "state/gateway-admin-key.txt").read_text(encoding="ascii").strip()
    req = urllib.request.Request(
        CONTROL + path,
        data=json.dumps(data).encode() if data is not None else None,
        method="POST" if data is not None else "GET",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=900) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            message = json.load(error)["error"]["message"]
        except (ValueError, KeyError):
            message = str(error)
        raise RuntimeError(message) from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    summaries = {"doctor": "Check this installation's services; checked URLs go to stderr",
                 "status": "Show deployments, aliases, ports and load state",
                 "models": "List imported model files", "aliases": "List published aliases",
                 "benchmarks": "List benchmark runs"}
    for name in ("doctor", "overview", "status", "request-status", "inventory", "models",
                 "benchmarks", "image-deployments", "image-benchmarks", "image-baseline", "icons", "aliases"):
        sub.add_parser(name, help=summaries.get(name))
    sub.add_parser('clients', help='List named API clients without credentials')
    key_create = sub.add_parser('client-key-create', help='Issue a named API key into a new private file')
    key_create.add_argument('name', help='Client name, shown in request logs and queues')
    key_create.add_argument('--output', type=Path, required=True, help='New key file, e.g. ./private/my-app.key')
    sub.add_parser('client-key-revoke', help='Revoke a named API key').add_argument('name')
    alias_show = sub.add_parser("alias-show", help="Show the stored settings for one alias")
    expert_snapshot = sub.add_parser("expert-snapshot", help="Read expert tiers and observations without loading a model")
    expert_snapshot.add_argument("alias")
    expert_snapshot.add_argument("--layer", type=int, default=0)
    debug_mode = sub.add_parser("expert-debug-mode", help="Lease optional expert capture for up to 30 seconds")
    debug_mode.add_argument("alias")
    debug_mode.add_argument("mode", choices=("off", "overview", "detailed"))
    debug_mode.add_argument("--viewer", default="operator-cli")
    debug_suspend = sub.add_parser("expert-debug-suspend", help="Disable browser expert capture during benchmarks")
    debug_suspend.add_argument("alias")
    debug_suspend.add_argument("state", choices=("on", "off"))
    debug_snapshot = sub.add_parser("expert-debug-snapshot", help="Read all-layer expert placement")
    debug_snapshot.add_argument("alias")
    debug_events = sub.add_parser("expert-debug-events", help="Read bounded detailed expert events")
    debug_events.add_argument("alias")
    debug_events.add_argument("--since", type=int, default=0)
    alias_show.add_argument("name")
    alias_set = sub.add_parser("alias-set", help="Create or partially edit any alias type from JSON")
    alias_set.add_argument("name")
    alias_set.add_argument("changes_json", type=Path)
    configurations = sub.add_parser("configurations")
    configurations.add_argument("--model-sha256")
    file_list = sub.add_parser("model-files")
    file_list.add_argument("--node", choices=("primary", "secondary"), default="primary")
    model_import = sub.add_parser("model-import", help="Register a GGUF already in models/ and print its SHA-256")
    model_import.add_argument("node", choices=("primary", "secondary"))
    model_import.add_argument("filename", help="File name inside models/, not a path")
    model_download = sub.add_parser("model-download")
    model_download.add_argument("node", choices=("primary", "secondary"))
    model_download.add_argument("url")
    model_download.add_argument("filename")
    download_status = sub.add_parser("download-status")
    download_status.add_argument("id")
    config = sub.add_parser("config-save", help="Save launch settings for an imported model; prints the configuration id")
    config.add_argument("node", choices=("primary", "secondary"))
    config.add_argument("model_sha256", help="SHA-256 printed by model-import")
    config.add_argument("settings_json", type=Path,
                        help="Launch settings (fields as in config/node.example.json); keep it under private/")
    config_show = sub.add_parser("config-show")
    config_show.add_argument("id", type=int)
    config_revise = sub.add_parser("config-revise", help="Save a revised version of a chat configuration")
    config_revise.add_argument("id", type=int)
    config_revise.add_argument("changes_json", type=Path, help="JSON object of settings to change; null removes a field")
    config_delete = sub.add_parser("config-delete", help="Delete an untested, unpublished configuration")
    config_delete.add_argument("id", type=int)
    run = sub.add_parser("benchmark-run", help="Measure a configuration; needs no other llama.cpp server running")
    run.add_argument("configuration_id", type=int)
    run.add_argument("kind", choices=("fit", "curve", "full", "parallel"))
    run.add_argument("--options-json", type=Path)
    run_show = sub.add_parser("benchmark-status", help="Show a benchmark run's progress, result or error")
    run_show.add_argument("id", type=int)
    run_cancel = sub.add_parser("benchmark-cancel")
    run_cancel.add_argument("id", type=int)
    image_run = sub.add_parser("image-benchmark-run", help="Measure warm image generation at selected square sizes")
    image_run.add_argument("alias")
    image_run.add_argument("--sizes", default="512,768,1024,1536,2048")
    image_run.add_argument("--prompt")
    image_run.add_argument("--repetitions", type=int, default=1)
    image_run.add_argument("--continue-on-failure", action="store_true")
    image_status = sub.add_parser("image-benchmark-status")
    image_status.add_argument("id", type=int)
    image_cancel = sub.add_parser("image-benchmark-cancel")
    image_cancel.add_argument("id", type=int)
    publish = sub.add_parser("publish", help="Create or update the deployment and alias for a saved configuration")
    publish.add_argument("configuration_id", type=int)
    publish.add_argument("alias", help="Name applications request, e.g. my-chat")
    publish.add_argument("--description")
    publish.add_argument("--minimum-context", type=int,
                         help="Smallest context the alias guarantees; at most the configuration's context")
    publish.add_argument("--output-limit", type=int)
    publish.add_argument("--thinking-budget-tokens", type=int)
    publish.add_argument("--sprite")
    publish.add_argument("--default", action="store_true")
    upload = sub.add_parser("icon-upload")
    upload.add_argument("name")
    upload.add_argument("png", type=Path)
    for command in ("load", "unload", "delete-alias", "alias-delete"):
        sub.add_parser(command).add_argument("alias")
    sub.add_parser("delete-deployment").add_argument("deployment")
    alias = sub.add_parser("alias")
    alias.add_argument("name")
    alias.add_argument("deployment")
    alias.add_argument("--description", required=True)
    alias.add_argument("--minimum-context", type=int)
    alias.add_argument("--output-limit", type=int)
    alias.add_argument("--thinking-budget-tokens", type=int)
    alias.add_argument("--openchamber-tools", action=argparse.BooleanOptionalAction, default=None)
    alias.add_argument("--sprite")
    alias.add_argument("--default", action="store_true")
    alias.add_argument("--previous-alias")
    alias.add_argument("--alternate", action="append", default=[])
    alias.add_argument("--default-for", action="append", default=[])
    alias.add_argument("--intelligence-index", type=int)
    alias.add_argument("--intelligence-estimated", action="store_true")
    alias.add_argument("--intelligence-source")
    alias.add_argument("--speed-start-tps", type=float)
    alias.add_argument("--speed-end-tps", type=float)
    alias.add_argument("--speed-basis")
    alias.add_argument("--speed-source")
    runtime_check = sub.add_parser("runtime-check", help="Verify a local saved runtime installation without loading weights")
    runtime_check.add_argument("profile")
    profile = sub.add_parser("save-profile", help="Save launch settings as a named profile")
    profile.add_argument("name")
    profile.add_argument("settings_json", type=Path)
    activate = sub.add_parser("activate-profile")
    activate.add_argument("deployment")
    activate.add_argument("profile")
    trial = sub.add_parser("test-profile")
    trial.add_argument("deployment")
    trial.add_argument("profile")
    trial.add_argument("--max-tokens", type=int, default=256)
    register = sub.add_parser("register-deployment", help="Register a deployment from a saved profile")
    register.add_argument("name")
    register.add_argument("profile", help="Name of a profile saved with save-profile, not a file path")
    register.add_argument("resource_group", help="For example primary-gpu or primary-cpu")
    register.add_argument("--node", choices=("primary", "secondary"), default="primary")
    register.add_argument("--local-port", type=int)
    register.add_argument("--exclusive-node", action="store_true")
    resources = sub.add_parser("resources")
    resources.add_argument("deployment")
    resources.add_argument("--ram-required-mb", type=int)
    resources.add_argument("--vram-required-mb", type=int)
    resources.add_argument("--exclusive-node", action="store_true")
    reasoning = sub.add_parser("reasoning-efforts", help="Set deployment effort mappings and default budgets")
    reasoning.add_argument("deployment")
    reasoning.add_argument("changes_json", type=Path,
                           help="JSON object with reasoning_effort_aliases and/or reasoning_budget_by_effort")
    port = sub.add_parser("deployment-port")
    port.add_argument("deployment")
    port.add_argument("local_port", type=int)
    for command in ("profile-template", "service-profile"):
        sub.add_parser(command).add_argument("deployment")
    lease = sub.add_parser("lease-worker")
    lease.add_argument("alias")
    lease.add_argument("owner")
    service = sub.add_parser("register-service")
    service.add_argument("name")
    service.add_argument("model")
    service.add_argument("base_url")
    service.add_argument("kind")
    service.add_argument("node")
    service.add_argument("resource_group")
    service.add_argument("profile_json", type=Path)
    service.add_argument("--adapter")
    service.add_argument("--ram-required-mb", type=int)
    service.add_argument("--vram-required-mb", type=int)
    service.add_argument("--latency-ms", type=float)
    external = sub.add_parser("register-external")
    external.add_argument("name")
    external.add_argument("model")
    external.add_argument("base_url")
    external.add_argument("kind")
    external.add_argument("node")
    external.add_argument("resource_group")
    external.add_argument("--context", type=int)
    external.add_argument("--ram-required-mb", type=int)
    workspace_publish = sub.add_parser("workspace-publish", help="Replace the live dashboard canvas with an HTML file")
    workspace_publish.add_argument("html_file", type=Path)
    sub.add_parser("workspace-clear", help="Clear the live dashboard canvas")
    sub.add_parser("workspace-status", help="Read the live dashboard canvas metadata")
    for command in ("lab-acquire", "lab-release"):
        lab = sub.add_parser(command, help="Reserve or release a node for an isolated native benchmark")
        lab.add_argument("node", choices=("primary", "secondary"))
    replica_manifest = sub.add_parser("replica-manifest", help="Hash and index full local GGUF files for persistent replicas")
    replica_manifest.add_argument("files", nargs="+")
    replica_manifest.add_argument("--output", type=Path, required=True)
    for command in ("replica-verify", "replica-status"):
        replica = sub.add_parser(command)
        replica.add_argument("node", choices=("primary", "secondary"))
        replica.add_argument("manifest_json", type=Path)
    cache_plan = sub.add_parser("rpc-cache-plan", help="Select fixed tensor assignments from a replica manifest")
    cache_plan.add_argument("manifest_json", type=Path)
    cache_plan.add_argument("--pattern", required=True)
    cache_plan.add_argument("--output", type=Path, required=True)
    for command in ("rpc-cache-prepare", "rpc-cache-status"):
        cache = sub.add_parser(command)
        cache.add_argument("node", choices=("primary", "secondary"))
        cache.add_argument("plan_json", type=Path)
        cache.add_argument("--cache-root", default="state/rpc-cache")
        if command == "rpc-cache-prepare":
            cache.add_argument("--helper", default="runtime/rpc-cache/seed_rpc_cache.exe")
    scheduler = sub.add_parser("weight-scheduler-plan", help="Plan static weight-bank placement from verified node replicas")
    scheduler.add_argument("manifest_json", type=Path)
    scheduler.add_argument("specification_json", type=Path)
    scheduler.add_argument("--output", type=Path, required=True)
    for command in ("weight-scheduler-prepare", "weight-scheduler-runtime"):
        sub.add_parser(command).add_argument("plan_json", type=Path)
    args = parser.parse_args(argv)
    try:
        name = args.command
        if name == 'clients':
            result = request('/control/clients')
        elif name == 'client-key-revoke':
            result = request('/control/client-key-revoke', {'name': args.name})
        elif name == 'client-key-create':
            import os
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open('x', encoding='ascii') as output:
                os.chmod(args.output, 0o600)
                issued = request('/control/client-key', {'name': args.name})
                output.write(issued['key'] + '\n')
            result = {'name': issued['name'], 'key_file': str(args.output.resolve()), 'created_at': issued['created_at']}
        elif name in ("lab-acquire", "lab-release"):
            sys.path.insert(0, str(ROOT))
            from control.jobs import gateway
            result = gateway(name, {"node": args.node})
        elif name == "runtime-check":
            sys.path.insert(0, str(ROOT))
            from gateway import diagnostics, registry
            from control import store
            if not registry.NAME.fullmatch(args.profile):
                raise ValueError("Invalid profile name")
            result = diagnostics.check(store.named_profile(registry.DATABASE, args.profile)["settings"], ROOT)
        elif name in ("weight-scheduler-plan", "weight-scheduler-prepare", "weight-scheduler-runtime"):
            sys.path.insert(0, str(ROOT))
            from control import weight_scheduler
            if name == "weight-scheduler-plan":
                manifest = json.loads(args.manifest_json.read_text(encoding="utf-8-sig"))
                specification = json.loads(args.specification_json.read_text(encoding="utf-8-sig"))
                document = weight_scheduler.plan(manifest, specification)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(document, indent=2), encoding="utf-8")
                result = {"plan": str(args.output), "plan_id": document["plan_id"], "usage_bytes": document["usage_bytes"],
                          "groups": len(document["assignments"]), "supports_live_migration": False}
            else:
                document = json.loads(args.plan_json.read_text(encoding="utf-8-sig"))
                result = weight_scheduler.prepare(document) if name == "weight-scheduler-prepare" else weight_scheduler.runtime_options(document)
        elif name in ("replica-manifest", "replica-verify", "replica-status", "rpc-cache-plan", "rpc-cache-prepare", "rpc-cache-status"):
            sys.path.insert(0, str(ROOT))
            from control import replicas
            if name == "replica-manifest":
                document = replicas.create_manifest(args.files)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(document, indent=2), encoding="utf-8")
                result = {"manifest": str(args.output), "model_id": document["model_id"], "total_bytes": document["total_bytes"]}
            elif name in ("replica-verify", "replica-status"):
                document = json.loads(args.manifest_json.read_text(encoding="utf-8-sig"))
                result = replicas.inspect(args.node, document, verify=name == "replica-verify")
            elif name == "rpc-cache-plan":
                document = replicas.assignment_plan(json.loads(args.manifest_json.read_text(encoding="utf-8-sig")), args.pattern)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(document, indent=2), encoding="utf-8")
                result = {"plan": str(args.output), "plan_id": document["plan_id"], "tensors": len(document["assignments"]),
                          "weight_bytes": sum(row["bytes"] for row in document["assignments"])}
            else:
                document = json.loads(args.plan_json.read_text(encoding="utf-8-sig"))
                options = {"cache_root": args.cache_root}
                if name == "rpc-cache-prepare":
                    options["helper"] = args.helper
                result = replicas.on_node(args.node, "prepare_cache" if name == "rpc-cache-prepare" else "cache_status", document, **options)
        elif name in ("workspace-publish", "workspace-clear", "workspace-status"):
            sys.path.insert(0, str(ROOT))
            from dashboard import workspace
            if name == "workspace-publish":
                result = workspace.publish(args.html_file.read_text(encoding="utf-8-sig"))
            elif name == "workspace-clear":
                result = workspace.clear()
            else:
                result = workspace.status()
        elif name == "doctor":
            result = {}
            for service, url in (("control", CONTROL), ("gateway", service_ports.url("gateway")),
                                 ("dashboard", service_ports.url("dashboard")),
                                 ("openchamber", "http://127.0.0.1:3000")):
                # stdout stays the stable JSON; the checked URLs help when several installations share a machine.
                print(f"checking {service} at {url}", file=sys.stderr)
                try:
                    with urllib.request.urlopen(url + "/health", timeout=3) as response:
                        result[service] = response.status == 200
                except (OSError, urllib.error.URLError):
                    result[service] = False
        elif name == "request-status":
            result = request('/control/request-status')
        elif name in ("overview", "status", "inventory"):
            result = request("/overview" if name == "overview" else
                             "/control/status" if name == "status" else "/inventory")
        elif name == "models":
            result = request("/lab/models")
        elif name == "aliases":
            result = request("/control/aliases")
        elif name == "alias-show":
            aliases = request("/control/aliases")
            if args.name not in aliases["aliases"]:
                raise ValueError("Unknown alias")
            result = {"alias": args.name, "kind": aliases["kinds"][args.name],
                      "settings": aliases["aliases"][args.name]}
        elif name == "expert-snapshot":
            result = request("/expert-monitor/snapshot?alias=" + urllib.parse.quote(args.alias) +
                             "&layer=" + str(args.layer))
        elif name == "expert-debug-mode":
            result = request("/expert-debug/mode", {"alias": args.alias,
                             "viewer": args.viewer, "mode": args.mode})
        elif name == "expert-debug-suspend":
            result = request("/expert-debug/suspend", {"alias": args.alias,
                             "suspended": args.state == "on"})
        elif name == "expert-debug-snapshot":
            result = request("/expert-debug/snapshot?alias=" + urllib.parse.quote(args.alias))
        elif name == "expert-debug-events":
            result = request("/expert-debug/events?alias=" + urllib.parse.quote(args.alias) +
                             "&since=" + str(args.since))
        elif name == "alias-set":
            changes = json.loads(args.changes_json.read_text(encoding="utf-8"))
            if not isinstance(changes, dict):
                raise ValueError("Alias changes must be a JSON object")
            if "alias" in changes and changes["alias"] != args.name:
                raise ValueError("Alias in JSON does not match the requested name")
            result = request("/control/alias", {**changes, "alias": args.name})
        elif name == "model-files":
            result = request("/lab/files?node=" + args.node)
        elif name == "model-import":
            result = request("/lab/models/import", {"node": args.node, "name": args.filename})
        elif name == "model-download":
            result = request("/lab/models/download", {"node": args.node, "name": args.filename, "url": args.url})
        elif name == "download-status":
            result = request("/lab/downloads/" + args.id)
        elif name == "configurations":
            suffix = ("?model=" + urllib.parse.quote(args.model_sha256)
                      if args.model_sha256 else "")
            result = request("/lab/configurations" + suffix)
        elif name == "config-save":
            result = request("/lab/configurations", {"node": args.node, "model_sha256": args.model_sha256,
                                                     "settings": json.loads(args.settings_json.read_text(encoding="utf-8"))})
        elif name == "config-show":
            result = request("/lab/configurations/" + str(args.id))
        elif name == "config-revise":
            changes = json.loads(args.changes_json.read_text(encoding="utf-8"))
            if not isinstance(changes, dict):
                raise ValueError("Configuration changes must be a JSON object")
            result = request("/lab/configurations/" + str(args.id) + "/revise", {"changes": changes})
        elif name == "config-delete":
            result = request("/lab/configurations/" + str(args.id) + "/delete", {})
        elif name == "benchmarks":
            result = request("/lab/runs")
        elif name == "image-deployments":
            result = request("/lab/image/deployments")
        elif name == "image-benchmarks":
            result = request("/lab/image/runs")
        elif name == "image-baseline":
            result = request("/lab/image/baseline")
        elif name == "image-benchmark-run":
            body = {"alias": args.alias, "sizes": args.sizes,
                    "repetitions": args.repetitions,
                    "stop_on_failure": not args.continue_on_failure}
            if args.prompt is not None:
                body["prompt"] = args.prompt
            result = request("/lab/image/benchmarks", body)
        elif name == "image-benchmark-status":
            result = request("/lab/image/runs/" + str(args.id))
        elif name == "image-benchmark-cancel":
            result = request("/lab/image/runs/" + str(args.id) + "/cancel", {})
        elif name == "benchmark-run":
            result = request("/lab/benchmarks", {"configuration_id": args.configuration_id,
                                                 "kind": args.kind,
                                                 "options": json.loads(args.options_json.read_text(encoding="utf-8"))
                                                 if args.options_json else {}})
        elif name == "benchmark-status":
            result = request("/lab/runs/" + str(args.id))
        elif name == "benchmark-cancel":
            result = request("/lab/runs/" + str(args.id) + "/cancel", {})
        elif name == "publish":
            body = {"configuration_id": args.configuration_id, "alias": args.alias}
            for field in ("description", "minimum_context", "output_limit",
                          "thinking_budget_tokens", "sprite"):
                value = getattr(args, field)
                if value is not None:
                    body[field] = value
            if args.default:
                body["default"] = True
            result = request("/lab/publish", body)
        elif name == "icons":
            result = request("/lab/icons")
        elif name == "icon-upload":
            result = request("/lab/icons", {"name": args.name,
                                            "png_base64": base64.b64encode(args.png.read_bytes()).decode("ascii")})
        elif name in ("load", "unload"):
            result = request("/control/" + name, {"alias": args.alias})
        elif name in ("delete-alias", "alias-delete"):
            result = request("/control/delete-alias", {"alias": args.alias})
        elif name == "delete-deployment":
            result = request("/control/delete-deployment", {"deployment": args.deployment})
        elif name == "alias":
            body = {"alias": args.name, "deployment": args.deployment,
                    "description": args.description}
            for field in ("minimum_context", "output_limit", "thinking_budget_tokens",
                          "sprite", "previous_alias", "intelligence_index",
                          "intelligence_source", "speed_start_tps", "speed_end_tps",
                          "speed_basis", "speed_source"):
                value = getattr(args, field)
                if value is not None:
                    body[field] = value
            if args.default:
                body["default"] = True
            if args.alternate:
                body["alternates"] = args.alternate
            if args.default_for:
                body["default_for"] = args.default_for
            if args.intelligence_estimated:
                body["intelligence_estimated"] = True
            if args.openchamber_tools is not None:
                body["openchamber_tools"] = args.openchamber_tools
            result = request("/control/alias", body)
        elif name == "save-profile":
            result = request("/control/profile", {"name": args.name,
                                                  "settings": json.loads(args.settings_json.read_text(encoding="utf-8"))})
        elif name == "activate-profile":
            result = request("/control/activate", {"deployment": args.deployment, "profile": args.profile})
        elif name == "test-profile":
            result = request("/control/test-profile", {"deployment": args.deployment,
                                                       "profile": args.profile, "max_tokens": args.max_tokens})
        elif name == "register-deployment":
            body = {"name": args.name, "profile": args.profile, "resource_group": args.resource_group,
                    "node": args.node, "exclusive_node": args.exclusive_node}
            if args.local_port is not None:
                body["local_port"] = args.local_port
            result = request("/control/deployment", body)
        elif name == "resources":
            body = {"deployment": args.deployment, "exclusive_node": args.exclusive_node}
            for field in ("ram_required_mb", "vram_required_mb"):
                if getattr(args, field) is not None:
                    body[field] = getattr(args, field)
            result = request("/control/resources", body)
        elif name == "reasoning-efforts":
            result = request("/control/reasoning-efforts", {
                "deployment": args.deployment,
                "changes": json.loads(args.changes_json.read_text(encoding="utf-8")),
            })
        elif name == "deployment-port":
            result = request("/control/deployment-port", {"deployment": args.deployment,
                                                          "local_port": args.local_port})
        elif name in ("profile-template", "service-profile"):
            result = request("/control/" + name + "?deployment=" + args.deployment)
        elif name == "lease-worker":
            result = request("/control/lease", {"alias": args.alias, "owner": args.owner})
        elif name == "register-service":
            body = {"name": args.name, "model": args.model, "base_url": args.base_url,
                    "kind": args.kind, "node": args.node, "resource_group": args.resource_group,
                    "profile": json.loads(args.profile_json.read_text(encoding="utf-8"))}
            for field in ("adapter", "ram_required_mb", "vram_required_mb", "latency_ms"):
                if getattr(args, field) is not None:
                    body[field] = getattr(args, field)
            result = request("/control/service", body)
        elif name == "register-external":
            body = {"name": args.name, "model": args.model, "base_url": args.base_url,
                    "kind": args.kind, "node": args.node, "resource_group": args.resource_group}
            for field in ("context", "ram_required_mb"):
                if getattr(args, field) is not None:
                    body[field] = getattr(args, field)
            result = request("/control/external-service", body)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 1 if name == "runtime-check" and not result["ok"] else 0
    except (OSError, ValueError, KeyError, RuntimeError, urllib.error.URLError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
