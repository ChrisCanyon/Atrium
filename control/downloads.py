"""Background model downloads with progress visible to dashboard and CLI."""

import json
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import catalog

POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="model-download")
LOCK = threading.RLock()
JOBS = {}


def start(node, url, name):
    job_id = uuid.uuid4().hex[:12]
    with LOCK:
        JOBS[job_id] = {"id": job_id, "node": node, "name": name,
                        "state": "queued", "written_bytes": 0, "total_bytes": 0}
    POOL.submit(_run, job_id, node, url, name)
    return get(job_id)


def _run(job_id, node, url, name):
    def progress(written, total):
        with LOCK:
            JOBS[job_id].update(written_bytes=written, total_bytes=total)
    with LOCK:
        JOBS[job_id]["state"] = "running"
    try:
        result = catalog.download(node, url, name, progress)
        with LOCK:
            JOBS[job_id].update(state="done", result=result,
                                written_bytes=result["bytes"])
    except BaseException as error:
        with LOCK:
            JOBS[job_id].update(state="failed", error=str(error))
        print(json.dumps({"event": "model_download_failed", "job_id": job_id, "node": node, "file": name,
                          "error": str(error)}), file=sys.stderr, flush=True)


def get(job_id):
    with LOCK:
        if job_id not in JOBS:
            raise KeyError("Unknown download")
        return dict(JOBS[job_id])
