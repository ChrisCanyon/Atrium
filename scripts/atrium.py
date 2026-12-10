"""Thin consumer-client launcher with explicit legacy operator delegation."""
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("status", "lease-worker"):
        return runpy.run_path(str(ROOT / "scripts/cluster-admin.py"))["main"](argv)
    package_source = ROOT / "client" / "src"
    if not package_source.is_dir():
        raise RuntimeError("Client submodule is missing; run git submodule update --init client")
    sys.path.insert(0, str(package_source))
    from atrium_client.cli import main as client_main
    # The client owns URL/key precedence. Never inject operator credentials.
    return client_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
