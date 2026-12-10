"""Persistent local-model proposal sessions; existing SSH, inference and audit only."""
import argparse, json, os, re, subprocess, sys, uuid
from pathlib import Path
from types import SimpleNamespace
import psutil
R=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(R))
from cluster_observer import read, collect, ssh_command, ssh_payload
from gateway.runtime import shell_script, wait_ready
from gateway import registry, worker_profiles
S=R/'state/local-agent-sessions'
AGENTS=('deep-reasoning','fast-chat','secondary-reasoning')

def route(agent):
    rows=[row for row in registry.load()['deployments'].values()
          if row['manager']==('primary' if agent=='deep-reasoning' else 'secondary-'+agent)]
    if len(rows)!=1:raise RuntimeError('Expected one deployment for '+agent)
    return rows[0]

def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(value,indent=2),encoding='utf-8');temp.replace(path)

def preflight_config_write(path):
    """Fail before stopping a service when its config cannot be rewritten."""
    temp=path.with_suffix('.tmp')
    created=False
    try:
        with temp.open('x',encoding='utf-8') as handle:
            created=True;handle.write('{}')
    finally:
        if created:temp.unlink(missing_ok=True)

def context(value):
    match=re.fullmatch(r'(\d+)([kK]?)',value)
    if not match:raise ValueError('Context must be a positive integer or 64k')
    count=int(match[1])*(1024 if match[2] else 1)
    if count<1024 or count>262144:raise ValueError('Context outside supported range')
    return count

def session_path(sid):
    if not re.fullmatch(r'[a-f0-9]{32}',sid):raise ValueError('Invalid session ID')
    return S/(sid+'.json')

def read_session(path):
    # Session history can exceed the observer's 512 KiB projection limit.
    return json.loads(path.read_text(encoding='utf-8-sig'))

def activation_ram_floor():
    """Allow an explicitly opted-in fit trial to waive the normal RAM floor."""
    gib=float(os.environ.get('ATRIUM_MIN_AVAILABLE_RAM_GIB','2'))
    if not 0<=gib<=32:raise ValueError('Invalid activation RAM floor')
    return int(gib*1024**3)

def nodes():return read(R/'state/cluster-observer-config.json')['nodes']
def node_by_id(nid):return next(n for n in nodes() if n['id']==nid)
def lease(nid):return S/('node-'+re.sub(r'[^a-zA-Z0-9_-]','_',nid)+'.lease')
def matches(agent,d):
    model=route(agent)['model']
    return d.get('alias')==model or (not d.get('alias') and Path(d.get('weight_file') or '').stem==model)
def required_slot_context(agent, minimum):
    # llama-server reports per-slot context when a fixed parallel count is set.
    return minimum

def loaded(node):
    # The authenticated request client binds to state/model.pid, the GPU llama worker.
    return [d for d in collect(node)['deployments']
            if d.get('healthy') and d.get('deployment_id','').endswith(':gpu-llama')]

def remote_config(node):
    code="import json,pathlib;print(json.dumps(json.loads(pathlib.Path("+repr(node['config'])+").read_text(encoding='utf-8-sig'))))"
    result=subprocess.run(ssh_command(node),input=ssh_payload(code),capture_output=True,text=True,
                          encoding='utf-8',errors='replace',timeout=15,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise RuntimeError('Remote model profile unavailable')
    rows=[line for line in result.stdout.splitlines() if line.startswith('{')]
    if not rows:raise RuntimeError('Remote model profile returned no data')
    return json.loads(rows[-1])

def remote_process_alive(node):
    code=("import json,pathlib,psutil; p=pathlib.Path('state/model.pid'); "
          "print(json.dumps({'alive': bool(p.exists() and psutil.pid_exists(int(p.read_text().strip())))}))")
    result=subprocess.run(ssh_command(node),input=ssh_payload(code),capture_output=True,text=True,
                          encoding='utf-8',errors='replace',timeout=15,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise RuntimeError('Remote process state unavailable')
    rows=[line for line in result.stdout.splitlines() if line.startswith('{')]
    if not rows:raise RuntimeError('Remote process state returned no data')
    return bool(json.loads(rows[-1])['alive'])

def remote_switch(node,expected,target):
    from gateway import remote
    remote.ensure_launcher_support()
    source=(R/'scripts/remote-model-profile.py').read_text(encoding='utf-8')
    code="__name__='remote_profile_switch'\n"+source+"\nswitch_profile("+repr({'config':node['config'],'expected':expected,'target':target})+")\n"
    result=subprocess.run(ssh_command(node),input=ssh_payload(code),capture_output=True,text=True,
                          encoding='utf-8',errors='replace',timeout=750,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:
        # PowerShell can append a long CLIXML progress trailer after Python's
        # traceback. Keep the actual exception instead of its last 1200 bytes.
        errors=[line.strip() for line in result.stderr.splitlines()
                if line.strip().startswith(('RuntimeError:', 'ValueError:', 'TimeoutError:'))]
        detail=errors[-1] if errors else result.stderr.strip().split('#< CLIXML')[0].strip()[-1200:]
        raise RuntimeError('Remote profile switch failed: '+(detail or 'unknown remote error'))
    rows=[line for line in result.stdout.splitlines() if line.startswith('{')]
    if not rows:raise RuntimeError('Remote profile switch returned no result')
    return json.loads(rows[-1])

def remote_unload(node):
    source=(R/'scripts/remote-model-profile.py').read_text(encoding='utf-8')
    code="__name__='remote_profile_unload'\n"+source+"\nunload_profile("+repr({'config':node['config']})+")\n"
    result=subprocess.run(ssh_command(node),input=ssh_payload(code),capture_output=True,text=True,
                          encoding='utf-8',errors='replace',timeout=120,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise RuntimeError('Remote unload failed: '+result.stderr[-1200:])
    rows=[line for line in result.stdout.splitlines() if line.startswith('{')]
    if not rows:raise RuntimeError('Remote unload returned no result')
    return json.loads(rows[-1])

def fast_chat_choice(minimum):
    selected=worker_profiles.select_fast_chat(minimum)
    return selected['context'],selected['parallel']

def fast_chat_parallel(minimum):
    return fast_chat_choice(minimum)[1]

def remote_fast_chat_preset(original,minimum,budget=512):
    return worker_profiles.build('fast-chat',minimum,original,budget)

def remote_code_helper_preset(original,minimum,budget=512):
    return worker_profiles.build('code-helper',minimum,original,budget)

def remote_secondary_reasoning_preset(original,minimum,budget=None):
    return worker_profiles.build('secondary-reasoning',minimum,original,budget)

def clear_stale_request_lock(path,node):
    lock=path.with_suffix('.request-lock')
    if not lock.exists():return
    try:
        owner=json.loads(lock.read_text(encoding='utf-8'))
        process=psutil.Process(owner['pid'])
        if abs(process.create_time()-owner['created'])<1:raise RuntimeError('Session request active; refusing operation')
    except (psutil.NoSuchProcess,KeyError,ValueError,TypeError,json.JSONDecodeError):
        pass
    deployments=loaded(node)
    if not deployments and 'ssh' in node and not remote_process_alive(node):
        lock.unlink();return
    if not deployments or any(d.get('state')!='idle' for d in deployments):
        raise RuntimeError('Request lock owner gone, but worker is not confirmed idle')
    lock.unlink()

def open_session(a):
    agent=a.agent.lower();minimum=context(a.context);budget=getattr(a,'reasoning_budget',None)
    if budget is not None and (budget<-1 or budget>8192):raise ValueError('Invalid reasoning budget')
    candidates=[n for n in nodes() if (not a.node or n['id']==a.node)
                and (agent!='secondary-reasoning' or 'ssh' in n)]
    requested=getattr(a,'preset',None)
    selected_file=None;selected_cfg=None
    if requested:
        if not re.fullmatch(r'[a-z0-9-]+',requested):raise ValueError('Invalid saved preset')
        selected_file=R/'profiles/rtx3090'/(requested+'.json')
        selected_cfg=read(selected_file)
        if not selected_cfg or selected_cfg.get('context_size',0)<minimum:
            raise ValueError('Saved preset unavailable for requested context')
        if agent!='deep-reasoning' or Path(selected_cfg.get('model_path','')).stem!=route(agent)['model']:
            raise ValueError('Saved preset does not match agent')
    chosen=None
    for n in candidates:
        if lease(n['id']).exists():continue
        try:
            for d in loaded(n):
                if d.get('state')!='idle':continue
                if requested:
                    if 'ssh' not in n and selected_cfg['node_id']==n['id']:chosen=(n,d);break
                elif matches(agent,d) and d['configured_context']>=required_slot_context(agent,minimum) and (agent!='fast-chat' or d.get('slots_total')==fast_chat_parallel(minimum)):chosen=(n,d);break
        except Exception:continue
        if chosen:break
    change=bool(requested and chosen and read(R/chosen[0]['config'])!=selected_cfg)
    if not chosen:
        if not a.activate:raise RuntimeError('No matching idle loaded worker with requested context. Use --activate for a saved local preset, or list.')
        n=next((n for n in candidates if not lease(n['id']).exists()
                and ('ssh' not in n or (agent in ('fast-chat','code-helper','secondary-reasoning') and a.node==n['id']))),None)
        if not n:raise RuntimeError('No unreserved node supports this preset activation')
        d=next(iter(loaded(n)),None)
        if d and d.get('state')!='idle':raise RuntimeError('Worker unavailable or busy; refusing restart')
        if not d and 'ssh' not in n:raise RuntimeError('Local worker unavailable; refusing restart')
        if not d:d={'state':'idle','instance_id':None}
        chosen=(n,d);change=True
    n,d=chosen;S.mkdir(parents=True,exist_ok=True);sid=uuid.uuid4().hex
    with lease(n['id']).open('x',encoding='utf-8') as f:f.write(sid)
    path=session_path(sid)
    record={'id':sid,'agent':agent,'node':n['id'],'project':a.project,'parent':a.parent,'messages':[],'status':'opening','original':None,'config':n['config']}
    try:
        save(path,record)
        if change:
            if (R/'state/discovery.lock').exists():raise RuntimeError('Discovery lock present; no profile change permitted')
            if 'ssh' in n:
                if agent not in ('fast-chat','code-helper','secondary-reasoning') or not a.node or requested:
                    raise RuntimeError('Only explicit secondary Fast chat/Code helper/Secondary reasoning activation is supported')
                original=remote_config(n)
                active=route(agent)
                cfg=(worker_profiles.for_route(agent,active,original)
                     if minimum==active['context'] else
                     worker_profiles.build(agent,minimum,original))
                if budget is not None:cfg['reasoning_budget']=budget
                record['original']=original;record['activated_profile']=cfg
                record['activated']='secondary-'+agent;save(path,record)
                remote_switch(n,original,cfg)
                observed=collect(n)
                if observed.get('ram',{}).get('available_bytes',0)<activation_ram_floor():
                    raise RuntimeError('RAM headroom below activation floor after activation')
                d=next((d for d in observed['deployments'] if d.get('healthy')
                        and d.get('deployment_id','').endswith(':gpu-llama')
                        and matches(agent,d) and d['configured_context']>=required_slot_context(agent,minimum) and (agent!='fast-chat' or d.get('slots_total')==fast_chat_parallel(minimum))),None)
                if not d:raise RuntimeError('Activated remote worker was not confirmed healthy: '+repr([{k:x.get(k) for k in ('healthy','alias','configured_context','state','error')} for x in observed.get('deployments',[])]))
            elif requested:file,cfg=selected_file,selected_cfg
            else:
                file=R/route(agent)['profile'];cfg=read(file)
                if not cfg or cfg['context_size']<minimum:
                    raise RuntimeError('Active deployment profile cannot satisfy requested context')
            if 'ssh' not in n:
                original=read(R/n['config'])
                if cfg['host']!='127.0.0.1' or cfg['node_id']!=n['id']:raise RuntimeError('Invalid preset binding/identity')
                for key in ('model_path','runtime_path'):
                    target=(R/cfg[key]).resolve()
                    if not target.is_relative_to(R.resolve()) or not target.is_file():raise RuntimeError('Preset asset unavailable')
                record['original']=original;record['activated']=str(file.relative_to(R));save(path,record)
                preflight_config_write(R/n['config'])
                shell_script('stop-model.ps1',n['config']);save(R/n['config'],cfg)
                shell_script('start-model.ps1',n['config']);wait_ready(cfg,seconds=240)
                observed=collect(n)
                if observed.get('ram',{}).get('available_bytes',0)<activation_ram_floor():
                    raise RuntimeError('RAM headroom below activation floor after activation')
                d=next(d for d in observed['deployments'] if d.get('healthy')
                       and d.get('deployment_id','').endswith(':gpu-llama')
                       and matches(agent,d) and d['configured_context']>=required_slot_context(agent,minimum) and (agent!='fast-chat' or d.get('slots_total')==fast_chat_parallel(minimum)))
        if not matches(agent,d) or d['configured_context']<required_slot_context(agent,minimum) or (agent=='fast-chat' and d.get('slots_total')!=fast_chat_parallel(minimum)):
            raise RuntimeError('Loaded worker does not match requested model/context')
        record.update(status='open',instance=d['instance_id'],configured_context=d['configured_context'])
        save(path,record);print(json.dumps({'session':sid,'agent':agent,'node':n['id'],'context':d['configured_context'],'activated':change}))
    except Exception as error:
        if record['original']:
            record['status']='restore-required';save(path,record)
            try:
                close(SimpleNamespace(session=sid))
            except Exception as restore_error:
                raise RuntimeError('Activation failed: '+str(error)+'. Cleanup pending; run close '+sid+
                                   '. Cleanup error: '+str(restore_error)) from error
            state='Secondary unloaded' if 'ssh' in n else 'Original profile restored'
            raise RuntimeError('Activation failed: '+str(error)+'. '+state+'; session '+sid+' closed') from error
        path.unlink();lease(n['id']).unlink();raise

def close(a):
    path=session_path(a.session);s=read_session(path);n=node_by_id(s['node'])
    if s['status']=='closed':
        if lease(n['id']).exists() and lease(n['id']).read_text()==s['id']:lease(n['id']).unlink()
        print('Already closed');return
    keep_loaded=getattr(a,'keep_loaded',False)
    if keep_loaded and ('ssh' in n or s['status']!='open'):
        raise RuntimeError('--keep-loaded is only valid for an open primary session')
    clear_stale_request_lock(path,n)
    if lease(n['id']).read_text()!=s['id']:raise RuntimeError('Session lease mismatch')
    if 'ssh' in n:
        d=next(iter(loaded(n)),None)
        if d and d.get('state')!='idle':raise RuntimeError('Worker busy; unload deferred')
        if d and s.get('instance') and d['instance_id']!=s['instance']:
            raise RuntimeError('Worker changed externally; refusing unload')
        remote_unload(n)
    elif s['original'] and not keep_loaded:
        if (R/'state/discovery.lock').exists():raise RuntimeError('Discovery lock present; restore deferred')
        d=next(iter(loaded(n)),None)
        if d and d.get('state')!='idle':raise RuntimeError('Worker busy; restore deferred')
        current=read(R/n['config'])
        restored=(current==s['original'] and d and d.get('healthy')
                  and d.get('weight_file')==Path(s['original']['model_path']).name
                  and d.get('configured_context')==s['original']['context_size'])
        if not restored:
            if d and s.get('instance') and d['instance_id']!=s['instance']:raise RuntimeError('Worker changed externally; refusing overwrite')
            shell_script('stop-model.ps1',n['config']);save(R/n['config'],s['original'])
            shell_script('start-model.ps1',n['config']);wait_ready(s['original'],seconds=240)
    s['status']='closed';save(path,s);lease(n['id']).unlink()
    if 'ssh' in n:
        print('Closed; secondary unloaded')
    elif keep_loaded:
        print('Closed; worker kept loaded')
    else:
        print('Closed; original profile restored if changed')

def main():
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('list')
    o=sub.add_parser('open');o.add_argument('agent',type=str.lower,choices=AGENTS);o.add_argument('context',nargs='?',default='4k');o.add_argument('--node');o.add_argument('--activate',action='store_true');o.add_argument('--preset');o.add_argument('--project',default=str(Path.cwd()));o.add_argument('--parent',default=None);o.add_argument('--reasoning-budget',type=int,default=None)
    c=sub.add_parser('close');c.add_argument('session');c.add_argument('--keep-loaded',action='store_true',help='Release lease only; do not stop/start or restore profile')
    a=p.parse_args()
    if a.command=='list':
        for n in nodes():
            try:
                observed=collect(n)
                print(json.dumps({'node':n['id'],'loaded':[d for d in observed['deployments']
                                                       if d.get('healthy') and d.get('deployment_id','').endswith(':gpu-llama')],
                                  'ram':observed.get('ram'),'gpus':observed.get('gpus'),
                                  'reserved':lease(n['id']).exists()}))
            except Exception:print(json.dumps({'node':n['id'],'error':'unreachable'}))
    elif a.command=='open':open_session(a)
    elif a.command=='close':close(a)
if __name__=='__main__':
    try:main()
    except Exception as e:print(json.dumps({'error':str(e)}),file=sys.stderr);raise SystemExit(1)

