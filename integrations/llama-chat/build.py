"""Build the adapter against archived dependencies and explicitly verified patches."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

def verify_source(cache, archive):
    """A receipt alone cannot prove a reused source tree is still clean."""
    expected=set()
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for member in source.getmembers():
            if member.isdir():
                continue
            if not member.isfile():
                raise RuntimeError('Unsupported dependency archive member: '+member.name)
            expected.add(member.name)
            path=cache/member.name
            if path.is_symlink() or not path.is_file():
                raise RuntimeError('Missing or linked dependency source: '+member.name)
            if hashlib.sha256(path.read_bytes()).digest()!=hashlib.sha256(source.extractfile(member).read()).digest():
                raise RuntimeError('Modified dependency source: '+member.name)
    actual={path.relative_to(cache).as_posix() for path in cache.rglob('*') if path.is_file() or path.is_symlink()}
    if actual!=expected:
        raise RuntimeError('Unexpected files in dependency source cache')

def run(arguments, **options):
    return subprocess.run(list(map(str, arguments)), check=True,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), env={**os.environ,'MSBUILDDISABLENODEREUSE':'1'}, **options)

def prepare_patched_source(clean):
    ledger=json.loads((HERE/'patches.json').read_text())
    target=clean.with_name(clean.name+'-chat-fixes')
    expected={path.relative_to(clean).as_posix():hashlib.sha256(path.read_bytes()).hexdigest()
              for path in clean.rglob('*') if path.is_file()}
    for entry in ledger['patches']:
        patch=HERE/entry['path']
        if hashlib.sha256(patch.read_bytes()).hexdigest()!=entry['sha256']:
            raise RuntimeError('Upstream patch checksum mismatch')
        expected.update(entry['files'])
    if not target.exists():
        shutil.copytree(clean,target)
        for entry in ledger['patches']:
            run(['git','-c','core.autocrlf=false','-C',target,'apply','--check',HERE/entry['path']])
            run(['git','-c','core.autocrlf=false','-C',target,'apply',HERE/entry['path']])
    actual={path.relative_to(target).as_posix():hashlib.sha256(path.read_bytes()).hexdigest()
            for path in target.rglob('*') if path.is_file()}
    if actual!=expected or any(path.is_symlink() for path in target.rglob('*')):
        raise RuntimeError('Patched dependency differs from the pinned base plus declared patches')
    return target


def prepare_schema_dependency():
    dependency=json.loads((HERE/'schema-dependency.json').read_text())
    cache=ROOT/'runtime/dependencies'/('json-schema-validator-'+dependency['commit'][:12])
    archive_path=cache.with_suffix('.tar.gz')
    if not archive_path.exists():
        url='https://codeload.github.com/pboettch/json-schema-validator/tar.gz/'+dependency['commit']
        with urllib.request.urlopen(url,timeout=60) as response:
            archive=response.read(4*1024*1024)
        if hashlib.sha256(archive).hexdigest()!=dependency['archive_sha256']:
            raise RuntimeError('Schema dependency archive checksum mismatch')
        archive_path.parent.mkdir(parents=True,exist_ok=True)
        archive_path.write_bytes(archive)
    archive=archive_path.read_bytes()
    if hashlib.sha256(archive).hexdigest()!=dependency['archive_sha256']:
        raise RuntimeError('Schema dependency archive checksum mismatch')
    expected=set()
    existed=cache.exists()
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for member in source.getmembers():
            if member.isdir():continue
            if not member.isfile():raise RuntimeError('Unsupported schema archive member')
            relative=Path(*Path(member.name).parts[1:])
            if relative.is_absolute() or '..' in relative.parts:raise RuntimeError('Invalid schema archive member')
            expected.add(relative.as_posix())
            payload=source.extractfile(member).read()
            path=cache/relative
            if existed:
                if path.is_symlink() or not path.is_file() or path.read_bytes()!=payload:
                    raise RuntimeError('Modified schema dependency source: '+str(relative))
            else:
                path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(payload)
    actual={path.relative_to(cache).as_posix() for path in cache.rglob('*') if path.is_file() or path.is_symlink()}
    if actual!=expected:raise RuntimeError('Unexpected schema dependency source files')
    return cache


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--parallel', type=int, default=4)
    args = parser.parse_args()
    dependency = json.loads((HERE/'dependency.json').read_text())
    commit = dependency['commit']
    # Archive the pinned commit, not the caller's uncommitted modifications.
    archive = run(['git', '-C', args.source, 'archive', '--format=tar', commit], stdout=subprocess.PIPE).stdout
    cache = ROOT/'runtime/dependencies'/('llama.cpp-' + commit[:12])
    receipt = cache.with_name(cache.name + '.json')
    digest = hashlib.sha256(archive).hexdigest()
    if cache.exists():
        if not receipt.exists() or json.loads(receipt.read_text())['archive_sha256'] != digest:
            raise RuntimeError('Existing dependency cache has no matching provenance')
    else:
        cache.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(archive)) as source:
            source.extractall(cache, filter='data')
        receipt.write_text(json.dumps({'commit':commit,'archive_sha256':digest},indent=2))
    verify_source(cache, archive)
    cache = prepare_patched_source(cache)
    schema_cache = prepare_schema_dependency()
    cmake = shutil.which('cmake')
    if not cmake:
        cmake = 'C:/Program Files/Microsoft Visual Studio/2022/Community/Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe'
    build = ROOT/'runtime/builds/llama-chat'
    run([cmake,'-S',HERE,'-B',build,'-A','x64','-DLLAMA_SOURCE='+str(cache),'-DSCHEMA_SOURCE='+str(schema_cache)])
    run([cmake,'--build',build,'--config','Release','--target','atrium-llama-chat','--parallel',max(1,min(args.parallel,8))])
    executable = build/'helper/Release/atrium-llama-chat.exe'
    if not executable.exists(): raise FileNotFoundError(executable)
    receipt = {'dependency':dependency,'schema_dependency':json.loads((HERE/'schema-dependency.json').read_text()),'executable':str(executable),
               'sha256':hashlib.sha256(executable.read_bytes()).hexdigest(),'source_modified':True,'patches':json.loads((HERE/'patches.json').read_text())}
    (build/'receipt.json').write_text(json.dumps(receipt,indent=2))
    print(json.dumps(receipt))

if __name__ == '__main__': main()
