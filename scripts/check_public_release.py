"""Reject installation data and accidental personal disclosures in tracked source.

This supplements a maintained secret scanner; it does not certify Git history.
Only paths, line numbers and rule names are reported, never matched values.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit


PATTERNS = {
    "personal-home": re.compile(
        r"(?i)[a-z]:[/\\]+Users[/\\]+(?!Public\b|Default\b|example\b|your-user\b)[^/\\\s\"']+"
    ),
    "private-node-address": re.compile(
        r"\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.(?:\d{1,3}\.){2}\d{1,3}|"
        r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
    ),
    "private-overlay-host": re.compile(r"(?i)\b[\w.-]+\.ts\.net\b"),
    "private-overlay-address": re.compile(
        r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"
    ),
}
LOCAL_PREFIXES = ("state/", "custom/", "private/", "logs/", "models/", "runtime/",
                  "benchmarks/results/", "profiles/custom/", "config/service-profiles/", "config/image-services/")


def inspect_text(relative, text):
    errors = []
    for number, line in enumerate(text.splitlines(), 1):
        for name, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                # Synthetic test origin, deliberately exercising overlay-host support.
                if name == "private-overlay-host" and (match.group().lower() == "example.ts.net" or match.group().lower().endswith(".example.ts.net")):
                    continue
                errors.append(f"{relative}:{number}: {name}")
                break
    return errors


def check(root):
    root = Path(root).resolve()
    raw = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"])
    errors = []
    for relative in raw.decode("utf-8").split("\0"):
        path = root / relative
        if not relative or not path.is_file():
            continue
        if relative == "config.json" or relative.startswith(LOCAL_PREFIXES):
            errors.append(f"{relative}: installation data is tracked")
            continue
        if relative.startswith("web/sprites/") and relative != "web/sprites/README.md":
            errors.append(f"{relative}: operator artwork is tracked")
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            continue
        errors.extend(inspect_text(relative, text))
        if path.suffix == ".md":
            for match in re.finditer(r"\[[^\]]*\]\(([^\s)]+)\)", text):
                target = urlsplit(match[1].strip("<>"))
                if target.scheme or target.netloc or not target.path:
                    continue
                destination = (root / target.path.lstrip("/") if target.path.startswith("/")
                               else path.parent / unquote(target.path))
                if not destination.exists():
                    number = text.count("\n", 0, match.start()) + 1
                    errors.append(f"{relative}:{number}: dangling local documentation link")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    errors = check(args.root)
    if errors:
        print("Public source disclosure check failed:", file=sys.stderr)
        print("\n".join(errors), file=sys.stderr)
        return 1
    print("Public source disclosure check passed; scan release history separately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
