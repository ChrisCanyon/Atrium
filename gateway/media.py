"""Bounded local media parsing and audio normalization for gateway requests."""

import email.parser
import email.policy
import subprocess
import tempfile
import wave
from pathlib import Path


MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_AUDIO_SECONDS = 600


def form_parts(content_type, body):
    if not content_type.startswith("multipart/form-data;"):
        raise ValueError("Audio upload must use multipart/form-data")
    header = ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode("ascii")
    message = email.parser.BytesParser(policy=email.policy.default).parsebytes(header + body)
    if not message.is_multipart():
        raise ValueError("Invalid multipart audio upload")
    fields = {}
    for part in message.iter_parts():
        key = part.get_param("name", header="content-disposition")
        if key in ("file", "model") and key not in fields:
            fields[key] = part.get_payload(decode=True)
    if not fields.get("file") or not fields.get("model"):
        raise ValueError("Audio upload needs file and model fields")
    try:
        fields["model"] = fields["model"].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("Invalid audio model alias") from error
    return fields


def normalize_audio(source):
    if not source or len(source) > MAX_AUDIO_BYTES:
        raise ValueError("Audio file must be at most 25 MiB")
    try:
        import imageio_ffmpeg
    except ImportError as error:
        raise RuntimeError("Audio decoder is not installed") from error
    with tempfile.TemporaryDirectory(prefix="atrium-audio-") as folder:
        input_path = Path(folder) / "input.audio"
        output_path = Path(folder) / "normalized.wav"
        input_path.write_bytes(source)
        result = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                                 "-nostdin", "-i", str(input_path), "-ac", "1", "-ar", "16000",
                                 "-c:a", "pcm_s16le", str(output_path)],
                                capture_output=True, timeout=120,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode or not output_path.is_file():
            raise ValueError("Audio could not be decoded as WAV, MP3, or M4A")
        with wave.open(str(output_path), "rb") as stream:
            if stream.getnframes() / stream.getframerate() > MAX_AUDIO_SECONDS:
                raise ValueError("Audio must be at most 10 minutes")
        if output_path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError("Normalized audio is too large")
        return output_path.read_bytes()


def whisper_form(wav):
    boundary = "atriumaudio"
    body = (b"--atriumaudio\r\nContent-Disposition: form-data; name=\"file\"; filename=\"audio.wav\"\r\n"
            b"Content-Type: audio/wav\r\n\r\n" + wav +
            b"\r\n--atriumaudio\r\nContent-Disposition: form-data; name=\"response_format\"\r\n\r\njson"
            b"\r\n--atriumaudio--\r\n")
    return "multipart/form-data; boundary=" + boundary, body
