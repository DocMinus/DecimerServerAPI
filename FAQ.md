# FAQ

## Why this version?

The original DECIMER repositories had several issues:

1. **Dependency hell** - Installation was problematic due to complex dependencies across different systems
2. **No self-deployable server** - No server version was available
3. **Slow startup** - Loading models on each script invocation was time-consuming

This version solves these by:
- Providing a Docker option for robust, environment-independent deployment
- Server-based architecture with one-time model loading
- Integrated image classifier to filter out non-molecule images early

## Important Caveats

> **Warning:** Although the classifier can be overridden, it is not recommended. If you have non-molecule images, the system might crash due to the decimer image-to-SMILES implementation.

> **Note:** First-time startup might take a few minutes due to model download (depends on connection speed; happens only once).

> **Note:** Initial recognition calls take time, but batch submissions are much faster after the first call.

> **GPU note:** On Linux/Windows with NVIDIA hardware, GPU acceleration depends on your system/runtime setup (drivers/CUDA/container GPU runtime). This project does not configure NVIDIA stack automatically and will run on CPU when GPU runtime is unavailable. (unless you run the CUDA-enabled Docker build, which requires a compatible NVIDIA setup on the host).

> **VRAM note — start with a memory limit if you share the GPU.** The CUDA build will grow to
> fill most of the GPU and never give the memory back. `TF_FORCE_GPU_ALLOW_GROWTH=true` (set in
> `docker-compose.cuda.yml`) only stops TensorFlow pre-allocating the whole device at startup;
> it does **not** cap growth, and TF never releases VRAM once grown.
>
> Measured on an 8 GB RTX 2060 (2026-07-30): `decimerserverapi_cuda` had grown to **6756 MiB**,
> leaving 317 MiB free. A co-resident MolScribe server had its weights loaded already, but every
> inference then failed with `torch.OutOfMemoryError` — surfacing to its clients as a generic
> prediction failure, i.e. looking like "not a structure" rather than an out-of-memory error.
>
> `decimer_server.py` therefore applies a hard ceiling at startup, **defaulting to 4096 MiB**,
> via `tf.config.set_logical_device_configuration`. Tune it with:
>
> - `DECIMER_GPU_MEMORY_LIMIT_MB` (int, default `4096`): TensorFlow's VRAM ceiling in MiB.
>   Set to `0` to disable the cap and restore grow-without-bound behaviour.
>
> Two things to know before tuning it. First, TensorFlow grows to fill whatever it is given, so
> `nvidia-smi` will report roughly the limit plus ~110 MiB of CUDA context overhead regardless of
> actual demand — watching usage tells you nothing about the real requirement. Find that by
> lowering the limit until inference fails. Second, setting it too low does **not** produce a
> clean `ResourceExhaustedError`; the worker dies and clients see a connection reset. Leave
> headroom.
>
> Measured on an 8 GB RTX 2060 (2026-07-30), one benzimidazole structure, 4 sequential requests:
>
> | Limit (MiB) | Process peak (MiB) | Result |
> |---|---|---|
> | 4096 | 4208 | 4/4 |
> | 3072 | 3184 | 4/4 — current default |
> | 2048 | 2160 | 4/4, and 6/6 under 6 concurrent requests |
> | 1024 | 1136 | 4/4 |
> | 768 | 882 | 4/4 — lowest working value |
> | 512 | — | worker killed, all requests reset |
>
> Real demand is only ~1.1 GB; the default of 3072 is roughly 4x the observed floor. Larger or
> more complex images and higher concurrency cost more, so re-measure with a representative
> workload before going lower.
>
> The setting must be applied before TensorFlow initialises the GPU, which is why the call sits
> between the `tensorflow` import and the `DECIMER.decimer` import (the latter loads models at
> import time). Moving it below that import silently disables it.
>
> Alternatively pin DECIMER to CPU (`CUDA_VISIBLE_DEVICES=""`) and leave the GPU to the other
> server, or don't run both at once. A scheduled restart (cron/systemd timer) frees the VRAM but
> does not prevent regrowth — it re-runs the race rather than settling it, so treat it as a
> safety net on top of the cap, not a replacement for it.

## Uninstalling

To uninstall, remove the application folder and Python environment, then delete the `.data` folder in your home directory where Decimer stores its models.
