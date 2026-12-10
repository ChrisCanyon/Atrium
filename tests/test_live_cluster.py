import unittest,tempfile,time
from pathlib import Path
import cluster_observer as o
from cluster_probe import activity_metrics,lifetime_from_log,slot_snapshot

class ParallelSlotTelemetryTests(unittest.TestCase):
    def test_prefill_uses_current_task_and_separates_cached_tokens(self):
        raw={'id':0,'id_task':12,'n_ctx':4096,'is_processing':True,
             'n_prompt_tokens_processed':500,'n_prompt_tokens_cache':1000,
             'next_token':[{'n_decoded':0}]}
        log=('slot update_slots: id 0 | task 11 | new prompt, task.n_tokens = 9000\n'
             'slot update_slots: id 0 | task 12 | new prompt, task.n_tokens = 3000\n'
             'slot print_timing: id 0 | task 12 | prompt processing, n_tokens = 500, progress = 0.50, t = 5 s / 100 tokens per second\n')
        progress=slot_snapshot([raw],log,1)[0]['prefill']
        self.assertEqual(progress['processed_tokens'],500)
        self.assertEqual(progress['cached_tokens'],1000)
        self.assertEqual(progress['total_tokens'],2000)
        self.assertEqual(progress['fraction'],0.25)
        self.assertEqual(progress['tps'],100)

    def test_prefill_with_only_rounded_prompt_percentage_never_invents_total(self):
        raw={'id':1,'id_task':15,'n_ctx':4096,'is_processing':True,
             'n_prompt_tokens_processed':500,'n_prompt_tokens_cache':1000,
             'next_token':[{'n_decoded':0}]}
        log='slot print_timing: id 1 | task 15 | prompt processing, n_tokens = 500, progress = 0.50, t = 5 s / 100 tokens per second\n'
        progress=slot_snapshot([raw],log,2)[0]['prefill']
        self.assertIsNone(progress['total_tokens'])
        self.assertEqual(progress['fraction'],0.5)
        self.assertEqual(progress['scope'],'prompt')
        self.assertIsNone(slot_snapshot([raw],log.replace('task 15','task 16'),2)[0]['prefill']['fraction'])
        raw['next_token'][0]['n_decoded']=5
        self.assertIsNone(slot_snapshot([raw],log,2)[0]['prefill'])
        raw['is_processing']=False
        self.assertIsNone(slot_snapshot([raw],log,2)[0]['prefill'])

    def test_per_slot_rate_matches_active_task_and_omits_prompt(self):
        slots=[{'id':0,'id_task':12,'n_ctx':17408,'is_processing':True,'n_prompt_tokens':35,'prompt':'PRIVATE'},
               {'id':1,'id_task':13,'n_ctx':17408,'is_processing':False}]
        log='slot print_timing: id  0 | task 12 | n_gen = 100, tg = 6.70 t/s, tg_3s = 6.75 t/s'
        result=slot_snapshot(slots,log,2)
        self.assertEqual(result[0]['tps'],6.75)
        self.assertEqual(result[0]['generated_tokens'],100)
        self.assertEqual(result[0]['recent_average_tps'],6.70)
        self.assertIsNone(result[1]['tps'])
        self.assertNotIn('PRIVATE',str(result))
        self.assertIsNone(slot_snapshot(slots,log,20)[0]['tps'])

    def test_recent_average_survives_idle_and_uses_latest_rate_per_task(self):
        slots=[{'id':0,'id_task':17,'is_processing':False}, {'id':1,'id_task':18,'is_processing':False}]
        lines=[]
        for task,rate in enumerate((10,20,30,40,50,60),1):
            lines.append(f'slot print_timing: id 0 | task {task} | n_gen = 100, tg = {rate:.1f} t/s')
        lines.append('slot print_timing: id 0 | task 6 | n_gen = 120, tg = 70.0 t/s')
        lines.append('slot print_timing: id 1 | task 10 | n_gen = 100, tg = 5.0 t/s')
        result=slot_snapshot(slots,'\n'.join(lines),20)
        self.assertIsNone(result[0]['tps'])
        self.assertEqual(result[0]['recent_average_count'],5)
        self.assertEqual(result[0]['recent_average_tps'],42)
        self.assertEqual(result[1]['recent_average_tps'],5)


class TestLiveCluster(unittest.TestCase):
    def test_idle_old_and_new_request_no_false_dps(self):
        old='launch_slot_ task 1\nn_gen = 70, tg = 65 t/s, tg_3s = 66 t/s\n'
        self.assertEqual(activity_metrics(old,True,1)['dps'],66)
        self.assertNotIn('dps',activity_metrics(old,False,1))
        self.assertNotIn('dps',activity_metrics(old,True,11))
        self.assertNotIn('dps',activity_metrics(old+'launch_slot_ task 2',True,1))
        self.assertNotIn('dps',activity_metrics('n_gen = 99, tg = 78',True,1))
    def test_process_lifetime_counts_only_completed_logged_requests(self):
        log='''llama_server: initializing
slot launch_slot_: id 0 | task 11 | processing task
slot print_timing: id 0 | task 11 | prompt eval time = 100 ms / 21 tokens
slot print_timing: id 0 | task 11 | eval time = 200 ms / 12 tokens
slot print_timing: id 0 | task 11 | total time = 300 ms / 33 tokens
slot launch_slot_: id 0 | task 12 | processing task
slot print_timing: id 0 | task 12 | eval time = 200 ms / 8 tokens
'''
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'model.log';path.write_text(log)
            value=lifetime_from_log(path,time.time()-20)
            self.assertEqual((value['requests_started'],value['requests_completed']), (2,1))
            self.assertEqual((value['prompt_tokens'],value['completion_tokens']),(21,12))
            self.assertEqual(value['coverage'],'complete_log')
            path.write_text(log.replace('llama_server: initializing\n',''))
            self.assertEqual(lifetime_from_log(path,time.time()-20)['coverage'],'partial_log')
    def test_ssh_source_not_interpolated_in_command(self):
        node={'ssh':{'root':'C:/workspace/atrium','key':'key','host':'host','user':'user'}}
        code='x'*50000
        cmd=o.ssh_command(node,code)
        self.assertLess(len(' '.join(cmd)),2000)
        self.assertNotIn(code,' '.join(cmd))
        self.assertIn('StrictHostKeyChecking=yes',cmd)
        self.assertEqual(o.zlib.decompress(o.base64.b64decode(o.ssh_payload(code))).decode(),code)

if __name__=='__main__':unittest.main()
