"""Local adapter to the pinned llama.cpp metadata helper, without model inference."""
import json
from pathlib import Path
import queue
import subprocess
import threading


class ChatHelper:
    """Serialize JSONL exchanges; a failed exchange closes the process.

    One instance owns one vocabulary and at most eight prepared parser contexts.
    It is intentionally not a public inference client or a network service.
    """

    def __init__(self, executable, model, log, timeout=30):
        self.timeout = timeout
        self._lock = threading.Lock()
        self._responses = queue.Queue()
        self._log = Path(log).open('wb')
        try:
            self.process = subprocess.Popen([str(executable), str(model)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except BaseException:
            self._log.close()
            raise
        self._reader = threading.Thread(target=self._read_responses, daemon=True)
        self._reader.start()

    def _read_responses(self):
        for line in self.process.stdout:
            self._responses.put(line)
        self._responses.put(None)

    def request(self, operation, **arguments):
        with self._lock:
            try:
                payload = {'protocol': 1, 'operation': operation, **arguments}
                self.process.stdin.write((json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8'))
                self.process.stdin.flush()
                line = self._responses.get(timeout=self.timeout)
                if line is None:
                    raise RuntimeError('Chat helper exited; inspect its log')
                response = json.loads(line)
            except BaseException:
                self.close()
                raise
            if 'error' in response:
                raise ValueError(response['error'])
            return response

    def close(self):
        """Stop only the child owned by this adapter."""
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self._reader.join(timeout=1)
        self.process.stdout.close()
        self._log.close()

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        self.close()
