"""Source sent over authenticated SSH for a reversible secondary-node profile change.

The controller supplies trusted profiles; this module has no standalone CLI.
"""

import json
import psutil
import subprocess
import time
import urllib.request
from pathlib import Path


ROOT = Path.cwd().resolve()
MIN_AVAILABLE_RAM_BYTES = 2 * 1024 ** 3


def require_ram_headroom(stage):
    available = psutil.virtual_memory().available
    if available < MIN_AVAILABLE_RAM_BYTES:
        raise RuntimeError(
            f'Remote RAM headroom {available / 1024 ** 3:.2f} GiB is below '
            f'2 GiB {stage}; model cannot remain loaded'
        )


def shell_script(name, config):
    log = ROOT / 'logs' / ('model-' + name + '.log')
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w', encoding='utf-8') as stream:
        result = subprocess.run(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'RemoteSigned',
             '-File', str(ROOT / 'scripts' / name), '-ConfigFile', config],
            cwd=ROOT, stdout=stream, stderr=stream, timeout=90,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    if result.returncode:
        raise RuntimeError(name + ' failed: ' + log.read_text(encoding='utf-8', errors='replace')[-1000:])


def wait_ready(config, seconds=180):
    deadline = time.monotonic() + seconds
    key = (ROOT / 'state/model-api-key.txt').read_text(encoding='utf-8-sig').strip()
    request = urllib.request.Request(
        f"http://127.0.0.1:{config['port']}/health",
        headers={'Authorization': 'Bearer ' + key},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.monotonic() < deadline:
        try:
            with opener.open(request, timeout=2) as response:
                if json.load(response).get('status') == 'ok':
                    return
        except Exception:
            pass
        time.sleep(1)
    raise TimeoutError('Model load timeout')


def durable_start(config_name):
    log = ROOT / 'logs/remote-model-start.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w', encoding='utf-8') as stream:
        result = subprocess.run(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'RemoteSigned',
             '-File', str(ROOT / 'scripts/start-model.ps1'), '-ConfigFile', config_name],
            cwd=ROOT, stdout=stream, stderr=stream, timeout=90,
            creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB)
    if result.returncode:
        raise RuntimeError('Durable model start failed: ' + log.read_text(encoding='utf-8', errors='replace')[-600:])


def profile_path(relative):
    path = (ROOT / relative).resolve()
    if not path.is_relative_to(ROOT.resolve()) or path.suffix != '.json':
        raise ValueError('Invalid model profile path')
    return path


def read_profile(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def write_profile(path, profile):
    temp = path.with_suffix('.switch.tmp')
    created = False
    try:
        with temp.open('x', encoding='utf-8') as stream:
            created = True
            json.dump(profile, stream, indent=2)
        temp.replace(path)
    finally:
        if created:
            temp.unlink(missing_ok=True)


def validate_target(profile, current):
    if profile.get('node_id') != current.get('node_id'):
        raise ValueError('Profile node identity mismatch')
    if profile.get('host') != '127.0.0.1' or profile.get('port') != current.get('port'):
        raise ValueError('Profile must keep its authenticated loopback endpoint')
    for key in ('runtime_path', 'model_path', 'mmproj_path'):
        if key == 'mmproj_path' and not profile.get(key):
            continue
        target = (ROOT / profile[key]).resolve()
        if not target.is_relative_to(ROOT.resolve()) or not target.is_file():
            raise ValueError(f'Profile asset unavailable: {key}')
    if not isinstance(profile.get('context_size'), int) or profile['context_size'] < 1024:
        raise ValueError('Invalid target context')


def switch_profile(payload):
    path = profile_path(payload['config'])
    current = read_profile(path)
    expected, target = payload['expected'], payload['target']
    if current == target:
        pid_file = ROOT / 'state/model.pid'
        live = False
        if pid_file.exists():
            try:
                process = psutil.Process(int(pid_file.read_text().strip()))
                live = Path(process.exe()).resolve() == (ROOT / target['runtime_path']).resolve()
            except (ValueError, OSError, psutil.NoSuchProcess):
                pass
        if not live:
            durable_start(str(path.relative_to(ROOT.resolve())))
            wait_ready(target, seconds=600)
        print(json.dumps({'status': 'already_target' if live else 'started'}))
        return
    if current != expected:
        raise RuntimeError('Remote profile changed externally; refusing overwrite')
    if (ROOT / 'state/discovery.lock').exists():
        raise RuntimeError('Remote discovery lock present; refusing profile change')
    validate_target(target, current)
    require_ram_headroom('before activation')
    # Confirm write access before stopping the worker.
    probe = path.with_suffix('.switch-probe.tmp')
    if path.with_suffix('.switch.tmp').exists():
        raise RuntimeError('Stale remote profile switch file; refusing worker restart')
    try:
        with probe.open('x', encoding='utf-8') as stream:
            stream.write('{}')
    finally:
        probe.unlink(missing_ok=True)
    config_name = str(path.relative_to(ROOT.resolve()))
    stopped = False
    try:
        shell_script('stop-model.ps1', config_name)
        stopped = True
        write_profile(path, target)
        durable_start(config_name)
        wait_ready(target, seconds=600)
        require_ram_headroom('after activation')
        print(json.dumps({'status': 'switched'}))
    except Exception as error:
        if stopped:
            try:
                shell_script('stop-model.ps1', config_name)
                write_profile(path, expected)
            except Exception as restore_error:
                raise RuntimeError(f'Switch failed: {error}; config recovery pending: {restore_error}') from error
        raise


def unload_profile(payload):
    path = profile_path(payload['config'])
    if (ROOT / 'state/discovery.lock').exists():
        raise RuntimeError('Remote discovery lock present; refusing unload')
    shell_script('stop-model.ps1', str(path.relative_to(ROOT.resolve())))
    print(json.dumps({'status': 'unloaded'}))
