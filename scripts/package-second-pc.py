"""Create a minimal source-only bootstrap for a fresh secondary PC."""
from pathlib import Path
import hashlib
import json
import zipfile

ROOT=Path(__file__).resolve().parents[1]

def main():
    paths = (
        'docs/second-pc-setup.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md',
        'requirements-cluster.txt',
        'manifests/rtx2060-starter.json', 'profiles/rtx2060-starter.json',
        'node_inventory.py',
        'scripts/setup-python.ps1', 'scripts/python-common.ps1',
        'scripts/initialize-node.ps1', 'scripts/install-node-assets.ps1',
        'scripts/start-model.ps1', 'scripts/stop-model.ps1',
    )
    files = [ROOT / name for name in paths]
    missing = [str(path.relative_to(ROOT)) for path in files if not path.is_file()]
    if missing:
        raise FileNotFoundError('Missing bootstrap source: ' + ', '.join(missing))
    target=ROOT/'handoff'; target.mkdir(exist_ok=True)
    archive=target/'atrium-second-pc.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for p in files: z.write(p,p.relative_to(ROOT).as_posix())
    report={'archive':archive.name,'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'files':len(files),'excluded':['state','logs','models','runtime','runtime-2060','venv','primary host configs']}
    (target/'package-summary.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(report))

if __name__=='__main__': main()
