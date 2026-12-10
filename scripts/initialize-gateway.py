"""Create installation-local identity/configuration without touching live state."""
import argparse
import json
from pathlib import Path
import uuid


def initialize(root):
    root = Path(root).resolve()
    template = json.loads((root / "config/node.example.json").read_text(encoding="utf-8"))
    template["node_id"] = "node-" + uuid.uuid4().hex
    destination = root / "config.json"
    with destination.open("x", encoding="utf-8") as stream:
        json.dump(template, stream, indent=2)
        stream.write("\n")
    for directory in ("state", "logs", "profiles/custom", "models", "runtime", "web/sprites"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        path = initialize(args.root)
    except FileExistsError:
        parser.exit(1, "Existing config.json preserved; review it instead of reinitializing.\n")
    print("Created local configuration: " + str(path))


if __name__ == "__main__":
    main()
