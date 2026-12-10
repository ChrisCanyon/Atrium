"""Read-only node probe; reusable over the existing verified SSH connection."""
import json,math,re,sys,subprocess,time,urllib.request
from pathlib import Path
from datetime import datetime,timezone
import psutil
from node_inventory import collect_inventory

def api(config, path, timeout=2):
    """Keep the SSH-shipped probe independent of new controller modules."""
    key = Path('state/model-api-key.txt').read_text(encoding='utf-8-sig').strip()
    request = urllib.request.Request(
        f"http://127.0.0.1:{config['port']}{path}",
        headers={'Authorization': 'Bearer ' + key},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)

LIFETIME_LOG_BYTES=8*1024*1024
TASK_LINE=re.compile(r'\| task\s+(-?\d+)\s+\|')
TOKEN_LINE=re.compile(r'/\s*(\d+)\s+tokens\b')


def lifetime_from_log(path,process_started):
    """Count completed runtime requests in this process's log, with coverage stated."""
    try:
        stat=path.stat();size=stat.st_size
        if stat.st_mtime+1<process_started:raise OSError('Log predates worker')
        with path.open('rb') as stream:
            offset=max(0,size-LIFETIME_LOG_BYTES)
            stream.seek(offset)
            if offset:stream.readline()
            raw=stream.read().decode('utf-8','replace')
    except OSError:
        return {'source':'runtime_log','coverage':'unavailable','requests_started':None,
                'requests_completed':None,'prompt_tokens':None,'completion_tokens':None}
    startup=offset==0 and 'llama_server: initializing' in raw[:4096]
    tasks={};started=set();finished=set();prompt=completion=0;missing=False
    for line in raw.splitlines():
        found=TASK_LINE.search(line)
        if not found:continue
        task=found.group(1)
        if 'launch_slot_' in line:started.add(task)
        if 'print_timing' not in line:continue
        token=TOKEN_LINE.search(line)
        if not token:continue
        count=int(token.group(1));row=tasks.setdefault(task,{})
        if 'prompt eval time' in line:row['prompt']=count
        elif re.search(r'\beval time\b',line):row['completion']=count
        elif 'total time' in line and task not in finished:
            finished.add(task)
            if 'prompt' in row and 'completion' in row:
                prompt+=row['prompt'];completion+=row['completion']
            else:missing=True
    coverage='complete_log' if startup and not missing else 'partial_log'
    return {'source':'runtime_log','coverage':coverage,'requests_started':len(started),
            'requests_completed':len(finished),'prompt_tokens':prompt if not missing else None,
            'completion_tokens':completion if not missing else None}

SLOT_RATE_LINE=re.compile(r"slot\s+print_timing: id\s+(\d+)\s+\| task\s+(\d+)\s+\| n_gen\s*=\s*(\d+), tg\s*=\s*([\d.]+) t/s(?:, tg_3s\s*=\s*([\d.]+) t/s)?")
SLOT_PREFILL_LINE = re.compile(
    r'slot\s+[^:\n]+: id\s+(\d+)\s+\| task\s+(\d+)\s+\| '
    r'prompt processing(?: progress)?,[^\n]*?n_tokens\s*=\s*(\d+)'
    r'[^\n]*?progress\s*=\s*([\d.]+)([^\n]*)')
SLOT_PROMPT_LINE = re.compile(
    r'slot\s+[^:\n]+: id\s+(\d+)\s+\| task\s+(\d+)\s+\| '
    r'new prompt,[^\n]*?task\.n_tokens\s*=\s*(\d+)')


def prefill_progress(processed, total, cached, rate, sample_age, prompt_fraction=None):
    """Keep uncached work separate from an optional whole-prompt percentage."""
    if type(processed) is not int or processed < 0 or type(cached) is not int or cached < 0:
        return None
    if total is not None and (type(total) is not int or total <= 0 or processed > total):
        return None
    rate = rate if isinstance(rate, (int, float)) and math.isfinite(rate) and rate > 0 else None
    fresh = sample_age is not None and sample_age <= 15
    fraction = processed / total if total else prompt_fraction
    if fraction is not None and (not math.isfinite(fraction) or not 0 <= fraction <= 1):
        fraction = None
    return {'processed_tokens': processed, 'total_tokens': total, 'cached_tokens': cached,
            'fraction': fraction, 'scope': 'uncached' if total else 'prompt',
            'tps': rate if fresh else None, 'sample_age_seconds': sample_age,
            'stale': not fresh}


def llama_prefill(raw, log_text, log_age, generated):
    """Use current slot counters and task-matched scalar progress log lines."""
    if not raw.get('is_processing'):
        return None
    decoded = raw.get('next_token', [{}])[0].get('n_decoded') if raw.get('next_token') else None
    if (decoded is not None and decoded > 0) or generated is not None:
        return None
    key = (raw.get('id'), raw.get('id_task'))
    matches = [match for match in SLOT_PREFILL_LINE.finditer(log_text)
               if (int(match[1]), int(match[2])) == key]
    current = matches[-1] if matches else None
    processed = raw.get('n_prompt_tokens_processed')
    cached = raw.get('n_prompt_tokens_cache', 0)
    if processed is None and current:
        processed = int(current[3])
    targets = [int(match[3]) for match in SLOT_PROMPT_LINE.finditer(log_text)
               if (int(match[1]), int(match[2])) == key]
    prompt_total = raw.get('n_prompt_tokens_total') or (targets[-1] if targets else None)
    total = prompt_total - cached if type(prompt_total) is int and type(cached) is int else None
    rate_match = re.search(r'/\s*([\d.]+) tokens per second', current[5]) if current else None
    fraction = float(current[4]) if current else None
    rate = float(rate_match[1]) if rate_match else None
    # The percentage may come from an older log sample; do not invent an exact
    # denominator from its rounded value or use the allocated context as a target.
    return prefill_progress(processed, total, cached, rate, log_age, fraction)


def slot_snapshot(slots, log_text, log_age):
    """Project only scalar runtime slot telemetry; never include prompt text."""
    rates={};history={}
    for match in SLOT_RATE_LINE.finditer(log_text):
        sid,task=int(match[1]),int(match[2])
        generated,rate=int(match[3]),float(match[5] or match[4])
        rates[(sid,task)]=(generated,rate)
        history.setdefault(sid,{})[task]=float(match[4])
    result=[]
    for raw in slots:
        sid=raw.get('id');task=raw.get('id_task');busy=bool(raw.get('is_processing'))
        recent=rates.get((sid,task)) if busy and log_age is not None and log_age<=10 else None
        completed=list(history.get(sid,{}).values())[-5:]
        progress = llama_prefill(raw, log_text, log_age, recent[0] if recent else None)
        result.append({'id':sid,'busy':busy,'context_limit':raw.get('n_ctx'),
                       'prompt_tokens':raw.get('n_prompt_tokens') if busy else None,
                       'generated_tokens':recent[0] if recent else None,
                       'tps':recent[1] if recent else None,
                       'recent_average_tps':sum(completed)/len(completed) if completed else None,
                       'recent_average_count':len(completed), 'prefill': progress})
    return result


def runtime_log_tail(path, process_started):
    """Read a bounded telemetry tail only when this process has written the log."""
    try:
        stat = path.stat()
        if stat.st_mtime + 1 < process_started:
            return '', None
        with path.open('rb') as stream:
            stream.seek(max(0, stat.st_size - 16384))
            text = stream.read().decode('utf-8', 'replace')
        return text, max(0, time.time() - stat.st_mtime)
    except OSError:
        return '', None


def questwend_snapshot(text, log_age, context_limit):
    """Adapt QuestWend's scalar log telemetry to the dashboard's single slot."""
    startup = text.rfind('QuestWend server:')
    if startup >= 0:
        text = text[startup:]
    requests = list(re.finditer(r'\] req: (\d+) tok(?: \+img)?, KV reuse (\d+) \([^)]*\), prefill (\d+)', text))
    completed = list(re.finditer(r'\] done: prefill ([\d.]+) tok/s \((\d+) tok\), gen ([\d.]+) tok/s \((\d+) tok\)', text))
    recent_rates = [float(match[3]) for match in completed if int(match[4]) > 0][-5:]
    current = text[requests[-1].start():] if requests else ''
    finished = bool(re.search(r'\] done:|client gone during prefill|stream error:|generation error:', current))
    known = bool(requests or startup >= 0)
    busy = bool(requests and not finished)
    state = 'processing' if busy else 'idle' if known else 'unknown'
    prompt = int(requests[-1][1]) if requests else None
    cached = int(requests[-1][2]) if requests else 0
    progress = list(re.finditer(r'\bprefill (\d+)/(\d+) \([^)]*\) ([\d.]+) tok/s', current))
    generation = list(re.finditer(r'\] gen (\d+) tok, ([\d.]+) tok/s', current))
    fresh = log_age is not None and log_age <= 15
    generated = int(generation[-1][1]) if busy and generation else None
    rate = float(generation[-1][2]) if busy and generation and fresh else None
    prefill_rate = float(progress[-1][3]) if busy and progress and not generation and fresh else None
    prefill = None
    if busy and not generation:
        state = 'prefill'
        prefill = prefill_progress(int(progress[-1][1]) if progress else 0,
                                  int(requests[-1][3]), cached, prefill_rate, log_age)
    if busy and generation:
        state = 'generating'
    if not busy and completed and requests and completed[-1].start() > requests[-1].start():
        generated = int(completed[-1][4])
    used = (prompt + (generated or 0)) if prompt is not None else None
    if busy and not generation:
        used = cached + int(progress[-1][1]) if progress else cached
    slot = {'id': 0, 'busy': busy if known else None, 'context_limit': context_limit,
            'prompt_tokens': prompt if busy else None, 'generated_tokens': generated if busy else None,
            'tps': rate, 'recent_average_tps': sum(recent_rates) / len(recent_rates) if recent_rates else None,
            'recent_average_count': len(recent_rates), 'prefill': prefill}
    return {'state': state, 'dps': rate, 'prefill_tps': prefill_rate, 'prefill': prefill, 'context_used': used,
            'slots_busy': int(busy) if known else None, 'slots_total': 1, 'slots': [slot],
            'runtime_sample_age_seconds': log_age,
            'last_generation_tps': recent_rates[-1] if recent_rates else None,
            'dps_source': 'QuestWend current-request log' if rate is not None else None}


def image_service_process():
    """Return the loopback sprite listener's working set, never its arguments."""
    try:
        for connection in psutil.net_connections(kind='tcp'):
            if connection.status!='LISTEN' or not connection.laddr or connection.laddr.port!=8012 or not connection.pid:
                continue
            process=psutil.Process(connection.pid)
            if not any(Path(arg).name.lower()=='image_server.py' for arg in process.cmdline()):
                continue
            return {'working_set_bytes': process.memory_info().rss}
    except (psutil.NoSuchProcess,psutil.AccessDenied,OSError):
        pass
    return {'working_set_bytes': None}


def probe(root,config_file):
    root=Path(root);cfg=json.loads((root/config_file).read_text(encoding='utf-8-sig'));inv=collect_inventory(root,config_file)
    out={k:inv[k] for k in ('node_id','observed_at','cpu','ram','gpus','errors')};out['deployments']=[]
    out['image_service_process']=image_service_process()
    try:
        readings=subprocess.run(['nvidia-smi','--query-gpu=uuid,temperature.gpu,power.draw,clocks.current.sm,pstate','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=3)
        byid={}
        for line in readings.stdout.splitlines():
            parts=[part.strip() for part in line.split(',')]
            if len(parts)==5:byid[parts[0]]=parts[1:]
        for gpu in out['gpus']:
            values=byid.get(gpu.get('uuid'))
            if not values:continue
            def numeric(value):
                try:return float(value)
                except (TypeError,ValueError):return None
            gpu['temperature_c']=numeric(values[0])
            gpu['power_draw_w']=numeric(values[1])
            gpu['sm_clock_mhz']=numeric(values[2])
            gpu['performance_state']=values[3] if values[3].startswith('P') else None
    except Exception:pass
    for source in inv['deployments']:
        if not source.get('process_running'):continue
        d={k:source.get(k) for k in ('deployment_id','node_id','weight_file','quantization','process_rss_bytes')};d.update(healthy=False,state='unknown',dps=None,prefill_tps=None,context_used=None,reasoning_budget=None)
        if source.get('config_file') and source.get('pid_file'):
            try:worker=json.loads((root/source['config_file']).read_text(encoding='utf-8-sig'));pidfile=source['pid_file'];logfile=source.get('log_file') or 'logs/model.stderr.log'
            except Exception:continue
        else:worker=cfg;pidfile='state/model.pid';logfile='logs/model.stderr.log'
        try:
            process=psutil.Process(int((root/pidfile).read_text(encoding='utf-8-sig')));args=process.cmdline();started=process.create_time();d['instance_id']=source['node_id']+':'+str(process.pid)+':'+str(int(started))
            d['started_at']=datetime.fromtimestamp(started,timezone.utc).isoformat()
            d['uptime_seconds']=max(0,time.time()-started)
            def option(flag,default=None):
                try:return args[args.index(flag)+1]
                except (ValueError,IndexError):return default
            d['weight_file']=Path(option('-m',source.get('weight_file') or '')).name
            d['threads']=int(option('-t',worker.get('threads') or 0));d['gpu_layers']=int(option('-ngl',worker.get('gpu_layers') or 0));d['cpu_expert_layers']=int(option('--n-cpu-moe',worker.get('n_cpu_moe') or 0));d['reasoning_budget']=int(option('--reasoning-budget',worker.get('reasoning_budget') or 0))
            live=api(worker,'/v1/models',timeout=2)['data'][0];d.update(alias=live['id'],configured_context=live.get('meta',{}).get('n_ctx'),native_context=live.get('meta',{}).get('n_ctx_train'),quantization=live.get('meta',{}).get('ftype'),healthy=True)
            log=root/logfile
            text,age=runtime_log_tail(log,started)
            if worker.get('runtime_kind')=='questwend':
                d['configured_context']=int(option('--n-ctx',worker.get('context_size')))
                d['quantization']=source.get('quantization')
                d.update(questwend_snapshot(text,age,d['configured_context']))
            else:
                slots=api(worker,'/slots',timeout=2);busy=any(s.get('is_processing') for s in slots);d['state']='processing' if busy else 'idle';d['slots_busy']=sum(bool(s.get('is_processing')) for s in slots);d['slots_total']=len(slots)
                d['context_used']=sum(s.get('n_prompt_tokens',0) for s in slots if s.get('is_processing')) or None
                d['lifetime']=lifetime_from_log(log,started)
                d['slots']=slot_snapshot(slots,text,age)
                d.update(activity_metrics(text,busy,age))
                prefilling = [slot['prefill'] for slot in d['slots'] if slot.get('prefill')]
                if prefilling and d['state'] != 'generating':
                    d['state'] = 'prefill'
                d['prefill'] = prefilling[0] if len(prefilling) == 1 else None
        except Exception:d['error']='Runtime details unavailable'
        out['deployments'].append(d)
    return out

def activity_metrics(text,busy,age):
    """Runtime rolling throughput only after the latest request launch."""
    result={'runtime_sample_age_seconds':age,'last_generation_tps':None}
    history=list(re.finditer(r'n_gen\s*=\s*(\d+).*?tg\s*=\s*([\d.]+)',text))
    if history:result['last_generation_tps']=float(history[-1][2])
    boundary=max(text.rfind('new_prompt'),text.rfind('launch_slot_'),text.rfind('new task'))
    current=text[boundary:] if boundary>=0 else ''
    rates=list(re.finditer(r'n_gen\s*=\s*(\d+).*?tg\s*=\s*([\d.]+)(?:.*?tg_3s\s*=\s*([\d.]+))?',current))
    if busy and age is not None and age<=10 and rates:
        rate=rates[-1];result.update(state='generating',dps=float(rate[3] or rate[2]),generated_tokens=int(rate[1]),dps_source='llama.cpp tg_3s' if rate[3] else 'llama.cpp current-request tg')
    return result

if __name__=='__main__':print(json.dumps(probe(Path('.').resolve(),sys.argv[1] if len(sys.argv)>1 else 'config.json')))
