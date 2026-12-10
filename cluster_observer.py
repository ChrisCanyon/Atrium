"""Node probe, registry, SSH transport, and model identity helpers."""
import base64,json,subprocess,zlib
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def read(path,default=None):
    try:
        if path.stat().st_size>512000:return default
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError,ValueError):return default

def ssh_payload(code):
    return base64.b64encode(zlib.compress(code.encode())).decode()

def ssh_command(node,code=None):
    """Fixed short command; reviewed source travels on stdin, never shell text."""
    ssh=node['ssh']
    script="Set-Location '"+ssh['root'].replace("'","''")+"'\n& .venv-cluster/Scripts/python.exe -u -c \"import sys,base64,zlib;exec(zlib.decompress(base64.b64decode(sys.stdin.read())))\""
    return ['ssh','-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=3','-i',ssh['key'],ssh['user']+'@'+ssh['host'],'powershell -NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand '+base64.b64encode(script.encode('utf-16le')).decode()]

def collect(node):
    if 'ssh' in node:
        code=(ROOT/'cluster_probe.py').read_text(encoding='utf-8-sig')+"\nprint(json.dumps(probe(Path('.').resolve(),"+repr(node['config'])+")))"
        # Imported source must not invoke its CLI main before the explicit call.
        code="__name__='cluster_probe_remote'\n"+code
        result=subprocess.run(ssh_command(node),input=ssh_payload(code),capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=12,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:raise RuntimeError('Node probe unreachable')
        lines=[line for line in result.stdout.splitlines() if line.startswith('{')];value=json.loads(lines[-1])
    else:
        result=subprocess.run([str(ROOT/'.venv-cluster/Scripts/python.exe'),str(ROOT/'cluster_probe.py'),node['config']],cwd=ROOT,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=12,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:raise RuntimeError('Local probe unavailable')
        value=json.loads(result.stdout)
    if value.get('node_id')!=node['id']:raise ValueError('Node identity mismatch')
    return value

def registry():
    fallback={'nodes':[{'id':read(ROOT/'config.json',{}).get('node_id','unknown'),'label':'Primary','config':'config.json','territory':'local'}]}
    return read(ROOT/'state/cluster-observer-config.json',fallback)
