"""Read-only inventory of custom runtime changes and their maintenance owners."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import re

from .catalog import classify

def git(source, *arguments, binary=False):
    result = subprocess.run(['git','-C',str(source),*arguments], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    return result.stdout if binary else result.stdout.decode('utf-8')

def validate_layout(source):
    """Check the declared production boundary, including accidental reintroduction."""
    path=source/'production-layout.json'
    if not path.exists():return None
    layout=json.loads(path.read_text(encoding='utf-8'))
    errors=[]
    for name in layout['retired_sources']:
        if (source/name).exists():errors.append('Retired source reappeared: '+name)
    expected=set(layout['core_sources'])
    actual={path.relative_to(source).as_posix() for path in (source/'core').glob('*.cpp')}
    if actual!=expected:errors.append('Core source files differ from the production manifest')
    cmake=(source/'CMakeLists.txt').read_text(encoding='utf-8')
    target=re.search(r'add_library\(questwend_core STATIC(.*?)\)',cmake,re.S)
    compiled=set(target[1].split()) if target else set()
    if compiled!=expected:errors.append('Compiled core sources differ from the production manifest')
    for name in ('core/runtime.h','server/main.cpp'):
        text=(source/name).read_text(encoding='utf-8')
        for marker in ('rpc_endpoints','BlockFrame','VerificationProbe','qwen_tool_calls.h','speculation_api.h.inc'):
            if marker in text:errors.append('Retired API in '+name+': '+marker)
    return {'errors':errors,'core_sources':sorted(expected),'retired_files':len(layout['retired_sources'])}


def audit(source,base='HEAD'):
    source = Path(source).resolve()
    modified = git(source,'diff','--name-only',base,'-z').split('\0')
    added = git(source,'ls-files','--others','--exclude-standard','-z').split('\0')
    layout=validate_layout(source)
    production_files=set(layout['core_sources']) if layout and not layout['errors'] else set()
    production_files.update(str(Path(path).with_suffix('.h')).replace('\\','/') for path in list(production_files))
    if production_files:production_files.update(('CMakeLists.txt','server/main.cpp'))
    rows=[]
    for path in sorted(set(modified+added)-{''}):
        if not (source/path).exists():
            rows.append({'path':path,'status':'deleted','category':'retired',
                         'reason':'Removed from the active tree; retained in Git history.'})
            continue
        data=(source/path).read_bytes()
        owner=classify(path)
        if path in production_files:
            owner={'category':'production-core','reason':'Declared production source; retired-file and API boundary checks passed.'}
        rows.append({'path':path,'new_file':path in added,'bytes':len(data),
            'sha256':hashlib.sha256(data).hexdigest(),**owner})
    counts={category:sum(row['category']==category for row in rows) for category in sorted({row['category'] for row in rows})}
    return {'source':str(source),'base_commit':git(source,'rev-parse',base).strip(),
        'files':rows,'counts':counts,'unclassified':[row['path'] for row in rows if row['category']=='unclassified'],
        'production_layout':layout,
        'note':'Ownership and source boundaries do not replace build, numerical or inference validation.'}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    command=sub.add_parser('audit')
    command.add_argument('--source',type=Path,required=True)
    command.add_argument('--output',type=Path)
    command.add_argument('--base',default='HEAD')
    args=parser.parse_args()
    result=audit(args.source,args.base)
    text=json.dumps(result,indent=2)+'\n'
    if args.output:args.output.write_text(text,encoding='utf-8')
    else:print(text,end='')
    if result['unclassified'] or (result['production_layout'] and result['production_layout']['errors']):raise SystemExit(2)

if __name__=='__main__':main()
