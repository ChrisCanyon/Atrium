"""Cancel abandoned HTTP work and detect stalled execution, excluding queues."""

from contextlib import contextmanager
from collections import deque
import itertools
import hashlib
import json
from pathlib import Path
import select
import socket
import threading
import time

QUEUED_PHASES = frozenset(('queued', 'waiting_for_slot', 'waiting_for_resources', 'waiting_for_lifecycle'))
_CURRENT = threading.local()
_STATE_LOCK = threading.Lock()
_ACTIVE = {}
_ERRORS = deque(maxlen=32)
_IDS = itertools.count(1)
ERROR_LABELS = {
    "resource_busy": "Resources are busy with another model operation. Retry shortly.",
    "insufficient_ram": "The saved configuration needs more available system RAM. Close other applications and retry.",
    "insufficient_vram": "Not enough GPU memory is available. Close other GPU applications and retry.",
    "inference_stalled": "Inference stopped making observable progress. The backend may be blocked or resources exhausted. Free RAM/VRAM and retry.",
    "backend_unavailable": "The worker connection failed before a response. Check worker availability and system resources.",
}


class ClientDisconnected(OSError):
    pass


class ResourceWaitTimeout(RuntimeError):
    status = 503
    code = "resource_busy"

    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code or type(self).code


class InferenceStalled(ResourceWaitTimeout):
    status = 504
    code = "inference_stalled"


class BackendUnavailable(ResourceWaitTimeout):
    status = 502
    code = "backend_unavailable"


def record_error(alias, error):
    # Store only controlled error categories, never backend exceptions or bodies.
    with _STATE_LOCK:
        _ERRORS.append({"alias": alias, "code": error.code, "status": error.status,
                        "message": ERROR_LABELS.get(error.code, ERROR_LABELS['resource_busy']),
                        "at_ms": int(time.time() * 1000)})


def snapshot():
    from . import request_queue
    now = time.monotonic()
    with _STATE_LOCK:
        cutoff = int(time.time() * 1000) - 600000
        while _ERRORS and _ERRORS[0]['at_ms'] < cutoff:
            _ERRORS.popleft()
        return {"active": [{"id": key, "alias": guard.alias, "phase": guard.phase,
                            "client": guard.client_name,
                            "elapsed_seconds": round(now - guard.started, 1),
                            "no_progress_seconds": round(now - guard.last_progress, 1)}
                           for key, guard in _ACTIVE.items()], "recent_errors": list(_ERRORS),
                "queues": request_queue.snapshot()}


def limits(root):
    result = {"inference_stall_seconds": 300, "progress_poll_seconds": 2}
    for relative in ('config/request-limits.json', 'state/request-limits.json'):
        path = Path(root) / relative
        if path.is_file():
            result.update(json.loads(path.read_text(encoding='utf-8-sig')))
    for name, value in result.items():
        if name not in ('inference_stall_seconds', 'progress_poll_seconds') or type(value) not in (int, float):
            raise ValueError('Invalid request-limit setting')
    if not (result['inference_stall_seconds'] == 0 or 15 <= result['inference_stall_seconds'] <= 86400):
        raise ValueError('Inference stall limit must be zero or 15-86400 seconds')
    if not 0.5 <= result['progress_poll_seconds'] <= 30:
        raise ValueError('Progress poll interval must be 0.5-30 seconds')
    return result


def check_cancelled():
    guard = getattr(_CURRENT, "guard", None)
    if guard and guard.failure:
        raise guard.failure
    if guard and guard.cancelled.is_set():
        raise ClientDisconnected("Client disconnected")


def set_phase(phase):
    guard = getattr(_CURRENT, 'guard', None)
    if guard:
        if guard.phase in QUEUED_PHASES and phase not in QUEUED_PHASES:
            guard.last_progress = time.monotonic()
        guard.phase = phase


def client_identity():
    guard = getattr(_CURRENT, 'guard', None)
    if guard:
        return guard.client_id
    name = getattr(_CURRENT, 'client_name', 'gateway-internal')
    return hashlib.sha256(name.encode('utf-8')).hexdigest()


def identify_client(name):
    _CURRENT.client_name = name


@contextmanager
def hold(lock, description):
    guard = getattr(_CURRENT, 'guard', None)
    previous = guard.phase if guard else None
    set_phase('waiting_for_lifecycle')
    try:
        while True:
            check_cancelled()
            if lock.acquire(timeout=.1):
                break
    finally:
        if previous is not None:
            set_phase(previous)
    try:
        check_cancelled()
        yield
    finally:
        lock.release()


class ClientConnection:
    def __init__(self, client, identity='local'):
        self.client = client
        self.client_name = identity
        self.client_id = hashlib.sha256(identity.encode('utf-8')).hexdigest()
        self.cancelled = threading.Event()
        self.stopped = threading.Event()
        self.backend = None
        self.lock = threading.Lock()
        self.failure = None
        self.started = self.last_progress = time.monotonic()
        self.probe = None
        self.marker = None
        self.alias = None
        self.phase = 'waiting_for_model'
        self.stall_seconds = 0
        self.poll_seconds = 2
        self.last_probe = 0
        self.identifier = next(_IDS)
        self.thread = threading.Thread(target=self._watch, daemon=True)

    def start(self):
        self.previous = getattr(_CURRENT, "guard", None)
        _CURRENT.guard = self
        self.thread.start()

    def monitor(self, alias, settings):
        self.alias = alias
        self.stall_seconds = settings['inference_stall_seconds']
        self.poll_seconds = settings['progress_poll_seconds']
        with _STATE_LOCK:
            _ACTIVE[self.identifier] = self

    def watch_progress(self, probe):
        self.probe = probe
        self.phase = 'waiting_for_inference'
        self.last_progress = time.monotonic()

    def progress(self):
        self.last_progress = time.monotonic()
        self.phase = 'processing'

    def bind(self, backend):
        with self.lock:
            self.backend = backend
            if self.cancelled.is_set():
                self._abort_backend()
        check_cancelled()

    def _abort_backend(self):
        if self.backend:
            try:
                self.backend.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _watch(self):
        while not self.stopped.wait(0.1):
            try:
                readable, _, failed = select.select([self.client], [], [self.client], 0)
                gone = bool(failed) or (readable and self.client.recv(1, socket.MSG_PEEK) == b"")
            except (OSError, ValueError):
                gone = True
            if gone:
                with self.lock:
                    self.cancelled.set()
                    self._abort_backend()
                return
            now = time.monotonic()
            if self.probe and now - self.last_probe >= self.poll_seconds:
                self.last_probe = now
                try:
                    marker = self.probe()
                    if marker is not None and marker != self.marker:
                        if self.marker is not None:
                            self.progress()
                        self.marker = marker
                except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                    pass
            if (self.phase not in QUEUED_PHASES and self.stall_seconds and
                    time.monotonic() - self.last_progress >= self.stall_seconds):
                with self.lock:
                    self.failure = InferenceStalled(
                        f"No inference progress for {self.stall_seconds:g} seconds. "
                        "The backend may be blocked or system resources exhausted; free RAM/VRAM and retry.")
                    self._abort_backend()
                return

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=1)
        with _STATE_LOCK:
            _ACTIVE.pop(self.identifier, None)
        _CURRENT.guard = self.previous
