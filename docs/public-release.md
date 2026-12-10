# Public release preparation

The release branch separates reusable source from installation-specific state. Repository visibility remains private until every gate has evidence.

## Required gates

- Tracked files contain no credentials, private node addresses, real user home paths, personal workflows or raw benchmark records.
- Run Gitleaks over every Git ref intended for publication, not just HEAD. Investigate findings without exposing matched values. Deletion at HEAD does not erase history.
- Decide explicitly which history is published. Preserve the private development archive; do not force-push rewritten history or change visibility casually.
- The client and required dependencies are publicly retrievable at pinned revisions. Optional private components must not block default installation.
- Fresh-clone bootstrap, empty inventory, authenticated consumer routing and tests pass without operator credentials or model files.
- License and attribution coverage includes project code, assets, vendored code and integrations.
- The release destination is clean and synced. Deployment migration preserves existing profiles, credentials and runtime state.

`check_public_release.py` is a disclosure regression guard, not a complete secret scanner or security audit. A maintained credential scanner must run separately. Do not suppress broad directories to make scans green.

## Data boundaries

`config.json`, `state/`, `custom/`, `private/`, `profiles/custom/`, weights, native runtimes, logs and generated benchmark records belong to each installation. Examples use synthetic identities and placeholder addresses. Public benchmark summaries require separate privacy review and reproducible settings.


Existing installations must preserve their physical resource-group mapping when adopting generic defaults. Put the existing deployment defaults in ignored `custom/deployment-defaults.json` before upgrading; node-specific overrides still take precedence. A changed group name must never make two aliases on one GPU look like independent resources. Preserve custom service profiles and local artwork in their ignored paths.

## Reproducible history boundary

Never make the development archive public. From a clean checkout with its exact
client submodule initialized, create independently scanned fresh histories:

```powershell
./.venv-cluster/Scripts/python.exe scripts/export-public.py C:/example/release-candidate --gitleaks C:/example/tools/gitleaks.exe
```

Use a verified maintained Gitleaks installation. The command exports committed
HEAD trees, applies the same disclosure guard to both repositories, creates a
single new commit per repository with synthetic public author metadata, updates
the gateway's client pin, scans every exported ref and creates Git bundles. It
never pushes, changes visibility or rewrites private history. It has no separate
file exclusion/sanitization list: unsafe tracked files must be removed from the
canonical source first. A failed export is unqualified; do not publish its output.
Publish the clean client before the gateway at the intended URLs, then verify
anonymous recursive clone and installation. Keep all old development refs and
operational archives private. Local runtime/state migration is a separate step.
