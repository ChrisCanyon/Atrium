# Optional runtime integration

The gateway coordinates externally installed inference runtimes; it does not implement CUDA kernels or expert caching. Stock supported llama.cpp runtimes need no source patch from this repository.

`llama-chat/` is an optional metadata-only helper built against pinned MIT-licensed llama.cpp and json-schema-validator sources. It reuses upstream formatting/tokenization/parsing instead of duplicating them in the gateway. Preserve its bundled notices when distributing a build.

Model-specific native patches, SSD scheduling experiments and private build receipts are maintained outside this gateway repository. They are not part of the gateway's MIT grant or its default installation. Install only a backend whose provenance, license and compatibility you have independently verified. Gateway runtime adapters describe the supported process/API contract; they do not grant rights to another runtime's source.
