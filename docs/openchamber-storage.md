# OpenChamber application storage

Managed runtime, configuration, plugins/skills, credentials, caches and persistent OpenCode/OpenChamber data live under `%LOCALAPPDATA%/Atrium/OpenChamber`, independently of ChatGPT documents or benchmark workspaces. This includes node_modules, opencode.json, .config, .cache, .data and .openchamber. Secrets are local state, never source-controlled.

Launchers resolve `ATRIUM_OPENCHAMBER_HOME` first, then `state/openchamber-config-path.txt`, then the default above. Explicit `-LabPath` remains supported. Setup copies the canonical `scripts/openchamber-session.ps1` and path resolver into the application home. Prefer the repository wrapper when automating sessions.

LAN bridge configuration is independently located using `state/lan-workspace-path.txt`; relocating OpenChamber must not silently disable unrelated bridges. Desktop/mobile continue using the same shared HTTP server, credentials and ports, so no second OpenCode server is needed.

For migration: check active sessions, stop the startup supervisor and managed OpenChamber process tree only, move the application directories on the same volume, preserve credential hashes, checkpoint/check database integrity, repair any registered Git worktrees inside moved data, update the recorded configuration path and explicit old config paths, then start and verify the shared server and supervisor. Keep project/benchmark files in their original directories. A legacy session-wrapper redirect may remain, but no runtime or credentials should remain in the old document folder. Do not copy live SQLite files without stopping/checkpointing or using SQLite backup.

Rollback: stop the managed server while idle, move those directories back, restore the recorded path and configuration-path substitutions, then restart with the prior launcher. Record the exact migration inventory and verification in private operator artifacts.
