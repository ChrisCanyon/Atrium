import tempfile
import unittest
from pathlib import Path
from gateway.runtime_adapters import llama_cache_args, validate_profile
from gateway.worker_profiles import CLEAR
from control.benchmark import _command


class LlamaCacheOptionsTests(unittest.TestCase):
    def test_defaults_and_safe_optional_flags(self):
        self.assertEqual(llama_cache_args({}), [])
        self.assertEqual(llama_cache_args({'lazy_mode':'on','moe_cache_mib':1024,
          'cpu_tensor_patterns':['per_layer_token_embd','token_embd']}),
          ['--lazy-mode','on','--moe-cache-mib','1024','-ot','per_layer_token_embd=CPU,token_embd=CPU'])

    def test_invalid_types_and_command_text_are_rejected(self):
        for changes in [{'lazy_mode':True},{'lazy_mode':'other'},{'moe_cache_mib':True},
          {'moe_cache_mib':-1},{'moe_cache_mib':'1024'},{'cpu_tensor_patterns':'all'},
          {'cpu_tensor_patterns':['a=CUDA']},{'cpu_tensor_patterns':['a,b']},
          {'cpu_tensor_patterns':['a " --port 99']},{'cpu_tensor_patterns':[None]},
          {'cpu_tensor_patterns':['a']*33}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):llama_cache_args(changes)

    def test_profile_and_benchmark_preserve_identical_options(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'server.exe').touch();(root/'model.gguf').touch()
            settings={'host':'127.0.0.1','port':8456,'context_size':8192,'model_path':'model.gguf','node_id':'test-node',
              'runtime_path':'server.exe','load_mode':'none','gpu_layers':999,'n_cpu_moe':6,
              'lazy_mode':'on','moe_cache_mib':1024,'cpu_tensor_patterns':['per_layer_token_embd']}
            validate_profile(settings,root)
            command=_command(settings,8192,1,8456,root)
            extra=llama_cache_args(settings)
            for flag,value in zip(extra[::2],extra[1::2]):
                self.assertEqual(command.count(flag),1)
                self.assertEqual(command[command.index(flag)+1],value)

    def test_worker_switches_clear_model_specific_options(self):
        for field in ['lazy_mode','moe_cache_mib','cpu_tensor_patterns']:self.assertIn(field,CLEAR)
