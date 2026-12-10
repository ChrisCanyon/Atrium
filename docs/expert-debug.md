# Expert placement visualization

Open **Experts** on the dashboard (`/expert-monitor`) to see a supported model's expert weights in GPU memory, the host RAM cache, and the uncached SSD remainder. Capture starts only when you enable the switch. It expires after 30 seconds without a viewer renewal. Closing the page releases its lease; another open viewer can keep capture active.

Each bucket has the same layer and expert positions. The display follows the supported runtime's layer and expert dimensions. A 48-layer, 512-expert model has 24,576 expert positions; this is not a universal MoE layout. Each expert has three stripes for its gate, up, and down weight parts. A stripe appears in one bucket at a time. Blue means little recent routing activity and red means more. The connecting pipes count tier changes **observed between snapshots**; a brief move between samples may not appear. The SSD bucket means “not cached in GPU or RAM,” even though every weight has an on-disk backing file.

The three bidirectional pipes connect the bucket edges. SSD↔RAM and RAM↔GPU take the short side; SSD↔GPU runs around the outside. Up to 48 representative weight pixels per snapshot follow their observed route and land in the corresponding expert and weight-part cell. Pipe counts still include all observed moves.

The phase badge in the overview and detailed views shows **Prefill** while prompt tokens enter the model, **Decode** while it generates a reply, and **Idle** after the request releases the runtime. This is live request state, separate from the detailed view's slowed event replay. The optional recorder can be turned on during an active request.

The **Open detailed view** link opens `/expert-debug` through the same private dashboard address, including its Tailscale HTTPS route. This optional view records layer progress, routed selections, temporary GPU slots, and the device chosen for each expert computation. Gold marks selected experts; cyan marks experts in a submitted GPU graph; orange marks experts executing in the CPU call. The separate temporary GPU strip shows which gate/up/down parts were copied into scratch slots and whether each copy came from RAM or SSD. A scratch copy does not change the retained placement buckets. GPU spans run from graph submission through synchronization and do not measure individual CUDA kernel timestamps. The adjustable browser replay runs separately from inference time. The recorder has a bounded event buffer and reports gaps. The dashboard still accepts only its configured hosts and same-origin capture requests.

In a decode forward pass, the recorded layer stages advance through the model's layers in order, then the next token or speculative verification begins at 1 again. Prefill processes many prompt tokens together; the displayed selections are their union, so one batch can use much of a layer without any individual token doing so. Detailed replay starts at an inspectable pace. **Next layer** advances one recorded layer while paused; **Catch up** processes events rapidly and may skip visible frames. The pass label distinguishes prompt batches, ordinary token decode, and speculative verification. A reported capture gap means the display cannot reconstruct the missing intermediate layers.

The same controls are available to local operators:

```powershell
./scripts/cluster-admin.ps1 expert-debug-mode <alias> overview
./scripts/cluster-admin.ps1 expert-debug-snapshot <alias>
./scripts/cluster-admin.ps1 expert-debug-mode <alias> detailed
./scripts/cluster-admin.ps1 expert-debug-events <alias> --since 0
./scripts/cluster-admin.ps1 expert-debug-mode <alias> off
```

These commands require a loaded supported local runtime; they do not load a model. Each CLI enable command also has a 30-second lease, so renew it for longer observation. The ordinary dashboard and gateway continue to work with older runtimes, but those runtimes return `unsupported` for this feature.

The optional recorder is implemented by the separately installed runtime. The
gateway reads its bounded snapshot/event protocol; the browser renders heat and
movement. Capture adds overhead, especially detailed events. Measure that cost
on the installed runtime and workload, and disable capture for throughput tests.
Ordinary dashboard health does not establish native recorder support.
