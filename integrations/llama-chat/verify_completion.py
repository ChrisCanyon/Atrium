"""Real pinned-library checks for completion, schemas, histories and cleanup."""
import json
from pathlib import Path
import sys
import time
import itertools
import argparse

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from runtime_maintenance.chat_helper import ChatHelper
OUT=None
TOOL={'type':'function','function':{'name':'write','parameters':{
    'type':'object','properties':{'path':{'type':'string'},'content':{'type':'string'},
    'options':{'type':'object','properties':{'count':{'type':'integer'},'enabled':{'type':'boolean'}},'required':['count','enabled'],'additionalProperties':False}},
    'required':['path','content'],'additionalProperties':False}}}

def tool_call(parameters,name='write'):
    return '<tool_call>\n<function='+name+'>\n'+''.join('<parameter='+key+'>\n'+value+'\n</parameter>\n' for key,value in parameters)+'</function>\n</tool_call>'

def main():
    global OUT
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',type=Path,required=True)
    parser.add_argument('--output-directory',type=Path,required=True)
    parser.add_argument('--executable',type=Path,default=ROOT/'runtime/builds/llama-chat/helper/Release/atrium-llama-chat.exe')
    args=parser.parse_args()
    OUT=args.output_directory
    OUT.mkdir(parents=True,exist_ok=True)
    results={'state':'running','cases':[],'production_changed':False}
    def record(name,**values):results['cases'].append({'case':name,'passed':True,**values})
    model=args.model
    exe=args.executable
    with ChatHelper(exe,model,OUT/'completion.stderr.log') as h:
        def prepare(**overrides):
            request={'messages':[{'role':'system','content':'Be precise.'},{'role':'user','content':'Write the file.'}],
                     'tools':[TOOL],'enable_thinking':True,'parallel_tool_calls':True,
                     'chat_template_kwargs':{'preserve_thinking':True,'reasoning_effort':'medium'}}
            request.update(overrides)
            return h.request('prepare',request=request)
        good=tool_call([('path','x.json'),('content','{"score":1}'),('options','{"count":2,"enabled":true}')])
        cases=[('valid nested call','</think>\n'+good,True,{}),
            ('object key order is irrelevant','</think>\n'+tool_call([('content','{"score":1}'),('options','{"enabled":true,"count":2}'),('path','x.json')]),True,{}),
            ('trailing whitespace','</think>\n'+good+'\n\n',True,{}),
            ('parallel batch','</think>\n'+good+'\n'+good,True,{}),
            ('missing closing tag','</think>\n'+good[:-12],False,{}),
            ('wrong function header','</think>\n'+good.replace('<function=write>','<parameter=write>'),False,{}),
            ('unknown function','</think>\n'+good.replace('function=write','function=erase'),False,{}),
            ('missing required argument','</think>\n'+tool_call([('path','x')]),False,{}),
            ('wrong nested type','</think>\n'+good.replace('"count":2','"count":"two"'),False,{}),
            ('unknown nested property','</think>\n'+good.replace('"count":2','"extra":2,"count":2'),False,{}),
            ('batch atomicity','</think>\n'+good+'\n'+good[:-12],False,{}),
            ('parallel disabled','</think>\n'+good+'\n'+good,False,{'parallel_tool_calls':False}),
            ('empty final response','</think>\n',False,{}),
            ('reasoning without final response','Still thinking.',False,{}),
            ('text response','</think>\nHello.',True,{}),
            ('required tool absent','</think>\nHello.',False,{'tool_choice':'required'})]
        for name,output,valid,overrides in cases:
            prepared=prepare(**overrides)
            try:
                response=h.request('parse',context=prepared['context'],output=output)
                if not valid:raise AssertionError('Unexpected acceptance: '+name+': '+repr(response))
                record(name)
            except ValueError as error:
                if valid:raise
                record(name,rejected=str(error))
            # Finished/invalid parse contexts must always be released.
            try:h.request('feed',context=prepared['context'],output='x')
            except ValueError:pass
            else:raise AssertionError('Completed context was reusable')
        prepared=prepare()
        response=h.request('parse',context=prepared['context'],output='Still thinking.',finish_reason='length')
        assert response['message']['reasoning_content']=='Still thinking.'
        record('reasoning truncated by output budget remains length, not false stop')
        for size in (1,7,31):
            prepared=prepare()
            output='Working.</think>\n'+good
            for offset in range(0,len(output),size):h.request('feed',context=prepared['context'],output=output[offset:offset+size])
            response=h.request('parse',context=prepared['context'])
            args=json.loads(response['message']['tool_calls'][0]['function']['arguments'])
            assert args=={'path':'x.json','content':'{"score":1}','options':{'count':2,'enabled':True}}
            record('chunked complete call',chunk_size=size)
        for arguments in itertools.permutations([('path','x.json'),('content','123'),('options','{"enabled":true,"count":2}')]):
            prepared=prepare()
            response=h.request('parse',context=prepared['context'],output='</think>\n'+tool_call(arguments))
            assert len(response['message']['tool_calls'])==1
            record('optional arguments may interleave required arguments',order=[key for key,value in arguments])
        prepared=prepare(tool_choice={'type':'function','function':{'name':'write'}})
        response=h.request('parse',context=prepared['context'],output='</think>\n'+good)
        assert response['message']['tool_calls'][0]['function']['name']=='write'
        record('named tool choice')
        history=[{'role':'system','content':'Retain this exact instruction.'},
                 {'role':'user','content':'Create x.json.'},
                 {'role':'assistant','content':'','reasoning_content':'Need the write tool.',
                  'tool_calls':[{'id':'call_1','type':'function','function':{'name':'write','arguments':'{"path":"x.json","content":"123"}'}}]},
                 {'role':'tool','tool_call_id':'call_1','content':'Saved x.json.'},
                 {'role':'assistant','content':'Done.','reasoning_content':'Confirmed the write.'},
                 {'role':'user','content':'Now read it.'}]
        first=prepare(messages=history)
        h.request('forget',context=first['context'])
        second=prepare(messages=history)
        assert first['tokens']==second['tokens']
        assert 'Need the write tool.' in second['prompt'] and 'Saved x.json.' in second['prompt']
        assert second['gen_prompt_begin']>0 and second['gen_prompt_begin']<len(second['tokens'])
        h.request('forget',context=second['context'])
        record('tool history, reasoning preservation and repeat token parity',tokens=len(first['tokens']))
        for _ in range(16):
            prepared=prepare();h.request('forget',context=prepared['context'])
        record('cancelled context cleanup beyond capacity')
        start=time.perf_counter()
        prepared=prepare(messages=[{'role':'user','content':'def route(request):\n    return request\n'*18000}])
        assert len(prepared['tokens'])>100000
        h.request('forget',context=prepared['context'])
        record('bounded large context round trip',tokens=len(prepared['tokens']),seconds=time.perf_counter()-start)
        results['capabilities']=h.request('capabilities')
    results['state']='passed'
    (OUT/'completion-verification.json').write_text(json.dumps(results,indent=2))
    print(json.dumps({'state':results['state'],'cases':len(results['cases'])}))

if __name__=='__main__':main()
