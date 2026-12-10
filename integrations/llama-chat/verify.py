"""Exercise the real upstream libraries, without loading weights for inference."""
import json
import argparse
from pathlib import Path
import sys
import time
import psutil

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from runtime_maintenance.chat_helper import ChatHelper

EXE = ROOT/'runtime/builds/llama-chat/helper/Release/atrium-llama-chat.exe'
WRITE = {'type':'function', 'function':{'name':'write', 'parameters':{
    'type':'object', 'properties':{'content':{'type':'string'}, 'path':{'type':'string'}},
    'required':['content','path'], 'additionalProperties':False}}}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',type=Path,required=True)
    parser.add_argument('--output-directory',type=Path,required=True)
    parser.add_argument('--executable',type=Path,default=EXE)
    args=parser.parse_args()
    work=args.output_directory
    work.mkdir(parents=True,exist_ok=True)
    results = {'cases': [], 'production_connected':False}
    start = time.perf_counter()
    with ChatHelper(args.executable, args.model, work/'llama-chat-helper.stderr.log') as helper:
        results['capabilities'] = helper.request('capabilities')
        results['metadata_startup_seconds'] = time.perf_counter()-start
        memory = psutil.Process(helper.process.pid).memory_info()
        results['memory_bytes'] = {'working_set':memory.rss, 'private':getattr(memory,'private',memory.vms)}
        for special in ('<tool_call>', '</tool_call>', '<think>', '</think>'):
            tokens = helper.request('tokenize', text=special, parse_special=False)['tokens']
            assert len(tokens) == 1, (special, tokens)
            results['cases'].append({'case':'user-defined:'+special, 'tokens':tokens})
        control = helper.request('tokenize', text='<|im_end|>', parse_special=False)['tokens']
        enabled = helper.request('tokenize', text='<|im_end|>', parse_special=True)['tokens']
        assert len(control)>1 and len(enabled)==1
        results['cases'].append({'case':'control gating','passed':True})
        def prepare(tools=True):
            return helper.request('prepare', request={'messages':[
                {'role':'system','content':'Be helpful.'}, {'role':'user','content':'Write a file.'}],
                'tools':[WRITE] if tools else [], 'enable_thinking':True,
                'chat_template_kwargs':{'reasoning_effort':'medium','preserve_thinking':True}})
        prepared=prepare()
        results['format']=prepared['format']
        results['prompt_tokens']=len(prepared['tokens'])
        helper.request('forget', context=prepared['context'])
        tool = '<tool_call>\n<function=write>\n<parameter=content>\n{"score":1}\n</parameter>\n<parameter=path>\nx.json\n</parameter>\n</function>\n</tool_call>'
        for name, output, tools in [('text','Done.</think>\nHello.',False),
                ('typed-string', '</think>\n'+tool,True),
                ('parallel','</think>\n'+tool+'\n'+tool.replace('x.json','y.json'),True)]:
            prepared=prepare(tools)
            parsed=helper.request('parse',context=prepared['context'],output=output)
            message=parsed['message']
            if tools:
                calls=message.get('tool_calls',[])
                assert len(calls)==(2 if name=='parallel' else 1), parsed
                arguments=calls[0]['function']['arguments']
                if isinstance(arguments,str): arguments=json.loads(arguments)
                assert arguments=={'content':'{"score":1}','path':'x.json'}, parsed
            else: assert message.get('content','').strip()=='Hello.',parsed
            results['cases'].append({'case':name,'passed':True})
        prepared=prepare()
        streamed='</think>\n'+tool
        for offset in range(0,len(streamed),7):
            helper.request('feed',context=prepared['context'],output=streamed[offset:offset+7])
        final=helper.request('parse',context=prepared['context'])['message']
        assert len(final.get('tool_calls',[]))==1,final
        arguments=final['tool_calls'][0]['function']['arguments']
        if isinstance(arguments,str):arguments=json.loads(arguments)
        assert arguments=={'content':'{"score":1}','path':'x.json'},final
        results['cases'].append({'case':'seven-character streaming chunks','passed':True})
        # Compatibility repairs are deliberately NOT reimplemented in the helper.
        for text in ('</think>\n'+tool.replace('<function=write>','<parameter=write>'),
                     '</think>\n'+tool[:-12]):
            prepared=prepare()
            try:
                parsed=helper.request('parse',context=prepared['context'],output=text)
                row={'parsed_tool_count':len(parsed['message'].get('tool_calls',[])),
                     'has_literal_text':bool(parsed['message'].get('content'))}
            except ValueError as error:
                row={'parser_error':str(error)}
            results['cases'].append({'case':'synthetic malformed tool output',**row})
        # Exhaustion and release behavior must be explicit, not an unbounded parser leak.
        contexts=[prepare()['context'] for _ in range(8)]
        try:
            prepare()
            raise AssertionError('Expected bounded parser capacity')
        except ValueError as error:
            assert 'Release a parser context' in str(error),error
        for context in contexts: assert helper.request('forget',context=context)['released']
        results['cases'].append({'case':'bounded parser contexts and release','passed':True})
        elapsed=[]
        for _ in range(20):
            start=time.perf_counter()
            helper.request('tokenize',text='A short metadata-only tokenizer request.')
            elapsed.append((time.perf_counter()-start)*1000)
        results['tokenize_roundtrip_ms']={'mean':sum(elapsed)/len(elapsed),'max':max(elapsed)}
    (work/'llama-chat-helper-verification.json').write_text(json.dumps(results,indent=2))
    print(json.dumps(results,indent=2))

if __name__=='__main__':main()
