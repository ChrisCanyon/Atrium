"""Export reviewed HEAD trees into fresh Git histories; never rewrite the source archive.

The tracked tree is canonical: no second sanitization policy or exclusion list.
Requires a clean initialized client and a maintained Gitleaks executable.
"""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.PIPE)


def snapshot(source, target, branch):
    source, target = Path(source).resolve(), Path(target).resolve()
    if git(source, "status", "--porcelain").strip():
        raise ValueError("Source must be clean before export")
    findings = runpy.run_path(str(ROOT / "scripts/check_public_release.py"))["check"](source)
    if findings:
        raise ValueError("Source disclosure check failed: " + "; ".join(findings))
    if target.exists():
        raise ValueError("Export target must not exist")
    # Reject Git symlinks; do not traverse files outside a source export.
    entries = git(source, "ls-tree", "-r", "HEAD").decode().splitlines()
    if any(line.startswith("120000 ") for line in entries):
        raise ValueError("Source symlinks require explicit release review")
    target.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "source.zip"
        git(source, "archive", "--format=zip", "--output", str(archive), "HEAD")
        with zipfile.ZipFile(archive) as stream:
            stream.extractall(target)
    git(target, "init", "--initial-branch", branch)
    git(target, "add", ".")


def commit(target):
    env = dict(os.environ, GIT_AUTHOR_NAME="Atrium contributors",
               GIT_COMMITTER_NAME="Atrium contributors",
               GIT_AUTHOR_EMAIL="contributors@example.com",
               GIT_COMMITTER_EMAIL="contributors@example.com")
    subprocess.run(["git", "-C", str(target), "-c", "core.hooksPath=/dev/null", "commit", "-m",
                    "Initial reviewed MIT source release"], env=env, check=True, stdout=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("--gitleaks", required=True, help="Verified installed Gitleaks executable")
    args = parser.parse_args()
    target = args.target.resolve()
    if target.exists() or target.is_relative_to(ROOT):
        parser.error("Target must be a new directory outside the source repository")
    client = ROOT / "client"
    expected = git(ROOT, "rev-parse", "HEAD:client").strip()
    if git(client, "rev-parse", "HEAD").strip() != expected:
        parser.error("Initialize client at its exact pinned revision before export")
    # Check both trees before publishing either. Any later failure leaves an
    # unqualified local candidate, never modifies remotes or source history.
    target.mkdir()
    sdk, core = target / "atrium-client", target / "atrium"
    snapshot(client, sdk, "main")
    commit(sdk)
    snapshot(ROOT, core, "master")
    pin = git(sdk, "rev-parse", "HEAD").decode().strip()
    git(core, "update-index", "--add", "--cacheinfo", "160000," + pin + ",client")
    commit(core)
    for repo in (sdk, core):
        subprocess.run([args.gitleaks, "git", str(repo), "--log-opts=--all", "--redact=100", "--no-banner"], check=True)
        findings = runpy.run_path(str(ROOT / "scripts/check_public_release.py"))["check"](repo)
        if findings:
            raise ValueError("Export disclosure check failed: " + "; ".join(findings))
        git(repo, "bundle", "create", str(target / (repo.name + ".bundle")), "--all")
    print("Verified local clean-history repositories and bundles created; nothing published.")


if __name__ == "__main__":
    main()
