"""Image Studio jobs served by the dashboard through the public client package."""

import base64
import binascii
import json
import re
import secrets
import threading
import time
from pathlib import Path

from atrium_client import AtriumClient


OUTPUTS = Path(__file__).resolve().parents[1] / "state" / "image-studio"
JOB_ID = re.compile(r"[0-9a-f]{24}\Z")
JOBS = {}
JOBS_LOCK = threading.Lock()
GENERATION_LOCK = threading.Lock()


def image_aliases():
    aliases = AtriumClient().inventory()["aliases"]
    return [alias for alias in aliases if alias["kind"] == "image-generation"]


def validate_request(value):
    if not isinstance(value, dict) or value.get("mode") not in ("create", "edit"):
        raise ValueError("Select create or edit")
    prompt = value.get("prompt")
    if not isinstance(prompt, str) or not 0 < len(prompt) <= 4000:
        raise ValueError("Enter a prompt up to 4,000 characters")
    aliases = {alias["id"]: alias for alias in image_aliases()}
    alias = aliases.get(value.get("alias"))
    if alias is None:
        raise ValueError("Select an available image model")
    if "enhance_prompt" in value:
        if type(value["enhance_prompt"]) is not bool:
            raise ValueError("Prompt enhancement must be on or off")
    if value["mode"] == "edit":
        if not alias.get("supports_edit"):
            raise ValueError("This model does not support editing")
        encoded = value.get("image_b64")
        if not isinstance(encoded, str) or len(encoded) > 14 * 1024 * 1024:
            raise ValueError("Upload an image under 10 MiB")
        try:
            image = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ValueError("Invalid image encoding") from error
        if not 0 < len(image) <= 10 * 1024 * 1024:
            raise ValueError("Upload an image under 10 MiB")
    return alias


def job_status(job_id):
    if not JOB_ID.fullmatch(job_id):
        return None
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            return dict(job, image=f"/api/image-studio/images/{job_id}"
                        if job["status"] == "done" else None)
    metadata = OUTPUTS / (job_id + ".json")
    if metadata.is_file():
        return json.loads(metadata.read_text(encoding="utf-8"))
    return None


def image_path(job_id):
    if not JOB_ID.fullmatch(job_id):
        return None
    path = OUTPUTS / (job_id + ".png")
    return path if path.is_file() else None


def start_job(value):
    alias = validate_request(value)
    job_id = secrets.token_hex(12)
    with JOBS_LOCK:
        JOBS[job_id] = {"id": job_id, "status": "queued", "started": time.time(),
                        "mode": value["mode"], "alias": value["alias"], "prompt": value["prompt"]}
        if alias.get("supports_prompt_enhancement"):
            JOBS[job_id]["enhance_prompt"] = value.get("enhance_prompt", True)
    threading.Thread(target=run_job, args=(job_id, value), daemon=True).start()
    return job_id


def run_job(job_id, value):
    try:
        with GENERATION_LOCK:
            with JOBS_LOCK:
                JOBS[job_id]["status"] = "running"
            client = AtriumClient()
            if value["mode"] == "edit":
                image = base64.b64decode(value["image_b64"], validate=True)
                result = client.edit_image_result(image, value["prompt"], model=value["alias"],
                                                  size=value.get("size"),
                                                  enhance_prompt=value.get("enhance_prompt"))
            else:
                result = client.generate_image_result(value["prompt"], model=value["alias"],
                                                      size=value.get("size"),
                                                      enhance_prompt=value.get("enhance_prompt"))
        OUTPUTS.mkdir(parents=True, exist_ok=True)
        (OUTPUTS / (job_id + ".png")).write_bytes(result["image"])
        with JOBS_LOCK:
            JOBS[job_id].update(status="done", finished=time.time(),
                                enhanced_prompt=result.get("enhanced_prompt"),
                                prompt_enhanced=result.get("prompt_enhanced"))
            completed = dict(JOBS[job_id], image=f"/api/image-studio/images/{job_id}")
        (OUTPUTS / (job_id + ".json")).write_text(json.dumps(completed, ensure_ascii=False),
                                                    encoding="utf-8")
    except Exception as error:
        with JOBS_LOCK:
            JOBS[job_id].update(status="failed", error=str(error), finished=time.time())
