# Repository boundaries

| Owner | Responsibilities |
| --- | --- |
| Atrium core | Published inference API, aliases, client identity, model/node lifecycle, resource admission, request scheduling, telemetry and dashboard; optional provider connection/bootstrap for OpenChamber |
| [atrium-harness](https://github.com/ChrisCanyon/atrium-harness) | Optional native OpenChamber serial-job orchestration and scoped Gmail adapter/setup; own installer, tests, and canonical source |
| Consuming project | Agent roles, skills, domain decisions, rejection rules, notes, task-specific permissions |
| Private application/operator state | OAuth clients/tokens, machine addresses/keys, runtime profiles, queue state/results, local protected-folder configuration |

A default gateway clone must not inherit a user's mail workflow or project modes.
Project-specific OpenCode files belong under that project's `.opencode/agents` and
`.opencode/skills`, or ignored local configuration. Credentials remain in the
application home; copying a project skill never grants more tool permissions.

The optional harness installer creates thin native-plugin imports pointing to
its own clone. The gateway contains no copy of those implementations and does
not depend on that repo. Its setup/start scripts manage only declared default
presets and preserve unmanaged plugin/project files. Enable add-ons deliberately;
there is no automatic package/network installation during gateway startup.

## Local workspace protections

The generic file-tool plugin always protects its installed plugin folder and,
when ATRIUM_ROOT is set, the gateway's OpenChamber source configuration.
Additional absolute paths belong in `<OpenChamber-home>/custom/workspace-protection.json`:

```json
{"protectedRoots": ["C:/example/project/tooling"]}
```

Malformed local protection configuration fails closed. Local `custom/` is
ignored by Git. Keep actual protected paths out of source defaults.

## Promotion and regression prevention

`config/source-truth.json` enumerates the default agents, plugins, production
modules, and extracted/retired paths. `scripts/check_source_truth.py` rejects
unexpected defaults and reintroduced extracted implementations. CI runs it on
master and experiment branches. Harness tests run in that repository.

Experimental live checkouts can contain unrelated historical feature branches.
Do not merge one wholesale just to publish a small verified change: promote a
reviewed diff from a clean master worktree. Preserve independent local edits
before migration; never replace secrets or active model profiles during cleanup.
Git history is retained; extraction changes current shipped files, not history.


## Native runtime research

Backend-specific source patches, cold-start prototypes and native build/qualification records are maintained separately in the private runtime lab. They are not a default gateway dependency and are excluded from this repository's MIT source distribution. The gateway retains its installed-backend adapters and a separately attributed MIT upstream chat helper. Do not move native experiments back into core to make a benchmark easier to run.
