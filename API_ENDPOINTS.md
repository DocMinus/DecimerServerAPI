# API Endpoints

This document describes the HTTP endpoints exposed by `decimer_server.py`.

Base URL (default local): `http://localhost:8099`

## `GET /`

Simple health/status endpoint.

### Response `200`

```json
{
  "Message": "Image2smiles converter is up and running."
}
```

## `GET /system/status`

Check hardware acceleration availability and system information at runtime.

### Response `200`

```json
{
  "status": "ready",
  "accelerator_type": "cuda",
  "tensorflow_version": "2.15.0",
  "segmentation": true,
  "segmentation_version": "1.6.0",
  "segmentation_ready": true
}
```

- `segmentation`: present and `true` on servers that have `POST /segment/`; older servers
  omit it, so clients can check for the endpoint without calling it.
- `segmentation_version`: installed `decimer-segmentation` version.
- `segmentation_ready`: `false` until the segmentation weights are loaded. The first start
  downloads them (~260 MB); a `/segment/` request sent before then waits for the load.

Possible `accelerator_type` values:
- `cuda`: NVIDIA CUDA GPU (Linux/Windows)
- `metal`: Apple Metal (macOS with M1-M4 chips)
- `cpu`: CPU-only processing (fallback)

### Use Cases

- Verify GPU acceleration is available in containerized deployments
- Debug hardware acceleration issues
- Validate environment configuration

## `POST /image2smiles/`

Convert a base64-encoded image into a SMILES string.

### Request formats

Supported content types:
- `application/x-www-form-urlencoded`
- `multipart/form-data`
- `application/json`

Fields:
- `encoded_image` (required, string): base64-encoded image bytes
- `is_hand_drawn` (optional, bool or bool-like string, default `false`)
- `classify_image` (optional, bool or bool-like string, default `true`)

Accepted bool-like strings: `true/false`, `1/0`, `yes/no`, `on/off`.

### Successful response `200`

`smiles` remains present for backward compatibility.

```json
{
  "smiles": "CCO",
  "reason": null,
  "classifier_score": 0.12,
  "classifier_threshold": 0.3,
  "classifier_decision": "structure_like",
  "threshold": 0.3,
  "decision": "structure_like"
}
```

When classification says image is not structure-like:

```json
{
  "smiles": null,
  "reason": "not_chemical_structure",
  "classifier_score": 0.88,
  "classifier_threshold": 0.3,
  "classifier_decision": "not_structure_like",
  "threshold": 0.3,
  "decision": "not_structure_like"
}
```

Possible `reason` values when `smiles` is `null`:
- `not_chemical_structure`
- `decode_failed`
- `prediction_failed`

### Validation and error responses

- `400` malformed request payload (invalid JSON/form)
- `400` invalid base64 in `encoded_image`
- `413` `encoded_image` payload too large
- `422` missing/empty/invalid field values (for example missing `encoded_image`)

Error body format:

```json
{
  "message": "<error detail>"
}
```

## `POST /segment/`

Find every chemical structure depiction on a whole page or scheme image and return one crop
per structure, using [DECIMER Segmentation](https://github.com/Kohulan/DECIMER-Image-Segmentation)
(Mask R-CNN). Each crop can then be sent to `/image2smiles/`. Page images only (PNG/JPEG); no PDFs.

### Request

Same content types and `encoded_image` rules (base64, size limit) as `/image2smiles/`.

- `encoded_image` (required, string): base64-encoded page image
- `expand` (optional, bool-like, default `true`): grow each detected mask to the complete
  structure, so a crop does not cut a structure in half
- `crop` (optional, `box` or `mask`, default `box`):
  - `box`: the bounding box plus a 10 px margin, cut straight from the page
  - `mask`: the library's crop, with everything outside the predicted mask painted white. The
    mask can be tight enough to erase atom labels or edge bonds (seen on caffeine and indole),
    which changes what DECIMER reads, but it keeps out neighbouring structures on crowded pages

### Response `200`

Segments are in reading order: top to bottom, then left to right.
`bbox` is `[x0, y0, x1, y1]` in page pixels (the detected box, without the margin).

```json
{
  "segments": [
    {"image": "<base64 PNG>", "bbox": [34, 79, 358, 322]},
    {"image": "<base64 PNG>", "bbox": [444, 116, 767, 285]}
  ],
  "count": 2,
  "reason": null
}
```

Nothing found is not an error: `count` is `0` and `reason` says why.

Possible `reason` values when `count` is `0`:
- `no_structures_found`
- `decode_failed` (the bytes are not a readable image)
- `segmentation_failed` (the model raised; see the server log)

### Timing

Measured on synthetic test pages (1–4 structures, up to 1240×1754 px), weights already loaded:
about 0.2–0.5 s per page on CUDA (RTX 2060 SUPER) and 3–5 s on CPU.

### Validation and error responses

As for `/image2smiles/`; additionally `422` when `crop` is not `box` or `mask`.

## Environment Variables

- `DECIMER_IC_THRESHOLD` (float, default `0.3`): classifier decision threshold
- `DECIMER_IC_TRESHOLD` (legacy alias): compatibility alias for typo in older setups
- `DECIMER_MAX_ENCODED_IMAGE_BYTES` (int, default `6291456`): max encoded payload size in bytes
- `DECIMER_GPU_MEMORY_LIMIT_MB` (int, default `4096`): hard TensorFlow VRAM ceiling in MiB, so
  DECIMER can share a GPU with other model servers. `0` disables the cap. See the "VRAM note"
  in [FAQ.md](./FAQ.md) — this is a hard limit, and too low a value raises
  `ResourceExhaustedError` under load.
