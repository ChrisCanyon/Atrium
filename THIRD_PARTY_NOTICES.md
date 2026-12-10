# Third-party components and optional integrations

Original Atrium gateway/client code is MIT licensed. That grant does not relicense external code, tools, model weights, voices or artwork.

| Component | How it is used | License/source evidence |
| --- | --- | --- |
| llama.cpp | Optional installed backend; pinned APIs used by the chat-format helper | `integrations/llama-chat/llama.cpp.LICENSE`; upstream https://github.com/ggml-org/llama.cpp |
| json-schema-validator | Dependency of the optional chat-format helper | `integrations/llama-chat/json-schema-validator.LICENSE`; pinned `schema-dependency.json` in that directory |
| QuestWend | Optional externally installed backend, not distributed here | Native patches/build contracts are kept in a separate private runtime lab pending upstream licensing review |
| OpenCode / OpenChamber | Optional separately installed consumer harness | Package lock and respective upstream project licenses; not included in the gateway code license |
| psutil / Requests | Installed Python dependencies | Each package's distribution license and notices |
| Piper / imageio-ffmpeg / GGUF | Optional media or RPC dependencies | Each package and downloaded executable/model has separate terms; see optional requirement files |
| Model weights, vision projectors and voices | Operator-selected external assets | Read the exact publisher/revision's model card and license |

No third-party runtime binaries or model weights are distributed in this repository. Native helper sources and vendored notices retain their original attribution. Do not interpret a successful benchmark or a public download URL as permission to redistribute a model.

Operator-provided artwork and sprite sheets are not part of the released source. Local icons and optional `custom/dashboard-theme.css` remain installation-owned; review your rights before sharing them.
