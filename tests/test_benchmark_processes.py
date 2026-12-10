"""Check that the benchmark refuses live workers but permits completed processes."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from control import benchmark


class ProcessPreflightTests(unittest.TestCase):
    def process(self, name="llama-server.exe", error=None):
        process = Mock(info={"name": name})
        process.wait.side_effect = error
        process.wait.return_value = 0
        return process

    def test_live_worker_remains_protected(self):
        process = self.process(error=benchmark.psutil.TimeoutExpired(0))
        with patch.object(benchmark.psutil, "process_iter", return_value=[process]):
            with self.assertRaisesRegex(RuntimeError, "still running"):
                benchmark.check_no_other_server()
        process.terminate.assert_not_called()

    def test_refusal_names_the_running_server(self):
        process = self.process(error=benchmark.psutil.TimeoutExpired(0))
        process.pid = 4242
        process.info["exe"] = r"C:\other\runtime\llama-server.exe"
        with patch.object(benchmark.psutil, "process_iter", return_value=[process]):
            with self.assertRaisesRegex(RuntimeError, r"PID 4242, C:\\other\\runtime"):
                benchmark.check_no_other_server()

    def test_exited_worker_with_retained_handles_is_allowed(self):
        process = self.process()
        with patch.object(benchmark.psutil, "process_iter", return_value=[process]):
            benchmark.check_no_other_server()
        process.wait.assert_called_once_with(timeout=0)

    def test_disappeared_worker_is_allowed(self):
        process = self.process(error=benchmark.psutil.NoSuchProcess(123))
        with patch.object(benchmark.psutil, "process_iter", return_value=[process]):
            benchmark.check_no_other_server()

    def test_unrelated_process_is_not_waited_on(self):
        process = self.process(name="codex.exe")
        with patch.object(benchmark.psutil, "process_iter", return_value=[process]):
            benchmark.check_no_other_server()
        process.wait.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
