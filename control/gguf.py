"""Read GGUF metadata without loading model tensors."""

import re
import struct
from pathlib import Path

SCALAR = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i",
          6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
MAX_HEADER = 64 * 1024 * 1024


def inspect(path, quick=False):
    path = Path(path)
    with path.open("rb") as stream:
        def read(count):
            if stream.tell() + count > MAX_HEADER:
                raise ValueError("GGUF metadata header is too large")
            value = stream.read(count)
            if len(value) != count:
                raise ValueError("Truncated GGUF header")
            return value

        def number(fmt):
            return struct.unpack("<" + fmt, read(struct.calcsize(fmt)))[0]

        def string():
            length = number("Q")
            if length > 1024 * 1024:
                raise ValueError("GGUF metadata string is too large")
            return read(length).decode("utf-8", errors="replace")

        def value(kind, depth=0):
            if depth > 2:
                raise ValueError("Unsupported nested GGUF metadata")
            if kind in SCALAR:
                return number(SCALAR[kind])
            if kind == 8:
                return string()
            if kind == 9:
                item_type, count = number("I"), number("Q")
                if count > 1_000_000:
                    raise ValueError("GGUF metadata array is too large")
                items = [value(item_type, depth + 1) for _ in range(count)]
                return items[:32] if len(items) > 32 else items
            raise ValueError("Unsupported GGUF metadata type: " + str(kind))

        if read(4) != b"GGUF":
            raise ValueError("File is not GGUF")
        version, tensors, fields = number("I"), number("Q"), number("Q")
        if version not in (2, 3) or fields > 100000:
            raise ValueError("Unsupported GGUF version or metadata count")
        metadata = {}
        for _ in range(fields):
            key, kind = string(), number("I")
            item = value(kind)
            if (key in ("general.name", "general.architecture", "general.file_type",
                        "general.parameter_count", "general.quantization_version") or
                    re.search(r"\.context_length$", key)):
                metadata[key] = item
            if quick and (metadata.get("general.architecture") == "clip" or
                          (metadata.get("general.architecture") and
                           any(name.endswith(".context_length") for name in metadata))):
                break
    contexts = [item for key, item in metadata.items()
                if key.endswith(".context_length") and isinstance(item, int)]
    return {"gguf_version": version, "tensor_count": tensors,
            "name": metadata.get("general.name", path.stem),
            "architecture": metadata.get("general.architecture"),
            "file_type": metadata.get("general.file_type"),
            "parameter_count": metadata.get("general.parameter_count"),
            "advertised_context": max(contexts) if contexts else None,
            "fields": metadata}
