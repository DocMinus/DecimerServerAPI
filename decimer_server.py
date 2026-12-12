"""
Mini-server for Decimer image to SMILES conversion
@author: Alexander Minidis (DocMinus)

license: MIT
Copyright (c) 2024 DocMinus
See Readme / requirements for dependencies and release notes.
For version history, see: https://github.com/DocMinus/DecimerServerAPI/releases
Works on Linux and Windows, also Mac with GPU
"""

import base64
import binascii
import os
import platform
import tempfile

import tensorflow as tf


def _configure_gpu_memory_limit() -> bool:
    """Caps TensorFlow's VRAM so DECIMER can share a GPU with other model servers.

    TensorFlow grows to fill the device and never gives memory back.
    ``TF_FORCE_GPU_ALLOW_GROWTH`` only stops it pre-allocating everything at startup; it does
    not bound the growth. On a shared card that starves co-resident servers — on an 8 GB
    RTX 2060 this process had grown to 6756 MiB, leaving a MolScribe server 317 MiB and an
    OOM on every inference.

    Configured via ``DECIMER_GPU_MEMORY_LIMIT_MB`` (default 4096); set it to ``0`` to disable
    the cap and restore the old grow-without-bound behaviour. Note this is a hard ceiling:
    if DECIMER genuinely needs more than the limit it raises a ResourceExhaustedError rather
    than spilling over, so lower it with a real workload to hand.

    Returns True if a cap was applied to at least one device.
    """

    default_limit_mb = 4096
    configured = os.getenv("DECIMER_GPU_MEMORY_LIMIT_MB")
    if configured is None:
        limit_mb = default_limit_mb
    else:
        try:
            limit_mb = int(configured)
        except ValueError:
            limit_mb = default_limit_mb
    if limit_mb <= 0:
        return False

    try:
        gpus = tf.config.list_physical_devices("GPU")
    except Exception:
        return False

    applied = False
    for gpu in gpus:
        try:
            tf.config.set_logical_device_configuration(
                gpu, [tf.config.LogicalDeviceConfiguration(memory_limit=limit_mb)]
            )
            applied = True
        except RuntimeError:
            # Raised when the GPU has already been initialised, at which point the limit can
            # no longer be applied. Left non-fatal so the server still starts (uncapped).
            pass
    return applied


def _tolerate_redundant_memory_growth() -> None:
    """Stops DECIMER's import-time memory-growth call from aborting startup once a cap is set.

    ``DECIMER/decimer.py`` runs ``set_memory_growth(gpu, True)`` unconditionally at import, and
    TensorFlow rejects that when a logical device is already configured::

        ValueError: Cannot set memory growth on device when virtual devices configured

    which propagates out of the import and crashes the server. Upstream offers no opt-out, so
    wrap the function and swallow exactly that failure. Ignoring it is safe: our cap is a hard
    ceiling, i.e. strictly stronger than growth, which merely defers allocation. Only installed
    when a cap was actually applied, so the uncapped path keeps upstream behaviour untouched.
    """

    original = tf.config.experimental.set_memory_growth

    def _set_memory_growth(device, enable):
        try:
            original(device, enable)
        except ValueError:
            pass

    tf.config.experimental.set_memory_growth = _set_memory_growth


# Must run before anything touches the GPU. The DECIMER import below loads models at import
# time, so this call site — between the two imports — is deliberate, not stray.
if _configure_gpu_memory_limit():
    _tolerate_redundant_memory_growth()

import logging
import threading
from importlib.metadata import version as _package_version

import cv2
import numpy as np
import uvicorn
from DECIMER.decimer import *
from decimer_image_classifier import DecimerImageClassifier
from decimer_segmentation import get_model as _load_segmentation_model
from decimer_segmentation import segment_chemical_structures
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

logger = logging.getLogger("decimer_server")

decimer_classifier = DecimerImageClassifier()

SEGMENTATION_VERSION: str = _package_version("decimer-segmentation")
_segmentation_lock = threading.Lock()
_segmentation_ready = threading.Event()


def _preload_segmentation_model() -> None:
    """Downloads (first start only) and loads the segmentation weights in the background.

    Runs in a daemon thread so the server answers at once; a /segment/ request that arrives
    first simply waits for the same load inside get_model(). Weights are cached by pystow
    under ~/.data/DECIMER-Segmentation_model, which the compose files mount as a volume.
    """
    try:
        with _segmentation_lock:
            _load_segmentation_model()
        _segmentation_ready.set()
        logger.info("Segmentation model loaded")
    except Exception:
        logger.exception("Segmentation model failed to load; /segment/ will retry on use")


threading.Thread(target=_preload_segmentation_model, daemon=True).start()


def _get_classifier_threshold() -> float:
    """Returns configured classifier threshold with safe default fallback."""

    default_threshold = 0.3
    configured_threshold = os.getenv("DECIMER_IC_THRESHOLD")
    if configured_threshold is None:
        configured_threshold = os.getenv("DECIMER_IC_TRESHOLD")
    if configured_threshold is None:
        return default_threshold

    try:
        return float(configured_threshold)
    except ValueError:
        return default_threshold


def _get_max_payload_size() -> int:
     """Returns max allowed encoded payload size in bytes."""

     default_limit = 6 * 1024 * 1024
     configured_limit = os.getenv("DECIMER_MAX_ENCODED_IMAGE_BYTES")
     if configured_limit is None:
         return default_limit

     try:
         limit = int(configured_limit)
     except ValueError:
         return default_limit

     return limit if limit > 0 else default_limit


def _get_accelerator_type() -> str:
    """Detects the available hardware accelerator type.
    
    Returns:
        str: One of 'cuda', 'metal', or 'cpu'
    """
    
    try:
        gpus = tf.config.list_physical_devices("GPU")
        if gpus:
            # Check if it's Metal (macOS) or CUDA (Linux/Windows)
            system = platform.system().lower()
            if system == "darwin":
                return "metal"
            else:
                return "cuda"
    except Exception:
        pass
    
    return "cpu"


IC_THRESHOLD: float = _get_classifier_threshold()
# Compatibility alias for previous typo-based variable name.
IC_TRESHOLD: float = IC_THRESHOLD
MAX_ENCODED_IMAGE_BYTES: int = _get_max_payload_size()


def _predict_smiles(encoded_image: any, hand_drawn: bool = False) -> str | None:
    """Predicts smiles representation of a molecule depicted in the given image.
    Taken from DECIMER.decimer and modified.

    Args:
        encoded_image (any): encoded image
        hand_drawn (bool): Flag to indicate whether the molecule in the image is hand-drawn

    Returns:
        str | None: smiles representation of the molecule in the input image, or None if prediction fails
    """

    model = DECIMER_Hand_drawn if hand_drawn else DECIMER_V2
    predicted_tokens, confidence_values = model(tf.constant(encoded_image))
    try:
        predicted_smiles = utils.decoder(detokenize_output(predicted_tokens))
    except:
        return None

    return predicted_smiles


app = FastAPI()


def _parse_bool(value, field_name: str, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized_value = value.strip().lower()
        if normalized_value in {"true", "1", "yes", "on"}:
            return True
        if normalized_value in {"false", "0", "no", "off"}:
            return False

    raise HTTPException(
        status_code=422,
        detail=(
            f"Field '{field_name}' must be a boolean or boolean-like string "
            "(true/false)."
        ),
    )


def _build_response(
    smiles,
    reason,
    classifier_score,
    threshold,
    decision,
):
    normalized_score = classifier_score
    if normalized_score is not None:
        try:
            normalized_score = float(normalized_score)
        except (TypeError, ValueError):
            if hasattr(normalized_score, "item"):
                normalized_score = float(normalized_score.item())

    return {
        "smiles": smiles,
        "reason": reason,
        "classifier_score": normalized_score,
        "classifier_threshold": threshold,
        "classifier_decision": decision,
        "threshold": threshold,
        "decision": decision,
    }


async def _read_image_payload(request: Request) -> tuple[dict, bytes]:
    """Reads the JSON or form payload and decodes its required base64 ``encoded_image``.

    Shared by every endpoint that takes an image; each endpoint parses its own extra fields
    from the returned payload dict.
    """
    content_type = request.headers.get("content-type", "")

    if "application/json" in content_type.lower():
        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Malformed JSON payload.")

        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=400,
                detail="JSON payload must be an object.",
            )
    else:
        try:
            payload = dict(await request.form())
        except Exception:
            raise HTTPException(
                status_code=400,
                detail="Malformed form payload.",
            )

    encoded_image = payload.get("encoded_image")
    if encoded_image is None:
        raise HTTPException(
            status_code=422, detail="Field 'encoded_image' is required."
        )
    if not isinstance(encoded_image, str):
        raise HTTPException(
            status_code=422,
            detail="Field 'encoded_image' must be a base64 string.",
        )

    encoded_image = encoded_image.strip()
    if not encoded_image:
        raise HTTPException(
            status_code=422,
            detail="Field 'encoded_image' must not be empty.",
        )

    if len(encoded_image.encode("utf-8")) > MAX_ENCODED_IMAGE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                "Payload too large for 'encoded_image'. "
                f"Maximum allowed size is {MAX_ENCODED_IMAGE_BYTES} bytes."
            ),
        )

    try:
        decoded_bytes = base64.b64decode(encoded_image, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(
            status_code=400,
            detail="Field 'encoded_image' is not valid base64.",
        )

    if not decoded_bytes:
        raise HTTPException(
            status_code=422,
            detail="Field 'encoded_image' decodes to empty content.",
        )

    return payload, decoded_bytes


async def _extract_request_params(request: Request):
    payload, decoded_bytes = await _read_image_payload(request)
    is_hand_drawn = _parse_bool(payload.get("is_hand_drawn"), "is_hand_drawn", False)
    classify_image = _parse_bool(payload.get("classify_image"), "classify_image", True)

    return decoded_bytes, is_hand_drawn, classify_image


@app.get("/")
async def root():
    return {"Message": "Image2smiles converter is up and running."}


@app.get("/system/status")
async def system_status():
    """Returns system status including hardware accelerator type and TensorFlow version."""
    return {
        "status": "ready",
        "accelerator_type": _get_accelerator_type(),
        "tensorflow_version": tf.__version__,
        # Clients check this to tell a server with POST /segment/ from an older one.
        "segmentation": True,
        "segmentation_version": SEGMENTATION_VERSION,
        # False until the Mask R-CNN weights are loaded (first start downloads ~250 MB).
        "segmentation_ready": _segmentation_ready.is_set(),
    }


@app.exception_handler(Exception)
async def general_exception_handler(request, exc):
    """catches general (e.g. Python) exceptions"""
    return JSONResponse(
        status_code=500,
        content={
            "message": "An unspecified general error in image2smiles API occurred."
        },
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc):
    """catches HTTP exceptions"""
    return JSONResponse(
        status_code=exc.status_code,
        content={"message": str(exc.detail)},
    )


@app.post("/image2smiles/")
async def image_to_smiles(
    request: Request,
):
    """
    This function uses encoded image, makes a temporary file and does the conversion to SMILES.
    Here, the image is first checked if it is a chemical structure.

    encoded_image: base64 encoded image (as string)
    is_hand_drawn: Boolean indicating if the image is hand-drawn
    classify_image: Boolean indicating if the image should be classified
    """

    decoded_bytes, is_hand_drawn, classify_image = await _extract_request_params(
        request
    )

    with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as temp_file:
        temp_file.write(decoded_bytes)
        temporaryfile = temp_file.name

    try:
        classifier_score = None
        classifier_decision = "not_checked"

        if classify_image:
            classifier_score = decimer_classifier.get_classifier_score(temporaryfile)
            if classifier_score < IC_THRESHOLD:
                classifier_decision = "structure_like"
            else:
                classifier_decision = "not_structure_like"
                return _build_response(
                    smiles=None,
                    reason="not_chemical_structure",
                    classifier_score=classifier_score,
                    threshold=IC_THRESHOLD,
                    decision=classifier_decision,
                )

        try:
            decoded_image = config.decode_image(temporaryfile)
        except Exception:
            return _build_response(
                smiles=None,
                reason="decode_failed",
                classifier_score=classifier_score,
                threshold=IC_THRESHOLD,
                decision=classifier_decision,
            )

        smiles = _predict_smiles(decoded_image, is_hand_drawn)
        if smiles is None:
            return _build_response(
                smiles=None,
                reason="prediction_failed",
                classifier_score=classifier_score,
                threshold=IC_THRESHOLD,
                decision=classifier_decision,
            )

        return _build_response(
            smiles=smiles,
            reason=None,
            classifier_score=classifier_score,
            threshold=IC_THRESHOLD,
            decision=classifier_decision,
        )
    finally:
        if os.path.exists(temporaryfile):
            os.remove(temporaryfile)


SEGMENT_CROP_MODES = ("box", "mask")
# Margin, in page pixels, added around each box in "box" mode.
SEGMENT_BOX_PADDING = 10


def _segments_to_response(image, segments, bboxes, crop: str) -> dict:
    """Encodes segmentation crops as base64 PNGs with page-pixel [x0, y0, x1, y1] boxes.

    crop="box" (default) cuts the bounding box plus a small margin straight from the page.
    crop="mask" returns the library's own crop, where every pixel outside the predicted mask
    is painted white. The mask is often a little tight: tested on RDKit depictions it erased
    the C=O oxygens and a methyl of caffeine and two bonds of indole, so DECIMER then read a
    different molecule; the padded box read all of them correctly. The mask is still useful
    on crowded pages, where a box can take in part of a neighbouring structure.
    """

    height, width = image.shape[:2]
    pad = SEGMENT_BOX_PADDING
    results = []
    for segment, (y0, x0, y1, x1) in zip(segments, bboxes):
        if crop == "box":
            segment = image[max(0, y0 - pad) : min(height, y1 + pad), max(0, x0 - pad) : min(width, x1 + pad)]
        elif segment.ndim == 3 and segment.shape[2] == 4:
            # Mask crops come back BGRA but fully opaque (masked-out pixels are painted
            # white); drop the alpha channel for a smaller PNG that every reader handles.
            segment = cv2.cvtColor(segment, cv2.COLOR_BGRA2BGR)
        ok, png = cv2.imencode(".png", segment)
        if not ok:
            continue
        results.append(
            {
                "image": base64.b64encode(png.tobytes()).decode("ascii"),
                "bbox": [int(x0), int(y0), int(x1), int(y1)],
            }
        )
    return {
        "segments": results,
        "count": len(results),
        "reason": None if results else "no_structures_found",
    }


def _run_segmentation(decoded_bytes: bytes, expand: bool, crop: str) -> dict:
    image = cv2.imdecode(np.frombuffer(decoded_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return {"segments": [], "count": 0, "reason": "decode_failed"}

    try:
        # Mask R-CNN inference is not documented as thread-safe: one page at a time.
        with _segmentation_lock:
            segments, bboxes = segment_chemical_structures(
                image, expand=expand, return_bboxes=True
            )
        _segmentation_ready.set()  # in case the startup preload failed and this load worked
    except Exception:
        logger.exception("Segmentation failed")
        return {"segments": [], "count": 0, "reason": "segmentation_failed"}

    return _segments_to_response(image, segments, bboxes, crop)


@app.post("/segment/")
async def segment(request: Request):
    """Finds every chemical structure depiction on a page image and returns the crops.

    encoded_image: base64 encoded PNG/JPEG of a whole page or scheme
    expand: Boolean, grow each mask to the complete structure (default true)
    crop: "box" (default, padded bounding box from the page) or "mask" (masked-out
          pixels painted white); see _segments_to_response

    Segments are in reading order (top to bottom, then left to right). Nothing found, or an
    unreadable image, gives count 0 and a reason instead of an error.

    The work runs in the threadpool, so a slow CPU segmentation does not block ``GET /``
    health probes or ``/image2smiles/`` meanwhile.
    """

    payload, decoded_bytes = await _read_image_payload(request)
    expand = _parse_bool(payload.get("expand"), "expand", True)
    crop = payload.get("crop") or "box"
    if crop not in SEGMENT_CROP_MODES:
        raise HTTPException(
            status_code=422,
            detail=f"Field 'crop' must be one of: {', '.join(SEGMENT_CROP_MODES)}.",
        )
    return await run_in_threadpool(_run_segmentation, decoded_bytes, expand, crop)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8099)
