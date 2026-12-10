"""Safe model file selection, download and GGUF identification on either node."""

import hashlib
import json
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

from gateway import registry
from . import gguf

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.gguf\Z")


def _filename(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("Choose a GGUF filename inside the node's models directory")
    return name


def _remote(code, timeout=3600):
    from cluster_observer import ssh_command, ssh_payload
    from gateway import remote
    result = subprocess.run(ssh_command(remote.node()), input=ssh_payload(code),
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("Secondary node operation failed: " + result.stderr.strip()[-1200:])
    lines = [line for line in result.stdout.splitlines() if line.startswith("{") or line.startswith("[")]
    if not lines:
        raise RuntimeError("Secondary node returned no result")
    return json.loads(lines[-1])


def files(node):
    if node == "primary":
        folder = registry.ROOT / "models"
        result = []
        for path in sorted(folder.glob("*.gguf")):
            if not NAME.fullmatch(path.name):
                continue
            try:
                metadata = gguf.inspect(path, quick=True)
                architecture = metadata.get("architecture")
                kind = ("projector" if architecture == "clip" else
                        "chat" if metadata.get("advertised_context") else "other")
            except (OSError, ValueError):
                kind = "other"
            result.append({"name": path.name, "size_bytes": path.stat().st_size, "kind": kind})
        return result
    if node == "secondary":
        source = (Path(__file__).with_name("gguf.py")).read_text(encoding="utf-8")
        code = ("__name__='remote_gguf'\n" + source +
                "\nimport json,re\nfrom pathlib import Path\nfiles=[]\n"
                "for path in sorted(Path('models').glob('*.gguf')):\n"
                " if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*\\.gguf',path.name): continue\n"
                " try:\n"
                "  metadata=inspect(path,quick=True)\n"
                "  architecture=metadata.get('architecture')\n"
                "  kind='projector' if architecture=='clip' else 'chat' if metadata.get('advertised_context') else 'other'\n"
                " except (OSError,ValueError): kind='other'\n"
                " files.append({'name':path.name,'size_bytes':path.stat().st_size,'kind':kind})\n"
                "print(json.dumps(files))")
        return _remote(code)
    raise ValueError("Unknown node")


def identify(node, name):
    name = _filename(name)
    if node == "primary":
        path = registry.ROOT / "models" / name
        if not path.is_file():
            raise FileNotFoundError(name)
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
                digest.update(chunk)
        return {"sha256": digest.hexdigest(), "size_bytes": path.stat().st_size,
                "metadata": gguf.inspect(path), "node": node, "path": "models/" + name}
    if node == "secondary":
        source = (Path(__file__).with_name("gguf.py")).read_text(encoding="utf-8")
        code = ("__name__='remote_gguf'\n" + source +
                "\nimport hashlib,json\nfrom pathlib import Path\np=Path('models')/" + repr(name) +
                "\nif not p.is_file(): raise FileNotFoundError(p)\nh=hashlib.sha256()\n"
                "with p.open('rb') as f:\n"
                " while True:\n  b=f.read(8388608)\n  if not b: break\n  h.update(b)\n"
                "print(json.dumps({'sha256':h.hexdigest(),'size_bytes':p.stat().st_size,"
                "'metadata':inspect(p),'node':'secondary','path':'models/'+p.name}))")
        return _remote(code)
    raise ValueError("Unknown node")


def download(node, url, name, progress=None):
    name = _filename(name)
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Model download requires an HTTPS URL")
    if node == "secondary":
        code = ("import json,urllib.request\nfrom pathlib import Path\n"
                "url=" + repr(url) + "\nname=" + repr(name) + "\n"
                "folder=Path('models');folder.mkdir(exist_ok=True)\n"
                "target=folder/name\n"
                "if target.exists(): raise FileExistsError(target)\n"
                "tmp=folder/(name+'.download')\n"
                "if tmp.exists(): raise FileExistsError(tmp)\n"
                 "try:\n"
                 " with urllib.request.urlopen(url,timeout=60) as source,tmp.open('xb') as out:\n"
                 "  expected=int(source.headers.get('Content-Length','0'))\n"
                 "  while True:\n   chunk=source.read(8388608)\n   if not chunk:break\n   out.write(chunk)\n"
                 "  if expected and out.tell()!=expected: raise IOError(f'Incomplete download: {out.tell()} of {expected} bytes')\n"
                 " tmp.replace(target)\n"
                "except BaseException:\n tmp.unlink(missing_ok=True);raise\n"
                "print(json.dumps({'downloaded':name,'bytes':target.stat().st_size}))")
        return _remote(code, timeout=24 * 3600)
    if node != "primary":
        raise ValueError("Unknown node")
    folder = registry.ROOT / "models"
    folder.mkdir(parents=True, exist_ok=True)
    target, partial = folder / name, folder / (name + ".download")
    if target.exists() or partial.exists():
        raise FileExistsError("Model or partial download already exists")
    try:
        with urllib.request.urlopen(url, timeout=60) as source, partial.open("xb") as out:
            total = int(source.headers.get("Content-Length", "0"))
            written = 0
            while True:
                chunk = source.read(8 * 1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                written += len(chunk)
                if progress:
                    progress(written, total)
            if total and written != total:
                raise IOError(f"Incomplete download: {written} of {total} bytes")
        partial.replace(target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return {"downloaded": name, "bytes": target.stat().st_size}
