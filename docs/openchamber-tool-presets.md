# Per-session tool presets

When starting a chat, choose an agent in OpenChamber's agent selector independently of the model:

| Agent | Tools | Intended use |
| --- | ---: | --- |
| tools-chat | 0 | Plain conversation |
| tools-research | 6 | Read/search files and search/fetch the web; no edits |
| tools-coding | 12 | Research, file editing, workspace operations and native subagents |
| tools-media | 13 | File operations and gateway image/audio/video tools |
| Build | Existing full set | Current unrestricted-by-preset behavior, still subject to global permissions |

These are native OpenCode primary agents, not subagents. Existing chats keep their selected agent. Select the preset before sending the first message to avoid filling the initial context with unused tools. Changing presets later changes available tools but does not erase prior messages or tool results.

Canonical definitions live in `config/openchamber/agents/tools-*.md`; setup and startup copy them into the managed OpenCode configuration's `agents` directory. Each uses deny-all followed by a small explicit allowlist. Shell, arbitrary execution, skills and automation are not allowed by these presets. Coding allows native `tools-worker` (coding) and `tools-explore` (read-only) subagents. They inherit the parent model unless explicitly overridden; parallelism depends on the model server slots. Workers have their own closed tool allowlists and cannot delegate recursively. Other primary presets keep delegation denied. Project/session overrides can change effective permissions; they are not a security boundary against configuration edits.

OpenCode groups write/edit/worktree removal under its edit permission, so Coding and Media include those together. Media tools may themselves invoke configured gateway services. The full Build option is retained; no global permission expansion is needed.

Chat delegation uses only the native `subagent` tool. The gateway `models_chat` tool has been removed; gateway media tools remain. Subagents are independent conversations, not additional hardware, and can queue on the same model server.

## Measured prompt cost

With OpenCode 2.4.3 and the Dragon tokenizer/template, the original full tool catalog added 6,933 tokens (35 tools), compared with 2,356 for Coding before adding its native subagent tool and zero for Chat. This measures tool-definition overhead only, not system instructions, chat history, files or tool results. Counts vary with project plugins and configuration. Unchanged tool definitions can reuse a cached prefix, but still occupy context and must be prefetched again on a cold model/session or prefix loss. No production user messages were logged for this measurement.

Optional harness features such as serial work queues and Gmail access are not core presets. Install them from [atrium-harness](https://github.com/ChrisCanyon/atrium-harness), then opt in through your own project agent configuration. Project agents and skills stay in the consuming project's `.opencode` directory; setup does not erase unmanaged files.
