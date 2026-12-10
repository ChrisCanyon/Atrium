"""Run the shared cached-context suite against an isolated QuestWend runtime.

Example: python scripts/benchmarks/questwend-context-fill.py --model models/...
  --corpus state/logs/context-corpus/source.txt --targets 128000 --reuse-turns 5
  --output state/logs/flash-next-128k-cached
"""

import argparse
import hashlib
import html
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import psutil

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from control import benchmark, jobs
from control.questwend_benchmark import QuestWendServer


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2), encoding='utf-8')
    temporary.replace(path)


def operator(*arguments):
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/cluster-admin.py'), *map(str, arguments)],
                            cwd=ROOT, capture_output=True, text=True, check=True, timeout=60,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    return json.loads(result.stdout)


def prepare_prompts(settings, corpus, targets, folder):
    tokenizer = ROOT / 'runtime/questwend-rpc-prototype/qw-tokenize.exe'
    environment = QuestWendServer(settings, settings['context_size'], 1, ROOT,
                                 lambda: False, folder / 'unused.log').environment([str(tokenizer)])
    encoded = subprocess.run([str(tokenizer), '-m', str(ROOT / settings['model_path']), '-f', str(corpus)],
                             capture_output=True, check=True, timeout=180, env=environment,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    ids = encoded.stdout.splitlines()
    if len(ids) < targets[-1]:
        raise ValueError(f'Corpus contains {len(ids)} tokens; need {targets[-1]}')
    texts = []
    previous = 0
    for index, target in enumerate(targets, 1):
        selected = b'\n'.join(ids[previous:target]) + b'\n'
        decoded = subprocess.run([str(tokenizer), '-m', str(ROOT / settings['model_path']), '-d'],
                                 input=selected, capture_output=True, check=True, timeout=180, env=environment,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        text = decoded.stdout.decode('utf-8', errors='ignore')
        (folder / f'user-context-{index:02}.txt').write_text(text, encoding='utf-8')
        texts.append(text)
        previous = target
    return iter(texts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True)
    parser.add_argument('--corpus', required=True, type=Path)
    parser.add_argument('--targets', nargs='+', type=int, default=[128000])
    parser.add_argument('--context', type=int, default=131072)
    parser.add_argument('--reuse-turns', type=int, default=5)
    parser.add_argument('--output-tokens', type=int, default=128)
    parser.add_argument('--vram-budget', default='21G')
    parser.add_argument('--ssd-direct', action='store_true')
    parser.add_argument('--rpc', help='Existing isolated loopback RPC tunnel')
    parser.add_argument('--devices', default='0,1,2')
    parser.add_argument('--gpu-split', default='auto')
    parser.add_argument('--weight-index', type=Path)
    parser.add_argument('--prefetch-profile', type=Path)
    parser.add_argument('--load-timeout-seconds', type=int, default=300)
    parser.add_argument('--task-suite', choices=('story', 'mixed'), default='story')
    parser.add_argument('--trace-experts', action='store_true')
    parser.add_argument('--max-history-reprocess-tokens', type=int, default=512)
    parser.add_argument('--cuda-runtime-path', help='Optional installed CUDA DLL directory')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if not args.targets or args.targets != sorted(set(args.targets)) or args.targets[0] < 256:
        parser.error('Targets must be increasing and at least 256 tokens')
    folder = args.output.resolve()
    if not folder.is_relative_to(ROOT / 'state/logs'):
        parser.error('Output must be under the node state/logs directory')
    folder.mkdir(parents=True, exist_ok=True)
    if (folder / 'status.json').exists():
        parser.error('Existing results are preserved; choose a new output folder')
    settings = {'model_path': args.model, 'runtime_engine': 'questwend',
                'runtime_path': 'runtime/questwend-rpc-prototype/qw-server.exe',
                'context_size': args.context, 'parallel': 1, 'threads': 8,
                'vram_budget': args.vram_budget, 'ngram_cache_mib': 4096,
                'ssd_direct': args.ssd_direct, 'cuda_runtime_path': args.cuda_runtime_path}
    settings['load_timeout_seconds'] = args.load_timeout_seconds
    if args.rpc:
        if not args.weight_index or not args.weight_index.is_file():
            parser.error('RPC tests need an existing local weight index')
        settings.update(rpc=args.rpc, devices=args.devices, gpu_split=args.gpu_split,
                        weight_index=str(args.weight_index.resolve()))
    if args.prefetch_profile:
        if not args.prefetch_profile.is_file() and not list(args.prefetch_profile.parent.glob(args.prefetch_profile.name + '.gpu*')):
            parser.error('Startup profile does not exist')
        settings['prefetch_profile'] = str(args.prefetch_profile.resolve())
    if args.trace_experts:
        settings['routing_profile_directory'] = str(folder / 'routing')
    options = {'run_id': 'questwend-' + folder.name, 'targets': args.targets,
               'reuse_turns': args.reuse_turns, 'output_tokens': args.output_tokens,
               'max_history_reprocess_tokens': args.max_history_reprocess_tokens,
               'reply_instruction': 'Write the next part of a fantasy travel diary in at least 200 words. Begin immediately.'}
    if args.task_suite == 'mixed':
        options['reply_instructions'] = [
            'Write an original fantasy scene with two characters and a conflict, in at least 200 words.',
            'Implement a Python LRU cache using an ordered dictionary. Show complete code and explain its complexity.',
            'A tank starts with 120 liters, gains 9 liters per minute and loses 5. After 7 minutes the inlet stops. Calculate when it empties and explain the steps.',
            'Extract at least eight concrete facts from the reference material into a JSON object with source labels and concise explanations.',
            'Design SQL tables and indexes for a library lending system. Include example queries and explain your choices.',
            'Explain how a plant converts sunlight into stored energy. Include the main stages and how they relate.',
            'Compare two plans for a remote research outpost: solar batteries or a fuel generator. Discuss logistics and tradeoffs.',
            'Translate this into Spanish, French, German and Mandarin, labelling each language: The courier reached the mountain village at dusk carrying a sealed letter and a broken compass.',
            'Give a structured travel itinerary for a fictional coastal city with museums, boats and mountain trails. Explain the order of activities.',
            'Explain a proof that the square root of two is irrational, with clear steps and the contradiction.',
            'Draft a professional letter explaining a delayed delivery, apologizing and offering two concrete remedies.',
            'Explain TCP versus UDP using a multiplayer game and a file transfer as examples. Discuss reliability and latency.',
        ]
    save(folder / 'settings.json', {'settings': settings, 'options': options,
         'corpus_sha256': hashlib.sha256(args.corpus.read_bytes()).hexdigest()})
    result = {'kind': 'curve', 'settings': settings, 'steps': []}
    cancel_file = folder / 'cancel'
    stopped = threading.Event()
    failure = []
    publication = {'revision': None, 'replaced': False}

    def cancelled():
        low_memory = psutil.virtual_memory().available < 2 * 2**30
        if low_memory and not failure:
            failure.append('Stopped at the 2 GiB available RAM floor')
        return cancel_file.exists() or low_memory

    def emit(value):
        nonlocal result
        result = value
        save(folder / 'results.json', result)
        save(folder / 'status.json', {'state': 'running', 'completed': len(value['steps']),
                                    'current_target': value.get('current_target'),
                                    'current_prefill_tokens': value.get('current_prefill_tokens')})

    def publish():
        while not stopped.is_set():
            try:
                if publication['revision'] is not None and operator('workspace-status').get('revision') != publication['revision']:
                    publication['replaced'] = True
                    return
                status = json.loads((folder / 'status.json').read_text())
                log = Path(result.get('log', ''))
                text = log.read_text(encoding='utf-8', errors='replace')[-8000:] if log.is_file() else ''
                rows = [{key: row.get(key) for key in ('turn', 'prompt_tokens', 'cached_tokens', 'new_prefill_tokens',
                            'generation_tps', 'ttft_seconds', 'physical_disk_read_bytes')} for row in result['steps']]
                payload = html.escape(json.dumps({'status': status, 'completed_turns': rows}, indent=2))
                page = folder / 'workspace.html'
                page.write_text(f'''<!doctype html><html><meta charset="utf-8"><style>body{{background:#101a23;color:#e2eef4;font:16px system-ui;padding:24px}}pre{{white-space:pre-wrap;background:#192a36;padding:18px;border-radius:12px}}</style><h1>Flash-Next · 128K cached-context test</h1><p>One continuous session. Placement: {html.escape(settings.get('vram_budget', ''))}. Initial prefill and cached follow-ups measured separately. RAM/pagefile, GPU usage and system physical disk reads recorded. Gateway remains running; model left unloaded afterward.</p><pre>{payload}</pre><pre>{html.escape(text)}</pre></html>''', encoding='utf-8')
                publication['revision'] = operator('workspace-publish', page)['revision']
            except Exception as error:
                print(f'Workspace publication: {error!r}', flush=True)
            stopped.wait(15)

    reserved = False
    publisher = None
    try:
        save(folder / 'status.json', {'state': 'preparing_prompt', 'completed': 0})
        prompts = prepare_prompts(settings, args.corpus, args.targets, folder)
        # The gateway owns reservations; this native runtime test uses the same
        # existing lab reservation/release path as the dashboard test suite.
        status = operator('status')
        if any(row.get('active_requests') for row in status['deployments'].values()):
            raise RuntimeError('A published model is busy')
        unloaded = set()
        for alias, route in status['aliases'].items():
            deployment = status['deployments'].get(route.get('deployment'), {})
            if deployment.get('manager') == 'local' and deployment.get('ready') and route['deployment'] not in unloaded:
                operator('unload', alias)
                unloaded.add(route['deployment'])
        acquired = jobs.gateway('lab-acquire', {'node': 'primary'})
        reserved = True
        if acquired.get('unloaded'):
            raise RuntimeError('A model became loaded between idle check and reservation')
        save(folder / 'status.json', {'state': 'starting', 'completed': 0})
        publisher = threading.Thread(target=publish, daemon=True)
        publisher.start()
        result = benchmark.execute(settings, 'curve', options, emit, cancelled, ROOT,
             server_factory=QuestWendServer, prompt_builder=lambda base, count: next(prompts))
        save(folder / 'results.json', result)
        save(folder / 'status.json', {'state': 'done', 'completed': len(result['steps'])})
    except BaseException as error:
        save(folder / 'results.json', result)
        save(folder / 'status.json', {'state': 'failed', 'completed': len(result['steps']),
                                    'error': failure[0] if failure else repr(error)})
        raise
    finally:
        if reserved:
            released = jobs.gateway('lab-release', {'node': 'primary'})
            save(folder / 'release.json', released)
        # Publish the final state once, then stop the background publisher.
        if publisher:
            time.sleep(1)
        stopped.set()
        if publisher:
            publisher.join(timeout=25)
        print((folder / 'status.json').read_text(), flush=True)


if __name__ == '__main__':
    main()
